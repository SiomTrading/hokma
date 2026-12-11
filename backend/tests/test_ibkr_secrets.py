"""Nothing secret leaves Hokma through the IBKR connection (SPEC-042 rule 1; copy of test_schwab_secrets.py): the IBKR username and the account
numbers never show in a log (at DEBUG, library records included), in the database, in a file of the data folder, in an answer of the API, in the text of
an error or in what the connector hands to the agents. Only the credential store holds the login. The mask ••••0001 does show.

A fake IB Gateway lists DU0000001 and DU0000002, the user is synthuser, and its notices and order errors echo every one of them (a careless Gateway).
The whole flow runs against it: login, mode, add, test, account, orders, errors and remove. Nothing touches the network."""
import json
import logging
import time
from contextlib import contextmanager

import keyring
import pytest
from broker import harnesses_connectors as hc
from fastapi.testclient import TestClient
from live_fixtures import AUTH
from live_support import MemoryKeyring

from dbsupport import db, env  # noqa: F401  (fixtures)
from hokma.broker import ibkr as ibkr_module
from hokma.broker.external import ConnectorError
from hokma.broker.ibkr import gateway as gw
from hokma.broker.ibkr import session as ibkr
from hokma.connections import runtime
from hokma.connections.service import ConnectionService
from hokma.connections.store import ConnectionSettings
from hokma.core.app import create_app
from hokma.core.config import hokma_data_dir
from hokma.market.providers import get_catalog
from ibkr_fake_gateway import ACCOUNT1, ACCOUNT2, USER, IbkrFakeGateway
from test_ibkr_gateway import URLS, FakeRunner, fake_download, free_port

SECRETS = (ACCOUNT1, ACCOUNT2, USER)
MASK1 = "••••0001"
ECHO = f"farm notice for {ACCOUNT1} and {ACCOUNT2} of user {USER}"


def leaks(text: str) -> list[str]:
    return [s for s in SECRETS if s in text]


def assert_clean(text: str, label: str) -> None:
    assert not leaks(text), f"{label} leaks {leaks(text)}"


class World:
    pass


