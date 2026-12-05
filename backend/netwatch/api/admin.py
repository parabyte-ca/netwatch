"""Admin panel: settings, sessions, security log, database backup and restore, restart."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import shutil
import socket
import tempfile
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import __version__
from ..auth import COOKIE_NAME, token_hash
from ..services.deco.restart_schedule import ScheduleError
from ..services.deco.service import DecoActionError
from ..services.detector import DetectorConfig
from ..services.events import SECURITY
from ..services.restore import (
    PENDING_NAME,
    RestoreError,
    backup_path,
    list_backups,
    stage_restore,
    unpack_upload,
)
from ..services.runtime_settings import (
    BY_NAME,
    OVERRIDES_KEY,
    SettingsError,
    apply_values,
    describe,
    merge_overrides,
    validate_changes,
)
from ..services.storage import backup_database
from .auth import security_event

router = APIRouter(prefix="/api/admin")
log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 4 * 1024**3
SECRET_MASK = "••••••••"  # noqa: S105 - placeholder shown instead of the metrics token


# ── settings ──────────────────────────────────────────────────────────────────


def apply_live(state) -> None:
    """Push values the running services hold on to (the rest read Settings each time)."""
    s = state.settings
    state.monitor.detector.config = DetectorConfig(
        down_after=s.down_after,
        up_after=s.up_after,
        degraded_enter_pct=s.degraded_enter_pct,
        degraded_exit_pct=s.degraded_exit_pct,
    )
    state.path_tester.cycles = s.path_test_cycles
    state.path_tester.cooldown_s = s.path_test_cooldown_s
    state.nic.poll_s = s.nic_poll_s
    state.discovery.anomalies.storm_pps = s.arp_storm_pps
    state.login_throttle.max_failures = s.login_max_failures
    state.login_throttle.lockout_s = s.login_lockout_s
    logging.getLogger().setLevel(s.log_level.upper())


async def _settings_body(request: Request) -> dict:
    st = request.app.state
    overrides = await asyncio.to_thread(st.store.kv_get, OVERRIDES_KEY, {})
    return {
        "fields": describe(st.settings, st.settings_base, overrides or {}),
        "restart_pending": sorted(st.restart_pending),
    }


@router.get("/settings")
async def get_settings(request: Request) -> dict:
    return await _settings_body(request)


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    changes: dict[str, object]


@router.put("/settings")
async def put_settings(body: SettingsIn, request: Request) -> dict:
    st = request.app.state
    changes = {k: v for k, v in body.changes.items() if not (BY_NAME.get(k) and v == SECRET_MASK)}
    try:
        values = validate_changes(st.settings, changes, st.settings_base)
    except SettingsError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    changed = {
        k
        for k, v in values.items()
        if (getattr(st.settings_base, k) if v is None else v) != getattr(st.settings, k)
    }
    current = await asyncio.to_thread(st.store.kv_get, OVERRIDES_KEY, {}) or {}
    await asyncio.to_thread(st.store.kv_set, OVERRIDES_KEY, merge_overrides(current, values))
    apply_values(st.settings, values, st.settings_base)
    apply_live(st)
    st.restart_pending |= {k for k in changed if not BY_NAME[k].live}
    if changed:
        await security_event(
            request,
            "info",
            "Settings changed: " + ", ".join(BY_NAME[k].label for k in sorted(changed)),
            {"settings": sorted(changed)},
        )
    return await _settings_body(request)


@router.post("/restart", status_code=status.HTTP_202_ACCEPTED)
async def restart(request: Request) -> dict:
    """Restart NetWatch (Docker's restart policy brings it back within seconds)."""
    await security_event(request, "info", "NetWatch restart requested")
    request.app.state.restart()
    return {"restarting": True}


# ── sessions ──────────────────────────────────────────────────────────────────


@router.get("/sessions")
async def sessions(request: Request) -> list[dict]:
    current = token_hash(request.cookies.get(COOKIE_NAME, ""))
    rows = await asyncio.to_thread(request.app.state.auth.list_sessions)
    return [
        {
            "id": r["token_hash"],
            "username": r["username"],
            "created_ms": r["created_ms"],
            "last_seen_ms": r["last_seen_ms"],
            "expires_ms": r["expires_ms"],
            "ip": r["ip"],
            "user_agent": r["user_agent"],
            "current": r["token_hash"] == current,
        }
        for r in rows
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(session_id: str, request: Request) -> Response:
    if session_id == token_hash(request.cookies.get(COOKIE_NAME, "")):
        raise HTTPException(status.HTTP_409_CONFLICT, "use Sign out to end your own session")
    if not await asyncio.to_thread(request.app.state.auth.delete_session_hash, session_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "session not found")
    await security_event(request, "info", "A session was signed out by an administrator")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sessions/revoke-others")
async def revoke_others(request: Request) -> dict:
    n = await asyncio.to_thread(
        request.app.state.auth.delete_other_sessions, request.cookies.get(COOKIE_NAME, "")
    )
    await security_event(request, "info", f"Signed out {n} other session(s)")
    return {"revoked": n}


@router.get("/security-log")
async def security_log(request: Request, days: int = 30) -> list[dict]:
    now = int(time.time() * 1000)
    days = max(1, min(days, 365))
    return await asyncio.to_thread(
        request.app.state.events.list, now - days * 86_400_000, now + 1, kinds=[SECURITY],
        limit=500,
    )  # fmt: skip


# ── backups and restore ───────────────────────────────────────────────────────


@router.get("/backups")
async def backups(request: Request) -> dict:
    s = request.app.state.settings
    items = await asyncio.to_thread(list_backups, s.backup_dir)
    return {
        "backups": items,
        "restore_pending": (s.data_dir / PENDING_NAME).exists(),
        "database_bytes": await asyncio.to_thread(request.app.state.store.size_bytes),
    }


@router.post("/backups", status_code=status.HTTP_201_CREATED)
async def create_backup(request: Request) -> dict:
    s = request.app.state.settings
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = s.backup_dir / f"netwatch-{stamp}-v{__version__}.db"
    path = await asyncio.to_thread(backup_database, s.db_path, dest)
    await security_event(request, "info", f"Backup created: {path.name}")
    return {"name": path.name, "bytes": path.stat().st_size, "modified": path.stat().st_mtime}


@router.get("/backups/{name}")
async def download_backup(name: str, request: Request) -> FileResponse:
    try:
        p = backup_path(request.app.state.settings.backup_dir, name)
    except (RestoreError, FileNotFoundError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "backup not found") from exc
    return FileResponse(p, media_type="application/vnd.sqlite3", filename=p.name)


@router.delete("/backups/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_backup(name: str, request: Request) -> Response:
    try:
        p = backup_path(request.app.state.settings.backup_dir, name)
    except (RestoreError, FileNotFoundError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "backup not found") from exc
    await asyncio.to_thread(p.unlink)
    await security_event(request, "info", f"Backup deleted: {name}")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _stage_and_restart(request: Request, candidate, source: str) -> dict:
    s = request.app.state.settings
    try:
        info = await asyncio.to_thread(stage_restore, s.data_dir, candidate)
    except RestoreError as exc:
        candidate.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await security_event(request, "warning", f"Database restore started from {source}", info)
    request.app.state.restart()
    return {"restarting": True, **info}


@router.post("/backups/{name}/restore", status_code=status.HTTP_202_ACCEPTED)
async def restore_existing(name: str, request: Request) -> dict:
    s = request.app.state.settings
    try:
        src = backup_path(s.backup_dir, name)
    except (RestoreError, FileNotFoundError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "backup not found") from exc
    async with _restore_lock(request):
        candidate = _temp_path(s.data_dir, ".restore-candidate-")
        await asyncio.to_thread(shutil.copyfile, src, candidate)
        return await _stage_and_restart(request, candidate, name)


@router.post("/restore", status_code=status.HTTP_202_ACCEPTED)
async def restore_upload(request: Request) -> dict:
    """Upload a backup (.db, or .db.gz) as the raw request body; applied after a restart."""
    s = request.app.state.settings
    lock = _restore_lock(request)
    if lock.locked():
        raise HTTPException(status.HTTP_409_CONFLICT, "a restore is already in progress")
    async with lock:
        upload = _temp_path(s.data_dir, ".restore-upload-")
        candidate = _temp_path(s.data_dir, ".restore-candidate-")
        size = 0
        try:
            with upload.open("wb") as f:
                buf = bytearray()
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "file too large"
                        )
                    buf += chunk
                    if len(buf) >= 1 << 22:  # write in 4 MiB slices, off the event loop
                        await asyncio.to_thread(f.write, bytes(buf))
                        buf.clear()
                if buf:
                    await asyncio.to_thread(f.write, bytes(buf))
            if size == 0:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "empty upload")
            await asyncio.to_thread(unpack_upload, upload, candidate)
        except HTTPException:
            upload.unlink(missing_ok=True)
            candidate.unlink(missing_ok=True)
            raise
        except (OSError, RestoreError) as exc:
            upload.unlink(missing_ok=True)
            candidate.unlink(missing_ok=True)
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"bad upload: {exc}") from exc
        return await _stage_and_restart(request, candidate, "an uploaded file")


