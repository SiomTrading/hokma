"""SPEC-037-A1 (task 3573): an agent places, with no approval, a purely protective STOP on a position that has no plan (or a plan with no stop). Every
other action on such a position, and any stop that is not purely protective, still waits for the owner. Fail closed on whatever cannot be read."""
import copy
from types import SimpleNamespace

import pytest
from broker_orders_support import (ACCOUNT, PREVIEW_PATH, account_body, calls, created, desks_db, env, db, connections, fake, keys,  # noqa: F401
                                   limit, pos, ready, rows, server)
from broker_orders_support import preview_body as pb
from test_management_follows_the_plan_1288 import AGENT, _no_rule, _writes

from hokma.broker import management, service

AAPL = {"symbol": "AAPL", "qty": 10.0, "long_qty": 10.0, "short_qty": 0.0, "market_value": 2000.0}          # mark 200
MSFT = {"symbol": "MSFT", "qty": -5.0, "long_qty": 0.0, "short_qty": 5.0, "market_value": -2000.0}          # mark 400
OPT = {"symbol": "AAPL  261218C00200000", "qty": 2.0, "long_qty": 2.0, "short_qty": 0.0, "market_value": 1000.0, "multiplier": 100.0}   # mark 5
HELD = [AAPL, MSFT]


def _node(kind="STOP", instruction="SELL", qty=10, stop="190", symbol="AAPL", asset="EQUITY", **more):
    node = {"orderType": kind, "session": "NORMAL", "duration": "GOOD_TILL_CANCEL", "orderStrategyType": "SINGLE",
            "orderLegCollection": [{"instruction": instruction, "quantity": qty, "instrument": {"symbol": symbol, "assetType": asset}}], **more}
    if stop is not None:
        node["stopPrice"] = stop
    return node


def _open(stop="185", qty=4, kind="STOP", order_id=1, status="WORKING", **more):
    return {"order_id": str(order_id), "status": status, "data": {**_node(kind, qty=qty, stop=stop, **more), "orderId": order_id, "status": status}}


SOLE = management.Scope(sole=True)                                      # the account is linked to this desk alone (the default of these tests)


def _check(order, *, positions=HELD, open_orders=(), entries=(), action="place", current=None, scope=SOLE, preview=None, age=0.0, limits=None):
    return management.check(action=action, order=order, current=current, positions=positions,
                            open_orders=None if open_orders is None else list(open_orders), entries=list(entries), limits=limits or {},
                            assets=["AAPL", "MSFT"], scope=scope, preview=preview, mark_age_s=age)


def _code(verdict):
    assert verdict is not None and verdict["result"] == "needs_owner", verdict
    return verdict["code"]


# ------------------------------------------------------------------------------------------------------------------------------ positives
def test_p1_a_stop_on_a_long_with_no_plan_goes_alone():
    assert _check(_node()) is None


def test_p2_a_stop_on_a_short_with_no_plan_goes_alone():
    assert _check(_node(instruction="BUY_TO_COVER", qty=5, stop="410", symbol="MSFT")) is None


def test_p3_a_partial_stop_goes_alone():
    assert _check(_node(qty=4)) is None


def test_p4_a_plan_with_no_stop_is_the_same_as_no_plan():
    entry = {"orderType": "LIMIT", "price": "190", "session": "NORMAL", "duration": "DAY", "orderStrategyType": "TRIGGER",
             "orderLegCollection": [{"instruction": "BUY", "quantity": 10, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}],
             "childOrderStrategies": [{**_node("LIMIT", stop=None, price="210")}]}
    assert _check(_node(), entries=[entry]) is None


def test_p5_a_tighter_stop_whose_sum_is_the_position_goes_alone():
    assert _check(_node(qty=6, stop="188"), open_orders=[_open("185", 4)]) is None


def test_p6_a_long_option_stop_below_its_mark_goes_alone():
    assert _check(_node("STOP", "SELL_TO_CLOSE", 2, "4", symbol=OPT["symbol"], asset="OPTION"), positions=[OPT]) is None


# ------------------------------------------------------------------------------------------------------------------------------ negatives
def test_n1_n2_a_stop_that_increases_the_position_is_not_a_reduction():
    assert _code(_check(_node(instruction="BUY", stop="210"))) == "mgmt_not_reduce"
    assert _code(_check(_node(instruction="SELL_SHORT", qty=5, stop="390", symbol="MSFT"))) == "mgmt_not_reduce"


