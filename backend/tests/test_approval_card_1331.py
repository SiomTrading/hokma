"""Bug 1331 (task 3757): the order that waits for the owner shows in the chat as a card; the owner approves it there with a click, an agent cannot,
and the price the broker gives is used before an order is called "unpriced"."""
from types import SimpleNamespace

import pytest
from broker_orders_support import (PREVIEW_PATH, calls, connections, created, desks_db, env, db, fake, keys, limit, pos, ready, rows, sent, server)  # noqa: F401

from hokma.broker import price_source, service
from hokma.broker.service import BrokerError, Who
from hokma.exec import levels, notices, prefilter

AGENT = Who(agent="desk-chief", conversation_id=7, task_id=None)


@pytest.fixture
def events():
    got: list[dict] = []
    notices.set_publisher(got.append)
    yield got
    notices.set_publisher(None)


def _no_rule(ready):
    levels.set_level(ready.desk_id, 2, who=service.owner_who(), db=ready.db)


def test_an_order_that_needs_the_owner_publishes_a_card_and_the_owner_approves_it_with_one_click(ready, events):
    _no_rule(ready)
    answer = service.place(ready.desk_id, limit("BUY", 1, "10.00"), "start", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and answer["tell_the_owner"]
    card = next(e for e in events if e["type"] == "order_approval")
    assert card["decision_id"] == answer["decision_id"] and card["desk_id"] == ready.desk_id
    assert "BUY" in card["summary"] and "AAPL" in card["summary"] and card["why"] and card["expires_at"]
    done = service.approve_pending(answer["decision_id"], desk_id=ready.desk_id, who=service.owner_who(), db=ready.db)
    assert done["status"] == "sent"
    assert {"type": "order_approval_closed", "decision_id": answer["decision_id"], "outcome": "approved"} in events


def test_an_agent_cannot_approve_its_own_order_nor_set_the_mode(ready, events):
    _no_rule(ready)
    answer = service.place(ready.desk_id, limit("BUY", 1, "10.00"), "start", AGENT, db=ready.db)
    with pytest.raises(BrokerError) as raised:
        service.approve_pending(answer["decision_id"], desk_id=ready.desk_id, who=AGENT, db=ready.db)
    assert raised.value.code == "owner_required"
    with pytest.raises(Exception):
        levels.set_level(ready.desk_id, 3, rules=levels.default_rules(ready.desk_id, db=ready.db), who=AGENT, db=ready.db)
    assert levels.get_level(ready.desk_id, db=ready.db)[0] == 2


def test_the_pending_orders_that_already_exist_have_their_card(ready):
    _no_rule(ready)
    first = service.place(ready.desk_id, limit("BUY", 1, "10.00"), "one", AGENT, db=ready.db)
    cards = notices.approval_cards(ready.db)
    assert [c["decision_id"] for c in cards] == [first["decision_id"]]
    assert cards[0]["desk"] and "BUY" in cards[0]["summary"]


def test_approve_and_let_the_desk_trade_alone_sets_level_3_with_the_default_rule_and_back_to_ask(ready):
    _no_rule(ready)
    rules = levels.default_rules(ready.desk_id, db=ready.db)
    assert rules["id"] == levels.DEFAULT_RULE_ID and "max_qty" in rules
    levels.set_level(ready.desk_id, 3, rules=rules, who=service.owner_who(), db=ready.db)
    assert levels.get_level(ready.desk_id, db=ready.db)[0] == 3
    answer = service.place(ready.desk_id, limit("BUY", 1, "10.00"), "alone", AGENT, db=ready.db)
    assert answer["status"] == "sent" and answer["approved_by"] == "auto"
    levels.set_level(ready.desk_id, 1, who=service.owner_who(), db=ready.db)
    assert levels.get_level(ready.desk_id, db=ready.db) == (1, None)


def test_a_limit_order_is_valued_at_its_limit_and_the_reason_says_so(ready):
    _no_rule(ready)
    answer = service.place(ready.desk_id, limit("BUY", 1, "10.00"), "limit", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and "10.00" in answer["why"] and "unpriced" not in answer["why"]
    marks, notes = service._price_marks("schwab", limit("BUY", 1, "10.00"))
    assert marks == {} and len(notes) == 1 and "10.00" in notes[0]


def test_a_market_order_with_ibkr_takes_the_delayed_tick_and_without_any_price_it_stays_unpriced(monkeypatch):
    market = {"orderType": "MARKET", "session": "NORMAL", "duration": "DAY", "orderStrategyType": "SINGLE",
              "orderLegCollection": [{"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "VOO", "assetType": "EQUITY"}}]}
    monkeypatch.setattr(price_source, "ibkr_equity_price", lambda symbol: (512.34, price_source.IBKR_TICK_DELAYED))
    marks, notes = service._price_marks("ibkr", market)
    assert marks == {"VOO": 512.34} and "512.34" in notes[0]
    from hokma.broker import rules

    value = rules.evaluate(action="place", orders_enabled=True, desk_status="active", account_ok=True, order=market, capital=10000.0, marks=marks)
    assert value["result"] == "auto" and value["numbers"]["order_value"] == pytest.approx(512.34)
    monkeypatch.setattr(price_source, "ibkr_equity_price", lambda symbol: None)
    assert service._price_marks("ibkr", market) == ({}, [])
    assert rules.evaluate(action="place", orders_enabled=True, desk_status="active", account_ok=True, order=market, capital=10000.0)["result"] == "needs_owner"
    assert service._price_marks("schwab", market) == ({}, [])


def test_the_filter_of_a_proposal_uses_the_ibkr_tick_and_keeps_a_limit_out_of_it(monkeypatch):
    from decimal import Decimal

    from hokma.exec.proposal import Leg, OrderProposal

    def proposal(**extra):
        return OrderProposal(desk_id=1, line="DT", origin="chat", legs=(Leg(contract_id="EQ:VOO", effect="open", qty=Decimal(1), side="buy"),), order_type="market", **extra)

    sheets = {"EQ:VOO": SimpleNamespace(asset_type="etf", root="VOO", underlying="VOO")}
    monkeypatch.setattr(price_source, "ibkr_equity_price", lambda symbol: (500.0, price_source.IBKR_TICK))
    prices, notes = prefilter._broker_marks("ibkr", proposal(), sheets, {})
    assert prices == {"EQ:VOO": Decimal("500.0")} and "500.00" in notes[0]
    assert prefilter._broker_marks("ibkr", proposal(), sheets, {"EQ:VOO": Decimal(1)}) == ({}, [])
    assert prefilter._broker_marks("schwab", proposal(), sheets, {}) == ({}, [])