def _restore_lock(request: Request) -> asyncio.Lock:
    st = request.app.state
    if getattr(st, "restore_lock", None) is None:
        st.restore_lock = asyncio.Lock()
    return st.restore_lock


def _temp_path(folder: Path, prefix: str) -> Path:
    fd, name = tempfile.mkstemp(dir=folder, prefix=prefix, suffix=".db")
    os.close(fd)
    return Path(name)


# ── Deco mesh ─────────────────────────────────────────────────────────────────

_LABEL = r"[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?"
_HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(\.{_LABEL})*$")


_LAN_NETS = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def _on_lan(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(ip in net for net in _LAN_NETS if net.version == ip.version)


def _lan_host(host: str, what: str = "the Deco") -> str:
    """A LAN address, or a name that only resolves to LAN addresses: a stored password must
    never leave the network. (Blocking: call from a thread.)"""
    h = host.strip().lower()
    try:
        addrs = {ipaddress.ip_address(h)}
    except ValueError:
        if not _HOSTNAME.match(h) or h.rsplit(".", 1)[-1].isdigit():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "enter an IP address"
            ) from None
        try:
            addrs = {ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(h, 80)}
        except (OSError, ValueError):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, f"cannot resolve {h}"
            ) from None
    if not addrs or not all(_on_lan(a) for a in addrs):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{what} must be on your LAN")
    return h


