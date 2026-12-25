"""Fast sweep (SPEC-020, 4.5): B-32 and V-01. The fill arithmetic is checked by hand on six bars; the agreement with the engine is checked on a
long series built from the real NQ bars of the fixture (see search_support.chained_bars: the fixture has no long real series, so the series
is made of real moves, chained and seeded)."""
import time
from decimal import Decimal as D

import numpy as np
import pytest

from backtest import search_support as ss
from dbsupport import db, env  # noqa: F401  (fixtures)
from exec_support import desks_db  # noqa: F401  (fixture)
from backtest import support
from backtest.support import requires_engine
from hokma.backtest import sweep
from hokma.backtest.spec import SpecError
from hokma.backtest.sweep import Arrays, SweepCosts
from hokma.quant.errors import BadInput

# ticks of 0.25 and a multiplier of 20: one tick is 5 USD; the commission is 2.25 per side, so one side costs 5 + 2.25 = 7.25
COSTS = SweepCosts(D("0.25"), D(20), 1, D("2.25"))
OPEN = [100.0, 101.0, 103.0, 102.0, 105.0, 104.0]
CLOSE = [100.5, 102.0, 102.5, 104.0, 104.5, 104.0]


def px(opens, closes):
    return Arrays(np.array(opens), np.maximum(opens, closes) + 1.0, np.minimum(opens, closes) - 1.0, np.array(closes))


# ---------------------------------------------------------------------------------------------------------------- the arithmetic, by hand
def test_the_fills_of_a_signal_are_priced_at_the_next_open_plus_a_tick_with_both_commissions():
    signals = np.array([[0, 1, 1, 0, 1, 1]])
    out = sweep.sweep_signals(px(OPEN, CLOSE), signals, COSTS, per_bar=True)
    # signal after bar 1 (on): buy at the open of bar 2, 103.00 + 0.25 = 103.25. Signal after bar 3 (off): sell at the open of bar 4, 105.00 - 0.25 = 104.75.
    # Closed trade: (104.75 - 103.25) * 20 = 30.00, less 2 commissions of 2.25 = 25.50. Signal after bar 4 (on): buy at the open of bar 5, 104.00 + 0.25 = 104.25.
    # The signal after the last bar has no next bar and is ignored. That lot is still open at the close 104.00: (104.00 - 104.25) * 20 = -5.00.
    assert out.realized[0] == pytest.approx(25.5) and out.trades[0] == 1
    assert out.mtm[0] == pytest.approx(20.5)                       # realized 25.50 plus the open lot -5.00, as the engine marks it (no commission on an open lot)
    # per bar (marked to market, with the 7.25 of the open lot already paid): 0, 0, -17.25, +30.00, +12.75, -7.25; they add up to 18.25
    assert out.pnl[:, 0] == pytest.approx([0, 0, -17.25, 30.0, 12.75, -7.25]) and out.pnl[:, 0].sum() == pytest.approx(18.25)


def test_a_flip_from_long_to_short_is_two_fills_each_with_its_costs():
    open_, close = [100.0, 101.0, 102.0, 103.0], [100.0, 101.0, 102.0, 103.0]
    out = sweep.sweep_signals(px(open_, close), np.array([[1, -1, 0, 0]]), COSTS)
    # buy at 101.25; at the open of bar 2 sell 2: 102.00 - 0.25 = 101.75 closes the long (101.75 - 101.25) * 20 = 10.00 and opens a short at 101.75;
    # at the open of bar 3 buy at 103.25 closes the short (101.75 - 103.25) * 20 = -30.00. Four fills of 2.25: 4 * 2.25 = 9.00 in total
    assert out.realized[0] == pytest.approx(10.0 - 30.0 - 9.0) and out.mtm[0] == pytest.approx(-29.0) and out.trades[0] == 2


def test_a_combination_that_never_trades_is_zero_and_a_short_position_is_priced_on_the_other_side():
    out = sweep.sweep_signals(px(OPEN, CLOSE), np.array([[0, 0, 0, 0, 0, 0], [0, -1, -1, -1, 0, 0]]), COSTS)
    assert out.realized[0] == 0.0 and out.mtm[0] == 0.0 and out.trades[0] == 0
    # short from the open of bar 2: sell at 103.00 - 0.25 = 102.75; the signal turns off after bar 4: cover at the open of bar 5, 104.00 + 0.25 = 104.25
    # (102.75 - 104.25) * 20 = -30.00, less 4.50 of commission = -34.50
    assert out.realized[1] == pytest.approx(-34.5) and out.mtm[1] == pytest.approx(-34.5)


