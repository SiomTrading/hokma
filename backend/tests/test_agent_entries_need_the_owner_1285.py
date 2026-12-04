"""SPEC-037 (R2, R3, B4, D1, D2; bug 1285): an agent never fires an entry on its own. A new entry placed by an agent through the order tools goes out
only when a rule the owner wrote covers it (level 3); otherwise it waits for the owner (`needs_owner`) and nothing reaches the broker. Managing
what is open (a closing order) keeps its way, and the owner placing an order in the app is its own approval."""
import pytest
from broker_orders_support import (ACCOUNT, PREVIEW_PATH, account_body, calls, connections, created, desks_db, env, db, fake, keys, limit, pos,  # noqa: F401
                                   ready, rows, sent, server)
from broker_orders_support import preview_body as pb

from hokma.broker import service
from hokma.broker.service import Who
from hokma.exec import levels

AGENT = Who(agent="desk-chief", conversation_id=7, task_id=None)


def _no_rule(ready):
    levels.set_level(ready.desk_id, 2, who=service.owner_who(), db=ready.db)         # leaving level 3 drops the rules: no autoapproval


def _posts_to_the_broker(ready):
    return [c for c in calls(ready.fake, "POST") if not c.path.endswith(PREVIEW_PATH.rsplit("/", 1)[-1])]


def test_an_agent_entry_with_no_rule_of_the_owner_waits_for_the_owner_and_nothing_is_sent(ready):
    _no_rule(ready)
    answer = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "start small", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and "waits for your approval" in answer["why"]
    assert _posts_to_the_broker(ready) == []
    assert rows(ready)[0].approved_by is None


def test_an_agent_entry_covered_by_a_rule_the_owner_wrote_is_approved_in_advance(ready):
    levels.set_level(ready.desk_id, 3, rules={"id": "small", "max_qty": 10, "symbols": ["AAPL"]}, who=service.owner_who(), db=ready.db)
    answer = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "start small", AGENT, db=ready.db)
    assert answer["status"] == "sent" and answer["approved_by"] == "auto"


def test_an_agent_entry_that_the_rule_does_not_cover_waits_for_the_owner(ready):
    levels.set_level(ready.desk_id, 3, rules={"id": "small", "max_qty": 2, "symbols": ["AAPL"]}, who=service.owner_who(), db=ready.db)
    answer = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "too big for the rule", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and _posts_to_the_broker(ready) == []
    other = service.place(ready.desk_id, limit("BUY", 1, "10.00", symbol="MSFT"), "outside the symbols", AGENT, db=ready.db)
    assert other["status"] == "needs_owner"


def test_an_agent_that_closes_or_reduces_what_is_open_keeps_its_way_without_a_new_approval(ready):
    _no_rule(ready)
    entry = limit("BUY", 100, "10.00") | {"orderStrategyType": "TRIGGER", "childOrderStrategies": [
        {"orderType": "STOP", "session": "NORMAL", "duration": "GOOD_TILL_CANCEL", "stopPrice": "9.00", "orderStrategyType": "SINGLE",
         "orderLegCollection": [{"instruction": "SELL", "quantity": 100, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]}]}
    with ready.db.write() as u:                                     # the plan of the entry that is open (SPEC-037 D2)
        u.broker.record_order(broker_kind="schwab", action="place", desk_id=ready.desk_id, account_id=ready.account_id, request=entry,
                              rule_result="auto", approved_by="owner", http_status=201, broker_order_id="900")
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=100, value=1000.0)]))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=1000.0))
    answer = service.place(ready.desk_id, limit("SELL", 40, "10.00"), "reduce", AGENT, db=ready.db)
    assert answer["status"] == "sent" and answer["approved_by"] == "auto"


def test_the_owner_placing_the_entry_in_the_app_is_its_own_approval(ready):
    _no_rule(ready)
    answer = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "mine", service.owner_who(), db=ready.db)
    assert answer["status"] == "sent" and answer["approved_by"] == "owner"
