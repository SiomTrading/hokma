"""Bench of the optimizer for bug 1356 (SPEC-051 R18, R19): the same case before and after the speed changes.

The reference case of SPEC-051 is the strategy u_str002_v3 (stop and target, made by the creator) on 12 months of real MNQ 5 minute bars. Neither the strategy nor the bars are in
every machine, so this script builds an equivalent case that anyone can repeat: the strategy of the factory with stop and target (ema_vwap_cross), 12 months of 5 minute MNQ-like bars
that a seeded generator makes (the same bars on every machine), a grid of 2 axes with 200 valid points, objective net_pnl and a fixed seed. The strategy and the bars are not
the real ones; the engine, the fill model, the costs and the size of the grid are. The official number comes from the engine only.

It prints: cores, processes used, total seconds, seconds of the fast sweep, seconds of the confirmation with the engine, the best point and its engine objective. With --out the same
numbers are saved as JSON (the baseline is saved before any change and compared after it).

    python scripts/bench_optimize_1356.py --out baseline.json
    python scripts/bench_optimize_1356.py --months 1 --points 12     # a short run to check the script
    HOKMA_GRID_WORKERS=2 python scripts/bench_optimize_1356.py --workdir /dev/shm   # fixed number of processes, database in memory

It works in a temporary folder: it does not read or write the database of the user.

Measured on the development machine (5 cores shared with other work, load average 4 to 10, database in /dev/shm), same synthetic case, seed 1356:

    baseline of SPEC-051 R19 (code before the changes, all points with the engine, 4 processes)   396.4 s
    after T2 and T3 (fast sweep with stops, parallel confirmation)                                  174.1 s
    after the indicator reuse and the two stage search (T4), 4 processes                            111.5 s   (28% of the baseline)
        fast sweep 69.1 s, confirmation of the 20 best with the engine 41.8 s
    the same code with 2 processes 157.4 s, with 1 process 316.5 s (fast sweep 200.2 s, confirmation 115.8 s)
    exhaustive with the engine on the same code (--no-presweep, 4 processes)                        301.2 s, best point ema_length 18, atr_stop 5.0, objective 31389.36
    best point with the fast sweep: the same point and the same engine objective (R21: first of the exhaustive grid)

The work is 316 s of one core (200 fast points of 1.0 s and 20 engine runs of 5.8 s) and it divides across processes, so the estimate with N free processes is 316 / N plus about 3 s of the
parent: 8 cores (7 processes) 48 s (12%), 16 cores (15 processes) 24 s (6%). R20 (10% of the baseline, 39.6 s) needs about 9 free processes; with the 4 that this 5 core machine gives it is 111.5 s."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
TICK = 0.25
START_PRICE = 21000.0


def synthetic_bars(end: datetime, months: int, seed: int = 1356):
    """5 minute bars of a future that trades Globex hours (Sunday 18:00 to Friday 17:00 New York, a break from 17:00 to 18:00), made by a seeded generator: a random walk whose drift
    changes by session (so a VWAP cross has trends to follow and ranges to lose in), more volume in the regular session. Same bars on every machine."""
    import numpy as np
    import pandas as pd

    from hokma.backtest.ticks import Bar

    start = end - timedelta(days=round(30.4375 * months))
    index = pd.date_range(start, end, freq="5min", tz="UTC")
    local = index.tz_convert("America/New_York")
    minute = local.hour * 60 + local.minute
    weekday = local.day_of_week
    trading = ~((weekday == 5) | ((weekday == 6) & (minute < 18 * 60)) | ((weekday == 4) & (minute >= 17 * 60)) | ((minute >= 17 * 60) & (minute < 18 * 60)))
    index, local, minute = index[trading], local[trading], minute[trading]
    rng = np.random.default_rng(seed)
    n = len(index)
    day = np.asarray(local.normalize().asi8 // 86_400_000_000_000)
    _days, first = np.unique(day, return_inverse=True)
    drift_by_day = rng.normal(0.0, 0.00012, size=len(_days))
    drift = drift_by_day[first]
    rth = (minute >= 9 * 60 + 30) & (minute < 16 * 60)
    vol = np.where(rth, 0.00045, 0.00022)
    returns = drift + rng.normal(0.0, 1.0, size=n) * vol
    close = START_PRICE * np.exp(np.cumsum(returns))
    close = np.round(close / TICK) * TICK
    open_ = np.concatenate(([START_PRICE], close[:-1]))
    wick = np.abs(rng.normal(0.0, 1.0, size=(2, n))) * vol * close * 0.6
    high = np.round((np.maximum(open_, close) + wick[0]) / TICK) * TICK
    low = np.round((np.minimum(open_, close) - wick[1]) / TICK) * TICK
    volume = np.where(rth, rng.integers(800, 4000, size=n), rng.integers(100, 900, size=n))
    return [Bar(ts.to_pydatetime(), Decimal(repr(float(o))), Decimal(repr(float(h))), Decimal(repr(float(lo))), Decimal(repr(float(c))), Decimal(int(v)))
            for ts, o, h, lo, c, v in zip(index, open_, high, low, close, volume)]


def build(end: datetime, months: int, db):
    from hokma.backtest import runner
    from hokma.backtest.data_feed import data_hash
    from hokma.backtest.runner import InstrumentData, Services
    from hokma.backtest.spec import BacktestSpec, CostModel
    from hokma.factory.registry import Entry, Registry
    from hokma.factory.strategies.ema_vwap_cross import EmaVwapCross
    import pandas as pd

    bars = synthetic_bars(end, months)
    frame = pd.DataFrame({name: [float(getattr(b, name)) for b in bars] for name in ("open", "high", "low", "close", "volume")}, index=pd.DatetimeIndex([b.ts for b in bars], name="time"))
    instrument = "CONT:MNQ"
    sheet = runner.sheet_of(instrument, end.date())
    data = InstrumentData(instrument, tuple(bars), data_hash(frame), sheet)
    registry = Registry()
    registry.add(Entry("ema_vwap_cross", "strategy", EmaVwapCross, "DT", "", {"ema_length": 9, "atr_length": 14, "atr_stop": 2.0, "r_multiple": 2.0, "qty": 1}, "bench"))
    services = Services(db=db, registry=registry, source=lambda _instrument, _spec: data, curve_dir=Path(tempfile.mkdtemp(prefix="bench-curves-")))
    spec = BacktestSpec("ema_vwap_cross", 1, {"ema_length": 9, "atr_length": 14, "atr_stop": 2.0, "r_multiple": 2.0, "qty": 1}, "DT", (instrument,), "5m",
                        bars[0].ts, end, end, Decimal(100_000), CostModel("ibkr_micro_futures"), seed=1356)
    return services, spec, len(bars)


def space_of(points: int):
    """2 axes. 200 valid points is 10 values of the ATR stop by 20 of the EMA length; --points N keeps the first N rows of that grid for a short run."""
    from hokma.backtest.optimize import Axis, ParamSpace

    if points >= 200:
        return ParamSpace((Axis("ema_length", "int", 5, 24, 1), Axis("atr_stop", "float", 1.0, 5.5, 0.5))), 200
    columns = max(1, min(points, 10))
    rows = max(1, -(-points // columns))
    return ParamSpace((Axis("ema_length", "int", 5, 5 + rows - 1, 1), Axis("atr_stop", "float", 1.0, 1.0 + 0.5 * (columns - 1), 0.5))), rows * columns


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--end", default="2026-11-30", help="last day of the data, YYYY-MM-DD")
    parser.add_argument("--months", type=int, default=12)
    parser.add_argument("--points", type=int, default=200, help="points of the grid (200 is the reference case)")
    parser.add_argument("--objective", default="net_pnl")
    parser.add_argument("--no-presweep", action="store_true", help="the engine runs every point (what the code did before the fast sweep had stops)")
    parser.add_argument("--out", help="save the numbers as JSON in this file")
    parser.add_argument("--workdir", help="folder for the temporary database and curves (a memory disk such as /dev/shm keeps the disk of a busy machine out of the number); default: the system temporary folder")
    args = parser.parse_args()
    home = tempfile.mkdtemp(prefix="bench-1356-", dir=args.workdir)
    os.environ.update(HOME=home, HOKMA_HOME=f"{home}/work", HOKMA_DATA_DIR=f"{home}/data", HOKMA_LANG="en")
    sys.path.insert(0, str(BACKEND))
    from hokma.core import processguard

    with processguard.allow(processguard.OWNER_CLI):                                      # the backtest and the database load only inside Hokma's own programs
        return run(args)


def run(args: argparse.Namespace) -> int:
    from hokma.backtest import optimize
    from hokma.db import get_database, migrate

    migrate()
    db = get_database()
    end = datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc)
    services, spec, n_bars = build(end, args.months, db)
    space, n_points = space_of(args.points)
    clocks = {"fast": 0.0, "confirm_from": None}
    real_plan = optimize.fast_plan

    def timed_plan(*a, **k):
        began = time.perf_counter()
        plan = real_plan(*a, **k)
        clocks["fast"] += time.perf_counter() - began                                  # the check of the strategy over the data, once
        fast = plan.fast
        if fast is None:
            return plan

        def wrapped(points):
            began = time.perf_counter()
            try:
                return fast(points)
            finally:
                clocks["fast"] += time.perf_counter() - began
        return optimize.FastPlan(wrapped, plan.reason)
    real_extend = optimize._extend_total

    def marked_extend(strategy_id, more):
        clocks["confirm_from"] = clocks["confirm_from"] or time.perf_counter()          # called when the confirmation with the engine starts
        return real_extend(strategy_id, more)
    optimize.fast_plan, optimize._extend_total = timed_plan, marked_extend
    began = time.perf_counter()
    result = optimize.optimize(spec, space, method="grid", n_trials=n_points, objective=args.objective, presweep=not args.no_presweep, services=services)
    total = time.perf_counter() - began
    confirm = 0.0 if clocks["confirm_from"] is None else time.perf_counter() - clocks["confirm_from"]
    best = result.best
    out = {"cores": os.cpu_count(), "procs": optimize.grid_workers(), "bars": n_bars, "points": n_points, "presweep": result.presweep, "total_seconds": round(total, 1),
           "fast_seconds": round(clocks["fast"], 1), "confirm_seconds": round(confirm, 1), "best_params": None if best is None else dict(best.params),
           "best_engine_objective": None if best is None else best.objective, "warnings": list(result.warnings), "case": "synthetic ema_vwap_cross, MNQ 5m, seed 1356 (u_str002_v3 and real bars are not on this machine)"}
    print(json.dumps(out, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
