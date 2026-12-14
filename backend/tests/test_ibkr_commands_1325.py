"""Bug 1325 (task 3435): `order_preview` and `order_place` of the chat said "Interactive Brokers is not connected" while `position_list` and `order_list` answered.

The chat runs in the MCP process, whose session is the READER of the file the server writes (share.SharedSession): it has no socket, so every command raised
`Unavailable` at `run_blocking`. The commands now go to the server through a signed spool folder and run there through the same connector method. Against the fake
IB Gateway; synthetic data only."""
from __future__ import annotations

import threading

import pytest
from broker import harnesses_connectors as hc
from broker_orders_support import connections, desks_db, env, db, keys  # noqa: F401  (fixtures)
from test_ibkr_orders import ibkr  # noqa: F401  (fixture: the fake Gateway, the live session and the connector)

from hokma.broker import ibkr as ibkr_module
from hokma.broker.contract import NotSupported
from hokma.broker.external import ConnectorError
from hokma.broker.ibkr import session as sessions
from hokma.broker.ibkr import share


class Server:
    """What the server process does: look at the spool and run the commands through the connector."""

    def __init__(self, folder, broker) -> None:
        self.folder, self.stop = folder, threading.Event()
        self.run = share.run_on_server                          # the production path: a connector of its own, opened on the database
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self) -> None:
        while not self.stop.is_set():
            share.serve_commands(self.folder, self.run)
            self.stop.wait(0.02)


@pytest.fixture
def server(ibkr, tmp_path):
    held = Server(tmp_path, ibkr.broker)
    yield tmp_path, ibkr
    held.stop.set()


def test_the_chat_previews_and_places_through_the_server(server):
    folder, ibkr = server
    order = hc.neutral("EQ:SPY", limit="490", fingerprint=ibkr.fp(1))
    preview = share.forward("preview_order", (ibkr.id, order), folder, 10)
    assert preview["initMarginChange"] is not None and [s for s in ibkr.sent() if not s.order.whatIf] == []                       # a what if, nothing was sent as an order
    from desks_support import make_desk
    from hokma.broker import desk_accounts

    desk = make_desk(ibkr.db)                                    # an order of the chat always carries the context of its desk (it is checked again in the server)
    desk_accounts.add_account(desk["id"], ibkr.id, db=ibkr.db)
    context = {"desk_id": desk["id"], "strategy_key": "principal", "by_owner": True, "agent": None, "order": None, "order_id": None}
    placed = share.forward("place_order", (ibkr.id, order), folder, 10, context=context)
    assert placed["status"] in ("WORKING", "PARTIALLY_FILLED", "FILLED") and len([s for s in ibkr.sent() if not s.order.whatIf]) == 1
    assert share.forward("cancel_order", (ibkr.id, placed["order_id"]), folder, 10)["status"] == "CANCELED"


def test_what_the_connector_refuses_comes_back_as_the_same_error(server):
    folder, ibkr = server
    with pytest.raises(NotSupported):
        share.forward("cancel_order", (ibkr.id, "999999"), folder, 10)
    with pytest.raises(ConnectorError) as raised:
        share.forward("preview_order", (ibkr.id, {"legs": []}), folder, 10)
    assert raised.value.code != "unavailable"


def test_the_connector_of_the_chat_process_forwards_instead_of_saying_not_connected(server, monkeypatch):
    folder, ibkr = server
    reader = share.SharedSession()
    assert reader.forwards_commands
    seen = []
    monkeypatch.setattr(sessions, "get_session", lambda: reader)
    monkeypatch.setattr(share, "forward", lambda method, args, *rest: seen.append((method, args)) or {"forwarded": method})
    assert ibkr.broker.preview_order(ibkr.id, {"x": 1}) == {"forwarded": "preview_order"}
    assert ibkr.broker.place_order(ibkr.id, {"x": 1}) == {"forwarded": "place_order"}
    assert [m for m, _ in seen] == ["preview_order", "place_order"]


