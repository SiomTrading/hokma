"""The processes of an optimizer grid (task 3435, 1.8.8): the points of a grid run in a pool of processes, one point at a time in each.

Two ways to start the processes:

* `fork` (Linux, macOS): a child inherits the memory of the server, so the strategy and the bars are already in it and nothing travels through a pipe.
* `spawn` (Windows has no fork): a child is a new Python. Its `initializer` builds the score ONCE per process from a `Recipe` (the name of a function and its few
  arguments: the spec and the objective), which loads the bars and the strategy there. What travels through the pipe for each point is the point alone (a few numbers) and
  its answer (a number). The child is started with `sys.executable` (the runtime of Hokma), which the standard library already swaps for the base Python when it runs inside
  a venv (bpo-35797), and the module that started the server is imported again as `__mp_main__`, which Hokma allows because every entry point is behind `if __name__ == "__main__"`.

`HOKMA_GRID_START=spawn|fork` forces the way (to test spawn on Linux); `HOKMA_GRID_WORKERS` keeps the number of processes (optimize.grid_workers). If the pool cannot start (a child
dies on start, the initializer fails, the way is not available) `answers` raises `PoolFailed` and the caller goes on in this process and says so in the log. A stop asked by the
owner is checked every second and ends the pool (`terminate`).
"""
from __future__ import annotations

import multiprocessing
import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

START_ENV = "HOKMA_GRID_START"
FACTORIES = ("engine_score", "bowl_score")                            # the closed list of what a child may build its score with: the recipe names one of these, it is not a way to run any code
POLL_SECONDS = 1.0

_SCORE: Any = None                                                      # the score of this process: the parent sets it before fork, a spawned child builds it in `child_init`
_ERROR: str | None = None
_MARK: Any = None


class PoolFailed(RuntimeError):
    """The pool cannot work (does not start, a child died, a child could not build its score). Nothing of the points after the last answer was lost: the caller runs them here."""


@dataclass(frozen=True)
class Recipe:
    """How a spawned child builds its score: `factory` is one of FACTORIES, called with `args`. The arguments are small and picklable (the spec as text, the objective)."""
    factory: str
    args: tuple[Any, ...] = ()               # only str, int, float: the child unpickles them BEFORE its initializer marks it, and a Hokma class would import a sensitive module


def start_method() -> str | None:
    """"fork" where it exists, else "spawn"; `HOKMA_GRID_START` forces one of them when it is available here. None when there is neither."""
    available = multiprocessing.get_all_start_methods()
    forced = os.environ.get(START_ENV, "").strip().lower()
    if forced in ("fork", "spawn") and forced in available:
        return forced
    if "fork" in available:
        return "fork"
    return "spawn" if "spawn" in available else None


def usable(method: str | None, recipe: Recipe | None) -> bool:
    """Whether a grid can use processes: fork needs nothing, spawn needs a recipe."""
    return method == "fork" or (method == "spawn" and recipe is not None)


def _check_recipe(recipe: Recipe) -> None:
    if recipe.factory not in FACTORIES:
        raise PoolFailed(f"the recipe {recipe.factory!r} is not one of {', '.join(FACTORIES)}")


def _build(recipe: Recipe) -> Any:
    """The score of a recipe. Each factory is imported by its written name."""
    if recipe.factory == "engine_score":
        from hokma.backtest.optimize import engine_score

        return engine_score(*recipe.args)
    return bowl_score(*recipe.args)


def child_init(recipe: Recipe) -> None:
    """The `initializer` of the pool of a spawned child: mark the process, then build the score once (bars and strategy). A failure is kept, not raised: a pool whose initializer
    raises starts a new child forever; the child answers `initfail` to its first point and the parent stops the pool."""
    global _SCORE, _ERROR, _MARK
    try:
        _check_recipe(recipe)
        if multiprocessing.parent_process() is None:
            raise PoolFailed("this is not a child of a pool")
        from hokma.core import processguard

        _MARK = processguard.allow(processguard.GRID_CHILD)               # the sensitive modules (the database, the registry) load in this child, for the life of the process
        _MARK.__enter__()
        _SCORE = _build(recipe)
    except BaseException as exc:                                          # noqa: BLE001 - see the docstring
        _ERROR = f"{type(exc).__name__}: {exc}"[:500]


def run_point(point: Mapping[str, Any]) -> tuple[Any, ...]:
    """One point in a child: ("ok", objective, run id, error), ("crash", text) or ("initfail", text)."""
    if _SCORE is None:
        return ("initfail", _ERROR or "the process has no score")
    from hokma.backtest.optimize import _evaluate_point

    try:
        return ("ok", *_evaluate_point(_SCORE, point))
    except BaseException as exc:                                          # noqa: BLE001 - the parent raises it: a crash is never a failed trial
        return ("crash", f"{type(exc).__name__}: {exc}"[:500])


def _pids(pool: Any) -> frozenset[int]:
    return frozenset(p.pid for p in getattr(pool, "_pool", ()))


def answers(points: Sequence[Mapping[str, Any]], *, score: Any, recipe: Recipe | None, workers: int, method: str,
            check: Callable[[], None]) -> Iterator[tuple[Any, ...]]:
    """The answer of each point, in the order of `points`, from `workers` processes. `check()` is called every second and raises when the owner stopped the search: the pool is
    ended then and the exception goes on. Raises `PoolFailed` when the pool cannot work."""
    global _SCORE
    try:
        context = multiprocessing.get_context(method)
        if method == "fork":
            _SCORE = score                                                # the children inherit it: nothing about the data or the strategy travels through a pipe
            pool = context.Pool(min(workers, len(points)))
        else:
            if recipe is None:
                raise PoolFailed("spawn needs a recipe")
            _check_recipe(recipe)
            pool = context.Pool(min(workers, len(points)), initializer=child_init, initargs=(recipe,))
    except (OSError, ValueError, RuntimeError, ImportError, NotImplementedError) as exc:
        _SCORE = None
        raise PoolFailed(f"{type(exc).__name__}: {exc}"[:300]) from exc
    started = _pids(pool)
    try:
        stream = pool.imap(run_point, [dict(p) for p in points])
        for _ in points:
            while True:
                check()                                                   # raises SearchCancelled
                try:
                    answer = stream.next(timeout=POLL_SECONDS)
                    break
                except multiprocessing.TimeoutError:
                    if _pids(pool) != started:                            # a child died and the pool replaced it: the point it had is lost, the pool would wait for it forever
                        raise PoolFailed("a process of the pool died") from None
            if answer[0] == "initfail":
                raise PoolFailed(f"a process could not load the strategy and the bars: {answer[1]}")
            yield answer
        pool.close()
    except BaseException:
        pool.terminate()
        raise
    finally:
        pool.join()
        if method == "fork":
            _SCORE = None


def bowl_score(center_a: float, center_b: float, pause: float = 0.0) -> Callable[[Mapping[str, Any]], float]:
    """A known function for the tests of the pool: -(a - center_a)^2 - (b - center_b)^2, after `pause` seconds (a recipe needs a function that lives in the package)."""
    import time

    def score(point: Mapping[str, Any]) -> float:
        if pause:
            time.sleep(pause)
        return -((float(point["a"]) - center_a) ** 2) - ((float(point["b"]) - center_b) ** 2)
    return score
