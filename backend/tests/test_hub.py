from __future__ import annotations

import hashlib
import json
import re
import time
from urllib.parse import parse_qs, unquote

import httpx
import pytest

from netwatch.services.events import HUB, OUTAGE
from netwatch.services.hub.client import HubClient, HubError, HubLoginError, optical_dbm, redact
from netwatch.services.hub.service import HubService, HubStore
from netwatch.services.secrets import SecretBox

PASSWORD = "hub-admin-pass"


class FakeHub:
    """Speaks the Sagemcom JSON-RPC and checks every request's auth-key."""

    def __init__(self, method: str = "sha512", gui: bool = True, password: str = PASSWORD):
        self.method, self.gui, self.password = method, gui, password
        self.session, self.nonce = 0, ""
        self.uptime, self.ppp_uptime = 864_000, 50_000
        self.optical_status, self.ppp_status = "Up", "Connected"
        self.rx_raw = -19234
        self.logins = 0
        self.expire_next = False
        self.mappings = [
            {
                "uid": 1,
                "Enable": True,
                "Protocol": "TCP",
                "ExternalPort": 32400,
                "InternalPort": 32400,
                "InternalClient": "192.168.2.15",
                "Description": "Plex",
                "Creator": "USER",
            },
            {
                "uid": 2,
                "Enable": True,
                "Protocol": "UDP",
                "ExternalPort": 3074,
                "InternalPort": 3074,
                "InternalClient": "192.168.2.40",
                "Description": "Xbox (3074) UPnP",
                "Creator": "UPNP",
            },
        ]
        self.dmz = {"Enable": False, "AdvancedDMZhost": ""}
        self.upnp = True
        port = "Device/Ethernet/Interfaces/Interface[{}]"
        self.hosts = [
            {
                "PhysAddress": "AA:00:00:00:00:01",
                "Active": True,
                "Layer1Interface": port.format("PHY1"),
            },
            {
                "PhysAddress": "AA:00:00:00:00:02",
                "Active": True,
                "Layer1Interface": port.format("PHY5"),
            },
            {
                "PhysAddress": "AA:00:00:00:00:03",
                "Active": True,
                "Layer1Interface": port.format("PHY5"),
            },
            {"PhysAddress": "AA:00:00:00:00:04", "Active": False, "Layer1Interface": ""},
            {
                "PhysAddress": "AA:00:00:00:00:05",
                "Active": False,
                "Layer1Interface": port.format("PHY5"),
            },
        ]
        self.phy5_sent = 1000
        self.interfaces = [
            {
                "Alias": "PHY1",
                "Role": "LAN",
                "Status": "UP",
                "CurrentBitRate": 1000,
                "Stats": {"BytesSent": "10", "BytesReceived": "20"},
                "Diagnostics": {"CableStatus": "NORMAL"},
            },
            {"Alias": "PHY2", "Role": "LAN", "Status": "DORMANT", "CurrentBitRate": 0, "Stats": {}},
            {
                "Alias": "PHY5",
                "Role": "LAN",
                "Status": "UP",
                "CurrentBitRate": 2500,
                "Stats": {"BytesSent": "1000", "BytesReceived": "2000"},
            },
            {"Alias": "PHY6", "Role": "WAN", "Status": "DOWN", "Stats": {}},
        ]
        self.writes: list[tuple[str, object]] = []
        self.write_error: str | None = None  # the Hub refuses every write with this description
        self.write_noop = False  # says yes but changes nothing
        self.index_form = False  # accepts only the "Device[1]" form of a path
        self.forward_quoted = True  # forwards: accepts [@uid='N'] (True) or [@uid=N] (False)

    def h(self, s: str) -> str:
        f = hashlib.sha512 if self.method == "sha512" else hashlib.md5
        return f(s.encode()).hexdigest()

    def tree(self, xpath: str):
        values = {
            "Device/DeviceInfo": {
                "DeviceInfo": {
                    "ModelName": "Home Hub 4000",
                    "SoftwareVersion": "2.13.1",
                    "UpTime": self.uptime,
                }
            },
            "Device/Optical/Interfaces": [
                {
                    "uid": 1,
                    "Status": self.optical_status,
                    "OpticalSignalLevel": self.rx_raw,
                    "TransmitOpticalLevel": 2100,
                    "Stats": {"ErrorsReceived": "3"},
                }
            ],
            "Device/PPP/Interfaces": [
                {
                    "uid": 1,
                    "Enable": True,
                    "ConnectionStatus": self.ppp_status,
                    "LastChange": self.ppp_uptime,
                    "LastConnectionError": "ERROR_NONE",
                }
            ],
            "Device/IP/Interfaces": [
                {"uid": 1, "IPv4Addresses": [{"IPAddress": "192.168.2.1"}]},
                {"uid": 2, "IPv4Addresses": [{"IPAddress": "74.12.34.56"}]},
            ],
            "Device/WiFi/AccessPoints": [{"SSID": "home", "Security": {"KeyPassphrase": "s3cret"}}],
            "Device/NAT/PortMappings": self.mappings,
            "Device/Hosts/Hosts": self.hosts,
            "Device/Ethernet/Interfaces": self.interfaces,
            "Device/UPnP/Device": {"Device": {"Enable": self.upnp, "UPnPIGD": True}},
            "Device/Services/BellNetworkCfg/AdvancedDMZ": {"AdvancedDMZ": self.dmz},
        }
        return values.get(xpath)

    def write(self, xpath: str, value) -> dict:
        self.writes.append((xpath, value))
        if self.write_error:
            return {"error": {"description": self.write_error}}
        m = re.search(r"PortMapping\[@uid='?(\d+)'?\]/Enable$", xpath)
        if m:
            if ("'" in xpath) != self.forward_quoted:
                return {"error": {"description": "XMO_UNKNOWN_PATH_ERR"}}
            if not self.write_noop:
                for fw in self.mappings:
                    if fw["uid"] == int(m.group(1)):
                        fw["Enable"] = value
            return {"callbacks": [{"parameters": {}}]}
        if ("[1]" in xpath) != self.index_form:
            return {"error": {"description": "XMO_UNKNOWN_PATH_ERR"}}
        if not self.write_noop:
            if xpath.endswith("/Enable") and "UPnP" in xpath:
                self.upnp = value
            elif xpath.endswith("/Enable"):
                self.dmz["Enable"] = value
            elif xpath.endswith("AdvancedDMZhost"):
                self.dmz["AdvancedDMZhost"] = value
        return {"callbacks": [{"parameters": {}}]}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/gui/js/gui-core.js":
            if not self.gui:
                return httpx.Response(404)
            flag = 1 if self.method == "sha512" else 0
            return httpx.Response(200, text=f"gui.opt = {{GUI_ACTIVATE_SHA512ENCODE_OPT: {flag}}};")
        body = json.loads(parse_qs(req.content.decode())["req"][0])["request"]
        cred = self.h(f"admin:{self.nonce if body['session-id'] else ''}:{self.h(self.password)}")
        expect = self.h(f"{cred}:{body['id']}:{body['cnonce']}:JSON:/cgi/json-req")
        reply = lambda err, actions=None: httpx.Response(  # noqa: E731
            200, json={"reply": {"error": {"description": err}, "actions": actions or []}}
        )
        if body["auth-key"] != expect:
            return reply("XMO_AUTHENTICATION_ERR")
        action = body["actions"][0]
        if action["method"] == "logIn":
            self.logins += 1
            self.session, self.nonce = 4242, f"n{self.logins}"
            return reply(
                "XMO_REQUEST_NO_ERR",
                [{"callbacks": [{"parameters": {"id": self.session, "nonce": self.nonce}}]}],
            )
        if self.expire_next:
            self.expire_next = False
            self.session = 0
            return reply("XMO_INVALID_SESSION_ERR")
        if body["session-id"] != self.session:
            return reply("XMO_INVALID_SESSION_ERR")
        out = []
        for a in body["actions"]:
            if a["method"] == "logOut":
                out.append({"callbacks": [{"parameters": {}}]})
                continue
            if a["method"] == "setValue":
                out.append(self.write(unquote(a["xpath"]), a["parameters"]["value"]))
                continue
            v = self.tree(unquote(a["xpath"]))
            out.append(
                {
                    "error": {
                        "description": "XMO_NO_ERR" if v is not None else "XMO_UNKNOWN_PATH_ERR"
                    },
                    "callbacks": [{"parameters": {"value": v}}],
                }
            )
        return reply(
            "XMO_REQUEST_ACTION_ERR"
            if any(
                o.get("error", {}).get("description") != "XMO_NO_ERR" and "error" in o for o in out
            )
            else "XMO_REQUEST_NO_ERR",
            out,
        )


