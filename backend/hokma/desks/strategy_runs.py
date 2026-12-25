"""The on/off in live of a strategy of a desk, per account (task 3799, SPEC-044, Hokma 1.8.23): "this version of a strategy runs now on this account", the owner's switch of the screen.

What this module is: the switch and its state (the table desk_strategy_runs, one row per desk, version and account), the supervisor that re-hooks the switches after a restart and the list
the screen reads. What it is not: a second engine and a second door. The engine that decides at each closed bar is the one of 1.8.19 (hokma.exec.live_strategy: the closed bars, the strategy
over them like the backtest does, the last bar decides, at most one decision per bar) and everything it sends goes through hokma.exec.submit.submit, the one door of the orders, with its stop,
its loss of the day, its orders switch and its lock per account. This module never calls an order method of a broker: the architecture test of the one door keeps it that way.

Turning off stops the engine and leaves the position and its working orders where they are. Only the owner's box "close what is open" flattens the account, through exec.submit.flatten.
The agents have no route and no write here (the table is closed to their role).
"""
from __future__ import annotations

import json
import logging
from typing import Any

from hokma.db import Database, get_database
from hokma.desks.errors import DeskError

log = logging.getLogger("hokma.desks.strategy_runs")

DEFAULT_BAR = "5m"
STATES = ("running", "stopped", "error")


def _db(db: Database | None) -> Database:
    return db or get_database()


def _now() -> str:
    from hokma.exec import live_strategy

    return live_strategy._stamp(live_strategy._now())


def _refused(code: str, text: str, status: int = 409) -> DeskError:
    return DeskError("strategy_run_refused", status, reason=code, text=text)


def _ids(desk_id: Any, registry_id: Any, account_id: Any) -> None:
    if isinstance(desk_id, bool) or not isinstance(desk_id, int) or isinstance(account_id, bool) or not isinstance(account_id, int) or not isinstance(registry_id, str) or not 1 <= len(registry_id) <= 80:
        raise DeskError("bad_strategy_run", 400)


def _engine(s: Any, desk_id: int, registry_id: str) -> dict[str, Any] | None:
    """The engine row that runs now for this strategy in this desk (the engine keeps one per strategy and desk)."""
    return s.one("SELECT * FROM live_strategy_runs WHERE desk_id = :d AND strategy_id = :r AND status = 'running' ORDER BY id DESC", {"d": desk_id, "r": registry_id})


def _upsert(database: Database, desk_id: int, registry_id: str, account_id: int, state: str, *, by: str, reason: str | None = None, detail: str | None = None) -> None:
    """The row of the switch, created or changed. Turning on sets the start; turning off sets the stop; an error keeps both and says why."""
    now = _now()
    started = now if state == "running" else None
    stopped = now if state in ("stopped", "error") else None
    with database.write() as u:
        u.session.execute(
            "INSERT INTO desk_strategy_runs (desk_id, registry_id, account_id, state, started_at, started_by, stopped_at, stopped_reason, error_detail) "
            "VALUES (:d, :r, :a, :s, :t0, :by, :t1, :why, :err) "
            "ON CONFLICT (desk_id, registry_id, account_id) DO UPDATE SET state = :s, started_at = COALESCE(:t0, desk_strategy_runs.started_at), started_by = :by, "
            "stopped_at = :t1, stopped_reason = :why, error_detail = :err",
            {"d": desk_id, "r": registry_id, "a": account_id, "s": state, "t0": started, "by": by, "t1": stopped, "why": reason, "err": detail})


def _accounts(u: Any, desk_id: int) -> list[dict[str, Any]]:
    from hokma.broker import service

    out = []
    for account in u.broker.accounts_of_desk(desk_id):
        try:
            broker, _ = service.broker_of(u, desk_id, account.id)
        except Exception:                                                                    # noqa: BLE001  (an account whose broker cannot open is not offered)
            continue
        out.append({"id": account.id, "name": account.name, "status": account.status, "kind": broker.kind, "real": broker.kind != "sim", "orders_enabled": service.orders_enabled(broker.row)})
    return out


