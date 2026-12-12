"""The plan of a new desk, made in the chat before anything is written (SPEC-036, FR-001 and FR-002; SPEC-036-A1, FR-A9).

`build` checks everything the creation would check and returns the plan: the line, the plantel (with where each agent came from), the typed mandate, the
panels and the text of `DESK.md`. `save` keeps it as a draft. The creation tools take only a draft id: the desk is made from the draft the owner saw,
never from loose arguments, and a draft is used once.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence

from hokma.db import Database, get_database
from hokma.db.repos import desks as repo
from hokma.db.timeutil import utcnow
from hokma.desks import catalog, panels, plantel, service
from hokma.desks import templates as template_data
from hokma.desks.agents.manager import ANALYSTS, ON_REQUEST_ANALYSTS, Mandate, parse_mandate
from hokma.desks.errors import DeskError

CHIEF_CODE = "A15"
MAX_LIST = 40
MAX_TEXT = 500
LAYOUT = ("terminal", "agents", "operations", "analysis", "company", "calendar", "strategies", "option_detail", "rules", "config")
ASSET_CLASSES = {"RF": ["etf", "stock"], "DT": ["future", "stock", "etf"], "SWC": ["stock", "etf"], "SWO": ["stock", "etf", "option"], "LP": ["stock", "etf"]}
DEFAULT_RISK = {"max_risk_per_trade_pct": 1.0, "max_open_positions": 5, "max_drawdown_pct": 10}


def _codes(value: Any, code: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_LIST or not all(isinstance(x, str) and x.strip() for x in value):
        raise DeskError(code, 400)
    return [x.strip() for x in value]


def _member(seat: plantel.Seat, origin: str) -> dict[str, Any]:
    return {"code": seat.code, "slug": seat.slug, "name": seat.name, "role": seat.desk_role, "model": seat.default_model, "origin": origin}


def members_of(style: str, *, template: str | None, teams: Sequence[str], seats_add: Sequence[str], seats_remove: Sequence[str],
               agents: Sequence[str], installed: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The plantel of the plan, in this order: the base of the style, the template, the teams, the loose seats and agents; then what the owner took out.
    No agent twice (the first origin stays). The chief is always there."""
    line = plantel.STYLES[style].line
    out: dict[str, dict[str, Any]] = {}

    def put(item: dict[str, Any]) -> None:
        out.setdefault(item["slug"], item)

    for seat in plantel.style_seats(style):
        put(_member(seat, "base"))
    if template is not None:
        chosen = template_data.get(template)
        if chosen is None:
            raise DeskError("bad_template", 400)
        for m in chosen.members:
            if m.role == "chief":
                continue                                           # the chief of a plan desk is Grant (A15), the seat of the plantel
            found = installed.get(m.agent_slug)
            if found is None:
                raise DeskError("agent_missing", 409)
            put({"code": None, "slug": m.agent_slug, "name": found.display_name, "role": m.role, "model": m.model, "origin": "template"})
    for key in teams:
        if key not in plantel.TEAMS:
            raise DeskError("bad_team", 400)
        for seat in plantel.team_seats(key, line):
            put(_member(seat, "team"))
    for code in seats_add:
        seat = plantel.SEATS.get(code)
        if seat is None or line not in seat.lines:
            raise DeskError("bad_seat", 400)
        put(_member(seat, "seat"))
    for slug in agents:
        found = installed.get(slug)
        if found is None:
            raise DeskError("agent_missing", 404)
        known = next((s for s in plantel.SEATS.values() if s.slug == slug), None)
        if known is not None:
            if line not in known.lines:
                raise DeskError("bad_seat", 400)
            put(_member(known, "agent"))
        else:
            put({"code": None, "slug": slug, "name": found.display_name, "role": "custom", "model": "sonnet", "origin": "agent"})
    for key in seats_remove:
        target = next((m for m in out.values() if key in (m["code"], m["slug"], m["name"])), None)
        if target is None:
            raise DeskError("agent_not_in_desk", 404)
        if target["role"] == "chief":
            raise DeskError("chief_required", 409)
        del out[target["slug"]]
    if not any(m["role"] == "chief" for m in out.values()):
        put(_member(plantel.SEATS[CHIEF_CODE], "base"))
    if not any(m["code"] in ANALYSTS.values() for m in out.values()):
        raise DeskError("analyst_required", 409)
    return list(out.values())