def client_for(fake, password=PASSWORD) -> HubClient:
    return HubClient("192.168.2.1", password, transport=httpx.MockTransport(fake))


# ── client ────────────────────────────────────────────────────────────────────


async def test_snapshot_with_sha512():
    fake = FakeHub("sha512")
    c = client_for(fake)
    s = await c.snapshot()
    assert c.method == "sha512" and fake.logins == 1
    assert s["model"] == "Home Hub 4000" and s["uptime_s"] == 864_000
    assert s["optical"]["rx_dbm"] == -19.23 and s["optical"]["status"] == "Up"
    assert s["optical"]["tx_dbm"] == 2.1
    assert s["ppp"]["status"] == "Connected" and s["wan_ip"] == "74.12.34.56"
    await c.aclose()


async def test_md5_firmware_without_gui_hint():
    fake = FakeHub("md5", gui=False)
    c = client_for(fake)
    assert (await c.snapshot())["uptime_s"] == 864_000 and c.method == "md5"
    await c.aclose()


async def test_wrong_password_and_reauth():
    c = client_for(FakeHub(), "nope")
    with pytest.raises(HubLoginError, match="wrong admin password"):
        await c.snapshot()
    await c.aclose()
    fake = FakeHub()
    c = client_for(fake)
    await c.snapshot()
    fake.expire_next = True
    await c.snapshot()
    assert fake.logins == 2
    await c.aclose()


