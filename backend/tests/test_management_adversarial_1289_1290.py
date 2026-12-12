"""SPEC-037 (bugs 1289 and 1290, task 3572): an agent with no approval never opens, increases, inverts or leaves a position with no stop, by any path:
place, replace, cancel, cancel then place, compound orders (OCO, bracket, OTO), multi leg orders, positions that cannot be read and open orders
that cannot be read. The replaced or cancelled order is discounted wherever it sits in a tree, and a stop that cannot be located is never discounted."""
import pytest
from broker_orders_support import (ACCOUNT, ORDERS, PREVIEW_PATH, account_body, calls, created, desks_db, env, db, connections, fake, keys,  # noqa: F401
                                   eq, limit, order_body, pos, ready, rows, server)
from broker_orders_support import preview_body as pb
from test_management_follows_the_plan_1288 import AGENT, _bracket, _live_stop, _no_rule, _owner_entry, _stop, _writes

from hokma.broker import management, service
from hokma.schwab.http import SchwabError

HELD = [{"symbol": "AAPL", "long_qty": 10.0, "short_qty": 0.0}]
PLAN = [_bracket(stop="9.00")]
DONE = ("sent", "replaced", "canceled")


def _node(order_id, stop="9.20", qty=10.0, status=None, **more):
    node = {**_stop(stop, qty=qty), "orderId": order_id, **more}
    if status:
        node["status"] = status
    return node


def _book(top_id, children, status="WORKING", kind="OCO"):
    return {"order_id": str(top_id), "status": status,
            "data": {"orderStrategyType": kind, "orderId": top_id, "status": status, "childOrderStrategies": children}}


def _current(order_id, stop="9.20", qty=10.0):
    return {"order_id": str(order_id), "status": "WORKING", "data": _node(order_id, stop, qty)}


def _check(action, open_orders, current, order=None):
    return management.check(action=action, order=order if order is not None else _stop("9.50", qty=1), current=current, positions=HELD,
                            open_orders=open_orders, entries=PLAN, limits={}, assets=["AAPL"])


# ------------------------------------------------------------------------------------------- bug 1289: what is discounted and what counts
def test_the_replaced_stop_inside_an_oco_whose_parent_has_another_id_is_discounted():
    oco = _book(500, [_node(10), limit("SELL", 10, "12.00", orderId=11)])
    assert _check("replace", [oco], _current(10))["result"] == "needs_owner"                         # 10 held, a stop of 1 left
    assert _check("cancel", [oco], _current(10))["result"] == "needs_owner"                          # nothing left at all
    assert _check("replace", [oco], _current(10), order=_stop("9.50")) is None                       # a stop of the full quantity: still covered


def test_a_replaced_order_that_is_not_among_the_open_orders_is_not_discounted_it_waits():
    other = _book(500, [_node(11)])
    for action in ("replace", "cancel"):
        assert _check(action, [], _current(10), order=_stop("9.50"))["result"] == "needs_owner"
        assert _check(action, [other], _current(10), order=_stop("9.50"))["result"] == "needs_owner"
    assert _check("replace", [other, _book(501, [_node(10)])], _current(10), order=_stop("9.50")) is None


def test_every_node_is_judged_by_its_own_status_not_the_one_of_its_parent():
    cancelled_child = _book(501, [_node(21, status="CANCELED")])                                      # the parent works, this stop does not
    cancelled_parent = _book(502, [_node(22)], status="CANCELED")                                     # the stop carries no status: it is the parent's
    mine = _book(500, [_node(10)])
    for dead in (cancelled_child, cancelled_parent):
        assert _check("replace", [mine, dead], _current(10), order=_stop("9.50", qty=4))["result"] == "needs_owner"
    alive = _book(503, [_node(23, qty=6.0)])
    assert _check("replace", [mine, alive], _current(10), order=_stop("9.50", qty=4)) is None
    filled_parent_live_child = _book(504, [_node(24, qty=6.0, status="WORKING")], status="FILLED", kind="TRIGGER")
    assert _check("replace", [mine, filled_parent_live_child], _current(10), order=_stop("9.50", qty=4)) is None


def test_the_discounted_node_takes_its_whole_subtree_with_it():
    inner = {"orderStrategyType": "OCO", "orderId": 20, "childOrderStrategies": [_node(21), limit("SELL", 10, "12.00", orderId=22)]}
    tree = _book(500, [inner], kind="TRIGGER")
    current = {"order_id": "20", "status": "WORKING", "data": inner}
    assert _check("replace", [tree], current, order=_stop("9.50", qty=4))["result"] == "needs_owner"
    assert _check("cancel", [tree], current)["result"] == "needs_owner"


def test_a_stop_that_loosens_the_plan_or_is_a_stop_limit_never_covers():
    loose = _book(501, [_node(21, stop="5.00")])
    stop_limit = _book(502, [{**_node(22), "orderType": "STOP_LIMIT", "price": "9.00"}])
    for other in (loose, stop_limit):
        assert _check("replace", [_book(500, [_node(10)]), other], _current(10), order=_stop("9.50", qty=4))["result"] == "needs_owner"


