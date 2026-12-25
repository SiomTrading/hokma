"""Fast sweep of a strategy (SPEC-020, section 4.5: V-01 and B-32; SPEC-051 R1 to R6). Own numpy, no backtest library.

Two sweeps. `sweep_signals`: a strategy with no stop and no target gives the position it wants after each close (-1, 0, +1) and the sweep fills it for thousands of combinations in one pass.
`protective_sweep`: a strategy WITH a stop and a target (the ones of the creator) gives, bar by bar, the orders it decides (`WishOrders`, read by `runner.wish_orders`) and the sweep replays them
under the one fill model of Hokma, the one of NinjaTrader 8, whose pure rules are in `fills.py` (see `ProtectiveRun`). Neither one is a result: they order the points and the engine confirms them.

A signal strategy gives, for each bar, the position it wants after the close: -1, 0 or +1 contracts. The sweep fills it the way the
engine does under the Hokma rules (the order decided at the close of bar N fills at the OPEN of bar N+1 with the ticks against, the
commission on each side) and ranks thousands of combinations in one pass. It orders them and nothing else: only the best K go to the
engine (optimize.py) and the official result is always the engine's. Money here is float because it is a ranking, not a statement."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pandas as pd

from hokma.backtest import costs as backtest_costs
from hokma.backtest.spec import CostModel, SpecError
from hokma.backtest.ticks import Bar
from hokma.quant import limits

DEFAULT_TOP_K = 20
CHUNK = 256                                  # combinations built and simulated at a time: bounds the memory of a large grid
METRICS = ("mtm_pnl", "net_pnl")             # mtm_pnl marks the open position at the last close; net_pnl counts closed trades only


@dataclass(frozen=True)
class Arrays:
    """The prices of the bars as float arrays: what a signal builder reads."""
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray

    def __len__(self) -> int:
        return len(self.open)


@dataclass(frozen=True)
class SweepCosts:
    """What one contract pays on one side: the ticks against and the commission."""
    tick_size: Decimal
    multiplier: Decimal
    slippage_ticks: int
    commission_per_side: Decimal

    @property
    def slippage_usd(self) -> float:
        return float(self.slippage_ticks * self.tick_size * self.multiplier)


def sweep_costs(model: CostModel, *, tick_size: Decimal, multiplier: Decimal, price: Decimal, asset_type: str = "future") -> SweepCosts:
    """The costs of one contract from the same fee table and slippage ticks the engine run uses (one source: hokma.backtest.costs)."""
    fee = backtest_costs.fee_model(model, asset_type)
    commission = backtest_costs.commission_usd(fee, qty=Decimal(1), price=price, multiplier=multiplier)
    return SweepCosts(tick_size, multiplier, model.slippage_ticks, commission)


def arrays(bars: Sequence[Bar]) -> Arrays:
    if not bars:
        raise SpecError("bad_spec: no bars to sweep")
    columns = ([float(getattr(b, name)) for b in bars] for name in ("open", "high", "low", "close"))
    return Arrays(*(np.asarray(c, dtype=np.float64) for c in columns))


@dataclass(frozen=True, eq=False)
class SweepResult:
    """The sweep of N combinations, all net of costs. `mtm` marks the open position at the last close, like `mtm_pnl_usd` of the engine, and is
    the figure that ranks like the engine; `realized` counts closed trades only and leaves out a position that is still open."""
    realized: np.ndarray                     # (N,) USD
    mtm: np.ndarray                          # (N,) USD, the open position marked at the last close (as the engine does)
    trades: np.ndarray                       # (N,) closed trades
    pnl: np.ndarray | None = None            # (bars, N) USD per bar, marked to market and net of costs (only with per_bar)
    detail: tuple["SweepTrade", ...] | None = None   # protective_sweep with detail=True: the closed trades of its only combination (the test of fidelity reads them)

    def scores(self, metric: str = "mtm_pnl") -> np.ndarray:
        if metric not in METRICS:
            raise SpecError(f"bad_spec: the sweep ranks by one of {', '.join(METRICS)}, not {metric!r}")
        return self.mtm if metric == "mtm_pnl" else self.realized

    def order(self, metric: str = "mtm_pnl") -> np.ndarray:
        """Indices of the combinations, best first; a tie keeps the order of the grid, so the ranking is reproducible."""
        return np.argsort(-self.scores(metric), kind="stable")

    def top(self, k: int = DEFAULT_TOP_K, metric: str = "mtm_pnl") -> np.ndarray:
        limits.check_param("top_k", k)
        if k < 1:
            raise SpecError("bad_spec: top_k is at least 1")
        return self.order(metric)[:k]


def sweep_signals(prices: Arrays | Sequence[Bar], signals: np.ndarray, costs: SweepCosts, *, per_bar: bool = False) -> SweepResult:
    """Simulate every row of `signals` (combinations x bars, values -1, 0 or +1: the position wanted after the close of the bar).

    The position of a combination is held from the open of the next bar, filled one tick (or more) against; the last signal has no next
    bar and is ignored, as in the engine. A flip from short to long is two fills of one contract, each with its costs."""
    px = prices if isinstance(prices, Arrays) else arrays(prices)
    sig = np.asarray(signals)
    if sig.ndim != 2 or sig.shape[1] != len(px):
        raise SpecError(f"bad_spec: the signals are a matrix of combinations by bars ({len(px)} bars), got shape {sig.shape}")
    n, bars = sig.shape
    if n == 0:
        raise SpecError("bad_spec: no combination to sweep")
    if not np.isin(sig, (-1, 0, 1)).all():
        raise SpecError("bad_signal: a signal is -1, 0 or 1")
    mult, slip, fee = float(costs.multiplier), costs.slippage_usd, float(costs.commission_per_side)
    side_cost = slip + fee
    pos = np.zeros((n, bars))
    pos[:, 1:] = sig[:, :-1]
    prev = np.zeros_like(pos)
    prev[:, 1:] = pos[:, :-1]
    move = pos - prev                                          # contracts bought (+) or sold (-) at the open of each bar
    cash = -move * (px.open * mult) - np.abs(move) * side_cost
    equity = np.cumsum(cash, axis=1) + pos * (px.close * mult)
    mtm_all = equity[:, -1]
    held = pos[:, -1]
    changed = move != 0
    last_move = bars - 1 - np.argmax(changed[:, ::-1], axis=1)             # bar of the last fill (only read where a position is open)
    entry = px.open[last_move] + np.sign(held) * costs.slippage_ticks * float(costs.tick_size)
    unrealized = held * (px.close[-1] - entry) * mult
    mtm = mtm_all + np.abs(held) * fee                         # the engine does not charge the commission of a lot that is still open
    realized = mtm - np.where(held != 0, unrealized, 0.0)
    closes = (prev != 0) & (pos != prev)
    pnl = None
    if per_bar:
        pnl = np.diff(equity, axis=1, prepend=0.0).T
    return SweepResult(realized, mtm, closes.sum(axis=1), pnl)


Builder = Callable[[Arrays, Mapping[str, object]], np.ndarray]


def signal_sweep(bars: Sequence[Bar], builder: Builder, grid: Sequence[Mapping[str, object]], costs: SweepCosts, *, per_bar: bool = False) -> SweepResult:
    """The sweep of a signal strategy over a list of parameter combinations. `builder(arrays, params)` returns the signal vector of
    one combination; the strategy owns its indicators, the sweep only fills and counts."""
    px = arrays(bars)
    points = list(grid)
    if not points:
        raise SpecError("bad_spec: no combination to sweep")
    parts = [sweep_signals(px, np.vstack([np.asarray(builder(px, p)) for p in points[i:i + CHUNK]]), costs, per_bar=per_bar)
             for i in range(0, len(points), CHUNK)]
    return SweepResult(np.concatenate([p.realized for p in parts]), np.concatenate([p.mtm for p in parts]), np.concatenate([p.trades for p in parts]),
                       np.concatenate([p.pnl for p in parts], axis=1) if per_bar else None)


def rank_correlation(a: Sequence[float], b: Sequence[float]) -> float:
    """Spearman correlation of two scorings of the same combinations (ties get the average rank). It is the check that the sweep orders
    like the engine. A scoring with no spread has no ranking: that is a SpecError, never a number."""
    x, y = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if x.shape != y.shape or x.ndim != 1 or len(x) < 2:
        raise SpecError("bad_spec: two scorings of the same combinations, at least two")
    rx, ry = pd.Series(x).rank().to_numpy(), pd.Series(y).rank().to_numpy()
    if rx.std() == 0 or ry.std() == 0:
        raise SpecError("bad_spec: a scoring with all values equal has no ranking")
    return float(np.corrcoef(rx, ry)[0, 1])


def top_overlap(a: Sequence[float], b: Sequence[float], k: int) -> int:
    """How many of the best `k` combinations of scoring `a` are also in the best `k` of scoring `b` (ties keep the grid order)."""
    first = np.argsort(-np.asarray(a, dtype=float), kind="stable")[:k]
    second = np.argsort(-np.asarray(b, dtype=float), kind="stable")[:k]
    return len(set(first.tolist()) & set(second.tolist()))


# ---------------------------------------------------------------------------------------------------------------------------------------------------
# The sweep of a strategy with stop and target (SPEC-051 R1 to R6)
# ---------------------------------------------------------------------------------------------------------------------------------------------------
class Unsupported(SpecError):
    """The fast sweep cannot stand for the engine on this strategy. `reason` is one of `UNSUPPORTED`: the search goes on with the engine in every point."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"presweep_not_available: {reason}")
        self.reason = reason