async def test_exposure_reads_forwards_upnp_and_dmz():
    fake = FakeHub()
    c = client_for(fake)
    e = await c.exposure()
    assert e["upnp_enabled"] is True and e["dmz_host"] is None and e["dmz_known"]
    plex, xbox = e["port_mappings"]
    assert plex["origin"] == "manual" and plex["internal_ip"] == "192.168.2.15"
    assert (plex["uid"], xbox["uid"]) == (1, 2)
    assert xbox["origin"] == "upnp" and xbox["protocol"] == "UDP"
    fake.dmz = {"Enable": True, "AdvancedDMZhost": "192.168.2.50"}
    assert (await c.exposure())["dmz_host"] == "192.168.2.50"
    await c.aclose()


async def test_ports_show_link_state_and_the_active_hosts_behind_each():
    c = client_for(FakeHub())
    ports = {p["port"]: p for p in await c.ports()}
    assert set(ports) == {"PHY1", "PHY2", "PHY5"}  # the WAN row is not a LAN port
    assert ports["PHY1"]["macs"] == ["aa:00:00:00:00:01"] and ports["PHY1"]["cable"] == "NORMAL"
    assert ports["PHY5"]["up"] and ports["PHY5"]["bit_rate"] == 2500
    assert ports["PHY5"]["macs"] == ["aa:00:00:00:00:02", "aa:00:00:00:00:03"]  # inactive ignored
    assert not ports["PHY2"]["up"] and ports["PHY2"]["macs"] == []
    await c.aclose()


