"""Idempotent seeds, run by migrate(): agents from the kit files and the profile from owner.json."""
from __future__ import annotations

import re
from pathlib import Path

from hokma.core.config import hokma_home
from hokma.db.backend import Session
from hokma.db.errors import DbError
from hokma.db.repos.agents import AgentsRepo, check_slug
from hokma.db.repos.profile import ProfileRepo

_TIER = {"haiku": "fast", "fast": "fast", "sonnet": "balanced", "balanced": "balanced",
         "opus": "deep", "deep": "deep"}
_MARKER = re.compile(r"\{\{(owner_name|fund_name)\}\}")
MAX_DESCRIPTION = 1000


def parse_frontmatter(text: str) -> dict[str, str]:
    """Top-level `key: value` pairs of a `---` frontmatter block; folded (`>`) and literal (`|`) blocks are joined."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    data: dict[str, str] = {}
    state: dict = {"key": None, "block": [], "folded": False}

    def flush() -> None:
        if state["key"] is not None and state["folded"]:
            data[state["key"]] = " ".join(part.strip() for part in state["block"] if part.strip())
        state["key"], state["block"] = None, []

    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", line)
        if match and not line.startswith((" ", "\t")):
            flush()
            key, value = match.group(1), match.group(2).strip()
            state["key"] = key
            state["folded"] = value in (">", "|", ">-", "|-")
            if not state["folded"]:
                data[key] = value.strip("'\"")
        elif state["folded"] and state["key"] is not None:
            state["block"].append(line)
    flush()
    return data


def _substitute(text: str) -> str:
    from hokma.kit import owner

    values = owner.marker_values()
    return _MARKER.sub(lambda m: values[m.group(1)], text)


# Words of a slug that are acronyms and keep their capitals in the name the owner sees ("joel-mcp-builder" is "Joel MCP Builder").
ACRONYMS = frozenset({"mcp", "qa", "api", "ui", "ux", "ai", "cli", "ci", "cd", "db", "sql", "seo", "css", "html", "pdf",
                      "sdk", "url", "csv", "json", "yaml", "http", "oauth", "rag", "llm", "ml", "etl", "ide", "pr", "id"})


def display_name_from_slug(slug: str) -> str:
    return " ".join(p.upper() if p in ACRONYMS else p.capitalize() for p in slug.split("-"))


def _read_agents(directory: Path) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for file in sorted(directory.glob("*.md")):
        if file.is_symlink() or not file.is_file():
            continue
        try:
            meta = parse_frontmatter(_substitute(file.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
        slug = (meta.get("slug") or meta.get("name") or "").strip().lower()
        try:
            check_slug(slug)
        except DbError:
            continue
        found[slug] = {
            "display_name": meta.get("display_name") or display_name_from_slug(slug),
            "description": (meta.get("description") or "")[:MAX_DESCRIPTION] or None,
            "model_tier": _TIER.get((meta.get("model") or "").strip().lower(), "balanced"),
            "file": file.name,
        }
    return found


def kit_agents_dir() -> Path:
    from hokma.kit.integrity import app_root

    return app_root() / "kit" / "template" / "agents"


def creator_services() -> tuple[str, ...]:
    from hokma.kit.hokma_tools import CREATOR_SERVICES

    return CREATOR_SERVICES


RETIRED_AGENTS = frozenset({"strategy-researcher", "strategy-coder", "sam-dev-python", "sam-dev-frontend", "sam-mcp-builder"})      # 1.3.0: Ian, Sam and his three helpers. Their files stay on disk, never deleted; they are not agents any more and the base turns them off


def seed_agents(session: Session, *, workdir_agents: Path | None = None, kit_dir: Path | None = None) -> int:
    """Insert or refresh the agents of the kit. Returns how many rows were added or turned off."""
    kit_dir = kit_dir if kit_dir is not None else kit_agents_dir()
    installed_dir = workdir_agents if workdir_agents is not None else hokma_home() / "agents"
    kit = _read_agents(kit_dir) if kit_dir.is_dir() else {}
    source = _read_agents(installed_dir) if installed_dir.is_dir() else kit
    source = {slug: meta for slug, meta in source.items() if slug not in RETIRED_AGENTS}
    repo = AgentsRepo(session)
    changed = 0
    for slug, meta in source.items():
        existing = repo.find(slug)
        custom = bool(kit) and slug not in kit
        if existing is not None and existing.is_custom:
            custom = True                                         # an agent the owner created stays theirs
        repo.upsert_kit(slug, meta["display_name"], meta["description"], meta["model_tier"],
                        f"agents/{meta['file']}", is_custom=custom)
        changed += 0 if existing else 1
    changed += repo.mark_missing_off(source.keys())
    return changed


def seed_profile(session: Session) -> bool:
    """Create the profile from owner.json when there is no profile yet and a name was given."""
    from hokma.i18n import language
    from hokma.kit import owner

    repo = ProfileRepo(session)
    if repo.get() is not None:
        return False
    names = owner.load()
    if not names["owner_name"]:
        return False
    repo.save(owner_name=names["owner_name"], fund_name=names["fund_name"] or None, language=language(),
              workdir=str(hokma_home()))
    return True


SIM_BROKER = "Hokma"
LEGACY_SIM_BROKER = "Hokma Simulated"             # 1.0.8 and earlier: renamed once, its accounts and costs stay
SIM_CONFIG = {"commission": {"type": "bps", "value": 1.0, "min": 0.0}, "slippage_bps": 2.0}


def seed_broker(session: Session) -> bool:
    """The built-in broker, once. Its costs are editable later, so an existing row keeps its costs; a row that still
    has the name of 1.0.8 is only renamed."""
    from hokma.db.repos.broker import BrokerRepo

    repo = BrokerRepo(session)
    if not session.table_exists("brokers") or repo.find_broker(SIM_BROKER) is not None:   # no table: migrations cut short
        return False
    legacy = repo.find_broker(LEGACY_SIM_BROKER)
    if legacy is not None:
        repo.rename_broker(legacy.id, SIM_BROKER)
        return False
    repo.create_broker("sim", SIM_BROKER, SIM_CONFIG)
    return True


def seed_no_trade_days(session: Session) -> int:
    """SPEC-051 R34: the instruction "do not trade on Fridays" that a desk already had becomes the rule no_trade_days and the owner is told in Avisos. Idempotent:
    once the instruction is gone there is nothing to convert, and a desk that already has the control keeps it (the days are only added). Returns the desks changed."""
    import json
    from types import SimpleNamespace

    from hokma.broker import desk_rules
    from hokma.i18n import t
    from hokma.telegram.glue import enqueue

    if not session.table_exists("desk_limits") or not session.table_exists("desks"):
        return 0
    changed = 0
    linked = session.table_exists("telegram_link") and session.one("SELECT 1 AS x FROM telegram_link WHERE id = 1") is not None
    for row in session.query("SELECT l.desk_id, l.config, d.name FROM desk_limits l JOIN desks d ON d.id = l.desk_id ORDER BY l.desk_id"):
        try:
            config = json.loads(row["config"] or "{}")
        except ValueError:
            continue
        if not isinstance(config, dict) or not config.get("instructions"):
            continue
        converted, done = desk_rules.convert_instructions(config)
        if not done:
            continue
        session.execute("UPDATE desk_limits SET config = :c WHERE desk_id = :d", {"c": json.dumps(converted, ensure_ascii=False), "d": row["desk_id"]})
        changed += 1
        if linked:
            for item in done:
                names = ", ".join(t(f"rules.no_trade_days.day.{d}") for d in item["days"])
                enqueue(SimpleNamespace(session=session), t("rules.no_trade_days.converted", text=item["text"], desk=row["name"], days=names))
    return changed


def run_seeds(session: Session) -> None:
    seed_agents(session)
    from hokma.db.team_merge import merge_seat_agents

    merge_seat_agents(session)                            # the desks of 1.2.5 and before had a copy of each seat agent: they use the shared one now (task 3427)
    seed_profile(session)
    seed_broker(session)
    seed_no_trade_days(session)                           # the instruction "do not trade on Fridays" that a desk had becomes a rule that is applied (SPEC-051 R34)