def test_n3_a_quantity_above_the_position_waits():
    assert _code(_check(_node(qty=15))) in ("mgmt_not_reduce", "mgmt_stop_qty")


def test_n4_the_sum_with_the_open_stops_cannot_pass_the_position():
    assert _code(_check(_node(qty=6, stop="192"), open_orders=[_open("190", 6)])) == "mgmt_stop_qty"


@pytest.mark.parametrize("order", [
    _node("STOP_LIMIT", price="189"),                                                                          # N5
    _node("TRAILING_STOP", stop=None, stopPriceLinkBasis="MARK", stopPriceOffset=2),                           # N6
    _node("MARKET", stop=None),                                                                                # N7
    _node("LIMIT", stop=None, price="205"),                                                                    # N8
    _node(stop=None),                                                                                          # N9
    _node(stop="0"),
], ids=["stop_limit", "trailing", "market", "limit", "no_price", "zero_price"])
def test_n5_to_n9_only_a_plain_stop_goes(order):
    assert _code(_check(order)) == "mgmt_no_plan"


def test_n10_n11_the_stop_on_the_wrong_side_of_the_market_waits():
    assert _code(_check(_node(stop="205"))) == "mgmt_stop_wrong_side"
    assert _code(_check(_node(instruction="BUY_TO_COVER", qty=5, stop="395", symbol="MSFT"))) == "mgmt_stop_wrong_side"
    assert _code(_check(_node(stop="200"))) == "mgmt_stop_wrong_side"                                           # at the mark it triggers at once


def test_n12_a_mark_that_cannot_be_read_waits():
    blind = [{"symbol": "AAPL", "qty": 10.0, "long_qty": 10.0, "short_qty": 0.0}]
    assert _code(_check(_node(), positions=blind)) == "mgmt_mark_unreadable"


def test_n13_unreadable_positions_wait():
    assert _code(_check(_node(), positions=None)) == "positions_unreadable"


def test_n14_n15_a_stop_looser_than_one_open_waits():
    assert _code(_check(_node(qty=4, stop="180"), open_orders=[_open("195", 4)])) == "mgmt_stop_looser"
    assert _code(_check(_node(qty=4, stop="190"), open_orders=[_open("195", 4, "STOP_LIMIT", price="194")])) == "mgmt_stop_looser"


def test_a_short_stop_is_never_looser_than_an_open_short_stop():
    open_short = _open("405", 2, instruction="BUY_TO_COVER", symbol="MSFT")
    assert _code(_check(_node(instruction="BUY_TO_COVER", qty=3, stop="410", symbol="MSFT"), open_orders=[open_short])) == "mgmt_stop_looser"
    assert _check(_node(instruction="BUY_TO_COVER", qty=3, stop="404", symbol="MSFT"), open_orders=[open_short]) is None


def test_n16_a_multi_leg_stop_waits():
    order = _node()
    order["orderLegCollection"].append({"instruction": "BUY_TO_COVER", "quantity": 5, "instrument": {"symbol": "MSFT", "assetType": "EQUITY"}})
    assert _code(_check(order)) == "mgmt_no_plan"


def test_n17_an_oco_waits():
    oco = {"orderStrategyType": "OCO", "childOrderStrategies": [_node(), {**_node("LIMIT", stop=None, price="210")}]}
    assert _code(_check(oco)) == "mgmt_no_plan"


def test_n18_a_trigger_waits():
    trigger = {**_node(qty=5), "orderStrategyType": "TRIGGER", "childOrderStrategies": [_node(qty=5, stop="180")]}
    assert _code(_check(trigger)) == "mgmt_no_plan"
    assert _code(_check({**_node(qty=5), "childOrderStrategies": [_node(qty=5, stop="180")]})) == "mgmt_no_plan"             # a child under a SINGLE too


def test_n19_replacing_a_stop_with_no_plan_still_waits():
    current = _open("185", 10, order_id=7)
    assert _code(_check(_node(stop="188"), action="replace", open_orders=[current], current=current)) == "mgmt_no_plan"


def test_n20_cancelling_the_stop_of_a_position_with_no_plan_still_waits():
    current = _open("185", 10, order_id=7)
    assert _code(_check(None, action="cancel", open_orders=[current], current=current)) == "mgmt_no_plan"


