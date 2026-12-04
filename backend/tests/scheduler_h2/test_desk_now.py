"""SPEC-035 (task 3568): the chief of a desk launches an agent of its desk right now and reads its result, runs a routine now without moving it, and the tasks
it creates run on their own. Everything runs through the same `JobRunner` as a routine, with the fake claude of the scheduler tests."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone

import pytest

from agents_support import db, work  # noqa: F401  (fixtures)
from hokma.agents.service import AgentService, AgentsError
from hokma.broker.service import Who
from hokma.db import Actor
from hokma.desks import service as desks
from hokma.scheduler import service as jobs
from hokma.scheduler.service import MAX_DESK_NOW, desk_now_result, desk_run_now, list_desk_runs, schedule_desk_run, start_desk_now
from test_scheduler_jobs import _job, make_scheduler, wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake claude is a POSIX script")

CHIEF = Who(agent="desk-chief")


@pytest.fixture
def desk(db, work):
    service = AgentService(db)
    for slug in ("desk-chief", "hugo", "risk"):
        service.set_status(slug, "active")
    made = desks.create_desk(name="NQ desk", capital=1000, template="minimal", token_budget=1000, db=db)
    return made["id"]


def code_of(call):
    with pytest.raises(AgentsError) as err:
        call()
    return err.value.code


def now_jobs(db, desk_id):
    with db.read() as u:
        return [j for j in u.scheduled_jobs.list() if j.name.startswith(f"desk-{desk_id}-now-")]


def test_a_launch_is_a_once_job_that_is_on_approved_and_due_and_it_is_not_a_routine(db, desk):
    out = start_desk_now(desk, agent="hugo", instruction="Give me the last 5 daily bars of NQ.", who=CHIEF, db=db, channel="desk-chief")
    (job,) = now_jobs(db, desk)
    assert out["status"] == "queued" and out["run_id"] == job.id and out["agent"] == "hugo"
    assert (job.schedule_kind, job.is_active, job.agent_slug) == ("once", True, "hugo") and job.approval_id is not None and job.next_run_at
    assert "last 5 daily bars" in job.prompt and "Work only on this desk" in job.prompt
    with db.read() as u:
        approval = u.approvals.get(job.approval_id) if hasattr(u.approvals, "get") else None
    assert approval is None or "on its own initiative" in (approval.note or "")
    assert list_desk_runs(desk, db=db) == []                                       # the panel and desk_runs_list never show it


def test_an_immediate_run_does_not_count_for_the_ten_routines_and_has_its_own_ceiling_of_five(db, desk):
    for n in range(10):
        schedule_desk_run(desk, expr=f"every {n + 1}h", instruction=f"Routine number {n}.", who=CHIEF, db=db)
    assert code_of(lambda: schedule_desk_run(desk, expr="every 20h", instruction="One too many.", who=CHIEF, db=db)) == "too_many_runs"
    for n in range(MAX_DESK_NOW):
        start_desk_now(desk, agent="hugo", instruction=f"Task {n}.", who=CHIEF, db=db)
    assert code_of(lambda: start_desk_now(desk, agent="hugo", instruction="The sixth.", who=CHIEF, db=db)) == "too_many_now_runs"
    assert len(now_jobs(db, desk)) == MAX_DESK_NOW and len(list_desk_runs(desk, db=db)) == 10


def test_only_an_active_agent_of_this_desk_can_be_launched_by_an_agent_of_this_desk(db, desk):
    assert code_of(lambda: start_desk_now(desk, agent="joel", instruction="x", who=CHIEF, db=db)) == "not_desk_agent"          # not on the desk
    assert code_of(lambda: start_desk_now(desk, agent="hugo", instruction="x", who=Who(agent="iris"), db=db)) == "not_desk_agent"   # the caller is not on the desk
    with db.write() as u:
        u.desks.set_agent(desk, "hugo", active=False)
    assert code_of(lambda: start_desk_now(desk, agent="hugo", instruction="x", who=CHIEF, db=db)) == "not_desk_agent"
    assert code_of(lambda: start_desk_now(999, agent="hugo", instruction="x", who=CHIEF, db=db)) == "desk_not_found"
    assert code_of(lambda: start_desk_now(desk, agent="risk", instruction="  ", who=CHIEF, db=db)) == "prompt_required"
    assert now_jobs(db, desk) == []


def test_an_agent_that_is_off_in_settings_is_turned_on_before_it_runs(db, desk):
    AgentService(db).set_status("risk", "off")
    start_desk_now(desk, agent="risk", instruction="Check the exposure.", who=CHIEF, db=db)
    with db.read() as u:
        assert u.agents.find("risk").status == "active"


def spend(db, desk_id, tokens):
    with db.write() as u:
        project = u.desks.find(desk_id).project_id
        task = u.tasks.create("spent", actor=SYSTEM, project_id=project, assigned_agent="hugo", status="ready")
        u.tasks.claim(task.id, "hugo", actor=SYSTEM, run_model="sonnet")
        u.task_runs.add_tokens(u.task_runs.current(task.id).id, tokens, 0)


from hokma.db import Actor  # noqa: E402

SYSTEM = Actor.system("test")


def test_a_desk_over_its_weekly_budget_launches_nothing_and_creates_nothing(db, desk):
    spend(db, desk, 5000)
    assert code_of(lambda: start_desk_now(desk, agent="hugo", instruction="More work.", who=CHIEF, db=db)) == "budget_exhausted"
    assert now_jobs(db, desk) == []


def test_the_scheduler_runs_the_launch_once_as_a_task_of_the_desk_with_its_model_and_the_result_is_read(db, desk, work):
    out = start_desk_now(desk, agent="hugo", instruction="Say pong.", who=CHIEF, db=db)
    assert desk_now_result(desk, out["run_id"], who=CHIEF, db=db)["status"] == "queued"

    async def go():
        scheduler = make_scheduler(db, work)
        scheduler.process_due(datetime.now(timezone.utc))
        assert await wait_until(lambda: not scheduler.running_ids() and desk_now_result(desk, out["run_id"], who=CHIEF, db=db)["status"] == "done")
        scheduler.process_due(datetime.now(timezone.utc))                      # a second pass does not run it again
        await asyncio.sleep(0.2)

    asyncio.run(go())
    assert len(work.entries("start")) == 1
    state = desk_now_result(desk, out["run_id"], who=CHIEF, db=db)
    assert state["status"] == "done" and state["summary"] and state["denied"] == 0 and state["started_at"] and state["ended_at"]
    job = _job(db, out["run_id"])
    assert job.is_active is False                                              # a once job turns itself off
    with db.read() as u:
        task = u.tasks.get(job.last_task_id)
        project = u.desks.find(desk).project_id
        assert task.project_id == project and task.assigned_agent == "hugo"      # tokens count against the desk
        assert u.task_runs.list(task.id)[-1].model == u.desks.find_agent(desk, "hugo").model
    last = desk_now_result(desk, None, who=CHIEF, db=db)
    assert [r["run_id"] for r in last["runs"]] == [out["run_id"]]


def test_a_launch_that_fails_says_failed_with_its_error(db, desk, work):
    out = start_desk_now(desk, agent="hugo", instruction="[error] fail please", who=CHIEF, db=db)

    async def go():
        scheduler = make_scheduler(db, work)
        scheduler.process_due(datetime.now(timezone.utc))
        assert await wait_until(lambda: not scheduler.running_ids())

    asyncio.run(go())
    state = desk_now_result(desk, out["run_id"], who=CHIEF, db=db)
    assert state["status"] == "failed" and "simulated failure" in (state["error"] or "")


def test_a_run_of_a_desk_that_spent_its_week_is_skipped_not_run(db, desk, work):
    out = start_desk_now(desk, agent="hugo", instruction="Say pong.", who=CHIEF, db=db)
    spend(db, desk, 5000)                                                     # the week is spent after the launch was queued

    async def go():
        scheduler = make_scheduler(db, work)
        scheduler.process_due(datetime.now(timezone.utc))
        await asyncio.sleep(0.3)

    asyncio.run(go())
    assert work.entries("start") == []
    assert desk_now_result(desk, out["run_id"], who=CHIEF, db=db)["status"] == "skipped"


def test_run_now_of_a_routine_runs_it_with_its_agent_and_does_not_move_the_routine(db, desk, work):
    routine = schedule_desk_run(desk, expr="daily 08:30", instruction="Say pong.", who=CHIEF, db=db, agent="risk", active=True, channel="desk-chief")
    before = _job(db, routine["job_id"])
    out = desk_run_now(desk, routine["job_id"], who=CHIEF, channel="desk-chief", db=db)
    assert out["agent"] == "risk" and out["run_id"] != routine["job_id"]

    async def go():
        scheduler = make_scheduler(db, work)
        scheduler.process_due(datetime.now(timezone.utc))
        assert await wait_until(lambda: not scheduler.running_ids() and desk_now_result(desk, out["run_id"], who=CHIEF, db=db)["status"] == "done")

    asyncio.run(go())
    after = _job(db, routine["job_id"])
    assert (after.next_run_at, after.is_active, after.last_task_id) == (before.next_run_at, True, None)


def test_the_finished_immediate_runs_older_than_30_days_are_deleted_and_the_rest_stay(db, desk):
    old = start_desk_now(desk, agent="hugo", instruction="Old.", who=CHIEF, db=db)
    new = start_desk_now(desk, agent="hugo", instruction="New.", who=CHIEF, db=db)
    with db.write() as u:
        u.scheduled_jobs.set_active(old["run_id"], False)
        u.session.execute("UPDATE scheduled_jobs SET last_run_at = :t WHERE id = :i", {"t": "2020-01-01 00:00:00", "i": old["run_id"]})
    assert jobs.purge_old_now(db) == 1
    assert [j.id for j in now_jobs(db, desk)] == [new["run_id"]]


def test_the_ready_tasks_of_the_chief_run_on_their_own_and_only_those(db, desk, work):
    chief_actor = Actor.agent("desk-chief")
    with db.write() as u:
        project = u.desks.find(desk).project_id
        mine = u.tasks.create("Bars of NQ", actor=chief_actor, body="Say pong.", project_id=project, assigned_agent="hugo", status="ready")
        outside = u.tasks.create("Elsewhere", actor=chief_actor, body="Say pong.", project_id=None, assigned_agent="hugo", status="ready")
        not_on_desk = u.tasks.create("Foreign", actor=chief_actor, body="Say pong.", project_id=project, assigned_agent="joel-dev-python", status="ready")
        owner_made = u.tasks.create("By the owner", actor=Actor.human("Ana"), body="Say pong.", project_id=project, assigned_agent="hugo", status="ready")
        own = u.tasks.create("For itself", actor=chief_actor, body="Say pong.", project_id=project, assigned_agent="desk-chief", status="ready")
        stale = u.tasks.create("Old one", actor=chief_actor, body="Say pong.", project_id=project, assigned_agent="hugo", status="ready")
        u.session.execute("UPDATE tasks SET created_at = :t WHERE id = :i", {"t": "2020-01-01 00:00:00", "i": stale.id})

    async def go():
        scheduler = make_scheduler(db, work)
        started = scheduler.run_ready_tasks(datetime.now(timezone.utc))
        assert started == [mine.id]
        assert await wait_until(lambda: not scheduler._running_tasks)
        assert scheduler.run_ready_tasks(datetime.now(timezone.utc)) == []        # done: nothing is started twice

    asyncio.run(go())
    with db.read() as u:
        done = u.tasks.get(mine.id)
        assert done.status == "done" and done.result_summary
        assert [u.tasks.get(t.id).status for t in (outside, not_on_desk, owner_made, stale, own)] == ["ready"] * 5
    assert len(work.entries("start")) == 1


def test_a_desk_without_budget_does_not_start_its_ready_tasks(db, desk, work):
    with db.write() as u:
        project = u.desks.find(desk).project_id
        task = u.tasks.create("Bars", actor=Actor.agent("desk-chief"), body="Say pong.", project_id=project, assigned_agent="hugo", status="ready")
    spend(db, desk, 5000)

    async def go():
        scheduler = make_scheduler(db, work)
        assert scheduler.run_ready_tasks(datetime.now(timezone.utc)) == []

    asyncio.run(go())
    with db.read() as u:
        assert u.tasks.get(task.id).status == "ready"


def test_a_task_made_by_an_agent_of_another_desk_is_not_run_and_one_of_the_desk_is(db, desk, work):
    other = desks.create_desk(name="ES desk", capital=1000, template="minimal", token_budget=1000, db=db)
    with db.write() as u:
        project_a = u.desks.find(desk).project_id
        project_b = u.desks.find(other["id"]).project_id
        u.session.execute("DELETE FROM desk_agents WHERE desk_id = :d AND agent_slug = 'risk'", {"d": desk})     # risk is a member of B only
        crossed = u.tasks.create("Crossed", actor=Actor.agent("risk"), body="Say pong.", project_id=project_a, assigned_agent="hugo", status="ready")
        legit = u.tasks.create("Legit", actor=Actor.agent("desk-chief"), body="Say pong.", project_id=project_a, assigned_agent="hugo", status="ready")

    async def go():
        scheduler = make_scheduler(db, work)
        assert scheduler.run_ready_tasks(datetime.now(timezone.utc)) == [legit.id]
        assert await wait_until(lambda: not scheduler._running_tasks)
        scheduler.run_ready_tasks(datetime.now(timezone.utc))

    asyncio.run(go())
    with db.read() as u:
        assert u.tasks.get(crossed.id).status == "ready" and u.tasks.get(legit.id).status == "done"
        assert [c.body for c in u.tasks.detail(crossed.id).comments].count(f"Not run: its creator 'risk' is not an active agent of the desk of project {project_a}.") == 1
    assert project_b != project_a


def test_a_task_whose_creator_left_the_desk_does_not_run(db, desk, work):
    with db.write() as u:
        project = u.tasks and u.desks.find(desk).project_id
        task = u.tasks.create("By a leaver", actor=Actor.agent("risk"), body="Say pong.", project_id=project, assigned_agent="hugo", status="ready")
        u.session.execute("DELETE FROM desk_agents WHERE desk_id = :d AND agent_slug = 'risk'", {"d": desk})

    async def go():
        scheduler = make_scheduler(db, work)
        assert scheduler.run_ready_tasks(datetime.now(timezone.utc)) == []

    asyncio.run(go())
    with db.read() as u:
        assert u.tasks.get(task.id).status == "ready"


def test_a_task_last_edited_by_an_agent_outside_the_desk_does_not_run(db, desk, work):
    with db.write() as u:
        project = u.desks.find(desk).project_id
        task = u.tasks.create("Edited", actor=Actor.agent("desk-chief"), body="Say pong.", project_id=project, assigned_agent="hugo", status="ready")
        u.session.execute("DELETE FROM desk_agents WHERE desk_id = :d AND agent_slug = 'risk'", {"d": desk})
        u.tasks.update(task.id, actor=Actor.agent("risk"), body="Do something else.")          # content changed by an outsider (as if a guard had failed)

    async def go():
        scheduler = make_scheduler(db, work)
        assert scheduler.run_ready_tasks(datetime.now(timezone.utc)) == []

    asyncio.run(go())
    with db.read() as u:
        assert u.tasks.get(task.id).status == "ready"
        assert any("last changed by 'risk'" in c.body for c in u.tasks.detail(task.id).comments)