def test_a_replaced_order_with_no_id_cannot_be_located_and_waits():
    unlabelled = {"order_id": None, "status": "WORKING", "data": _node(10)}
    assert _check("replace", [_book(500, [_node(10)])], unlabelled, order=_stop("9.50"))["result"] == "needs_owner"


# ------------------------------------------------------------------------------------------- through the service
def _live_orders(ready, *orders):
    ready.fake.on("GET", ORDERS, (200, list(orders)))


def _setup_stop(ready, level3=False):
    if not level3:
        _no_rule(ready)
    _owner_entry(ready, stop="9.00")
    live = _live_stop()
    ready.fake.on("GET", f"{ORDERS}/555", live)
    _live_orders(ready, live)
    created(ready.fake, 556, f"{ORDERS}/555", "PUT")
    ready.fake.on("DELETE", f"{ORDERS}/555", (200, None))
    ready.fake.calls.clear()
    return live


def _stopped(call):
    try:
        answer = call()
    except (service.BrokerError, SchwabError):                       # refused or failed before the send: nothing reached the broker
        return True
    return answer["status"] not in DONE


def test_bug_1290_a_replace_of_the_stop_by_an_order_that_opens_waits_even_under_an_owner_rule(ready):
    _setup_stop(ready, level3=True)                                   # level 3, a rule that covers any entry
    opening = [limit("BUY", 10, "9.50"), _bracket(stop="9.50"), {**_stop("9.50"), "orderLegCollection": [eq("BUY", 10)]}]
    for new in opening:
        assert _stopped(lambda: service.replace(ready.desk_id, 555, new, "swap", AGENT, db=ready.db))
    assert [c for c in calls(ready.fake, "PUT")] == [] and _writes(ready) == []


def test_bug_1290_a_replace_by_a_closing_order_that_triggers_an_opening_one_waits(ready):
    _setup_stop(ready, level3=True)
    oto = {**_stop("9.50"), "orderStrategyType": "TRIGGER", "childOrderStrategies": [limit("BUY", 5, "9.00")]}
    assert _stopped(lambda: service.replace(ready.desk_id, 555, oto, "swap", AGENT, db=ready.db))
    assert _writes(ready) == []


def test_cancelling_the_only_stop_waits_under_an_owner_rule_and_a_following_entry_waits_too(ready):
    from broker_orders_support import ask_mode

    ask_mode(ready)                                   # bug 1338: only a desk in "ask for my approval" holds the order for the owner
    _setup_stop(ready, level3=True)
    assert service.cancel(ready.desk_id, 555, "free it", AGENT, db=ready.db)["status"] == "needs_owner"
    assert [c for c in calls(ready.fake, "DELETE")] == []
    _no_rule(ready)                                                    # cancel then place: the cancel never happened, the entry has no rule
    assert _stopped(lambda: service.place(ready.desk_id, limit("BUY", 5, "9.50"), "add", AGENT, db=ready.db))
    assert _writes(ready) == []


def test_bug_1289_through_the_service_a_stop_inside_an_oco_with_another_parent(ready):
    _no_rule(ready)
    _owner_entry(ready, stop="9.00")
    child = {**_live_stop(555), "orderId": 555}
    ready.fake.on("GET", f"{ORDERS}/555", child)
    _live_orders(ready, _book_for_service(600, [child, order_body(556, orderType="LIMIT", instruction="SELL", quantity=10.0, price="12.00")]))
    created(ready.fake, 557, f"{ORDERS}/555", "PUT")
    ready.fake.on("DELETE", f"{ORDERS}/555", (200, None))
    ready.fake.calls.clear()
    assert _stopped(lambda: service.replace(ready.desk_id, 555, _stop("9.50", qty=1), "shrink", AGENT, db=ready.db))
    assert _stopped(lambda: service.cancel(ready.desk_id, 555, "drop", AGENT, db=ready.db))
    assert _writes(ready) == []                                       # an OCO parent has no legs: the live orders are unreadable, so it all waits


def _book_for_service(top_id, children):
    return order_body(top_id, orderType="OCO", orderStrategyType="OCO") | {"orderLegCollection": [], "childOrderStrategies": children}


def test_a_full_quantity_stop_tightened_inside_the_plan_goes_alone_through_the_prefilter(ready):
    """Item 3: the live stop that this one replaces does not count against what is held (it is gone once the replace stands)."""
    _setup_stop(ready)
    answer = service.replace(ready.desk_id, 555, _stop("9.50"), "tighten", AGENT, db=ready.db)
    assert answer["status"] == "replaced" and answer["approved_by"] == "auto" and len(calls(ready.fake, "PUT")) == 1
    loose = service.replace(ready.desk_id, 555, _stop("8.50"), "loosen", AGENT, db=ready.db)
    assert loose["status"] == "needs_owner" and len(calls(ready.fake, "PUT")) == 1


