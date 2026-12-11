"""IB Gateway on this computer and the IBKR part of Connections (SPEC-042 P8): finding, installing and opening Gateway without a shell, its states, the
saved login (only its mask comes back), the mode (Live needs a confirmation and leaves the orders switch off), add, test, account and remove against a
fake IB Gateway. Nothing touches the network or starts a program: the runner, the downloader and the port probe are fakes. Accounts DU0000001 and
DU0000002 and user synthuser are synthetic."""
import json
import logging
import os
import urllib.error
import socket
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import keyring
import pytest
from fastapi.testclient import TestClient
from live_fixtures import AUTH
from live_support import MemoryKeyring

from dbsupport import db, env  # noqa: F401  (fixtures)
from hokma.broker.ibkr import gateway as gw
from hokma.broker.ibkr import session as ibkr
from hokma.connections import runtime
from hokma.connections.service import ConnectionService
from hokma.connections.store import ConnectionSettings
from hokma.core.app import create_app
from hokma.core.config import hokma_data_dir
from hokma.market.providers import get_catalog
from ibkr_fake_gateway import ACCOUNT1, ACCOUNT2, USER, IbkrFakeGateway

PORTS = {"paper": 4002, "live": 4001}
URLS = get_catalog().get("ibkr").gateway["download"]


class FakeRunner:
    """Records what would be started. `alive` is what the system says about the process of Gateway."""

    def __init__(self, alive: bool = False, fail: bool = False) -> None:
        self.spawned: list[list[str]] = []
        self.alive, self.fail = alive, fail

    def spawn(self, args: list[str]) -> None:
        if self.fail:
            raise OSError("cannot start")
        self.spawned.append(list(args))

    def running(self) -> bool:
        return self.alive


def fake_download(content: bytes = b"MZ" + b"x" * 4096):
    calls: list[tuple[str, Path]] = []

    def download(url: str, destination: Path) -> None:
        calls.append((url, destination))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)

    download.calls = calls
    return download


def installed_home(tmp_path: Path, *versions: str) -> Path:
    home = tmp_path / "home"
    for version in versions:
        program = home / "Jts" / "ibgateway" / version / "ibgateway"
        program.parent.mkdir(parents=True)
        program.write_text("#!/bin/sh\n")
    return home


def linux_gateway(tmp_path: Path, *versions: str, open_ports=(), runner=None, downloader=None) -> gw.Gateway:
    home = installed_home(tmp_path, *versions)
    return gw.Gateway(verifier=lambda path, kind: True, system="Linux", machine="x86_64", home=home, ports=PORTS, urls=URLS, runner=runner or FakeRunner(),
                      downloader=downloader or fake_download(), probe=lambda port: port in open_ports, directory=tmp_path / "down")


# ---------------------------------------------------------------------------------------------------------------- the machine


def test_the_installer_of_each_system_comes_from_providers_json():
    assert gw.system_key("Windows", "AMD64") == "windows" and gw.system_key("Linux", "x86_64") == "linux"
    assert gw.system_key("Darwin", "arm64") == "macos_arm" and gw.system_key("Darwin", "x86_64") == "macos_intel"
    assert gw.system_key("Plan9", "x") is None
    for key, url in URLS.items():
        assert url.startswith("https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/"), key


