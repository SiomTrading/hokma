"""SPEC-035 (task 3568): the tools of the chief of a desk. Routines (create, list, change, pause, resume, run now, delete), launching an agent and reading its result,
the executor, and the rule that the CODE decides what is on and what is off. Nothing here reaches a broker or the network."""
import json

import pytest
from exec_support import db, desks_db, env, ready  # noqa: F401
from desks_support import make_desk

from hokma.db import Actor
from hokma.desks import service as desks
from hokma.kit import desk_chief_tools, hokma_tools
from hokma.kit.hokma_tools import Caller
from hokma.scheduler import executor

NEW_TOOLS = ("desk_runs_list", "desk_run_update", "desk_run_pause", "desk_run_resume", "desk_run_now", "desk_run_delete", "desk_agent_run", "desk_agent_result",
             "desk_executor_status", "desk_executor_start", "desk_add_agents", "desk_add_team", "desk_remove_agent")
EXPR = "cron 30 9 * * mon-fri tz=America/New_York"


def call(name, args, *, agent="desk-chief", conversation=None, task=None):
    env = {"HOKMA_AGENT": agent}
    if conversation is not None:
        env["HOKMA_CONVERSATION_ID"] = str(conversation)
    if task is not None:
        env["HOKMA_TASK_ID"] = str(task)
    text, err = hokma_tools.call(name, args, Caller(env))
    try:
        return json.loads(text), err
    except ValueError:
        return text, err


@pytest.fixture
def chat(ready):
    """The owner talks to the chief of the desk: a conversation of the project of the desk, no task."""
    ready.conversation = desks.open_conversation(ready.desk_id, ready.db)["conversation_id"]
    with ready.db.write() as u:
        project = u.desks.find(ready.desk_id).project_id
        ready.task = u.tasks.create("A scheduled run", actor=Actor.system("scheduler"), project_id=project, assigned_agent="desk-chief", status="ready").id
    return ready


def chief(r, name, args, unattended=False):
    """The chief calling: in the chat of the owner, or inside a run that nobody watches (it always carries its task)."""
    return call(name, {"desk_id": r.desk_id, **args}, conversation=None if unattended else r.conversation, task=r.task if unattended else None)


def row(r, job_id):
    with r.db.read() as u:
        return u.scheduled_jobs.get(job_id)


def test_every_new_tool_exists_and_none_takes_a_key_a_token_an_account_an_order_or_a_rule():
    for name in NEW_TOOLS:
        description, props, required, _handler, _writes = hokma_tools.TOOLS[name]
        assert set(required) <= set(props), name
        assert not {"account", "token", "key", "api_key", "secret", "order", "proposal", "rule", "rules", "limits", "level", "capital"} & set(props), name
    assert hokma_tools.TOOLS["desk_runs_list"][4] is False and hokma_tools.TOOLS["desk_agent_result"][4] is False and hokma_tools.TOOLS["desk_executor_status"][4] is False
    assert all(hokma_tools.TOOLS[n][4] for n in ("desk_run_update", "desk_run_pause", "desk_run_resume", "desk_run_now", "desk_run_delete", "desk_agent_run", "desk_add_agents"))


def test_a_routine_the_owner_asks_for_in_the_chat_is_on_with_an_approval_and_it_can_be_for_any_agent_of_the_desk(chat):
    out, err = chief(chat, "schedule_run", {"expr": EXPR, "instruction": "Review the exposure.", "agent": "risk"})
    assert not err and out["active"] is True and out["agent"] == "risk" and out["first_run_at"]
    job = row(chat, out["job_id"])
    assert job.is_active and job.approval_id is not None and job.agent_slug == "risk" and job.next_run_at
    with chat.db.read() as u:
        approval = u.session.one("SELECT * FROM approvals WHERE id = :i", {"i": job.approval_id})
    assert approval["subject_type"] == "scheduled_job" and f"conversation {chat.conversation}" in approval["note"]
    listed, err = chief(chat, "desk_runs_list", {})
    (only,) = listed["runs"]
    assert not err and only["job_id"] == out["job_id"] and only["active"] and only["agent"] == "risk" and only["next_run_local"].endswith(("EST", "EDT"))


def test_a_routine_the_chief_creates_on_its_own_inside_a_run_stays_off_and_says_so(chat):
    out, err = chief(chat, "schedule_run", {"expr": EXPR, "instruction": "Review Hugo's data tomorrow.", "agent": "hugo"}, unattended=True)
    assert not err and out["active"] is False and "off" in out["note"]
    job = row(chat, out["job_id"])
    assert job.is_active is False and job.approval_id is None and job.agent_slug == "hugo"


def test_a_routine_for_an_agent_outside_the_desk_is_refused_and_nothing_is_saved(chat):
    out, err = chief(chat, "schedule_run", {"expr": EXPR, "instruction": "Do it.", "agent": "joel"})
    assert err and out["error_code"] == "blocked" and "not_desk_agent" in out["message"]
    assert chief(chat, "desk_runs_list", {})[0]["runs"] == []