def test_a_replace_of_a_stop_that_is_not_among_the_open_orders_waits(ready):
    _setup_stop(ready)
    _live_orders(ready)                                                # the broker lists nothing open
    assert service.replace(ready.desk_id, 555, _stop("9.50"), "tighten", AGENT, db=ready.db)["status"] == "needs_owner"
    assert service.cancel(ready.desk_id, 555, "drop", AGENT, db=ready.db)["status"] == "needs_owner"
    assert _writes(ready) == []


def test_an_agent_never_opens_increases_or_inverts_a_position_with_place(ready):
    _setup_stop(ready)
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    orders = [limit("BUY", 5, "10.00"),                                # increase
              limit("BUY", 5, "10.00", symbol="MSFT"),                 # open something else
              limit("SELL", 20, "10.50"),                              # sell more than held: inverts to short
              limit("SELL_SHORT", 5, "10.50"),
              limit("BUY_TO_OPEN", 1, "10.00"),
              {**limit("SELL", 4, "10.50"), "orderLegCollection": [eq("SELL", 4), eq("BUY", 5, "MSFT")]}]      # multi leg: one closes, one opens
    for order in orders:
        assert _stopped(lambda: service.place(ready.desk_id, order, "x", AGENT, db=ready.db)), order
    assert _writes(ready) == []


def test_an_agent_never_opens_with_a_compound_order(ready):
    _setup_stop(ready)
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    oco = {"orderStrategyType": "OCO", "childOrderStrategies": [limit("SELL", 4, "10.50"), limit("BUY", 5, "9.00")]}
    oto = {**limit("SELL", 4, "10.50"), "orderStrategyType": "TRIGGER", "childOrderStrategies": [limit("BUY", 5, "9.00")]}
    nested = {"orderStrategyType": "OCO", "childOrderStrategies": [limit("SELL", 4, "10.50"),
                                                                   {**limit("SELL", 4, "10.60"), "orderStrategyType": "TRIGGER",
                                                                    "childOrderStrategies": [limit("BUY", 2, "9.00")]}]}
    for order in (_bracket(), oco, oto, nested):                       # bracket, OCO with an entry, OTO of an entry, an entry buried in a child
        assert _stopped(lambda: service.place(ready.desk_id, order, "x", AGENT, db=ready.db)), order
    assert _writes(ready) == []


def test_an_agent_with_unreadable_positions_does_nothing(ready):
    _setup_stop(ready)
    ready.fake.on("GET", ACCOUNT, (500, {"errors": [{"status": "500", "title": "boom"}]}))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    attempts = [lambda: service.place(ready.desk_id, limit("SELL", 4, "10.50"), "x", AGENT, db=ready.db),
                lambda: service.place(ready.desk_id, limit("BUY", 4, "10.50"), "x", AGENT, db=ready.db),
                lambda: service.replace(ready.desk_id, 555, _stop("9.50"), "x", AGENT, db=ready.db),
                lambda: service.replace(ready.desk_id, 555, limit("BUY", 10, "9.50"), "x", AGENT, db=ready.db),
                lambda: service.cancel(ready.desk_id, 555, "x", AGENT, db=ready.db)]
    for attempt in attempts:
        assert _stopped(attempt)
    assert _writes(ready) == []


def test_an_agent_with_unreadable_open_orders_does_not_replace_or_cancel_a_stop(ready):
    _setup_stop(ready)
    ready.fake.on("GET", ORDERS, (500, {"errors": [{"status": "500", "title": "boom"}]}))
    for attempt in (lambda: service.replace(ready.desk_id, 555, _stop("9.50"), "x", AGENT, db=ready.db),
                    lambda: service.replace(ready.desk_id, 555, limit("BUY", 10, "9.50"), "x", AGENT, db=ready.db),
                    lambda: service.cancel(ready.desk_id, 555, "x", AGENT, db=ready.db)):
        assert _stopped(attempt)
    assert _writes(ready) == []


def test_the_prefilter_discounts_the_replaced_order_so_a_full_stop_still_closes(ready, monkeypatch):
    """Item 3: with the live stop counted, a stop of the whole quantity would read as an opening (nothing left to close). Replacing it, it closes."""
    from hokma.exec import native, prefilter

    _setup_stop(ready)
    seen = []
    real = prefilter.run_pipeline

    def spy(guards, ctx):
        seen.append(ctx)
        return real(guards, ctx)

    monkeypatch.setattr(prefilter, "run_pipeline", spy)
    for replaces in (None, 555):
        native.check(ready.desk_id, _stop("9.50"), preview=pb(value=100.0), who=AGENT, db=ready.db, account_id=ready.account_id,
                     replaces_order_id=replaces)
    without, with_it = seen[0], seen[-1]
    assert [leg.effect for leg in without.proposal.legs] == ["open"]
    assert [leg.effect for leg in with_it.proposal.legs] == ["close"]
    assert not [o for o in with_it.open_orders if str(getattr(o, "order_id", None)) == "555"]
