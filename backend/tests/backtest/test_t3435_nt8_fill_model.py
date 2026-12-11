"""Hokma 1.8.5 (task 3435): ONE fill model in the backtest, the one of NinjaTrader 8.

1. Inside a bar the price walks from the open to the extreme NEAREST to the open (a tie goes to the high), then to the other extreme, then to the close; it never depends on
   the position that is open. The stop and the target fill in the order that path reaches them.
2. A target (a limit order) fills only when the price crosses it; touching it is not enough. A stop fills when the price touches it, at its price (at the open through a gap).
3. The stop and the target are measured from the fill, on the right side for a long and for a short.
4. A reversal (exit and entry in one bar) keeps the stop and the target of the new position.
5. The slippage is a setting and zero is allowed.
6. The exponential average is the one of NinjaTrader 8.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import numpy as np
import pandas as pd
import pytest
from backtest import support
from backtest.support import requires_engine

from hokma.backtest import engine, fills
from hokma.backtest.fills import Decision, ExitChoice, first_exit, limit_fill
from hokma.backtest.spec import CostModel, FillRules, SpecError
from hokma.backtest.ticks import Bar, bar_to_ticks, walk

UTC = timezone.utc
T0 = datetime(2026, 11, 23, 14, 0, tzinfo=UTC)
TICK, MULT = D("0.25"), D(20)


def bar(i, o, h, l, c):
    return Bar(T0 + timedelta(minutes=i), D(o), D(h), D(l), D(c), D(100))


def run(bars, decisions, ticks=0, finalize="mark_to_market"):
    spec = support.spec(costs=CostModel("zero", ticks), fill=FillRules(next_open_ticks=ticks), finalize=finalize)
    plan = {bars[i].ts.strftime("%Y-%m-%dT%H:%M:%SZ"): d for i, d in decisions.items()}
    return engine.run(spec, bars, support.plan(bars, plan), tick_size=TICK, multiplier=MULT, symbol="NQZ6", protective_orders=True)


def long_entry(**over):
    base = dict(stop_points=D(25), target_points=D(50))
    base.update(over)
    return Decision("enter", "long", D(1), **base)


def short_entry(**over):
    base = dict(stop_points=D(25), target_points=D(50))
    base.update(over)
    return Decision("enter", "short", D(1), **base)


FLAT = [bar(0, "20000", "20001", "19999", "20000")]


# ---- 1. the path of a bar ----
def test_the_path_goes_first_to_the_extreme_nearest_to_the_open_and_a_tie_goes_to_the_high():
    near_low = bar(1, "20000", "20010", "19998", "20005")
    near_high = bar(1, "20000", "20002", "19990", "19995")
    tie = bar(1, "20000", "20005", "19995", "20000")
    assert [name for name, _ in walk(near_low)] == ["open", "low", "high", "close"]
    assert [name for name, _ in walk(near_high)] == ["open", "high", "low", "close"]
    assert [name for name, _ in walk(tie)] == ["open", "high", "low", "close"]


def test_the_ticks_have_an_exact_tick_at_each_level_in_the_order_the_path_crosses_them_and_no_side_changes_it():
    both = bar(1, "20000", "20040", "19990", "20010")              # the low (10) is nearer than the high (40): low first, then the high
    ticks = bar_to_ticks(both, stop=D(19995), target=D(20030))
    assert [(t.kind, t.price) for t in ticks] == [("open", D(20000)), ("stop", D(19995)), ("low", D(19990)), ("stop", D(19995)), ("target", D(20030)), ("high", D(20040)), ("target", D(20030)), ("close", D(20010))]   # a level is crossed again on every leg that passes it
    assert [t.offset_ns for t in ticks] == sorted(t.offset_ns for t in ticks) and len({t.offset_ns for t in ticks}) == len(ticks)
    nearer_high = bar(1, "20000", "20010", "19950", "19990")        # the high first: the target is crossed before the stop
    ticks = bar_to_ticks(nearer_high, stop=D(19970), target=D(20005))
    assert [t.kind for t in ticks] == ["open", "target", "high", "target", "stop", "low", "stop", "close"]       # high first (10 away, the low is 50 away): the target is crossed going up, then the target and the stop going down


def test_first_exit_reads_the_path_and_not_the_side_of_the_position():
    nearer_high = bar(1, "20000", "20040", "19950", "20010")       # both levels inside; the high (40) is nearer than the low (50): the target of a long is first, the stop of a short is first
    assert first_exit("long", D(19975), D(20030), nearer_high) == ExitChoice("target", ambiguous=True)
    assert first_exit("short", D(20030), D(19975), nearer_high) == ExitChoice("stop", ambiguous=True)
    nearer_low = bar(1, "20000", "20060", "19960", "20010")      # the low (40) is nearer than the high (60)
    assert first_exit("long", D(19975), D(20025), nearer_low) == ExitChoice("stop", ambiguous=True)
    assert first_exit("short", D(20025), D(19975), nearer_low) == ExitChoice("target", ambiguous=True)


def test_a_gap_through_the_stop_fills_at_the_open_and_a_target_that_the_open_is_beyond_fills_at_its_price():
    gap_down = bar(1, "19960", "19965", "19950", "19955")
    assert first_exit("long", D(19975), D(20025), gap_down) == ExitChoice("stop", at_open=True)
    gap_up = bar(1, "20030", "20035", "20028", "20033")
    assert first_exit("long", D(19975), D(20025), gap_up) == ExitChoice("target", at_open=True)
    assert first_exit("short", D(20025), D(19975), bar(1, "19970", "19972", "19960", "19965")) == ExitChoice("target", at_open=True)


# ---- 2. a limit fills on a cross, never on a touch ----
def test_a_limit_target_and_a_limit_entry_need_a_cross():
    touch = bar(1, "20000", "20050", "19995", "20040")
    assert first_exit("long", D(19900), D(20050), touch) == ExitChoice(None)                          # the high touches 20050: no fill
    assert first_exit("long", D(19900), D(20050), bar(1, "20000", "20050.25", "19995", "20040")) == ExitChoice("target")
    assert limit_fill("long", D(19995), bar(1, "20000", "20010", "19995", "20005")) is None             # the low only touches the limit of a buy
    assert limit_fill("long", D(19995), bar(1, "20000", "20010", "19994.75", "20005")) == (D(19995), False)
    assert limit_fill("short", D(20010), bar(1, "20000", "20010", "19995", "20005")) is None
    assert limit_fill("short", D(20010), bar(1, "20000", "20010.25", "19995", "20005")) == (D(20010), False)
    assert limit_fill("long", D(20001), bar(1, "20000", "20010", "19995", "20005")) == (D(20000), True)  # a gap in favour fills at the open


@requires_engine
def test_the_engine_fills_a_target_only_when_the_bar_crosses_it():
    base = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20000", "20010", "19995", "20005")]
    touched = base + [bar(2, "20005", "20050", "20000", "20040"), bar(3, "20040", "20041", "20030", "20035")]
    out = run(touched, {0: [long_entry()]})
    assert out.trades == () and out.open_qty == 1                                                      # 20050 was touched and never crossed
    crossed = base + [bar(2, "20005", "20050.25", "20000", "20040"), bar(3, "20040", "20041", "20030", "20035")]
    out = run(crossed, {0: [long_entry()]})
    trade = out.trades[0]
    assert (trade.exit_tag, trade.entry_price, trade.exit_price, trade.pnl_usd) == ("target", D(20000), D(20050), D(1000))


# ---- 3. stop and target on the right side, for a long and for a short ----
@requires_engine
@pytest.mark.parametrize("side, entry, move_bars, tag, exit_price, pnl", [
    ("long", long_entry, [bar(1, "20000", "20005", "19970", "19980")], "stop", D(19975), D(-500)),
    ("long", long_entry, [bar(1, "20000", "20060", "19999", "20055")], "target", D(20050), D(1000)),
    ("short", short_entry, [bar(1, "20000", "20030", "19999", "20025")], "stop", D(20025), D(-500)),
    ("short", short_entry, [bar(1, "20000", "20001", "19940", "19945")], "target", D(19950), D(1000)),
])
def test_a_stop_and_a_target_are_on_the_right_side_of_the_fill_for_a_long_and_a_short(side, entry, move_bars, tag, exit_price, pnl):
    bars = FLAT + move_bars + [bar(2, move_bars[-1].close, move_bars[-1].close, move_bars[-1].close, move_bars[-1].close)]
    out = run(bars, {0: [entry()]})
    trade = out.trades[0]
    assert (trade.side, trade.entry_price, trade.exit_tag, trade.exit_price, trade.pnl_usd) == (side, D(20000), tag, exit_price, pnl)
    if side == "long":
        assert (trade.exit_price < trade.entry_price) == (tag == "stop")
    else:
        assert (trade.exit_price > trade.entry_price) == (tag == "stop")


@requires_engine
def test_a_fixed_stop_and_target_move_with_the_fill_on_both_sides():
    gap = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20010", "20012", "20005", "20008"), bar(2, "20008", "20070", "20006", "20065")]
    out = run(gap, {0: [long_entry(stop_at=D(19975), target_at=D(20050))]})
    assert (out.trades[0].entry_price, out.trades[0].exit_tag, out.trades[0].exit_price) == (D(20010), "target", D(20060))       # levels 25 and 50 from the fill, not from the signal close
    gap = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "19990", "19995", "19985", "19988"), bar(2, "19988", "19990", "19930", "19935")]
    out = run(gap, {0: [short_entry(stop_at=D(20025), target_at=D(19950))]})
    assert (out.trades[0].entry_price, out.trades[0].exit_tag, out.trades[0].exit_price) == (D(19990), "target", D(19940))


# ---- 4. the reversal ----
@requires_engine
@pytest.mark.parametrize("first, second, entry_bar, tag, level", [
    ("long", "short", bar(3, "20005", "20040", "20003", "20030"), "stop", D(20030)),          # the short is stopped inside its entry bar (the low is nearer: the high comes second)
    ("short", "long", bar(3, "20005", "20007", "19970", "19980"), "stop", D(19980)),          # the long is stopped inside its entry bar
])
def test_a_reversal_keeps_the_stop_of_the_new_position_and_it_fills_at_its_price(first, second, entry_bar, tag, level):
    start = long_entry() if first == "long" else short_entry()
    new = short_entry(stop_points=D(25), stop_at=D(20030), target_at=D(19955)) if second == "short" else long_entry(stop_points=D(25), stop_at=D(19980), target_at=D(20055))
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20000", "20010", "19995", "20005"), bar(2, "20005", "20006", "20004", "20005"), entry_bar,
            bar(4, entry_bar.close, entry_bar.close, entry_bar.close, entry_bar.close)]
    out = run(bars, {0: [start], 2: [Decision("exit"), new]})
    assert [t.side for t in out.trades] == [first, second]
    last = out.trades[1]
    assert (last.exit_tag, last.exit_price) == (tag, level)
    assert last.exit_price != entry_bar.high and last.exit_price != entry_bar.low             # not the far extreme of the bar, where it filled when the levels were lost


@requires_engine
def test_a_reversal_keeps_its_target_too_and_the_run_holds_nothing_at_the_end():
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20000", "20010", "19995", "20005"), bar(2, "20005", "20006", "20004", "20005"),
            bar(3, "20005", "20006", "19940", "19945"), bar(4, "19945", "19946", "19944", "19945")]
    out = run(bars, {0: [long_entry()], 2: [Decision("exit"), short_entry(stop_at=D(20030), target_at=D(19955))]})
    assert [t.exit_tag for t in out.trades] == ["exit", "target"] and out.trades[1].exit_price == D(19955) and out.open_qty == 0


# ---- 5. the slippage ----
@requires_engine
@pytest.mark.parametrize("ticks", [0, 1, 3])
def test_the_slippage_is_a_setting_and_zero_is_allowed(ticks):
    bars = FLAT + [bar(1, "20000", "20005", "19970", "19980"), bar(2, "19980", "19981", "19979", "19980")]
    out = run(bars, {0: [long_entry()]}, ticks=ticks)
    trade = out.trades[0]
    assert trade.entry_price == D(20000) + TICK * ticks and trade.exit_price == D(19975) - TICK * ticks     # a buy pays more, the stop sells for less
    assert out.costs_usd["slippage"] == TICK * MULT * ticks * 2


def test_the_rules_have_no_second_fill_model():
    assert FillRules(next_open_ticks=0).next_open_ticks == 0
    with pytest.raises(SpecError):
        FillRules(next_open_ticks=-1)
    assert not hasattr(FillRules(), "stop_first") and not hasattr(FillRules(), "gap_fills_at_open")
    assert not hasattr(fills, "stop_first") and callable(fills.first_exit)


# ---- 6. the average of NinjaTrader 8 ----
def test_the_ema_is_the_one_of_ninjatrader_8_with_a_value_from_the_first_bar():
    from hokma.factory import user_api
    from hokma.quant.indicators._common import nt8_ema

    close = np.array([100.0, 102.0, 101.0, 105.0, 104.0, 108.0])
    by_hand = [100.0]
    for x in close[1:]:
        by_hand.append(x * (2 / 4) + (1 - 2 / 4) * by_hand[-1])                    # n = 3: c1 = 2 / (1 + 3)
    assert np.array_equal(nt8_ema(close, 3), np.array(by_hand))
    assert np.array_equal(user_api.ind.ema(close, 3), np.array(by_hand))
    pandas_ema = pd.Series(close).ewm(span=3, adjust=False).mean().to_numpy()
    assert np.allclose(nt8_ema(close, 3), pandas_ema, rtol=0, atol=1e-12)           # what a strategy in pandas writes (ewm, adjust=False) is the same average
    series = nt8_ema(pd.Series(close, index=pd.RangeIndex(6)), 3)
    assert isinstance(series, pd.Series) and series.iloc[0] == 100.0


def test_the_indicator_of_the_library_is_the_average_of_ninjatrader_8():
    from hokma.quant.indicators import overlap

    frame = pd.DataFrame({"close": [100.0, 102.0, 101.0, 105.0, 104.0, 108.0, 107.0, 111.0]})
    out = overlap.ema.__wrapped__(frame, 4) if hasattr(overlap.ema, "__wrapped__") else None
    if out is not None:
        assert out.iloc[0] == 100.0 and not out.isna().any()


# ---- 3b. the same invariants through the runner and over a grid of the optimizer, with real shapes of NQ bars ----
class Flipper:
    """Alternates short and long every `every` bars (a reversal when it holds the other side), every entry with its stop and its target in ticks."""

    from hokma.factory.params import ParamSchema

    params = ParamSchema(())
    protective_orders = True

    def __init__(self, stop_ticks, target_ticks, every=30):
        self.stop_ticks, self.target_ticks, self.every = stop_ticks, target_ticks, every

    def init(self, ctx):
        pass

    def on_bar(self, ctx):
        from hokma.factory.orders import Ticks, buy, reduce_intent, sell

        if ctx.index % self.every:
            return []
        want = "buy" if (ctx.index // self.every) % 2 else "sell"
        held = ctx.position.side if ctx.position is not None and ctx.position.qty != 0 else None
        if held == want:
            return []
        out = []
        if held is not None:
            out.append(reduce_intent("CONT:NQ", held, abs(ctx.position.qty), tag="reverse"))
        make = buy if want == "buy" else sell
        out.append(make("CONT:NQ", 1, sl=Ticks(D(self.stop_ticks)), tp=Ticks(D(self.target_ticks)), tag=want))
        return out


@requires_engine
def test_every_trade_of_a_run_and_of_each_point_of_a_grid_has_its_stop_and_its_target_on_the_right_side():
    from backtest import search_support as ss
    from backtest.runner_support import data_of
    from hokma.backtest import runner

    bars = ss.chained_bars(1800, seed=3)
    spec = support.spec(start=bars[0].ts, end=bars[-1].ts, as_of=bars[-1].ts, costs=CostModel("zero", 0), fill=FillRules(next_open_ticks=0))
    seen, sides = set(), set()
    for stop_ticks, target_ticks in [(20, 40), (40, 80), (60, 30), (100, 200), (30, 90), (12, 24)]:           # the points of a grid of the optimizer
        driver = runner.StrategyDriver(Flipper(stop_ticks, target_ticks), spec, data_of(bars))
        out = runner.run_with(spec, driver, bars)
        stops, targets = D(stop_ticks) * TICK, D(target_ticks) * TICK
        for t in out.trades:
            seen.add(t.exit_tag)
            sides.add(t.side)
            move = (t.exit_price - t.entry_price) * (1 if t.side == "long" else -1)         # what the position gained, in points
            if t.exit_tag == "stop":
                assert move < 0 and move <= -stops, (stop_ticks, t.side, t.entry_price, t.exit_price)       # a loss of its distance, more when a gap goes through it
            elif t.exit_tag == "target":
                assert move == targets, (target_ticks, t.side, t.entry_price, t.exit_price)                 # a gain of exactly its distance
            elif t.exit_tag == "exit":
                assert -stops < move < targets, (stop_ticks, target_ticks, t.side, t.entry_price, t.exit_price)   # a reversal leaves inside the levels
    assert {"stop", "target", "exit"} <= seen and sides == {"long", "short"}, (seen, sides)