def _deco_body(request: Request) -> dict:
    st = request.app.state
    now = int(time.time() * 1000)
    suggestions = [
        {"ip": d["last_ip"], "label": d["label"]}
        for d in st.discovery.inventory.listing(now)
        if d.get("last_ip")
        and d["online"]
        and (d["type"] == "access_point" or "tp-link" in (d.get("vendor") or "").lower())
    ]
    actions = bool(getattr(st.settings, "deco_actions", False))
    return {**st.deco.status(), "actions_enabled": actions, "suggestions": suggestions[:10]}


@router.get("/deco")
async def get_deco(request: Request) -> dict:
    return await asyncio.to_thread(_deco_body, request)


class DecoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=253)
    enabled: bool
    password: str | None = Field(default=None, max_length=128)
    forget_password: bool = False


@router.put("/deco")
async def put_deco(body: DecoIn, request: Request) -> dict:
    deco = request.app.state.deco
    host = await asyncio.to_thread(_lan_host, body.host) if body.host.strip() else ""
    if body.enabled and not host:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the main Deco's address")
    before = await asyncio.to_thread(deco.status)
    await asyncio.to_thread(deco.save, host, body.enabled, body.password or None)
    if body.forget_password:
        await asyncio.to_thread(deco.forget_password)
    what = []
    if (before["host"], before["enabled"]) != (host, body.enabled):
        what.append(f"{'on' if body.enabled else 'off'}, {host or 'no address'}")
    if body.password:
        what.append("owner password saved")
    if body.forget_password:
        what.append("owner password forgotten")
    if what:
        await security_event(request, "info", "Deco integration changed: " + "; ".join(what))
    deco.kick()
    return await asyncio.to_thread(_deco_body, request)


async def _deco_restart(request: Request, what: str, coro) -> dict:
    """Run a Deco restart: off by default, every attempt in the security log."""
    if not getattr(request.app.state.settings, "deco_actions", False):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Deco actions are turned off in Admin")
    try:
        out = await coro
    except DecoActionError as exc:
        await security_event(request, "warning", f"Deco: could not restart {what}: {exc}",
                             {"action": "deco_reboot", "ok": False})  # fmt: skip
        raise HTTPException(exc.status, str(exc)) from None
    names = ", ".join(out["decos"])
    quiet = out.get("unconfirmed") or []
    notes = "; ".join(out.get("notes") or [])
    title = f"Deco: restart sent to {names} (no reply yet)" if quiet else f"Deco: restarted {names}"
    title += f". {notes}" if notes else ""
    await security_event(request, "warning", title,
                         {"action": "deco_reboot", "ok": True, "decos": out["decos"]})  # fmt: skip
    return out


