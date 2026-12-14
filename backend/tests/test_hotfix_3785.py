"""Hokma 1.8.18 (task 3785): the owner writes in the chat of a desk. His order goes out as his, on the accounts of that desk, with no approval and with only the hard limits; the desks that
exist (a mandate that says "no orders", level 2) are put in the way of operating alone with no step by hand."""
from __future__ import annotations

import json

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db, make_desk  # noqa: F401  (fixture and helper)
from exec_support import proposal, ready  # noqa: F401  (fixtures)
from nt8_support import wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import connect_addon, desk, nt, with_account  # noqa: F401  (fixtures and helpers of the bridge tests)

from hokma.broker import service
from hokma.desks import service as desks
from hokma.exec import levels
from hokma.kit import hokma_tools
from hokma.kit.tool_registry import ToolError


def _commands(addon, t="place"):
    return [c for c in addon.commands if c["t"] == t]


def _full():
    from nt8_support import FULL

    return FULL


def _owner_account_nt(nt):
    from nt8_support import FULL  # noqa: F401

    addon = connect_addon(nt)
    local = with_account(nt, addon, fields={"net_liq": 100_000.0, "realized_pl": 0.0, "unrealized_pl": 0.0})
    return addon, local


def _chat_of_desk(agent="desk-chief", *, task=None, chat=True):
    c = hokma_tools.Caller({"HOKMA_AGENT": agent, "HOKMA_CONVERSATION_ID": "5", **({"HOKMA_TASK_ID": str(task)} if task else {})})
    c.desk_chat = chat
    return c


# ----------------------------------------------------------------------------------------------- the owner in the chat of a desk

def test_the_owner_asks_in_the_chat_of_a_desk_and_the_order_goes_out_on_the_account_of_that_desk(desk, monkeypatch):
    monkeypatch.setattr("hokma.db.get_database", lambda: desk.nt.db)
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: desk.r.desk_id)
    place = hokma_tools.TOOLS["account_order_place"][3]
    answer = json.loads(place(None, _chat_of_desk(), {"account_id": desk.local, "symbol": "MNQ", "side": "buy", "qty": 1, "stop_loss": "20950", "take_profit": "21100"}))
    assert answer["status"] == "sent" and answer["approved_by"] == "owner"
    assert wait_for(lambda: _commands(desk.addon))
    command = _commands(desk.addon)[0]
    assert command["qty"] == 1 and command["stop_loss"] == 20950.0 and command["side"] == "buy"
    moved = json.loads(hokma_tools.TOOLS["account_position_list"][3](None, _chat_of_desk(), {"account_id": desk.local}))
    assert "positions" in moved


def test_a_desk_chat_is_refused_on_an_account_of_another_desk_and_a_run_with_a_task_is_not_the_owner(desk, monkeypatch):
    monkeypatch.setattr("hokma.db.get_database", lambda: desk.nt.db)
    place = hokma_tools.TOOLS["account_order_place"][3]
    args = {"account_id": desk.local, "symbol": "MNQ", "side": "buy", "qty": 1}
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: desk.r.desk_id + 999)             # an account that is not of its desk
    with pytest.raises(ToolError) as other:
        place(None, _chat_of_desk(), args)
    assert other.value.code == "blocked"
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: desk.r.desk_id)
    with pytest.raises(ToolError):                                                                # no positive identity of the chat (a helper, a run with a task)
        place(None, _chat_of_desk(task=9, chat=False), args)
    assert not _commands(desk.addon)


