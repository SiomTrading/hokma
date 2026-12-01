"""Hokma 1.4.4 (task 3450, SPEC-064): the backtest of a strategy that fixes its stop and target on the bar of its signal reads like NinjaTrader.

1. The stop and the target of an entry are measured from the price where it fills: a level fixed on the signal bar moves with the fill, and a stop touched inside the
   entry bar fills at its own price and not at the far extreme of the bar.
2. A continuous root whose front contract has every bar of the window runs on that contract, not on the series of the provider that carries its own roll jumps.
3. The returns of the statistics start from the opening equity: the result of day one is in the total return and the Sharpe.
4. The slippage of a run is the ticks against of each fill, nothing else."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pandas as pd
import pytest
from backtest import support
from backtest.runner_support import NQ
from backtest.session_support import session_bars
from backtest.support import requires_engine

from hokma.backtest import data_feed, engine, results, runner
from hokma.backtest.fills import Decision
from hokma.backtest.results import EquityCurve
from hokma.backtest.ticks import Bar
from hokma.data import ohlcv
from hokma.data.providers import BarService, RawBars

UTC = timezone.utc
T0 = datetime(2026, 11, 23, 14, 0, tzinfo=UTC)
TICK, MULT = D("0.25"), D(20)


def bar(i, o, h, l, c, day=0):
    return Bar(T0 + timedelta(days=day, minutes=i), D(o), D(h), D(l), D(c), D(100))


def long_entry(**over):
    """The decision of the strategy of the report: stop 25 and target 50 points from the close of the signal bar (20000), as absolute prices."""
    base = dict(stop_points=D(25), target_points=D(50), stop_at=D(19975), target_at=D(20050))
    base.update(over)
    return Decision("enter", "long", D(1), **base)


def short_entry(**over):
    base = dict(stop_points=D(25), target_points=D(50), stop_at=D(20025), target_at=D(19950))
    base.update(over)
    return Decision("enter", "short", D(1), **base)


def run(bars, decisions):
    """`decisions`: {index of the signal bar: Decision}. Costs of Schwab (2.25 per side), one tick against, 1 contract of NQ."""
    plan = {bars[i].ts.strftime("%Y-%m-%dT%H:%M:%SZ"): [d] for i, d in decisions.items()}
    return engine.run(support.spec(), bars, support.plan(bars, plan), tick_size=TICK, multiplier=MULT, symbol="NQZ6", protective_orders=True)


pytestmark_engine = requires_engine


# ---- 1. the stop and the target are measured from the fill ----
def test_the_levels_of_a_fixed_stop_and_target_move_by_what_the_fill_moved_from_the_signal_close():
    from hokma.backtest.fills import protective_levels

    assert protective_levels(long_entry(), D(20010)) == (D(19985), D(20060))
    assert protective_levels(long_entry(), D(19960)) == (D(19935), D(20010))
    assert protective_levels(short_entry(), D(19990)) == (D(20015), D(19940))
    assert protective_levels(long_entry(), D(20000)) == (D(19975), D(20050))                       # a fill at the close changes nothing
    assert protective_levels(Decision("enter", "long", stop_points=D(25), target_points=D(50)), D(20010)) == (D(19985), D(20060))    # a distance is from the fill, as before


@requires_engine
def test_a_gap_up_does_not_widen_the_stop_the_loss_is_the_stop_distance_and_the_ticks_against():
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20010", "20012", "19990", "19995"), bar(2, "19995", "19996", "19980", "19982")]
    out = run(bars, {0: long_entry()})
    trade = out.trades[0]
    assert (trade.entry_price, trade.exit_price, trade.exit_tag) == (D("20010.25"), D("19984.75"), "stop")          # 25 points from the fill, a tick against on each side
    assert trade.pnl_usd == D("-514.50")                                                                           # 25.5 points x 20 plus 4.50 of commission (it was 35.5 points)


@requires_engine
def test_a_gap_down_through_the_old_stop_still_has_a_stop_at_its_distance_from_the_fill():
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "19960", "19965", "19930", "19932"), bar(2, "19932", "19934", "19930", "19931")]
    out = run(bars, {0: long_entry()})
    assert [t.exit_tag for t in out.trades] == ["stop"] and out.open_qty == 0
    assert (out.trades[0].exit_price, out.trades[0].pnl_usd) == (D("19934.75"), D("-514.50"))                      # the old stop was above the market and never filled


@requires_engine
def test_the_target_moves_with_the_fill_too():
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20010", "20020", "20005", "20015"), bar(2, "20015", "20052", "20012", "20040"),
            bar(3, "20040", "20062", "20038", "20060")]
    out = run(bars, {0: long_entry()})
    trade = out.trades[0]
    assert trade.exit_tag == "target" and out.priced[-1].bar_index == 3 and trade.exit_price == D("20060")      # bar 2 reached 20050 only: the target is 50 points from the fill, 20060


@requires_engine
def test_a_target_that_the_market_only_touches_fills_at_its_price_in_that_bar_never_better_and_never_a_tick_later():
    for high in ("20060", "20061"):                                                          # touched exactly, and traded through by a tick
        bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20010", "20020", "20005", "20015"), bar(2, "20015", "20052", "20012", "20040"),
                bar(3, "20040", high, "20038", "20050"), bar(4, "20050", "20070", "20045", "20065")]
        out = run(bars, {0: long_entry()})
        trade = out.trades[0]
        assert (trade.exit_tag, trade.entry_price, trade.exit_price, trade.pnl_usd) == ("target", D("20010.25"), D("20060"), D("990.50"))    # +49.75 pts x 20 - 9 of commissions
        assert out.priced[-1].bar_index == 3                                                  # the bar that touched it, not the next one


@requires_engine
def test_a_target_crossed_by_a_gap_fills_at_its_price_and_a_short_target_is_the_mirror():
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20010", "20020", "20005", "20015"), bar(2, "20070", "20080", "20065", "20075")]
    trade = run(bars, {0: long_entry()}).trades[0]
    assert (trade.exit_tag, trade.exit_price, trade.pnl_usd) == ("target", D("20060"), D("990.50"))                   # the open was better: the run keeps the target price
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "19990", "19995", "19980", "19985"), bar(2, "19985", "19990", "19940", "19945")]
    trade = run(bars, {0: short_entry()}).trades[0]
    assert (trade.entry_price, trade.exit_tag, trade.exit_price) == (D("19989.75"), "target", D("19940"))


@requires_engine
def test_a_short_that_gaps_down_gets_the_mirror_of_it():
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "19990", "19995", "19980", "19985"), bar(2, "19985", "20016", "19984", "20010")]
    trade = run(bars, {0: short_entry()}).trades[0]
    assert (trade.entry_price, trade.exit_price, trade.pnl_usd) == (D("19989.75"), D("20015.25"), D("-514.50"))


@requires_engine
def test_a_stop_touched_inside_the_entry_bar_fills_at_its_own_price_not_at_the_low_of_the_bar():
    bars = [bar(0, "20000", "20001", "19999", "20000"), bar(1, "20000", "20003", "19970", "19972"), bar(2, "19972", "19976", "19970", "19972")]
    out = run(bars, {0: long_entry()})
    trade = out.trades[0]
    assert (trade.exit_price, trade.pnl_usd) == (D("19974.75"), D("-514.50"))                                      # it was 19969.75: 30.5 points
    assert out.priced[1].bar_index == 1                                                                           # entry and exit are in the same bar


# ---- 4. the slippage is the ticks against ----
@requires_engine
def test_the_slippage_of_a_run_is_one_tick_per_fill_and_the_trades_and_the_curve_agree_with_it():
    bars, decisions = [], {}
    for k in range(3):                                      # three days: a signal bar, an entry bar that touches the stop, a bar after it
        base = len(bars)
        bars += [bar(0, "20000", "20001", "19999", "20000", day=k), bar(1, "20000", "20003", "19970", "19972", day=k), bar(2, "19972", "19976", "19970", "19972", day=k)]
        decisions[base] = long_entry()
    out = run(bars, decisions)
    assert len(out.priced) == 6 and [t.pnl_usd for t in out.trades] == [D("-514.50")] * 3
    assert out.costs_usd["slippage"] == D(5) * 6 and out.costs_usd["commission"] == D("13.50")                     # 5 USD a fill (1 tick of NQ), it was 330
    curve = EquityCurve(tuple(t for t, _ in out.equity), tuple(v for _, v in out.equity))
    compounded = (1 + results.equity_returns(curve)).prod() - 1
    assert float(compounded) == pytest.approx(float(curve.equity_usd[-1] / curve.equity_usd[0] - 1), abs=1e-12)    # 3. the total return is final over opening
    assert out.mtm_pnl_usd == sum((t.pnl_usd for t in out.trades), D(0))


# ---- 3. the returns start at the opening equity ----
def test_the_first_day_is_a_return_from_the_opening_equity_not_a_zero():
    day = lambda d, h: datetime(2026, 11, d, h, tzinfo=UTC)
    curve = EquityCurve((day(23, 14), day(23, 21), day(24, 21), day(25, 21)), (D(100_000), D(105_000), D(100_419), D(100_419)))
    returns = results.equity_returns(curve)
    assert list(returns.round(6)) == [0.05, round(100_419 / 105_000 - 1, 6), 0.0] and [d.day for d in returns.index] == [23, 24, 25]
    assert (1 + returns).prod() - 1 == pytest.approx(0.00419)                                                      # it read -4.4 percent: the +4,700 of day one was left out
    assert len(results.equity_returns(EquityCurve((day(23, 14), day(23, 21)), (D(100_000), D(101_000))))) == 1


# ---- 2. the continuous root ----
def frame_of(day):
    return pd.DataFrame({k: [float(getattr(b, k)) for b in day] for k in ("open", "high", "low", "close", "volume")},
                        index=pd.DatetimeIndex([b.ts for b in day], name="time"))


def fetch_with(frames, asked):
    def fetcher(symbol, interval):
        asked.append(symbol)
        return RawBars(frames.get(symbol, next(iter(frames.values())).iloc[0:0]), datetime(2025, 11, 11, tzinfo=UTC))

    service = BarService({"p": fetcher})
    return lambda symbol, interval, **kw: ohlcv.bars(f"p|{symbol}", interval, service=service, **kw)


def test_a_front_contract_that_has_the_whole_window_is_the_series_and_the_roll_jump_of_the_provider_is_not_in_it():
    day = session_bars("day")
    contract = frame_of(day)
    provider = contract.copy()
    provider.loc[provider.index[200:], ["open", "high", "low", "close"]] += 591.0                                   # the provider rolled to the next contract in the middle of the day
    asked = []
    fetch = fetch_with({"FUT:NQ:2025-12": contract, "NQ=F": provider}, asked)
    data = runner.default_source(fetch=fetch)(NQ, support.spec(start=day[0].ts, end=day[-1].ts))
    closes = [float(b.close) for b in data.bars]
    assert closes == list(contract["close"]) and max(abs(b - a) for a, b in zip(closes, closes[1:])) < 100
    assert any(w.startswith("single_contract:FUT:NQ:2025-12") for w in data.warnings) and not any(w.startswith("continuous_provider_series") for w in data.warnings)


def test_a_front_contract_that_does_not_reach_the_window_leaves_the_series_of_the_provider_with_its_notice():
    day = session_bars("day")
    asked = []
    fetch = fetch_with({"FUT:NQ:2025-12": frame_of(day[len(day) // 2:]), "NQ=F": frame_of(day)}, asked)
    data = runner.default_source(fetch=fetch)(NQ, support.spec(start=day[0].ts, end=day[-1].ts))
    assert len(data.bars) == len(day) and any(w.startswith("continuous_provider_series:NQ=F") for w in data.warnings)
