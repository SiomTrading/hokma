"""The NinjaTrader 8 card routes (SPEC-038 point 5): token guard, login/logout, status shape and the AddOn download,
with fake collaborators and a fake zip in a temp folder."""
import logging
import sys
import threading
import time
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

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
        self.next_at: float | None = None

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

    def next_attempt_at(self):
        return self.next_at

    def retry_now(self) -> str:
        self.calls.append("retry")
        self.state = "active"
        return "active"

    def membership(self) -> str:
        return self.state


class FakeBridge:
    def __init__(self) -> None:
        self.status = {"connected": False, "version": None, "accounts": 0, "last_data_age_s": None, "pairing": "unpaired", "outdated": False, "blocked": None}

    def addon_status(self) -> dict:
        return self.status


@pytest.fixture
def card(monkeypatch, tmp_path):
    portal, bridge = FakePass(), FakeBridge()
    monkeypatch.setattr(nt8_api, "_pass", lambda: portal)
    monkeypatch.setattr(nt8_api, "_bridge", lambda: bridge)
    monkeypatch.setattr(nt8_api, "_logins", RateLimiter(limit=10, window=60.0))
    asset = tmp_path / "Hokma-NT8-AddOn.zip"
    monkeypatch.setattr(nt8_api, "ASSET_PATH", asset)
    app = FastAPI()
    app.include_router(nt8_api.router)
    return TestClient(app), portal, bridge, asset


def test_every_route_needs_the_session_token(card):
    client, *_ = card
    assert client.get("/api/nt8/status").status_code == 401
    assert client.post("/api/nt8/portal/login", json={"email": "a@b.co", "password": "x"}).status_code == 401
    assert client.post("/api/nt8/portal/logout").status_code == 401
    assert client.get("/api/nt8/addon.zip").status_code == 401
    assert client.get("/api/nt8/addon.zip?token=" + "wrong").status_code == 401


def test_status_without_session_and_without_addon(card):
    client, *_ = card
    assert client.get("/api/nt8/status", headers=AUTH).json() == {
        "membership": "no_session", "activation_expires_at": None, "next_attempt_at": None, "addon": {"connected": False, "version": None, "outdated": False},
        "paired": False, "accounts": 0, "last_data_age_s": None, "platform": "via NinjaTrader 8", "os": OS}


def test_status_reports_membership_addon_accounts_and_age(card):
    client, portal, bridge, _ = card
    portal.state = "active"
    bridge.status = {"connected": True, "version": "1.0.0", "accounts": 3, "last_data_age_s": 2}
    portal.expires = 1_800_000_000.0
    bridge.status.update(pairing="paired")
    assert client.get("/api/nt8/status", headers=AUTH).json() == {
        "membership": "active", "activation_expires_at": "2027-01-15T08:00:00Z", "next_attempt_at": None, "addon": {"connected": True, "version": "1.0.0", "outdated": False},
        "paired": True, "accounts": 3, "last_data_age_s": 2, "platform": "via NinjaTrader 8", "os": OS}


def test_a_portal_session_without_activation_is_expired(card):
    client, portal, *_ = card
    portal.session = True
    answer = client.get("/api/nt8/status", headers=AUTH).json()
    assert answer["membership"] == "expired" and answer["activation_expires_at"] is None


def test_the_status_says_when_the_portal_is_asked_again_only_while_there_is_no_membership(card):
    client, portal, *_ = card
    portal.session, portal.state, portal.next_at = True, "no_membership", 1_800_000_000.0
    answer = client.get("/api/nt8/status", headers=AUTH).json()
    assert answer["membership"] == "no_membership" and answer["next_attempt_at"] == "2027-01-15T08:00:00Z"
    portal.state, portal.expires = "active", 1_800_600_000.0
    assert client.get("/api/nt8/status", headers=AUTH).json()["next_attempt_at"] is None


def test_the_retry_route_needs_the_token_and_asks_for_the_activation_now(card):
    client, portal, *_ = card
    assert client.post("/api/nt8/portal/retry").status_code == 401
    assert client.post("/api/nt8/portal/retry", headers=AUTH).json() == {"status": "active"}
    assert portal.calls == ["retry"]


def test_a_blocked_or_outdated_addon_is_blocked_and_says_outdated(card):
    client, portal, bridge, _ = card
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


def test_addon_download_serves_the_zip_with_header_or_query_token(card):
    client, _, _, asset = card
    with zipfile.ZipFile(asset, "w") as archive:
        archive.writestr("Hokma/readme.txt", "fake")
    for answer in (client.get("/api/nt8/addon.zip", headers=AUTH), client.get("/api/nt8/addon.zip?token=" + SESSION_TOKEN)):
        assert answer.status_code == 200
        assert answer.headers["content-type"] == "application/zip"
        assert "Hokma-NT8-AddOn.zip" in answer.headers["content-disposition"]
        assert answer.content[:2] == b"PK"


def test_addon_download_is_404_with_a_clear_code_when_not_built(card):
    client, *_ = card
    answer = client.get("/api/nt8/addon.zip", headers=AUTH)
    assert answer.status_code == 404
    assert answer.json()["detail"]["code"] == "addon_missing"


def test_the_router_is_mounted_in_the_app():
    from hokma.core.app import create_app

    paths = {route.path for route in create_app().routes}
    assert {"/api/nt8/status", "/api/nt8/portal/login", "/api/nt8/portal/logout", "/api/nt8/addon.zip"} <= paths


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