def test_the_desk_chat_identity_needs_the_hook_a_conversation_and_no_task(tmp_path):
    folder = tmp_path / "guard" / "identity"
    folder.mkdir(parents=True)
    env_chat = {"HOKMA_IDENTITY_HOOK": "1", "HOKMA_AGENT": "desk-chief", "HOKMA_CONVERSATION_ID": "5"}

    def claim(name, body):
        (folder / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")

    claim("a", {"main": True})
    got = hokma_tools.caller_for("a", str(tmp_path), env_chat)
    assert got.desk_chat is True and got.main_chat is False
    claim("b", {"main": True})
    assert hokma_tools.caller_for("b", str(tmp_path), {**env_chat, "HOKMA_TASK_ID": "7"}).desk_chat is False        # a run with its task
    claim("c", {"agent": "some-helper"})
    assert hokma_tools.caller_for("c", str(tmp_path), env_chat).desk_chat is False                              # a helper inside the chat
    assert hokma_tools.caller_for("none", str(tmp_path), env_chat).desk_chat is False                           # no hook file: no identity
    claim("d", {"main": True})
    assert hokma_tools.caller_for("d", str(tmp_path), {k: v for k, v in env_chat.items() if k != "HOKMA_IDENTITY_HOOK"}).desk_chat is False


# ------------------------------------------------------------------------------------------- the desks that exist, put in the way of operating alone

@pytest.mark.parametrize("old", [
    "El desk no envia ordenes. Opera NQ con la EMA.",
    "Opera NQ con la EMA. El desk tampoco manda ordenes, solo analiza.",
    "Trade NQ with the EMA. The desk does not send orders. Analysis only.",
    "Trade NQ with the EMA. The desk only analyzes.",
])
def test_a_sentence_that_bans_orders_is_replaced_and_the_rest_of_the_mandate_stays(old):
    new = desks.alone_mandate(old)
    assert desks.alone_mandate(new) == new                                                             # a second pass changes nothing
    assert "EMA" in new and new != old
    assert desks._NO_ORDERS.search(new) is None
    assert "operates alone" in new or "opera sola" in new


@pytest.mark.parametrize("rule", [
    "No operar fuera del horario RTH, las ordenes se limitan a 2 contratos.",
    "Never place orders without a stop.",
    "No orders outside RTH.",
    "Opera solo en RTH, no coloca ordenes de mercado en el open.",
    "Solo analiza la liquidez antes de entrar.",
    "The desk never sends orders above 2 contracts.",
])
def test_a_rule_of_risk_of_the_owner_is_never_touched(rule):
    text = f"Trade NQ. {rule} Stop 2 ATR."
    assert desks.alone_mandate(text) == text


def test_a_mandate_with_no_ban_is_left_alone():
    text = "Trade NQ 5 minutes. Stop 2 ATR, target 2R. One contract."
    assert desks.alone_mandate(text) == text


def test_the_start_rewrites_the_mandate_in_the_base_and_in_the_desk_file(desks_db):
    from pathlib import Path

    made = make_desk(desks_db, name="Laboratorio NQ", mandate="Opera NQ con la EMA. El desk no envia ordenes.")
    desk_id = made["id"] if isinstance(made, dict) else made.id
    with desks_db.read() as u:
        folder = Path(u.projects.find(u.desks.find(desk_id).project_id).path)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "CLAUDE.md").write_text("# Laboratorio NQ\n\n## Mandate\n\nOpera NQ con la EMA. El desk no envia ordenes.\n\n## Capital\n\nx\n", encoding="utf-8")
    assert "Laboratorio NQ" in desks.refresh_operate_alone(desks_db)
    with desks_db.read() as u:
        mandate = u.desks.find(desk_id).mandate
    assert "Opera NQ con la EMA." in mandate and "no envia ordenes" not in mandate
    assert "no envia ordenes" not in (folder / "CLAUDE.md").read_text(encoding="utf-8") and mandate in (folder / "CLAUDE.md").read_text(encoding="utf-8")
    assert desks.refresh_operate_alone(desks_db) == []                                                  # a second start changes nothing


def test_the_migration_takes_level_2_to_1_and_keeps_the_rules_the_owner_wrote(desks_db):
    from pathlib import Path

    import hokma.db as dbpkg

    made = make_desk(desks_db, name="Level two")
    desk_id = made["id"] if isinstance(made, dict) else made.id
    rules = json.dumps({"id": "mine", "max_qty": 2})
    with desks_db.write() as u:
        u.session.execute("DELETE FROM desk_autonomy WHERE desk_id = :d", {"d": desk_id})
        u.session.execute("INSERT INTO desk_autonomy (desk_id, level, rules_json, approved_by) VALUES (:d, 2, :r, 'owner')", {"d": desk_id, "r": rules})
    sql = (Path(dbpkg.__file__).parent / "migrations" / "0048_desks_operate_alone.sql").read_text(encoding="utf-8")
    statement = "UPDATE" + sql.split("UPDATE", 1)[1]
    with desks_db.write() as u:
        u.session.execute(statement.strip().rstrip(";"))
    level, kept = levels.get_level(desk_id, db=desks_db)
    assert level == 1 and kept == json.loads(rules)
    with desks_db.read() as u:
        assert u.session.one("SELECT approved_by FROM desk_autonomy WHERE desk_id = :d", {"d": desk_id})["approved_by"] == "owner"


