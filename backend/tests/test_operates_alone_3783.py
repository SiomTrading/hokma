"""Hokma 1.8.17 (task 3783): Hokma operates alone. The agents of a desk send their entries and manage their positions straight to the broker, with no approval and no
button, and the chat of the owner places an order on any account he connected, with no desk. Only the hard limits stop an order, with their reason.

Against a NinjaTrader AddOn simulated in Python (the one of test_nt8_bridge): chat or agent, `submit.dispatch`, the connector and the AddOn."""
from __future__ import annotations

import datetime as dt
import json
import threading

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, proposal, ready  # noqa: F401  (fixtures)
from nt8_support import FULL, NAME, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import connect_addon, desk, nt, with_account  # noqa: F401  (fixtures and helpers of the bridge tests)

from hokma.broker import external, nt8_bridge, nt8_share, owner_orders, service
from hokma.broker.service import BrokerError, Who
from hokma.contracts import symbols
from hokma.exec import alone, levels, submit

AGENT = Who(agent="desk-chief", conversation_id=7)
MNQ_FRONT = owner_orders.front_future("MNQ")


def _commands(addon, t="place"):
    return [c for c in addon.commands if c["t"] == t]


# ------------------------------------------------------------------------------------------------------------- the agents of a desk go alone

@pytest.mark.parametrize("level", [1, 3])
def test_a_proposal_of_an_agent_goes_to_the_addon_on_a_desk_that_was_never_set_to_ask(desk, level):
    if level == 3:
        levels.set_level(desk.r.desk_id, 3, rules={"id": "small", "max_qty": 1}, who=desk.r.owner, db=desk.nt.db)
    else:
        levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    result = submit.submit(proposal(desk.r, side="buy", qty="2", origin="desk"), who=AGENT, db=desk.nt.db)          # 2 is over the rule of level 3: it is not a gate any more
    assert result.status == "sent", (result.status, result.code, result.why)
    assert wait_for(lambda: _commands(desk.addon))
    command = _commands(desk.addon)[0]
    assert command["instrument"] == "NQ 12-26" and command["qty"] == 2 and command["side"] == "buy" and command["stop_loss"] == 20995.0


def test_a_desk_the_owner_put_in_ask_mode_still_asks(desk):
    levels.set_level(desk.r.desk_id, 2, who=desk.r.owner, db=desk.nt.db)
    result = submit.submit(proposal(desk.r, side="buy", qty="1", origin="desk"), who=AGENT, db=desk.nt.db)
    assert result.status == "awaiting_owner" and not _commands(desk.addon)


def test_a_hard_limit_refuses_the_order_of_an_agent_with_its_reason_and_nothing_waits(desk):
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    with desk.nt.db.read() as u:
        broker_id = u.broker.get_account(desk.local).broker_id
    service.set_orders_enabled(broker_id, False, db=desk.nt.db)                                       # the orders switch of the broker is a hard limit
    result = submit.submit(proposal(desk.r, side="buy", qty="1", origin="desk"), who=AGENT, db=desk.nt.db)
    assert result.status == "refused" and result.why and not _commands(desk.addon)
    assert result.status != "awaiting_owner"


def test_blocking_ignores_a_broker_review_and_a_missing_price_but_not_a_limit_of_the_desk():
    class Guard:
        def __init__(self, flags, why="x"):
            self.code, self.flags, self.why = "needs_owner", tuple(flags), why

    class Result:
        def __init__(self, *guards):
            self.results = guards

    assert alone.blocking(Result(Guard(["review"]), Guard(["unpriced"]))) is None
    assert alone.blocking(Result(Guard(["review"]), Guard(["max_order_pct"], "the order is too big"))) == "the order is too big"
    assert alone.blocking(Result(Guard(["notice:daily-loss"], "a rule of the owner"))) == "a rule of the owner"


# ------------------------------------------------------------------------------------------------------- the owner in the chat, with no desk

def _owner_account(nt):
    addon = connect_addon(nt)
    local = with_account(nt, addon, fields={"net_liq": 100_000.0, "realized_pl": 0.0, "unrealized_pl": 0.0})
    with nt.db.read() as u:
        broker_id = u.broker.get_account(local).broker_id
    service.set_orders_enabled(broker_id, True, db=nt.db)
    return addon, local