def _view(row: dict[str, Any] | None, engine: dict[str, Any] | None, accounts: dict[int, dict[str, Any]], *, registry_id: str, account_id: int, desk_id: int) -> dict[str, Any]:
    account = accounts.get(account_id, {})
    state = "running" if engine is not None and int(engine["account_id"]) == account_id else (row["state"] if row is not None else "stopped")
    if state == "running" and engine is None:
        state = "stopped"                                                                    # the row says it runs but the engine does not hold it: the supervisor fixes it at the next start
    view = {"desk_id": desk_id, "registry_id": registry_id, "account_id": account_id, "account_name": account.get("name"), "broker_kind": account.get("kind"), "state": state,
            "started_at": None if row is None or row["started_at"] is None else str(row["started_at"]), "stopped_at": None if row is None or row["stopped_at"] is None else str(row["stopped_at"]),
            "stopped_reason": None if row is None else row["stopped_reason"], "error_detail": None if row is None else row["error_detail"], "source": "switch" if row is not None else "chat"}
    if engine is not None and int(engine["account_id"]) == account_id:
        view.update(run_id=int(engine["id"]), bar=engine["bar"], contract_id=engine["contract_id"], last_bar_at=engine["last_bar_at"], last_event=engine["last_event"], orders_sent=int(engine["orders_sent"]))
    return view


def runs_of_desk(desk_id: int, db: Database | None = None) -> dict[str, Any]:
    """What the screen draws: the accounts of the desk (with their kind, Sim or NinjaTrader, and whether their orders switch is on) and the switches with their state."""
    database = _db(db)
    with database.read() as u:
        if u.session.one("SELECT id FROM desks WHERE id = :i", {"i": desk_id}) is None:
            raise DeskError("not_found", 404)
        accounts = _accounts(u, desk_id)
        rows = u.session.query("SELECT * FROM desk_strategy_runs WHERE desk_id = :d ORDER BY registry_id, account_id", {"d": desk_id})
        engines = u.session.query("SELECT * FROM live_strategy_runs WHERE desk_id = :d AND status = 'running' ORDER BY id", {"d": desk_id})
    by_id = {a["id"]: a for a in accounts}
    seen: set[tuple[str, int]] = set()
    runs = []
    for row in rows:
        key = (row["registry_id"], int(row["account_id"]))
        seen.add(key)
        engine = next((e for e in engines if e["strategy_id"] == key[0] and int(e["account_id"]) == key[1]), None)
        runs.append(_view(row, engine, by_id, registry_id=key[0], account_id=key[1], desk_id=desk_id))
    for engine in engines:                                                                   # a strategy the owner put live from the chat has no switch row: the screen shows it all the same
        key = (engine["strategy_id"], int(engine["account_id"]))
        if key not in seen:
            runs.append(_view(None, engine, by_id, registry_id=key[0], account_id=key[1], desk_id=desk_id))
    return {"runs": runs, "accounts": accounts}


def turn_on(desk_id: Any, registry_id: Any, account_id: Any, *, symbol: Any = None, bar: Any = None, contracts: Any = None, db: Database | None = None) -> dict[str, Any]:
    """Turn a linked version on in live on one account. Idempotent: if the triple already runs nothing is created. Refuses, with the reason, what cannot run; changes nothing then."""
    from hokma.exec import live_strategy
    from hokma.exec.live_strategy import LiveStrategyError
    from hokma.factory.user_rules import APPROVED

    _ids(desk_id, registry_id, account_id)
    database = _db(db)
    with database.read() as u:
        if u.session.one("SELECT id FROM desks WHERE id = :i", {"i": desk_id}) is None:
            raise DeskError("not_found", 404)
        if u.session.one("SELECT 1 AS x FROM desk_strategy_versions WHERE desk_id = :d AND registry_id = :r", {"d": desk_id, "r": registry_id}) is None:
            raise _refused("not_linked", "that version is not turned on in this desk: link it first (Vinculada)")
        version = u.session.one("SELECT status FROM user_rule_versions WHERE registry_id = :r", {"r": registry_id})
        if version is None or version["status"] not in APPROVED:
            raise DeskError("strategy_version_unavailable", 409)
        engine = _engine(u.session, desk_id, registry_id)
    if engine is not None:
        if int(engine["account_id"]) != account_id:
            raise _refused("already_running", "that strategy already runs in this desk on another account: turn it off there first")
        _upsert(database, desk_id, registry_id, account_id, "running", by="owner")           # already running: the same loop, no second one; the row is made right
        return _one(database, desk_id, registry_id, account_id)
    try:
        live_strategy.start(desk_id, registry_id, account_id, symbol, bar or DEFAULT_BAR, contracts=contracts, who="owner", db=database)          # no symbol or contracts: the defaults of the version, never NQ and 1
    except LiveStrategyError as exc:
        if exc.code == "already_running":                                                    # two clicks at once: the other one won, and it is the same loop
            return _one(database, desk_id, registry_id, account_id)
        raise _refused(exc.code, exc.text) from None
    try:
        _upsert(database, desk_id, registry_id, account_id, "running", by="owner")
    except Exception:
        with database.read() as u:
            left = _engine(u.session, desk_id, registry_id)
        if left is not None:
            live_strategy.stop(int(left["id"]), db=database)                                 # no switch row without its loop, and no loop without the owner's row
        raise
    return _one(database, desk_id, registry_id, account_id)


