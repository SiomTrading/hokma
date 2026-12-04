"""Tools of the chief of a desk and of its team (SPEC-035, SPEC-036-A1): launch an agent of the desk, read its result, manage the routines of the desk, start the
executor, and bring agents and teams into the desk or take them out.

Every tool is tied to the desk of the caller (`exec_tools._desk`) and to the agents that belong to that desk. None of them takes or returns a key, a token
or an account number, none writes a file of an agent, a skill, the kit or a rule, and none sends an order: an agent that is launched works like any
other run, and the orders it proposes follow the level and the rules of the desk. Failures are classified (`ToolError`).
"""
from __future__ import annotations

import time
from typing import Any

from hokma.agents.service import AgentsError
from hokma.kit.exec_tools import _desk, _dump, _i, _o, _s, _text, _who
from hokma.kit.tool_registry import ToolError, ToolSet

TOOLSET = ToolSet()
MAX_WAIT = 90
MAX_BRING = 10
BLOCKED = {"not_desk_agent": "blocked", "job_not_found": "no_data", "desk_not_found": "no_data", "budget_exhausted": "refused", "awaiting_owner": "awaiting_owner",
           "desk_has_no_chief": "blocked"}


def _from_chat(c: Any) -> bool:
    """The request of the owner in the chat: a conversation and no task. A run that nobody watches always carries its task."""
    return c.conversation_id is not None and c.task_id is None


def _channel(c: Any) -> str:
    return "chat" if _from_chat(c) else "desk-chief"


def _fail(exc: Exception) -> ToolError:
    if isinstance(exc, AgentsError):
        from hokma.agents import errors

        return ToolError(BLOCKED.get(exc.code, "bad_input"), f"{exc.code}: {errors.message(exc.code, str(exc))}")
    return ToolError("bad_input", str(exc)[:300])


def _run(fn, *args: Any, **kwargs: Any):
    try:
        return fn(*args, **kwargs)
    except (AgentsError, ValueError, LookupError) as exc:
        if isinstance(exc, ToolError):
            raise
        raise _fail(exc) from None


def _job_id(a: dict) -> int:
    value = a.get("job_id")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ToolError("bad_input", "job_id must be the id of a routine (see desk_runs_list)", ["desk_runs_list"])
    return value


@TOOLSET.tool("desk_runs_list", "The routines of your desk: agent, instruction, schedule, on or off, next run (also in the zone of the routine), and the state and summary of the last run. Reads only.", {
    "desk_id": _i("Desk id.")}, ["desk_id"])
def desk_runs_list(u, c, a: dict) -> str:
    from hokma.scheduler import service

    desk_id = _desk(c, a["desk_id"])
    return _dump({"desk_id": desk_id, "runs": _run(service.list_desk_runs, desk_id)})


@TOOLSET.tool("desk_run_update", "Change a routine of your desk: the instruction, the schedule (expr as in schedule_run), the zone or the agent. Asked by the owner in the chat, a routine that was on stays on with the new content; any other call leaves it off.", {
    "desk_id": _i("Desk id."), "job_id": _i("Routine id (see desk_runs_list)."), "instruction": _s("New instruction."),
    "expr": _s("New schedule expression, for example 'cron 0 10 * * 1-5 America/New_York'."), "timezone": _s("New IANA zone, when expr carries none."),
    "agent": _s("Another active agent of the desk that will do the work.")}, ["desk_id", "job_id"], writes=True)
def desk_run_update(u, c, a: dict) -> str:
    from hokma.scheduler import service

    desk_id, job_id = _desk(c, a["desk_id"]), _job_id(a)
    if not any(a.get(k) for k in ("instruction", "expr", "timezone", "agent")):
        raise ToolError("bad_input", "give at least one of instruction, expr, timezone or agent")
    out = _run(service.desk_run_update, desk_id, job_id, who=_who(c), instruction=a.get("instruction"), expr=a.get("expr"), timezone=a.get("timezone"),
               agent=a.get("agent"), channel=_channel(c))
    return _dump({**out, "note": "on with the new content" if out["active"] else "saved off: the owner turns it on"})


@TOOLSET.tool("desk_run_pause", "Turn a routine of your desk off. The routine stays.", {"desk_id": _i("Desk id."), "job_id": _i("Routine id.")}, ["desk_id", "job_id"], writes=True)
def desk_run_pause(u, c, a: dict) -> str:
    from hokma.scheduler import service

    return _dump(_run(service.desk_run_pause, _desk(c, a["desk_id"]), _job_id(a), who=_who(c)))