def test_the_chief_of_one_desk_cannot_touch_another_desk_or_a_job_outside_the_desks(chat):
    other = make_desk(chat.db, name="SPY desk", capital=1000, template="minimal")["id"]
    mine = chief(chat, "schedule_run", {"expr": EXPR, "instruction": "Mine."})[0]["job_id"]
    out, err = call("desk_runs_list", {"desk_id": other}, conversation=chat.conversation)
    assert err and out["error_code"] == "blocked"
    for name in ("desk_run_pause", "desk_run_delete", "desk_run_now", "desk_run_resume"):
        out, err = call(name, {"desk_id": other, "job_id": mine}, conversation=chat.conversation)
        assert err and out["error_code"] == "blocked", name
    with chat.db.write() as u:                                                           # a job that is not a run of any desk
        outsider = u.scheduled_jobs.create("Premarket", "hokma", "Say pong.", "daily", "08:00", "UTC").id
    for name in ("desk_run_pause", "desk_run_delete", "desk_run_now", "desk_run_resume", "desk_run_update"):
        out, err = chief(chat, name, {"job_id": outsider, **({"instruction": "x"} if name == "desk_run_update" else {})})
        assert err and out["error_code"] == "no_data" and "job_not_found" in out["message"], name
    assert row(chat, mine).is_active and row(chat, outsider).is_active is False


def test_pause_resume_update_and_delete_follow_who_asks(chat):
    job_id = chief(chat, "schedule_run", {"expr": "daily 08:30", "instruction": "Morning plan."})[0]["job_id"]
    out, err = chief(chat, "desk_run_pause", {"job_id": job_id})
    assert not err and out["active"] is False
    out, err = chief(chat, "desk_run_resume", {"job_id": job_id}, unattended=True)                  # nobody is there: it stays as it was
    assert err and out["error_code"] == "awaiting_owner" and row(chat, job_id).is_active is False
    out, err = chief(chat, "desk_run_resume", {"job_id": job_id})
    assert not err and out["active"] is True
    out, err = chief(chat, "desk_run_update", {"job_id": job_id, "expr": "daily 10:00", "instruction": "Plan at ten."})
    assert not err and out["active"] is True and out["expr"] == "10:00" and out["instruction"] == "Plan at ten."
    out, err = chief(chat, "desk_run_update", {"job_id": job_id, "expr": "daily 11:00"}, unattended=True)
    assert not err and out["active"] is False and out["expr"] == "11:00" and "off" in out["note"]
    assert chief(chat, "desk_run_update", {"job_id": job_id})[1]                                      # nothing to change
    out, err = chief(chat, "desk_run_delete", {"job_id": job_id})
    assert not err and out["deleted"] is True and chief(chat, "desk_runs_list", {})[0]["runs"] == []


def test_a_routine_that_is_running_cannot_be_changed_paused_or_deleted(chat):
    job_id = chief(chat, "schedule_run", {"expr": "daily 08:30", "instruction": "Morning plan."})[0]["job_id"]
    with chat.db.write() as u:
        task = u.tasks.create("run", actor=Actor.system("scheduler"), status="ready")
        u.tasks.claim(task.id, "hugo", actor=Actor.system("scheduler"))
        u.scheduled_jobs.mark_ran(job_id, task_id=task.id)
    for name, extra in (("desk_run_update", {"instruction": "Other."}), ("desk_run_pause", {}), ("desk_run_delete", {})):
        out, err = chief(chat, name, {"job_id": job_id, **extra})
        assert err and "job_running" in out["message"], name
    assert row(chat, job_id).is_active


def test_run_now_of_a_routine_does_not_move_it_and_the_launch_is_read_with_desk_agent_result(chat):
    job_id = chief(chat, "schedule_run", {"expr": "daily 08:30", "instruction": "Morning plan.", "agent": "hugo"})[0]["job_id"]
    before = row(chat, job_id)
    out, err = chief(chat, "desk_run_now", {"job_id": job_id})
    assert not err and out["status"] == "queued" and out["agent"] == "hugo" and out["run_id"] != job_id
    assert row(chat, job_id).next_run_at == before.next_run_at
    state, err = chief(chat, "desk_agent_result", {"run_id": out["run_id"]})
    assert not err and state["status"] == "queued" and state["agent"] == "hugo"
    listed, err = chief(chat, "desk_agent_result", {})
    assert not err and [r["run_id"] for r in listed["runs"]] == [out["run_id"]]
    assert [r["job_id"] for r in chief(chat, "desk_runs_list", {})[0]["runs"]] == [job_id]           # the launch is not a routine
    assert chief(chat, "desk_agent_result", {"run_id": 9999})[0]["error_code"] == "no_data"
    assert chief(chat, "desk_agent_result", {"run_id": "x"})[1]                                      # the schema refuses it
    assert chief(chat, "desk_agent_result", {"run_id": 0})[0]["error_code"] == "bad_input"