async def test_port_rates_come_from_counter_deltas_and_a_reset_gives_none(svc):
    f, now = svc.fake, 2_000_000_000_000
    await svc.poll(now)
    p5 = {p["port"]: p for p in svc.ports}["PHY5"]
    assert p5["up_bps"] is None  # first read has nothing to compare with
    f.interfaces[2]["Stats"] = {"BytesSent": "7600", "BytesReceived": "2000"}
    await svc.poll(now + 60_000)
    p5 = {p["port"]: p for p in svc.ports}["PHY5"]
    assert p5["up_bps"] == 880 and p5["down_bps"] == 0  # 6600 bytes in 60 s
    f.interfaces[2]["Stats"] = {"BytesSent": "5", "BytesReceived": "5"}
    await svc.poll(now + 120_000)
    assert {p["port"]: p for p in svc.ports}["PHY5"]["up_bps"] is None


async def test_a_failed_ports_read_never_breaks_the_poll(svc):
    svc.fake.hosts = None
    svc.fake.interfaces = None
    assert await svc.poll(2_000_000_000_000)


async def test_explore_hides_secrets():
    c = client_for(FakeHub())
    v = await c.explore("Device/WiFi/AccessPoints")
    assert v[0]["Security"]["KeyPassphrase"] == "••••" and v[0]["SSID"] == "home"
    assert await c.explore("Device/Nope") is None
    await c.aclose()


def test_optical_units():
    assert optical_dbm(-19234) == -19.23  # TR-181 thousandths
    assert optical_dbm(-19.5) == -19.5  # already dBm
    assert optical_dbm(120) == pytest.approx(-19.21, abs=0.01)  # 0.1 µW
    assert optical_dbm(2100, tx=True) == 2.1 and optical_dbm(2.5, tx=True) == 2.5
    assert optical_dbm(15849, tx=True) == pytest.approx(2.0, abs=0.01)  # 0.1 µW
    assert optical_dbm(0) is None and optical_dbm("x") is None and optical_dbm(-127500) is None
    assert redact({"PreSharedKey": "x", "Name": "y", "Sub": [{"Password": "z"}]}) == {
        "PreSharedKey": "••••",
        "Name": "y",
        "Sub": [{"Password": "••••"}],
    }


# ── service ───────────────────────────────────────────────────────────────────


@pytest.fixture
def svc(store, tmp_path):
    from netwatch.services.events import EventLog

    fake = FakeHub()
    s = HubService(
        store,
        EventLog(store.engine),
        HubStore(store.engine),
        SecretBox(tmp_path / "data"),
        client_factory=lambda h, p: client_for(fake, p),
    )
    s.save("192.168.2.1", True, PASSWORD)
    s.fake = fake
    return s


def hub_events(svc):
    return svc.events.list(0, 10**13, kinds=[HUB])


async def test_restart_link_down_reconnect_and_weak_signal(svc):
    f, now = svc.fake, 2_000_000_000_000
    assert await svc.poll(now)
    f.uptime, f.ppp_uptime = 864_060, 50_060
    await svc.poll(now + 60_000)
    assert hub_events(svc) == []
    f.uptime, f.ppp_uptime = 864_120, 20  # session restarted, Hub stayed up
    await svc.poll(now + 120_000)
    f.optical_status, f.ppp_status = "Down", "Disconnected"
    await svc.poll(now + 180_000)
    f.optical_status, f.ppp_status = "Up", "Connected"
    f.uptime, f.ppp_uptime = 45, 30  # and then the Hub restarted
    f.rx_raw = -27800
    await svc.poll(now + 240_000)
    by = {e["details"]["type"]: e for e in hub_events(svc)}
    assert by["ppp_reconnect"]["start_ms"] == now + 120_000 - 20_000
    assert (
        "Fibre link down" in by["wan_down"]["title"] and by["wan_down"]["end_ms"] == now + 240_000
    )
    assert by["hub_restart"]["start_ms"] == now + 240_000 - 45_000
    assert "after 10 d 0 h" in by["hub_restart"]["title"]
    assert by["weak_signal"]["details"]["rx_dbm"] == -27.8
    assert len(svc.hub_store.history(0, 10**13)) == 5