def default_mandate(style: str, name: str, codes: Sequence[str], notes: str | None) -> dict[str, Any]:
    """The typed mandate of a desk that is not a stock options desk: the analysts of its plantel and one strategy at the horizon of the style."""
    chosen = plantel.STYLES[style]
    analysts = [{"key": key, **({"enabled": False} if key in ON_REQUEST_ANALYSTS else {})} for key, code in ANALYSTS.items() if code in codes]
    source = next(c for c in codes if c in ANALYSTS.values())
    body: dict[str, Any] = {
        "name": name[:80], "line": chosen.line, "rebalance": chosen.cadence, "asset_classes": ASSET_CLASSES[chosen.line], "risk": dict(DEFAULT_RISK),
        "analysts": analysts,
        "strategies": [{"name": style.replace("_", "-"), "display_name": catalog.t(f"desks.catalog.style.{style}")[:80], "horizon": chosen.horizon,
                        "cadence": chosen.cadence, "models": [{"name": source}], "blend": {"method": "conviction_weighted"}}]}
    if chosen.variant:
        body["variant"] = chosen.variant
    if notes:
        body["notes"] = notes[:MAX_TEXT]
    return body


def mandate_for(style: str, name: str, codes: Sequence[str], notes: str | None, kit_root: Any = None) -> Mandate:
    """The mandate of a plan. A stock options desk starts from the kit example of its variant (its analysts cut to the plantel); any other line from the default."""
    from hokma.desks.swo import create as swo_create

    chosen = plantel.STYLES[style]
    if chosen.line == "SWO":
        root = kit_root if kit_root is not None else swo_create.default_kit_root()
        base = swo_create._mandate(chosen.variant or "traditional", None, root).model_dump(mode="json")
        base["analysts"] = [a for a in base["analysts"] if ANALYSTS[a["key"]] in codes]
        base["notes"] = (notes or base.get("notes") or "")[:MAX_TEXT] or None
        data = base
    else:
        data = default_mandate(style, name, codes, notes)
    try:
        return parse_mandate(data)
    except Exception as exc:                                              # noqa: BLE001  (SpecError names the field)
        raise DeskError("bad_mandate", 400) from exc


def desk_md(plan: Mapping[str, Any]) -> str:
    """The document of the desk. The controls of the desk (assets, limits, panels, team) come from the same plan, so the text and the controls agree."""
    rules = plan["rules"]
    lines = [f"# {plan['name']}", "", "## What it trades", f"Style: {plan['style_name']} (line {plan['line']}" + (f", {plan['variant']}" if plan["variant"] else "") + ").",
             "Assets: " + (", ".join(plan["assets"]) if plan["assets"] else "none yet; the owner adds them."), "", "## Team"]
    lines += [f"- {m['name']} ({m['role']}, {m['model']}, from {m['origin']})" for m in plan["members"]]
    lines += ["", "## Rules", f"Horizon: {rules.get('horizon') or 'not set'}", f"Never does: {rules.get('never') or 'not set'}",
              f"Monthly objective: {str(plan['objective_pct']) + '%' if plan['objective_pct'] is not None else 'not set'}",
              f"Capital: {plan['capital'] if plan['capital'] is not None else 'not set'}",
              f"Weekly token budget: {plan['token_budget'] if plan['token_budget'] is not None else 'no cap of its own'}", "",
              "## Panels", ", ".join(p.replace("_", " ").capitalize() for p in plan["panels"]), ""]
    return "\n".join(lines)