def test_a_desk_with_the_old_mandate_sends_the_order_of_its_agent_to_the_addon(desk):
    from hokma.exec import submit
    from hokma.broker.service import Who

    with desk.nt.db.write() as u:
        u.desks.update(desk.r.desk_id, mandate="Opera NQ. El desk no envia ordenes, solo analiza.")
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    desks.refresh_operate_alone(desk.nt.db)                                         # the start of the app
    result = submit.submit(proposal(desk.r, side="buy", qty="1", origin="desk"), who=Who(agent="desk-chief"), db=desk.nt.db)
    assert result.status == "sent", (result.status, result.code, result.why)
    assert wait_for(lambda: _commands(desk.addon))


# ------------------------------------------------------------------------------------------ the stop and the target are one pair (bug A)

def _leg(tag, order_id, state, side="sell", **extra):
    from nt8_support import NAME

    return {"account": NAME, "order_id": order_id, "client_tag": tag, "instrument": "MNQ 03-27", "side": side, "type": "stop", "qty": 1, "filled": 0, "state": state, **extra}


@pytest.mark.parametrize("done_tag,done_id,other_id", [("hk-abc-sl", "sl1", "tp1"), ("hk-abc-tp", "tp1", "sl1")])
def test_when_the_stop_or_the_target_fills_the_other_leg_is_canceled(nt, done_tag, done_id, other_id):
    addon, local = _owner_account_nt(nt)
    addon.send("order", _leg("hk-abc-sl", "sl1", "working"))
    addon.send("order", _leg("hk-abc-tp", "tp1", "working", type="limit"))
    assert wait_for(lambda: len(nt.bridge.cache.orders(_full())) == 2)
    addon.send("order", _leg(done_tag, done_id, "filled", filled=1))
    assert wait_for(lambda: _commands(addon, "cancel"))
    assert [c["order_id"] for c in _commands(addon, "cancel")] == [other_id]


def test_when_a_leg_is_canceled_the_other_one_is_canceled_and_an_entry_order_is_never_touched(nt):
    addon, local = _owner_account_nt(nt)
    addon.send("order", _leg("hk-abc-sl", "sl1", "working"))
    addon.send("order", _leg("hk-abc-tp", "tp1", "working", type="limit"))
    addon.send("order", _leg("hk-xyz", "e1", "working", side="buy"))
    assert wait_for(lambda: len(nt.bridge.cache.orders(_full())) == 3)
    addon.send("order", _leg("hk-xyz", "e1", "cancelled", side="buy"))                                 # an entry that is canceled has no pair
    import time

    time.sleep(0.5)
    assert not _commands(addon, "cancel")
    addon.send("order", _leg("hk-abc-sl", "sl1", "cancelled"))
    assert wait_for(lambda: _commands(addon, "cancel"))
    assert [c["order_id"] for c in _commands(addon, "cancel")] == ["tp1"]


def test_the_echo_of_the_cancel_does_not_cancel_again(nt):
    addon, local = _owner_account_nt(nt)
    addon.send("order", _leg("hk-abc-sl", "sl1", "working"))
    addon.send("order", _leg("hk-abc-tp", "tp1", "working", type="limit"))
    assert wait_for(lambda: len(nt.bridge.cache.orders(_full())) == 2)
    addon.send("order", _leg("hk-abc-sl", "sl1", "filled", filled=1))
    assert wait_for(lambda: _commands(addon, "cancel"))
    addon.send("order", _leg("hk-abc-tp", "tp1", "cancelled", type="limit"))                          # NinjaTrader tells that the target is canceled: its pair is not working
    import time

    time.sleep(0.5)
    assert [c["order_id"] for c in _commands(addon, "cancel")] == ["tp1"]


