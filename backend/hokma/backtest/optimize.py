"""Search of parameters (SPEC-020, section 4.5): grid, TPE with a seed and step by step refinement, with a fast pre-sweep in front.

Every point that is tried, the ones of the pre-sweep and the failed ones included, goes into the trial ledger (`trials.record`): the
deflated Sharpe of any result is computed with `ledger.count`, never with a number that the caller passes. A point that repeats is
answered from a cache and is not a new trial. The pre-sweep (sweep.py) only orders: the K best points are confirmed in the engine under
the fill rules and the official result is always the engine's. The objective is always maximized. Nothing here approves a strategy.

Two entry points. `optimize(spec, space, ...)` is the public one (`hokma.backtest.optimize`): it loads the strategy and the bars of the spec,
runs the points and saves the optimization. `search(...)` is the search itself over any scoring function (`evaluate`, `fast`), which the public
one and the tests start. The module and the function share one name, so the module is callable: `from hokma.backtest import optimize` gives
this module whichever way it is reached, and `optimize(spec, space, ...)` calls the function below. A point is recorded in the ledger by the
search and by nothing else: the engine runs of its points (`run_one`) record no trial."""
from __future__ import annotations

import dataclasses
import itertools
import json
import math
import contextvars
import multiprocessing
import operator
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
from typing import Any, Literal, Protocol

import pandas as pd

from hokma.backtest import _lib, gridpool
from hokma.i18n import both as _t
from hokma.backtest._lib import Decide
from hokma.backtest.engine import RunOutput
from hokma.backtest.results import ResultError
from hokma.backtest.spec import BacktestSpec, SpecError
from hokma.backtest.ticks import Bar
from hokma.db import Database
from hokma.quant import limits, metrics, validation
from hokma.quant.errors import BadInput
from hokma.quant.types import QuantResult

