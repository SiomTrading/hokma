"""The NinjaTrader 8 card routes (SPEC-038 point 5): token guard, login/logout, status shape,
with fake collaborators and a fake zip in a temp folder."""
import json
import logging
import sys
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dbsupport import env  # noqa: F401  (fixture)
from test_broker_schwab_accounts import keys  # noqa: F401  (fixture)

from hokma.broker import nt8_api
from hokma.market.cache import RateLimiter
from hokma.rpc.ws import SESSION_TOKEN

AUTH = {"X-Hokma-Token": SESSION_TOKEN}
OS = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
SECRET_PASSWORD = "p4ss-w0rd-never-logged"


class PortalError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message)
        self.code = code


class FakePass:
    def __init__(self) -> None:
        self.state = "no_session"
        self.calls: list[tuple] = []
        self.error: Exception | None = None
        self.expires: float | None = None
        self.session = False
        self.boom = False
        self.sync_login = False
        self.login_thread: int | None = None

    def has_session(self) -> bool:
        if self.boom:
            raise RuntimeError("store unavailable")
        return self.session

    def current_activation(self):
        if self.boom:
            raise RuntimeError("store unavailable")
        return None if self.expires is None else type("Activation", (), {"exp": self.expires})()

    def __getattribute__(self, name):
        if name == "login" and object.__getattribute__(self, "sync_login"):
            return object.__getattribute__(self, "_sync_login")
        return object.__getattribute__(self, name)

    def _sync_login(self, email: str, password: str) -> None:
        self.login_thread = threading.get_ident()
        time.sleep(0.01)  # a blocking call: on the loop it would stall every request
        self.state = "active"

    async def login(self, email: str, password: str) -> None:
        self.calls.append((email, password))
        if self.error:
            raise self.error
        self.state = "active"

    def logout(self) -> None:
        self.state = "no_session"

    def membership(self) -> str:
        return self.state


class FakeBridge:
    def __init__(self) -> None:
        self.status = {"connected": False, "version": None, "accounts": 0, "last_data_age_s": None, "teams": [], "outdated": False, "blocked": None}

    def addon_status(self) -> dict:
        return self.status


@pytest.fixture
def card(monkeypatch):
    portal, bridge = FakePass(), FakeBridge()
    monkeypatch.setattr(nt8_api, "_pass", lambda: portal)
    monkeypatch.setattr(nt8_api, "_bridge", lambda: bridge)
    monkeypatch.setattr(nt8_api, "_logins", RateLimiter(limit=10, window=60.0))
    monkeypatch.setattr(nt8_api, "_local_ips", lambda: [])
    app = FastAPI()
    app.include_router(nt8_api.router)
    return TestClient(app), portal, bridge

NET = {"allow_others": False, "ips": [], "listening": False, "listen_error": None, "port": None, "local_ips": [], "rejected": 0, "last_ip": None, "blocked_ips": []}


def test_every_route_needs_the_session_token(card):
    client, *_ = card
    assert client.get("/api/nt8/status").status_code == 401
    assert client.post("/api/nt8/portal/login", json={"email": "a@b.co", "password": "x"}).status_code == 401
    assert client.post("/api/nt8/portal/logout").status_code == 401


def test_status_without_session_and_without_addon(card):
    client, *_ = card
    assert client.get("/api/nt8/status", headers=AUTH).json() == {
        "membership": "no_session", "activation_expires_at": None, "addon": {"connected": False, "version": None, "outdated": False},
        "teams": [], "network": NET, "accounts": 0, "last_data_age_s": None, "platform": "via NinjaTrader 8", "os": OS}


def test_status_reports_membership_addon_accounts_and_age(card):
    client, portal, bridge = card
    portal.state = "active"
    bridge.status = {"connected": True, "version": "1.0.0", "accounts": 3, "last_data_age_s": 2}
    portal.expires = 1_800_000_000.0
    assert client.get("/api/nt8/status", headers=AUTH).json() == {
        "membership": "active", "activation_expires_at": "2027-01-15T08:00:00Z", "addon": {"connected": True, "version": "1.0.0", "outdated": False},
        "teams": [], "network": NET, "accounts": 3, "last_data_age_s": 2, "platform": "via NinjaTrader 8", "os": OS}