def build(*, name: Any, assets: Any = None, style: Any, template: Any = None, teams: Any = None, seats_add: Any = None, seats_remove: Any = None,
          agents: Any = None, rules: Any = None, capital: Any = None, token_budget: Any = None, objective_pct: Any = None,
          db: Database | None = None, kit_root: Any = None) -> dict[str, Any]:
    """The plan of a desk, checked the way the creation checks it. Writes nothing. Raises `DeskError` with a stable code."""
    database = db or get_database()
    if not isinstance(style, str) or style not in plantel.STYLES:
        raise DeskError("bad_style", 400)
    clean_name = service._name(name)
    service.check_symbols(assets if assets is not None else [])
    clean_assets = [sym for sym, _note in service._assets(assets if assets is not None else [])]
    service.account_request(None, capital)                       # a capital must be a whole number; the plan never carries an account
    clean_capital = None if capital is None else service._capital(capital)
    clean_budget = service._budget(token_budget)
    clean_objective = service._objective(objective_pct)
    rule_map = rules if isinstance(rules, dict) else {}
    horizon = service._text(rule_map.get("horizon"), 200, "bad_mandate")
    never = service._text(rule_map.get("never"), MAX_TEXT, "bad_mandate")
    if template is not None and not isinstance(template, str):
        raise DeskError("bad_template", 400)
    with database.read() as u:
        installed = {a.slug: a for a in u.agents.list()}
    members = members_of(style, template=template, teams=_codes(teams, "bad_team"), seats_add=_codes(seats_add, "bad_seat"),
                         seats_remove=_codes(seats_remove, "bad_seat"), agents=_codes(agents, "agent_missing"), installed=installed)
    codes = [m["code"] for m in members if m["code"]]
    notes = " ".join(x for x in (f"Horizon: {horizon}." if horizon else "", f"Never: {never}." if never else "") if x) or None
    mandate = mandate_for(style, clean_name, codes, notes, kit_root)
    chosen = plantel.STYLES[style]
    plan: dict[str, Any] = {
        "name": clean_name, "style": style, "style_name": catalog.t(f"desks.catalog.style.{style}"), "line": chosen.line, "variant": chosen.variant,
        "assets": clean_assets, "capital": clean_capital, "token_budget": clean_budget, "objective_pct": clean_objective,
        "rules": {"horizon": horizon, "never": never}, "members": members, "panels": list(LAYOUT), "mandate": mandate.model_dump(mode="json")}
    plan["desk_md"] = desk_md(plan)
    return plan


def summary(plan: Mapping[str, Any]) -> str:
    """The short text the owner reads before the yes."""
    team = ", ".join(f"{m['name']} ({m['role']})" for m in plan["members"])
    return (f"{plan['name']}: {plan['style_name']}, line {plan['line']}. Assets: {', '.join(plan['assets']) or 'none yet'}. Team: {team}. "
            f"Panels: {', '.join(p.replace('_', ' ').capitalize() for p in plan['panels'])}.")


# ---- drafts -----------------------------------------------------------------------------------------------------------------------

def _hash(plan: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def save(plan: Mapping[str, Any], conversation_id: int | None, db: Database | None = None) -> int:
    """Keep the plan as a draft of this conversation and return its id."""
    with (db or get_database()).write() as u:
        return int(u.session.insert("desk_drafts", {"conversation_id": conversation_id, "payload_json": json.dumps(plan, default=str),
                                                        "desk_md": plan["desk_md"], "hash": _hash(plan), "created_at": utcnow(), "used_at": None}))


def take(draft_id: Any, conversation_id: int | None, db: Database | None = None) -> dict[str, Any]:
    """The plan of a draft the owner saw: it must exist, belong to this conversation, be the last one of it and be unused. Nothing is marked yet."""
    if isinstance(draft_id, bool) or not isinstance(draft_id, int):
        raise DeskError("draft_required", 409)
    with (db or get_database()).read() as u:
        row = u.session.one("SELECT * FROM desk_drafts WHERE id = :i", {"i": draft_id})
        if row is None or row["conversation_id"] != conversation_id:
            raise DeskError("draft_not_found", 409)
        if row["used_at"] is not None:
            raise DeskError("draft_used", 409)
        if conversation_id is None:
            last = u.session.one("SELECT max(id) AS m FROM desk_drafts WHERE conversation_id IS NULL")
        else:
            last = u.session.one("SELECT max(id) AS m FROM desk_drafts WHERE conversation_id = :c", {"c": conversation_id})
        if last is not None and last["m"] != draft_id:
            raise DeskError("draft_outdated", 409)
    plan = json.loads(row["payload_json"])
    if row["hash"] != _hash(plan):
        raise DeskError("draft_not_found", 409)
    return plan


def mark_used(draft_id: int, db: Database | None = None) -> None:
    with (db or get_database()).write() as u:
        u.session.execute("UPDATE desk_drafts SET used_at = :n WHERE id = :i AND used_at IS NULL", {"n": utcnow(), "i": draft_id})


def create_from_draft(draft_id: Any, conversation_id: int | None, *, db: Database | None = None, caller: Any = None) -> dict[str, Any]:
    """Make the desk of a draft (the only door of the creation tools). The name is checked again: another desk may have taken it since the draft.
    A desk agent (a seat of a plantel or a desk chief) never creates a desk, whichever tool reached this door."""
    from hokma.desks.swo import create
    from hokma.kit import desk_tools

    if caller is not None and desk_tools._is_desk_agent(caller):
        raise DeskError("desk_agent_blocked", 403)

    plan = take(draft_id, conversation_id, db)
    out = create.create_planned_desk(plan, owner_approved=True, db=db)       # the yes of the owner in the chat covers the summary, mandate included
    mark_used(int(draft_id), db)
    return out