def test_the_order_is_best_first_and_a_tie_keeps_the_order_of_the_grid():
    result = sweep.SweepResult(np.array([5.0, 9.0, 9.0, 1.0]), np.array([1.0, 2.0, 3.0, 4.0]), np.zeros(4, dtype=int))
    assert result.order("net_pnl").tolist() == [1, 2, 0, 3] and result.top(2, "net_pnl").tolist() == [1, 2]
    assert result.order().tolist() == [3, 2, 1, 0]                            # the default metric is the mark to market
    with pytest.raises(SpecError):
        result.scores("sharpe")
    with pytest.raises(BadInput):
        result.top(1_001)


def test_bad_signals_are_refused_with_a_stable_code():
    with pytest.raises(SpecError, match="bad_signal"):
        sweep.sweep_signals(px(OPEN, CLOSE), np.array([[0, 2, 0, 0, 0, 0]]), COSTS)
    with pytest.raises(SpecError, match="matrix of combinations by bars"):
        sweep.sweep_signals(px(OPEN, CLOSE), np.zeros((1, 5)), COSTS)
    with pytest.raises(SpecError, match="no combination"):
        sweep.sweep_signals(px(OPEN, CLOSE), np.zeros((0, 6)), COSTS)
    with pytest.raises(SpecError):
        sweep.arrays([])


def test_the_costs_come_from_the_same_fee_table_and_ticks_as_the_engine_run():
    costs = ss.costs_of(support.bars_of("T1"))
    assert (costs.commission_per_side, costs.slippage_ticks, costs.slippage_usd) == (D("2.25"), 1, 5.0)      # the fixture: 2.25 per side, one tick of 5 USD


def test_a_large_sweep_in_chunks_equals_the_same_signals_in_one_pass():
    bars = ss.chained_bars(300)
    grid = [{"fast": f, "slow": s} for f in range(2, 14) for s in range(20, 20 + 5 * 30, 5)]         # 12 * 30 = 360 combinations: more than one chunk
    assert len(grid) > sweep.CHUNK
    chunked = sweep.signal_sweep(bars, ss.builder, grid, ss.costs_of(bars), per_bar=True)
    arrays = sweep.arrays(bars)
    whole = sweep.sweep_signals(arrays, np.vstack([ss.builder(arrays, g) for g in grid]), ss.costs_of(bars), per_bar=True)
    assert np.array_equal(chunked.realized, whole.realized) and np.array_equal(chunked.mtm, whole.mtm) and np.array_equal(chunked.pnl, whole.pnl)
    assert chunked.pnl.shape == (300, 360)
    with pytest.raises(SpecError):
        sweep.signal_sweep(bars, ss.builder, [], ss.costs_of(bars))


def test_the_sweep_is_deterministic():
    bars = ss.chained_bars(300)
    grid = [{"fast": f, "slow": 60} for f in (5, 10, 20)]
    a, b = sweep.signal_sweep(bars, ss.builder, grid, ss.costs_of(bars)), sweep.signal_sweep(bars, ss.builder, grid, ss.costs_of(bars))
    assert a.realized.tobytes() == b.realized.tobytes() and a.mtm.tobytes() == b.mtm.tobytes()
    assert [b_.ts for b_ in ss.chained_bars(50, 3)] == [b_.ts for b_ in ss.chained_bars(50, 3)] and ss.chained_bars(50, 3) == ss.chained_bars(50, 3)
    assert ss.chained_bars(50, 3) != ss.chained_bars(50, 4)


# ---------------------------------------------------------------------------------------------------------------- rank agreement
def test_rank_correlation_by_hand():
    # ranks 1 2 3 4 against 1 3 2 4: the differences are 0, 1, 1, 0, so 1 - 6 * 2 / (4 * 15) = 0.8
    assert sweep.rank_correlation([1, 2, 3, 4], [1, 3, 2, 4]) == pytest.approx(0.8)
    # ties take the average rank: [1.5, 1.5, 3] against [1, 2, 3]: covariance 1.5, variances 1.5 and 2: 1.5 / sqrt(3)
    assert sweep.rank_correlation([1, 1, 2], [1, 2, 3]) == pytest.approx(1.5 / 3 ** 0.5)
    assert sweep.rank_correlation([1, 2, 3], [30, 20, 10]) == pytest.approx(-1.0)
    with pytest.raises(SpecError):
        sweep.rank_correlation([1, 1, 1], [1, 2, 3])
    with pytest.raises(SpecError):
        sweep.rank_correlation([1], [1])
    assert sweep.top_overlap([5, 4, 3, 2, 1], [5, 3, 4, 1, 2], 3) == 3 and sweep.top_overlap([5, 4, 3, 2, 1], [1, 2, 3, 4, 5], 2) == 0


