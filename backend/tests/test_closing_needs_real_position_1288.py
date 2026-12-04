"""Bug 1288 (SPEC-037, real money): a closing order is only one that reduces a position the broker reports. The name of an instruction
(SELL_TO_CLOSE, BUY_TO_CLOSE) or a positionEffect CLOSING is never believed. An agent order that does not reduce a real position is an entry."""
import pytest
from broker_orders_support import eq, limit

from hokma.broker import rules
from hokma.broker.types import Position

OPT = "XYZ   261218C00045000"


def position(symbol="AAPL", long=0.0, short=0.0, asset="EQUITY"):
    return Position(account_id=1, symbol=symbol, qty=long - short, avg_price=10.0, asset_type=asset, long_qty=long, short_qty=short,
                    market_value=100.0, day_pl=0.0, multiplier=None)


HELD = [position("AAPL", long=10), position("TSLA", short=5), position(OPT, long=2, asset="OPTION")]


def closing(order, held=HELD):
    return rules.order_facts(order, held)["closing"]


@pytest.mark.parametrize("order", [
    limit("SELL_TO_CLOSE", 50),                                        # 50 with 10 held: the extra 40 is not a close
    limit("BUY_TO_CLOSE", 1, symbol="AAPL"),                           # buy to close with no short position
    limit("SELL_TO_CLOSE", 1, symbol="MSFT"),                          # a symbol the account does not hold
    limit("BUY", 1, symbol="NVDA") | {"orderLegCollection": [{**eq("BUY", 1, "NVDA"), "positionEffect": "CLOSING"}]},
    limit("SELL", 11),                                                 # change of side: closes 10 and opens a short of 1
    limit("BUY", 6, symbol="TSLA"),                                    # covers 5 and goes long 1
    limit("SELL", 3, symbol="TSLA"),                                   # same side as the short: it increases it
    limit("BUY_TO_CLOSE", 1, symbol=OPT),                              # a long option cannot be closed by buying
    limit("SELL_TO_CLOSE", 3, symbol=OPT),                             # more contracts than held
    limit("SELL_TO_CLOSE", 1, symbol="XYZ   261218C00050000"),         # another contract of the same underlying
    limit("SELL_TO_OPEN", 1),
    limit("SELL_SHORT", 1),
])
def test_an_order_that_does_not_reduce_a_real_position_is_not_closing(order):
    assert closing(order) is False, order


def test_a_disguised_increase_in_two_legs_is_not_closing():
    two = limit("SELL", 6) | {"orderLegCollection": [eq("SELL", 6), {**eq("SELL_TO_CLOSE", 6), "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]}
    assert closing(two) is False                                       # 12 against 10 held: the same shares cannot be reduced twice


def test_two_exits_that_add_up_to_more_than_held_are_not_closing_but_an_oco_of_them_is():
    both = {"orderStrategyType": "TRIGGER", **limit("SELL", 6), "childOrderStrategies": [limit("SELL", 6, "20.00")]}
    assert closing(both) is False
    oco = {"orderStrategyType": "OCO", "childOrderStrategies": [limit("SELL", 10, "20.00"), limit("SELL", 10, "5.00")]}
    assert closing(oco) is True                                        # only one branch fills


def test_unreadable_positions_close_nothing_and_ask_the_owner():
    assert rules.order_facts(limit("SELL", 1), None)["closing"] is False
    answer = rules.evaluate(action="place", orders_enabled=True, desk_status="active", account_ok=True, order=limit("SELL", 1),
                            positions=None, capital=10000.0)
    assert answer["result"] == "needs_owner" and "positions_unreadable" in answer["flags"]


@pytest.mark.parametrize("order", [
    limit("SELL", 10), limit("SELL_TO_CLOSE", 4), limit("BUY_TO_COVER", 5, symbol="TSLA"), limit("BUY", 5, symbol="TSLA"),
    limit("BUY_TO_CLOSE", 2, symbol="TSLA"), limit("SELL_TO_CLOSE", 2, symbol=OPT),
])
def test_a_reduction_within_what_is_held_is_closing(order):
    assert closing(order) is True, order


def test_a_sell_to_close_with_no_position_counts_as_a_short_leg():
    assert rules.order_facts(limit("SELL_TO_CLOSE", 1, symbol="MSFT"), HELD)["has_short"] is True
    assert rules.order_facts(limit("SELL", 4), HELD)["has_short"] is False