UNSUPPORTED = ("trailing_stop", "limit_entry", "partial_exit", "multi_leg", "sharpe_objective")


@dataclass(frozen=True, eq=False)
class WishOrders:
    """What a strategy decided, bar by bar, for the sweep with stops: the orders decided at the close of each bar, sent at the open of the next one.
    `qty` is the signed quantity of the entry (the contracts of the sizer, negative for a short; 0: none), `close` says that the strategy closes what it holds, `stop` and `target` are the
    prices of the protective orders of that entry (NaN: none), measured from the price where the entry fills like the engine does (`fills.protective_levels`). A reversal is `close` and an entry
    in the same bar. `tick_size` is the one of the contract."""
    qty: np.ndarray
    close: np.ndarray
    stop: np.ndarray
    target: np.ndarray
    tick_size: float

    def __len__(self) -> int:
        return len(self.qty)


@dataclass(frozen=True)
class SweepTrade:
    """A closed trade of the sweep: the bar and the price of its entry and of its exit, why it left (`stop`, `target`, `exit`: the strategy closed it, `gap`: a stop that a gap crossed), the sign
    (+1 long), the contracts and the profit net of both commissions."""
    entry_bar: int
    entry_price: float
    exit_bar: int
    exit_price: float
    reason: str
    side: int
    qty: float
    pnl_usd: float