async def test_sign_in_failures_pause_polling(svc):
    svc.fake.password = "changed-on-the-hub"
    for _ in range(3):
        assert not await svc.poll()
    assert svc.paused and "wrong admin password" in svc.error
    svc.save("192.168.2.1", True, "changed-on-the-hub")
    assert svc.paused is None


# ── API, diagnosis, report ────────────────────────────────────────────────────


def test_admin_api(client):
    st = client.app.state
    fake = FakeHub()
    st.hub.client_factory = lambda h, p: client_for(fake, p)
    assert (
        client.put("/api/admin/hub", json={"host": "8.8.8.8", "enabled": True}).status_code == 422
    )
    r = client.post("/api/admin/hub/test", json={"host": "192.168.2.1", "password": PASSWORD})
    assert r.json()["ok"] and r.json()["snapshot"]["optical"]["rx_dbm"] == -19.23
    r = client.put(
        "/api/admin/hub", json={"host": "192.168.2.1", "enabled": True, "password": PASSWORD}
    )
    assert r.json()["password_set"] and PASSWORD not in r.text
    assert r.json()["state"] in ("waiting", "ok")
    r = client.put("/api/admin/hub", json={"host": "192.168.2.1", "enabled": False})
    assert r.json()["state"] == "not_polling"
    assert client.post("/api/admin/hub/test", json={"host": "192.168.2.9"}).status_code == 422
    r = client.post("/api/admin/hub/explore", json={"xpath": "Device/WiFi/AccessPoints"})
    assert r.json()["value"][0]["Security"]["KeyPassphrase"] == "••••"
    assert client.post("/api/admin/hub/explore", json={"xpath": "../etc"}).status_code == 422
    client.portal.call(st.hub.poll)
    g = client.get("/api/map").json()
    hub = next(n for n in g["nodes"] if n["id"] == "hub")
    assert hub["info"]["model"] == "Home Hub 4000" and hub["info"]["rx_dbm"] == -19.23


def test_diagnosis_and_report_use_hub_evidence(client):
    from .conftest import make_target

    st = client.app.state
    cf = make_target(st.store, name="Cloudflare", host="1.1.1.1", group="public")
    goog = make_target(st.store, name="Google", host="8.8.8.8", group="public")
    start = int(time.time() * 1000) - 600_000
    for t in (cf, goog):
        st.events.open(
            OUTAGE,
            "critical",
            start,
            f"{t['name']} unreachable",
            target_id=t["id"],
            end_ms=start + 120_000,
        )
    st.events.instant(
        HUB,
        "warning",
        start - 20_000,
        "Home Hub restarted after 3 d 2 h",
        details={"type": "hub_restart"},
    )
    inc = client.get("/api/diagnosis").json()["incidents"][0]
    assert inc["causes"][0]["id"] == "hub_restart_confirmed"
    assert inc["hub_events"][0]["type"] == "hub_restart"
    st.hub_store.add(start, {"uptime_s": 10, "optical": {"rx_dbm": -20.5}})
    rep = client.get(f"/api/report?start={start // 1000 - 60}").json()
    assert rep["line"]["hub_restarts"] == 1 and rep["line"]["rx_dbm_min"] == -20.5
    assert "Home Hub restarts: 1" in rep["markdown"]
    assert HubError


# ── changes (UPnP and DMZ) ────────────────────────────────────────────────────

UPNP = "Device/UPnP/Device/Enable"


