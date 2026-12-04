"""SPEC-037 (D2 of the owner, bug 1288): an agent moves a stop, reduces, closes or cancels without a new approval ONLY inside the plan of the entry
(its stop) and the rules of the desk. With no plan, or off it, or with positions that cannot be read, the order waits for the owner and nothing
reaches the broker."""
import json

import pytest
from broker_orders_support import (ACCOUNT, ORDERS, PREVIEW_PATH, account_body, calls, created, desks_db, env, db, connections, fake, keys,  # noqa: F401
                                   limit, order_body, pos, ready, rows, server)
from broker_orders_support import preview_body as pb

from hokma.broker import management, service
from hokma.broker.service import Who
from hokma.exec import levels

AGENT = Who(agent="desk-chief", conversation_id=7, task_id=None)
OWNER = service.owner_who()


def _bracket(stop="9.00", target="12.00", qty=10):
    return {"orderType": "LIMIT", "session": "NORMAL", "duration": "DAY", "price": "10.00", "orderStrategyType": "TRIGGER",
            "orderLegCollection": [{"instruction": "BUY", "quantity": qty, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}],
            "childOrderStrategies": [{"orderStrategyType": "OCO", "childOrderStrategies": [
                limit("SELL", qty, target),
                {"orderType": "STOP", "session": "NORMAL", "duration": "GOOD_TILL_CANCEL", "stopPrice": stop, "orderStrategyType": "SINGLE",
                 "orderLegCollection": [{"instruction": "SELL", "quantity": qty, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]}]}]}


def _stop(price, qty=10, instruction="SELL"):
    return {"orderType": "STOP", "session": "NORMAL", "duration": "GOOD_TILL_CANCEL", "stopPrice": price, "orderStrategyType": "SINGLE",
            "orderLegCollection": [{"instruction": instruction, "quantity": qty, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]}


def _owner_entry(ready, **kw):
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    created(ready.fake, 900)
    assert service.place(ready.desk_id, _bracket(**kw), "entry", OWNER, db=ready.db)["status"] == "sent"
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))


def _no_rule(ready):
    levels.set_level(ready.desk_id, 2, who=OWNER, db=ready.db)


def _held_or_refused(ready, order):
    """An order that is not a reduction is an entry: the agent never fires it (it waits for the owner, or the entry guards refuse it)."""
    try:
        return service.place(ready.desk_id, order, "x", AGENT, db=ready.db)["status"] == "needs_owner"
    except service.BrokerError:
        return True


def _writes(ready):
    return [c for c in calls(ready.fake) if c.method in ("POST", "PUT", "DELETE") and not c.path.endswith("previewOrder")]