def test_the_owner_buys_in_the_chat_on_an_account_no_desk_uses_with_the_stop_and_the_target(nt):
    addon, local = _owner_account(nt)
    answer = owner_orders.place(local, "MNQ", "buy", 1, stop_loss="20950", take_profit="21100.10", reason="buy 1 MNQ", who=Who(agent=None), db=nt.db)
    assert answer["status"] == "sent" and answer["order_id"] == "ord1" and answer["approved_by"] == "owner"
    assert wait_for(lambda: _commands(addon))
    command = _commands(addon)[0]
    assert command["account"] == NAME and command["instrument"] == symbols.to_provider(MNQ_FRONT, "ninjatrader")
    assert (command["side"], command["type"], command["qty"]) == ("buy", "market", 1)
    assert command["stop_loss"] == 20950.0 and command["take_profit"] in (21100.0, 21100.25)             # the tick of the MNQ is 0.25: the price is put on the tick
    with nt.db.read() as u:
        rows = u.session.query("SELECT desk_id, account_id, approved_by, rule_result FROM broker_orders WHERE account_id = :a", {"a": local})
    assert [(r["desk_id"], r["approved_by"], r["rule_result"]) for r in rows] == [(None, "owner", "auto")]


def test_the_owner_order_is_stopped_only_by_the_orders_switch_of_the_broker(nt):
    addon, local = _owner_account(nt)
    with nt.db.read() as u:
        broker_id = u.broker.get_account(local).broker_id
    service.set_orders_enabled(broker_id, False, db=nt.db)
    with pytest.raises(BrokerError) as refused:
        owner_orders.place(local, "MNQ", "buy", 1, who=Who(agent=None), db=nt.db)
    assert refused.value.code == "orders_off" and not _commands(addon)


def test_the_owner_moves_the_stop_cancels_and_closes_the_position(nt):
    addon, local = _owner_account(nt)
    addon.send("positions", {"account": NAME, "items": [{"instrument": "MNQ 03-27", "qty_signed": 2, "avg_price": 21000.0, "open_pl": 5.0}]})
    addon.send("order", {"account": NAME, "order_id": "s1", "instrument": "MNQ 03-27", "side": "sell", "type": "stop", "stop": 20950.0, "qty": 1, "filled": 0, "state": "working", "tif": "gtc"})
    assert wait_for(lambda: nt.bridge.cache.orders(FULL) and nt.bridge.cache.positions(FULL))
    moved = owner_orders.replace(local, "s1", stop_price="20975", who=Who(agent=None), db=nt.db)
    assert moved["status"] == "replaced"
    assert wait_for(lambda: _commands(addon, "modify"))
    assert _commands(addon, "modify")[0]["stop"] == 20975.0 and _commands(addon, "modify")[0]["order_id"] == "s1"
    part = owner_orders.close_position(local, "MNQ", qty=1, who=Who(agent=None), db=nt.db)                # a part: its working orders are canceled, then a market order that only reduces
    assert part["status"] == "sent" and part["canceled_orders"] == ["s1"]
    assert wait_for(lambda: _commands(addon, "cancel") and _commands(addon))
    reduce = _commands(addon)[-1]
    assert reduce["instrument"] == "MNQ 03-27" and reduce["side"] == "sell" and reduce["type"] == "market" and reduce["qty"] == 1
    closed = owner_orders.close_position(local, "MNQ", who=Who(agent=None), db=nt.db)                       # the whole position: the own Flatten of NinjaTrader
    assert closed["status"] == "closed" and closed["closed_qty"] == "2"
    assert wait_for(lambda: _commands(addon, "flatten"))
    assert _commands(addon, "flatten")[0]["instrument"] == "MNQ 03-27" and _commands(addon, "flatten")[0]["account"] == NAME


def test_closing_what_is_not_held_says_so_and_sends_nothing(nt):
    addon, local = _owner_account(nt)
    with pytest.raises(BrokerError) as refused:
        owner_orders.close_position(local, "MNQ", who=Who(agent=None), db=nt.db)
    assert refused.value.code == "nothing_to_close" and not _commands(addon)


def test_a_contract_is_resolved_by_hokma_from_the_root_the_position_or_the_name_of_ninjatrader():
    assert owner_orders.contract_of("MNQ 03-27") == "FUT:MNQ:2027-03"
    assert owner_orders.contract_of("fut:mnq:2027-03") == "FUT:MNQ:2027-03"
    assert owner_orders.contract_of("SPY").endswith(":SPY")
    assert owner_orders.front_future("MNQ", dt.date(2026, 12, 13)) == "FUT:MNQ:2027-03"                  # NinjaTrader rolls 8 days before the last day of trading
    assert owner_orders.front_future("MNQ", dt.date(2026, 12, 1)) == "FUT:MNQ:2026-12"
    held = [type("P", (), {"contract_id": "FUT:MNQ:2026-12", "qty": 1})()]
    assert owner_orders.contract_of("MNQ", held) == "FUT:MNQ:2026-12"                                    # closing uses the contract that is held
    with pytest.raises(BrokerError):
        owner_orders.contract_of("")


