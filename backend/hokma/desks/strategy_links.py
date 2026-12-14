"""The strategies a desk uses (1.5.0, task 3466, SPEC-033): the real link between a desk and the exact versions of the Strategies module.

The owner picks them in the desk, one or many, from the same tree of the module; the link is the registry id of the version (the table desk_strategy_versions), never a name.
Turning one on or off is the owner's decision alone: the routes of this module are the screen's, the agents have no write on the table. The tree reads this table to say "Encendida"
and to refuse the deletion of a version that a desk uses. Nothing here touches the guards of real money (stop and daily cap before an order, the owner's confirmation in the writes).
"""
from __future__ import annotations

from typing import Any

from hokma.db import Database, get_database
from hokma.desks.errors import DeskError
from hokma.factory.user_rules import APPROVED


def _db(db: Database | None) -> Database:
    return db or get_database()


_USABLE = ("SELECT uv.registry_id, uv.version AS shown, uv.status, r.bank_id, b.title FROM user_rule_versions uv JOIN user_rules r ON r.id = uv.rule_id JOIN strategy_bank b ON b.id = r.bank_id "
           "JOIN strategy_bank_versions bv ON bv.strategy_id = uv.registry_id WHERE uv.registry_id = :r AND b.deleted_at IS NULL AND bv.deleted_at IS NULL")


def _desk(s: Any, desk_id: int) -> None:
    if s.one("SELECT id FROM desks WHERE id = :i", {"i": desk_id}) is None:
        raise DeskError("not_found", 404)


def of_desk(desk_id: int, db: Database | None = None) -> list[dict[str, Any]]:
    """The versions the desk uses, with the name the owner sees ("Name v2"), in the order they were turned on."""
    with _db(db).read() as u:
        s = u.session
        _desk(s, desk_id)
        rows = s.query("SELECT d.registry_id, d.added_at, d.added_by, uv.version AS shown, uv.status, r.bank_id, b.title FROM desk_strategy_versions d JOIN user_rule_versions uv ON uv.registry_id = d.registry_id "
                       "JOIN user_rules r ON r.id = uv.rule_id JOIN strategy_bank b ON b.id = r.bank_id WHERE d.desk_id = :d ORDER BY d.added_at, d.registry_id", {"d": desk_id})
    return [{"registry_id": r["registry_id"], "bank_id": int(r["bank_id"]), "version": int(r["shown"]), "display_name": f"{r['title']} v{int(r['shown'])}", "added_at": str(r["added_at"]),
             "added_by": r["added_by"], "usable": r["status"] in APPROVED} for r in rows]


def set_enabled(desk_id: int, registry_id: Any, enabled: Any, db: Database | None = None) -> dict[str, Any]:
    """Turn a version on or off in a desk. Only a version that runs (generated) and is not deleted can be turned on; turning off is always allowed and idempotent."""
    if not isinstance(registry_id, str) or not 1 <= len(registry_id) <= 80:
        raise DeskError("strategy_version_unavailable", 404)
    if not isinstance(enabled, bool):
        raise DeskError("bad_status", 400)
    with _db(db).write() as u:
        s = u.session
        _desk(s, desk_id)
        if enabled:
            row = s.one(_USABLE, {"r": registry_id})
            if row is None or row["status"] not in APPROVED:
                raise DeskError("strategy_version_unavailable", 409)
            if s.one("SELECT 1 AS x FROM desk_strategy_versions WHERE desk_id = :d AND registry_id = :r", {"d": desk_id, "r": registry_id}) is None:
                s.insert_row("desk_strategy_versions", {"desk_id": desk_id, "registry_id": registry_id, "added_by": "owner"})
        else:
            s.execute("DELETE FROM desk_strategy_versions WHERE desk_id = :d AND registry_id = :r", {"d": desk_id, "r": registry_id})
    if not enabled:
        from hokma.desks import strategy_runs

        strategy_runs.turn_off_all(desk_id, registry_id, db=_db(db))          # a version that is not linked any more does not run live: its loops stop (the position stays where it is)
    return {"registry_id": registry_id, "enabled": enabled}