def test_a_request_nobody_signed_or_nobody_picked_up_is_never_run(server, tmp_path):
    folder, ibkr = server
    spool = folder / share.COMMAND_FOLDER
    spool.mkdir(exist_ok=True)
    (spool / "x.req").write_text('{"body":"{\\"id\\":\\"x\\",\\"at\\":0,\\"method\\":\\"place_order\\",\\"args\\":[1,{}]}","sig":"00"}')
    assert share.serve_commands(folder, lambda m, a: pytest.fail("ran an unsigned command")) == 0
    assert [s for s in ibkr.sent() if not s.order.whatIf] == []


def test_with_no_server_the_command_is_withdrawn_and_nothing_stays_for_later(ibkr, tmp_path):
    with pytest.raises(ConnectorError) as raised:
        share.forward("place_order", (ibkr.id, hc.neutral("EQ:SPY", limit="490", fingerprint=ibkr.fp(2))), tmp_path, 0.3)
    assert raised.value.code == "unavailable"
    assert list((tmp_path / share.COMMAND_FOLDER).glob("*.req")) == []


def _queue(folder, ident, method, args, at=None, key=None):
    """A request as the chat process would leave it (signed), with a chosen id and time."""
    import json
    import time

    spool = folder / share.COMMAND_FOLDER
    body = json.dumps({"id": ident, "at": time.time() if at is None else at, "method": method, "args": args}, default=share._to_json, separators=(",", ":"))
    share._put(spool / f"{ident}.req", share._signed(body, key or share._key()))


def test_a_repeated_request_with_the_same_id_runs_once(ibkr, tmp_path):
    ran = []
    run = lambda m, a: ran.append(m) or {"order_id": "1", "status": "WORKING"}  # noqa: E731
    _queue(tmp_path, "same-id-1", "place_order", [ibkr.id, {}])
    assert share.serve_commands(tmp_path, run) == 1
    _queue(tmp_path, "same-id-1", "place_order", [ibkr.id, {}])                 # a copy of the file put back
    assert share.serve_commands(tmp_path, run) == 0 and ran == ["place_order"]
    assert list((tmp_path / share.COMMAND_FOLDER).glob("*.req")) == []


def test_the_ids_remembered_are_bounded_and_forgotten_after_the_ttl():
    share._executed.clear()
    assert share._first_time("a", 100.0) and not share._first_time("a", 101.0)
    assert share._first_time("a", 100.0 + share.REPLAY_TTL + 1)                  # forgotten
    for n in range(share.REPLAY_MAX + 50):
        share._first_time(f"id{n}", 1000.0 + n * 0.001)
    assert len(share._executed) <= share.REPLAY_MAX


def test_an_expired_request_is_never_run(ibkr, tmp_path):
    import time

    _queue(tmp_path, "old-1", "place_order", [ibkr.id, {}], at=time.time() - share.COMMAND_MAX_AGE - 5)
    assert share.serve_commands(tmp_path, lambda m, a: pytest.fail("ran an expired command")) == 0
    assert [s for s in ibkr.sent() if not s.order.whatIf] == []


def test_orders_switched_off_between_queueing_and_running_refuse_place_but_not_preview(server):
    folder, ibkr = server
    with ibkr.db.write() as u:
        row = hc._row(u, "ibkr")
        u.broker.set_broker_config(row.id, {**row.config, "orders_enabled": False})
    order = hc.neutral("EQ:SPY", limit="490", fingerprint=ibkr.fp(9))
    with pytest.raises(ConnectorError) as raised:
        share.forward("place_order", (ibkr.id, order), folder, 10)
    assert raised.value.code == "orders_off" and [s for s in ibkr.sent() if not s.order.whatIf] == []
    assert share.forward("preview_order", (ibkr.id, order), folder, 10)["initMarginChange"] is not None


def test_the_key_is_loaded_only_when_there_is_a_request(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(share, "_key", lambda: calls.append(1))
    assert share.serve_commands(tmp_path, lambda m, a: None) == 0 and calls == []