def level_hit(long: bool, stop: float, target: float | None, o: float, h: float, low: float, c: float) -> tuple[str, bool] | None:
    """Which protective order fills in a bar and whether the open decides it: (`stop` or `target`, at_open), or None. The rules of `fills.first_exit` in float, the same ones: a stop crossed by a gap
    fills at the open; a target that the open is already beyond fills at its price; otherwise the path of the bar (the extreme nearest to the open first, a tie to the high, then the other one, then
    the close) is walked leg by leg, a stop fills when the price touches it and a target only when the price CROSSES it. A test compares it with `fills.first_exit` on thousands of bars."""
    if long:
        if o <= stop:
            return "stop", True
        if target is not None and o > target:
            return "target", True
        if low > stop and (target is None or h <= target):
            return None                                                                      # the range of the bar touches neither level
    else:
        if o >= stop:
            return "stop", True
        if target is not None and o < target:
            return "target", True
        if h < stop and (target is None or low >= target):
            return None
    here = o
    for price in ((h, low, c) if h - o <= o - low else (low, h, c)):
        down = price < here
        if long:
            if down and price <= stop:
                return "stop", False
            if target is not None and not down and price > target:
                return "target", False
        else:
            if not down and price >= stop:
                return "stop", False
            if target is not None and down and price < target:
                return "target", False
        here = price
    return None