def test_status_has_the_count_of_accounts_and_never_a_list_of_them(card):
    client, portal, bridge = card
    portal.state = "active"
    team = {"id": "k1", "name": "NinjaTrader 1", "connected": True, "accounts": 2, "account_masks": ["\u2022\u2022\u2022\u20224821"]}
    bridge.status = {"connected": True, "version": "2.0.1", "accounts": 2, "account_masks": ["Sim101-DEMO4821", "\u2022\u2022\u2022\u20220937"], "teams": [team], "last_data_age_s": 1}
    body = client.get("/api/nt8/status", headers=AUTH).json()
    assert body["accounts"] == 2 and "account_masks" not in body and body["teams"][0]["accounts"] == 2 and "account_masks" not in body["teams"][0]
    assert "Sim101" not in json.dumps(body) and "4821" not in json.dumps(body)


def test_a_portal_session_without_activation_is_expired(card):
    client, portal, *_ = card
    portal.session = True
    answer = client.get("/api/nt8/status", headers=AUTH).json()
    assert answer["membership"] == "expired" and answer["activation_expires_at"] is None


def test_the_status_never_says_when_the_portal_is_asked_again_and_there_is_no_retry_route(card):
    client, portal, *_ = card
    portal.session, portal.state = True, "no_membership"
    answer = client.get("/api/nt8/status", headers=AUTH).json()
    assert answer["membership"] == "no_membership" and "next_attempt_at" not in answer
    assert client.post("/api/nt8/portal/retry", headers=AUTH).status_code in (404, 405)


def test_a_blocked_or_outdated_addon_is_blocked_and_says_outdated(card):
    client, portal, bridge = card
    portal.state = "active"
    bridge.status.update(connected=True, version="0.9.0", outdated=True)
    answer = client.get("/api/nt8/status", headers=AUTH).json()
    assert answer["membership"] == "blocked" and answer["addon"]["outdated"] is True and answer["activation_expires_at"] is None
    bridge.status.update(outdated=False, blocked="revoked")
    assert client.get("/api/nt8/status", headers=AUTH).json()["membership"] == "blocked"


def test_a_failing_optional_read_never_breaks_the_status(card):
    client, portal, *_ = card
    portal.state = "active"
    portal.boom = True
    answer = client.get("/api/nt8/status", headers=AUTH).json()
    assert answer["membership"] == "active" and answer["activation_expires_at"] is None


def test_the_blocking_portal_login_runs_in_a_worker_thread_not_on_the_loop(card):
    client, portal, *_ = card
    portal.sync_login = True
    answer = client.post("/api/nt8/portal/login", headers=AUTH, json={"email": "a@b.co", "password": "x"})
    assert answer.status_code == 200
    assert portal.login_thread != threading.get_ident() and portal.login_thread is not None


def test_an_unknown_membership_value_is_shown_as_no_session(card):
    client, portal, *_ = card
    portal.state = "weird"
    assert client.get("/api/nt8/status", headers=AUTH).json()["membership"] == "no_session"


def test_login_then_logout(card):
    client, portal, *_ = card
    answer = client.post("/api/nt8/portal/login", headers=AUTH, json={"email": " me@x.co ", "password": SECRET_PASSWORD})
    assert answer.json() == {"status": "ok"}
    assert portal.calls == [("me@x.co", SECRET_PASSWORD)]
    assert client.get("/api/nt8/status", headers=AUTH).json()["membership"] == "active"
    assert client.post("/api/nt8/portal/logout", headers=AUTH).json() == {"status": "ok"}
    assert client.get("/api/nt8/status", headers=AUTH).json()["membership"] == "no_session"