@requires_engine
def test_the_cross_20_and_100_gives_the_operations_of_the_engine_and_a_ranking_of_20_combinations_with_rank_correlation_of_at_least_099_B_32():
    bars = ss.chained_bars(1500)
    costs = ss.costs_of(bars)
    # the cross 20 and 100 itself: the trades differ by at most one (the engine closes a position that is still open when the contract expires)
    one = sweep.signal_sweep(bars, ss.builder, [{"fast": 20, "slow": 100}], costs)
    engine_one = ss.engine_run(bars, 20, 100)
    assert abs(int(one.trades[0]) - len(engine_one.trades)) <= 1 and one.trades[0] >= 1
    assert one.mtm[0] == pytest.approx(float(engine_one.mtm_pnl_usd), abs=30)       # equal but for the exit tick of the final close, a few USD
    grid = [{"fast": f, "slow": s} for f in (5, 10, 20, 30) for s in (40, 60, 80, 100, 120)]
    swept = sweep.signal_sweep(bars, ss.builder, grid, costs)
    official = [float(ss.engine_run(bars, g["fast"], g["slow"]).mtm_pnl_usd) for g in grid]
    assert len(grid) == 20 and sweep.rank_correlation(swept.mtm, official) >= 0.99


@requires_engine
def test_200_combinations_of_the_cross_run_in_under_a_fifth_of_the_engine_time_and_the_top_10_agree_in_at_least_9_V_01():
    bars = ss.chained_bars(1000, seed=2)
    costs = ss.costs_of(bars)
    grid = [{"fast": f, "slow": s} for f in range(5, 55, 5) for s in range(60, 260, 10)]
    assert len(grid) == 200
    started = time.perf_counter()
    swept = sweep.signal_sweep(bars, ss.builder, grid, costs)
    fast_time = time.perf_counter() - started
    started = time.perf_counter()
    official = [float(ss.engine_run(bars, g["fast"], g["slow"]).mtm_pnl_usd) for g in grid]
    engine_time = time.perf_counter() - started
    assert fast_time < engine_time / 5
    assert sweep.top_overlap(swept.mtm, official, 10) >= 9



# ---------------------------------------------------------------------------------------------------------------- the sweep with stop and target (SPEC-051 R1 to R6)
from datetime import datetime, timedelta, timezone

from backtest.runner_support import Fixed, NQ, source_of, spec as run_spec
from hokma.backtest import runner
from hokma.backtest.fills import first_exit
from hokma.backtest.sweep import Unsupported, protective_sweep
from hokma.backtest.ticks import Bar
from hokma.factory.orders import OrderIntent, Size, SizeType, Ticks, buy, reduce_intent, sell
from hokma.factory.params import Param, ParamSchema

T0 = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)


def bar(i, o, h, low, c):
    return Bar(T0 + timedelta(minutes=i), D(str(o)), D(str(h)), D(str(low)), D(str(c)), D(100))


def _run_both(bars, build, **over):
    """The engine run and the fast sweep of the same strategy over the same bars: (the trades of the engine, the trades of the sweep, the engine output, the sweep)."""
    sp = run_spec(bars, **over)
    services = runner.Services(strategy=lambda params: build(), source=source_of({NQ: bars}))
    data = services.load(sp)
    output = runner.run_with(sp, services.driver(sp, data), bars)
    wish = runner.wish_orders(services.driver(sp, data))
    costs = sweep.sweep_costs(sp.costs, tick_size=data.sheet.tick_size, multiplier=data.sheet.multiplier, price=bars[0].open, asset_type=data.sheet.asset_type)
    swept = protective_sweep(bars, wish, costs, detail=True)
    return output.trades, swept.detail, output, swept