METHODS = ("grid", "tpe", "refine")
OBJECTIVES = ("net_pnl", "mtm_pnl", "sharpe")
MANY_TRIALS = 300                              # B-28: above this many configurations the warning `many_trials` is raised
DEFAULT_TOP_K = 20
TPE_BATCH = 8                                  # SPEC-051 R11: the TPE asks this many points before it is told any answer. Fixed, never the number of cores: the same seed gives the same points on any machine
REFINE_STEPS = 50
COARSE_LIMIT = 400                             # SPEC-051 R14: a grid with more valid points than this is searched in two stages
FINE_SEEDS = 5                                 # the best points of the coarse stage that the fine stage opens up
MIN_RANK_CORRELATION = 0.5                     # SPEC-051 R8: under this the fast sweep and the engine disagree on the order of the best points
MAX_AXES = 16
MAX_OBJECTIVE_NAME = 40
UNLEARNABLE = -1e12                            # what the sampler is told about a point that is invalid or failed: far below any objective
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_OPS = {"lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge, "ne": operator.ne, "eq": operator.eq}


class TrialFailure(ValueError):
    """One point cannot be run (its strategy does not build or decides badly): a failed trial with this message, never a crash of the search."""

    code = "trial_failed"


class SearchError(ValueError):
    """The search cannot run as asked. `code` is stable: bad_search, bad_space, budget_too_small, ledger_missing, sr_std_needed, bad_run."""

    code = "bad_search"


class BadSpace(SearchError):
    code = "bad_space"


class BudgetTooSmall(SearchError):
    code = "budget_too_small"


class SearchCancelled(SearchError):
    """The owner stopped the search. What it had run stays in the ledger."""

    code = "cancelled"


# How far each search has gone and whether the owner asked to stop it. Indexed by the id of the run (the token that the panel gives its press of Run; a search without one gets its own), so two
# searches of the same strategy do not step on each other's progress; the screen asks by strategy and gets the most recent one (task 3435, bug 1310).
_LIVE: dict[str, dict[str, Any]] = {}
_LIVE_LOCK = threading.Lock()
_RUN_KEY: contextvars.ContextVar[str | None] = contextvars.ContextVar("hokma_search_run", default=None)


def _live_of(strategy_id: str) -> dict[str, Any] | None:
    """The open search of this call (its run id), else the most recent one of the strategy. The caller holds the lock."""
    key = _RUN_KEY.get()
    if key is not None and key in _LIVE:
        return _LIVE[key]
    mine = [v for v in _LIVE.values() if v["strategy"] == strategy_id]
    return max(mine, key=lambda v: v["started"]) if mine else None


def open_search(strategy_id: str, run_id: str) -> None:
    """Show a search as open from the moment its request arrives (the bars take minutes to load, and a screen that is opened then must find it); `search` goes on with the same entry."""
    with _LIVE_LOCK:
        _LIVE.setdefault(run_id, {"id": run_id, "strategy": strategy_id, "done": 0, "total": 0, "started": time.monotonic(), "cancel": False})


def close_search(run_id: str) -> None:
    with _LIVE_LOCK:
        _LIVE.pop(run_id, None)


def progress_of(strategy_id: str, run_id: str | None = None) -> dict[str, Any] | None:
    """How far the open search of a strategy (or the one of this run id) is: points done, points in all, the seconds it has been running and its run id; None when there is none."""
    with _LIVE_LOCK:
        if run_id is not None:
            live = _LIVE.get(run_id)
            live = live if live is not None and live["strategy"] == strategy_id else None
        else:
            mine = [v for v in _LIVE.values() if v["strategy"] == strategy_id]
            live = max(mine, key=lambda v: v["started"]) if mine else None
        if live is None:
            return None
        return {"run_id": live["id"], "done": live["done"], "total": live["total"], "seconds": round(time.monotonic() - live["started"], 1), "cancelling": live["cancel"]}


def cancel_search(strategy_id: str, run_id: str | None = None) -> bool:
    """Ask the open search of a run id, or every open search of the strategy, to stop before its next point. False when there is none."""
    with _LIVE_LOCK:
        found = [v for k, v in _LIVE.items() if v["strategy"] == strategy_id and (run_id is None or k == run_id)]
        for live in found:
            live["cancel"] = True
        return bool(found)


def _extend_total(strategy_id: str, more: int) -> None:
    with _LIVE_LOCK:
        live = _live_of(strategy_id)
        if live is not None:
            live["total"] += more


def _checkpoint(strategy_id: str, *, advance: bool = False) -> None:
    with _LIVE_LOCK:
        live = _live_of(strategy_id)
        if live is None:
            return
        if advance:
            live["done"] += 1
            done, total = live["done"], live["total"]
            if total and (done == total or done % max(1, total // 10) == 0):
                from hokma.backtest import runlog

                minutes = (time.monotonic() - live["started"]) / 60
                runlog.add(*_t("backtest.log.grid_progress", done=done, total=total, minutes=f"{minutes:.1f}"))
        elif live["cancel"]:
            raise SearchCancelled("cancelled: the owner stopped the search")


class LedgerMissing(SearchError):
    code = "ledger_missing"


RECOVERABLE = (SpecError, ResultError, BadInput, ArithmeticError, TrialFailure)   # a run that fails with one of these is a failed trial, not a crash


# --------------------------------------------------------------------------------------------------------------
# The space
# --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Axis:
    """One parameter of the search: a lattice `low`, `low + step`, ... up to `high` (int or float) or a list of choices."""
    name: str
    kind: Literal["int", "float", "choice"] = "int"
    low: float | None = None
    high: float | None = None
    step: float | None = None
    choices: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise BadSpace(f"parameter name {self.name!r} must be lower case letters, digits and underscores")
        if self.kind == "choice":
            if not self.choices or len(set(self.choices)) != len(self.choices) or any(isinstance(c, (list, dict, set, tuple)) for c in self.choices):
                raise BadSpace(f"parameter {self.name}: a choice needs a list of different plain values")
            if any(v is not None for v in (self.low, self.high, self.step)):
                raise BadSpace(f"parameter {self.name}: a choice has no range")
            return
        if self.kind not in ("int", "float") or self.low is None or self.high is None:
            raise BadSpace(f"parameter {self.name}: a range needs kind int or float, low and high")
        if self.kind == "int":
            try:
                low, high, step = (limits.as_int(self.name, v) for v in (self.low, self.high, 1 if self.step is None else self.step))
            except BadInput as exc:
                raise BadSpace(f"parameter {self.name}: {exc}") from None
        else:
            if self.step is None:
                raise BadSpace(f"parameter {self.name}: a float range needs a step")
            low, high, step = float(self.low), float(self.high), float(self.step)
            if not all(math.isfinite(v) for v in (low, high, step)):
                raise BadSpace(f"parameter {self.name}: the range must be finite")
        if step <= 0 or low > high:
            raise BadSpace(f"parameter {self.name}: low must not be above high and the step is above zero")
        object.__setattr__(self, "low", low)
        object.__setattr__(self, "high", high)
        object.__setattr__(self, "step", step)

    @cached_property
    def values(self) -> tuple[Any, ...]:
        if self.kind == "choice":
            return tuple(self.choices)
        count = int(math.floor((self.high - self.low) / self.step + 1e-9)) + 1
        if self.kind == "int":
            return tuple(int(self.low) + i * int(self.step) for i in range(count))
        return tuple(round(self.low + i * self.step, 10) for i in range(count))

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "low": self.low, "high": self.high, "step": self.step, "choices": list(self.choices)}


@dataclass(frozen=True)
class Constraint:
    """A rule between two parameters, or a parameter and a number, checked before a point runs: `Constraint("fast", "lt", "slow")`.
    Rules are data, never code that an agent writes."""
    left: str
    op: Literal["lt", "le", "gt", "ge", "ne", "eq"]
    right: str | float | int

    def __post_init__(self) -> None:
        if self.op not in _OPS:
            raise BadSpace(f"constraint operator {self.op!r} is not one of {', '.join(_OPS)}")
        if isinstance(self.right, bool) or not isinstance(self.right, (str, int, float)):
            raise BadSpace("a constraint compares with a parameter name or a number")

    def holds(self, params: Mapping[str, Any]) -> bool:
        other = params[self.right] if isinstance(self.right, str) else self.right
        return bool(_OPS[self.op](params[self.left], other))

    def to_dict(self) -> dict[str, Any]:
        return {"left": self.left, "op": self.op, "right": self.right}


@dataclass(frozen=True)
class ParamSpace:
    axes: tuple[Axis, ...]
    constraints: tuple[Constraint, ...] = ()

    def __post_init__(self) -> None:
        names = [a.name for a in self.axes]
        if not names:
            raise BadSpace("the space is empty: it needs at least one parameter")
        if len(set(names)) != len(names) or len(names) > MAX_AXES:
            raise BadSpace(f"a parameter appears twice or there are more than {MAX_AXES}")
        if {"sizer", "sizer_n"} & set(names):
            raise BadSpace("bad_grid: the contracts are fixed for a whole optimization")           # SPEC-050 R22: the contracts are chosen when the strategy is turned on, never searched
        for c in self.constraints:
            if c.left not in names or (isinstance(c.right, str) and c.right not in names):
                raise BadSpace(f"constraint {c.left} {c.op} {c.right}: it names a parameter that is not in the space")

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(a.name for a in self.axes)

    @property
    def size(self) -> int:
        """The points of the lattice, before the constraints."""
        total = 1
        for a in self.axes:
            total *= len(a.values)
        return total

    def valid(self, params: Mapping[str, Any]) -> bool:
        return all(c.holds(params) for c in self.constraints)

    def combinations(self) -> list[dict[str, Any]]:
        """Every valid point in a fixed order (the first parameter changes slowest). The constraints cut the invalid ones here, before any run."""
        points = [dict(zip(self.names, combo)) for combo in itertools.product(*(a.values for a in self.axes))]
        points = [p for p in points if self.valid(p)]
        if not points:
            raise BadSpace("the constraints leave no valid combination")
        return points

    def key(self, params: Mapping[str, Any]) -> tuple[Any, ...]:
        return tuple(params[a.name] for a in self.axes)

    def to_dict(self) -> dict[str, Any]:
        return {"axes": [a.to_dict() for a in self.axes], "constraints": [c.to_dict() for c in self.constraints]}

    @staticmethod
    def from_dict(data: Mapping[str, Any]) -> "ParamSpace":
        return ParamSpace(tuple(Axis(a["name"], a["kind"], a["low"], a["high"], a["step"], tuple(a["choices"])) for a in data["axes"]),
                          tuple(Constraint(c["left"], c["op"], c["right"]) for c in data["constraints"]))


def trial_warning(n_configurations: int) -> tuple[str, ...]:
    """B-28: `many_trials` when a search tries more than 300 configurations. The warning does not stop anything: the brake is the deflated
    Sharpe, which uses the number of trials of the ledger."""
    n = limits.as_int("n_configurations", n_configurations)
    return (f"many_trials:{n}",) if n > MANY_TRIALS else ()


BYTES_PER_BAR_LOADING = 170                    # measured (bug 1347): the peak of one process while it reads and folds the minutes of the data store, per bar
BYTES_PER_BAR_KEPT = 64                        # six columns of numbers of the bars that stay in memory, with their time
MEMORY_FLOOR_MB = 2048                         # the warning level when the free memory of the machine cannot be read


def memory_estimate_mb(n_bars: int, processes: int) -> int:
    """The peak memory of a search in MB: the parent and each process of the pool hold their own copy of the bars (a spawned process builds its own), and they all load at the start."""
    n = max(0, int(n_bars))
    holders = processes + 1 if processes > 1 else 1
    return int(holders * n * BYTES_PER_BAR_LOADING / 1_000_000)


def _memory_limit_mb() -> int:
    try:
        with open("/proc/meminfo", encoding="ascii") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 2048          # half of what is free, kB to MB
    except (OSError, ValueError, IndexError):
        pass
    return MEMORY_FLOOR_MB


def memory_warning(n_bars: int, processes: int) -> tuple[str, ...]:
    """`memory_estimate:<MB>` when the search could take more than half of the free memory of the machine (or 2 GB if that is unknown). It does not stop anything: it tells the user
    before a wide range to use fewer processes (HOKMA_GRID_WORKERS) or a shorter range."""
    mb = memory_estimate_mb(n_bars, processes)
    return (f"memory_estimate:{mb}",) if mb > _memory_limit_mb() else ()


def edge_of_space(space: ParamSpace, params: Mapping[str, Any]) -> tuple[str, ...]:
    """The parameters whose value sits on the border of their range: an optimum there says the range was too short, not that it was found.
    Only ranges of three values or more are judged (two values are always borders)."""
    return tuple(a.name for a in space.axes if a.kind != "choice" and len(a.values) >= 3 and params[a.name] in (a.values[0], a.values[-1]))


# --------------------------------------------------------------------------------------------------------------
# Trials and the ledger
# --------------------------------------------------------------------------------------------------------------
class Ledger(Protocol):
    """`hokma.backtest.trials` has this shape (spec 4.6); a test passes a fake."""

    def record(self, strategy_id: str, hypothesis_id: str, run_id: int | None, params: Mapping[str, Any], status: str, objective: float | None, *,
               error: str | None = None) -> int: ...

    def count(self, strategy_id: str, *, hypothesis_id: str | None = None) -> int: ...


def resolve_ledger(ledger: Ledger | None) -> Ledger:
    """The ledger that was passed, or the trial ledger of the service (`hokma.backtest.trials`)."""
    if ledger is not None:
        return ledger
    try:
        from hokma.backtest import trials
    except ImportError as exc:
        raise LedgerMissing("ledger_missing: the trial ledger (hokma.backtest.trials) is not available, so no search can be counted") from exc
    return trials


@dataclass(frozen=True)
class Evaluation:
    objective: float | None
    run_id: int | None = None          # the saved run of the point when the evaluation went through `runner.run`: that run is already one trial of the ledger


@dataclass(frozen=True)
class Trial:
    params: Mapping[str, Any]
    status: Literal["done", "failed"]
    objective: float | None
    run_id: int | None = None
    source: Literal["fast", "engine"] = "engine"
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"params": dict(self.params), "status": self.status, "objective": self.objective, "run_id": self.run_id, "source": self.source,
                "error": self.error}


Score = Callable[[Mapping[str, Any]], "Evaluation | float | None"]


def failure_reasons(trials: Sequence[Trial]) -> list[tuple[str, int]]:
    """The reasons of the failed trials with how many times each happened, the most frequent first (a tie keeps the order of the search)."""
    counts: dict[str, int] = {}
    for trial in trials:
        if trial.status == "failed":
            counts[trial.error or "unknown"] = counts.get(trial.error or "unknown", 0) + 1
    return sorted(counts.items(), key=lambda item: -item[1])


def _evaluate_point(score: Score, point: Mapping[str, Any]) -> tuple[float | None, int | None, str | None]:
    """One point scored: (objective, run id, error). A run that fails with a recoverable error is a failed trial."""
    run_id: int | None = None
    value: float | None = None
    error: str | None = None
    try:
        out = score(dict(point))
        ev = out if isinstance(out, Evaluation) else Evaluation(out)
        run_id = ev.run_id
        if ev.objective is None or not math.isfinite(float(ev.objective)):
            error = "no_objective"
        else:
            value = float(ev.objective)
    except RECOVERABLE as exc:
        error = f"{type(exc).__name__}: {exc}"[:300]
    return value, run_id, error


def grid_workers(n_bars: int | None = None) -> int:
    """How many points run at once: `HOKMA_GRID_WORKERS` when it is set, else every core but one that the memory allows (SPEC-051 R9: no fixed top). With `n_bars` the processes are the most that
    keep `memory_estimate_mb` under the memory that the machine has free (`_memory_limit_mb`), at least 1; without it only the cores count. 1 where processes cannot be started at all."""
    if gridpool.start_method() is None:
        return 1
    raw = os.environ.get("HOKMA_GRID_WORKERS", "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    cores = max(1, (os.cpu_count() or 2) - 1)
    if n_bars is None:
        return cores
    room = _memory_limit_mb()
    while cores > 1 and memory_estimate_mb(n_bars, cores) > room:
        cores -= 1
    return cores


@dataclass(frozen=True)
class TwoStage:
    """The plan of a grid of more than `COARSE_LIMIT` points (SPEC-051 R14): the coarse points of stage 1, the step `step` of the sampling, the most that stage 2 can add and the points of the whole grid."""
    step: int
    coarse: tuple[dict[str, Any], ...]
    max_fine: int
    total: int

    @property
    def needed(self) -> int:
        return len(self.coarse) + self.max_fine


def _axis_index(space: ParamSpace) -> dict[str, dict[Any, int]]:
    return {a.name: {v: i for i, v in enumerate(a.values)} for a in space.axes}


def two_stage_plan(space: ParamSpace, points: Sequence[dict[str, Any]]) -> TwoStage | None:
    """None when the grid has `COARSE_LIMIT` valid points or fewer (it runs whole, as always). Otherwise stage 1: every numeric axis sampled each `s` values, the first and the last always in, `s` the least
    whole number that leaves the valid points at `COARSE_LIMIT` or fewer; the axes of choices go whole. A grid with no numeric axis has nothing to sample and runs whole."""
    if len(points) <= COARSE_LIMIT:
        return None
    numeric = [a for a in space.axes if a.kind != "choice" and len(a.values) > 1]
    if not numeric:
        return None
    index = _axis_index(space)
    longest = max(len(a.values) for a in numeric)
    for step in range(1, longest + 1):
        keep = {a.name: set(range(0, len(a.values), step)) | {len(a.values) - 1} for a in numeric}
        coarse = tuple(p for p in points if all(index[name][p[name]] in kept for name, kept in keep.items()))
        if len(coarse) <= COARSE_LIMIT or step == longest:
            break
    box = 1
    for a in numeric:
        box *= min(len(a.values), 2 * step + 1)
    return TwoStage(step, coarse, max(0, min(len(points) - len(coarse), FINE_SEEDS * box)), len(points))


def fine_points(space: ParamSpace, points: Sequence[dict[str, Any]], seeds: Sequence[Mapping[str, Any]], step: int, done: set[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """Stage 2 (SPEC-051 R14): around each seed, every point whose numeric values are within `step` positions of the seed's on the original grid and whose choices are the seed's. In the order of the seeds
    (the best first), then of the grid; a point already tried, or found by an earlier seed, is not repeated."""
    index = _axis_index(space)
    seen, out = set(done), []
    for seed in seeds:
        for p in points:
            key = space.key(p)
            if key in seen:
                continue
            if all(p[a.name] == seed[a.name] if a.kind == "choice" else abs(index[a.name][p[a.name]] - index[a.name][seed[a.name]]) <= step for a in space.axes):
                seen.add(key)
                out.append(p)
    return out


class _Book:
    """The trials of one stage of a search: each new point is scored once, recorded in the ledger, and a repeat is answered from the cache."""

    def __init__(self, ledger: Ledger, space: ParamSpace, strategy_id: str, hypothesis_id: str, source: Literal["fast", "engine"]) -> None:
        self.ledger, self.space, self.strategy_id, self.hypothesis_id, self.source = ledger, space, strategy_id, hypothesis_id, source
        self.trials: list[Trial] = []
        self.cache: dict[tuple[Any, ...], Trial] = {}
        self.hits = 0

    def known(self, params: Mapping[str, Any]) -> Trial | None:
        return self.cache.get(self.space.key(params))

    def run(self, params: Mapping[str, Any], score: Score) -> Trial:
        key = self.space.key(params)
        if key in self.cache:
            self.hits += 1
            return self.cache[key]
        point = {name: params[name] for name in self.space.names}
        _checkpoint(self.strategy_id)
        return self._record(point, key, *_evaluate_point(score, point))

    def run_many(self, points: Sequence[Mapping[str, Any]], score: Score, workers: int, recipe: gridpool.Recipe | None = None) -> None:
        """Every point of a grid, `workers` at a time in processes of their own (a point is one engine run: ten years of minutes take minutes, a grid takes hours one by one).
        The answers are recorded in the order of the points, so the ledger and the result are the same as running them one by one; a stop asked by the owner ends the pool.
        The way to start them is the one of the platform, `gridpool.start_method()` (fork where it exists, spawn on Windows, `HOKMA_GRID_START` forces one): never a fork that is assumed.
        Where there is fork the children inherit `score`; where there is not (Windows) they build it from `recipe` (gridpool.py). Without a way to start processes, or when the pool
        fails, the points that are left run here, one by one, and the log says so."""
        from hokma.backtest import runlog

        todo = [p for p in points if self.space.key(p) not in self.cache]
        method = gridpool.start_method()
        if workers > 1 and len(todo) > 1 and not gridpool.usable(method, recipe):
            runlog.add(*(_t("backtest.log.grid_no_processes") if method is None else _t("backtest.log.grid_no_recipe")), level="warn")
            workers = 1
        if workers <= 1 or len(todo) <= 1:
            for p in todo:
                self.run(p, score)
            return
        assert method is not None                       # `usable` was true above (or workers is 1 and we returned): the way of this platform, never a forced fork
        names = self.space.names
        done = 0
        stream = gridpool.answers([{n: p[n] for n in names} for p in todo], score=score, recipe=recipe, workers=workers, method=method,
                                  check=lambda: _checkpoint(self.strategy_id))
        try:
            for p, answer in zip(todo, stream):
                if answer[0] == "crash":
                    raise RuntimeError(answer[1])
                point = {n: p[n] for n in names}
                self._record(point, self.space.key(point), *answer[1:])
                done += 1
        except gridpool.PoolFailed as exc:
            runlog.add(f"Los procesos de la grilla fallaron ({exc}): las {len(todo) - done} combinaciones que faltan corren en un solo proceso.",
                       f"The grid processes failed ({exc}): the {len(todo) - done} combinations that are left run in a single process.", level="warn")
        finally:
            stream.close()
        for p in todo[done:]:
            self.run(p, score)

    def run_batch(self, points: Sequence[Mapping[str, Any]], score: Score, workers: int, recipe: gridpool.Recipe | None = None, *,
                  fast: Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None = None) -> list[Trial]:
        """A batch of points scored together (SPEC-051 R11, R12): the new ones run at once through `run_many` (or in ONE call of `fast` when this book is the fast stage, with no processes), and
        the trials come back in the order of `points`, a repeat answered from the cache. The ledger gets each new point once, in the order of the batch, so the result does not depend on the processes."""
        new: list[Mapping[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for p in points:
            key = self.space.key(p)
            if key not in self.cache and key not in seen:
                seen.add(key)
                new.append(p)
        if new and fast is not None:
            scores = dict(zip((self.space.key(p) for p in new), fast(new)))
            self.run_many(new, lambda p: scores[self.space.key(p)], 1, None)
        elif new:
            self.run_many(new, score, workers, recipe)
        out: list[Trial] = []
        for p in points:
            key = self.space.key(p)
            if key in seen:
                seen.discard(key)                           # the first time a new point shows up is its run; any later one is a repeat
            else:
                self.hits += 1
            out.append(self.cache[key])
        return out

    def _record(self, point: dict[str, Any], key: tuple[Any, ...], value: float | None, run_id: int | None, error: str | None) -> Trial:
        trial = Trial(point, "failed" if error else "done", value, run_id, self.source, error)
        if run_id is None:                                  # an evaluation that names its run came through `runner.run`, which already recorded this trial
            self.ledger.record(self.strategy_id, self.hypothesis_id, run_id, point, trial.status, value, error=error)
        self.trials.append(trial)
        self.cache[key] = trial
        from hokma.backtest import runlog

        runlog.add(_t("backtest.log.point_error", point=point, error=error)[0] if error else _t("backtest.log.point_result", point=point, value=value)[0], None, level="error" if error else "info", ui=False)
        _checkpoint(self.strategy_id, advance=True)
        return trial

    def best(self) -> Trial | None:
        done = [t for t in self.trials if t.objective is not None]
        return max(done, key=lambda t: t.objective) if done else None      # max keeps the first of equal values


@dataclass(frozen=True)
class OptimizationResult:
    strategy_id: str
    hypothesis_id: str
    method: str
    objective: str
    space: ParamSpace
    trials: tuple[Trial, ...]
    best: Trial | None                    # the best trial CONFIRMED in the engine (or the best of an engine search): the official result
    n_trials: int                         # the count of the ledger after the search: the one the deflated Sharpe uses
    cache_hits: int
    edge_of_space: tuple[str, ...]
    warnings: tuple[str, ...]
    presweep: bool
    seed: int
    run_id: int | None = None             # the row of backtest_runs that `save` wrote (None until it is saved)

    def to_dict(self) -> dict[str, Any]:
        best = None if self.best is None else self.trials.index(self.best)
        return {"strategy_id": self.strategy_id, "hypothesis_id": self.hypothesis_id, "method": self.method, "objective": self.objective,
                "space": self.space.to_dict(), "trials": [t.to_dict() for t in self.trials], "best": best, "n_trials": self.n_trials,
                "cache_hits": self.cache_hits, "edge_of_space": list(self.edge_of_space), "warnings": list(self.warnings), "presweep": self.presweep,
                "seed": self.seed}

    @staticmethod
    def from_dict(data: Mapping[str, Any]) -> "OptimizationResult":
        trials = tuple(Trial(t["params"], t["status"], t["objective"], t["run_id"], t["source"], t["error"]) for t in data["trials"])
        return OptimizationResult(data["strategy_id"], data["hypothesis_id"], data["method"], data["objective"], ParamSpace.from_dict(data["space"]), trials,
                                  None if data["best"] is None else trials[data["best"]], data["n_trials"], data["cache_hits"], tuple(data["edge_of_space"]),
                                  tuple(data["warnings"]), data["presweep"], data["seed"])


# --------------------------------------------------------------------------------------------------------------
# The three searches
# --------------------------------------------------------------------------------------------------------------
def _tpe(space: ParamSpace, book: _Book, score: Score, n_trials: int, seed: int, workers: int = 1, recipe: gridpool.Recipe | None = None, *,
         fast: Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None = None) -> int:
    """TPE with a seed: `n_trials` proposals, asked in batches of `TPE_BATCH` and run together (SPEC-051 R11: in processes, or in one call of the fast sweep). A repeated point is a cache hit that
    still counts as a proposal. The sampler is told the answers of a batch in the order it asked them, so the points are the same with one process and with many. Returns the points that the
    constraints rejected before running (the sampler is told they are bad so it learns to avoid them)."""
    axes = [_lib.SearchAxis(a.name, a.kind, a.low, a.values[-1] if a.kind != "choice" else None, a.step, a.choices) for a in space.axes]   # the last value of a lattice may be below high
    search = _lib.TpeSearch(axes, seed)
    proposals = attempts = rejected = 0
    while proposals < n_trials and attempts < 20 * n_trials:
        asked = search.ask_batch(min(TPE_BATCH, n_trials - proposals))
        attempts += len(asked)
        valid = [p for p in asked if space.valid(p)]
        rejected += len(asked) - len(valid)
        trials = iter(book.run_batch(valid, score, workers, recipe, fast=fast))
        proposals += len(valid)
        search.tell_batch([_value_of(next(trials)) if space.valid(p) else UNLEARNABLE for p in asked])
    return rejected


def _value_of(trial: Trial) -> float:
    return UNLEARNABLE if trial.objective is None else trial.objective


def _refine(space: ParamSpace, book: _Book, score: Score, n_trials: int, steps: int, workers: int = 1, recipe: gridpool.Recipe | None = None, *,
            fast: Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None = None) -> None:
    """A coarse grid, then moves around the best point: each step tries the neighbours one stride away along each axis, moves to the best one
    if it improves and halves the stride when none does. It stops at stride one with no improvement, at `steps` or at `n_trials` points."""
    limits.check_param("refine_steps", steps)
    axes = space.axes
    sizes = [len(a.values) for a in axes]
    numeric = [i for i, a in enumerate(axes) if a.kind != "choice"]
    choice_points = math.prod(sizes[i] for i, a in enumerate(axes) if a.kind == "choice")
    per = 5
    while per > 1 and per ** len(numeric) * choice_points > max(1, n_trials // 3):
        per -= 1
    marks: list[list[int]] = []
    for i, a in enumerate(axes):
        if a.kind == "choice":
            marks.append(list(range(sizes[i])))
        elif per == 1:
            marks.append([sizes[i] // 2])
        else:
            marks.append(sorted({int(round(k * (sizes[i] - 1) / (per - 1))) for k in range(per)}))
    at: dict[tuple[Any, ...], tuple[int, ...]] = {}

    def point(idx: Sequence[int]) -> dict[str, Any]:
        return {a.name: a.values[idx[i]] for i, a in enumerate(axes)}

    def evaluate_all(indexes: Sequence[tuple[int, ...]]) -> list[Trial | None]:
        """The trials of these points, in this order, run together (SPEC-051 R12). A point that is not valid, or that the budget leaves out, is None; the budget leaves points out in the
        order of the list, as one by one would have done."""
        chosen: list[tuple[int, ...]] = []
        seen: set[tuple[Any, ...]] = set()
        room = n_trials - len(book.trials)
        for idx in indexes:
            p = point(idx)
            if not space.valid(p):
                continue
            key = space.key(p)
            if book.known(p) is None and key not in seen:
                if room <= 0:
                    continue
                room -= 1
            seen.add(key)
            chosen.append(idx)
        for idx in chosen:
            at[space.key(point(idx))] = idx
        got = dict(zip((space.key(point(i)) for i in chosen), book.run_batch([point(i) for i in chosen], score, workers, recipe, fast=fast))) if chosen else {}
        return [got.get(space.key(point(i))) if space.valid(point(i)) else None for i in indexes]

    evaluate_all(list(itertools.product(*marks)))
    best = book.best()
    if best is None:
        return
    here, value = at[space.key(best.params)], best.objective
    stride = max([max(1, (sizes[i] - 1) // (per - 1 if per > 1 else 2)) for i in numeric], default=1)
    for _ in range(steps):
        found: tuple[tuple[int, ...], float] | None = None
        neighbours: list[tuple[int, ...]] = []
        for i, a in enumerate(axes):
            moves = [j for j in range(sizes[i]) if j != here[i]] if a.kind == "choice" else \
                sorted({min(max(here[i] + d, 0), sizes[i] - 1) for d in (-stride, stride)} - {here[i]})
            neighbours += [here[:i] + (j,) + here[i + 1:] for j in moves]
        for idx, trial in zip(neighbours, evaluate_all(neighbours)):                  # the same order as one by one: the first of the equal ones wins
            if trial is not None and trial.objective is not None and trial.objective > (found[1] if found else value):
                found = (idx, trial.objective)
        if found is not None:
            here, value = found
        elif stride == 1:
            break
        else:
            stride = max(1, stride // 2)
        if len(book.trials) >= n_trials:
            break


def inert_axes(space: ParamSpace, trials: Sequence[Trial]) -> tuple[str, ...]:
    """The axes that moved nothing: for each one, every pair of done trials that differ in that axis alone has the same objective, and at least one such pair was tried (task 3435, bug 1311)."""
    done = [t for t in trials if t.objective is not None]
    out: list[str] = []
    for axis in space.names:
        groups: dict[tuple[Any, ...], list[Any]] = {}
        for t in done:
            groups.setdefault(tuple(t.params[n] for n in space.names if n != axis), []).append((t.params[axis], t.objective))
        pairs = [g for g in groups.values() if len({v for v, _ in g}) > 1]
        if pairs and all(len({o for _, o in g}) == 1 for g in pairs):
            out.append(axis)
    return tuple(out)


def search(spec: BacktestSpec, space: ParamSpace, *, method: Literal["grid", "tpe", "refine"], n_trials: int, objective: str, evaluate: Score,
           presweep: bool = True, fast: Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None = None,
           hypothesis_id: str | None = None, ledger: Ledger | None = None, top_k: int = DEFAULT_TOP_K, steps: int = REFINE_STEPS, workers: int = 1, recipe: gridpool.Recipe | None = None,
           presweep_reason: str | None = None) -> OptimizationResult:
    """Search `space` for the best `objective` (maximized). `evaluate(params)` is one engine run; `fast(points)` is the pre-sweep, one score per
    point. With the pre-sweep, the search runs on the fast scores and the `top_k` best points are confirmed with `evaluate`. A grid needs
    `n_trials` of at least its number of valid points: a grid is never cut short without saying so."""
    if method not in METHODS:
        raise SearchError(f"method must be one of {', '.join(METHODS)}")
    if not isinstance(objective, str) or not 1 <= len(objective) <= MAX_OBJECTIVE_NAME:
        raise SearchError(f"the objective is a name of up to {MAX_OBJECTIVE_NAME} characters")
    n = limits.as_int("n_trials", n_trials)
    limits.check_param("top_k", top_k)
    if n < 1 or top_k < 1:
        raise SearchError("n_trials and top_k are at least 1")
    ledger = resolve_ledger(ledger)
    hypothesis = hypothesis_id or spec.strategy_id
    points = space.combinations() if method == "grid" else None
    stage = two_stage_plan(space, points) if points is not None else None
    if stage is not None and stage.needed > n:
        raise BudgetTooSmall(f"budget_too_small: the two stage search of {len(points)} valid points needs {stage.needed} (the coarse stage of {len(stage.coarse)} and up to {stage.max_fine} of the fine one) and n_trials is {n}")
    if points is not None and stage is None and len(points) > n:
        raise BudgetTooSmall(f"budget_too_small: the grid has {len(points)} valid points and n_trials is {n}")
    use_fast = bool(presweep and fast is not None)
    from hokma.backtest import runlog

    run_key = runlog.current_token() or f"{spec.strategy_id}#{time.monotonic_ns():x}"
    with _LIVE_LOCK:
        opened = _LIVE.get(run_key)
        if opened is not None and opened["strategy"] == spec.strategy_id:       # opened when the request arrived: it keeps its start time and a stop that was already asked
            opened.update(done=0, total=(stage.needed if stage is not None else len(points)) if points is not None else n)
        else:
            _LIVE[run_key] = {"id": run_key, "strategy": spec.strategy_id, "done": 0, "total": (stage.needed if stage is not None else len(points)) if points is not None else n, "started": time.monotonic(), "cancel": False}
    key_token = _RUN_KEY.set(run_key)

    total_points = (stage.needed if stage is not None else len(points)) if points is not None else n
    procs = max(1, workers) if gridpool.usable(gridpool.start_method(), recipe) else 1
    runlog.add(*_t("backtest.log.optimization_start", method=method, strategy=spec.strategy_id, points=total_points, objective=objective, procs=procs, cores=os.cpu_count() or 1))
    try:
        return _search(spec, space, method=method, n=n, objective=objective, evaluate=evaluate, presweep=presweep, fast=fast, hypothesis=hypothesis, ledger=ledger,
                       top_k=top_k, steps=steps, points=points, use_fast=use_fast, workers=workers, recipe=recipe, presweep_reason=presweep_reason, stage=stage)
    finally:
        _RUN_KEY.reset(key_token)
        with _LIVE_LOCK:
            _LIVE.pop(run_key, None)


def _score_stage(space: ParamSpace, book: _Book, points: Sequence[dict[str, Any]], evaluate: Score,
                 fast: Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None, workers: int, recipe: gridpool.Recipe | None) -> None:
    """One stage of the two stage grid (SPEC-051 R14): the points scored together, by the fast sweep in one call when there is one (the numbers are in memory: no processes), by the engine otherwise."""
    if not points:
        return
    if fast is None:
        book.run_many(points, evaluate, workers, recipe)
        return
    scores = dict(zip((space.key(p) for p in points), fast(points)))
    book.run_many(points, lambda p: scores[space.key(p)], 1, None)


def _presweep_agreement(space: ParamSpace, ranked: Sequence[Trial], confirmed: Sequence[Trial]) -> float | None:
    """SPEC-051 R8: the rank correlation between the fast score and the engine score of the confirmed points, or None when it cannot be told (fewer than two confirmed, or no spread in one of the scores)."""
    from hokma.backtest import sweep

    fast_of = {space.key(t.params): t.objective for t in ranked}
    pairs = [(fast_of[space.key(t.params)], t.objective) for t in confirmed if t.objective is not None and fast_of.get(space.key(t.params)) is not None]
    if len(pairs) < 2:
        return None
    try:
        return sweep.rank_correlation([a for a, _b in pairs], [b for _a, b in pairs])
    except SpecError:
        return None


def _search(spec: BacktestSpec, space: ParamSpace, *, method: str, n: int, objective: str, evaluate: Score, presweep: bool, fast: Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None,
            hypothesis: str, ledger: Ledger, top_k: int, steps: int, points: list[dict[str, Any]] | None, use_fast: bool, workers: int,
            recipe: gridpool.Recipe | None = None, presweep_reason: str | None = None, stage: TwoStage | None = None) -> OptimizationResult:
    warnings: list[str] = [] if use_fast or not presweep else [f"presweep_not_available:{presweep_reason}" if presweep_reason else "presweep_not_available"]
    first = _Book(ledger, space, spec.strategy_id, hypothesis, "fast" if use_fast else "engine")
    score: Score = evaluate
    if use_fast:
        if points is not None:
            if stage is None:
                scores = dict(zip((space.key(p) for p in points), fast(points)))
                score = lambda p: scores[space.key(p)]                            # noqa: E731 - the batch was scored once, in one pass
        else:
            score = lambda p: fast([p])[0]                                         # noqa: E731
    rejected = 0
    if method == "grid" and stage is not None:
        coarse = [dict(p) for p in stage.coarse]
        _score_stage(space, first, coarse, evaluate, fast if use_fast else None, workers, recipe)
        seeds = [t.params for t in sorted((t for t in first.trials if t.objective is not None), key=lambda t: -t.objective)[:FINE_SEEDS]]   # stable: ties keep the grid order
        fine = fine_points(space, points, seeds, stage.step, {space.key(p) for p in coarse})
        _score_stage(space, first, fine, evaluate, fast if use_fast else None, workers, recipe)
        warnings.append(f"two_stage:{len(coarse)}/{len(fine)}/{stage.total}")
        from hokma.backtest import runlog

        runlog.add(*_t("backtest.log.two_stage", coarse=len(coarse), fine=len(fine), total=stage.total, step=stage.step))
    elif method == "grid":
        first.run_many(points, score, 1 if use_fast else workers, recipe)          # the fast scores of a batch are numbers already: only engine runs go to processes
    elif method == "tpe":
        rejected = _tpe(space, first, evaluate, n, spec.seed, workers, recipe, fast=fast if use_fast else None)
    else:
        _refine(space, first, evaluate, n, steps, workers, recipe, fast=fast if use_fast else None)
    trials = list(first.trials)
    hits = first.hits
    official = first
    if use_fast:
        ranked = sorted((t for t in first.trials if t.objective is not None), key=lambda t: -t.objective)[:top_k]   # stable: ties keep the search order
        official = _Book(ledger, space, spec.strategy_id, hypothesis, "engine")
        _extend_total(spec.strategy_id, len(ranked))
        from hokma.backtest import runlog

        runlog.add(*_t("backtest.log.confirm_best", count=len(ranked)))
        official.run_many([t.params for t in ranked], evaluate, workers, recipe)          # SPEC-051 R10: the confirmations run together, recorded in the order of the ranking
        trials += official.trials
        hits += official.hits
        warnings.append(f"presweep_top_k:{len(ranked)}")
        agreement = _presweep_agreement(space, ranked, official.trials)
        if agreement is not None and agreement < MIN_RANK_CORRELATION:                # R8: it tells, it never stops the search
            warnings.append(f"presweep_disagrees:{agreement:.2f}")
            runlog.add(*_t("backtest.log.presweep_disagrees", value=f"{agreement:.2f}", limit=MIN_RANK_CORRELATION), level="warn")
    best = official.best()
    warnings += trial_warning(len(first.trials))
    if rejected:
        warnings.append(f"constraint_rejections:{rejected}")
    failed = sum(t.status == "failed" for t in trials)
    if failed:
        warnings.append(f"failed_trials:{failed}")
        reason, times = failure_reasons(trials)[0]
        warnings.append(f"failed_reason:{reason} (x{times})")
    edge = () if best is None else edge_of_space(space, best.params)
    warnings += [f"edge_of_space:{name}" for name in edge]
    inert = inert_axes(space, first.trials)
    if inert:
        warnings += [f"inert_axis:{name}" for name in inert]
        from hokma.backtest import runlog

        names = ", ".join(inert)
        runlog.add(*_t("backtest.log.inert_axes", names=names), level="warn")
    if best is None:
        warnings.append("no_valid_trial")
    return OptimizationResult(spec.strategy_id, hypothesis, method, objective, space, tuple(trials), best, ledger.count(spec.strategy_id), hits, edge,
                              tuple(warnings), use_fast, spec.seed)


def refine(space: ParamSpace, *, strategy_id: str, hypothesis_id: str, evaluate: Score, objective: str, n_trials: int, ledger: Ledger | None = None,
           steps: int = REFINE_STEPS) -> OptimizationResult:
    """L-41: the coarse grid and the steps around the best point, on any function `evaluate` (the engine, or a test function with a known
    maximum). Every point counts in the ledger."""
    n = limits.as_int("n_trials", n_trials)
    limits.check_param("opt_trials", n)
    if n < 1:
        raise SearchError("n_trials is at least 1")
    ledger = resolve_ledger(ledger)
    book = _Book(ledger, space, strategy_id, hypothesis_id, "engine")
    _refine(space, book, evaluate, n, steps)
    best = book.best()
    edge = () if best is None else edge_of_space(space, best.params)
    warnings = trial_warning(len(book.trials)) + tuple(f"edge_of_space:{name}" for name in edge) + (() if best else ("no_valid_trial",))
    return OptimizationResult(strategy_id, hypothesis_id, "refine", objective, space, tuple(book.trials), best, ledger.count(strategy_id), book.hits, edge,
                              warnings, False, 0)


def deflated(result: OptimizationResult, returns: Any, *, sr_std: float | None = None) -> QuantResult:
    """The deflated Sharpe ratio of the winner (`quant.validation.dsr`) with the `n_trials` of the ledger. The caller gives the spread of
    the Sharpe of the tried configurations, in the units of `returns`; the number of trials is never an argument."""
    if sr_std is None:
        raise SearchError("sr_std_needed: the deflated Sharpe ratio needs the spread of the Sharpe of the configurations that were tried")
    return validation.dsr(returns, n_trials=result.n_trials, sr_std=sr_std)


# --------------------------------------------------------------------------------------------------------------
# One engine run per point
# --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class EngineStrategy:
    """What the engine needs to run one point: the decision function and the instrument."""
    decide: Decide
    tick_size: Decimal
    multiplier: Decimal
    symbol: str
    protective_orders: bool = False
    asset_type: str = "future"


def run_one(spec: BacktestSpec, strategy: EngineStrategy, bars: Sequence[Bar]) -> RunOutput:
    """The ONE place where an optimization starts an engine run: `runner.run_with`, the start that the runner shares with it. It saves nothing and
    records no trial: the search records each point once. The runner is imported on use because it pulls in the factory and the data feed."""
    from hokma.backtest import runner
    return runner.run_with(spec, strategy, bars)


def engine_objective(output: RunOutput, spec: BacktestSpec, bars: Sequence[Bar], name: str) -> float | None:
    """The objective of a run: `net_pnl` (realized), `mtm_pnl`, or `sharpe` of the daily result (from `quant.metrics`, never the engine).
    None when it cannot be computed, for example a Sharpe with no trades."""
    if name == "net_pnl":
        return float(output.realized_pnl_usd)
    if name == "mtm_pnl":
        return float(output.mtm_pnl_usd)
    if name != "sharpe":
        raise SearchError(f"the engine objective is one of {', '.join(OBJECTIVES)}, not {name!r}")
    days = pd.bdate_range(bars[0].ts.date(), bars[-1].ts.date())
    daily = pd.Series(0.0, index=days)
    for t in output.trades:
        day = pd.Timestamp(t.exit_at.date())
        if day in daily.index:
            daily[day] += float(t.pnl_usd) / float(spec.capital_usd)      # a trade of the engine is net of its costs
    value = metrics.compute(daily, ["sharpe"])["sharpe"].value
    return None if value is None else float(value)


def engine_score(spec_json: str, objective: str, services_kind: str) -> Score:
    """The score of a grid built from plain text and names: what a spawned process of the pool runs once (gridpool.Recipe). The arguments are text so that nothing of Hokma has to be
    imported to read them (a new process may not load the sensitive modules until it is marked). It rebuilds the spec, loads the services, the bars and the strategy here, in this process,
    and returns `engine_evaluator` over them."""
    from hokma.backtest import runner

    spec = runner.spec_from_canonical(json.loads(spec_json))
    if services_kind == "tools":                                        # the services of the tools of the kit (the registry of the kit): what the panel and the agents run on
        from hokma.kit.backtest_tools import services as make_services

        services = make_services()
    elif services_kind == "runner":
        services = runner.Services()
    else:
        raise SearchError(f"bad_search: the services kind {services_kind!r} is not one of tools, runner")
    data = services.load(spec)
    return engine_evaluator(spec, lambda params: services.driver(spec, data, params), data.bars, objective)


def engine_evaluator(spec: BacktestSpec, build: Callable[[Mapping[str, Any]], EngineStrategy], bars: Sequence[Bar], objective: str) -> Score:
    """`evaluate` for `optimize`: one engine run of `spec` with the point as its parameters."""
    if objective not in OBJECTIVES:
        raise SearchError(f"the engine objective is one of {', '.join(OBJECTIVES)}, not {objective!r}")

    def evaluate(params: Mapping[str, Any]) -> Evaluation:
        from hokma.backtest.runner import StageError

        point = dataclasses.replace(spec, params={**spec.params, **dict(params)})
        try:
            strategy = build(params)
            output = run_one(point, strategy, bars)
        except StageError as error:
            raise TrialFailure(str(error)) from error
        failure = getattr(strategy, "failure", None)             # a strategy that raised while the engine ran: the output is not the run of that strategy
        if failure is not None:
            raise TrialFailure(str(failure))
        return Evaluation(engine_objective(output, point, bars, objective))
    return evaluate


# --------------------------------------------------------------------------------------------------------------
# Saved optimizations
# --------------------------------------------------------------------------------------------------------------
def save(db: Database, spec: BacktestSpec, result: OptimizationResult, *, engine_version: str) -> int:
    """Store the optimization as a row of `backtest_runs` (kind optimize) with its trials in `summary_json`, and return its id."""
    from hokma.backtest import runner

    return runner.save_row(db, "optimize", spec, result.to_dict(), engine_version=engine_version)


def load(db: Database, opt_id: int) -> OptimizationResult:
    with db.read() as u:
        row = u.session.one("SELECT kind, status, summary_json FROM backtest_runs WHERE id = :i", {"i": int(opt_id)})
    if row is None or row["kind"] != "optimize" or row["status"] != "done" or not row["summary_json"]:
        raise SearchError(f"bad_run: {opt_id} is not a finished optimization")
    return OptimizationResult.from_dict(json.loads(row["summary_json"]))


# --------------------------------------------------------------------------------------------------------------
# The public entry point (spec 4.2)
# --------------------------------------------------------------------------------------------------------------
class DbLedger:
    """The trial ledger of the service on one database: `trials.record` and `trials.count` with the `db` of the caller."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def record(self, strategy_id: str, hypothesis_id: str, run_id: int | None, params: Mapping[str, Any], status: str, objective: float | None, *,
               error: str | None = None) -> int:
        return resolve_ledger(None).record(strategy_id, hypothesis_id, run_id, params, status, objective, error=error, db=self.db)   # type: ignore[call-arg]

    def count(self, strategy_id: str, *, hypothesis_id: str | None = None) -> int:
        return resolve_ledger(None).count(strategy_id, hypothesis_id=hypothesis_id, db=self.db)                                  # type: ignore[call-arg]


FAST_METRIC = {"net_pnl": "net_pnl", "mtm_pnl": "mtm_pnl"}      # what the pre-sweep ranks by, for each objective that it can stand for (a Sharpe has none)


def sweep_points(spec: BacktestSpec, services: Any, data: Any, points: Sequence[Mapping[str, Any]], *, per_bar: bool = False) -> tuple[Any, dict[int, str]]:
    """The fast sweep of `points` of a strategy without protective orders: its signal vector for each point (`runner.wish_signals`, the decisions of
    the strategy with no engine) filled in one pass by `sweep.signal_sweep`. Returns the sweep and, by position, the message of each point whose
    strategy failed (its signal is zero in the sweep and its score must be read as None)."""
    from hokma.backtest import runner, sweep
    from hokma.backtest.runner import StageError

    bars, sheet = data.bars, data.sheet
    costs = sweep.sweep_costs(spec.costs, tick_size=sheet.tick_size, multiplier=sheet.multiplier, price=bars[0].open, asset_type=sheet.asset_type)
    failed: dict[int, str] = {}
    counter = [0]

    def builder(_arrays: Any, params: Mapping[str, Any]) -> Any:
        at, counter[0] = counter[0], counter[0] + 1
        try:
            return runner.wish_signals(services.driver(spec, data, params))
        except (StageError, SpecError) as error:
            failed[at] = str(error)[:300]
            return [0] * len(bars)                                  # a zero signal keeps the batch whole
    return sweep.signal_sweep(bars, builder, list(points), costs, per_bar=per_bar), failed


@dataclass(frozen=True)
class FastPlan:
    """The answer of `fast_plan`: the fast scorer, or None and why there is none (one of `sweep.UNSUPPORTED`, None when it is not a matter of the strategy)."""
    fast: Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None
    reason: str | None = None


def fast_plan(spec: BacktestSpec, services: Any, data: Any, objective: str, workers: int = 1) -> FastPlan:
    """The pre-sweep of a strategy and, when it cannot stand for the engine, the reason (SPEC-051 R4, R5). A strategy WITHOUT protective orders gives a signal vector (`runner.wish_signals`) that `sweep`
    fills in one pass. A strategy WITH stop and target gives its orders (`runner.wish_orders`) that `sweep.protective_sweep` fills under the fill model of the engine, the one of NinjaTrader 8. No
    pre-sweep for a Sharpe objective, nor for a strategy that uses what the sweep does not simulate (a stop that moves, limit entries, partial exits, several legs): the reason says which, and the
    engine runs every point. The strategy of the spec is tried once here, over the data, to know it before the search starts. A point whose strategy fails scores None, which the search records as
    a failed trial."""
    from hokma.backtest import runner, sweep
    from hokma.backtest.runner import StageError

    metric = FAST_METRIC.get(objective)
    if metric is None:
        return FastPlan(None, "sharpe_objective")
    try:
        protective = services.driver(spec, data).protective_orders
    except StageError:
        return FastPlan(None)
    if not protective:
        def fast(points: Sequence[Mapping[str, Any]]) -> Sequence[float | None]:
            swept, failed = sweep_points(spec, services, data, points)
            return [None if i in failed else float(v) for i, v in enumerate(swept.scores(metric))]
        return FastPlan(fast)
    bars, sheet = data.bars, data.sheet
    px = sweep.arrays(bars)
    costs = sweep.sweep_costs(spec.costs, tick_size=sheet.tick_size, multiplier=sheet.multiplier, price=bars[0].open, asset_type=sheet.asset_type)

    def one(params: Mapping[str, Any]) -> float:
        wish = runner.wish_orders(services.driver(spec, data, params), px)
        return float(sweep.protective_sweep(px, wish, costs).scores(metric)[0])

    try:
        one({})                                                                         # the strategy of the spec, once: the reason is known before the search starts
    except sweep.Unsupported as why:
        return FastPlan(None, why.reason)
    except (StageError, SpecError):
        return FastPlan(None)

    def safe(point: Mapping[str, Any]) -> float | None:
        try:
            return one(point)
        except (StageError, SpecError):                                                 # also a point that uses what the sweep cannot simulate: it scores None
            return None

    def fast_protective(points: Sequence[Mapping[str, Any]]) -> Sequence[float | None]:
        method = gridpool.start_method()
        if workers > 1 and len(points) > 1 and method == "fork":                        # a point is seconds of Python: they go to the processes of the grid (fork: the bars and the strategy are inherited)
            out: list[float | None] = []
            stream = gridpool.answers([dict(p) for p in points], score=lambda p: safe(p), recipe=None, workers=workers, method=method,
                                      check=lambda: _checkpoint(spec.strategy_id))
            try:
                for answer in stream:
                    if answer[0] == "crash":
                        raise RuntimeError(answer[1])
                    out.append(answer[1])
                return out
            except gridpool.PoolFailed:
                out = []                                                                # the processes do not start here: the points run in this one
            finally:
                stream.close()
        return [safe(p) for p in points]
    return FastPlan(fast_protective)


def fast_scorer(spec: BacktestSpec, services: Any, data: Any, objective: str) -> Callable[[Sequence[Mapping[str, Any]]], Sequence[float | None]] | None:
    """The pre-sweep of `fast_plan` without the reason."""
    return fast_plan(spec, services, data, objective).fast


def optimize(spec: BacktestSpec, space: ParamSpace, *, method: Literal["grid", "tpe", "refine"], n_trials: int, objective: str, presweep: bool = True,
             services: Any = None) -> OptimizationResult:
    """Search `space` for the best `objective` of the strategy of `spec` (spec 4.2). The strategy comes from the registry by `spec.strategy_id`
    (or `services.strategy`) and the bars from the data feed (or `services.source`); every point of the space goes over the parameters of the spec.
    `objective` is `net_pnl`, `mtm_pnl` or `sharpe`, maximized. With `presweep` the points are ordered by the fast sweep when the strategy allows it and
    only the best K reach the engine; the official figure is always the engine's. Each executed point is one row of the trial ledger, once: the engine
    run of a point records nothing itself. The optimization is saved as a row of `backtest_runs` (`run_id` of the result). Answers
    `engine_unavailable` when the engine cannot run here, and a `StageError` of the data stage when the bars cannot be loaded."""
    from hokma.backtest import engine, runner

    if objective not in OBJECTIVES:
        raise SearchError(f"the objective is one of {', '.join(OBJECTIVES)}, not {objective!r}")
    _lib.require()
    services_kind = getattr(services, "recipe_kind", None)             # "tools" when the tools of the kit made them: a new process builds the same ones (set by backtest_tools.services), else none
    if services is None:
        services, services_kind = runner.Services(), "runner"
    db = services.database()
    data = services.load(spec)
    evaluate = engine_evaluator(spec, lambda params: services.driver(spec, data, params), data.bars, objective)
    workers = grid_workers(len(data.bars))
    plan = fast_plan(spec, services, data, objective, workers) if presweep else FastPlan(None)
    fast = plan.fast
    recipe = None if services_kind is None else gridpool.Recipe("engine_score", (json.dumps(spec.canonical(), default=str), objective, services_kind))
    procs = max(1, workers) if gridpool.usable(gridpool.start_method(), recipe) else 1
    low_memory = memory_warning(len(data.bars), procs)
    if low_memory:
        from hokma.backtest import runlog

        runlog.add(*_t("backtest.log.memory_estimate", mb=memory_estimate_mb(len(data.bars), procs), bars=len(data.bars), procs=procs), level="warn")
    result = search(spec, space, method=method, n_trials=n_trials, objective=objective, evaluate=evaluate, presweep=presweep, fast=fast,
                    ledger=DbLedger(db), workers=workers, recipe=recipe, presweep_reason=plan.reason)
    result = dataclasses.replace(result, warnings=(*result.warnings, *low_memory))
    version = engine.status().get("engine_version") or "unknown"
    return dataclasses.replace(result, run_id=save(db, spec, result, engine_version=version))


from hokma.data.sentinels import make_module_callable  # noqa: E402 - last: the module answers the call of its function (see the docstring)

make_module_callable(__name__, "optimize")