@TOOLSET.tool("desk_run_resume", "Turn a routine of your desk on. Only the owner asking in the chat turns it on: any other call answers awaiting_owner and leaves it as it was.", {
    "desk_id": _i("Desk id."), "job_id": _i("Routine id.")}, ["desk_id", "job_id"], writes=True)
def desk_run_resume(u, c, a: dict) -> str:
    from hokma.scheduler import service

    return _dump(_run(service.desk_run_resume, _desk(c, a["desk_id"]), _job_id(a), who=_who(c)))


@TOOLSET.tool("desk_run_now", "Run a routine of your desk now, with its agent and its instruction. The next planned run does not move. Returns a run_id for desk_agent_result.", {
    "desk_id": _i("Desk id."), "job_id": _i("Routine id.")}, ["desk_id", "job_id"], writes=True)
def desk_run_now(u, c, a: dict) -> str:
    from hokma.scheduler import executor, service

    out = _run(service.desk_run_now, _desk(c, a["desk_id"]), _job_id(a), who=_who(c), channel=_channel(c))
    executor.request_wake()
    return _dump(out)


@TOOLSET.tool("desk_run_delete", "Delete a routine of your desk.", {"desk_id": _i("Desk id."), "job_id": _i("Routine id.")}, ["desk_id", "job_id"], writes=True)
def desk_run_delete(u, c, a: dict) -> str:
    from hokma.scheduler import service

    return _dump(_run(service.desk_run_delete, _desk(c, a["desk_id"]), _job_id(a), who=_who(c)))


@TOOLSET.tool("desk_agent_run", "Launch any active agent of your desk right now with an instruction, and read its result with desk_agent_result. The agent runs with the model the desk gave it and its tokens count against the weekly budget of the desk. An agent that is off in Settings is turned on. With wait_seconds (0 to 90) it waits for the result up to that time. If the executor is down, call desk_executor_start first.", {
    "desk_id": _i("Desk id."), "agent": _s("Slug of an agent of the desk (see desk_show)."), "instruction": _s("What the agent does: one thing, the context it needs, the output you expect."),
    "wait_seconds": _i("Seconds to wait for the result, 0 to 90. Default 0.")}, ["desk_id", "agent", "instruction"], writes=True)
def desk_agent_run(u, c, a: dict) -> str:
    from hokma.scheduler import executor, service

    desk_id = _desk(c, a["desk_id"])
    wait = a.get("wait_seconds", 0)
    if isinstance(wait, bool) or not isinstance(wait, int) or not 0 <= wait <= MAX_WAIT:
        raise ToolError("bad_input", f"wait_seconds must be a whole number from 0 to {MAX_WAIT}")
    agent = _text(a.get("agent"), "agent", 80)
    out = _run(service.start_desk_now, desk_id, agent=agent, instruction=_text(a.get("instruction"), "instruction", 3000), who=_who(c), channel=_channel(c))
    executor.request_wake()                                             # the app starts the executor if it is down and looks at the jobs now
    if wait:
        end = time.monotonic() + wait
        while time.monotonic() < end:
            time.sleep(1.0)
            state = _run(service.desk_now_result, desk_id, out["run_id"], who=_who(c))
            if state["status"] not in ("queued", "running"):
                return _dump({**out, **state})
        return _dump({**out, **_run(service.desk_now_result, desk_id, out["run_id"], who=_who(c))})
    return _dump(out)


@TOOLSET.tool("desk_agent_result", "The state of an agent run you launched (queued, running, done, failed or skipped) with its summary, error, permissions denied, tokens, start and end. Without run_id, the last 10 immediate runs of your desk.", {
    "desk_id": _i("Desk id."), "run_id": _i("The run_id that desk_agent_run or desk_run_now returned.")}, ["desk_id"])
def desk_agent_result(u, c, a: dict) -> str:
    from hokma.scheduler import service

    run_id = a.get("run_id")
    if run_id is not None and (isinstance(run_id, bool) or not isinstance(run_id, int) or run_id < 1):
        raise ToolError("bad_input", "run_id must be the id that desk_agent_run returned")
    return _dump(_run(service.desk_now_result, _desk(c, a["desk_id"]), run_id, who=_who(c)))


def _queued(desk_id: int) -> int:
    from hokma.db import get_database
    from hokma.scheduler import service

    with get_database().read() as unit:
        return sum(1 for j in service._now_jobs(unit, desk_id) if j.is_active)


@TOOLSET.tool("desk_executor_status", "Whether the executor of scheduled tasks and runs is on: its last tick, the runs going, and the immediate runs of your desk that wait.", {
    "desk_id": _i("Desk id.")}, ["desk_id"])