@router.post("/deco/reboot-all")
async def reboot_all_decos(request: Request) -> dict:
    return await _deco_restart(request, "the Wi-Fi network", request.app.state.deco.reboot_mesh())


@router.post("/deco/{mac}/reboot")
async def reboot_deco(mac: str, request: Request) -> dict:
    return await _deco_restart(request, f"Deco {mac}", request.app.state.deco.reboot(mac))


class DecoScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    time: str = Field(max_length=5)
    days: list[int] = Field(max_length=7)


@router.get("/deco/restart-schedule")
async def get_deco_restart_schedule(request: Request) -> dict:
    """The daily Deco restart: when, which days, the next run and what the last one did."""
    st = request.app.state
    return {
        **await asyncio.to_thread(st.deco.restart_schedule),
        "actions": bool(getattr(st.settings, "deco_actions", False)),
    }


@router.put("/deco/restart-schedule")
async def set_deco_restart_schedule(body: DecoScheduleIn, request: Request) -> dict:
    """Save the daily restart. Turning it on needs Deco actions on; turning it off never does."""
    st = request.app.state
    actions = bool(getattr(st.settings, "deco_actions", False))
    if body.enabled and not actions:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Deco actions are turned off in Admin")
    try:
        out = await asyncio.to_thread(
            st.deco.set_restart_schedule,
            body.enabled,
            body.time,
            body.days,
            int(time.time() * 1000),
        )
    except ScheduleError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    what = f"on at {body.time}" if body.enabled else "off"
    await security_event(
        request,
        "info",
        f"Deco: daily restart turned {what}",
        {"action": "deco_schedule", "enabled": body.enabled, "time": body.time},
    )
    return {**out, "actions": actions}


class DecoTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=253)
    password: str | None = Field(default=None, max_length=128)


@router.post("/deco/test")
async def test_deco(body: DecoTestIn, request: Request) -> dict:
    deco = request.app.state.deco
    host = await asyncio.to_thread(_lan_host, body.host)
    saved = (await asyncio.to_thread(deco.config))["host"]
    if body.password:
        # Typed by the owner for the saved Deco: also (re)trusts its sign-in key.
        return await deco.test(host, body.password, trust=host == saved)
    if host != saved:
        # The stored password only ever goes to the Deco it was saved for.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the owner password")
    password = await asyncio.to_thread(deco.password)
    if not password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the owner password")
    return await deco.test(host, password)


# ── Home Hub ──────────────────────────────────────────────────────────────────


def _hub_body(request: Request) -> dict:
    st = request.app.state
    body = st.hub.status()
    if not body["host"]:
        body["suggestion"] = st.discovery.gateway_ip()
    return body


@router.get("/hub")
async def get_hub(request: Request) -> dict:
    return await asyncio.to_thread(_hub_body, request)


class HubIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=253)
    enabled: bool
    password: str | None = Field(default=None, max_length=128)
    forget_password: bool = False


@router.put("/hub")
async def put_hub(body: HubIn, request: Request) -> dict:
    hub = request.app.state.hub
    host = (
        await asyncio.to_thread(_lan_host, body.host, "the Home Hub") if body.host.strip() else ""
    )
    if body.enabled and not host:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the Hub's address")
    before = await asyncio.to_thread(hub.status)
    await asyncio.to_thread(hub.save, host, body.enabled, body.password or None)
    if body.forget_password:
        await asyncio.to_thread(hub.forget_password)
    what = []
    if (before["host"], before["enabled"]) != (host, body.enabled):
        what.append(f"{'on' if body.enabled else 'off'}, {host or 'no address'}")
    if body.password:
        what.append("admin password saved")
    if body.forget_password:
        what.append("admin password forgotten")
    if what:
        await security_event(request, "info", "Home Hub integration changed: " + "; ".join(what))
    hub.kick()
    return await asyncio.to_thread(_hub_body, request)


class HubTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=253)
    password: str | None = Field(default=None, max_length=128)


@router.post("/hub/test")
async def test_hub(body: HubTestIn, request: Request) -> dict:
    hub = request.app.state.hub
    host = await asyncio.to_thread(_lan_host, body.host, "the Home Hub")
    if body.password:
        return await hub.test(host, body.password)
    if host != (await asyncio.to_thread(hub.config))["host"]:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the admin password")
    password = await asyncio.to_thread(hub.password)
    if not password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the admin password")
    return await hub.test(host, password)


class HubUpnpIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class HubDmzIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    host: str | None = Field(default=None, max_length=45)


async def _hub_change(request: Request, coro) -> dict:
    """Run a Home Hub change: off by default, every attempt in the security log."""
    from ..services.hub.service import HubActionError

    try:
        out = await coro
    except HubActionError as exc:
        await security_event(request, "warning", f"Home Hub: change refused: {exc}",
                             {"action": "hub_change", "ok": False})  # fmt: skip
        raise HTTPException(exc.status, str(exc)) from None
    if out["outcome"] == "unchanged":
        return out
    if out["setting"] == "forward":
        change = f"{out['label']} turned {'on' if out['after'] else 'off'}"
    else:
        change = f"{out['label']} {out['before']!r} to {out['after']!r}"
    ok = out["outcome"] == "applied"
    reply = out.get("reply") or "no reply"
    title = (
        f"Home Hub: {change}"
        if out["setting"] == "forward"
        else f"Home Hub: changed {change}"
        if ok
        else f"Home Hub: {out['label']} change {out['outcome']} ({reply})"
    )
    await security_event(request, "warning", title,
                         {"action": "hub_change", "ok": ok, "setting": out["setting"]})  # fmt: skip
    return out


class HubForwardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@router.get("/hub/changes")
async def get_hub_changes(request: Request) -> dict:
    st = request.app.state
    return {
        "actions": bool(getattr(st.settings, "hub_actions", False)),
        "changes": await asyncio.to_thread(st.hub.changes),
    }


@router.put("/hub/upnp")
async def put_hub_upnp(body: HubUpnpIn, request: Request) -> dict:
    return await _hub_change(request, request.app.state.hub.set_upnp(body.enabled))


@router.put("/hub/forward/{uid}")
async def put_hub_forward(uid: int, body: HubForwardIn, request: Request) -> dict:
    """Turn one existing port forward on or off (no add, edit or delete)."""
    if not 0 < uid <= 999_999:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such port forward")
    return await _hub_change(request, request.app.state.hub.set_forward(uid, body.enabled))


@router.put("/hub/dmz")
async def put_hub_dmz(body: HubDmzIn, request: Request) -> dict:
    return await _hub_change(request, request.app.state.hub.set_dmz(body.enabled, body.host))


class HubExploreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    xpath: str = Field(
        min_length=6, max_length=200, pattern=r"^Device(/[A-Za-z0-9_@=\[\]'\"*.-]+)*$"
    )


@router.post("/hub/explore")
async def explore_hub(body: HubExploreIn, request: Request) -> dict:
    """Raw read of one path of the Hub's data tree (credentials hidden), to find fields."""
    from ..services.hub.client import HubError

    try:
        value = await request.app.state.hub.explore(body.xpath)
    except HubError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    return {"xpath": body.xpath, "value": value}


# ── AdGuard Home ──────────────────────────────────────────────────────────────


class AdGuardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=253)
    port: int = Field(default=80, ge=1, le=65535)
    https: bool = False
    username: str = Field(default="", max_length=64, pattern=r"^[^\s:]*$")
    enabled: bool
    password: str | None = Field(default=None, max_length=128)
    forget_password: bool = False


@router.get("/adguard")
async def get_adguard(request: Request) -> dict:
    return await asyncio.to_thread(request.app.state.adguard.status)


@router.put("/adguard")
async def put_adguard(body: AdGuardIn, request: Request) -> dict:
    ag = request.app.state.adguard
    host = (
        await asyncio.to_thread(_lan_host, body.host, "AdGuard Home") if body.host.strip() else ""
    )
    if body.enabled and not (host and body.username.strip()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "enter AdGuard Home's address and username"
        )
    before = await asyncio.to_thread(ag.status)
    await asyncio.to_thread(
        ag.save, host, body.port, body.https, body.username, body.enabled, body.password or None
    )
    if body.forget_password:
        await asyncio.to_thread(ag.forget_password)
    what = []
    old = (before["host"], before["port"], before["https"], before["username"], before["enabled"])
    if old != (host, body.port, body.https, body.username.strip(), body.enabled):
        scheme = "https" if body.https else "http"
        what.append(
            f"{'on' if body.enabled else 'off'}, {scheme}://{host or 'no address'}:{body.port} "
            f"as {body.username.strip() or 'no user'}"
        )
    if body.password:
        what.append("password saved")
    if body.forget_password:
        what.append("password forgotten")
    if what:
        await security_event(
            request, "info", "AdGuard Home integration changed: " + "; ".join(what)
        )
    ag.kick()
    return await asyncio.to_thread(ag.status)


class AdGuardTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=253)
    port: int = Field(default=80, ge=1, le=65535)
    https: bool = False
    username: str = Field(max_length=64, pattern=r"^[^\s:]+$")
    password: str | None = Field(default=None, max_length=128)


@router.post("/adguard/test")
async def test_adguard(body: AdGuardTestIn, request: Request) -> dict:
    ag = request.app.state.adguard
    host = await asyncio.to_thread(_lan_host, body.host, "AdGuard Home")
    cfg = {"host": host, "port": body.port, "https": body.https, "username": body.username}
    if body.password:
        return await ag.test(cfg, body.password)
    saved = await asyncio.to_thread(ag.config)
    # The stored password only ever goes to the address (and user) it was saved for.
    if (host, body.port, body.https, body.username) != (
        saved["host"],
        saved["port"],
        saved["https"],
        saved["username"],
    ):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the password")
    password = await asyncio.to_thread(ag.password)
    if not password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "enter the password")
    return await ag.test(cfg, password)


# ── Ask NetWatch (Claude API) ─────────────────────────────────────────────────


@router.get("/assistant")
async def get_assistant(request: Request) -> dict:
    return await asyncio.to_thread(request.app.state.assistant.status)


class AssistantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    model: str = Field(pattern=r"^claude-(opus-5-5|sonnet-5-5|haiku-5-5)$")
    effort: Literal["low", "medium", "high"] = "medium"
    api_key: str | None = Field(default=None, max_length=256, pattern=r"^sk-ant-[A-Za-z0-9_-]+$")
    forget_key: bool = False


@router.put("/assistant")
async def put_assistant(body: AssistantIn, request: Request) -> dict:
    a = request.app.state.assistant
    before = await asyncio.to_thread(a.status)
    await asyncio.to_thread(a.save, body.enabled, body.model, body.effort, body.api_key)
    if body.forget_key:
        await asyncio.to_thread(a.forget_key)
    what = []
    if before["enabled"] != body.enabled:
        what.append("on" if body.enabled else "off")
    if body.api_key:
        what.append("API key saved")
    if body.forget_key:
        what.append("API key forgotten")
    if before["model"] != body.model:
        what.append(f"model {body.model}")
    if what:
        await security_event(request, "info", "Ask NetWatch changed: " + "; ".join(what))
    return await asyncio.to_thread(a.status)


class AssistantTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str | None = Field(default=None, max_length=256, pattern=r"^sk-ant-[A-Za-z0-9_-]+$")


@router.post("/assistant/test")
async def test_assistant(body: AssistantTestIn, request: Request) -> dict:
    return await request.app.state.assistant.test(body.api_key)


# ── integrations: polling at a glance ───────────────────────────────────────

_INTEGRATIONS = {"deco": "Deco mesh", "hub": "Home Hub", "adguard": "AdGuard Home"}


class PollingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@router.get("/integrations")
async def integrations(request: Request) -> dict:
    """Each integration's poll state, for the Overview and the DNS page."""
    st = request.app.state
    out = {}
    for key, label in _INTEGRATIONS.items():
        svc = getattr(st, key, None)
        if svc is not None:
            out[key] = {"label": label, "state": svc.state(), "paused": svc.paused}
    return out


@router.get("/integrations/health")
async def integration_health(request: Request) -> dict:
    """Every feed NetWatch relies on: reading or not, last good read, last error, the fix."""
    return await asyncio.to_thread(request.app.state.integration_health.view)


@router.post("/integrations/{name}/polling")
async def set_polling(
    name: Literal["deco", "hub", "adguard"], body: PollingIn, request: Request
) -> dict:
    svc = getattr(request.app.state, name, None)
    if svc is None or not svc.configured:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "set it up in Admin first")
    await asyncio.to_thread(svc.set_polling, body.enabled)
    if body.enabled:
        svc.kick()
    await security_event(
        request, "info", f"{_INTEGRATIONS[name]} polling turned {'on' if body.enabled else 'off'}"
    )
    return svc.status()
