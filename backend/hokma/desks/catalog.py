"""One catalog of what a desk can be built from, for the chat and for the app (SPEC-036-A1, FR-A1).

Three sources, none copied: the templates (`templates.py`), the plantel and its teams (`plantel.py`) and the agents installed (`agents`). The
texts are English catalog keys (`desks.catalog.*`), so the chat shows the same words in every language the product has.
"""
from __future__ import annotations

import unicodedata
from typing import Any

from hokma.db import Database, get_database
from hokma.desks import plantel
from hokma.desks import templates as template_data
from hokma.desks.errors import DeskError
from hokma.i18n import t

MAX_AGENTS = 60


def fold(text: str) -> str:
    """Lowercase without accents, to match a query against names and descriptions."""
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c))


def style_line(style: str) -> tuple[str, str | None]:
    """The line and the variant of a style. A style that does not exist is refused with its code."""
    chosen = plantel.STYLES.get(style)
    if chosen is None:
        raise DeskError("bad_style", 400)
    return chosen.line, chosen.variant


def _seat(seat: plantel.Seat) -> dict[str, Any]:
    return {"code": seat.code, "name": seat.name, "slug": seat.slug, "role": seat.desk_role, "model": seat.default_model}


def style_names() -> list[dict[str, Any]]:
    return [{"key": s.key, "name": t(f"desks.catalog.style.{s.key}"), "line": s.line, "variant": s.variant} for s in plantel.STYLES.values()]


def listing(line: str | None = None, variant: str | None = None, desk_id: int | None = None, query: str | None = None, *,
            style: str | None = None, db: Database | None = None) -> dict[str, Any]:
    """The catalog for a line (or a style, which fixes the line): templates with their members, the base plantel, the teams the line can carry and the
    agents installed that match `query`. With `desk_id` every item says whether it is already in that desk."""
    database = db or get_database()
    base: tuple[plantel.Seat, ...] = ()
    if style is not None:
        line, variant = style_line(style)
        base = plantel.style_seats(style)
    elif line is not None:
        base = plantel.seats_for(line, variant)          # type: ignore[arg-type]  (a bad line raises ValueError)
    with database.read() as u:
        installed = {a.slug: a for a in u.agents.list()}
        in_desk = {a.agent_slug for a in u.desks.list_agents(desk_id)} if desk_id is not None else set()
        if desk_id is not None:
            u.desks.get(desk_id)
    templates = []
    for template in template_data.TEMPLATES.values():
        members = []
        for m in template.members:
            found = installed.get(m.agent_slug)
            members.append({"slug": m.agent_slug, "name": found.display_name if found else m.agent_slug, "role": m.role, "model": m.model,
                            "in_desk": m.agent_slug in in_desk})
        templates.append({"key": template.key, "name": t(f"desks.catalog.template.{template.key}.name"),
                          "description": t(f"desks.catalog.template.{template.key}.description"), "suggested_budget": template.token_budget, "members": members})
    teams = []
    for key in plantel.TEAMS:
        seats = plantel.team_seats(key, line) if line else tuple(plantel.SEATS[c] for c in plantel.TEAMS[key].codes)
        if not seats:
            continue                                      # a team with no seat for this line is not offered
        teams.append({"key": key, "name": t(f"desks.catalog.team.{key}.name"), "description": t(f"desks.catalog.team.{key}.description"),
                      "seats": [{**_seat(s), "in_desk": s.slug in in_desk} for s in seats]})
    wanted = fold(query.strip()) if isinstance(query, str) and query.strip() else ""
    agents = []
    for a in sorted(installed.values(), key=lambda x: x.slug):
        text = fold(f"{a.slug} {a.display_name} {a.description or ''}")
        if wanted and wanted not in text:
            continue
        agents.append({"slug": a.slug, "name": a.display_name, "description": (a.description or "")[:200], "status": a.status, "in_desk": a.slug in in_desk})
    total = len(agents)
    return {"line": line, "variant": variant, "styles": style_names(), "templates": templates,
            "base_plantel": [{**_seat(s), "in_desk": s.slug in in_desk} for s in base], "teams": teams, "agents": agents[:MAX_AGENTS], "agents_total": total}