def desk_executor_status(u, c, a: dict) -> str:
    from hokma.scheduler import executor

    desk_id = _desk(c, a["desk_id"])
    return _dump({**executor.status(), "desk_id": desk_id, "queued_runs_of_desk": _queued(desk_id)})


@TOOLSET.tool("desk_executor_start", "Start the executor if it is off, wait up to 20 seconds for it, and turn on the agents of your desk that are off in Settings. Answers started, already_on or could_not_start with the cause.", {
    "desk_id": _i("Desk id.")}, ["desk_id"], writes=True)
def desk_executor_start(u, c, a: dict) -> str:
    from hokma.db import get_database
    from hokma.desks import service as desks
    from hokma.scheduler import executor

    desk_id = _desk(c, a["desk_id"])
    with get_database().read() as unit:
        desk = unit.desks.find(desk_id)
    turned_on = desks.ensure_agents_on(desk.project_id) if desk is not None else []
    if executor.status()["state"] == "on":
        return _dump({"result": "already_on", "turned_on_agents": turned_on, **executor.status()})
    if not executor.request_wake():
        return _dump({"result": "could_not_start", "cause": "the folder of the executor cannot be written", "turned_on_agents": turned_on})
    if executor.wait_until_on():
        return _dump({"result": "started", "turned_on_agents": turned_on, **executor.status()})
    return _dump({"result": "could_not_start", "cause": "Hokma did not answer in 20 seconds: the app may be closed. Open Hokma and ask again.", "turned_on_agents": turned_on})


# ---------------------------------------------------------------------------------------------------------------- the team of the desk (SPEC-036-A1)

def _team_call(fn, *args: Any, **kwargs: Any):
    from hokma.desks.errors import DeskError

    try:
        return fn(*args, **kwargs)
    except DeskError as exc:
        raise ToolError("blocked" if exc.code in ("chief_required",) else "bad_input", f"{exc.code}: {exc.message}") from None


@TOOLSET.tool("desk_add_agents", "Bring agents that already exist into your desk (1 to 10 slugs from desk_catalog_list). Each one enters with its default model unless models gives another. An agent that is off in Settings is turned on. Answers one result per agent: added, already_in_desk, not_found, could_not_turn_on or chief_seat. It never creates or edits an agent.", {
    "desk_id": _i("Desk id."), "agents": {"type": "array", "items": {"type": "string"}, "description": "Slugs of the agents to bring, 1 to 10."},
    "models": _o("Optional {slug: haiku|sonnet|opus}.")}, ["desk_id", "agents"], writes=True)
def desk_add_agents(u, c, a: dict) -> str:
    from hokma.desks import team

    desk_id = _desk(c, a["desk_id"])
    slugs = a.get("agents")
    if not isinstance(slugs, list) or not 1 <= len(slugs) <= MAX_BRING or not all(isinstance(x, str) and x.strip() for x in slugs):
        raise ToolError("bad_input", f"agents is a list of 1 to {MAX_BRING} slugs")
    models = a.get("models") if isinstance(a.get("models"), dict) else {}
    return _dump(_team_call(team.add_agents, desk_id, [x.strip() for x in slugs], models))


@TOOLSET.tool("desk_add_team", "Bring a whole team into your desk: a key of desk_catalog_list teams (analysts, debate, risk_committee, investors, earnings_drift, execution) or a template (minimal, standard, custom, or template:debate: plain debate is the team Jonah, Simon and Amos). Only the members that are missing enter; the ones already there are reported as already_in_desk. It never replaces your team.", {
    "desk_id": _i("Desk id."), "team": _s("Key of a team or of a template.")}, ["desk_id", "team"], writes=True)
def desk_add_team(u, c, a: dict) -> str:
    from hokma.desks import team

    desk_id = _desk(c, a["desk_id"])
    return _dump(_team_call(team.add_team, desk_id, _text(a.get("team"), "team", 40)))


@TOOLSET.tool("desk_remove_agent", "Take an agent out of your desk (its slug or its own name). The agent stays installed and in the other desks. The chief cannot be taken out.", {
    "desk_id": _i("Desk id."), "agent": _s("Slug or name of the agent.")}, ["desk_id", "agent"], writes=True)
def desk_remove_agent(u, c, a: dict) -> str:
    from hokma.desks import team

    desk_id = _desk(c, a["desk_id"])
    return _dump(_team_call(team.remove_agent, desk_id, _text(a.get("agent"), "agent", 80)))


TOOLS = TOOLSET.tools
