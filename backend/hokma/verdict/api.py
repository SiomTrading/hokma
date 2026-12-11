"""HTTP surface of the screen Backtest (SPEC-032, section 12). Every route needs the session token (X-Hokma-Token or ?token=). The ones that write need, besides,
the confirmation that only the owner's open tab holds (X-Hokma-Owner, `session.owner_matches`): without it they answer 403 `owner_confirmation_required`.
"Evaluate" is the exception: the creator may also ask for it through the tools, so it asks for no confirmation; it goes to the queue of the service and answers with
a job id (`GET /jobs/{id}` says how far it is, and the verdict of the version carries `evaluating` while it runs).

The shapes are the ones of `dashboard/src/screens/backtest/types.ts`. A failure answers `{"detail": {"code", "message"}}`, with `reason` next to it for a line that has no
limits (code `bad_input`, reason `no_thresholds`). The verdict never stops anything: it is shown, and nothing here reads it to refuse an action. The routes with a fixed
word come before the ones with ids, because a path is matched in the order it was declared.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from hokma.core import session
from hokma.factory import library_catalog, questions, thresholds
from hokma.factory import verdict as factory_verdict
from hokma.i18n import t
from hokma.status.auth import require_token
from hokma.verdict import panel_lists, service

OWNER = "owner"
CHAT_AGENT, CHAT_MODEL = "hokma", "sonnet"                     # the chat of the panel Backtest is the main agent, who has the tools `backtest_result` and `backtest_status`
REPORT_HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:", "X-Content-Type-Options": "nosniff",
                  "Cache-Control": "no-store"}
HEATMAP_LAYOUT = {"cell": 48, "left": 76, "top": 28, "gap": 8, "bottom": 38}       # the geometry of surface.Heatmap.svg; a test compares it with a real svg
FINISHED = ("done", "account_blown")


def _body(status: int, code: str, message: str, reason: str | None = None) -> JSONResponse:
    detail = {"code": code, "message": message, **({"reason": reason} if reason else {})}
    return JSONResponse({"detail": detail}, status_code=status)


class Missing(Exception):
    """A thing of the service that is not there. `code` is the stable code of the route: no_run, no_verdict, no_optimization, no_job."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class VerdictRoute(APIRoute):
    """Gives every known failure of the modules its status and its stable code. Anything else is a bug and stays one."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await original(request)
            except HTTPException:
                raise
            except Missing as exc:
                return _body(404, exc.code, str(exc))
            except service.Busy as exc:
                return _body(503, "unavailable", str(exc))
            except Exception as exc:                                # noqa: BLE001 - an exception that is not a known failure is raised again
                found = service.failure_of(exc)
                if found is None:
                    raise
                return _body(found.status, found.http_code, found.message, found.reason)

        return handler


router = APIRouter(route_class=VerdictRoute, dependencies=[Depends(require_token)])


def owner_required(x_hokma_owner: str = Header(default="")) -> None:
    """The second layer after the token: the confirmation that only the open tab of the owner holds."""
    if not session.owner_matches(x_hokma_owner):
        raise HTTPException(403, detail={"code": "owner_confirmation_required", "message": t("permissions.err.owner_confirmation_required")})


ASOWNER = [Depends(owner_required)]


def _services() -> Any:
    from hokma.kit import backtest_tools

    return backtest_tools.services()


def _language(request: Request) -> str:
    return service.language_of(request.headers.get("accept-language"))


def _run_row(db: Any, run_id: int, kind: str, *, missing: str = "no_run", finished: tuple[str, ...] = FINISHED) -> dict[str, Any]:
    with db.read() as u:
        row = u.session.one("SELECT id, kind, status, strategy_id, strategy_version, spec_json, data_hash, summary_json FROM backtest_runs WHERE id = :i", {"i": run_id})
    if row is None or row["kind"] != kind or row["status"] not in finished:
        raise Missing(missing, f"there is no finished {kind} with the id {run_id}")
    return dict(row)


# ---- bodies ---------------------------------------------------------------------------------------------------------------------------

class ExcludeBody(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=30)
    reason: str | None = Field(default=None, max_length=500)


class IncludeBody(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=30)


class RecomputeBody(BaseModel):
    cause: str = Field(max_length=20)


class AnswerItem(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    value: str = Field(min_length=1, max_length=10)
    note: str | None = Field(default=None, max_length=1000)


class AnswersBody(BaseModel):
    answers: list[AnswerItem] = Field(min_length=1, max_length=40)


class ThresholdsBody(BaseModel):
    values: dict[str, Any] = Field(max_length=40)
    reason: str | None = Field(default=None, max_length=500)


class RunBody(BaseModel):
    """The arguments of the tool `backtest_run` that the panel Configuration sends (SPEC-064 A2). The rest of the tool (fill rules) keeps its defaults; the slippage in ticks is chosen in each run."""
    strategy_id: str = Field(min_length=1, max_length=80)
    version: int = Field(ge=1, le=100_000)
    instruments: list[str] = Field(min_length=1, max_length=1)
    bar: str = Field(min_length=1, max_length=8)
    start: str = Field(min_length=1, max_length=40)
    end: str = Field(min_length=1, max_length=40)
    capital_usd: float | str
    fee_table: str = Field(min_length=1, max_length=40)
    params: dict[str, Any] | None = Field(default=None, max_length=32)
    data_source: str | None = Field(default=None, max_length=40)       # the one source of the bars (task 3447); none is the chain of the chart
    slippage_ticks: int | None = Field(default=None, ge=0, le=100)     # ticks of slippage against the trader on every market and stop fill; zero is allowed, none keeps the default (1)
    run_token: str | None = Field(default=None, max_length=64)         # the id that the panel gives this run: the lines of its log carry it, so the screen shows the lines of its own run (1.8.6)


class OptimizeBody(RunBody):
    """A2 plus the axes of the grid (SPEC-064 A3). The method is the grid and the objective the net result: the other methods stay in the chat."""
    space: dict[str, Any]


# ---- lists, the library and the limits ------------------------------------------------------------------------------------------------------

_LAST_RUNS = ("SELECT r.id AS run_id, r.strategy_id, r.strategy_version, r.spec_json FROM backtest_runs r JOIN (SELECT MAX(id) AS last FROM backtest_runs WHERE kind = 'run' "
              "AND status IN ('done', 'account_blown') AND parent_id IS NULL AND strategy_id IS NOT NULL AND strategy_version IS NOT NULL "
              "GROUP BY strategy_id, strategy_version) g ON g.last = r.id ORDER BY r.strategy_id, r.strategy_version")
_LAST_VERDICTS = ("SELECT v.id, v.strategy_id, v.strategy_version, v.verdict, v.created_at FROM strategy_verdicts v "
                  "JOIN (SELECT MAX(id) AS last FROM strategy_verdicts GROUP BY strategy_id, strategy_version) g ON g.last = v.id")


def _config_of(spec: dict[str, Any]) -> dict[str, Any]:
    """What the panel Configuration shows first for a version: the setup of its last run (SPEC-064 2.1)."""
    return {"instruments": spec["instruments"], "bar": spec["bar"], "start": spec["start"], "end": spec["end"], "capital_usd": spec["capital_usd"],
            "fee_table": spec["costs"]["fee_table"], "params": spec["params"], "data_source": spec.get("data_source"),
            "slippage_ticks": spec["costs"].get("slippage_ticks")}


@router.get("/api/verdict/strategies")
def strategies() -> list[dict[str, Any]]:
    """The versions of strategies that have a finished run, with the last verdict of each (null when it has none) , the id of their last run (`run_id`) and its setup (`config`)."""
    db = _services().database()
    with db.read() as u:
        runs = u.session.query(_LAST_RUNS, {})
        seen = {(r["strategy_id"], int(r["strategy_version"])): r for r in u.session.query(_LAST_VERDICTS, {})}
    out = []
    for run in runs:
        last = seen.get((run["strategy_id"], int(run["strategy_version"])))
        spec = json.loads(run["spec_json"])
        out.append({"strategy_id": run["strategy_id"], "version": int(run["strategy_version"]), "line": spec["line"], "run_id": int(run["run_id"]), "config": _config_of(spec),
                    "verdict": None if last is None else last["verdict"], "verdict_id": None if last is None else int(last["id"]),
                    "evaluated_at": None if last is None else service.iso(service.moment(last["created_at"]))})
    return out


@router.get("/api/verdict/strategies/{strategy_id}/params")
def strategy_params(strategy_id: str) -> list[dict[str, Any]]:
    """The PARAMS of a strategy written in pandas as the axes of the panel Configuration: name, kind, low, high, step, choices and the default value. A strategy that is not of
    that flow has none: `[]` (SPEC-064 A1)."""
    from hokma.factory import pandas_flow

    found = pandas_flow.axes_for(strategy_id)
    if found is None:
        return []
    defaults = pandas_flow.defaults_for(strategy_id)
    return [{**axis.to_dict(), "default": defaults.get(axis.name)} for axis in found]


@router.get("/api/verdict/fee-tables")
def fee_tables(request: Request) -> list[dict[str, Any]]:
    """Every commission table for the list of the panel: its file name (`id`, what a run sends as `fee_table`), the readable name of the broker and the first sentence of its
    reference. Read only (task 3447)."""
    return panel_lists.fee_tables(_language(request))


@router.get("/api/verdict/data-sources")
def data_sources_list() -> list[dict[str, Any]]:
    """The sources of bars the owner can pick for a run, the one in use today first (task 3447)."""
    return panel_lists.data_sources()


def _check_source(chosen: str | None) -> None:
    """A source that is not in the list is refused before anything runs: the run uses the one that was asked, or it does not run (task 3447)."""
    if chosen and chosen not in {item["id"] for item in panel_lists.data_sources()}:
        from hokma.kit.tool_registry import ToolError

        raise ToolError("bad_input", f"data_source_not_connected: {chosen!r} is not a source connected now; pick one of the list")


@router.get("/api/verdict/data-range")
def data_range(source: str = Query(max_length=40), instrument: str = Query(max_length=60)) -> dict[str, Any]:
    """The dates that a source holds for an instrument, so the panel can show them and a run asked outside them is brought inside (1.8.6). Only NinjaTrader 8 saved data know their
    range; any other source answers `known: false`."""
    from hokma.data import nt8_history

    if source != nt8_history.NT8_SOURCE:
        return {"known": False, "source": source, "instrument": instrument, "first": None, "last": None, "contracts": []}
    found = nt8_history.range_of(instrument)
    if found is None:
        return {"known": True, "source": source, "instrument": instrument, "first": None, "last": None, "contracts": []}
    return {"known": True, "source": source, "instrument": instrument, **found}


@router.get("/api/verdict/log")
def run_log(request: Request, after: int = Query(default=0, ge=0), token: str | None = Query(default=None, max_length=64)) -> dict[str, Any]:
    """The lines of the log of the panel (what a run or an optimization did, with the cause of any failure) after the line `after`; the ones of `token` when it is given."""
    from hokma.backtest import runlog

    lines = runlog.since(after, token, _language(request))
    return {"lines": lines, "last": lines[-1]["seq"] if lines else after}


@router.get("/api/verdict/log/file")
def run_log_file(tail: int = Query(default=2000, ge=1, le=20000)) -> dict[str, Any]:
    """Where the independent log is and its last lines (to copy or send)."""
    from hokma.backtest import runlog

    path = runlog.log_path()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-tail:]
    except OSError:
        lines = []
    return {"path": str(path), "lines": lines}


@router.get("/api/verdict/library")
def library(kind: str | None = Query(default=None, max_length=20), status: str | None = Query(default=None, max_length=20)) -> list[dict[str, Any]]:
    return [item.as_dict() for item in library_catalog.catalog(kind=kind, status=status, db=_services().database())]


@router.get("/api/verdict/thresholds/{line}")
def thresholds_now(line: str) -> dict[str, Any]:
    return service.threshold_dict(thresholds.current(line, db=_services().database()))


@router.get("/api/verdict/thresholds/{line}/history")
def thresholds_history(line: str) -> list[dict[str, Any]]:
    return [service.threshold_dict(s) for s in thresholds.history(line, db=_services().database())]


@router.put("/api/verdict/thresholds/{line}", dependencies=ASOWNER)
def thresholds_save(line: str, body: ThresholdsBody) -> dict[str, Any]:
    return service.threshold_dict(thresholds.save(line, body.values, reason=body.reason, actor=OWNER, db=_services().database()))


@router.post("/api/verdict/thresholds/{line}/restore/{set_id}", dependencies=ASOWNER)
def thresholds_restore(line: str, set_id: int) -> dict[str, Any]:
    return service.threshold_dict(thresholds.restore(line, set_id, actor=OWNER, db=_services().database()))


@router.post("/api/verdict/thresholds/{line}/copy-from/{source}", dependencies=ASOWNER)
def thresholds_copy(line: str, source: str) -> dict[str, Any]:
    return service.threshold_dict(thresholds.copy_line(line, source, actor=OWNER, db=_services().database()))


@router.get("/api/verdict/jobs/{job_id}")
def job(job_id: int) -> dict[str, Any]:
    found = service.BOARD.get(job_id)
    if found is None:
        raise Missing("no_job", f"there is no evaluation with the id {job_id}")
    return found.to_dict()


# ---- what the runs saved ----------------------------------------------------------------------------------------------------------------------

@router.get("/api/verdict/runs/{run_id}/report")
def report(run_id: int) -> Response:
    """The HTML report of a run, with every text escaped and no resource or script; the header keeps a browser from loading anything else."""
    from hokma.backtest import results, walkforward

    svc = _services()
    row = _run_row(svc.database(), run_id, "run")
    found = walkforward.load_result(svc.database(), run_id, curve_dir=svc.curves())
    html = results.report_html(found, title=f"{row['strategy_id']} version {row['strategy_version']} run {run_id}")
    return Response(html, media_type="text/html", headers=REPORT_HEADERS)


@router.get("/api/verdict/runs/{run_id}/summary")
def summary(run_id: int) -> dict[str, Any]:
    """The summary that `results.record_result` saved with the run: costs, ambiguous bars, statistics and warnings (no trades, no curve)."""
    return json.loads(_run_row(_services().database(), run_id, "run")["summary_json"])


def _dates(row: dict[str, Any], body: dict[str, Any]) -> None:
    """Dates for the rows of each window, read from the bars the walk forward was made on. Left out when those bars cannot be read or are not the same ones."""
    from hokma.backtest import runner
    from hokma.backtest.runner import StageError
    from hokma.backtest.spec import SpecError

    try:
        data = _services().load(runner.spec_from_canonical(json.loads(row["spec_json"])))
    except (StageError, SpecError, ValueError, LookupError, OSError):
        return
    if data.data_hash != row["data_hash"]:
        return
    bars = data.bars

    def day(i: int) -> str:
        return bars[i].ts.date().isoformat()

    for w in body["windows"]:
        first, end = w["train"]
        if 0 <= first < end <= len(bars) and all(0 <= a < b <= len(bars) for a, b in w["test_blocks"]):
            w["train_dates"] = [day(first), day(end - 1)]
            w["test_dates"] = [[day(a), day(b - 1)] for a, b in w["test_blocks"]]


MAX_TRADE_ROWS = 20_000                                     # the safety cap of the tab Operaciones: past it the answer says `truncated`


def _by_side(trades: Any) -> dict[str, Any]:
    """The statistics of the trades of each side: the ones of `results.summary` (`metrics.trade_stats`) over the closed trades of that side, null when it has none."""
    from hokma.backtest import results
    from hokma.quant.metrics import trades as trade_metrics

    def block(items: list[Any]) -> dict[str, Any] | None:
        rows = results.trade_rows(items)
        return trade_metrics.trade_stats(rows).to_dict()["value"] if rows else None

    return {"all": block(list(trades)), "long": block([t for t in trades if t.side == "long"]), "short": block([t for t in trades if t.side == "short"])}


def _deepest_fall(values: list[str]) -> str:
    """The deepest fall of an equity curve in USD, as a number at or below zero: the lowest value of (curve minus its own highest point so far)."""
    peak, lowest = None, Decimal(0)
    for text in values:
        value = Decimal(text)
        peak = value if peak is None or value > peak else peak
        lowest = min(lowest, value - peak)
    return format(lowest, "f")


@router.get("/api/verdict/runs/{run_id}/trades")
def trades_of(run_id: int) -> dict[str, Any]:
    """What the Trades, Chart and Summary tabs read of a finished run: its trades (as `results.to_dict` writes them), its equity curve, the statistics of all, long and
    short trades and the deepest fall in USD of the curve (SPEC-064 A4)."""
    from hokma.backtest import results, walkforward

    svc = _services()
    row = _run_row(svc.database(), run_id, "run")
    found = walkforward.load_result(svc.database(), run_id, curve_dir=svc.curves())
    saved = results.to_dict(found)
    return {"run_id": run_id, "spec": _config_of(json.loads(row["spec_json"])), "trades": saved["trades"][:MAX_TRADE_ROWS], "truncated": len(saved["trades"]) > MAX_TRADE_ROWS, "equity": saved["equity"],
            "by_side": _by_side(found.trades), "max_drawdown_usd": _deepest_fall(saved["equity"]["equity_usd"])}


@router.get("/api/verdict/runs/{run_id}/walkforward")
def walkforward_saved(run_id: int) -> dict[str, Any]:
    """The walk forward saved with its id (`runs.walkforward` of the verdict): `WalkForwardResult.to_dict()` with its own id and, when the bars can be read, the dates."""
    row = _run_row(_services().database(), run_id, "walkforward")
    body = json.loads(row["summary_json"])["result"]
    body["run_id"] = int(row["id"])
    _dates(row, body)
    return body


@router.get("/api/verdict/runs/{run_id}/montecarlo")
def montecarlo_saved(run_id: int) -> dict[str, Any]:
    """The Monte Carlo saved with its id (`runs.montecarlo` of the verdict)."""
    return json.loads(_run_row(_services().database(), run_id, "montecarlo")["summary_json"])


@router.post("/api/verdict/runs/{run_id}/montecarlo", dependencies=ASOWNER)
def montecarlo_run(run_id: int) -> dict[str, Any]:
    """Run the Monte Carlo of a run with the defaults of H4 (a bootstrap of its daily returns: `runs` and `seed` of `quant.metrics.montecarlo`). The result is saved by
    the service as a child of the run; the next evaluation of the version finds it."""
    from hokma import backtest
    from hokma.quant.metrics import montecarlo

    svc = _services()
    _run_row(svc.database(), run_id, "run")
    return backtest.monte_carlo(run_id, n=montecarlo.DEFAULT_RUNS, method="bootstrap", seed=montecarlo.DEFAULT_SEED, services=svc).to_dict()


@router.get("/api/verdict/optimizations/{opt_id}/heatmap")
def heatmap(opt_id: int, x: str | None = Query(default=None, max_length=48), y: str | None = Query(default=None, max_length=48),
            metric: str | None = Query(default=None, max_length=48)) -> dict[str, Any]:
    """The map of an optimization over two parameters: the SVG of `surface.heatmap` (an image for the screen, never HTML), its cells and the facts of the search.
    Without `x` and `y` the first two parameters are used. A part of the analysis that cannot be computed (the groups of the plateaus need the portfolio module)
    comes back as the warning `analysis_part_missing:{part}`; the map is still drawn."""
    from hokma.backtest import optimize, surface

    db = _services().database()
    _run_row(db, opt_id, "optimize", missing="no_optimization", finished=("done",))
    found = optimize.load(db, opt_id)
    names = list(found.space.names)
    x = x or next((n for n in names if n != y), None)
    y = y or next((n for n in names if n != x), None)
    drawn = surface.heatmap(found, x, y, metric=metric)
    analysis = surface.analyze_result(found, opt_id=opt_id)
    return {"svg": drawn.svg(), "heatmap": drawn.to_dict(), "axes": [{"name": a.name, "kind": a.kind} for a in found.space.axes],
            "best": None if found.best is None else {"params": dict(found.best.params), "objective": found.best.objective}, "n_trials": found.n_trials,
            "failed": sum(1 for trial in found.trials if trial.status == "failed"), "cache_hits": found.cache_hits, "edge_of_space": list(found.edge_of_space),
            "warnings": list(dict.fromkeys([*found.warnings, *analysis.warnings])), "layout": HEATMAP_LAYOUT}


@router.get("/api/verdict/optimizations/{opt_id}/trials")
def trials_of(opt_id: int) -> dict[str, Any]:
    """Every trial of an optimization, one row each (`Trial.to_dict`: params, status, objective, run_id, source, error), with its axes and objective. The trials of the quick
    sweep carry `run_id` null: they have no saved run (SPEC-064 A6)."""
    from hokma.backtest import optimize

    db = _services().database()
    _run_row(db, opt_id, "optimize", missing="no_optimization", finished=("done",))
    found = optimize.load(db, opt_id)
    return {"opt_id": opt_id, "objective": found.objective, "axes": [axis.to_dict() for axis in found.space.axes], "trials": [t.to_dict() for t in found.trials],
            "best": None if found.best is None else found.trials.index(found.best)}


# ---- the panel Configuration: run and optimize (SPEC-064 A2 and A3) ----------------------------------------------------------------------------------

def _fresh_args(body: RunBody) -> dict[str, Any]:
    """The arguments of `backtest_run` with the end of the data fixed: a day without time counts whole (it ends at the start of the next day) and never goes past now."""
    from hokma.kit import backtest_tools

    args = body.model_dump(exclude={"space", "run_token"})
    if args.get("slippage_ticks") is None:
        args.pop("slippage_ticks", None)
    now = datetime.now(timezone.utc)
    end = backtest_tools._when(args["end"], "end")
    if len(args["end"].strip()) <= 10:
        end += timedelta(days=1)
    args["end"] = min(end, now).isoformat()
    _fit_range(args)
    return args


def _fit_range(args: dict[str, Any]) -> None:
    """A range outside the dates that NinjaTrader 8 saved is brought inside them, and the log says it: a run never stops for the dates (1.8.6). Any other source keeps its range."""
    from hokma.backtest import runlog
    from hokma.data import nt8_history

    if args.get("data_source") != nt8_history.NT8_SOURCE:
        return
    found = nt8_history.range_of(args["instruments"][0])
    if found is None or found["first"] is None:
        return
    from hokma.kit import backtest_tools

    start, end = backtest_tools._when(args["start"], "start"), backtest_tools._when(args["end"], "end")
    new_start, new_end, notes = nt8_history.effective_range(found["first"], found["last"], start, end)
    for es, en in notes:
        runlog.add(es, en, level="warn")
    args["start"], args["end"] = new_start.isoformat(), new_end.isoformat()


def _begin(body: RunBody, what_es: str, what_en: str) -> None:
    from hokma.backtest import runlog

    runlog.begin(body.run_token)
    runlog.to_file("info", f"REQUEST {what_en} " + json.dumps(body.model_dump(exclude={"run_token"}), default=str), body.run_token)
    runlog.add(f"{what_es}: {body.strategy_id} v{body.version}, {', '.join(body.instruments)}, barras de {body.bar}, del {body.start} al {body.end}, fuente {body.data_source or 'por defecto'}, "
               f"capital {body.capital_usd}.", f"{what_en}: {body.strategy_id} v{body.version}, {', '.join(body.instruments)}, {body.bar} bars, from {body.start} to {body.end}, source {body.data_source or 'default'}, "
               f"capital {body.capital_usd}.")


def _failure_line(exc: Exception) -> None:
    """The log line of an exception that stopped a run: the cause in words, never a bare code."""
    from hokma.backtest import runlog

    runlog.error_trace(exc)
    found = service.failure_of(exc)
    code, message = (found.http_code, found.message) if found is not None else (type(exc).__name__, str(exc))
    es, en = runlog.explain(code, message)
    runlog.add(es, en, level="error")


@router.post("/api/verdict/run", dependencies=ASOWNER)
def run_now(body: RunBody) -> dict[str, Any]:
    """A NEW backtest with the setup of the panel. What the market chain kept for those symbols is dropped first, so the data are asked again to the provider and reach the
    end that was asked for. The answer is the one of the tool `backtest_run`; the screen evaluates that run next (SPEC-064 A2)."""
    from hokma.kit import backtest_tools

    from hokma.backtest import runlog

    _check_source(body.data_source)
    _begin(body, "Backtest", "Backtest")
    try:
        args = _fresh_args(body)
        backtest_tools._drop_market_cache(backtest_tools.build_spec(args))
        started = time.monotonic()
        result = backtest_tools._run(**args)
        seconds = time.monotonic() - started
        if result["status"] == "account_blown":
            runlog.add("La cuenta llegó a cero en este backtest: los resultados se muestran, pero una corrida así no se puede evaluar.", "The account went to zero in this backtest: the results are shown, but a run like that cannot be evaluated.", level="warn")
        if result["status"] in FINISHED:
            runlog.add(f"Backtest {result['run_id']} terminado en {seconds:.1f} s: {result['trades']} operaciones, resultado {result['realized_pnl_usd']} USD, costos {sum(float(v) for v in result['costs_usd'].values()):.2f} USD.",
                       f"Backtest {result['run_id']} done in {seconds:.1f} s: {result['trades']} trades, result {result['realized_pnl_usd']} USD, costs {sum(float(v) for v in result['costs_usd'].values()):.2f} USD.")
        else:
            result = {**result, "message": runlog.last_error(body.run_token) or "run_failed"}
        return result
    except Exception as exc:                                    # noqa: BLE001 - the cause goes to the log, and the error goes on as it was
        _failure_line(exc)
        raise
    finally:
        runlog.end()


# What the last grid of each strategy ended with, so a screen that was closed or reloaded while the grid ran finds its result (task 3435, bug 1310). In memory: a restart of Hokma forgets it,
# and then the screen simply shows what the saved runs say.
_LAST_SEARCH: dict[str, dict[str, Any]] = {}


def _finish_search(strategy_id: str, token: str | None, status: str, **extra: Any) -> None:
    _LAST_SEARCH[strategy_id] = {"run_id": token, "status": status, "at": time.time(), **extra}
    while len(_LAST_SEARCH) > 50:
        _LAST_SEARCH.pop(next(iter(_LAST_SEARCH)))


@router.get("/api/verdict/progress/{strategy_id}")
def search_progress(strategy_id: str, run_id: str | None = Query(default=None, max_length=80)) -> dict[str, Any]:
    """How far the grid of a strategy has gone, whichever screen started it: {running, run_id, done, total, seconds, cancelling, last}. `run_id` is the token of the press of Run (the
    most recent grid of the strategy when it is not given); `last` is how the last grid of the strategy ended ({run_id, status: done|cancelled|failed, optimization_id, best, message}) or null.
    The panel reads it to show "Optimizando 12 de 81", and to build that state again when it is opened while a grid is running."""
    from hokma.backtest import optimize

    found = optimize.progress_of(strategy_id, run_id)
    return {"running": found is not None, **(found or {"run_id": None, "done": 0, "total": 0, "seconds": 0, "cancelling": False}), "last": _LAST_SEARCH.get(strategy_id)}


@router.post("/api/verdict/cancel/{strategy_id}", dependencies=ASOWNER)
def search_cancel(strategy_id: str, run_id: str | None = Query(default=None, max_length=80)) -> dict[str, Any]:
    """Stop the grid of a strategy (the one of `run_id` when it is given) before its next point; what it ran stays in the ledger and the open POST answers 409 `cancelled`."""
    from hokma.backtest import optimize

    return {"cancelled": optimize.cancel_search(strategy_id, run_id)}


@router.post("/api/verdict/optimize", dependencies=ASOWNER)
def optimize_now(body: OptimizeBody) -> dict[str, Any]:
    """A grid over the axes of the panel, scored by the net result, with fresh data like `run_now`. The answer is the one of the tool `backtest_optimize`: the id of the
    optimization and its `best` point (SPEC-064 A3)."""
    from hokma.kit import backtest_tools

    from hokma.backtest import optimize as search_state, runlog
    from hokma.backtest.optimize import SearchCancelled

    _check_source(body.data_source)
    _begin(body, "Optimización", "Optimization")
    if body.run_token:
        search_state.open_search(body.strategy_id, body.run_token)       # open for the screens from now on: the data take minutes to load
    try:
        args = _fresh_args(body)
        backtest_tools._drop_market_cache(backtest_tools.build_spec(args))
        started = time.monotonic()
        found = backtest_tools._optimize(**args, space=body.space, method="grid", objective="net_pnl", n_trials=backtest_tools.build_space(body.space).size)
        best = found.get("best") or {}
        runlog.add(f"Optimización {found['run_id']} terminada en {time.monotonic() - started:.1f} s: {found['trials_run']} combinaciones, {found['failed_trials']} con error. Mejor: {best.get('params')}.",
                   f"Optimization {found['run_id']} done in {time.monotonic() - started:.1f} s: {found['trials_run']} combinations, {found['failed_trials']} with an error. Best: {best.get('params')}.")
        _finish_search(body.strategy_id, body.run_token, "done", optimization_id=found["run_id"], best=best.get("params"))
        return found
    except SearchCancelled as exc:
        runlog.add("La optimización se detuvo a pedido tuyo.", "The optimization was stopped at your request.", level="warn")
        _finish_search(body.strategy_id, body.run_token, "cancelled", optimization_id=None, best=None)
        raise HTTPException(409, detail={"code": "cancelled", "message": str(exc)}) from None
    except Exception as exc:                                    # noqa: BLE001 - the cause goes to the log, and the error goes on as it was
        _failure_line(exc)
        _finish_search(body.strategy_id, body.run_token, "failed", optimization_id=None, best=None, message=(runlog.last_error(body.run_token) or str(exc))[:400])
        raise
    finally:
        if body.run_token:
            search_state.close_search(body.run_token)
        runlog.end()


# ---- one verdict: take checks out, put them back, recompute ---------------------------------------------------------------------------------------

@router.post("/api/verdict/{verdict_id}/exclude", dependencies=ASOWNER)
def exclude(verdict_id: int, body: ExcludeBody, request: Request) -> dict[str, Any]:
    svc = _services()
    return service.payload(factory_verdict.exclude(verdict_id, body.keys, reason=body.reason, actor=OWNER, db=svc.database()), language=_language(request), services=svc)


@router.post("/api/verdict/{verdict_id}/include", dependencies=ASOWNER)
def include(verdict_id: int, body: IncludeBody, request: Request) -> dict[str, Any]:
    svc = _services()
    return service.payload(factory_verdict.include(verdict_id, body.keys, actor=OWNER, db=svc.database()), language=_language(request), services=svc)


@router.post("/api/verdict/{verdict_id}/recompute", dependencies=ASOWNER)
def recompute(verdict_id: int, body: RecomputeBody, request: Request) -> dict[str, Any]:
    """The verdict again with the limits or the answers of now. A new neighbor spread can run backtests, so this can take a while."""
    svc = _services()
    return service.payload(factory_verdict.recompute(verdict_id, cause=body.cause, actor=OWNER, services=svc), language=_language(request), services=svc)  # type: ignore[arg-type]


# ---- one version of a strategy ------------------------------------------------------------------------------------------------------------------

@router.get("/api/verdict/{strategy_id}/{version}/questions")
def questions_of(strategy_id: str, version: int) -> list[dict[str, Any]]:
    return [service.question_dict(s) for s in questions.states(strategy_id, version, services=_services())]


@router.post("/api/verdict/{strategy_id}/{version}/answers", dependencies=ASOWNER)
def answer(strategy_id: str, version: int, body: AnswersBody) -> dict[str, Any]:
    """One row for each answer (the old ones stay), and the questions as they are now. Every key and value is checked before the first row is written."""
    svc = _services()
    asked = {q.key for q in questions.QUESTIONS}
    for item in body.answers:
        if item.key not in asked or item.value not in questions.ANSWERS:
            raise questions.QuestionError("bad_input", f"key is one of {', '.join(sorted(asked))} and value one of {', '.join(questions.ANSWERS)}")
    for item in body.answers:
        questions.answer(strategy_id, version, item.key, item.value, note=item.note, actor=OWNER, db=svc.database())
    return {"saved": len(body.answers), "questions": [service.question_dict(s) for s in questions.states(strategy_id, version, services=svc)]}


@router.post("/api/verdict/{strategy_id}/{version}/conversation", dependencies=ASOWNER)
def conversation(strategy_id: str, version: int) -> dict[str, Any]:
    """The chat of the panel Backtest for one version of a strategy: the open conversation of the main agent titled with that version, or a new one. Messages then go
    through the normal chat flow; no table is added, the title is the key (SPEC-064 A7)."""
    from hokma.engine.dbstore import ENGINE_NAME

    title = f"Backtest {strategy_id} v{version}"
    with _services().database().write() as u:
        found = u.session.one("SELECT id FROM conversations WHERE agent_slug = :a AND title = :t AND archived = 0 ORDER BY id LIMIT 1", {"a": CHAT_AGENT, "t": title})
        created = found is None
        if found is not None:
            conv = u.conversations.get(int(found["id"]))
        else:
            default = u.engine_connections.default()
            conv = u.conversations.create(engine=default.engine if default else ENGINE_NAME, title=title, model=CHAT_MODEL, agent_slug=CHAT_AGENT, project_mode="fixed")
            if default:
                u.engine_connections.attach(conv.id, default.id)
        return {"conversation_id": conv.id, "agent_slug": conv.agent_slug, "model": conv.model, "engine": conv.engine, "title": conv.title, "created": created}


@router.post("/api/verdict/{strategy_id}/{version}/evaluate")
def evaluate(strategy_id: str, version: int) -> JSONResponse:
    """Queue the evaluation. The answer is the id of the job; the screen asks the verdict of the version until it changes."""
    started = service.BOARD.submit(strategy_id, version, actor=OWNER, services=_services())
    return JSONResponse({"job_id": started.id, "state": started.state}, status_code=202)


@router.post("/api/verdict/{strategy_id}/{version}/rerun", dependencies=ASOWNER)
def rerun(strategy_id: str, version: int) -> JSONResponse:
    """"Evaluate again" from the screen: queue a NEW backtest of the version with the configuration of its last run (the data asked again to the provider, ending today when
    the last run ended in the past) and then its evaluation. It is the same function as the tool `backtest_run`. The answer is the id of the job, like `evaluate`."""
    started = service.BOARD.submit(strategy_id, version, actor=OWNER, services=_services(), rerun=True)
    return JSONResponse({"job_id": started.id, "state": started.state}, status_code=202)


@router.get("/api/verdict/{strategy_id}/{version}")
def latest(strategy_id: str, version: int, request: Request) -> dict[str, Any]:
    svc = _services()
    found = factory_verdict.latest(strategy_id, version, db=svc.database())
    if found is None:
        if not service.has_run(svc.database(), strategy_id, version):
            raise Missing("no_run", f"{strategy_id} version {version} has no finished run: run it first")
        raise Missing("no_verdict", f"{strategy_id} version {version} has no verdict yet: evaluate it")
    return service.payload(found, language=_language(request), services=svc)