@pytest.mark.parametrize(
    "path",
    [
        "Device/WiFi/AccessPoints/Security/KeyPassphrase",
        "Device/DeviceInfo/Reboot",
        "Device/UPnP/Device/Enable%2e",
        "Device/NAT/PortMappings/Enable",
        "Device/Services/BellNetworkCfg/AdvancedDMZ/Password",
        "Device/UPnP/Device/../DeviceInfo/Enable",
        "Device/UPnP/Device/UPnPIGD",
        "Device/ManagementServer/Enable",
        "UPnP/Device/Enable",
        "Device/NAT/PortMappings/PortMapping[@uid='1']/InternalClient",
        "Device/NAT/PortMappings/PortMapping[@uid='1']/ExternalPort",
        "Device/NAT/PortMappings/PortMapping[1]/Enable",
        "Device/NAT/PortMappings/PortMapping[@uid='x']/Enable",
        "Device/NAT/PortMappings/PortMapping[@uid='1']/Enable/extra",
        "Device/NAT/PortMappings/PortMapping/Enable",
    ],
)
async def test_client_refuses_to_write_anything_but_upnp_and_dmz(path):
    fake = FakeHub()
    c = client_for(fake)
    with pytest.raises(HubError, match="may only change"):
        await c.set_value(path, True)
    assert fake.writes == []
    await c.aclose()


async def test_client_set_value_sends_once_and_reports_the_reply():
    fake = FakeHub()
    c = client_for(fake)
    out = await c.set_value(UPNP, False)
    assert out["ok"] and out["reply"] == "XMO_NO_ERR" and fake.writes == [(UPNP, False)]
    fake.write_error = "XMO_NOT_WRITABLE_ERR"
    out = await c.set_value(UPNP, True)
    assert not out["ok"] and out["reply"] == "XMO_NOT_WRITABLE_ERR" and len(fake.writes) == 2
    await c.aclose()


async def test_client_set_value_signs_in_again_only_when_the_session_expired():
    fake = FakeHub()
    c = client_for(fake)
    await c.snapshot()
    fake.expire_next = True
    out = await c.set_value(UPNP, False)
    assert out["ok"] and fake.logins == 2 and fake.writes == [(UPNP, False)]
    await c.aclose()


async def test_client_never_resends_a_write_that_timed_out():
    fake = FakeHub()
    sent = []

    def handler(req: httpx.Request):
        if req.url.path.endswith("json-req"):
            body = json.loads(parse_qs(req.content.decode())["req"][0])["request"]
            if body["actions"][0]["method"] == "setValue":
                sent.append(1)
                raise httpx.ReadTimeout("slow", request=req)
        return fake(req)

    c = HubClient("192.168.2.1", PASSWORD, transport=httpx.MockTransport(handler))
    with pytest.raises(HubError, match="did not answer"):
        await c.set_value(UPNP, False)
    assert sent == [1]
    await c.aclose()


@pytest.fixture
def acting(svc):
    svc.actions_on = lambda: True
    return svc


async def test_upnp_change_is_read_back_recorded_and_rate_limited(acting):
    from netwatch.services.hub.service import HubActionError

    f, now = acting.fake, 3_000_000_000_000
    out = await acting.set_upnp(False, now)
    assert out["outcome"] == "applied" and (out["before"], out["after"]) == (True, False)
    assert f.upnp is False and acting.changes()[0]["setting"] == "upnp"
    assert (await acting.set_upnp(False, now + 1000))["outcome"] == "unchanged"  # nothing to do
    with pytest.raises(HubActionError) as e:
        await acting.set_upnp(True, now + 5000)
    assert e.value.status == 429
    out = await acting.set_upnp(True, now + 61_000)
    assert out["outcome"] == "applied" and f.upnp is True


async def test_a_write_the_hub_accepts_but_ignores_is_not_applied(acting):
    acting.fake.write_noop = True
    out = await acting.set_upnp(False, 3_000_000_000_000)
    assert out["outcome"] == "not_applied" and acting.fake.upnp is True


async def test_a_write_the_hub_refuses_is_refused_and_tries_the_next_form_only_once(acting):
    acting.fake.write_error = "XMO_NOT_WRITABLE_ERR"
    out = await acting.set_upnp(False, 3_000_000_000_000)
    assert out["outcome"] == "refused" and "XMO_NOT_WRITABLE_ERR" in out["reply"]
    assert [w[0] for w in acting.fake.writes] == [UPNP, "Device/UPnP/Device[1]/Enable"]