def risk_of(desk_id: Any, registry_id: Any, account_id: Any, *, symbol: Any = None, contracts: Any = None, db: Database | None = None) -> dict[str, Any]:
    """SPEC-050 R14: what one trade of this version risks with this symbol and these contracts, and the cap that applies. Read only: it writes nothing and sends nothing."""
    from hokma.exec import live_strategy
    from hokma.exec.live_strategy import LiveStrategyError

    _ids(desk_id, registry_id, account_id)
    database = _db(db)
    with database.read() as u:
        if u.session.one("SELECT id FROM desks WHERE id = :i", {"i": desk_id}) is None:
            raise DeskError("not_found", 404)
    try:
        return live_strategy.risk_preview(database, desk_id, registry_id, account_id, symbol or None, contracts)
    except LiveStrategyError as exc:
        raise _refused(exc.code, exc.text) from None


def _one(database: Database, desk_id: int, registry_id: str, account_id: int) -> dict[str, Any]:
    wanted = runs_of_desk(desk_id, database)
    return next((r for r in wanted["runs"] if r["registry_id"] == registry_id and r["account_id"] == account_id), {"desk_id": desk_id, "registry_id": registry_id, "account_id": account_id, "state": "stopped"})


def turn_off(desk_id: Any, registry_id: Any, account_id: Any, *, flatten: Any = False, db: Database | None = None) -> dict[str, Any]:
    """Turn it off: the loop stops and decides nothing more; the position and the working orders stay where they are. Turning off a run that is not running is a no-op.
    With `flatten` true (the owner's box, off by default) the account is closed after the loop has stopped: its working orders are cancelled and its positions closed under the lock."""
    from hokma.broker.service import owner_who
    from hokma.exec import live_strategy, submit
    from hokma.exec.live_strategy import LiveStrategyError

    _ids(desk_id, registry_id, account_id)
    if not isinstance(flatten, bool):
        raise DeskError("bad_strategy_run", 400)
    database = _db(db)
    with database.read() as u:
        if u.session.one("SELECT id FROM desks WHERE id = :i", {"i": desk_id}) is None:
            raise DeskError("not_found", 404)
        engine = _engine(u.session, desk_id, registry_id)
        row = u.session.one("SELECT state FROM desk_strategy_runs WHERE desk_id = :d AND registry_id = :r AND account_id = :a", {"d": desk_id, "r": registry_id, "a": account_id})
    if engine is not None and int(engine["account_id"]) == account_id:
        try:
            live_strategy.stop(int(engine["id"]), db=database)                               # first the loop: nothing new can enter while the account is closed
        except LiveStrategyError as exc:
            if exc.code != "not_running":
                raise _refused(exc.code, exc.text) from None
    if row is not None:
        _upsert(database, desk_id, registry_id, account_id, "stopped", by="owner", reason="owner_flatten" if flatten else "owner")
    out = _one(database, desk_id, registry_id, account_id)
    if flatten:
        try:
            results = submit.flatten(desk_id, reason="strategy_off", who=owner_who(), db=database, account_id=account_id)
            out["flatten"] = {"ok": True, "closed": [{"status": r.status, "code": r.code} for r in results]}
        except Exception as exc:                                                             # noqa: BLE001  (the loop is already off: say that the close did not go, never hide it)
            log.warning("the close of the account %s after turning off %s failed: %s", account_id, registry_id, type(exc).__name__)
            out["flatten"] = {"ok": False, "error": str(getattr(exc, "code", type(exc).__name__))[:120]}
    return out


def turn_off_all(desk_id: int, registry_id: str, *, db: Database | None = None) -> int:
    """Stop every account the version runs on in this desk (it is not linked any more). Never flattens. Returns how many it stopped."""
    database = _db(db)
    with database.read() as u:
        engine = _engine(u.session, desk_id, registry_id)
        rows = u.session.query("SELECT account_id FROM desk_strategy_runs WHERE desk_id = :d AND registry_id = :r AND state = 'running'", {"d": desk_id, "r": registry_id})
    accounts = {int(r["account_id"]) for r in rows} | ({int(engine["account_id"])} if engine is not None else set())
    for account_id in accounts:
        turn_off(desk_id, registry_id, account_id, flatten=False, db=database)
    return len(accounts)


