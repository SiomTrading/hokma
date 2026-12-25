"""Task 3435 (1.8.8): the grid in processes without fork (spawn), the progress of each run, the log without secrets and the axes that move nothing."""
import multiprocessing
import os
import threading
import time

import pytest

from backtest import support
from backtest.search_support import FakeLedger
from hokma.backtest import gridpool, optimize, queue, runlog
from hokma.backtest.optimize import Axis, ParamSpace, SearchCancelled

FACTORY = "bowl_score"


def space(hi=3):
    return ParamSpace((Axis("a", "int", 1, hi), Axis("b", "int", 1, hi)))


def bowl(p):
    return -((p["a"] - 2) ** 2) - ((p["b"] - 3) ** 2)


def run(method, workers, recipe=None, hi=3, evaluate=bowl, strategy="alpha"):
    return optimize.search(support.spec(strategy_id=strategy), space(hi), method="grid", n_trials=hi * hi, objective="x", presweep=False, evaluate=evaluate, ledger=FakeLedger(),
                           workers=workers, recipe=recipe)


def key(result):
    return [(tuple(sorted(t.params.items())), t.status, t.objective) for t in result.trials]


# ---- spawn gives what one process gives ---------------------------------------------------------------------------------------------------------------
def test_spawn_gives_the_same_result_as_one_process(monkeypatch):
    monkeypatch.setenv("HOKMA_GRID_START", "spawn")
    one = run("spawn", 1)
    many = run("spawn", 3, gridpool.Recipe(FACTORY, (2.0, 3.0)), hi=3)
    assert key(many) == key(one) and many.best.params == one.best.params == {"a": 2, "b": 3}
    assert not multiprocessing.active_children()


def test_a_bigger_grid_in_spawn_keeps_the_order_of_the_points(monkeypatch):
    monkeypatch.setenv("HOKMA_GRID_START", "spawn")
    assert key(run("spawn", 4, gridpool.Recipe(FACTORY, (2.0, 3.0)), hi=6)) == key(run("spawn", 1, hi=6))


def test_spawn_without_a_recipe_runs_in_one_process_and_says_so(monkeypatch):
    monkeypatch.setenv("HOKMA_GRID_START", "spawn")
    runlog.clear()
    result = run("spawn", 4)
    assert len(result.trials) == 9 and any("un solo proceso" in line["text"] for line in runlog.since(0))


def test_a_recipe_outside_the_backtest_is_refused_and_the_grid_goes_on_here(monkeypatch):
    monkeypatch.setenv("HOKMA_GRID_START", "spawn")
    runlog.clear()
    result = run("spawn", 2, gridpool.Recipe("os.getcwd"))
    assert key(result) == key(run("spawn", 1))
    assert any("fallaron" in line["text"] for line in runlog.since(0))


def test_a_child_that_cannot_build_its_score_falls_back_to_one_process(monkeypatch):
    monkeypatch.setenv("HOKMA_GRID_START", "spawn")
    runlog.clear()
    result = run("spawn", 2, gridpool.Recipe("engine_score", ("{}", "net_pnl", "tools")))
    assert key(result) == key(run("spawn", 1)) and not multiprocessing.active_children()
    assert any("fallaron" in line["text"] for line in runlog.since(0))


def test_a_method_that_this_system_does_not_have_is_not_forced(monkeypatch):
    monkeypatch.setattr(multiprocessing, "get_all_start_methods", lambda: ["spawn"])
    monkeypatch.setenv("HOKMA_GRID_START", "fork")
    assert gridpool.start_method() == "spawn"
    monkeypatch.setattr(multiprocessing, "get_all_start_methods", lambda: [])
    assert gridpool.start_method() is None and optimize.grid_workers() == 1


def _spy_methods(monkeypatch):
    seen = []
    real = gridpool.answers

    def spy(points, **kw):
        seen.append(kw["method"])
        return real(points, **kw)
    monkeypatch.setattr(gridpool, "answers", spy)
    return seen


def test_the_grid_starts_its_processes_with_spawn_when_the_override_says_so_and_matches_fork(monkeypatch):
    monkeypatch.delenv("HOKMA_GRID_START", raising=False)
    monkeypatch.setattr(gridpool, "start_method", lambda: "fork")
    forked = run("fork", 3, gridpool.Recipe(FACTORY, (2.0, 3.0)), hi=3)
    monkeypatch.undo()
    monkeypatch.setenv("HOKMA_GRID_START", "spawn")
    seen = _spy_methods(monkeypatch)
    spawned = run("spawn", 3, gridpool.Recipe(FACTORY, (2.0, 3.0)), hi=3)
    assert seen == ["spawn"] and key(spawned) == key(forked) and not multiprocessing.active_children()