def test_find_installed_takes_the_newest_and_says_nothing_when_there_is_none(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    assert linux_gateway(tmp_path / "none").find_installed() is None
    found = linux_gateway(tmp_path, "1037", "1045", "998").find_installed()
    assert found is not None and found.parent.name == "1045"
    assert "ibgateway" not in caplog.text and str(tmp_path) not in caplog.text


def test_install_downloads_from_the_fixed_address_and_opens_the_installer_without_a_shell(tmp_path):
    download, runner = fake_download(), FakeRunner()
    gateway = linux_gateway(tmp_path, runner=runner, downloader=download)
    assert gateway.install() == "opened" and gateway.install_state == "opened" and gateway.install_code is None
    [(url, target)] = download.calls
    assert url == URLS["linux"] and target.name == "ibgateway-stable-standalone-linux-x64.sh" and target.parent == tmp_path / "down"
    assert runner.spawned == [[str(target)]] and target.stat().st_mode & 0o111           # a list of arguments, executable


def test_install_on_macos_opens_the_dmg_and_on_windows_the_exe(tmp_path):
    for system, machine, expected in (("Darwin", "arm64", ["open"]), ("Windows", "AMD64", [])):
        runner = FakeRunner()
        gateway = gw.Gateway(verifier=lambda path, kind: True, system=system, machine=machine, patterns=[], ports=PORTS, urls=URLS, runner=runner, downloader=fake_download(),
                             probe=lambda port: False, directory=tmp_path / system)
        gateway.install()
        assert runner.spawned[0][:-1] == expected and runner.spawned[0][-1].endswith((".dmg", ".exe"))


def test_a_failed_download_or_a_bad_file_leaves_a_catalog_code_and_opens_nothing(tmp_path):
    runner = FakeRunner()

    def refuses(url, destination):
        raise OSError("no network")

    gateway = linux_gateway(tmp_path, runner=runner, downloader=refuses)
    with pytest.raises(gw.GatewayError) as caught:
        gateway.install()
    assert caught.value.code == "connections.ibkr_download_failed" and gateway.install_state == "failed" and runner.spawned == []
    tiny = linux_gateway(tmp_path / "t", runner=runner, downloader=fake_download(b"x"))
    with pytest.raises(gw.GatewayError):
        tiny.install()
    broken = linux_gateway(tmp_path / "u", runner=FakeRunner(fail=True))
    with pytest.raises(gw.GatewayError) as caught:
        broken.install()
    assert caught.value.code == "connections.ibkr_open_failed"
    no_url = gw.Gateway(verifier=lambda path, kind: True, system="Linux", patterns=[], ports=PORTS, urls={}, runner=runner, probe=lambda p: False)
    with pytest.raises(gw.GatewayError):
        no_url.install()


def test_the_default_downloader_only_goes_to_the_address_of_interactive_brokers(tmp_path):
    for url in ("http://download2.interactivebrokers.com/x.exe", "https://example.com/x.exe", "https://download2.interactivebrokers.com.evil.test/x"):
        with pytest.raises(OSError):
            gw.download(url, tmp_path / "x")
    assert not (tmp_path / "x").exists()


def test_the_installer_downloads_in_the_background_and_asking_twice_changes_nothing(tmp_path):
    gate = threading.Event()

    def slow(url, destination):
        gate.wait(5)
        fake_download()(url, destination)

    gateway = linux_gateway(tmp_path, downloader=slow)
    assert gateway.start_install() == "downloading" and gateway.start_install() == "downloading"
    assert gateway.install_state == "downloading"
    gate.set()
    assert gateway.wait_install(5) == "opened"


def test_open_starts_the_program_from_a_list_and_never_twice(tmp_path):
    runner = FakeRunner()
    gateway = linux_gateway(tmp_path, "1045", runner=runner)
    assert gateway.open() == "opened"
    assert len(runner.spawned) == 1 and runner.spawned[0][0].endswith("1045/ibgateway") and len(runner.spawned[0]) == 1
    runner.alive = True
    assert gateway.open() == "running" and len(runner.spawned) == 1
    with pytest.raises(gw.GatewayError) as caught:
        linux_gateway(tmp_path / "empty").open()
    assert caught.value.code == "connections.ibkr_not_installed"
    with pytest.raises(gw.GatewayError) as caught:
        linux_gateway(tmp_path / "b", "1", runner=FakeRunner(fail=True)).open()
    assert caught.value.code == "connections.ibkr_open_failed"


def test_the_real_runner_never_uses_a_shell(monkeypatch):
    seen: list[tuple] = []

    class Child:
        def poll(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: seen.append((args, kw)) or Child())
    runner = gw.Runner()
    runner.spawn(["/opt/ibgateway"])
    [(args, kw)] = seen
    assert args == ["/opt/ibgateway"] and kw["shell"] is False and kw["stdin"] == subprocess.DEVNULL
    assert runner.running() is True


# ------------------------------------------------------------------------------------------------------------------ states


def test_every_state_of_gateway(tmp_path):
    runner = FakeRunner()
    session = SimpleNamespace(status=SimpleNamespace(code=""))
    assert linux_gateway(tmp_path / "a").status("paper") == "not_installed"
    assert linux_gateway(tmp_path / "b", "1").status("paper") == "closed"
    alive = linux_gateway(tmp_path / "c", "1", runner=FakeRunner(alive=True))
    assert alive.status("paper") == "api_off"
    assert linux_gateway(tmp_path / "d", "1", open_ports={4001}).status("paper") == "wrong_mode"
    assert linux_gateway(tmp_path / "e", "1", open_ports={4002}).status("live") == "wrong_mode"
    ready = linux_gateway(tmp_path / "f", open_ports={4002}, runner=runner)
    assert ready.status("paper", session) == "ready"                                    # an open port needs no known install folder
    session.status.code = "connections.ibkr_wrong_account"
    assert ready.status("paper", session) == "wrong_account"


def test_read_only_is_known_from_an_order_the_api_refused_and_goes_when_the_connection_changes(tmp_path):
    gateway = linux_gateway(tmp_path, open_ports={4002})
    listeners = {}
    session = SimpleNamespace(status=SimpleNamespace(code=""),
                              add_issue_listener=lambda f: listeners.setdefault("issue", f) and (lambda: None),
                              add_status_listener=lambda f: listeners.setdefault("status", f) and (lambda: None))
    gateway.watch(session)
    assert gateway.status("paper", session) == "ready"
    listeners["issue"](SimpleNamespace(kind="precaution"))
    assert gateway.status("paper", session) == "ready"
    listeners["issue"](SimpleNamespace(kind="read_only"))
    assert gateway.status("paper", session) == "read_only"
    listeners["status"](SimpleNamespace(state="reconnecting"))
    assert gateway.status("paper", session) == "ready"


def test_the_ports_are_the_ones_of_providers_json():
    gateway = gw.Gateway(verifier=lambda path, kind: True, system="Linux", patterns=[], runner=FakeRunner(), probe=lambda p: False)
    assert (gateway.port("paper"), gateway.port("live")) == (4002, 4001)


def test_the_texts_the_connection_says_by_itself_have_no_account_or_user(monkeypatch):
    from hokma.broker.ibkr import texts

    monkeypatch.setenv("HOKMA_LANG", "en")
    assert texts.order_not_connected() == "Interactive Brokers is not connected: the order was not sent."
    monkeypatch.setenv("HOKMA_LANG", "es")
    assert texts.order_not_connected().startswith("Interactive Brokers no est") and "la orden no se envi" in texts.order_not_connected()


# ---------------------------------------------------------------------------------------- Connections against a fake IB Gateway


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class World:
    pass


@pytest.fixture
def world(env, db, monkeypatch, caplog):  # noqa: F811
    from hokma.connections import api as connections_api
    from hokma.market.cache import RateLimiter

    for name in ("_tests", "_finishes", "_installs"):                 # the limits are per process: every test starts with a full allowance
        monkeypatch.setattr(connections_api, name, RateLimiter(limit=10000, window=60.0))
    caplog.set_level(logging.DEBUG)
    previous = keyring.get_keyring()
    ring = MemoryKeyring()
    keyring.set_keyring(ring)
    fake = IbkrFakeGateway().start()
    other = free_port()
    config = ibkr.SessionConfig(ports=(("paper", fake.port), ("live", other)), heartbeat=0.3, idle_timeout=1.0, connect_timeout=3.0)
    session = ibkr.IbkrSession(config, backoff=(0.03, 0.05, 0.1))
    ibkr.set_session(session)
    runner = FakeRunner()
    gateway = gw.Gateway(verifier=lambda path, kind: True, system="Linux", machine="x86_64", home=env / "home", ports={"paper": fake.port, "live": other}, urls=URLS,
                         runner=runner, downloader=fake_download(), directory=env / "down")
    gw.set_gateway(gateway)
    service = ConnectionService(get_catalog(), settings=ConnectionSettings(hokma_data_dir() / "connections.json"))
    runtime.install(service, None)
    w = World()
    w.fake, w.ring, w.service, w.session, w.gateway, w.runner, w.caplog, w.other, w.db = fake, ring, service, session, gateway, runner, caplog, other, db
    yield w
    runtime.reset()
    gw.set_gateway(None)
    ibkr.set_session(None)
    fake.stop()
    keyring.set_keyring(previous)


def broker_rows(w):
    with w.db.read() as u:
        return [(r, [a for a in u.broker.list_accounts(r.id)]) for r in u.broker.list_brokers() if r.kind == "ibkr"]


def test_the_routes_need_the_token(world):
    with TestClient(create_app()) as client:
        for method, path in (("get", "/api/connections/ibkr/gateway"), ("post", "/api/connections/ibkr/gateway/install"),
                             ("post", "/api/connections/ibkr/gateway/open"), ("put", "/api/connections/ibkr/login"),
                             ("put", "/api/connections/ibkr/mode"), ("get", "/api/connections/ibkr/account")):
            assert getattr(client, method)(path).status_code == 401, path


def test_the_login_goes_to_the_credential_store_and_only_its_mask_comes_back(world):
    w = world
    with TestClient(create_app()) as client:
        before = client.get("/api/connections/ibkr/gateway", headers=AUTH).json()
        assert before["account_mask"] is None and before["mode"] == "paper" and before["status"] == "ready"
        saved = client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        assert saved.status_code == 200 and saved.json() == {"account_mask": "\u2022\u2022\u2022\u20220001"}
        assert ACCOUNT1 not in saved.text and USER not in saved.text
        assert json.loads(w.ring.items[("hokma-market", "ibkr.login")]) == {"username": USER, "account": ACCOUNT1}
        after = client.get("/api/connections/ibkr/gateway", headers=AUTH)
        assert after.json()["account_mask"] == "\u2022\u2022\u2022\u20220001" and ACCOUNT1 not in after.text and USER not in after.text
        for bad in ({}, {"username": USER}, {"username": "a b", "account": ACCOUNT1}, {"username": USER, "account": "12"},
                    {"username": 5, "account": ACCOUNT1}):
            refused = client.put("/api/connections/ibkr/login", json=bad, headers=AUTH)
            assert refused.status_code == 422 and refused.json()["detail"]["code"] == "connections.ibkr_bad_login"
        assert ACCOUNT1 in w.ring.items[("hokma-market", "ibkr.login")]                  # a refused login keeps the one that was saved
        for fine in ("DUA000003", "U0000004", "du000005", "DUA00006", "DU0000007"):    # synthetic: 1 to 3 letters, 5 to 9 digits
            ok = client.put("/api/connections/ibkr/login", json={"username": USER, "account": fine}, headers=AUTH)
            assert ok.status_code == 200 and fine not in ok.text, fine
        for bad in ("DUAB00003", "DUA1234", "DUA1234567890", "D"):
            refused = client.put("/api/connections/ibkr/login", json={"username": USER, "account": bad}, headers=AUTH)
            assert refused.status_code == 422, bad


def test_without_a_credential_store_nothing_is_saved(world):
    from keyring.backends import fail

    keyring.set_keyring(fail.Keyring())
    with TestClient(create_app()) as client:
        answer = client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        assert answer.status_code == 503 and answer.json()["detail"]["code"] == "connections.store_unavailable"
        assert USER not in answer.text and ACCOUNT1 not in answer.text


def test_install_and_open_by_buttons(world):
    w = world
    with TestClient(create_app()) as client:
        opened = client.post("/api/connections/ibkr/gateway/open", json={}, headers=AUTH)
        assert opened.status_code == 409 and opened.json()["detail"]["code"] == "connections.ibkr_not_installed"
        started = client.post("/api/connections/ibkr/gateway/install", json={}, headers=AUTH)
        assert started.status_code == 200 and started.json()["install"]["state"] in ("downloading", "opened")
        assert w.gateway.wait_install(5) == "opened"
        state = client.get("/api/connections/ibkr/gateway", headers=AUTH).json()
        assert state["install"] == {"state": "opened", "error_code": None}
        assert w.runner.spawned and str(w.gateway._folder()) in w.runner.spawned[0][0]


def test_open_runs_the_installed_program(world):
    w = world
    folder = hokma_data_dir().parent / "home" / "Jts" / "ibgateway" / "1045"
    folder.mkdir(parents=True)
    (folder / "ibgateway").write_text("#!/bin/sh\n")
    with TestClient(create_app()) as client:
        opened = client.post("/api/connections/ibkr/gateway/open", json={}, headers=AUTH)
        assert opened.status_code == 200 and opened.json() == {"opened": "opened"}
        assert w.runner.spawned == [[str(folder / "ibgateway")]]
        assert str(folder) not in opened.text


def test_live_needs_a_confirmation_and_leaves_the_orders_switch_off(world):
    w = world
    from hokma.broker import service as broker_service

    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        added = client.post("/api/connections/ibkr/add", json={}, headers=AUTH)
        assert added.status_code == 200 and added.json()["added"] is True, added.text
        [(row, accounts)] = broker_rows(w)
        assert row.config.get("paper") is True and row.config.get("orders_enabled") is False and len(accounts) == 1
        broker_service.set_orders_enabled(row.id, True)
        assert broker_rows(w)[0][0].config["orders_enabled"] is True
        same = client.put("/api/connections/ibkr/mode", json={"mode": "paper"}, headers=AUTH)
        assert same.status_code == 200 and same.json() == {"mode": "paper", "orders_enabled": True}     # nothing changed: nothing is turned off
        for body in ({"mode": "live"}, {"mode": "live", "confirm": "yes"}, {"mode": "live", "confirm": False}):
            refused = client.put("/api/connections/ibkr/mode", json=body, headers=AUTH)
            assert refused.status_code == 409 and refused.json()["detail"]["code"] == "connections.ibkr_confirm_live", body
        assert w.service.ibkr_mode() == "paper" and w.session.mode == "paper"
        assert client.put("/api/connections/ibkr/mode", json={"mode": "sideways"}, headers=AUTH).status_code == 422
        live = client.put("/api/connections/ibkr/mode", json={"mode": "live", "confirm": True}, headers=AUTH)
        assert live.status_code == 200 and live.json() == {"mode": "live", "orders_enabled": False}
        assert w.session.mode == "live" and json.loads((hokma_data_dir() / "connections.json").read_text())["ibkr_mode"] == "live"
        config = broker_rows(w)[0][0].config
        assert config["paper"] is False and config["orders_enabled"] is False
        assert client.get("/api/connections/ibkr/gateway", headers=AUTH).json()["mode"] == "live"
        back = client.put("/api/connections/ibkr/mode", json={"mode": "paper"}, headers=AUTH)
        assert back.status_code == 200 and broker_rows(w)[0][0].config["paper"] is True


def test_add_needs_the_saved_login_and_a_failed_test_undoes_the_switch(world):
    w = world
    with TestClient(create_app()) as client:
        refused = client.post("/api/connections/ibkr/add", json={}, headers=AUTH)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "connections.ibkr_no_login"
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        w.fake.stop()                                                                      # Gateway is closed
        failed = client.post("/api/connections/ibkr/add", json={}, headers=AUTH)
        assert failed.status_code == 200 and failed.json()["added"] is False, failed.text
        assert failed.json()["test"]["error_code"] in ("connections.ibkr_gateway_closed", "connections.timeout", "connections.unreachable")
        assert w.service.is_enabled("ibkr") is False and broker_rows(w) == []
        assert ACCOUNT1 not in failed.text and USER not in failed.text


def test_the_test_answers_the_price_and_the_time_of_the_first_quote(world, monkeypatch):
    from hokma.market import hub as hub_module

    monkeypatch.setattr(hub_module, "ACK_GRACE", 4.0)            # the hub gives up waiting for the first quote after this long: here it must come
    w = world
    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        w.service.settings.set_enabled("ibkr", True)
        answer = client.post("/api/connections/ibkr/test", headers=AUTH)
        body = answer.json()
        assert answer.status_code == 200 and body["ok"] is True and body["symbol"] == "SPY" and body["first_data"] is True, body
        assert body["price"] == 500.11 and isinstance(body["at"], int) and abs(body["at"] / 1000 - time.time()) < 3600
        other = client.post("/api/connections/coinbase/test", headers=AUTH).json()
        assert "price" not in other and "at" not in other                                   # only a gateway test carries them


def test_the_account_panel_has_the_mask_the_balances_and_no_number_of_the_account(world):
    w = world
    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        w.fake.add_manual_order("SPY", "BUY", 5, 400.0)                                    # the owner's own order, there when the session connects
        added = client.post("/api/connections/ibkr/add", json={}, headers=AUTH).json()
        assert added["added"] is True
        panel = client.get("/api/connections/ibkr/account", headers=AUTH)
        assert panel.status_code == 200, panel.text
        body = panel.json()
        assert body["mode"] == "paper" and body["orders_enabled"] is False
        [account] = body["accounts"]
        assert account["account_ref"] == "A1" and account["mask"] == "\u2022\u2022\u2022\u20220001"
        assert account["balances"]["net_liquidation"] == 100000.5 and account["balances"]["buying_power"] == 200000.0
        assert [p["symbol"] for p in account["positions"]] == ["SPY"] and account["positions"][0]["quantity"] == 10.0
        assert ACCOUNT1 not in panel.text and USER not in panel.text
        [order] = account["orders"]
        assert order["symbol"] == "SPY" and order["action"] == "BUY" and order["limit_price"] == 400.0


def test_a_gateway_with_another_account_is_wrong_account_and_gives_no_panel(world):
    w = world
    w.fake.accounts = [ACCOUNT2]
    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        failed = client.post("/api/connections/ibkr/add", json={}, headers=AUTH).json()
        assert failed["added"] is False and failed["test"]["error_code"] == "connections.ibkr_wrong_account", failed
        assert ACCOUNT1 not in json.dumps(failed) and ACCOUNT2 not in json.dumps(failed)
        refused = client.get("/api/connections/ibkr/account", headers=AUTH)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "connections.ibkr_wrong_account"
        assert client.get("/api/connections/ibkr/gateway", headers=AUTH).json()["status"] == "wrong_account"


def test_remove_forgets_the_login_archives_the_accounts_and_turns_the_orders_off(world):
    w = world
    from hokma.broker import service as broker_service

    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        assert client.post("/api/connections/ibkr/add", json={}, headers=AUTH).json()["added"] is True
        [(row, _)] = broker_rows(w)
        broker_service.set_orders_enabled(row.id, True)
        removed = client.post("/api/connections/ibkr/remove", json={}, headers=AUTH)
        assert removed.status_code == 200 and removed.json()["added"] is False and removed.json()["enabled"] is False
        assert ("hokma-market", "ibkr.login") not in w.ring.items
        [(row, active)] = broker_rows(w)
        assert row.config["orders_enabled"] is False and active == []
        with w.db.read() as u:
            assert {r["status"] for r in u.broker.s.query("SELECT status FROM broker_accounts WHERE broker_id = :b", {"b": row.id})} == {"archived"}
        assert client.get("/api/connections/ibkr/gateway", headers=AUTH).json()["account_mask"] is None


# ------------------------------------------------------------------------------------------------ trust in what is downloaded and started


class FakeResponse:
    def __init__(self, data: bytes = b"MZ" + b"x" * 4096) -> None:
        self._data = data

    def read(self, n: int = -1) -> bytes:
        data, self._data = self._data[:n], self._data[n:]
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Answers each address in order: a redirect to some address, or the body. Records every address asked."""

    def __init__(self, *steps) -> None:
        self.steps, self.asked = list(steps), []

    def open(self, request, timeout=None):
        self.asked.append(request.full_url)
        step = self.steps.pop(0)
        if isinstance(step, str):
            raise urllib.error.HTTPError(request.full_url, 302, "Found", {"Location": step}, None)
        return step


GOOD = "https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-windows-x64.exe"


def test_a_redirect_to_another_host_or_to_plain_http_is_refused_and_nothing_is_written(tmp_path, monkeypatch):
    for target in ("https://evil.test/ibgateway.exe", "http://download2.interactivebrokers.com/x.exe",
                   "https://download2.interactivebrokers.com.evil.test/x.exe"):
        opener = FakeOpener(target, FakeResponse())
        monkeypatch.setattr(gw, "_opener", lambda opener=opener: opener)
        with pytest.raises(OSError):
            gw.download(GOOD, tmp_path / "x.exe")
        assert opener.asked == [GOOD]                                            # the second address was never asked
        assert not (tmp_path / "x.exe").exists() and not (tmp_path / "x.exe.part").exists()


def test_a_redirect_inside_the_host_of_interactive_brokers_is_followed_and_the_loop_is_cut(tmp_path, monkeypatch):
    inside = "https://download2.interactivebrokers.com/other/path.exe"
    opener = FakeOpener("/other/path.exe", FakeResponse())
    monkeypatch.setattr(gw, "_opener", lambda: opener)
    gw.download(GOOD, tmp_path / "x.exe")
    assert opener.asked == [GOOD, inside] and (tmp_path / "x.exe").read_bytes().startswith(b"MZ")
    loop = FakeOpener(*["/again"] * 10)
    monkeypatch.setattr(gw, "_opener", lambda: loop)
    with pytest.raises(OSError):
        gw.download(GOOD, tmp_path / "y.exe")
    assert len(loop.asked) == gw.MAX_REDIRECTS + 1 and not (tmp_path / "y.exe").exists()


def test_the_real_opener_never_follows_a_redirect_by_itself():
    handlers = [h for h in gw._opener().handlers if type(h).__name__ == "_NoRedirect"]
    assert len(handlers) == 1
    assert handlers[0].redirect_request(None, None, 302, "Found", {}, "https://evil.test/") is None


def test_an_installer_that_is_not_signed_by_interactive_brokers_is_deleted_and_never_started(tmp_path):
    runner = FakeRunner()
    gateway = gw.Gateway(system="Windows", machine="AMD64", patterns=[], ports=PORTS, urls=URLS, runner=runner, downloader=fake_download(),
                         probe=lambda port: False, directory=tmp_path / "down", verifier=lambda path, kind: False)
    with pytest.raises(gw.GatewayError) as caught:
        gateway.install()
    assert caught.value.code == "connections.ibkr_download_failed" and gateway.install_state == "failed"
    assert runner.spawned == [] and list((tmp_path / "down").glob("*.exe")) == []


def planted_gateway(tmp_path: Path, trusted: set, **kwargs) -> tuple[gw.Gateway, Path, Path]:
    """An old program that is the real one and a newer one in the same usual folder (a planted file)."""
    home = installed_home(tmp_path, "1037", "1099")
    real, planted = home / "Jts" / "ibgateway" / "1037" / "ibgateway", home / "Jts" / "ibgateway" / "1099" / "ibgateway"
    checked: list[tuple[Path, str]] = []

    def verifier(path, kind):
        checked.append((path, kind))
        return path in trusted

    gateway = gw.Gateway(system="Linux", machine="x86_64", home=home, ports=PORTS, urls=URLS, runner=kwargs.get("runner") or FakeRunner(),
                         probe=lambda p: False, directory=tmp_path / "down", verifier=verifier)
    gateway.checked = checked
    return gateway, real, planted


def test_a_newer_program_that_is_not_signed_is_never_chosen_by_version(tmp_path):
    gateway, real, planted = planted_gateway(tmp_path, set())
    trusted = {real}
    gateway._verify = lambda path, kind: path in trusted
    assert gateway.find_installed() == real                                      # 1099 is higher but fails the check
    assert gateway.find_installed() == real


def test_once_the_program_is_saved_only_that_exact_path_is_used(tmp_path):
    gateway, real, planted = planted_gateway(tmp_path, set())
    trusted = {real}
    gateway._verify = lambda path, kind: path in trusted
    assert gateway.find_installed() == real
    trusted.add(planted)                                                         # a planted file now passes the check too
    gateway._trusted = None
    assert gateway.find_installed() == real                                      # the saved path wins over the glob and the version
    saved = json.loads((tmp_path / "down" / gw.SAVED_PATH).read_text())
    assert Path(saved["program"]) == real


def test_open_checks_the_program_again_just_before_starting_it(tmp_path):
    runner = FakeRunner()
    gateway, real, planted = planted_gateway(tmp_path, set(), runner=runner)
    trusted = {real}
    gateway._verify = lambda path, kind: path in trusted
    assert gateway.open() == "opened" and runner.spawned == [[str(real)]]
    trusted.clear()                                                              # the file was swapped after the first check
    runner.spawned.clear()
    with pytest.raises(gw.GatewayError) as caught:
        gateway.open()
    assert caught.value.code == "connections.ibkr_not_installed" and runner.spawned == []


SIGNERS = get_catalog().get("ibkr").gateway["signers"]
IB_SUBJECT = 'CN="Interactive Brokers Group, Inc.", OU=TWS, O="Interactive Brokers Group, Inc.", L=Greenwich, S=Connecticut, C=US, SERIALNUMBER=4251887'
IB_ISSUER = 'CN=DigiCert Trusted G4 Code Signing RSA4096 SHA384 2021 CA1, O="DigiCert, Inc.", C=US'


def windows_answer(monkeypatch, status="Valid", subject=IB_SUBJECT, issuer=IB_ISSUER, extra="", rc=0):
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(args=args, kwargs=kwargs)
        return SimpleNamespace(returncode=rc, stdout=f"{extra}STATUS={status}\nSUBJECT={subject}\nISSUER={issuer}\n", stderr="")

    monkeypatch.setattr(gw.subprocess, "run", fake_run)
    return seen


def test_windows_accepts_only_the_exact_signer_of_interactive_brokers(monkeypatch, tmp_path):
    program = tmp_path / "ibgateway.exe"
    program.write_bytes(b"MZ")
    seen = windows_answer(monkeypatch)
    assert gw.verify_publisher(program, gw.PROGRAM, "windows", SIGNERS) is True
    assert isinstance(seen["args"], list) and seen["args"][0] == "powershell" and seen["kwargs"]["shell"] is False
    assert str(program) not in " ".join(seen["args"]) and seen["kwargs"]["env"]["HOKMA_VERIFY"] == str(program)
    for bad in (dict(status="NotSigned"), dict(status="HashMismatch"),
                dict(subject='CN="Interactive Brokers Group, Inc. Fake", O="Interactive Brokers Group, Inc.", C=US, SERIALNUMBER=4251887'),
                dict(subject='CN="Evil", OU="Interactive Brokers Group, Inc.", O=Evil, C=US, SERIALNUMBER=4251887'),
                dict(subject=IB_SUBJECT.replace("4251887", "1111111")),
                dict(subject=IB_SUBJECT.replace("C=US", "C=RU")),
                dict(subject=IB_SUBJECT + ", CN=Evil"),                                  # a repeated field is ambiguous
                dict(issuer='CN=Evil CA, O=Evil, C=US'),
                dict(subject="Interactive Brokers Group, Inc."),                         # the name as free text
                dict(rc=1)):
        windows_answer(monkeypatch, **bad)
        assert gw.verify_publisher(program, gw.PROGRAM, "windows", SIGNERS) is False, bad
    windows_answer(monkeypatch, extra="SUBJECT=" + IB_SUBJECT + "\n")                    # a repeated line of the answer
    assert gw.verify_publisher(program, gw.INSTALLER, "windows", SIGNERS) is False
    windows_answer(monkeypatch)
    assert gw.verify_publisher(program, gw.PROGRAM, "windows", {}) is False               # no signer fixed: nothing passes


def test_the_dn_parser_reads_quoted_commas_and_refuses_repeats():
    fields = gw.parse_dn(IB_SUBJECT)
    assert fields["cn"] == "Interactive Brokers Group, Inc." and fields["serialnumber"] == "4251887" and fields["c"] == "US"
    assert gw.parse_dn("CN=a, CN=b") == {}


def macos_runs(monkeypatch, verify=0, spctl=0, detail="TeamIdentifier=ABCDE12345\nSignature size=9000\n"):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[0] == "codesign" and "--verify" in args:
            return SimpleNamespace(returncode=verify, stdout="", stderr="")
        if args[0] == "spctl":
            return SimpleNamespace(returncode=spctl, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr=detail)

    monkeypatch.setattr(gw.subprocess, "run", fake_run)
    return calls


def test_macos_needs_strict_codesign_gatekeeper_and_the_exact_team_id(monkeypatch, tmp_path):
    app = tmp_path / "IB Gateway.app"
    app.mkdir()
    signers = {"macos": {"team_id": "ABCDE12345"}}
    calls = macos_runs(monkeypatch)
    assert gw.verify_publisher(app, gw.INSTALLER, "macos_arm", signers) is True
    assert any(c[:2] == ["codesign", "--verify"] and "--strict" in c for c in calls) and any(c[:3] == ["spctl", "-a", "-t"] for c in calls)
    assert gw.verify_publisher(app, gw.PROGRAM, "macos_arm", signers) is True
    assert not any(c[0] == "spctl" for c in calls[len(calls) - 2:])                        # Gatekeeper only for the installer
    cases = [dict(verify=1), dict(spctl=1), dict(detail="TeamIdentifier=ZZZZZ99999\n"), dict(detail="TeamIdentifier=ABCDE12345\nSignature=adhoc\n"),
             dict(detail="Authority=Interactive Brokers LLC\nTeamIdentifier=not set\n"),
             dict(detail="TeamIdentifier=ABCDE12345\nTeamIdentifier=ZZZZZ99999\n"),
             dict(detail="Identifier=x TeamIdentifier=ABCDE12345\n")]                    # free text is not a line of its own
    for bad in cases:
        macos_runs(monkeypatch, **bad)
        assert gw.verify_publisher(app, gw.INSTALLER, "macos_arm", signers) is False, bad
    macos_runs(monkeypatch)
    assert gw.verify_publisher(app, gw.INSTALLER, "macos_arm", {"macos": {"team_id": None}}) is False   # Team ID not confirmed: fail closed


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_on_linux_a_program_in_a_folder_others_can_write_or_behind_a_link_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    tmp_path.chmod(0o755)
    folder = tmp_path / "Jts" / "ibgateway" / "1037"
    folder.mkdir(parents=True)
    program = folder / "ibgateway"
    program.write_text("#!/bin/sh\n")
    for p in (tmp_path / "Jts", tmp_path / "Jts" / "ibgateway", folder, program):
        p.chmod(0o755)
    assert gw.verify_publisher(program, gw.PROGRAM, "linux") is True
    folder.chmod(0o777)
    assert gw.verify_publisher(program, gw.PROGRAM, "linux") is False
    folder.chmod(0o755)
    link = tmp_path / "Jts" / "ibgateway" / "1099"
    link.symlink_to(folder)                                                              # a folder that is a link to the real one
    assert gw.verify_publisher(link / "ibgateway", gw.PROGRAM, "linux") is False
    file_link = folder / "ibgateway-link"
    file_link.symlink_to(program)
    assert gw.verify_publisher(file_link, gw.PROGRAM, "linux") is False
    assert gw.plain_path(program) is True and gw.plain_path(file_link) is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
def test_the_program_swapped_for_a_link_after_the_check_is_never_started(tmp_path):
    runner = FakeRunner()
    gateway, real, planted = planted_gateway(tmp_path, set(), runner=runner)
    gateway._verify = lambda path, kind: path == real
    other = tmp_path / "other"
    other.write_text("#!/bin/sh\n")
    original = gateway.find_installed

    def swapped(fresh=False):
        found = original(fresh)
        found.unlink()
        found.symlink_to(other)                                                          # swapped between the check and the start
        return found

    gateway.find_installed = swapped
    with pytest.raises(gw.GatewayError):
        gateway.open()
    assert runner.spawned == []


def test_the_saved_path_only_comes_from_a_program_that_passed_the_check(tmp_path):
    gateway, real, planted = planted_gateway(tmp_path, set())
    gateway._verify = lambda path, kind: False
    assert gateway.find_installed() is None and not (tmp_path / "down" / gw.SAVED_PATH).exists()
    gateway._verify = lambda path, kind: path == real
    assert gateway.find_installed() == real and (tmp_path / "down" / gw.SAVED_PATH).exists()
