"""The team of a desk, by batches: bring agents that already exist, bring a whole team or a template, take an agent out (SPEC-036-A1, FR-A4 to FR-A7).

It reuses `service.add_agent` and `service.remove_agent`, which keep `desk_agents` and `desk_seats` aligned. Nothing here creates or edits an agent, a skill or a
file of the kit, and nothing touches money: the desk is the only thing that changes, and a failure on one agent never undoes the others.
"""
from __future__ import annotations

from typing import Any

from hokma.agents.files import TIER_MODEL
from hokma.db import Database, get_database
from hokma.desks import plantel, service
from hokma.desks import templates as template_data
from hokma.desks.errors import DeskError

MAX_BATCH = 10
COST_NOTE = "opus costs more tokens: they count against the weekly budget of the desk"


def _lookup(u, ref: str):
    """An installed agent by slug, or by its own name (the display name, without case)."""
    found = u.agents.find(ref)
    if found is not None:
        return found
    wanted = ref.strip().casefold()
    return next((a for a in u.agents.list() if a.display_name.casefold() == wanted), None)


def _one(desk_id: int, ref: str, model: str | None, role: str | None, database: Database) -> dict[str, Any]:
    with database.read() as u:
        agent = _lookup(u, ref)
        if agent is None:
            return {"agent": ref, "result": "not_found"}
        present = u.desks.find_agent(desk_id, agent.slug)
        was_off = agent.status == "off"
    if present is not None:
        return {"agent": agent.slug, "name": agent.display_name, "result": "already_in_desk"}
    seat = service.seat_of(agent.slug)
    if seat is not None and seat.desk_role == "chief" and role is None:
        return {"agent": agent.slug, "name": agent.display_name, "result": "chief_seat", "note": "a desk has one chief: this seat is not added"}
    chosen_model = model or (seat.default_model if seat is not None else TIER_MODEL[agent.model_tier])
    turned_on = False
    if was_off:
        service._switch_on([agent.slug], database)
        with database.read() as u:
            again = u.agents.find(agent.slug)
        if again is None or again.status == "off":
            return {"agent": agent.slug, "name": agent.display_name, "result": "could_not_turn_on"}
        turned_on = True
    try:
        row = service.add_agent(desk_id, agent.slug, chosen_model, role=role, db=database)
    except DeskError as exc:
        return {"agent": agent.slug, "name": agent.display_name, "result": exc.code, "note": exc.message}
    out: dict[str, Any] = {"agent": agent.slug, "name": agent.display_name, "result": "added", "role": row["role"], "model": row["model"]}
    if turned_on:
        out["note"] = "turned on in Settings"
    if row["model"] == "opus":
        out["cost"] = COST_NOTE
    return out


def _report(desk_id: int, results: list[dict[str, Any]]) -> dict[str, Any]:
    added = [r.get("name") or r["agent"] for r in results if r["result"] == "added"]
    return {"desk_id": desk_id, "results": results, "added": added}


def add_agents(desk_id: int, refs: list[str], models: dict[str, Any] | None = None, db: Database | None = None) -> dict[str, Any]:
    """Bring up to ten existing agents into the desk. One answer per agent: added, already_in_desk, not_found, could_not_turn_on or chief_seat."""
    database = db or get_database()
    if not refs or len(refs) > MAX_BATCH:
        raise DeskError("bad_role", 400)
    with database.read() as u:
        if u.desks.find(desk_id) is None:
            raise DeskError("not_found", 404)
    models = models or {}
    return _report(desk_id, [_one(desk_id, ref, models.get(ref), None, database) for ref in dict.fromkeys(refs)])


def add_team(desk_id: int, key: str, db: Database | None = None) -> dict[str, Any]:
    """Bring the members of a team (`plantel.TEAMS`) or of a template that the desk does not have yet. A team is cut to the line of the desk."""
    database = db or get_database()
    with database.read() as u:
        if u.desks.find(desk_id) is None:
            raise DeskError("not_found", 404)
        profile = u.session.one("SELECT line FROM desk_profile WHERE desk_id = :d", {"d": desk_id})
    todo: list[tuple[str, str | None]] = []
    template_key = key[len("template:"):] if key.startswith("template:") else None       # "debate" is both a team and a template: the team wins, `template:debate` is the template
    if template_key is None and key in plantel.TEAMS:
        seats = plantel.team_seats(key, profile["line"]) if profile else tuple(plantel.SEATS[c] for c in plantel.TEAMS[key].codes)
        if not seats:
            raise DeskError("bad_template", 400)
        todo = [(s.slug, None) for s in seats]
    elif (template_key or key) in template_data.TEMPLATES:
        key = template_key or key
        todo = [(m.agent_slug, m.role) for m in template_data.TEMPLATES[key].members if m.role != "chief"]
        if not todo:
            raise DeskError("bad_template", 400)
    else:
        raise DeskError("bad_template", 400)
    results = []
    for slug, role in todo:
        member_model = next((m.model for m in template_data.TEMPLATES[key].members if m.agent_slug == slug), None) if key in template_data.TEMPLATES and key not in plantel.TEAMS or template_key else None
        results.append(_one(desk_id, slug, member_model, role, database))
    out = _report(desk_id, results)
    out["team"] = key
    return out


def remove_agent(desk_id: int, ref: str, db: Database | None = None) -> dict[str, Any]:
    """Take an agent out of the desk (the link only). The chief cannot go: `chief_required`."""
    database = db or get_database()
    with database.read() as u:
        if u.desks.find(desk_id) is None:
            raise DeskError("not_found", 404)
        names = {a.slug: a.display_name for a in u.agents.list()}
        members = {m.agent_slug for m in u.desks.list_agents(desk_id)}
    wanted = ref.strip()
    slug = wanted if wanted in members else next((s for s in members if names.get(s, "").casefold() == wanted.casefold()), None)
    if slug is None:
        raise DeskError("agent_not_in_desk", 404)
    service.remove_agent(desk_id, slug, db=database)
    return {"desk_id": desk_id, "removed": slug, "name": names.get(slug, slug)}
