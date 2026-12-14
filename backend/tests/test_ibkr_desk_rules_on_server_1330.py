"""Bug 1330 (1.8.16): an order of the chat for IBKR is checked in the chat process and sent by the server a moment later. The server repeats the rules of the desk
(account still of the desk and of its strategy, desk active, switch on, and for an agent the limits and the guards) before anything reaches IBKR: the race of an
account taken out of the desk, or a desk paused, between the check and the send. Against the fake IB Gateway; synthetic data only."""
from __future__ import annotations

import pytest
from broker import harnesses_connectors as hc
from broker_orders_support import connections, desks_db, env, db, keys, limit  # noqa: F401  (fixtures)
from desks_support import make_desk
from test_ibkr_commands_1325 import Server, server  # noqa: F401  (fixture: the spool server on the fake Gateway)
from test_ibkr_orders import ibkr  # noqa: F401  (fixture: the fake Gateway, the live session and the connector)

from hokma.broker import desk_accounts
from hokma.broker.external import ConnectorError
from hokma.broker.ibkr import share
from hokma.desks import service as desks


def _context(desk_id, *, by_owner=False, order=None):
    return {"desk_id": desk_id, "strategy_key": "principal", "by_owner": by_owner, "agent": "desk-chief", "order": order or limit("BUY", 1, "490.00"), "order_id": None}


def _place(ibkr, folder, context):
    order = hc.neutral("EQ:SPY", limit="490", fingerprint=ibkr.fp(1))
    return share.forward("place_order", (ibkr.id, order), folder, 10, context=context)


@pytest.fixture
def linked(server):
    folder, ibkr = server
    desk = make_desk(ibkr.db)
    desk_accounts.add_account(desk["id"], ibkr.id, db=ibkr.db)
    return folder, ibkr, desk["id"]


def _sent(ibkr):
    return [s for s in ibkr.sent() if not s.order.whatIf]


def test_an_order_of_an_agent_of_a_desk_that_still_has_the_account_goes(linked):
    folder, ibkr, desk_id = linked
    assert _place(ibkr, folder, _context(desk_id))["status"] in ("WORKING", "PARTIALLY_FILLED", "FILLED") and len(_sent(ibkr)) == 1


def test_the_account_taken_out_of_the_desk_after_the_chat_checked_is_refused_and_nothing_is_sent(linked):
    folder, ibkr, desk_id = linked
    with ibkr.db.write() as u:
        u.session.execute("DELETE FROM desk_strategy_accounts WHERE desk_id = :d", {"d": desk_id})
    desk_accounts.remove_account(desk_id, ibkr.id, db=ibkr.db)               # the race: the owner took the account out while the order waited in the spool
    with pytest.raises(ConnectorError) as raised:
        _place(ibkr, folder, _context(desk_id))
    assert raised.value.code == share.DESK_RULE_CODE and "no longer" in str(raised.value) and _sent(ibkr) == []


def test_a_desk_paused_after_the_chat_checked_is_refused(linked):
    folder, ibkr, desk_id = linked
    from broker_orders_support import set_status

    set_status(type("R", (), {"desk_id": desk_id, "db": ibkr.db, "fake": type("F", (), {"calls": []})()}), "paused")
    with pytest.raises(ConnectorError) as raised:
        _place(ibkr, folder, _context(desk_id))
    assert raised.value.code == share.DESK_RULE_CODE and _sent(ibkr) == []


def test_an_order_of_an_agent_over_the_capital_of_the_desk_is_refused_but_the_one_the_owner_approved_only_meets_the_gate(linked):
    folder, ibkr, desk_id = linked
    desks.update_desk(desk_id, {"capital": 100}, db=ibkr.db)
    big = _context(desk_id, order=limit("BUY", 500, "490.00"))
    with pytest.raises(ConnectorError) as raised:
        _place(ibkr, folder, big)
    assert raised.value.code == share.DESK_RULE_CODE and "committed" in str(raised.value) and _sent(ibkr) == []
    assert _place(ibkr, folder, {**big, "by_owner": True})["order_id"] and len(_sent(ibkr)) == 1


def test_an_order_with_no_context_is_refused_and_a_cancellation_does_not_need_one(linked):
    folder, ibkr, desk_id = linked
    for method in ("place_order", "replace_order"):
        args = (ibkr.id, hc.neutral("EQ:SPY", limit="490", fingerprint=ibkr.fp(1))) if method == "place_order" else (ibkr.id, "1", hc.neutral("EQ:SPY", limit="490", fingerprint=ibkr.fp(1)))
        with pytest.raises(ConnectorError) as raised:
            share.forward(method, args, folder, 10)
        assert raised.value.code == share.DESK_RULE_CODE and "no context" in str(raised.value)
    assert _sent(ibkr) == []
    placed = _place(ibkr, folder, _context(desk_id))
    assert share.forward("cancel_order", (ibkr.id, placed["order_id"]), folder, 10)["status"] == "CANCELED"          # no context asked of a cancellation