def test_without_override_the_grid_uses_the_method_of_the_platform(monkeypatch):
    monkeypatch.delenv("HOKMA_GRID_START", raising=False)
    seen = _spy_methods(monkeypatch)
    monkeypatch.setattr(gridpool, "start_method", lambda: "spawn")          # a platform that only has spawn (Windows)
    result = run("spawn", 2, gridpool.Recipe(FACTORY, (2.0, 3.0)), hi=3)
    assert seen == ["spawn"] and result.best.params == {"a": 2, "b": 3}


def test_a_platform_without_processes_never_asks_for_a_fork(monkeypatch):
    seen = _spy_methods(monkeypatch)
    monkeypatch.setattr(gridpool, "start_method", lambda: None)
    result = run("grid", 3, gridpool.Recipe(FACTORY, (2.0, 3.0)))
    assert seen == [] and len(result.trials) == 9


# ---- Cancel stops the grid for real ---------------------------------------------------------------------------------------------------------------
def _stop_later(strategy, seconds, run_id=None):
    def stop():
        time.sleep(seconds)
        optimize.cancel_search(strategy, run_id)
    thread = threading.Thread(target=stop)
    thread.start()
    return thread


@pytest.mark.parametrize("method", ["spawn", "fork"])
def test_cancel_ends_a_grid_in_processes(monkeypatch, method):
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip("no fork here")
    monkeypatch.setenv("HOKMA_GRID_START", method)
    slow = gridpool.bowl_score(2.0, 3.0, pause=0.4)
    started = time.monotonic()
    stopper = _stop_later("alpha", 2.5)
    with pytest.raises(SearchCancelled):
        run(method, 2, gridpool.Recipe(FACTORY, (2.0, 3.0, 0.4)), hi=10, evaluate=slow)                  # 100 points of 0.4 s on 2 processes: 20 s if nobody stops it
    stopper.join()
    assert time.monotonic() - started < 12 and not multiprocessing.active_children()
    assert optimize.progress_of("alpha") is None


def test_cancel_ends_a_grid_in_one_process(monkeypatch):
    slow = gridpool.bowl_score(2.0, 3.0, pause=0.2)
    stopper = _stop_later("alpha", 1.0)
    started = time.monotonic()
    with pytest.raises(SearchCancelled):
        run("fork", 1, hi=10, evaluate=slow)
    stopper.join()
    assert time.monotonic() - started < 8


# ---- the progress is of each run -----------------------------------------------------------------------------------------------------------------------
def test_two_runs_of_the_same_strategy_have_their_own_progress_and_their_own_stop():
    slow = gridpool.bowl_score(2.0, 3.0, pause=0.1)
    outcome = {}

    def go(token):
        runlog.begin(token)
        try:
            run("fork", 1, hi=5, evaluate=slow)
            outcome[token] = "done"
        except SearchCancelled:
            outcome[token] = "cancelled"
        finally:
            runlog.end()
    first, second = threading.Thread(target=go, args=("run-a",)), threading.Thread(target=go, args=("run-b",))
    first.start(); second.start()
    time.sleep(0.8)
    a, b = optimize.progress_of("alpha", "run-a"), optimize.progress_of("alpha", "run-b")
    assert a and b and a["run_id"] == "run-a" and b["run_id"] == "run-b" and a["total"] == b["total"] == 25
    assert optimize.progress_of("alpha")["run_id"] in ("run-a", "run-b") and optimize.progress_of("alpha", "nobody") is None
    assert optimize.cancel_search("alpha", "run-a") is True
    first.join(); second.join()
    assert outcome == {"run-a": "cancelled", "run-b": "done"}
    assert optimize.progress_of("alpha") is None and optimize.cancel_search("alpha") is False


# ---- the log hides what it must ------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, hidden", [
    ("Authorization: Bearer abc.def-123_XYZ", "abc.def-123_XYZ"),
    ("header Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig end", "eyJhbGciOiJIUzI1NiJ9"),
    ("bearer: sk-live-1234567890", "sk-live-1234567890"),
    ("api_key=SECRET123 more", "SECRET123"),
    ('{"token": "tok-9988", "x": 1}', "tok-9988"),
    ("password: hunter22", "hunter22"),
    ("authorization=Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
])
def test_the_log_hides_secrets_including_bearer(text, hidden):
    cleaned = runlog.clean(text)
    assert hidden not in cleaned and "***" in cleaned


