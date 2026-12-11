"""Home Hub 4000 integration: reads the Hub's own view of the Bell line every minute.

Records uptime (to catch restarts), fibre optical levels and link state, and the internet
(PPP) session, and turns changes into timeline events the diagnosis uses as hard evidence:
"the Hub restarted", "the fibre link went down", "Bell ended the internet session".
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import time
from collections.abc import Callable

from sqlalchemy import Engine, delete, insert, select

from ...db import hub_stats
from ..events import HUB, EventLog
from ..poll_state import poll_state
from ..secrets import SecretBox
from ..storage import Store
from .client import HubClient, HubError, HubLoginError

log = logging.getLogger(__name__)

CONFIG_KEY = "hub_config"
PASSWORD_KEY = "hub_password"  # noqa: S105 - the kv key, not a password
POLL_S = 60
MAX_LOGIN_FAILURES = 3
WEAK_RX_DBM = -27.0  # GPON receivers typically give up around -28 dBm
WEAK_COOLDOWN_MS = 6 * 3600_000
CHANGES_KEY = "hub_changes"  # newest first: what each change request did (see HubService.changes)
CHANGE_LAST_KEY = "hub_change_last"  # {setting: ms of the last change request}
MAX_CHANGES = 20
CHANGE_COOLDOWN_MS = 60_000  # one change per setting per minute
UPNP_BASE = "Device/UPnP/Device"
DMZ_BASE = "Device/Services/BellNetworkCfg/AdvancedDMZ"


class HubActionError(Exception):
    """A change that cannot or must not happen; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _candidates(base: str, leaf: str) -> list[str]:
    """The write paths to try for a setting: the object itself, then its first list entry."""
    return [f"{base}/{leaf}", f"{base}[1]/{leaf}"]


ClientFactory = Callable[[str, str], HubClient]


def clean_dmz_host(raw: str, hub_ip: str) -> str:
    """A DMZ host must be a private LAN IPv4 address that is not the Hub itself."""
    try:
        ip = ipaddress.IPv4Address(raw.strip())
    except ValueError:
        raise HubActionError(422, "the DMZ host must be an IPv4 address") from None
    if (
        not ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or str(ip).endswith(".255")
        or str(ip) == hub_ip
    ):
        raise HubActionError(422, "the DMZ host must be a device on your LAN (not the Hub)")
    return str(ip)


def forward_label(m: dict) -> str:
    """A port forward in words, for the change list and the security log."""
    ext = m.get("external_port")
    end = m.get("external_port_end")
    ports = f"{ext}-{end}" if ext and end else f"{ext}" if ext else "?"
    name = (m.get("description") or "Forward")[:40]
    return f"{name} {ports}/{m.get('protocol') or 'TCP'}"


def _up(status: str | None) -> bool | None:
    if not status:
        return None
    return str(status).lower() in ("up", "connected", "enabled", "o5", "operation")


class HubStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def add(self, ts_ms: int, snap: dict) -> None:
        opt = snap.get("optical") or {}
        with self.engine.begin() as conn:
            conn.execute(
                insert(hub_stats).values(
                    ts_ms=ts_ms,
                    uptime_s=snap.get("uptime_s"),
                    wan_up=snap.get("wan_up"),
                    rx_dbm=opt.get("rx_dbm"),
                    tx_dbm=opt.get("tx_dbm"),
                    details=json.dumps(
                        {"ppp": snap.get("ppp"), "optical_status": opt.get("status")}
                    ),
                )
            )

    def history(self, start_ms: int, end_ms: int, limit: int = 5000) -> list[dict]:
        stmt = (
            select(hub_stats)
            .where(hub_stats.c.ts_ms >= start_ms, hub_stats.c.ts_ms < end_ms)
            .order_by(hub_stats.c.ts_ms)
            .limit(limit)
        )
        with self.engine.connect() as conn:
            return [
                {**dict(r._mapping), "details": json.loads(r.details or "{}")}
                for r in conn.execute(stmt)
            ]

    def purge(self, cutoff_ms: int) -> int:
        with self.engine.begin() as conn:
            return conn.execute(delete(hub_stats).where(hub_stats.c.ts_ms < cutoff_ms)).rowcount