def test_a_reduction_with_no_saved_entry_waits_for_the_owner(ready):
    _no_rule(ready)
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    answer = service.place(ready.desk_id, limit("SELL", 4, "10.00"), "reduce", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and _writes(ready) == []


def test_a_reduction_inside_the_plan_goes_alone(ready):
    _no_rule(ready)
    _owner_entry(ready)
    ready.fake.calls.clear()
    created(ready.fake, 901)
    answer = service.place(ready.desk_id, limit("SELL", 4, "10.50"), "scale out", AGENT, db=ready.db)
    assert answer["status"] == "sent" and answer["approved_by"] == "auto"


def test_a_stop_tightened_goes_alone_and_a_stop_loosened_waits(ready):
    _no_rule(ready)
    _owner_entry(ready, stop="9.00")
    ready.fake.on("GET", f"{ORDERS}/555", order_body(555, editable=True))
    created(ready.fake, 556, f"{ORDERS}/555", "PUT")
    loose = service.replace(ready.desk_id, 555, _stop("8.50"), "give it room", AGENT, db=ready.db)
    assert loose["status"] == "needs_owner" and "8.5" in loose["why"]
    assert [c for c in calls(ready.fake, "PUT")] == []
    tight = service.replace(ready.desk_id, 555, _stop("9.50"), "protect", AGENT, db=ready.db)
    assert tight["status"] == "replaced"


def test_a_sell_to_close_of_more_than_held_is_an_entry_and_waits(ready):
    _no_rule(ready)
    _owner_entry(ready)
    ready.fake.calls.clear()
    assert _held_or_refused(ready, limit("SELL_TO_CLOSE", 50, "10.50")) and _writes(ready) == []


def test_a_buy_to_close_with_no_short_and_a_sale_of_what_is_not_held_wait(ready):
    _no_rule(ready)
    _owner_entry(ready)
    ready.fake.calls.clear()
    assert _held_or_refused(ready, limit("BUY_TO_CLOSE", 1, "10.00"))
    assert _held_or_refused(ready, limit("SELL_TO_CLOSE", 1, "10.00", symbol="MSFT")) and _writes(ready) == []


def test_unreadable_positions_wait_for_the_owner():
    for action in ("place", "cancel"):
        verdict = management.check(action=action, order=limit("SELL", 4), current=None, positions=None, open_orders=[], entries=[_bracket()],
                                   limits={}, assets=[])
        assert verdict["result"] == "needs_owner" and verdict["code"] == "positions_unreadable"


def test_cancelling_the_only_stop_waits_and_cancelling_an_unfilled_entry_goes(ready):
    _no_rule(ready)
    _owner_entry(ready)
    ready.fake.on("GET", f"{ORDERS}/555", order_body(555, cancelable=True, orderType="STOP", stopPrice="9.00", instruction="SELL",
                                                     quantity=10.0) | {"orderType": "STOP", "stopPrice": "9.00"})
    ready.fake.on("DELETE", f"{ORDERS}/555", (200, None))
    held = service.cancel(ready.desk_id, 555, "no stop", AGENT, db=ready.db)
    assert held["status"] == "needs_owner" and [c for c in calls(ready.fake, "DELETE")] == []
    ready.fake.on("GET", f"{ORDERS}/556", order_body(556, cancelable=True, instruction="BUY", quantity=3.0, symbol="MSFT"))
    ready.fake.on("DELETE", f"{ORDERS}/556", (200, None))
    assert service.cancel(ready.desk_id, 556, "changed my mind", AGENT, db=ready.db)["status"] == "canceled"


def _live_stop(order_id=555, stop="9.00", qty=10.0):
    return order_body(order_id, cancelable=True, instruction="SELL", quantity=qty) | {"orderType": "STOP", "stopPrice": stop}


def _replace_protective(ready, new):
    _no_rule(ready)
    _owner_entry(ready, stop="9.00")
    live = _live_stop()
    ready.fake.on("GET", f"{ORDERS}/555", live)
    ready.fake.on("GET", ORDERS, (200, [live]))                  # the broker lists the stop that goes away: it is discounted, never assumed
    created(ready.fake, 556, f"{ORDERS}/555", "PUT")
    return service.replace(ready.desk_id, 555, new, "swap", AGENT, db=ready.db)


@pytest.mark.parametrize("new", [
    limit("SELL", 10, "12.00"),                                   # the only stop turned into a target
    _stop("9.50", qty=4),                                         # a smaller stop
    {**_stop("9.50"), "orderType": "STOP_LIMIT", "price": "9.40"},  # it may never fill
    {"orderType": "MARKET", "session": "NORMAL", "duration": "DAY", "orderStrategyType": "SINGLE",
     "orderLegCollection": [{"instruction": "SELL", "quantity": 4, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]},  # a partial market exit
], ids=["limit", "smaller_stop", "stop_limit", "partial_market"])
def test_replacing_the_only_protective_stop_with_anything_less_waits(ready, new):
    answer = _replace_protective(ready, new)
    assert answer["status"] == "needs_owner" and [c for c in calls(ready.fake, "PUT")] == []


def test_replacing_a_stop_with_a_tighter_one_of_the_same_quantity_goes(ready):
    assert _replace_protective(ready, _stop("9.50"))["status"] == "replaced"


def test_replace_discounts_the_replaced_order_and_counts_only_stops_inside_the_plan():
    held = [{"symbol": "AAPL", "long_qty": 10.0, "short_qty": 0.0}]
    current = {"order_id": "555", "status": "WORKING", "data": _live_stop()}
    other = {"order_id": "560", "status": "WORKING", "data": _live_stop(560, stop="1.00", qty=6.0)}
    kw = dict(action="replace", current=current, positions=held, entries=[_bracket(stop="9.00")], limits={}, assets=["AAPL"])
    assert management.check(order=_stop("9.50"), open_orders=[current], **kw) is None
    assert management.check(order=_stop("9.50", qty=4), open_orders=[current, other], **kw)["result"] == "needs_owner"
    inside = {"order_id": "561", "status": "WORKING", "data": _live_stop(561, stop="9.20", qty=6.0)}
    assert management.check(order=_stop("9.50", qty=4), open_orders=[current, inside], **kw) is None


def test_cancelling_a_stop_covered_only_by_a_stop_outside_the_plan_waits(ready):
    _no_rule(ready)
    _owner_entry(ready, stop="9.00")
    live = _live_stop()
    ready.fake.on("GET", f"{ORDERS}/555", live)
    ready.fake.on("GET", ORDERS, (200, [live, _live_stop(560, stop="1.00")]))
    ready.fake.on("DELETE", f"{ORDERS}/555", (200, None))
    assert service.cancel(ready.desk_id, 555, "covered", AGENT, db=ready.db)["status"] == "needs_owner"
    assert [c for c in calls(ready.fake, "DELETE")] == []
    ready.fake.on("GET", ORDERS, (200, [live, _live_stop(560, stop="9.20")]))
    assert service.cancel(ready.desk_id, 555, "covered", AGENT, db=ready.db)["status"] == "canceled"


def test_the_owner_is_not_held_by_the_plan(ready):
    _no_rule(ready)
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    created(ready.fake, 902)
    assert service.place(ready.desk_id, limit("SELL", 4, "10.50"), "mine", OWNER, db=ready.db)["status"] == "sent"


def test_plan_of_reads_the_stop_and_the_target_of_the_newest_entry():
    plan = management.plan_of([_bracket(stop="9.00", target="12.00")], "AAPL", "long")
    assert plan == {"stop": 9.0, "targets": [12.0], "qty": 10.0}
    assert management.plan_of([_bracket()], "AAPL", "short") is None and management.plan_of([_bracket()], "MSFT", "long") is None