def test_desk_agent_run_launches_an_agent_of_the_desk_and_wakes_the_executor(chat):
    out, err = chief(chat, "desk_agent_run", {"agent": "hugo", "instruction": "The last 5 daily bars of NQ."})
    assert not err and out["status"] == "queued" and out["agent"] == "hugo" and isinstance(out["run_id"], int)
    assert (executor.run_dir() / executor.WAKE).exists()                                             # the app starts the executor and looks at the jobs now
    job = row(chat, out["run_id"])
    assert job.is_active and job.approval_id is not None and job.schedule_kind == "once"
    with chat.db.read() as u:
        approval = u.session.one("SELECT * FROM approvals WHERE id = :i", {"i": job.approval_id})
    assert f"conversation {chat.conversation}" in approval["note"]                                   # asked in the chat: the owner's own approval
    unattended, err = chief(chat, "desk_agent_run", {"agent": "risk", "instruction": "Check the exposure."}, unattended=True)
    assert not err                                                                                  # the chief may launch on its own initiative (decision of the owner)
    with chat.db.read() as u:
        note = u.session.one("SELECT note FROM approvals WHERE id = :i", {"i": row(chat, unattended["run_id"]).approval_id})["note"]
    assert "on its own initiative" in note and f"task {chat.task}" in note


def test_desk_agent_run_refuses_what_it_must_and_creates_nothing(chat):
    out, err = chief(chat, "desk_agent_run", {"agent": "joel", "instruction": "x"})
    assert err and out["error_code"] == "blocked" and "not_desk_agent" in out["message"]
    for bad in (-1, 91):
        out, err = chief(chat, "desk_agent_run", {"agent": "hugo", "instruction": "x", "wait_seconds": bad})
        assert err and out["error_code"] == "bad_input", bad
    for bad in (True, "3", 1.5):                                                                     # the schema refuses these before the tool
        assert chief(chat, "desk_agent_run", {"agent": "hugo", "instruction": "x", "wait_seconds": bad})[1], bad
    out, err = chief(chat, "desk_agent_run", {"agent": "hugo", "instruction": "  "})
    assert err and out["error_code"] == "bad_input"
    with chat.db.write() as u:
        u.desks.update(chat.desk_id, token_budget=10) if hasattr(u.desks, "update") else u.session.execute("UPDATE desks SET token_budget = 10 WHERE id = :d", {"d": chat.desk_id})
        project = u.desks.find(chat.desk_id).project_id
        spent = u.tasks.create("spent", actor=Actor.system("t"), project_id=project, assigned_agent="hugo", status="ready")
        u.tasks.claim(spent.id, "hugo", actor=Actor.system("t"), run_model="sonnet")
        u.task_runs.add_tokens(u.task_runs.current(spent.id).id, 500, 0)
    out, err = chief(chat, "desk_agent_run", {"agent": "hugo", "instruction": "More."})
    assert err and out["error_code"] == "refused" and "budget_exhausted" in out["message"]
    with chat.db.read() as u:
        assert [j for j in u.scheduled_jobs.list() if "-now-" in j.name] == []


def test_the_executor_status_and_start_answer_started_already_on_or_could_not_start(chat, monkeypatch):
    out, err = chief(chat, "desk_executor_status", {})
    assert not err and out["state"] == "off" and out["queued_runs_of_desk"] == 0
    chief(chat, "desk_agent_run", {"agent": "hugo", "instruction": "One."})
    assert chief(chat, "desk_executor_status", {})[0]["queued_runs_of_desk"] == 1
    monkeypatch.setattr(executor, "wait_until_on", lambda *a, **k: False)
    out, err = chief(chat, "desk_executor_start", {})
    assert not err and out["result"] == "could_not_start" and "20 seconds" in out["cause"]
    monkeypatch.setattr(executor, "wait_until_on", lambda *a, **k: True)
    assert chief(chat, "desk_executor_start", {})[0]["result"] == "started"
    executor.write_heartbeat("2026-01-01T00:00:00Z", [], 15.0)
    out, err = chief(chat, "desk_executor_start", {})
    assert not err and out["result"] == "already_on" and out["state"] == "on"


def test_starting_the_executor_turns_on_the_agents_of_the_desk_that_are_off(chat, monkeypatch):
    with chat.db.write() as u:
        u.agents.set_status("hugo", "off")
    monkeypatch.setattr(executor, "wait_until_on", lambda *a, **k: True)
    out, err = chief(chat, "desk_executor_start", {})
    assert not err and "hugo" in out["turned_on_agents"]
    with chat.db.read() as u:
        assert u.agents.find("hugo").status == "active"


def test_the_conversation_helpers_tell_the_owner_from_a_run_nobody_watches(chat):
    out, err = call("desk_runs_list", {"desk_id": chat.desk_id}, agent="desk-chief")
    assert err and out["error_code"] == "blocked" and "chief" in out["message"]                 # a chief outside any desk works on none
    assert desk_chief_tools._from_chat(Caller({"HOKMA_CONVERSATION_ID": "3"})) is True
    assert desk_chief_tools._from_chat(Caller({"HOKMA_CONVERSATION_ID": "3", "HOKMA_TASK_ID": "9"})) is False
    assert desk_chief_tools._from_chat(Caller({})) is False
