"""The tree of the Strategies module (1.5.0, task 3466, SPEC-033): folders, names, moves and deletes of the strategies of the bank.

Folders are rows of strategy_folders. A strategy lives in one folder (strategy_bank.folder_id; empty means "Sin clasificar") and its versions live with it.
Deleting never removes a row or a file: it sets deleted_at on the strategy or the version, retires its code version (so no registry loads it) and writes an event.
A version that is on in a desk cannot be deleted: it is on when its registry id is a row of desk_strategy_versions (the real link the owner makes in the desk, by registry id; see on_desks).
"""
from __future__ import annotations

from typing import Any

from hokma.db import Database, get_database
from hokma.factory import user_rules
from hokma.factory.bank import BankError
from hokma.i18n import t

ASSET_TYPES = ("futures", "options", "stocks", "etf", "forex", "crypto", "other")
MAX_FOLDER = 80
MAX_TITLE = 160
CHAT_AGENT, CHAT_MODEL = "hokma", "sonnet"            # the same main agent that answers the chat of the Backtest
ROOT = object()                                    # "to the root" in a move; None means "leave as it is"


def _db(db: Database | None) -> Database:
    return db or get_database()


# The versions a strategy of the bank shows: the ones that have something to run. The first version of the bank of a strategy made by the creator is the idea (no strategy_id)
# that the code answers, so the number the owner sees is the one of the code (u_str004_v3 is v3), which never goes back when a version is deleted.
RUNNABLE = ("SELECT v.id, v.bank_id, v.version AS bank_version, v.strategy_id, v.spec_version, COALESCE(uv.version, v.version) AS shown "
            "FROM strategy_bank_versions v LEFT JOIN user_rule_versions uv ON uv.registry_id = v.strategy_id AND v.strategy_id IS NOT NULL")


def _shown(row: Any) -> int:
    return int(row["shown"])