# ------------------------------------------------------------------------------------------------------------ the contract (bug B)

def test_the_indices_list_only_the_quarterly_months_and_mnq_on_14_dec_2026_is_march_2027():
    import datetime as dt

    from hokma.broker import owner_orders
    from hokma.contracts import expiry

    for root in ("NQ", "MNQ", "ES", "MES"):
        assert [m.month for m in expiry.listed_months(root, dt.date(2026, 12, 1), dt.date(2027, 12, 31))] == [12, 3, 6, 9, 12]
    assert owner_orders.front_future("MNQ", dt.date(2026, 12, 14)) == "FUT:MNQ:2027-03"
    assert owner_orders.front_future("MNQ", dt.date(2027, 3, 1)) == "FUT:MNQ:2027-03"
    assert owner_orders.front_future("MNQ", dt.date(2027, 3, 12)) == "FUT:MNQ:2027-06"            # eight days before the last day of trading NinjaTrader rolls


@pytest.mark.parametrize("name", ["MNQ 01-27", "FUT:MNQ:2027-01", "NQ 02-27", "mes 11-26"])
def test_a_month_that_the_root_does_not_list_is_refused_before_anything_is_sent(name):
    from hokma.broker import owner_orders
    from hokma.broker.service import BrokerError

    with pytest.raises(BrokerError) as refused:
        owner_orders.contract_of(name)
    assert refused.value.code == "no_instrument" and "lists only the months" in refused.value.message


def test_the_connector_refuses_a_month_that_does_not_exist_even_from_a_desk(desk):
    from hokma.exec import submit

    result = submit.submit(proposal(desk.r, contract="FUT:NQ:2027-01", side="buy", qty="1", origin="desk", stop_loss=None), who=AGENT_DESK, db=desk.nt.db)
    assert result.status != "sent" and not _commands(desk.addon)


AGENT_DESK = service.Who(agent="desk-chief")


def test_a_leg_that_fills_in_part_shrinks_the_other_one_and_never_cancels_it(nt):
    addon, local = _owner_account_nt(nt)
    addon.send("order", _leg("hk-abc-sl", "sl1", "working", qty=3))
    addon.send("order", _leg("hk-abc-tp", "tp1", "working", type="limit", qty=3))
    assert wait_for(lambda: len(nt.bridge.cache.orders(_full())) == 2)
    addon.send("order", _leg("hk-abc-tp", "tp1", "partfilled", type="limit", qty=3, filled=1))          # 1 of 3 filled: 2 are still open
    assert wait_for(lambda: _commands(addon, "modify"))
    assert [(c["order_id"], c["qty"]) for c in _commands(addon, "modify")] == [("sl1", 2)] and not _commands(addon, "cancel")
    addon.send("order", _leg("hk-abc-tp", "tp1", "filled", type="limit", qty=3, filled=3))              # the rest fills: now the stop goes
    assert wait_for(lambda: _commands(addon, "cancel"))
    assert [c["order_id"] for c in _commands(addon, "cancel")] == ["sl1"]


def test_a_tag_that_is_not_of_hokma_or_has_no_base_or_another_instrument_is_never_touched(nt):
    import time

    addon, local = _owner_account_nt(nt)
    for tag_sl, tag_tp in (("mine-sl", "mine-tp"), ("hk--sl", "hk--tp")):                                  # the owner's own names, and a prefix with no base
        addon.send("order", _leg(tag_sl, tag_sl, "working"))
        addon.send("order", _leg(tag_tp, tag_tp, "working", type="limit"))
        addon.send("order", _leg(tag_sl, tag_sl, "filled", filled=1))
    addon.send("order", _leg("hk-zzz-sl", "zsl", "working"))
    addon.send("order", _leg("hk-zzz-tp", "ztp", "working", type="limit", instrument="MNQ 06-27"))      # same tag base, another instrument
    addon.send("order", _leg("hk-zzz-sl", "zsl", "filled", filled=1))
    time.sleep(0.7)
    assert not _commands(addon, "cancel") and not _commands(addon, "modify")