# ------------------------------------------------------------------------------------------------------------------ the supervisor of the start

def _notify(database: Database, text: str) -> None:
    from hokma.exec import live

    live._notify(database, text)


def _fail(database: Database, desk_id: int, registry_id: str, account_id: int, why: str) -> None:
    """The switch could not be kept: it goes to error with the reason, the engine is stopped so that nothing is sent, and the owner is told. It never retries by itself."""
    from hokma.exec import live_strategy

    with database.read() as u:
        engine = _engine(u.session, desk_id, registry_id)
    if engine is not None:
        try:
            live_strategy.stop(int(engine["id"]), db=database)
        except Exception:                                                                    # noqa: BLE001
            log.warning("the engine of %s could not be stopped after its error", registry_id)
    _upsert(database, desk_id, registry_id, account_id, "error", by="resume", reason="resume_failed", detail=why[:400])
    _notify(database, f"Hokma: the live strategy {registry_id} (desk {desk_id}, account {account_id}) could not start again after the restart and was NOT started: {why[:200]}. Turn it on again when it is ready.")


def _healthy(database: Database, desk_id: int, account_id: int) -> str | None:
    """None when the account can take the strategy again, else the reason. The same gates that turning on checks, without touching anything."""
    from hokma.broker import service
    from hokma.broker.service import BrokerError
    from hokma.exec.live_strategy import LIVE_KINDS

    with database.read() as u:
        desk = u.desks.find(desk_id)
        if desk is None or desk.status != "active":
            return "the desk is not active"
        try:
            broker, account = service.broker_of(u, desk_id, account_id)
        except BrokerError:
            return "the account is not one of this desk any more"
        if broker.kind not in LIVE_KINDS:
            return "the account is not one that a strategy can trade"
        if account.status != "active" or not service.orders_enabled(broker.row):
            return "the orders switch of the broker is off or the account is not active"
    return None


def resume(db: Database | None = None) -> list[tuple[int, str, int, str]]:
    """At the start of the server: every switch that was running is hooked up again. The engine row survives the restart (it keeps the last bar it handled, so nothing is repeated); if
    it is missing it is created again. What cannot be hooked up goes to error, with the reason, and the owner is told. No bar that was lost is traded afterwards: the engine trades only the
    bar that has just closed. Returns (desk, version, account, state) of each switch it looked at."""
    from hokma.exec import live_strategy
    from hokma.exec.live_strategy import LiveStrategyError

    database = _db(db)
    with database.read() as u:
        rows = u.session.query("SELECT desk_id, registry_id, account_id FROM desk_strategy_runs WHERE state = 'running' ORDER BY desk_id, registry_id, account_id")
    out: list[tuple[int, str, int, str]] = []
    for row in rows:
        desk_id, registry_id, account_id = int(row["desk_id"]), row["registry_id"], int(row["account_id"])
        state = "running"
        try:
            why = _healthy(database, desk_id, account_id)
            with database.read() as u:
                engine = _engine(u.session, desk_id, registry_id)
            if why is None and engine is None:
                with database.read() as u:                                                   # the same contract, bars and parameters the loop had, from its last row; the defaults only if it never had one
                    last = u.session.one("SELECT contract_id, bar, params_json FROM live_strategy_runs WHERE desk_id = :d AND strategy_id = :s AND account_id = :a ORDER BY id DESC",
                                         {"d": desk_id, "s": registry_id, "a": account_id})
                live_strategy.start(desk_id, registry_id, account_id, None if last is None else last["contract_id"], DEFAULT_BAR if last is None else last["bar"],
                                    None if last is None else json.loads(last["params_json"] or "{}"), who="resume", db=database)
            elif why is None and int(engine["account_id"]) != account_id:
                why = "the engine of that strategy runs on another account"
            elif why is None:                                                                # R25 also for a run that already existed: its version may have been marked after it started
                problem = live_strategy.fixed_size_problem(database, engine)
                why = None if problem is None else f"fixed_size_version: {problem}"
        except LiveStrategyError as exc:
            why = f"{exc.code}: {exc.text}"
        except Exception as exc:                                                             # noqa: BLE001
            log.exception("the switch %s of the desk %s could not be resumed", registry_id, desk_id)
            why = f"{type(exc).__name__}"
        if why is not None:
            _fail(database, desk_id, registry_id, account_id, why)
            state = "error"
        out.append((desk_id, registry_id, account_id, state))
    return out