def _same_trades(bars, engine_trades, sweep_trades):
    """Every trade the same: bar of the entry, price of the entry, bar of the exit, price of the exit, why it left and the net profit within 0.01 USD (R6)."""
    at = {b.ts: k for k, b in enumerate(bars)}
    assert len(engine_trades) == len(sweep_trades), (len(engine_trades), len(sweep_trades))
    for e, w in zip(engine_trades, sweep_trades):
        assert (at[e.entry_at], w.entry_bar) == (w.entry_bar, w.entry_bar), (e, w)
        assert float(e.entry_price) == pytest.approx(w.entry_price, abs=1e-9) and at[e.exit_at] == w.exit_bar, (e, w)
        assert float(e.exit_price) == pytest.approx(w.exit_price, abs=1e-9), (e, w)
        assert float(e.pnl_usd) == pytest.approx(w.pnl_usd, abs=0.01), (e, w)
        assert {"stop": "stop", "target": "target", "gap": "stop", None: "exit"}[e.exit_tag if e.exit_tag in ("stop", "target") else None] == {"gap": "stop"}.get(w.reason, w.reason), (e, w)


class Bracket:
    """Buys one contract at the close of bar 1 with a stop of 4 points and a target of 6, and again every time it is flat on an even bar: a stop and a target on every entry."""
    SCHEMA = ParamSchema(())
    protective_orders = True

    def __init__(self, stop=16, target=24, every=4, short_on=None):
        self.stop, self.target, self.every, self.short_on = stop, target, every, short_on or ()

    def init(self, ctx):
        pass

    def on_bar(self, ctx):
        held = ctx.position is not None and ctx.position.qty != 0
        if not held and ctx.index % self.every == 1:
            make = sell if ctx.index in self.short_on else buy
            return [make(NQ, 1, sl=Ticks(self.stop), tp=Ticks(self.target), tag="b")]
        return []


# 0.25 ticks: stop 16 ticks is 4 points, target 24 ticks is 6 points. The entry fills at the open of bar 2 (100.00) plus a tick: 100.25; the levels are 96.00 and 106.00.
def test_r6_a_gap_that_crosses_the_stop_fills_at_the_open_and_not_at_the_stop():
    bars = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 101, 99.5, 100.5), bar(3, 93, 94, 92, 93), bar(4, 93, 94, 92, 93), bar(5, 93, 94, 92, 93)]
    e, w, *_ = _run_both(bars, lambda: Bracket(every=100))
    _same_trades(bars, e, w)
    assert w[0].reason == "gap" and w[0].exit_price == pytest.approx(92.75)                          # open 93.00 minus a tick, not 96.00


def test_r6_a_bar_that_touches_the_stop_and_the_target_gives_the_one_the_path_reaches_first():
    path_down = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 101, 99.5, 100.5), bar(3, 100.5, 107, 95, 100), bar(4, 100, 101, 99, 100), bar(5, 100, 101, 99, 100)]
    e, w, *_ = _run_both(path_down, lambda: Bracket(every=100))
    _same_trades(path_down, e, w)                                                                      # open 100.5: the high (6.5 away) is nearer than the low (5.5)? the low is, so the stop is first
    path_up = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 101, 99.5, 100.5), bar(3, 105.5, 107, 95, 100), bar(4, 100, 101, 99, 100), bar(5, 100, 101, 99, 100)]
    e, w, *_ = _run_both(path_up, lambda: Bracket(every=100))
    _same_trades(path_up, e, w)


def test_r6_a_target_that_is_only_touched_does_not_fill_and_a_target_that_is_crossed_does_at_its_price():
    touched = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 101, 99.5, 100.5), bar(3, 101, 106.0, 99, 101), bar(4, 101, 102, 100, 101), bar(5, 101, 102, 100, 101)]
    e, w, out_e, out_w = _run_both(touched, lambda: Bracket(every=100))
    _same_trades(touched, e, w)
    assert len(w) == 0 and out_w.trades[0] == 0                                                         # the high is exactly the target: no fill, the trade is still open
    crossed = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 101, 99.5, 100.5), bar(3, 101, 106.25, 99, 101), bar(4, 101, 102, 100, 101), bar(5, 101, 102, 100, 101)]
    e, w, *_ = _run_both(crossed, lambda: Bracket(every=100))
    _same_trades(crossed, e, w)
    assert w[0].reason == "target" and w[0].exit_price == pytest.approx(106.0)


def test_r6_a_short_has_the_mirror_rules():
    bars = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 100.5, 99, 99.5), bar(3, 99.5, 102.0, 93.0, 94), bar(4, 94, 95, 93, 94), bar(5, 94, 95, 93, 94)]
    e, w, *_ = _run_both(bars, lambda: Bracket(every=100, short_on=(1,)))
    _same_trades(bars, e, w)
    assert w[0].side == -1