def test_n21_a_stop_on_what_is_not_held_waits():
    assert _code(_check(_node(symbol="NVDA"))) == "mgmt_not_reduce"


def test_n22_the_rules_of_the_desk_still_apply():
    out = management.check(action="place", order=_node(), current=None, positions=HELD, open_orders=[], entries=[], scope=SOLE,
                           limits={"assets_only": True}, assets=["MSFT"])
    assert _code(out) == "assets_only"
    out = management.check(action="place", order=_node(session="SEAMLESS"), current=None, positions=HELD, open_orders=[], entries=[], scope=SOLE,
                           limits={"extended_hours_allowed": False}, assets=["AAPL"])
    assert _code(out) == "extended_hours_allowed"


def test_n23_open_orders_that_cannot_be_read_wait():
    assert _code(_check(_node(), open_orders=None)) == "mgmt_stop_looser"
    assert _code(_check(_node(), open_orders=[{"order_id": "9", "status": "WORKING", "data": None}])) == "mgmt_stop_looser"
    assert _code(_check(_node(), open_orders=[_open(None, 4, "TRAILING_STOP")])) == "mgmt_stop_looser"        # a live stop with no price


def test_a_stop_that_is_no_longer_open_does_not_count():
    assert _check(_node(stop="180"), open_orders=[_open("195", 10, status="CANCELED")]) is None
    assert _check(_node(stop="180"), open_orders=[_open("195", 10, symbol="MSFT")]) is None                   # another symbol


def test_the_owner_is_not_held_by_this_check():
    assert service.owner_who().owner is True


# ------------------------------------------------------------------------------------------------------ through service.place
def _sell_stop(price="9.00", qty=10):
    return _node(stop=price, qty=qty)


def test_a_protective_stop_goes_to_the_broker_with_no_approval(ready):
    _no_rule(ready)
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))                          # mark 10, no plan saved
    ready.fake.on("POST", PREVIEW_PATH, pb(value=90.0))
    created(ready.fake, 901)
    answer = service.place(ready.desk_id, _sell_stop(), "protect", AGENT, db=ready.db)
    assert answer["status"] == "sent" and answer["approved_by"] == "auto"
    assert len(_writes(ready)) == 1


def test_a_stop_that_is_not_protective_waits_through_service_place(ready):
    _no_rule(ready)
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=110.0))
    for order in (_sell_stop("11.00"), limit("SELL", 10, "12.00"), _sell_stop("9.00", qty=4) | {"orderType": "STOP_LIMIT", "price": "8.90"}):
        answer = service.place(ready.desk_id, order, "x", AGENT, db=ready.db)
        assert answer["status"] == "needs_owner"
    assert _writes(ready) == []


# ------------------------------------------------------------------------------------------------------ round 2: scope, distance, every exit
def _quote(price, symbol="AAPL"):
    return {"orderStrategy": {"orderLegs": [{"finalSymbol": symbol, "markPrice": price}]}}


def _rec(request, order_id="1", replaces=None):
    return SimpleNamespace(request_json=request, broker_order_id=order_id, replaces_order_id=replaces, action="place", http_status=201)


def _entry(qty, symbol="AAPL", instruction="BUY"):
    return {"orderType": "MARKET", "session": "NORMAL", "duration": "DAY", "orderStrategyType": "SINGLE",
            "orderLegCollection": [{"instruction": instruction, "quantity": qty, "instrument": {"symbol": symbol, "assetType": "EQUITY"}}]}


def test_r1_a_shared_account_with_no_entry_of_the_desk_waits():                  # owner + desk in one account: not provably the desk's
    assert _code(_check(_node(), scope=management.Scope(sole=False))) == "mgmt_scope"
    assert _code(_check(_node(), scope=None)) == "mgmt_scope"


def test_r2_another_desk_opened_it_so_this_desk_cannot_protect_it():
    other = management.Scope(sole=False, opened={("MSFT", "short"): 5.0, ("AAPL", "short"): 10.0})        # nothing long on AAPL from this desk
    assert _code(_check(_node(), scope=other)) == "mgmt_scope"