async def test_the_indexed_path_form_is_found_when_the_plain_one_is_unknown(acting):
    acting.fake.index_form = True
    out = await acting.set_upnp(False, 3_000_000_000_000)
    assert out["outcome"] == "applied" and acting.fake.upnp is False
    assert [w[0] for w in acting.fake.writes] == [UPNP, "Device/UPnP/Device[1]/Enable"]


async def test_dmz_needs_a_lan_host_and_is_turned_on_and_off(acting):
    from netwatch.services.hub.service import HubActionError

    f, now = acting.fake, 3_000_000_000_000
    for bad in ("", "8.8.8.8", "192.168.2.1", "127.0.0.1", "192.168.2.255", "nonsense"):
        with pytest.raises(HubActionError) as e:
            await acting.set_dmz(True, bad, now)
        assert e.value.status == 422
    assert f.writes == []
    out = await acting.set_dmz(True, "192.168.2.15", now)
    assert out["outcome"] == "applied" and f.dmz == {
        "Enable": True,
        "AdvancedDMZhost": "192.168.2.15",
    }
    assert [w[1] for w in f.writes] == ["192.168.2.15", True]  # address first, then the switch
    out = await acting.set_dmz(False, None, now + 61_000)
    assert out["outcome"] == "applied" and f.dmz["Enable"] is False


async def test_changes_are_refused_when_hub_actions_are_off(svc):
    from netwatch.services.hub.service import HubActionError

    with pytest.raises(HubActionError) as e:
        await svc.set_upnp(False)
    assert e.value.status == 403 and svc.fake.writes == []


def test_hub_change_api_guards_and_security_log(client):
    from .conftest import CSRF  # noqa: F401

    st = client.app.state
    fake = FakeHub()
    st.hub.client_factory = lambda h, p: client_for(fake, p)
    client.put(
        "/api/admin/hub", json={"host": "192.168.2.1", "enabled": True, "password": PASSWORD}
    )
    assert client.get("/api/admin/hub/changes").json() == {"actions": False, "changes": []}
    r = client.put("/api/admin/hub/upnp", json={"enabled": False})
    assert r.status_code == 403 and "turned off" in r.text and fake.writes == []
    client.put("/api/admin/settings", json={"changes": {"hub_actions": True}})
    assert (
        client.put(
            "/api/admin/hub/upnp", json={"enabled": False}, headers={"X-Requested-With": ""}
        ).status_code
        == 403
    )
    assert client.put("/api/admin/hub/upnp", json={"enabled": False, "x": 1}).status_code == 422
    r = client.put("/api/admin/hub/upnp", json={"enabled": False})
    assert r.status_code == 200 and r.json()["outcome"] == "applied" and fake.upnp is False
    r = client.put("/api/admin/hub/dmz", json={"enabled": True, "host": "8.8.8.8"})
    assert r.status_code == 422 and "LAN" in r.text
    r = client.put("/api/admin/hub/dmz", json={"enabled": True, "host": "192.168.2.15"})
    assert r.status_code == 200 and fake.dmz["AdvancedDMZhost"] == "192.168.2.15"
    got = client.get("/api/admin/hub/changes").json()
    assert got["actions"] is True and [c["setting"] for c in got["changes"]] == ["dmz", "upnp"]
    log = [e["title"] for e in st.events.list(0, 10**14, kinds=["security"])]
    assert any(t.startswith("Home Hub: changed UPnP True to False") for t in log)
    assert any("DMZ" in t and "refused" in t for t in log)
    assert PASSWORD not in json.dumps(log)


# ── port forwards on and off ──────────────────────────────────────────────────

PLEX = "Device/NAT/PortMappings/PortMapping[@uid='1']/Enable"


def test_the_forward_switch_paths_are_allowed_and_nothing_nearby_is():
    from netwatch.services.hub.client import check_write_path

    for ok in (PLEX, "Device/NAT/PortMappings/PortMapping[@uid=12]/Enable"):
        assert check_write_path(ok) == ok


