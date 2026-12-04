"""What the chat does to make a desk (SPEC-036): `desk_dry_run` with the plan, then the creation tool with the draft it returned."""
from __future__ import annotations

from typing import Any, Callable


def draft(call: Callable[..., Any], args: dict, *, style: str = "intraday", agent: str | None = None) -> tuple[Any, Any]:
    """The dry run of a desk. `args` are the arguments of the plan (name, assets, capital, template, teams, ...); returns what `call` returns."""
    plan = {"style": style, **args}
    return call("desk_dry_run", plan, agent=agent) if agent else call("desk_dry_run", plan)


def create(call: Callable[..., Any], args: dict, *, style: str = "intraday", tool: str = "desk_create", agent: str | None = None) -> tuple[Any, Any]:
    """Dry run and creation in one step, like the chat after the owner's yes. A failed dry run returns its own answer."""
    made, err = draft(call, args, style=style, agent=agent)
    if err:
        return made, err
    body = {"draft_id": made["draft_id"]}
    return call(tool, body, agent=agent) if agent else call(tool, body)