def test_r3_the_cap_is_what_the_desk_opened_not_what_the_account_holds():
    mine = management.Scope(sole=False, opened={("AAPL", "long"): 4.0})                                   # the account holds 10, the desk opened 4
    assert _check(_node(qty=4), scope=mine) is None
    assert _code(_check(_node(qty=6), scope=mine)) == "mgmt_stop_qty"
    assert _code(_check(_node(qty=3, stop="188"), scope=mine, open_orders=[_open("185", 2)])) == "mgmt_stop_qty"
    assert _check(_node(qty=2, stop="188"), scope=mine, open_orders=[_open("185", 2)]) is None
    sole_and_mine = management.Scope(sole=True, opened={("AAPL", "long"): 4.0})
    assert _code(_check(_node(qty=6), scope=sole_and_mine)) == "mgmt_stop_qty"


def test_r4_desk_opened_counts_its_own_entries_once():
    rows = [_rec(_entry(6), "12", replaces="11"), _rec(_entry(5), "11"), _rec(_entry(3, instruction="SELL_SHORT", symbol="MSFT"), "10")]
    assert management.desk_opened(rows) == {("AAPL", "long"): 6.0, ("MSFT", "short"): 3.0}
    assert management.desk_opened([_rec(_entry(5), "2"), _rec(_entry(5, instruction="SELL"), "3")]) == {("AAPL", "long"): 0.0}
    assert management.desk_opened([_rec("junk"), _rec(None)]) == {}


@pytest.mark.parametrize("stop,ok", [("199.80", False), ("199.40", True), ("199.50", True), ("199.60", False)], ids=["0.1pct", "0.3pct", "0.25pct", "0.2pct"])
def test_r5_the_stop_keeps_the_least_distance_from_the_mark(stop, ok):
    verdict = _check(_node(stop=stop))                                                                     # mark 200, default 0.25%
    assert verdict is None if ok else _code(verdict) == "mgmt_stop_too_close"


def test_r6_the_distance_is_a_rule_of_the_desk():
    assert _check(_node(stop="199.80"), limits={"min_protective_stop_pct": 0.1}) is None
    assert _code(_check(_node(stop="196"), limits={"min_protective_stop_pct": 3})) == "mgmt_stop_too_close"
    assert _check(_node(stop="199.99"), limits={"min_protective_stop_pct": 0}) is None
    assert _code(_check(_node(stop="199.80"), limits={"min_protective_stop_pct": "x"})) == "mgmt_stop_too_close"        # a bad value is the default
    short = _node(instruction="BUY_TO_COVER", qty=5, stop="400.4", symbol="MSFT")
    assert _code(_check(short)) == "mgmt_stop_too_close" and _check(_node(instruction="BUY_TO_COVER", qty=5, stop="401.5", symbol="MSFT")) is None


def test_r7_a_fresh_quote_of_the_broker_is_the_reference():
    assert _code(_check(_node(stop="195"), preview=_quote(195.2))) == "mgmt_stop_too_close"                # the quote says 195.2, the position says 200
    assert _check(_node(stop="195"), preview=_quote(200.0), age=900.0) is None                             # a stale mark does not matter with a quote
    assert _code(_check(_node(stop="195"), preview=_quote(194.0))) == "mgmt_stop_wrong_side"


def test_r8_a_quote_that_cannot_be_read_waits():
    blind = [{"symbol": "AAPL", "qty": 10.0, "long_qty": 10.0, "short_qty": 0.0}]
    assert _code(_check(_node(), positions=blind, preview=_quote("n/a"))) == "mgmt_mark_unreadable"
    assert _code(_check(_node(), positions=blind, preview=_quote(0))) == "mgmt_mark_unreadable"
    assert _code(_check(_node(), age=300.0)) == "mgmt_mark_stale"                                          # only an old mark of the position
    assert _check(_node(), positions=blind, preview=_quote(200.0)) is None


def test_r9_a_limit_target_counts_with_the_stop():
    target = _open("0", 7, "LIMIT", order_id=3, price="215")
    target["data"].pop("stopPrice")
    assert _code(_check(_node(qty=4), open_orders=[target])) == "mgmt_stop_qty"                            # 7 + 4 > 10: both fill, the position flips
    assert _check(_node(qty=3), open_orders=[target]) is None
    market = _open("0", 8, "MARKET", order_id=4)
    market["data"].pop("stopPrice")
    assert _code(_check(_node(qty=3), open_orders=[market])) == "mgmt_stop_qty"