def test_login_rejects_bad_bodies(card):
    client, *_ = card
    for body in ({}, {"email": "a@b.co"}, {"email": "", "password": "x"}, {"email": 3, "password": "x"}):
        assert client.post("/api/nt8/portal/login", headers=AUTH, json=body).status_code == 400
    assert client.post("/api/nt8/portal/login", headers=AUTH, content=b"not json").status_code == 400
    assert client.post("/api/nt8/portal/login", headers=AUTH, content=b"[1]").status_code == 400
    assert client.post("/api/nt8/portal/login", headers=AUTH, content=b"x" * 5000).status_code == 413


def test_login_failures_never_echo_or_log_the_password(card, caplog):
    client, portal, *_ = card
    portal.error = PortalError("invalid_credentials", "bad " + SECRET_PASSWORD)
    with caplog.at_level(logging.DEBUG):
        wrong = client.post("/api/nt8/portal/login", headers=AUTH, json={"email": "a@b.co", "password": SECRET_PASSWORD})
        portal.error = RuntimeError("boom " + SECRET_PASSWORD)
        down = client.post("/api/nt8/portal/login", headers=AUTH, json={"email": "a@b.co", "password": SECRET_PASSWORD})
    assert wrong.status_code == 403 and wrong.json()["detail"]["code"] == "invalid_credentials"
    assert down.status_code == 502 and down.json()["detail"]["code"] == "portal_unreachable"
    assert SECRET_PASSWORD not in wrong.text + down.text
    assert SECRET_PASSWORD not in caplog.text


def test_login_is_rate_limited(card):
    client, *_ = card
    codes = [client.post("/api/nt8/portal/login", headers=AUTH, json={"email": "a@b.co", "password": "x"}).status_code for _ in range(11)]
    assert codes == [200] * 10 + [429]


def test_the_router_is_mounted_in_the_app():
    from hokma.core.app import create_app

    paths = {route.path for route in create_app().routes}
    assert {"/api/nt8/status", "/api/nt8/portal/login", "/api/nt8/portal/logout"} <= paths


def test_status_reads_the_activation_through_the_real_pass_module(monkeypatch):
    """No fake `_pass`: the module functions go to `nt8_pass.service()`, whose `has_session` and `current_activation` make no call."""
    from hokma.broker import nt8_pass

    class Service:
        def membership(self) -> str:
            return "active"

        def has_session(self) -> bool:
            return True

        def current_activation(self):
            return type("Activation", (), {"exp": 1_800_000_000.0})()

    nt8_pass.set_service(Service())
    try:
        monkeypatch.setattr(nt8_api, "_bridge", lambda: FakeBridge())
        app = FastAPI()
        app.include_router(nt8_api.router)
        body = TestClient(app).get("/api/nt8/status", headers=AUTH).json()
    finally:
        nt8_pass.set_service(None)
    assert body["membership"] == "active" and body["activation_expires_at"] == "2027-01-15T08:00:00Z"


# ---------------------------------------------------------------------------------------------------- the tokens and the network (SPEC-041)


@pytest.fixture
def real_bridge(keys, monkeypatch):
    """The routes of the tokens and of the network against a real bridge on a store in memory."""
    from hokma.broker import nt8_bridge
    from hokma.broker.nt8_bridge import Nt8Bridge
    from nt8_support import MID, Clock, Portal
    from hokma.broker.nt8_pass import PassService

    clock = Clock()
    bridge = Nt8Bridge(PassService(transport=Portal(), store=keys, machine=lambda: MID, clock=clock), None, clock=clock, port=0)
    nt8_bridge.set_bridge(bridge)
    monkeypatch.setattr(nt8_api, "_local_ips", lambda: ["192.168.1.30"])
    app = FastAPI()
    app.include_router(nt8_api.router)
    yield TestClient(app), bridge
    nt8_bridge.set_bridge(None)


def test_the_token_routes_need_the_session_token(real_bridge):
    client, _ = real_bridge
    assert client.get("/api/nt8/tokens").status_code == 401
    assert client.post("/api/nt8/tokens", json={}).status_code == 401
    assert client.delete("/api/nt8/tokens/abc").status_code == 401
    assert client.get("/api/nt8/network").status_code == 401
    assert client.put("/api/nt8/network", json={"allow_others": True, "ips": []}).status_code == 401


