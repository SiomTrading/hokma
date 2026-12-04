"""SPEC-035 (task 3568), 3.4: the executor of scheduled tasks can be asked about and started. The heartbeat file, the loop that starts again when it is down, the watcher
and the wake file, and the run of a routine now when the loop was off."""
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from agents_support import db, work  # noqa: F401  (fixtures)
from hokma.agents import api as agents_api
from hokma.scheduler import executor, runner
from hokma.scheduler.loop import Scheduler
from hokma.scheduler.service import JobsService
from test_scheduler_jobs import _status, activate_due, make_scheduler, wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake claude is a POSIX script")


@pytest.fixture(autouse=True)
def no_scheduler_left():
    agents_api._running["scheduler"] = None
    yield
    agents_api._running["scheduler"] = None


def test_the_heartbeat_is_written_in_every_tick_and_the_status_is_on(db, work):
    async def go():
        scheduler = make_scheduler(db, work)
        await scheduler.start()
        assert await wait_until(lambda: executor.is_fresh(executor.read_heartbeat()))
        first = executor.read_heartbeat()
        assert await wait_until(lambda: executor.read_heartbeat()["last_tick_at"] != first["last_tick_at"])
        status = executor.status()
        await scheduler.stop()
        return first, status

    first, status = asyncio.run(go())
    assert set(first) >= {"pid", "started_at", "last_tick_at", "running", "tick_seconds"} and first["tick_seconds"] == 0.05
    assert status["state"] == "on" and status["running"] == []


def test_a_heartbeat_older_than_three_ticks_or_missing_is_off(work):
    assert executor.status()["state"] == "off"
    old = (datetime.now(timezone.utc) - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    (executor.run_dir()).mkdir(parents=True, exist_ok=True)
    (executor.run_dir() / executor.HEARTBEAT).write_text(json.dumps({"pid": 1, "last_tick_at": old, "tick_seconds": 15.0, "running": [3]}))
    assert executor.status()["state"] == "off" and executor.status()["running"] == []
    (executor.run_dir() / executor.HEARTBEAT).write_text("not json")
    assert executor.read_heartbeat() is None and executor.status()["state"] == "off"


def test_ensure_scheduler_starts_one_when_there_is_none_or_it_died_and_it_is_idempotent(db, work, monkeypatch):
    monkeypatch.setattr(agents_api, "Scheduler", lambda: make_scheduler(db, work))

    async def go():
        first = agents_api.ensure_scheduler()
        assert first is not None and first.alive and agents_api.current_scheduler() is first
        assert agents_api.ensure_scheduler() is first                      # alive: left alone
        first._task.cancel()
        await asyncio.gather(first._task, return_exceptions=True)
        assert not first.alive
        second = agents_api.ensure_scheduler()
        assert second is not first and second.alive and agents_api.current_scheduler() is second
        await second.stop()

    asyncio.run(go())


def test_ensure_scheduler_without_a_running_loop_gives_none(db, work, monkeypatch):
    monkeypatch.setattr(agents_api, "Scheduler", lambda: make_scheduler(db, work))
    assert agents_api.ensure_scheduler() is None and agents_api.current_scheduler() is None


def test_the_watcher_starts_a_loop_that_is_down_and_removes_the_wake_file(db, work, monkeypatch):
    monkeypatch.setattr(agents_api, "Scheduler", lambda: make_scheduler(db, work))
    monkeypatch.setattr(agents_api, "database_is_ready", lambda: True)

    async def go():
        watcher = asyncio.get_running_loop().create_task(agents_api.watch(0.05))
        assert await wait_until(lambda: agents_api.current_scheduler() is not None and agents_api.current_scheduler().alive, 5)
        assert await wait_until(lambda: executor.is_fresh(executor.read_heartbeat()), 5)
        assert executor.request_wake() and (executor.run_dir() / executor.WAKE).exists()
        assert await wait_until(lambda: not (executor.run_dir() / executor.WAKE).exists(), 5)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        await agents_api.current_scheduler().stop()

    asyncio.run(go())


def test_the_wake_file_makes_the_loop_look_at_the_jobs_without_waiting_for_the_tick(db, work, monkeypatch):
    monkeypatch.setattr(agents_api, "database_is_ready", lambda: True)

    async def go():
        scheduler = Scheduler(db, job_runner=runner.JobRunner(db, launch=lambda: work.launch_spec), tick=30.0)      # a tick every 30 s
        agents_api._running["scheduler"] = scheduler
        await scheduler.start()
        await asyncio.sleep(0.5)                                                                                   # its first tick already passed
        job_id = activate_due(db, work, next=datetime.now(timezone.utc) - timedelta(seconds=1))                    # due now, the next tick is far away
        await asyncio.sleep(1.0)
        assert _status(db, job_id) is None
        executor.request_wake()
        watcher = asyncio.get_running_loop().create_task(agents_api.watch(0.05))
        ok = await wait_until(lambda: _status(db, job_id) == "done", 10)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        await scheduler.stop()
        return ok

    assert asyncio.run(go())


def test_run_now_with_the_loop_down_starts_it_and_the_routine_runs(db, work, monkeypatch):
    job_id = activate_due(db, work, next=datetime.now(timezone.utc) + timedelta(hours=5))
    monkeypatch.setattr(agents_api, "Scheduler", lambda: make_scheduler(db, work))

    async def go():
        assert agents_api.current_scheduler() is None
        JobsService(db).run_now(job_id)                                    # before 1.5.3 this answered scheduler_off
        ok = await wait_until(lambda: _status(db, job_id) == "done")
        await agents_api.current_scheduler().stop()
        return ok

    assert asyncio.run(go())


def test_the_tools_ask_and_the_app_answers_through_files_only(work):
    assert executor.take_wake() is False
    assert executor.request_wake() and executor.take_wake() is True and executor.take_wake() is False
    assert executor.wait_until_on(timeout=0.2, step=0.05) is False