class Flip:
    """Long, then short, then long: each signal closes the position and opens the other side in the same bar (a reversal), with a stop and a target."""
    SCHEMA = ParamSchema(())
    protective_orders = True

    def init(self, ctx):
        pass

    def on_bar(self, ctx):
        held = ctx.position
        if ctx.index == 1:
            return [buy(NQ, 1, sl=Ticks(40), tp=Ticks(80), tag="a")]
        if ctx.index in (4, 8) and held is not None and held.qty != 0:
            make = sell if held.qty > 0 else buy
            return [make(NQ, 2, sl=Ticks(40), tp=Ticks(80), tag="flip")]
        return []


def test_r6_a_reversal_closes_one_side_and_opens_the_other_at_the_same_open():
    bars = [bar(0, 100, 101, 99, 100)] + [bar(i, 100 + i * 0.25, 101 + i * 0.25, 99.5 + i * 0.25, 100 + i * 0.25) for i in range(1, 12)]
    e, w, *_ = _run_both(bars, lambda: Flip())
    _same_trades(bars, e, w)
    assert len(w) >= 2 and w[0].exit_bar == w[1].entry_bar == 4


def test_r6_on_a_long_series_the_trades_of_the_sweep_are_the_trades_of_the_engine():
    bars = ss.chained_bars(1500, seed=3)

    class Cross2(Bracket):
        def on_bar(self, ctx):
            held = ctx.position is not None and ctx.position.qty != 0
            price = float(ctx.series("close").last)
            if not held and ctx.index % 7 == 1:
                make = sell if int(price) % 2 else buy
                return [make(NQ, 1, sl=Ticks(60), tp=Ticks(90), tag="x")]
            if held and ctx.index % 11 == 0:
                return [reduce_intent(NQ, ctx.position.side, abs(ctx.position.qty), tag="leave")]
            return []
    e, w, out_e, out_w = _run_both(bars, lambda: Cross2())
    _same_trades(bars, e, w)
    assert len(w) >= 20 and out_w.realized[0] == pytest.approx(float(out_e.realized_pnl_usd), abs=0.01 * len(w))
    assert out_w.mtm[0] == pytest.approx(float(out_e.mtm_pnl_usd), abs=0.01 * (len(w) + 1))


def test_r4_what_the_sweep_does_not_simulate_says_why():
    bars = [bar(i, 100, 101, 99, 100) for i in range(8)]
    sp = run_spec(bars)

    def wish_of(strategy):
        services = runner.Services(strategy=lambda params: strategy, source=source_of({NQ: bars}))
        return runner.wish_orders(services.driver(sp, services.load(sp)))

    class Limit(Bracket):
        def on_bar(self, ctx):
            return [buy(NQ, 1, limit=D("99"), sl=Ticks(16), tp=Ticks(24))] if ctx.index == 1 else []

    class Partial(Bracket):
        def on_bar(self, ctx):
            if ctx.index == 1:
                return [buy(NQ, 2, sl=Ticks(16), tp=Ticks(24))]
            return [reduce_intent(NQ, "buy", 1)] if ctx.index == 4 else []

    class Moves(Bracket):
        def on_bar(self, ctx):
            if ctx.index == 1:
                return [buy(NQ, 1, sl=Ticks(16), tp=Ticks(24))]
            return [OrderIntent(NQ, "sell", Size(SizeType.CONTRACTS, 1), "stop", None, D("99"), reduce_only=True, tag="breakeven")] if ctx.index == 4 else []

    for strategy, reason in ((Limit(), "limit_entry"), (Partial(), "partial_exit"), (Moves(), "trailing_stop")):
        with pytest.raises(Unsupported) as err:
            wish_of(strategy)
        assert err.value.reason == reason


def test_the_float_rules_of_the_sweep_are_the_pure_rules_of_fills_on_thousands_of_bars():
    """R3: one interpretation of the rules of NinjaTrader 8. level_hit answers like fills.first_exit for every bar and every placement of the stop and the target."""
    rng = np.random.default_rng(5)
    checked = 0
    for _ in range(4000):
        o = round(float(rng.uniform(90, 110)) * 4) / 4
        hi, lo = o + round(float(rng.uniform(0, 8)) * 4) / 4, o - round(float(rng.uniform(0, 8)) * 4) / 4
        c = round(float(rng.uniform(lo, hi)) * 4) / 4
        b = bar(0, o, hi, lo, c)
        for position in ("long", "short"):
            sign = 1 if position == "long" else -1
            stop = o - sign * round(float(rng.uniform(0.25, 9)) * 4) / 4
            target = None if rng.random() < 0.2 else o + sign * round(float(rng.uniform(0.25, 12)) * 4) / 4
            want = first_exit(position, D(str(stop)), None if target is None else D(str(target)), b)
            got = sweep.level_hit(position == "long", stop, target, o, hi, lo, c)
            assert (None if want.kind is None else (want.kind, want.at_open)) == got, (position, stop, target, b)
            checked += 1
    assert checked == 8000