class HubService:
    def __init__(
        self,
        store: Store,
        events: EventLog,
        hub_store: HubStore,
        secrets: SecretBox,
        *,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self.store = store
        self.events = events
        self.hub_store = hub_store
        self.secrets = secrets
        self.client_factory = client_factory or (lambda host, pw: HubClient(host, pw))
        self.last: dict | None = None
        # LAN ports with the MACs behind them: memory only, never stored or logged
        self.ports: list[dict] | None = None
        self._port_prev: dict[str, tuple[int, int | None, int | None]] = {}
        self.last_poll_ms: int | None = None
        self.last_ok_ms: int | None = None
        self.error: str | None = None
        self.paused: str | None = None
        self._failures = 0
        self._client: HubClient | None = None
        self._client_key: tuple[str, str] | None = None
        self._task: asyncio.Task | None = None
        self._down_event: int | None = None  # open "fibre/WAN down" event
        self._last_weak_ms = 0
        self.actions_on: Callable[[], bool] = lambda: False  # set by main (Hub actions switch)

    # ── configuration ────────────────────────────────────────────────────────

    def config(self) -> dict:
        c = self.store.kv_get(CONFIG_KEY, {}) or {}
        return {"host": c.get("host", ""), "enabled": bool(c.get("enabled", False))}

    def password(self) -> str | None:
        token = self.store.kv_get(PASSWORD_KEY, None)
        return self.secrets.decrypt(token) if token else None

    @property
    def configured(self) -> bool:
        return bool(self.config()["host"]) and self.store.kv_get(PASSWORD_KEY, None) is not None

    def save(self, host: str, enabled: bool, password: str | None) -> None:
        host = host.strip()
        if host != self.config()["host"] and not password:
            self.store.kv_set(PASSWORD_KEY, None)  # never reuse a password for another host
        self.store.kv_set(CONFIG_KEY, {"host": host, "enabled": enabled})
        if password:
            self.store.kv_set(PASSWORD_KEY, self.secrets.encrypt(password))
        self._failures = 0
        self.paused = None

    def forget_password(self) -> None:
        self.store.kv_set(PASSWORD_KEY, None)

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="netwatch-hub")

    def set_polling(self, enabled: bool) -> None:
        """Turn polling on or off without touching the address or the password."""
        c = self.store.kv_get(CONFIG_KEY, {}) or {}
        self.store.kv_set(CONFIG_KEY, {**c, "enabled": bool(enabled)})

    def kick(self) -> None:
        if self.config()["enabled"] and self.configured and not self.paused:
            self._kick = asyncio.create_task(self.poll(), name="netwatch-hub-kick")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self._drop()

    async def _drop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._client = None
        self._client_key = None

    async def _loop(self) -> None:
        await asyncio.sleep(10)
        while True:
            try:
                cfg = await asyncio.to_thread(self.config)
                if (
                    cfg["enabled"]
                    and not self.paused
                    and await asyncio.to_thread(lambda: self.configured)
                ):
                    await self.poll()
            except Exception:
                log.exception("Hub poll failed")
            await asyncio.sleep(POLL_S)

    # ── polling ──────────────────────────────────────────────────────────────

    async def _ensure_client(self) -> HubClient | None:
        cfg = await asyncio.to_thread(self.config)
        pw = await asyncio.to_thread(self.password)
        if not (cfg["host"] and pw):
            return None
        if self._client_key != (cfg["host"], pw):
            await self._drop()
            self._client = self.client_factory(cfg["host"], pw)
            self._client_key = (cfg["host"], pw)
        return self._client

    async def exposure(self) -> dict | None:
        """Port forwards, UPnP and DMZ from the Hub; None when the Hub isn't set up or reachable."""
        cfg = await asyncio.to_thread(self.config)
        configured = await asyncio.to_thread(lambda: self.configured)
        if not (cfg["enabled"] and configured) or self.paused:
            return None
        client = await self._ensure_client()
        if client is None:
            return None
        try:
            return await client.exposure()
        except HubError as exc:
            log.warning("Hub exposure read failed", extra={"error": str(exc)})
            return None

    async def poll(self, now_ms: int | None = None) -> bool:
        now = now_ms or int(time.time() * 1000)
        self.last_poll_ms = now
        if await asyncio.to_thread(self.password) is None:
            self.error = "the stored password cannot be decrypted; enter it again"
            return False
        await self._ensure_client()
        assert self._client is not None  # noqa: S101 - host and password are set
        try:
            snap = await self._client.snapshot()
        except HubLoginError as exc:
            self.error = str(exc)
            self._failures += 1
            if self._failures >= MAX_LOGIN_FAILURES or "refusing" in str(exc):
                self.paused = f"{self._failures} failed sign-ins"
            await self._drop()
            return False
        except HubError as exc:
            self.error = str(exc)
            log.warning("Hub poll failed", extra={"error": self.error})
            return False
        self._failures = 0
        self.error = None
        self.last_ok_ms = now
        opt, ppp = snap.get("optical") or {}, snap.get("ppp") or {}
        states = [s for s in (_up(opt.get("status")), _up(ppp.get("status"))) if s is not None]
        snap["wan_up"] = all(states) if states else None
        await asyncio.to_thread(self._apply, snap, now)
        await self._read_ports(now)
        return True

    async def _read_ports(self, now: int) -> None:
        """LAN ports and rates; a failure here never breaks the poll."""
        try:
            ports = await self._client.ports() if self._client else None
        except HubError as exc:
            log.warning("Hub ports read failed", extra={"error": str(exc)})
            ports = None
        if ports is None:
            self.ports = None
            return
        for p in ports:
            prev = self._port_prev.get(p["port"])
            sent, recv = p["bytes_sent"], p["bytes_received"]
            p["up_bps"] = p["down_bps"] = None
            if prev and now > prev[0] and None not in (sent, recv, prev[1], prev[2]):
                secs = (now - prev[0]) / 1000
                if sent >= prev[1] and recv >= prev[2]:  # a counter reset gives no rate
                    p["up_bps"] = round((sent - prev[1]) * 8 / secs)
                    p["down_bps"] = round((recv - prev[2]) * 8 / secs)
            self._port_prev[p["port"]] = (now, sent, recv)
        self.ports = ports

    def _apply(self, snap: dict, now: int) -> None:
        prev, self.last = self.last, snap
        self.hub_store.add(now, snap)
        up, opt, ppp = snap.get("uptime_s"), snap.get("optical") or {}, snap.get("ppp") or {}
        p_up = prev.get("uptime_s") if prev else None
        # A restart: uptime went backwards (or NetWatch started right after one).
        if up is not None and (
            (p_up is not None and up < p_up) or (prev is None and up < 2 * POLL_S)
        ):
            started = now - up * 1000
            was = f" after {_dur(p_up)}" if p_up else ""
            self.events.instant(
                HUB,
                "warning",
                started,
                f"Home Hub restarted{was}",
                details={"type": "hub_restart", "uptime_s": up, "previous_uptime_s": p_up},
            )
        # The internet session ended and came back while the Hub itself stayed up.
        pp_up = (prev.get("ppp") or {}).get("uptime_s") if prev else None
        if (
            ppp.get("uptime_s") is not None
            and pp_up is not None
            and up
            and p_up
            and up >= p_up
            and ppp["uptime_s"] < pp_up
        ):
            self.events.instant(
                HUB,
                "warning",
                now - ppp["uptime_s"] * 1000,
                "Bell internet session reconnected (the Hub stayed up)",
                details={
                    "type": "ppp_reconnect",
                    "last_error": ppp.get("last_error"),
                    "previous_session_s": pp_up,
                },
            )
        # Fibre / WAN down and back.
        if snap.get("wan_up") is False and self._down_event is None:
            what = "Fibre link" if _up(opt.get("status")) is False else "Internet connection"
            self._down_event = self.events.open(
                HUB,
                "critical",
                now,
                f"{what} down (reported by the Home Hub)",
                details={
                    "type": "wan_down",
                    "optical_status": opt.get("status"),
                    "ppp_status": ppp.get("status"),
                    "last_error": ppp.get("last_error"),
                },
            )
        elif snap.get("wan_up") and self._down_event is not None:
            self.events.close(self._down_event, now)
            self._down_event = None
        rx = opt.get("rx_dbm")
        if rx is not None and rx < WEAK_RX_DBM and now - self._last_weak_ms > WEAK_COOLDOWN_MS:
            self._last_weak_ms = now
            self.events.instant(
                HUB,
                "warning",
                now,
                f"Weak fibre signal: {rx} dBm",
                details={"type": "weak_signal", "rx_dbm": rx, "threshold_dbm": WEAK_RX_DBM},
            )

    # ── changes (opt-in: the hub_actions setting) ────────────────────────────

    def changes(self) -> list[dict]:
        r = self.store.kv_get(CHANGES_KEY, []) or []
        return [x for x in r if isinstance(x, dict)]

    def _record(self, entry: dict) -> None:
        self.store.kv_set(CHANGES_KEY, ([entry, *self.changes()])[:MAX_CHANGES])

    def _check_cooldown(self, setting: str, now: int) -> None:
        last = (self.store.kv_get(CHANGE_LAST_KEY, {}) or {}).get(setting)
        if isinstance(last, int) and now - last < CHANGE_COOLDOWN_MS:
            wait = (CHANGE_COOLDOWN_MS - (now - last) + 999) // 1000
            raise HubActionError(429, f"That setting was changed a moment ago; wait {wait} s")

    def _remember(self, setting: str, now: int) -> None:
        last = dict(self.store.kv_get(CHANGE_LAST_KEY, {}) or {})
        last[setting] = now
        self.store.kv_set(CHANGE_LAST_KEY, last)

    async def _writer(self) -> HubClient:
        if not self.actions_on():
            raise HubActionError(403, "Home Hub actions are turned off in Admin")
        cfg = await asyncio.to_thread(self.config)
        configured = await asyncio.to_thread(lambda: self.configured)
        if not (cfg["enabled"] and configured):
            raise HubActionError(409, "the Home Hub integration is not set up")
        client = await self._ensure_client()
        if client is None:
            raise HubActionError(409, "the Home Hub is not reachable right now")
        return client

    async def _change(
        self,
        client: HubClient,
        setting: str,
        label: str,
        writes: list[tuple[list[str], object]],
        read: Callable[[dict], object],
        expected: object,
        before: object,
        now: int,
    ) -> dict:
        """Write, read the value back, and keep a record. ``writes`` are (path forms, value): the
        forms are tried in order, once each, and the first the Hub accepts is the one recorded."""
        replies: list[str] = []
        used: list[str] = []
        sent = False
        try:
            for paths, value in writes:
                for path in paths:
                    out = await client.set_value(path, value)
                    sent = True
                    replies.append(out["reply"])
                    if out["ok"]:
                        used.append(out["path"])
                        break
                else:
                    break  # the Hub refused every form of this write: do not go on to the next
        except HubError as exc:
            replies.append(str(exc))
        try:
            after = read(await client.exposure())
        except HubError:
            after = None
        if after == expected:
            outcome = "applied"
        elif sent and replies and replies[-1] in ("XMO_REQUEST_NO_ERR", "Ok", "XMO_NO_ERR"):
            outcome = "not_applied"  # the Hub said yes but the value did not change
        else:
            outcome = "refused"
        entry = {
            "ts_ms": now,
            "setting": setting,
            "label": label,
            "outcome": outcome,
            "before": before,
            "after": after,
            "reply": ", ".join(dict.fromkeys(replies))[:200] or None,
            "path": ", ".join(used)[:200] or None,
        }
        self._record(entry)
        return entry

    async def set_upnp(self, enabled: bool, now_ms: int | None = None) -> dict:
        now = now_ms or int(time.time() * 1000)
        client = await self._writer()
        before = (await client.exposure()).get("upnp_enabled")
        if before is None:
            raise HubActionError(409, "this Hub does not report its UPnP setting")
        if before == enabled:
            return {"ts_ms": now, "setting": "upnp", "outcome": "unchanged", "before": before,
                    "after": before, "label": "UPnP", "reply": None}  # fmt: skip
        self._check_cooldown("upnp", now)
        self._remember("upnp", now)
        return await self._change(
            client,
            "upnp",
            "UPnP",
            [(_candidates(UPNP_BASE, "Enable"), enabled)],
            lambda e: e.get("upnp_enabled"),
            enabled,
            before,
            now,
        )

    async def set_dmz(self, enabled: bool, host: str | None, now_ms: int | None = None) -> dict:
        now = now_ms or int(time.time() * 1000)
        client = await self._writer()
        cfg = await asyncio.to_thread(self.config)
        if enabled:
            host = clean_dmz_host(host or "", cfg["host"])
        exp = await client.exposure()
        if not exp.get("dmz_known"):
            raise HubActionError(409, "this Hub does not report its DMZ setting")
        before = exp.get("dmz_host")
        want = host if enabled else None
        if before == want:
            return {"ts_ms": now, "setting": "dmz", "outcome": "unchanged", "before": before,
                    "after": before, "label": "DMZ", "reply": None}  # fmt: skip
        self._check_cooldown("dmz", now)
        self._remember("dmz", now)
        writes: list[tuple[list[str], object]] = []
        if enabled:
            writes.append((_candidates(DMZ_BASE, "AdvancedDMZhost"), host))
        writes.append((_candidates(DMZ_BASE, "Enable"), enabled))
        return await self._change(
            client, "dmz", "DMZ", writes, lambda e: e.get("dmz_host"), want, before, now
        )

    async def set_forward(self, uid: int, enabled: bool, now_ms: int | None = None) -> dict:
        """Turn one existing port forward on or off (addressed by its uid, never by position)."""
        now = now_ms or int(time.time() * 1000)
        client = await self._writer()
        maps = (await client.exposure()).get("port_mappings")
        if maps is None:
            raise HubActionError(409, "this Hub does not report its port forwards")
        fw = next((m for m in maps if m.get("uid") == uid), None)
        if fw is None:
            raise HubActionError(404, "that port forward no longer exists on the Hub")
        label = forward_label(fw)
        before = bool(fw["enabled"])
        if before == enabled:
            return {"ts_ms": now, "setting": "forward", "outcome": "unchanged", "before": before,
                    "after": before, "label": label, "reply": None, "path": None}  # fmt: skip
        key = f"forward:{uid}"
        self._check_cooldown(key, now)
        self._remember(key, now)
        base = "Device/NAT/PortMappings/PortMapping"
        forms = [f"{base}[@uid='{uid}']/Enable", f"{base}[@uid={uid}]/Enable"]

        def read(e: dict) -> object:
            return next(
                (bool(m["enabled"]) for m in (e.get("port_mappings") or []) if m.get("uid") == uid),
                None,
            )

        out = await self._change(
            client, "forward", label, [(forms, enabled)], read, enabled, before, now
        )
        out["uid"] = uid
        return out

    # ── test, explore, status ────────────────────────────────────────────────

    async def test(self, host: str, password: str) -> dict:
        client = self.client_factory(host, password)
        try:
            snap = await client.snapshot()
        except HubError as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            await client.aclose()
        return {"ok": True, "snapshot": snap, "method": client.method}

    async def explore(self, xpath: str) -> object:
        cfg = await asyncio.to_thread(self.config)
        pw = await asyncio.to_thread(self.password)
        if not (cfg["host"] and pw):
            raise HubError("save the Hub's address and password first")
        client = self.client_factory(cfg["host"], pw)
        try:
            return await client.explore(xpath)
        finally:
            await client.aclose()

    def state(self) -> str:
        return poll_state(
            configured=self.configured,
            enabled=self.config()["enabled"],
            paused=self.paused,
            last_ok_ms=self.last_ok_ms,
        )

    def status(self) -> dict:
        return {
            **self.config(),
            "password_set": self.store.kv_get(PASSWORD_KEY, None) is not None,
            "last_poll_ms": self.last_poll_ms,
            "last_ok_ms": self.last_ok_ms,
            "error": self.error,
            "paused": self.paused,
            "state": self.state(),
            "snapshot": self.last,
        }


def _dur(s: int | None) -> str:
    if not s:
        return "?"
    d, rem = divmod(int(s), 86400)
    h, rem = divmod(rem, 3600)
    return f"{d} d {h} h" if d else f"{h} h {rem // 60} min"