def test_r10_the_children_of_an_oco_count():
    child_stop, child_limit = _node(qty=5, stop="185"), _node("LIMIT", qty=5, stop=None, price="215")
    oco = {"order_id": "5", "status": "WORKING", "data": {"orderStrategyType": "OCO", "status": "WORKING", "orderId": 5,
                                                           "childOrderStrategies": [child_stop, child_limit]}}
    assert _code(_check(_node(qty=1), open_orders=[oco])) == "mgmt_stop_qty"          # 5 + 5 are both live exits: nothing is left
    bracket = {"order_id": "6", "status": "FILLED", "data": {**_node(instruction="BUY", qty=8, stop=None, kind="LIMIT"), "status": "FILLED",
                                                              "childOrderStrategies": [{**_node("LIMIT", qty=8, stop=None, price="215"), "status": "WORKING"}]}}
    assert _code(_check(_node(qty=3), open_orders=[bracket])) == "mgmt_stop_qty"      # a live child of a filled parent still exits 8
    assert _check(_node(qty=2), open_orders=[bracket]) is None


@pytest.mark.parametrize("child", [
    "junk",                                                                                                        # a child that is not an order
    {"orderType": "LIMIT", "status": "WORKING"},                                                                   # a live child with no legs
    {**_node("LIMIT", stop=None, price="215"), "orderLegCollection": [{"instruction": "SELL", "instrument": {"symbol": "AAPL"}}]},    # no quantity
    {**_node("LIMIT", stop=None, price="215"), "orderLegCollection": [{"instruction": "SELL", "quantity": "x", "instrument": {"symbol": "AAPL"}}]},
    {**_node("LIMIT", stop=None, price="215"), "childOrderStrategies": "x"},
], ids=["junk", "no_legs", "no_qty", "bad_qty", "bad_children"])
def test_r11_an_oco_child_that_cannot_be_read_waits(child):
    oco = {"order_id": "5", "status": "WORKING", "data": {"orderStrategyType": "OCO", "status": "WORKING", "childOrderStrategies": [_node(qty=1, stop="185"), child]}}
    assert _code(_check(_node(qty=1), open_orders=[oco])) == "mgmt_exits_unreadable"


def test_r12_other_symbols_and_the_other_side_do_not_count():
    other = _open("0", 9, "LIMIT", order_id=8, symbol="MSFT", instruction="BUY_TO_COVER", price="390")
    entry = _open("0", 9, "LIMIT", order_id=9, instruction="BUY", price="150")                              # an entry on the same symbol
    for o in (other, entry):
        o["data"].pop("stopPrice")
    assert _check(_node(qty=10), open_orders=[other, entry]) is None


# ------------------------------------------------------------------------------------------------------ through service.place
def test_r13_a_shared_account_waits_through_service_place(ready):
    from desks_support import make_desk
    from hokma.broker import desk_accounts

    _no_rule(ready)
    other = make_desk(ready.db, name="La del dueno")
    desk_accounts.add_account(other["id"], ready.account_id, db=ready.db)                                 # the account is now in two desks
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=90.0))
    answer = service.place(ready.desk_id, _sell_stop(), "protect", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and "belong to this desk" in answer["why"] and _writes(ready) == []


def test_r14_a_shared_account_goes_alone_for_what_the_desk_opened(ready):
    from desks_support import make_desk
    from hokma.broker import desk_accounts

    _no_rule(ready)
    other = make_desk(ready.db, name="La del dueno")
    desk_accounts.add_account(other["id"], ready.account_id, db=ready.db)
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    created(ready.fake, 902)
    assert service.place(ready.desk_id, limit("BUY", 4, "10.00"), "entry", service.owner_who(), db=ready.db)["status"] == "sent"      # the desk opened 4
    ready.fake.calls.clear()
    over = service.place(ready.desk_id, _sell_stop("9.00", qty=6), "protect", AGENT, db=ready.db)
    assert over["status"] == "needs_owner" and "more than what the desk opened (4)" in over["why"]
    created(ready.fake, 903)
    assert service.place(ready.desk_id, _sell_stop("9.00", qty=4), "protect", AGENT, db=ready.db)["status"] == "sent"


def test_r15_the_distance_through_service_place(ready):
    _no_rule(ready)
    ready.fake.on("GET", ACCOUNT, account_body([pos("AAPL", long=10, value=100.0)]))                      # mark 10
    ready.fake.on("POST", PREVIEW_PATH, pb(value=99.0))
    answer = service.place(ready.desk_id, _sell_stop("9.99"), "protect", AGENT, db=ready.db)
    assert answer["status"] == "needs_owner" and "too close to the price" in answer["why"] and _writes(ready) == []