def test_r20_the_points_of_a_search_share_the_indicator_arrays_and_the_numbers_are_those_of_computing_each_one():
    """An indicator is a function of the bars and its arguments: a second driver with the same length reads the array of the first (read only, the same object), a different length computes
    its own, and the values are exactly those of the function called on its own."""
    from hokma.factory.indicator_library import ema
    from hokma.factory.strategies.ema_vwap_cross import EmaVwapCross

    rng = np.random.default_rng(7)
    closes = 100 + np.cumsum(rng.normal(0, 0.5, 300))
    bars = [bar(i, c, c + 0.5, c - 0.5, c) for i, c in enumerate(np.round(closes * 4) / 4)]
    sp = run_spec(bars)
    services = runner.Services(strategy=lambda params: EmaVwapCross(**params), source=source_of({NQ: bars}))
    data = services.load(sp)
    first = services.driver(sp, data, {"ema_length": 9})
    again = services.driver(sp, data, {"ema_length": 9})
    other = services.driver(sp, data, {"ema_length": 12})
    assert again._computed["ema"] is first._computed["ema"] and again._computed["atr"] is first._computed["atr"]
    assert other._computed["ema"] is not first._computed["ema"] and other._computed["atr"] is first._computed["atr"]
    assert not first._computed["ema"].flags.writeable
    np.testing.assert_array_equal(first._computed["ema"], ema(np.array([float(b.close) for b in bars]), 9))
    np.testing.assert_array_equal(other._computed["ema"], ema(np.array([float(b.close) for b in bars]), 12))


def test_r20_an_indicator_of_the_factory_does_not_hash_its_inputs_and_the_values_do_not_change():
    from hokma.factory.indicator_library import ema
    from hokma.quant import helpers

    values = np.arange(1.0, 200.0)
    with helpers.no_input_hash():
        assert helpers.hash_inputs(values.tolist()) == ""
    assert helpers.hash_inputs(values.tolist()) != ""
    assert helpers._HASH_OFF == 0
    assert np.isfinite(ema(values, 5)[-1])


def test_r35_the_fast_sweep_and_the_engine_skip_the_no_trade_days_of_the_desk_the_same_way(desks_db):
    """A desk with no_trade_days = fri: the entries decided on a Friday of New York do not exist, in the engine and in the fast sweep (the same guard at the close of the bar). With another day listed they do."""
    from exec_support import make_desk

    friday = datetime(2026, 1, 9, 15, 0, tzinfo=timezone.utc)                                 # 10:00 in New York
    flat, up = (D("100"), D("101"), D("99"), D("100")), (D("108"), D("109"), D("107"), D("108"))              # from bar 5 the price is over the target of the first entry: it closes
    bars = [Bar(friday + timedelta(minutes=i), *(flat if i < 5 else up), D(100)) for i in range(12)]
    desk = make_desk(desks_db, name="NQ desk", capital=1_000_000)
    desk_id = desk["id"] if isinstance(desk, dict) else desk.id

    def both(days):
        with desks_db.write() as u:
            u.broker.set_limits(desk_id, {"no_trade_days": days} if days else {})
        sp = run_spec(bars, desk_id=desk_id)
        services = runner.Services(strategy=lambda params: Bracket(every=4), source=source_of({NQ: bars}), db=desks_db)
        data = services.load(sp)
        output = runner.run_with(sp, services.driver(sp, data), bars)
        wish = runner.wish_orders(services.driver(sp, data))
        return len(output.trades), int(np.count_nonzero(wish.qty))

    on_friday = both(["fri"])
    assert on_friday[0] == 0 and on_friday[1] == 0                                             # nothing opens on a Friday, in either
    other_day = both(["mon", "tue"])
    assert other_day[1] > 0 and other_day[0] > 0                                               # a rule for other days leaves the entries
    no_rule = both([])
    assert (no_rule[0], no_rule[1]) == (other_day[0], other_day[1])
    assert runner.Services().desk_calendar(run_spec(bars)) is None                             # a spec with no desk has no calendar