def _id(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise BankError("bad_input", f"{name} is a whole number from 1")
    return value


def _name(value: Any, high: int, what: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= high or "\x00" in value:
        raise BankError("bad_input", t("strategies.err.name_range", what=what, high=high))
    return value.strip()


def _siblings_have(s: Any, parent_id: int | None, name: str, *, skip: int | None = None) -> bool:
    where = "parent_id IS NULL" if parent_id is None else "parent_id = :p"
    row = s.one(f"SELECT id FROM strategy_folders WHERE {where} AND lower(trim(name)) = :n AND id <> :me", {"p": parent_id, "n": name.lower(), "me": skip or 0})
    return row is not None


def _folder(s: Any, folder_id: int) -> dict[str, Any]:
    row = s.one("SELECT id, name, parent_id, asset_type FROM strategy_folders WHERE id = :i", {"i": folder_id})
    if row is None:
        raise BankError("no_data", t("strategies.err.folder_missing"))
    return row


def _live_strategy(s: Any, bank_id: int) -> dict[str, Any]:
    row = s.one("SELECT id, title, status, folder_id, asset_type FROM strategy_bank WHERE id = :i AND deleted_at IS NULL", {"i": bank_id})
    if row is None:
        raise BankError("no_data", t("strategies.err.strategy_missing"))
    return row


def type_folder(s: Any, asset_type: str, created_by: str) -> int:
    """The folder of a type of asset, made when the first strategy of that type is saved. The owner may rename or delete it; it comes back the next time."""
    if asset_type not in ASSET_TYPES:
        raise BankError("bad_input", f"asset_type is one of {', '.join(ASSET_TYPES)}")
    found = s.one("SELECT id FROM strategy_folders WHERE asset_type = :a", {"a": asset_type})
    if found is not None:
        return int(found["id"])
    name = {"futures": t("strategies.type.futures"), "options": t("strategies.type.options"), "stocks": t("strategies.type.stocks"), "etf": t("strategies.type.etf"),
            "forex": t("strategies.type.forex"), "crypto": t("strategies.type.crypto"), "other": t("strategies.type.other")}[asset_type]
    base, n = name, 1
    while _siblings_have(s, None, name):
        n += 1
        name = f"{base} ({n})"
    return s.insert("strategy_folders", {"name": name, "parent_id": None, "asset_type": asset_type, "created_by": created_by})


def on_desks(s: Any, registry_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """registry id -> the desks where it is on. A desk is deleted with its rows, so only live desks count."""
    ids = [r for r in registry_ids if r]
    if not ids:
        return {}
    marks = ", ".join(f":k{i}" for i in range(len(ids)))
    rows = s.query(f"SELECT a.registry_id AS k, d.id AS desk_id, d.name AS desk_name FROM desk_strategy_versions a JOIN desks d ON d.id = a.desk_id WHERE a.registry_id IN ({marks}) ORDER BY d.name",
                   {f"k{i}": r for i, r in enumerate(ids)})
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(r["k"], []).append({"desk_id": int(r["desk_id"]), "desk_name": r["desk_name"]})
    return out


# ---------------------------------------------------------------------------------------------------- read
def tree(*, db: Database | None = None) -> dict[str, Any]:
    """One reading for the whole tree: the folders, and the strategies that are not deleted with the versions that are not deleted."""
    with _db(db).read() as u:
        s = u.session
        folders = s.query("SELECT id, name, parent_id, asset_type FROM strategy_folders ORDER BY id")
        banks = s.query("SELECT id, slug, title, asset_type, folder_id, status FROM strategy_bank WHERE deleted_at IS NULL ORDER BY id")
        versions = s.query(f"{RUNNABLE} WHERE v.deleted_at IS NULL AND v.strategy_id IS NOT NULL ORDER BY v.bank_id, v.version")
        desks = on_desks(s, [v["strategy_id"] for v in versions if v["strategy_id"]])
    by_bank: dict[int, list[dict[str, Any]]] = {}
    titles = {int(b["id"]): b["title"] for b in banks}
    for v in versions:
        bank = int(v["bank_id"])
        if bank not in titles:
            continue
        by_bank.setdefault(bank, []).append({"version": _shown(v), "strategy_id": v["strategy_id"], "spec_version": v["spec_version"], "display_name": f"{titles[bank]} v{_shown(v)}",
                                             "on_desks": desks.get(v["strategy_id"], []) if v["strategy_id"] else []})
    return {"folders": [{"id": int(f["id"]), "name": f["name"], "parent_id": f["parent_id"], "asset_type": f["asset_type"]} for f in folders],
            "strategies": [{"bank_id": int(b["id"]), "title": b["title"], "asset_type": b["asset_type"], "folder_id": b["folder_id"], "status": b["status"], "versions": by_bank.get(int(b["id"]), [])}
                           for b in banks if by_bank.get(int(b["id"]))]}


# ---------------------------------------------------------------------------------------------------- folders
def create_folder(name: Any, parent_id: int | None = None, *, created_by: str = "owner", db: Database | None = None) -> dict[str, Any]:
    clean = _name(name, MAX_FOLDER, t("strategies.err.what_folder"))
    with _db(db).write() as u:
        s = u.session
        if parent_id is not None:
            _folder(s, _id(parent_id, "parent_id"))
        if _siblings_have(s, parent_id, clean):
            raise BankError("blocked", t("strategies.err.name_taken", name=clean))
        new = s.insert("strategy_folders", {"name": clean, "parent_id": parent_id, "created_by": created_by})
    return {"id": new, "name": clean, "parent_id": parent_id, "asset_type": None}


def update_folder(folder_id: int, *, name: Any = None, parent_id: Any = None, db: Database | None = None) -> dict[str, Any]:
    """Rename a folder, move it (parent_id is ROOT or a folder id), or both. A folder never goes inside itself or inside one of its own."""
    _id(folder_id, "folder_id")
    with _db(db).write() as u:
        s = u.session
        row = _folder(s, folder_id)
        new_name = row["name"] if name is None else _name(name, MAX_FOLDER, t("strategies.err.what_folder"))
        new_parent = row["parent_id"]
        if parent_id is ROOT:
            new_parent = None
        elif parent_id is not None:
            target = _id(parent_id, "parent_id")
            _folder(s, target)
            cursor: int | None = target
            while cursor is not None:                                   # walk up from the target: if it meets this folder, the target is inside it
                if cursor == folder_id:
                    raise BankError("blocked", t("strategies.err.folder_inside_itself"))
                cursor = s.one("SELECT parent_id FROM strategy_folders WHERE id = :i", {"i": cursor})["parent_id"]
            new_parent = target
        if new_parent is not None and row["asset_type"] is not None:
            raise BankError("blocked", t("strategies.err.type_folder_root"))
        if (new_name.lower() != row["name"].lower() or new_parent != row["parent_id"]) and _siblings_have(s, new_parent, new_name, skip=folder_id):
            raise BankError("blocked", t("strategies.err.name_taken", name=new_name))
        s.execute("UPDATE strategy_folders SET name = :n, parent_id = :p WHERE id = :i", {"n": new_name, "p": new_parent, "i": folder_id})
    return {"id": folder_id, "name": new_name, "parent_id": new_parent, "asset_type": row["asset_type"]}


def delete_folder(folder_id: int, *, db: Database | None = None) -> dict[str, Any]:
    _id(folder_id, "folder_id")
    with _db(db).write() as u:
        s = u.session
        _folder(s, folder_id)
        inside = int(s.scalar("SELECT (SELECT COUNT(*) FROM strategy_folders WHERE parent_id = :i) + (SELECT COUNT(*) FROM strategy_bank WHERE folder_id = :i AND deleted_at IS NULL)", {"i": folder_id}))
        if inside:
            raise BankError("blocked", t("strategies.err.folder_not_empty"))
        s.execute("UPDATE strategy_bank SET folder_id = NULL WHERE folder_id = :i", {"i": folder_id})    # only the deleted ones are left in it
        s.execute("DELETE FROM strategy_folders WHERE id = :i", {"i": folder_id})
    return {"deleted": folder_id}


def conversation(bank_id: int | None = None, *, db: Database | None = None) -> dict[str, Any]:
    """The chat of the module: the open conversation of the main agent titled "Estrategias: nueva" or "Estrategia {bank_id}", or a new one. The title is the key, no table is added."""
    from hokma.engine.dbstore import ENGINE_NAME

    title = "Estrategias: nueva" if bank_id is None else f"Estrategia {_id(bank_id, 'bank_id')}"
    with _db(db).write() as u:
        if bank_id is not None:
            _live_strategy(u.session, bank_id)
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


# ---------------------------------------------------------------------------------------------------- strategies and versions
def update_strategy(bank_id: int, *, title: Any = None, folder_id: Any = None, db: Database | None = None) -> dict[str, Any]:
    """Rename a strategy (its versions are always "name vN") or move it with all its versions to a folder (folder_id is ROOT or a folder id)."""
    _id(bank_id, "bank_id")
    with _db(db).write() as u:
        s = u.session
        row = _live_strategy(s, bank_id)
        new_title = row["title"] if title is None else _name(title, MAX_TITLE, t("strategies.err.what_strategy"))
        new_folder = row["folder_id"]
        if folder_id is ROOT:
            new_folder = None
        elif folder_id is not None:
            new_folder = _folder(s, _id(folder_id, "folder_id"))["id"]
        s.execute("UPDATE strategy_bank SET title = :t, folder_id = :f, updated_at = CURRENT_TIMESTAMP WHERE id = :i", {"t": new_title, "f": new_folder, "i": bank_id})
        if new_title != row["title"]:
            s.execute("UPDATE user_rules SET title = :t WHERE bank_id = :i AND kind = 'strategy'", {"t": new_title, "i": bank_id})
    return {"bank_id": bank_id, "title": new_title, "folder_id": new_folder}


def _desks_text(desks: list[dict[str, Any]]) -> str:
    names = ", ".join(sorted({d["desk_name"] for d in desks}))
    return t("strategies.err.on_desk", desks=names) if len(desks) == 1 else t("strategies.err.on_desks", desks=names)


def _retire(s: Any, registry_ids: list[str], why: str) -> None:
    for registry_id in registry_ids:
        row = s.one("SELECT id, status FROM user_rule_versions WHERE registry_id = :r", {"r": registry_id})
        if row is None or row["status"] == "retired":
            continue
        s.execute("UPDATE user_rule_versions SET status = 'retired' WHERE id = :i", {"i": int(row["id"])})
        user_rules._event(s, int(row["id"]), row["status"], "retired", why, "owner", "app")


def _event(s: Any, bank_id: int, status: str, reason: str) -> None:
    s.insert("strategy_bank_events", {"bank_id": bank_id, "from_status": status, "to_status": status, "reason": reason, "actor": "owner"})


def delete_version(bank_id: int, version: int, *, db: Database | None = None) -> dict[str, Any]:
    """Hide one version (`version` is the number the owner sees, "v2"). When it was the last one that was not deleted, the strategy goes too. Refused while the version is on in a desk."""
    _id(bank_id, "bank_id")
    _id(version, "version")
    with _db(db).write() as u:
        s = u.session
        bank = _live_strategy(s, bank_id)
        row = next((r for r in s.query(f"{RUNNABLE} WHERE v.bank_id = :b AND v.deleted_at IS NULL AND v.strategy_id IS NOT NULL ORDER BY v.version", {"b": bank_id}) if _shown(r) == version), None)
        if row is None:
            raise BankError("no_data", t("strategies.err.version_missing"))
        found = on_desks(s, [row["strategy_id"]] if row["strategy_id"] else [])
        if found:
            raise BankError("blocked", _desks_text(next(iter(found.values()))), [d["desk_name"] for d in next(iter(found.values()))])
        s.execute("UPDATE strategy_bank_versions SET deleted_at = CURRENT_TIMESTAMP WHERE id = :i", {"i": int(row["id"])})
        _retire(s, [row["strategy_id"]] if row["strategy_id"] else [], f"version {version} deleted by the owner")
        left = int(s.scalar("SELECT COUNT(*) FROM strategy_bank_versions WHERE bank_id = :b AND deleted_at IS NULL AND strategy_id IS NOT NULL", {"b": bank_id}))
        _event(s, bank_id, bank["status"], f"version {version} deleted by the owner")
        if left == 0:
            s.execute("UPDATE strategy_bank_versions SET deleted_at = CURRENT_TIMESTAMP WHERE bank_id = :b AND deleted_at IS NULL", {"b": bank_id})          # what is left is the idea
            s.execute("UPDATE strategy_bank SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = :i", {"i": bank_id})
            _event(s, bank_id, bank["status"], "strategy deleted by the owner: its last version was deleted")
    return {"bank_id": bank_id, "version": version, "strategy_deleted": left == 0}


def delete_strategy(bank_id: int, *, db: Database | None = None) -> dict[str, Any]:
    """Hide the strategy and all its versions. Refused while any of them is on in a desk, naming every desk."""
    _id(bank_id, "bank_id")
    with _db(db).write() as u:
        s = u.session
        bank = _live_strategy(s, bank_id)
        rows = s.query("SELECT id, version, strategy_id FROM strategy_bank_versions WHERE bank_id = :b AND deleted_at IS NULL", {"b": bank_id})   # the idea of the creator is hidden with the rest
        found = on_desks(s, [r["strategy_id"] for r in rows if r["strategy_id"]])
        if found:
            every = {d["desk_id"]: d for desks in found.values() for d in desks}
            raise BankError("blocked", _desks_text(list(every.values())), sorted(d["desk_name"] for d in every.values()))
        s.execute("UPDATE strategy_bank_versions SET deleted_at = CURRENT_TIMESTAMP WHERE bank_id = :b AND deleted_at IS NULL", {"b": bank_id})
        _retire(s, [r["strategy_id"] for r in rows if r["strategy_id"]], "strategy deleted by the owner")
        s.execute("UPDATE strategy_bank SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = :i", {"i": bank_id})
        _event(s, bank_id, bank["status"], "strategy deleted by the owner")
    return {"bank_id": bank_id, "deleted": True}
