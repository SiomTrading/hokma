"""Bug 1338 (1.8.13): the orders of the agents go straight to the broker, with no approval of the owner. Only a desk the owner put in "ask for my approval"
(level 2) asks. A limit of the desk (orders switch, capital, stop, loss of the day) refuses with its reason, never converts to `needs_owner`; an order with
no price is sent and the broker validates the buying power; management that raises the risk with no plan is refused, and a plain close goes."""
import pytest
from broker_orders_support import (ACCOUNT, PREVIEW_PATH, account_body, calls, connections, created, desks_db, env, db, fake, keys, limit, pos,  # noqa: F401
                                   ready, rows, sent, server, set_capital)
from broker_orders_support import preview_body as pb

from hokma.broker import service
from hokma.broker.service import BrokerError, Who
from hokma.exec import levels

AGENT = Who(agent="desk-chief", conversation_id=7, task_id=None)


def _ask(ready):
    levels.set_level(ready.desk_id, 2, who=service.owner_who(), db=ready.db)


def _default(ready):
    with ready.db.write() as u:                               # a desk as it exists today: no row of autonomy at all
        u.session.execute("DELETE FROM desk_autonomy WHERE desk_id = :d", {"d": ready.desk_id})


def _posts(ready):
    return [c for c in calls(ready.fake, "POST") if not c.path.endswith(PREVIEW_PATH.rsplit("/", 1)[-1])]


def test_a_desk_with_no_choice_of_the_owner_sends_the_entry_of_an_agent_at_once(ready):
    _default(ready)
    assert not service.asks_owner(ready.desk_id, ready.db)
    answer = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "entry", AGENT, db=ready.db)
    assert answer["status"] == "sent" and answer["approved_by"] == "auto" and len(_posts(ready)) == 1


def test_a_desk_the_owner_put_in_ask_mode_does_ask_and_sends_nothing(ready):
    _ask(ready)
    assert service.asks_owner(ready.desk_id, ready.db)
    answer = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "entry", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and _posts(ready) == []
    assert "NOT sent" in answer["tell_the_owner"]


def test_an_order_over_the_capital_of_the_desk_is_refused_with_its_reason(ready):
    _default(ready)
    set_capital(ready, 100)
    ready.fake.on("POST", PREVIEW_PATH, pb(value=5000.0))
    with pytest.raises(BrokerError) as raised:
        service.place(ready.desk_id, limit("BUY", 500, "10.00"), "too big", AGENT, db=ready.db)
    assert raised.value.code == "capital" and "100.00" in raised.value.message and _posts(ready) == []
    assert not [r for r in rows(ready) if r.decision_id is not None]                    # no decision was opened: it was refused


def test_an_order_with_no_price_is_sent_and_the_broker_validates_the_power(ready):
    _default(ready)
    market = {"orderType": "MARKET", "session": "NORMAL", "duration": "DAY", "orderStrategyType": "SINGLE",
              "orderLegCollection": [{"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]}
    ready.fake.on("POST", PREVIEW_PATH, pb(value=0.0))
    answer = service.place(ready.desk_id, market, "no price", AGENT, db=ready.db)
    assert answer["status"] == "sent" and len(_posts(ready)) == 1


def test_the_orders_switch_off_refuses_the_order(ready):
    _default(ready)
    service.set_orders_enabled(ready.broker_id, False, db=ready.db)
    with pytest.raises(BrokerError) as raised:
        service.place(ready.desk_id, limit("BUY", 1, "10.00"), "off", AGENT, db=ready.db)
    assert raised.value.code == "orders_off" and _posts(ready) == []


def test_a_limit_of_the_desk_refuses_instead_of_asking(ready):
    _default(ready)
    service.set_limits(ready.desk_id, {"max_order_pct": 1}, db=ready.db)
    ready.fake.on("POST", PREVIEW_PATH, pb(value=5000.0))
    with pytest.raises(BrokerError) as raised:
        service.place(ready.desk_id, limit("BUY", 500, "10.00"), "big", AGENT, db=ready.db)
    assert raised.value.code == "max_order_pct" and _posts(ready) == []


def test_a_review_of_the_broker_does_not_stop_the_order(ready):
    _default(ready)
    ready.fake.on("POST", PREVIEW_PATH, pb(reviews=["Please review this order"]))
    answer = service.place(ready.desk_id, limit("BUY", 1, "10.00"), "review", AGENT, db=ready.db)
    assert answer["status"] == "sent"


def test_the_same_order_as_an_old_pending_decision_is_sent_and_the_old_decision_closes(ready):
    _ask(ready)
    first = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "held", AGENT, db=ready.db)
    assert first["status"] == "needs_owner" and service.place(ready.desk_id, limit("BUY", 5, "10.00"), "again", AGENT, db=ready.db)["already_pending"] is True
    levels.set_level(ready.desk_id, 3, rules=levels.default_rules(ready.desk_id, db=ready.db), who=service.owner_who(), db=ready.db)     # the owner lets it trade alone
    answer = service.place(ready.desk_id, limit("BUY", 5, "10.00"), "now", AGENT, db=ready.db)
    assert answer["status"] == "sent" and "already_pending" not in answer and len(_posts(ready)) == 1
    assert service.list_pending(ready.desk_id, db=ready.db) == []
    with ready.db.read() as u:
        assert u.decisions.get(first["decision_id"]).status == "rejected"


def test_a_plain_close_with_no_plan_goes(ready):
    _default(ready)
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=100, value=1000.0)]))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=1000.0))
    assert service.place(ready.desk_id, limit("SELL", 40, "10.00"), "reduce", AGENT, db=ready.db)["status"] == "sent"


def test_an_agent_cannot_take_the_desk_out_of_the_ask_mode(ready):
    from hokma.exec import levels

    _ask(ready)
    for target in (1, 3):
        with pytest.raises(BrokerError) as raised:
            levels.set_level(ready.desk_id, target, rules={"id": "x", "max_qty": 1} if target == 3 else None, who=AGENT, db=ready.db)
        assert raised.value.code == "owner_only"
    assert levels.get_level(ready.desk_id, db=ready.db)[0] == 2 and service.asks_owner(ready.desk_id, ready.db)
    levels.set_level(ready.desk_id, 1, who=service.owner_who(), db=ready.db)               # the owner can
    assert not service.asks_owner(ready.desk_id, ready.db)


def test_a_percent_limit_of_the_owner_that_cannot_be_measured_refuses():
    from hokma.broker import rules

    order = limit("BUY", 80, "10.00")
    result = rules.evaluate(action="place", orders_enabled=True, desk_status="active", account_ok=True, order=order, capital=None, equity=None,
                            limits={"max_order_pct": 5}, positions=[])
    assert "pct_base" in result["flags"]
    refused = service._alone_rule(result)
    assert refused["result"] == "refused" and refused["code"] in ("no_capital_base", "pct_base") and refused["why"]
    assert service._alone_rule({**result, "flags": ["unpriced"], "texts": {}})["result"] == "auto"          # no price still goes