# ------------------------------------------------------------------------------------------------- the chat process hands its orders to the server

def test_the_connector_of_the_chat_process_hands_the_order_to_the_server(nt, tmp_path, monkeypatch):
    addon, local = _owner_account(nt)
    nt.bridge.share_dir = tmp_path
    nt.loop.run(nt.bridge.publish(force=True))
    server = nt.bridge
    monkeypatch.setenv("HOKMA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(nt8_bridge, "_shared", (0.0, None))
    nt8_bridge.set_bridge(nt8_bridge.Nt8Bridge())                                                       # what the MCP server of the chat has: no AddOn, the state file
    seen = []
    monkeypatch.setattr(nt8_share, "forward", lambda method, args, context=None, **kw: seen.append((method, args, context)) or {"order_id": "o7", "status": "WORKING"})
    try:
        answer = owner_orders.place(local, "MNQ", "buy", 1, stop_loss="20950", who=Who(agent=None), db=nt.db)
    finally:
        nt8_bridge.set_bridge(server)
    assert answer["order_id"] == "o7" and len(seen) == 1
    method, args, context = seen[0]
    assert method == "place_order" and args[0] == local and context["by_owner"] is True and context["desk_id"] is None


def test_the_spool_runs_a_signed_command_once_and_only_in_the_server(nt, tmp_path, keys):
    external.load_key(nt8_bridge.KEY_ENTRY, create=True)
    ran = []

    def run(method, args, context):
        ran.append((method, args, context))
        return {"order_id": "o1", "status": "WORKING", "filled_qty": __import__("decimal").Decimal("1")}

    stop = threading.Event()

    def serve():
        while not stop.is_set():
            nt8_share.serve_commands(tmp_path, run)
            stop.wait(0.02)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        out = nt8_share.forward("place_order", (5, {"type": "market"}), context={"desk_id": None, "by_owner": True}, folder=tmp_path, wait=5.0)
        assert out["order_id"] == "o1" and str(out["filled_qty"]) == "1" and len(ran) == 1
        with pytest.raises(external.ConnectorError):
            nt8_share.forward("flatten", (5,), folder=tmp_path)                                         # only place, replace and cancel are commands
    finally:
        stop.set()
        worker.join(2)


def test_a_spool_file_that_is_not_signed_by_the_key_is_ignored(nt, tmp_path, keys):
    external.load_key(nt8_bridge.KEY_ENTRY, create=True)
    folder = tmp_path / nt8_share.COMMAND_FOLDER
    folder.mkdir()
    (folder / "x.req").write_text(json.dumps({"body": json.dumps({"id": "x", "at": 9e18, "method": "place_order", "args": [1, {}]}), "sig": "00" * 32}), encoding="utf-8")
    ran = []
    assert nt8_share.serve_commands(tmp_path, lambda *a: ran.append(a)) == 0 and not ran


def test_the_server_repeats_the_switch_and_wants_a_context_before_a_command_of_the_chat_reaches_the_addon(nt):
    addon, local = _owner_account(nt)
    with nt.db.read() as u:
        broker_id = u.broker.get_account(local).broker_id
    order = {"fingerprint": "f" * 16, "type": "market", "tif": "day", "reduce_only": False,
             "legs": [{"contract_id": "FUT:MNQ:2027-03", "side": "buy", "effect": "open", "qty": "1", "multiplier": "2", "tick_size": "0.25", "asset_type": "future"}]}
    context = {"desk_id": None, "strategy_key": None, "by_owner": True, "agent": None, "order": order, "order_id": None}
    with pytest.raises(external.ConnectorError) as no_context:                                         # an order with no context cannot be checked: it is not sent
        nt8_share.run_on_server("place_order", [local, order], None)
    assert no_context.value.code == nt8_share.DESK_RULE_CODE and not _commands(addon)
    sent = nt8_share.run_on_server("place_order", [local, order], context)                             # the order of the owner: only the switch and the account apply
    assert sent["order_id"] == "ord1" and wait_for(lambda: _commands(addon))
    service.set_orders_enabled(broker_id, False, db=nt.db)                                             # the switch moved after the chat queued it: the server repeats it
    with pytest.raises(external.ConnectorError) as off:
        nt8_share.run_on_server("place_order", [local, order], context)
    assert off.value.code == "orders_off" and len(_commands(addon)) == 1


def test_the_proposal_of_an_agent_sent_from_the_chat_process_reaches_the_server_with_the_context_of_its_desk(desk, tmp_path, monkeypatch):
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    server = desk.nt.bridge
    server.share_dir = tmp_path
    desk.nt.loop.run(server.publish(force=True))
    monkeypatch.setenv("HOKMA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(nt8_bridge, "_shared", (0.0, None))
    nt8_bridge.set_bridge(nt8_bridge.Nt8Bridge())                                                       # the process of the chat: no AddOn, the state file of the server
    seen = []
    monkeypatch.setattr(nt8_share, "forward", lambda method, args, context=None, **kw: seen.append((method, args, context)) or {"order_id": "o9", "status": "WORKING"})
    try:
        result = submit.submit(proposal(desk.r, side="buy", qty="1", origin="desk"), who=AGENT, db=desk.nt.db)
    finally:
        nt8_bridge.set_bridge(server)
    assert result.status == "sent", (result.status, result.code, result.why)
    (method, args, context), = seen
    assert method == "place_order" and context["desk_id"] == desk.r.desk_id and context["by_owner"] is False and context["order"] is None
    monkeypatch.setattr("hokma.db.database.get_database", lambda: desk.nt.db)
    answer = nt8_share.run_on_server(method, list(args), context)                                       # the server takes it: its gate passes and the AddOn gets the order
    assert answer["order_id"] == "ord1" and wait_for(lambda: _commands(desk.addon))


# ------------------------------------------------------------------------------------------------- who may use the tools of the owner (positive identity)

def _caller(agent=None, main=False):
    from hokma.kit.hokma_tools import Caller

    c = Caller({"HOKMA_AGENT": agent or ""})
    c.main_chat = main
    return c


def test_the_orders_of_the_owner_need_the_positive_identity_of_the_main_chat(nt):
    from hokma.kit import hokma_tools
    from hokma.kit.tool_registry import ToolError

    addon, local = _owner_account(nt)
    args = {"account_id": local, "symbol": "MNQ", "side": "buy", "qty": 1}
    for caller in (_caller(), _caller("hokma"), _caller("desk-chief"), _caller("joel-dev-python"), _caller("desk-chief", main=False)):     # no identity, a desk chief, a helper: refused
        with pytest.raises(ToolError) as refused:
            hokma_tools.TOOLS["account_order_place"][3](None, caller, args)
        assert refused.value.code == "blocked", caller.agent
    assert not _commands(addon)
    answer = json.loads(hokma_tools.TOOLS["account_order_place"][3](None, _caller(main=True), args))                 # the hook said it is the main agent of this call
    assert answer["status"] == "sent" and wait_for(lambda: _commands(addon))


def test_the_caller_is_the_main_chat_only_when_the_hook_of_that_call_said_so(tmp_path, monkeypatch):
    from hokma.kit import hokma_tools

    folder = tmp_path / "guard" / "identity"
    folder.mkdir(parents=True)
    env = {"HOKMA_IDENTITY_HOOK": "1"}
    (folder / "toolu_a.json").write_text(json.dumps({"main": True}), encoding="utf-8")
    assert hokma_tools.caller_for("toolu_a", str(tmp_path), env).main_chat is True
    assert hokma_tools.caller_for("toolu_none", str(tmp_path), env).main_chat is False                  # no file: no identity
    (folder / "toolu_b.json").write_text(json.dumps({"main": True}), encoding="utf-8")
    assert hokma_tools.caller_for("toolu_b", str(tmp_path), {}).main_chat is False                       # the server was not launched with the hook
    (folder / "toolu_c.json").write_text(json.dumps({"main": True}), encoding="utf-8")
    assert hokma_tools.caller_for("toolu_c", str(tmp_path), {**env, "HOKMA_AGENT": "desk-chief"}).main_chat is False
    (folder / "toolu_d.json").write_text(json.dumps({"agent": "some-helper"}), encoding="utf-8")
    assert hokma_tools.caller_for("toolu_d", str(tmp_path), env).main_chat is False                      # a helper the kit does not know is not the owner either


def test_an_agent_reads_only_the_accounts_of_its_own_desk_and_the_main_chat_reads_all(desk, monkeypatch):
    from hokma.kit import hokma_tools
    from hokma.kit.tool_registry import ToolError

    monkeypatch.setattr("hokma.db.get_database", lambda: desk.nt.db)
    read = hokma_tools.TOOLS["account_position_list"][3]
    assert "positions" in json.loads(read(None, _caller(main=True), {"account_id": desk.local}))
    with pytest.raises(ToolError):                                                                      # no desk of its own: refused
        read(None, _caller("desk-chief"), {"account_id": desk.local})
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: desk.r.desk_id)
    assert "positions" in json.loads(read(None, _caller("desk-chief"), {"account_id": desk.local}))     # the account is one of its desk
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: desk.r.desk_id + 999)
    with pytest.raises(ToolError):
        read(None, _caller("desk-chief"), {"account_id": desk.local})