class ProtectiveRun:
    """One combination simulated bar by bar under the fill model of NinjaTrader 8, the one of `fills.py` (R2, R3): the orders decided at the close of bar N fill at the OPEN of N+1 with the ticks of
    slippage against the trader; the stop and the target are measured from the price where the entry fills (the levels come already measured in `WishOrders`, by `fills.protective_levels`, the one
    function of the engine); inside a bar the first level that the path reaches fills (`level_hit`); a stop pays the ticks against, from its level or from the open when a gap crossed it; a target fills
    at its own price. The commission is paid on each side. `runner.wish_orders` steps it one bar at a time between the decisions of the strategy (the strategy sees the position this run leaves),
    `protective_sweep` replays a whole `WishOrders`. `costs` is optional: without it only the position is followed."""

    def __init__(self, px: Arrays, costs: SweepCosts | None = None, detail: bool = False) -> None:
        self.px, self.costs, self.detail = px, costs, detail
        self.pos = 0.0                                   # signed contracts
        self.entry_price = 0.0
        self.entry_bar = 0
        self.stop: float | None = None
        self.target: float | None = None
        self.realized = 0.0
        self.trades = 0
        self.rows: list[SweepTrade] = []
        self._slip = 0.0 if costs is None else costs.slippage_ticks * float(costs.tick_size)
        self._mult = 1.0 if costs is None else float(costs.multiplier)
        self._fee = 0.0 if costs is None else float(costs.commission_per_side)

    @property
    def side(self) -> str | None:
        return None if self.pos == 0 else ("long" if self.pos > 0 else "short")

    def _leave(self, i: int, price: float, reason: str) -> None:
        sign = 1.0 if self.pos > 0 else -1.0
        qty = abs(self.pos)
        pnl = sign * (price - self.entry_price) * qty * self._mult - 2.0 * self._fee * qty
        self.realized += pnl
        self.trades += 1
        if self.detail:
            self.rows.append(SweepTrade(self.entry_bar, self.entry_price, i, price, reason, int(sign), qty, pnl))
        self.pos, self.stop, self.target = 0.0, None, None

    def bar(self, i: int, qty: float = 0.0, close: bool = False, stop: float = float("nan"), target: float = float("nan")) -> str | None:
        """Bar `i` opens with the orders that were decided at the close of bar i-1 (`close` and `qty` with their levels), then the protective orders work inside it. Returns the side held at its close."""
        px = self.px
        o = float(px.open[i])
        if close and self.pos != 0:
            self._leave(i, o - self._slip if self.pos > 0 else o + self._slip, "exit")
        if qty != 0:
            if self.pos != 0:
                raise SpecError("bad_wish: an entry while a position is open and not closed")
            self.pos = qty
            self.entry_price = o + self._slip if qty > 0 else o - self._slip
            self.entry_bar = i
            self.stop = None if stop != stop else stop
            self.target = None if target != target else target
        if self.pos != 0 and self.stop is not None:
            long = self.pos > 0
            hit = level_hit(long, self.stop, self.target, o, float(px.high[i]), float(px.low[i]), float(px.close[i]))
            if hit is not None:
                kind, at_open = hit
                if kind == "target":
                    self._leave(i, float(self.target), "target")                          # a limit fills at its own price, a gap included
                else:
                    base = o if at_open else self.stop
                    self._leave(i, base - self._slip if long else base + self._slip, "gap" if at_open else "stop")
        return self.side

    def result(self) -> SweepResult:
        last = float(self.px.close[-1])
        unrealized = 0.0
        if self.pos != 0:
            unrealized = (1.0 if self.pos > 0 else -1.0) * (last - self.entry_price) * abs(self.pos) * self._mult - self._fee * abs(self.pos)   # the engine curve has already paid the entry commission of the open lot
        mtm = self.realized + unrealized
        return SweepResult(np.array([self.realized]), np.array([mtm]), np.array([self.trades]), None, tuple(self.rows) if self.detail else None)


def protective_sweep(bars: Arrays | Sequence[Bar], wish: WishOrders, costs: SweepCosts, *, detail: bool = False) -> SweepResult:
    """The sweep of ONE combination of a strategy with stop and target: the orders of `wish` filled and protected under the one fill model (`ProtectiveRun`). The result has one row
    (`realized`: closed trades net of costs, `mtm`: the open position marked at the last close, `trades`). With `detail` it carries the closed trades too."""
    px = bars if isinstance(bars, Arrays) else arrays(bars)
    if len(wish) != len(px):
        raise SpecError(f"bad_spec: the orders are {len(wish)} bars and the prices are {len(px)}")
    run = ProtectiveRun(px, costs, detail)
    qty, close, stop, target = wish.qty, wish.close, wish.stop, wish.target
    run.bar(0)
    for i in range(1, len(px)):
        j = i - 1
        run.bar(i, float(qty[j]), bool(close[j]), float(stop[j]), float(target[j]))
    return run.result()
