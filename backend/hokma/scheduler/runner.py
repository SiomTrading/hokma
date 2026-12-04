"""One scheduled run: a task row, a task run, a `claude -p` process, and the result back in the database.

The run is unattended: any permission request the agent makes is denied (nobody is there to answer) and recorded in
`guard_events`. Tokens and cost come from the `result` line of the stream-json output, the same source the chat uses.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from hokma.agents.files import TIER_MODEL
from hokma.db import Actor, Conflict, Database, DbError
from hokma.db.models import ScheduledJob, Task
from hokma.engine import stream
from hokma.engines.base import EngineContext, EngineError
from hokma.engine.dbstore import DbChatStore
from hokma.engines import catalog
from hokma.engines.claude_code import ClaudeCodeAdapter
from hokma.engines.registry import build_adapter, tier_of
from hokma.i18n import t
from hokma.kit import instructions
from hokma.kit.launch import LaunchSpec, prepare_claude_launch
from hokma.power import resume
from hokma.permissions import checkpoints, guard_log, modes
from hokma.scheduler import schedule

log = logging.getLogger("hokma.scheduler")

RUN_FLAGS = ["-p", "--output-format", "stream-json", "--input-format", "stream-json", "--verbose",
             "--permission-prompt-tool", "stdio"]
SECRET_ENV = ("HOKMA_SESSION_TOKEN", "HOKMA_TOKEN")
MAX_SUMMARY = 3900
SYSTEM = Actor.system("scheduler")


@dataclass
class RunOutcome:
    job_id: int
    task_id: int | None
    status: str                   # done | failed | skipped
    detail: str = ""
    denied: int = 0               # permission requests refused during a `done` run (it did not do everything)
    late_planned: str | None = None   # the planned time of a run that went out late (Hokma was closed)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def advance(job: ScheduledJob, now: datetime) -> tuple[datetime | None, bool]:
    """(next run time, keep the job on). A `once` job turns itself off after it fires or is skipped.

    An `interval` job counts from the tick that really fired (or skipped) it, not from the planned time: a late tick
    shifts the following runs. Accepted decision (bug 1140); `test_an_interval_counts_from_the_real_tick` pins it."""
    if job.schedule_kind == "once":
        return None, False
    following = schedule.next_run(job.schedule_kind, job.schedule_expr, job.timezone, now)
    return following, following is not None


def skip(db: Database, job: ScheduledJob, now: datetime, reason: str, window: timedelta = resume.WINDOW) -> RunOutcome:
    """The run did not happen: the agent is off, or it fell due before the late window (`asked`: the owner is asked)."""
    following, keep = advance(job, now)
    planned = job.next_run_at or ""
    body = (t("sched.skip.agent_off", planned=planned) if reason == "agent_off" else
            t("sched.skip.asked", planned=planned, hours=int(window.total_seconds() // 3600)) if reason == "asked"
            else t("sched.skip.budget", planned=planned) if reason == "budget"
            else t("sched.skip.missed", planned=planned))
    with db.write() as u:
        u.scheduled_jobs.update(job.id, next_run_at=following)
        if not keep:
            u.scheduled_jobs.set_active(job.id, False)
        u.journal.add("note", t("sched.journal.skipped", name=job.name), actor=SYSTEM, outcome="partial",
                      agent_slug=job.agent_slug, body=body,
                      refs={"scheduled_job": job.id, "planned": job.next_run_at, "reason": reason})
    return RunOutcome(job.id, None, "skipped", reason)


def _desk_of(u, name: str, agent) -> tuple[int | None, str]:
    """The project of the desk a job belongs to and the model the desk gave this agent (SPEC-035): the run of a desk is a task of its project, so its
    tokens count against the weekly budget of the desk and the tools of the desk know which desk the run works for. Any other job: no project and
    the global model of the agent."""
    from hokma.scheduler.service import desk_of_job

    desk_id = desk_of_job(name)
    desk = u.desks.find(desk_id) if desk_id is not None else None
    if desk is None:
        return None, TIER_MODEL[agent.model_tier]
    member = u.desks.find_agent(desk.id, agent.slug)
    return desk.project_id, (member.model if member is not None and member.model else TIER_MODEL[agent.model_tier])


def over_budget(db: Database, name: str) -> bool:
    """True when the job is a run of a desk whose weekly token budget is spent (SPEC-035: the autonomy of the chief stops at the budget)."""
    from hokma.desks import service as desks
    from hokma.desks.errors import DeskError
    from hokma.scheduler.service import desk_of_job

    desk_id = desk_of_job(name)
    if desk_id is None:
        return False
    with db.read() as u:
        desk = u.desks.find(desk_id)
    if desk is None:
        return False
    try:
        desks.assert_can_run(desk.project_id, db=db)
    except DeskError:
        return True
    return False


@dataclass
class TaskJob:
    """A task that nobody scheduled, seen by the code that runs a job: it has the name, the agent and the prompt, and no schedule."""
    id: int | None
    name: str
    agent_slug: str
    prompt: str


def _prepare_task(db: Database, task: Task, now: datetime) -> tuple[TaskJob, str] | RunOutcome | None:
    """Claim a task that already exists (created by the chief with `task_create`) and open its run. None when its agent is off."""
    try:
        with db.write() as u:
            agent = u.agents.find(task.assigned_agent or "")
            if agent is None or agent.status != "active":
                return None
            _, model = _desk_of_project(u, task.project_id, agent)
            u.tasks.claim(task.id, agent.slug, actor=SYSTEM, run_model=model)
            body = f"{task.title}\n\n{task.body}" if task.body else task.title
            return TaskJob(None, task.title, agent.slug, body), model
    except Conflict as exc:
        return RunOutcome(0, task.id, "skipped", str(exc))


def _desk_of_project(u, project_id: int | None, agent) -> tuple[int | None, str]:
    desk = u.desks.by_project(project_id) if project_id is not None else None
    if desk is None:
        return None, TIER_MODEL[agent.model_tier]
    member = u.desks.find_agent(desk.id, agent.slug)
    return desk.id, (member.model if member is not None and member.model else TIER_MODEL[agent.model_tier])


def _prepare(db: Database, job: ScheduledJob, now: datetime, move_on: bool = True) -> tuple[int, str] | RunOutcome | None:
    """Create the task, claim it, open the run and move the job on, in one transaction (so it can fire only once).
    `move_on=False` (a run the owner asked for now) leaves `next_run_at` and the on/off state as they were."""
    following, keep = advance(job, now) if move_on else (job.next_run_at, True)
    try:
        with db.write() as u:
            agent = u.agents.find(job.agent_slug)
            if agent is None or agent.status != "active":
                return None
            project_id, model = _desk_of(u, job.name, agent)
            task = u.tasks.create(job.name, actor=SYSTEM, body=job.prompt, assigned_agent=agent.slug, status="ready", project_id=project_id,
                                  requires_review=False if project_id is not None else None,
                                  requires_approval=False if project_id is not None else None)
            u.tasks.claim(task.id, agent.slug, actor=SYSTEM, run_model=model)
            u.scheduled_jobs.mark_ran(job.id, task_id=task.id, last_run_at=now, next_run_at=following)
            if not keep:
                u.scheduled_jobs.set_active(job.id, False)
            return task.id, model
    except Conflict as exc:
        return RunOutcome(job.id, None, "skipped", str(exc))


class JobRunner:
    def __init__(self, db: Database, *, launch: Callable[[], LaunchSpec] = prepare_claude_launch,
                 claude_bin: str | None = None, session_token: str = "") -> None:
        self.db, self.launch, self.claude_bin, self.session_token = db, launch, claude_bin, session_token
        self.adapters = {"claude_code": ClaudeCodeAdapter(self)}
        self._denied: dict[int, int] = {}                      # task id -> permission requests refused in that run

    async def run(self, job: ScheduledJob, now: datetime | None = None, *, move_on: bool = True,
                  late_planned: str | None = None) -> RunOutcome:
        now = now or _now()
        if over_budget(self.db, job.name):                      # the desk spent its week: nothing new starts (a run already going is never cut)
            return skip(self.db, job, now, "budget") if move_on else RunOutcome(job.id, None, "skipped", "budget")
        prepared = _prepare(self.db, job, now, move_on)
        if isinstance(prepared, RunOutcome):
            return prepared
        if prepared is None:
            return skip(self.db, job, now, "agent_off") if move_on else RunOutcome(job.id, None, "skipped", "agent_off")
        task_id, model = prepared
        with self.db.read() as u:
            max_seconds = u.tasks.get(task_id).max_runtime_seconds
        try:
            text, usage = await asyncio.wait_for(self._execute(job, task_id, model), max_seconds)
        except asyncio.TimeoutError:
            return self._fail(job, task_id, t("sched.error.timeout", seconds=max_seconds), "timed_out", late=late_planned)
        except asyncio.CancelledError:                                # bug 1134: shutdown, restart or update mid-run
            self._fail(job, task_id, t("sched.error.interrupted"), "crashed", late=late_planned)
            raise
        except _RunFailed as exc:
            return self._fail(job, task_id, str(exc), "failure", exc.usage, late=late_planned)
        except Exception as exc:                                      # never leave a task running
            log.exception("scheduled run %s crashed", job.name)
            return self._fail(job, task_id, f"{type(exc).__name__}: {exc}", "crashed", late=late_planned)
        return self._finish(job, task_id, text, usage, late_planned)

    async def run_task(self, task: Task, now: datetime | None = None) -> RunOutcome:
        """The same run as `run`, for a task that exists already (SPEC-035: the tasks the chief of a desk creates run on their own). It claims the task,
        runs its agent unattended with the model the desk gave it and writes the result in the task."""
        now = now or _now()
        prepared = _prepare_task(self.db, task, now)
        if isinstance(prepared, RunOutcome):
            return prepared
        if prepared is None:
            return RunOutcome(0, task.id, "skipped", "agent_off")
        job, model = prepared
        with self.db.read() as u:
            max_seconds = u.tasks.get(task.id).max_runtime_seconds
        try:
            text, usage = await asyncio.wait_for(self._execute(job, task.id, model), max_seconds)
        except asyncio.TimeoutError:
            return self._fail(job, task.id, t("sched.error.timeout", seconds=max_seconds), "timed_out")
        except asyncio.CancelledError:
            self._fail(job, task.id, t("sched.error.interrupted"), "crashed")
            raise
        except _RunFailed as exc:
            return self._fail(job, task.id, str(exc), "failure", exc.usage)
        except Exception as exc:
            log.exception("task %s crashed", task.id)
            return self._fail(job, task.id, f"{type(exc).__name__}: {exc}", "crashed")
        return self._finish(job, task.id, text, usage, None)

    # ------------------------------------------------------------------ process

    async def _execute(self, job: ScheduledJob, task_id: int, model: str) -> tuple[str, dict[str, Any]]:
        spec = self.launch()
        mode = modes.current_mode(self.db)                      # the same mode as the chat: profile.permission_mode
        if modes.snapshots_wanted(mode):
            try:
                await asyncio.to_thread(checkpoints.take, spec.cwd, f"task-{task_id}")
            except Exception:
                log.exception("restore point before %s failed", job.name)
        adapter, connection, model = self.resolve_engine(model)
        ctx = EngineContext(conversation_id="", model=model, cwd=spec.cwd, agent=job.agent_slug, mode=mode,
                            task_id=str(task_id), connection=connection,
                            instructions=instructions.build(spec.cwd, job.agent_slug),
                            extra={"base_flags": RUN_FLAGS, "no_session_flags": True})
        try:
            eng = await adapter.open(ctx)
        except EngineError as exc:
            raise _RunFailed(t("sched.error.no_claude") if exc.code == "claude_not_found" else exc.message) from exc
        try:
            pid = getattr(eng, "pid", None)
            if pid:
                with self.db.write() as u:
                    run = u.task_runs.current(task_id)
                    if run is not None:
                        u.task_runs.set_pid(run.id, pid)
            current, last_text = "", ""
            async for ev in eng.send([{"type": "text", "text": job.prompt}]):
                kind = ev["type"]
                if kind == "tool_result":
                    self._record_blocks()
                elif kind == "text":
                    current += ev["text"]
                elif kind == "message_break":
                    if current.strip():
                        last_text = current
                    current = ""
                elif kind == "permission_request":
                    await self._deny(eng, job, task_id, ev)
                elif kind == "error":
                    raise _RunFailed(str(ev.get("message") or "error")[:500] if ev.get("code") != "engine_exited"
                                     else t("sched.error.exited", detail=str(ev.get("message", ""))[-300:]))
                elif kind == "done":
                    usage = ev.get("usage") or {"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cost_usd": 0.0}
                    return str(ev.get("result") or current or last_text or ""), usage
            raise _RunFailed(t("sched.error.exited", detail=""))
        finally:
            self._record_blocks()
            await eng.close()

    def resolve_engine(self, model: str):
        """The adapter, connection and concrete model of a scheduled run: the default connection (Claude Code when
        there is none or it is Claude Code, as before 0.0.9)."""
        with self.db.read() as u:
            default = u.engine_connections.default()
        if default is None or default.engine == "claude_code":
            return self.adapters["claude_code"], None, model
        conn = DbChatStore._conn(default)
        adapter = self.adapters.get(default.engine) or self.adapters.setdefault(default.engine,
                                                                               build_adapter(default.engine, self))
        return adapter, conn, catalog.tier_model(conn, tier_of(model)) or ""

    def _record_blocks(self) -> None:
        """Refusals of the always-on protections during this run go to `guard_events` (nobody watches a chat)."""
        try:
            guard_log.drain(self.db)
        except Exception:
            log.exception("could not read the protection log")

    async def _deny(self, eng: Any, job: ScheduledJob, task_id: int, ev: dict[str, Any]) -> None:
        if (ev.get("input") or {}).get("cancelled"):
            return
        tool = str(ev.get("tool", ""))
        self._denied[task_id] = self._denied.get(task_id, 0) + 1
        await eng.answer_permission(str(ev.get("request_id", "")), False, t("sched.permission.denied"), ev.get("input"))
        with self.db.write() as u:
            u.guard_events.record("permission", "blocked", "unattended scheduled run: nobody can answer",
                                  agent_slug=job.agent_slug, tool=tool, task_id=task_id)

    # ------------------------------------------------------------------ result

    def _finish(self, job: ScheduledJob, task_id: int, text: str, usage: dict[str, Any],
                late: str | None = None) -> RunOutcome:
        summary = (text.strip() or t("sched.result.empty"))[:MAX_SUMMARY]
        denied = self._denied.pop(task_id, 0)
        if denied:                         # bug 1129: "finished" alone would hide that part of the work was refused
            summary = (t("sched.result.denied", count=denied) + "\n\n" + summary)[:MAX_SUMMARY]
        with self.db.write() as u:
            run = u.task_runs.current(task_id)
            if run is not None:
                u.task_runs.add_tokens(run.id, usage["tokens_in"], usage["tokens_out"])
            u.tasks.complete(task_id, summary, actor=SYSTEM,
                             metadata={"scheduled_job": job.id, "cache_read": usage["cache_read"],
                                       "cost_usd": usage["cost_usd"], "denied": denied})
            u.journal.add("action", t("sched.journal.done", name=job.name), actor=SYSTEM,
                          outcome="partial" if denied else "success",
                          agent_slug=job.agent_slug, task_id=task_id, body=summary[:2000],
                          refs={"scheduled_job": job.id, **({"late_planned": late} if late else {})})
        return RunOutcome(job.id, task_id, "done", summary, denied, late)

    def _fail(self, job: ScheduledJob, task_id: int, error: str, outcome: str,
              usage: dict[str, Any] | None = None, late: str | None = None) -> RunOutcome:
        self._denied.pop(task_id, None)
        try:
            with self.db.write() as u:
                run = u.task_runs.current(task_id)
                if run is not None and usage:
                    u.task_runs.add_tokens(run.id, usage["tokens_in"], usage["tokens_out"])
                u.tasks.fail(task_id, error)
                u.journal.add("alert", t("sched.journal.failed", name=job.name), actor=SYSTEM, outcome="failure",
                              agent_slug=job.agent_slug, task_id=task_id, body=error[:2000],
                              refs={"scheduled_job": job.id, "outcome": outcome,
                                    **({"late_planned": late} if late else {})})
        except DbError:
            log.exception("could not record the failure of %s", job.name)
        return RunOutcome(job.id, task_id, "failed", error, late_planned=late)


class _RunFailed(Exception):
    def __init__(self, message: str, usage: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.usage = usage