def test_a_token_is_given_once_and_the_list_never_shows_it(real_bridge):
    client, bridge = real_bridge
    made = client.post("/api/nt8/tokens", json={"name": "Parallels"}, headers=AUTH)
    assert made.status_code == 200
    body = made.json()
    assert set(body) == {"id", "name", "last4", "created_at", "token"} and body["name"] == "Parallels" and body["token"].startswith("hk3_") and body["last4"] == body["token"][-4:]
    listed = client.get("/api/nt8/tokens", headers=AUTH).json()
    assert [t["id"] for t in listed["tokens"]] == [body["id"]] and body["token"] not in json.dumps(listed) and "tk" not in json.dumps(listed)
    default = client.post("/api/nt8/tokens", json={}, headers=AUTH).json()
    assert default["name"] == "NinjaTrader 1"


def test_a_token_name_that_is_taken_or_odd_is_refused(real_bridge):
    client, _ = real_bridge
    assert client.post("/api/nt8/tokens", json={"name": "PC"}, headers=AUTH).status_code == 200
    taken = client.post("/api/nt8/tokens", json={"name": "pc"}, headers=AUTH)
    assert taken.status_code == 409 and taken.json()["detail"]["code"] == "name_taken"
    assert client.post("/api/nt8/tokens", json={"name": "x" * 50}, headers=AUTH).json()["detail"]["code"] == "bad_name"
    assert client.post("/api/nt8/tokens", json={"name": 5}, headers=AUTH).json()["detail"]["code"] == "bad_name"


def test_revoking_a_token_removes_it_and_a_second_time_is_a_404(real_bridge):
    client, _ = real_bridge
    kid = client.post("/api/nt8/tokens", json={"name": "PC"}, headers=AUTH).json()["id"]
    assert client.delete(f"/api/nt8/tokens/{kid}", headers=AUTH).json() == {"status": "ok"}
    assert client.get("/api/nt8/tokens", headers=AUTH).json() == {"tokens": []}
    assert client.delete(f"/api/nt8/tokens/{kid}", headers=AUTH).status_code == 404


def test_the_network_settings_are_read_changed_and_checked(real_bridge):
    client, bridge = real_bridge
    first = client.get("/api/nt8/network", headers=AUTH).json()
    assert first["allow_others"] is False and first["ips"] == [] and first["local_ips"] == ["192.168.1.30"] and first["rejected"] == 0
    changed = client.put("/api/nt8/network", json={"allow_others": True, "ips": ["192.168.1.20", "192.168.1.20"]}, headers=AUTH)
    assert changed.status_code == 200 and changed.json()["allow_others"] is True and changed.json()["ips"] == ["192.168.1.20"]
    assert bridge.net.allows("192.168.1.20") and client.get("/api/nt8/network", headers=AUTH).json()["ips"] == ["192.168.1.20"]
    assert client.put("/api/nt8/network", json={"allow_others": True, "ips": ["banana"]}, headers=AUTH).json()["detail"]["code"] == "bad_ips"
    assert client.put("/api/nt8/network", json={"allow_others": "yes", "ips": []}, headers=AUTH).status_code == 400
    assert client.put("/api/nt8/network", json={"allow_others": False, "ips": []}, headers=AUTH).json()["allow_others"] is False
    assert not bridge.net.allows("192.168.1.20")


def test_the_status_lists_the_teams_with_their_state(real_bridge):
    client, bridge = real_bridge
    bridge.tokens.create("Mac VM")
    body = client.get("/api/nt8/status", headers=AUTH).json()
    assert [t["name"] for t in body["teams"]] == ["Mac VM"] and body["teams"][0]["connected"] is False and body["teams"][0]["accounts"] == 0
    assert "tk" not in json.dumps(body) and "paired" not in body