@pytest.fixture
def world(env, db, monkeypatch, caplog):  # noqa: F811
    from hokma.connections import api as connections_api
    from hokma.market.cache import RateLimiter

    for name in ("_tests", "_finishes", "_installs"):                 # the limits are per process: every test starts with a full allowance
        monkeypatch.setattr(connections_api, name, RateLimiter(limit=10000, window=60.0))
    caplog.set_level(logging.DEBUG)
    for name in ("ib_async", "ib_async.client", "ib_async.wrapper", "ib_async.ib"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    previous = keyring.get_keyring()
    ring = MemoryKeyring()
    keyring.set_keyring(ring)
    fake = IbkrFakeGateway(accounts=(ACCOUNT1, ACCOUNT2)).start()
    fake.account_values[ACCOUNT2] = [("NetLiquidation", "5000.00", "USD")]
    other = free_port()
    session = ibkr.IbkrSession(ibkr.SessionConfig(ports=(("paper", fake.port), ("live", other)), heartbeat=0.3, idle_timeout=1.0, connect_timeout=3.0),
                               backoff=(0.03, 0.05, 0.1))
    ibkr.set_session(session)
    gw.set_gateway(gw.Gateway(verifier=lambda path, kind: True, system="Linux", machine="x86_64", home=env / "home", ports={"paper": fake.port, "live": other}, urls=URLS,
                              runner=FakeRunner(), downloader=fake_download(), directory=env / "down"))
    service = ConnectionService(get_catalog(), settings=ConnectionSettings(hokma_data_dir() / "connections.json"))
    runtime.install(service, None)
    w = World()
    w.fake, w.ring, w.service, w.session, w.caplog, w.db = fake, ring, service, session, caplog, db
    w.client = None
    yield w
    runtime.reset()
    gw.set_gateway(None)
    ibkr.set_session(None)
    fake.stop()
    keyring.set_keyring(previous)


def walk(client, w) -> list[tuple[str, str]]:
    """Every route of the IBKR card, with good and bad bodies; returns (label, text of the answer)."""
    out: list[tuple[str, str]] = []

    def call(method: str, path: str, **kw):
        answer = getattr(client, method)(path, headers=AUTH, **kw)
        out.append((f"{method} {path} -> {answer.status_code}", answer.text))
        return answer

    call("get", "/api/connections/ibkr/gateway")
    call("put", "/api/connections/ibkr/login", json={"username": USER, "account": "bad value " + ACCOUNT1})
    call("put", "/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1})
    call("get", "/api/connections/ibkr/gateway")
    w.fake.send_error(-1, 2104, ECHO)
    added = call("post", "/api/connections/ibkr/add", json={})
    assert added.status_code == 200 and added.json()["added"] is True, added.text
    w.fake.send_error(-1, 2104, ECHO)
    w.fake.send_error(-1, 2106, ECHO)
    call("post", "/api/connections/ibkr/test")
    call("get", "/api/connections/ibkr/account")
    call("get", "/api/connections")
    call("put", "/api/connections/ibkr/mode", json={"mode": "live"})
    call("put", "/api/connections/ibkr/mode", json={"mode": "live", "confirm": True})
    call("put", "/api/connections/ibkr/mode", json={"mode": "paper"})
    call("post", "/api/connections/ibkr/gateway/open", json={})
    call("post", "/api/connections/ibkr/gateway/install", json={})
    call("get", "/api/connections/ibkr/gateway")
    return out


@contextmanager
def connector(w):
    """The IBKR connector over the accounts that were opened (it needs the read context open while it works)."""
    with w.db.read() as u:
        row = next(r for r in u.broker.list_brokers() if r.kind == "ibkr")
        ids = [a.id for a in u.broker.list_accounts(row.id)]
        yield ibkr_module.IbkrBroker(u.broker, row), ids


def database_text(w) -> str:
    parts = []
    with w.db.read() as u:
        for row in u.session.query("SELECT name FROM sqlite_master WHERE type = 'table'"):
            parts.append(json.dumps(u.session.query(f'SELECT * FROM "{row["name"]}"'), default=str, ensure_ascii=False))
    return "\n".join(parts)


def data_files() -> list:
    root = hokma_data_dir()
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


def read_if_present(path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def test_the_fake_does_hand_the_secrets_to_the_session_so_a_clean_walk_proves_something(world):
    w = world
    w.session.watch_account(ACCOUNT1)
    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        client.post("/api/connections/ibkr/add", json={}, headers=AUTH)
        assert w.session.managed_accounts() == [ACCOUNT1, ACCOUNT2]                       # inside the connector the numbers are there
        stored = json.loads(w.ring.items[("hokma-market", "ibkr.login")])
        assert stored == {"username": USER, "account": ACCOUNT1}


def test_no_route_answer_shows_a_secret_and_the_mask_does_show(world):
    w = world
    with TestClient(create_app()) as client:
        results = walk(client, w)
    for label, text in results:
        assert_clean(text, label)
    shown = " ".join(text for _, text in results)
    assert MASK1 in shown and "••••0002" in shown
    assert sum(1 for label, _ in results if label.endswith("-> 200")) >= 8


def test_no_log_record_shows_a_secret_even_at_debug_and_the_library_records_are_masked(world):
    w = world
    with TestClient(create_app()) as client:
        walk(client, w)
        logging.getLogger("ib_async.wrapper").error(f"Order for {ACCOUNT1} by {USER} failed", exc_info=ValueError(ACCOUNT1))
        logging.getLogger("ib_async.client").debug(f"<<< {ACCOUNT1},{USER}")
        logging.getLogger("ib_async.ib").warning(f"{ACCOUNT2} {USER}")
    assert_clean(w.caplog.text, "the logs")
    for record in w.caplog.records:
        assert_clean(record.getMessage(), f"log {record.name}")
        assert_clean(str(record.exc_text or ""), f"log {record.name} traceback")
    assert w.caplog.records


def test_neither_the_database_nor_any_file_of_the_data_folder_holds_a_secret(world):
    w = world
    with TestClient(create_app()) as client:
        walk(client, w)
        assert_clean(database_text(w), "the database")
        with w.db.read() as u:
            external = u.session.query("SELECT mask FROM broker_external_accounts")
        assert {r["mask"] for r in external} >= {MASK1}
    state = hokma_data_dir() / "connections.json"
    assert state.exists()
    for path in data_files():
        body = read_if_present(path)
        for secret in SECRETS:
            assert secret.encode() not in body, f"{path.name} holds {secret}"
    assert set(json.loads(state.read_text())) <= {"version", "enabled", "priority", "data_source", "ibkr_mode"}


def test_the_credential_store_is_the_only_place_that_keeps_the_login(world):
    w = world
    with TestClient(create_app()) as client:
        walk(client, w)
        holders = {key for key, value in w.ring.items.items() if any(s in value for s in SECRETS)}
        assert holders == {("hokma-market", "ibkr.login")}
        for key, value in w.ring.items.items():
            if key != ("hokma-market", "ibkr.login"):
                assert not leaks(value), key
        client.post("/api/connections/ibkr/remove", json={}, headers=AUTH)
        assert ("hokma-market", "ibkr.login") not in w.ring.items


def test_what_the_connector_hands_out_and_every_error_it_raises_show_no_secret(world):
    w = world
    with TestClient(create_app()) as client:
        walk(client, w)
        client.put("/api/connections/ibkr/mode", json={"mode": "paper"}, headers=AUTH)
        deadline = time.time() + 5
        while not w.session.is_live and time.time() < deadline:
            time.sleep(0.05)
        seen: list[tuple[str, str]] = []
        with connector(w) as (broker, ids):
            calls = (("balance", lambda: broker.balance(ids[0])), ("positions", lambda: broker.positions(ids[0])),
                     ("orders", lambda: broker.orders(ids[0])), ("account_ref", lambda: broker.account_ref(ids[0])),
                     ("mask", lambda: broker.mask_of(ids[0])),
                     ("place", lambda: broker.place_order(ids[0], hc.neutral("EQ:SPY", limit="490", fingerprint="ab" * 32))),
                     ("preview", lambda: broker.preview_order(ids[0], hc.neutral("EQ:SPY", limit="490", fingerprint="cd" * 32))),
                     ("unknown contract", lambda: broker.place_order(ids[0], hc.neutral("EQ:NOPE", limit="1", fingerprint="ef" * 32))))
            for label, call in calls:
                try:
                    seen.append((label, repr(call())))
                except ConnectorError as error:
                    seen.append((label, f"{error!r} {error} {error.code} {error.detail}"))
                except Exception as error:                  # noqa: BLE001  (any other error type must not carry a secret either)
                    seen.append((label, f"{error!r} {error}"))
            placed = w.fake.requests("PlaceOrderRequest")
            assert placed, f"the fake never got the order: {seen}"
            w.fake.send_error(int(placed[0].orderId), 201, f"rejected for {ACCOUNT1} {USER} {ACCOUNT2}")
            time.sleep(0.2)
            seen.append(("orders after the error", repr(broker.orders(ids[0]))))
            assert broker.mask_of(ids[0]) == MASK1
        for label, text in seen:
            assert_clean(text, f"connector {label}")
    assert_clean(w.caplog.text, "the logs")


def test_a_gateway_that_echoes_the_secrets_in_its_errors_shows_none_of_them_to_the_owner(world):
    w = world
    w.fake.accounts = [ACCOUNT2]
    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        texts = [client.post("/api/connections/ibkr/add", json={}, headers=AUTH).text,
                 client.get("/api/connections/ibkr/gateway", headers=AUTH).text,
                 client.get("/api/connections/ibkr/account", headers=AUTH).text,
                 client.get("/api/connections", headers=AUTH).text]
        w.fake.send_error(-1, 10197, ECHO)
        texts.append(client.get("/api/connections", headers=AUTH).text)
        for text in texts:
            assert_clean(text, "an error answer")
    assert_clean(w.caplog.text, "the logs")


def test_the_agents_tools_that_name_the_accounts_show_only_the_local_id_the_ref_and_the_mask(world):
    w = world
    from desks_support import make_desk

    from hokma.broker import desk_accounts, service
    from hokma.kit import hokma_tools
    from hokma.kit.hokma_tools import Caller

    with TestClient(create_app()) as client:
        walk(client, w)
        client.put("/api/connections/ibkr/mode", json={"mode": "paper"}, headers=AUTH)
        with connector(w) as (_, ids):
            pass
        desk = make_desk(w.db)
        desk_accounts.add_account(desk["id"], ids[0], db=w.db)
        with w.db.read() as u:
            broker_id = next(r.id for r in u.broker.list_brokers() if r.kind == "ibkr")
        service.set_orders_enabled(broker_id, True, db=w.db)
        texts = []
        for name, args in (("broker_list", {}), ("position_list", {"desk_id": desk["id"]}), ("order_log", {"desk_id": desk["id"]}),
                           ("order_list", {"desk_id": desk["id"]}), ("order_list", {"desk_id": desk["id"], "status": "WORKING", "maxResults": 5})):
            text, is_error = hokma_tools.call(name, args, Caller({"HOKMA_AGENT": "hokma"}))
            if name == "order_list":                       # the tool passes five positional arguments to the connector: IBKR must take them
                assert not is_error, text
                assert isinstance(json.loads(text)["orders"], list)
            texts.append((name, text))
        for name, text in texts:
            assert_clean(text, f"tool {name}")
        assert any(text.strip() for _, text in texts)


def test_switching_ibkr_off_or_removing_it_closes_the_session_and_adding_it_again_opens_it(world):
    w = world

    def until(predicate) -> bool:
        deadline = time.time() + 5
        while not predicate() and time.time() < deadline:
            time.sleep(0.05)
        return predicate()

    with TestClient(create_app()) as client:
        client.put("/api/connections/ibkr/login", json={"username": USER, "account": ACCOUNT1}, headers=AUTH)
        assert client.post("/api/connections/ibkr/add", json={}, headers=AUTH).status_code == 200
        assert until(lambda: w.session.is_live)
        assert client.put("/api/connections/ibkr/enabled", json={"enabled": False}, headers=AUTH).status_code == 200
        assert until(lambda: not w.session.is_live) and w.session.status.code == "stopped"
        assert client.post("/api/connections/ibkr/add", json={}, headers=AUTH).status_code == 200
        assert until(lambda: w.session.is_live)
        assert client.post("/api/connections/ibkr/remove", json={}, headers=AUTH).status_code == 200
        assert until(lambda: not w.session.is_live) and w.session.status.code == "stopped"