def test_the_log_leaves_plain_lines_alone():
    line = "Combination {'fast': 9, 'slow': 30}: result 120.5"
    assert runlog.clean(line) == line


# ---- an axis that moves nothing ---------------------------------------------------------------------------------------------------------------------------
def test_an_axis_that_changes_no_result_is_named():
    two = ParamSpace((Axis("fast", "int", 1, 3), Axis("stop_slip_pts", "int", 1, 3)))
    result = optimize.search(support.spec(strategy_id="alpha"), two, method="grid", n_trials=9, objective="x", presweep=False, evaluate=lambda p: float(p["fast"]), ledger=FakeLedger())
    assert "inert_axis:stop_slip_pts" in result.warnings and "inert_axis:fast" not in result.warnings
    both = optimize.search(support.spec(strategy_id="alpha"), space(), method="grid", n_trials=9, objective="x", presweep=False, evaluate=bowl, ledger=FakeLedger())
    assert not [w for w in both.warnings if w.startswith("inert_axis")]


# ---- the queue does not ask for a fork that does not exist ------------------------------------------------------------------------------------------------
def test_the_queue_pool_without_fork_runs_the_packages_here(monkeypatch):
    def no_fork(name=None):
        raise ValueError("cannot find context for 'fork'")
    monkeypatch.setattr(multiprocessing, "get_context", no_fork)
    seen = []
    reason, lost = queue._pool([(0, {"x": 1}), (1, {"x": 2})], lambda: 10, lambda data, p: data + p["x"], 2, lambda r: seen.append((r.index, r.status, r.value)) or True)
    assert (reason, lost) == (None, 0) and seen == [(0, "done", 11), (1, "done", 12)]


# ---- bug 1311: a cost or slippage parameter is not an axis, and a new strategy cannot have one ---------------------------------------------------------------------
def test_the_axes_of_the_panel_leave_out_cost_and_slippage_parameters():
    from hokma.factory.pandas_strategy import contract
    defs = contract.parse_params({"fast": {"default": 9, "min": 3, "max": 30, "step": 1, "type": "int"},
                                  "stop_slip_pts": {"default": 1.0, "min": 0.0, "max": 3.0, "step": 0.5, "type": "float"},
                                  "rt_cost_usd": {"default": 4.0, "min": 0.0, "max": 8.0, "step": 1.0, "type": "float"},
                                  "slow": {"default": 20, "min": 10, "max": 50, "step": 1, "type": "int"}})
    assert [a.name for a in contract.axes_of(defs)] == ["fast", "slow"]
    assert contract.space_of(defs).names == ("fast", "slow")                         # the optimizer that is given no space walks the same
    assert contract.space_of(defs, ("fast", "rt_cost_usd")).names == ("fast", "rt_cost_usd")   # one that is asked for by name is honored: the log says it moved nothing
    assert [contract.engine_replaced(n) for n in ("commission", "fee_usd", "slippage_ticks", "tcost", "slow_cost_n", "cost", "fast", "stop_ticks", "target_mult")] == \
           [True, True, True, False, True, True, False, False, False]


def test_the_dry_run_refuses_a_parameter_of_cost_or_slippage():
    from test_pandas_checks_1300 import REFERENCE
    from hokma.factory.pandas_strategy import checks
    assert checks.dry_run(REFERENCE).ok
    with_cost = REFERENCE.replace('PARAMS = {', 'PARAMS = {"rt_cost_usd": {"default": 4.0, "min": 0.0, "max": 8.0, "step": 1.0, "type": "float"}, ', 1)
    found = checks.dry_run(with_cost)
    assert not found.ok and [p.rule for p in found.problems] == ["params_cost"] and "rt_cost_usd" in found.problems[0].message


# ---- bug 1310: the progress that the screen reads --------------------------------------------------------------------------------------------------------------
def test_the_progress_route_gives_the_run_the_state_and_how_the_last_grid_ended():
    from hokma.verdict import api
    idle = api.search_progress("zeta", None)
    assert idle["running"] is False and idle["run_id"] is None and idle["last"] is None
    optimize.open_search("zeta", "run-z")
    try:
        opened = api.search_progress("zeta", None)
        assert opened["running"] is True and opened["run_id"] == "run-z" and opened["total"] == 0
        assert api.search_progress("zeta", "other")["running"] is False
        assert api.search_cancel("zeta", "run-z") == {"cancelled": True}
        assert api.search_progress("zeta", None)["cancelling"] is True
    finally:
        optimize.close_search("run-z")
    api._finish_search("zeta", "run-z", "done", optimization_id=77, best={"a": 1})
    ended = api.search_progress("zeta", None)
    assert ended["running"] is False and ended["last"]["optimization_id"] == 77 and ended["last"]["status"] == "done" and ended["last"]["run_id"] == "run-z"