async def test_a_forward_is_turned_off_and_on_with_the_form_the_hub_accepts(acting):
    from netwatch.services.hub.service import HubActionError

    f, now = acting.fake, 3_000_000_000_000
    out = await acting.set_forward(1, False, now)
    assert out["outcome"] == "applied" and out["label"] == "Plex 32400/TCP"
    assert (out["before"], out["after"]) == (True, False) and out["path"] == PLEX
    assert f.mappings[0]["Enable"] is False and f.mappings[1]["Enable"] is True  # only that one
    assert acting.changes()[0]["setting"] == "forward"
    assert (await acting.set_forward(1, False, now + 1000))["outcome"] == "unchanged"
    with pytest.raises(HubActionError) as e:
        await acting.set_forward(1, True, now + 5000)
    assert e.value.status == 429
    assert (await acting.set_forward(2, False, now + 5000))["outcome"] == "applied"  # its own limit
    assert (await acting.set_forward(1, True, now + 61_000))["outcome"] == "applied"


async def test_a_forward_falls_back_to_the_unquoted_form_once(acting):
    acting.fake.forward_quoted = False
    out = await acting.set_forward(1, False, 3_000_000_000_000)
    assert out["outcome"] == "applied"
    assert [w[0] for w in acting.fake.writes] == [
        PLEX,
        "Device/NAT/PortMappings/PortMapping[@uid=1]/Enable",
    ]
    assert out["path"].endswith("[@uid=1]/Enable")


async def test_a_forward_the_hub_ignores_or_refuses_is_reported(acting):
    acting.fake.write_noop = True
    assert (await acting.set_forward(1, False, 3_000_000_000_000))["outcome"] == "not_applied"
    acting.fake.write_noop = False
    acting.fake.write_error = "XMO_NOT_WRITABLE_ERR"
    out = await acting.set_forward(2, False, 3_000_000_000_000)
    assert out["outcome"] == "refused" and "XMO_NOT_WRITABLE_ERR" in out["reply"]
    assert acting.fake.mappings[1]["Enable"] is True


async def test_an_unknown_forward_is_not_found_and_actions_off_is_refused(acting):
    from netwatch.services.hub.service import HubActionError

    with pytest.raises(HubActionError) as e:
        await acting.set_forward(99, False, 3_000_000_000_000)
    assert e.value.status == 404 and acting.fake.writes == []
    acting.actions_on = lambda: False
    with pytest.raises(HubActionError) as e:
        await acting.set_forward(1, False)
    assert e.value.status == 403


def test_forward_api_guards_and_security_log(client):
    st = client.app.state
    fake = FakeHub()
    st.hub.client_factory = lambda h, p: client_for(fake, p)
    client.put(
        "/api/admin/hub", json={"host": "192.168.2.1", "enabled": True, "password": PASSWORD}
    )
    url = "/api/admin/hub/forward/1"
    r = client.put(url, json={"enabled": False})
    assert r.status_code == 403 and fake.writes == []
    client.put("/api/admin/settings", json={"changes": {"hub_actions": True}})
    assert (
        client.put(url, json={"enabled": False}, headers={"X-Requested-With": ""}).status_code
        == 403
    )
    assert client.put(url, json={"enabled": False, "x": 1}).status_code == 422
    assert client.put("/api/admin/hub/forward/0", json={"enabled": False}).status_code == 404
    assert client.put("/api/admin/hub/forward/99", json={"enabled": False}).status_code == 404
    r = client.put(url, json={"enabled": False})
    assert r.status_code == 200 and r.json()["outcome"] == "applied"
    assert fake.mappings[0]["Enable"] is False
    log = [e["title"] for e in st.events.list(0, 10**14, kinds=["security"])]
    assert "Home Hub: Plex 32400/TCP turned off" in log
    assert PASSWORD not in json.dumps(log)
