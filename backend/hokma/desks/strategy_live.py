"""Turn a strategy on from the global zone (task 3802, SPEC-046, Hokma 1.8.25, option A): the list of the approved versions with their live state, and the one action that composes
"link to the desk + account + live" so the owner does not have to go to the desk first.

What this module is not: a new door. It calls the same functions that the desk screen uses: strategy_links.set_enabled (the link, PUT strategy-versions) and strategy_runs.turn_on (which
binds the account, desk_strategy_accounts, and starts the engine, desk_strategy_runs). Turning off is the DELETE .../run of 1.8.23 and it does not unlink. Everything the engine sends goes
through exec.submit. The agents have no route here and no tool.

Atomic: the three steps are done in order, and if one fails what this call created is undone (the link it made, the binding it moved, the loop and the row it started), so nothing stays halfway.
"""
from __future__ import annotations

import logging
from typing import Any

from hokma.db import Database, get_database
from hokma.desks import strategy_links, strategy_runs
from hokma.desks.errors import DeskError
from hokma.factory.user_rules import APPROVED

log = logging.getLogger("hokma.desks.strategy_live")

_APPROVED_SQL = ("SELECT uv.registry_id, uv.version AS shown, uv.status, r.bank_id, b.title FROM user_rule_versions uv JOIN user_rules r ON r.id = uv.rule_id "
                 "JOIN strategy_bank b ON b.id = r.bank_id JOIN strategy_bank_versions bv ON bv.strategy_id = uv.registry_id "
                 "WHERE b.deleted_at IS NULL AND bv.deleted_at IS NULL AND uv.status IN ('generated', 'owner_reviewed') ORDER BY b.title, uv.version")


def _db(db: Database | None) -> Database:
    return db or get_database()


def overview(db: Database | None = None) -> dict[str, Any]:
    """Read only. One row per APPROVED version: its name, its live state, where it runs, and the desks and accounts where it could run."""
    from hokma.exec.live_strategy import LIVE_KINDS

    database = _db(db)
    with database.read() as u:
        versions = u.session.query(_APPROVED_SQL)
        desks = u.session.query("SELECT id, name FROM desks WHERE status = 'active' ORDER BY id")
        links = {(int(r["desk_id"]), r["registry_id"]) for r in u.session.query("SELECT desk_id, registry_id FROM desk_strategy_versions")}
    per_desk: dict[int, dict[str, Any]] = {}
    for desk in desks:
        did = int(desk["id"])
        data = strategy_runs.runs_of_desk(did, database)
        per_desk[did] = {"name": desk["name"], "accounts": [a for a in data["accounts"] if a["kind"] in LIVE_KINDS], "runs": data["runs"]}
    out = []
    for v in versions:
        rid = v["registry_id"]
        runs, live, eligible = [], [], []
        for did, info in per_desk.items():
            mine = [{**r, "desk_name": info["name"]} for r in info["runs"] if r["registry_id"] == rid]
            runs.extend(mine)
            live.extend(r for r in mine if r["state"] == "running")
            if info["accounts"]:
                eligible.append({"desk_id": did, "desk_name": info["name"], "linked": (did, rid) in links, "accounts": info["accounts"]})
        out.append({"registry_id": rid, "bank_id": int(v["bank_id"]), "version": int(v["shown"]), "display_name": f"{v['title']} v{int(v['shown'])}",
                    "state": "running" if live else "off", "live": live, "runs": runs, "desks": eligible})
    return {"strategies": out}


def _snapshot(database: Database, desk_id: int, registry_id: str, account_id: int) -> dict[str, Any]:
    with database.read() as u:
        s = u.session
        return {"linked": s.one("SELECT 1 AS x FROM desk_strategy_versions WHERE desk_id = :d AND registry_id = :r", {"d": desk_id, "r": registry_id}) is not None,
                "binding": u.broker.strategy_bindings(desk_id).get(registry_id),
                "engine": strategy_runs._engine(s, desk_id, registry_id),
                "row": s.one("SELECT state FROM desk_strategy_runs WHERE desk_id = :d AND registry_id = :r AND account_id = :a", {"d": desk_id, "r": registry_id, "a": account_id})}


def _undo(database: Database, desk_id: int, registry_id: str, account_id: int, before: dict[str, Any]) -> None:
    """Put back what this call changed. Each piece is tried alone: one that fails is logged and does not hide the others."""
    from hokma.broker import desk_accounts
    from hokma.exec import live_strategy

    def attempt(label: str, fn: Any) -> None:
        try:
            fn()
        except Exception:                                                                    # noqa: BLE001
            log.exception("the undo of %s (%s, desk %s) failed", label, registry_id, desk_id)

    if before["engine"] is None:
        def stop() -> None:
            with database.read() as u:
                left = strategy_runs._engine(u.session, desk_id, registry_id)
            if left is not None:
                live_strategy.stop(int(left["id"]), db=database)
        attempt("loop", stop)
        if before["row"] is None:
            def drop_row() -> None:
                with database.write() as u:
                    u.session.execute("DELETE FROM desk_strategy_runs WHERE desk_id = :d AND registry_id = :r AND account_id = :a", {"d": desk_id, "r": registry_id, "a": account_id})
            attempt("row", drop_row)
    def binding() -> None:
        if before["binding"] is not None:
            desk_accounts.bind_strategy(desk_id, registry_id, before["binding"], db=database)
        else:
            with database.write() as u:
                u.broker.unbind_strategy(desk_id, registry_id)
    attempt("binding", binding)
    if not before["linked"]:
        def unlink() -> None:
            with database.write() as u:                                                      # the link only: no turn_off_all, nothing else is touched
                u.session.execute("DELETE FROM desk_strategy_versions WHERE desk_id = :d AND registry_id = :r", {"d": desk_id, "r": registry_id})
        attempt("link", unlink)


def turn_on(desk_id: Any, registry_id: Any, account_id: Any, *, symbol: Any = None, bar: Any = None, contracts: Any = None, db: Database | None = None) -> dict[str, Any]:
    """Link (if it was not), bind the account and run, all or nothing. Refuses a version that is not approved and a call without an account."""
    strategy_runs._ids(desk_id, registry_id, account_id)
    database = _db(db)
    with database.read() as u:
        if u.session.one("SELECT id FROM desks WHERE id = :i", {"i": desk_id}) is None:
            raise DeskError("not_found", 404)
        version = u.session.one("SELECT status FROM user_rule_versions WHERE registry_id = :r", {"r": registry_id})
        usable = u.session.one(strategy_links._USABLE, {"r": registry_id})
    if version is None or usable is None or version["status"] not in APPROVED:
        raise DeskError("strategy_version_unavailable", 409)
    with database.read() as u:
        mine = {a["id"] for a in strategy_runs._accounts(u, desk_id)}
    if account_id not in mine:
        raise strategy_runs._refused("account_not_in_desk", "that account is not one of this desk")
    before = _snapshot(database, desk_id, registry_id, account_id)
    if before["engine"] is not None and int(before["engine"]["account_id"]) != account_id:
        raise strategy_runs._refused("already_running", "that strategy already runs in this desk on another account: turn it off there first")
    try:
        if not before["linked"]:
            strategy_links.set_enabled(desk_id, registry_id, True, db=database)
        out = strategy_runs.turn_on(desk_id, registry_id, account_id, symbol=symbol, bar=bar, contracts=contracts, db=database)
        if out.get("state") != "running":
            raise strategy_runs._refused("not_running", "the strategy did not start")
    except BaseException:
        _undo(database, desk_id, registry_id, account_id, before)
        raise
    return out