# ---- SPEC-051 (bug 1356): processes by cores and memory, batches of the TPE, the refinement and the confirmation in parallel -------------------------------------------
def _search(method, workers, fast=None, hi=6, n=40, evaluate=bowl, top_k=20):
    return optimize.search(support.spec(strategy_id="alpha"), space(hi), method=method, n_trials=n, objective="x", presweep=fast is not None, fast=fast, evaluate=evaluate, ledger=FakeLedger(),
                           workers=workers, top_k=top_k)


def test_c5_the_processes_are_the_cores_but_one_and_the_env_still_rules(monkeypatch):
    monkeypatch.delenv("HOKMA_GRID_WORKERS", raising=False)
    monkeypatch.setattr(gridpool, "start_method", lambda: "fork")
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    assert optimize.grid_workers() == 15 and optimize.grid_workers(10_000) == 15                         # no top of 4; memory is plenty for a short series
    monkeypatch.setenv("HOKMA_GRID_WORKERS", "2")
    assert optimize.grid_workers() == 2 and optimize.grid_workers(10_000_000) == 2
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    monkeypatch.delenv("HOKMA_GRID_WORKERS")
    assert optimize.grid_workers() == 1


def test_c6_the_memory_that_is_free_limits_the_processes_and_leaves_no_memory_warning(monkeypatch):
    monkeypatch.delenv("HOKMA_GRID_WORKERS", raising=False)
    monkeypatch.setattr(gridpool, "start_method", lambda: "fork")
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    bars = 1_000_000                                                                                       # 170 MB for each copy of the bars, the parent holds one too
    monkeypatch.setattr(optimize, "_memory_limit_mb", lambda: 700)                                         # room for 4 copies: the parent and 3 processes
    workers = optimize.grid_workers(bars)
    assert workers == 3 and optimize.memory_warning(bars, workers) == ()
    monkeypatch.setattr(optimize, "_memory_limit_mb", lambda: 10)                                          # not even two copies: one process, as before
    assert optimize.grid_workers(bars) == 1


def test_c7_the_tpe_gives_the_same_points_and_the_same_best_with_one_process_and_with_eight():
    pytest.importorskip("optuna")
    one, many = _search("tpe", 1), _search("tpe", 8)
    assert key(one) == key(many) and one.best.params == many.best.params and len(one.trials) <= 40
    assert optimize.TPE_BATCH == 8 and one.n_trials == many.n_trials


def test_the_tpe_with_the_fast_sweep_scores_each_batch_in_one_call_and_confirms_the_best_in_parallel():
    pytest.importorskip("optuna")
    seen = []

    def fast(points):
        seen.append(len(points))
        return [bowl(p) for p in points]
    one, many = _search("tpe", 1, fast=fast, top_k=5), _search("tpe", 4, fast=fast, top_k=5)
    assert max(seen) <= optimize.TPE_BATCH and len(seen) >= 2
    assert key(one) == key(many) and one.best.source == "engine" and many.best.source == "engine"
    assert sum(t.source == "engine" for t in many.trials) == 5                                              # R7 and R10: the top 5 of the fast stage, each one run by the engine once


@pytest.mark.parametrize("method", ["grid", "refine"])
def test_the_refinement_and_the_grid_are_the_same_with_one_process_and_with_many(method):
    one, many = _search(method, 1, hi=9, n=81), _search(method, 4, hi=9, n=81)
    assert key(one) == key(many) and one.best.params == many.best.params == {"a": 2, "b": 3}
    assert not multiprocessing.active_children()


def test_c10_a_stop_in_the_middle_of_a_parallel_tpe_ends_the_pool_and_keeps_what_was_done():
    pytest.importorskip("optuna")
    ledger, slow = FakeLedger(), gridpool.bowl_score(2.0, 3.0, pause=0.3)
    stopper = _stop_later("alpha", 1.5)
    with pytest.raises(SearchCancelled):
        optimize.search(support.spec(strategy_id="alpha"), space(10), method="tpe", n_trials=80, objective="x", presweep=False, evaluate=slow, ledger=ledger, workers=3)
    stopper.join()
    done = [tuple(sorted(row[3].items())) for row in ledger.rows]
    assert 0 < len(done) < 80 and len(done) == len(set(done)) and not multiprocessing.active_children()      # what was done is in the book, none twice
