"""Task 3569, Vera blockers: the permission shows the whole draft (fail closed), a desk agent never creates or plans a desk, and no route creates one."""
import json

import pytest
from exec_support import db, desks_db, env, ready  # noqa: F401  (fixtures)

from hokma.desks import planning
from hokma.engine import stream
from hokma.desks.errors import DeskError
from hokma.kit import hokma_tools
from hokma.kit.hokma_tools import Caller


def call(name, args, agent=None, conversation=None):
    env = {}
    if agent:
        env["HOKMA_AGENT"] = agent
    if conversation is not None:
        env["HOKMA_CONVERSATION_ID"] = str(conversation)
    text, err = hokma_tools.call(name, args, Caller(env))
    try:
        return json.loads(text), err
    except ValueError:
        return text, err


def plan(args=None, **over):
    return {"name": "Futuros NQ", "style": "intraday", "assets": ["NQ=F"], **(args or {}), **over}


def _draft(**over):
    out, err = call("desk_dry_run", plan(**over))
    assert not err, out
    return out["draft_id"]


def test_the_permission_shows_everything_that_will_be_saved(ready):
    draft_id = _draft(capital=7000, token_budget=90000, objective_pct=3, rules={"horizon": "intraday only", "never": "hold overnight"})
    target = stream.summarize_tool("mcp__hokma__desk_create", {"draft_id": draft_id})["target"]
    with ready.db.read() as u:
        saved = json.loads(u.session.one("SELECT payload_json FROM desk_drafts WHERE id = :i", {"i": draft_id})["payload_json"])
    for part in ("name=Futuros NQ", "line=DT", "capital=7000", "token_budget=90000", "objective_pct=3", "horizon=intraday only", "never=hold overnight",
                 "NQ=F", "mandate=", "DESK.md=", saved["desk_md"]):
        assert part in target, part
    for member in saved["members"]:
        assert member["name"] in target
    assert json.dumps(saved["mandate"], ensure_ascii=False, sort_keys=True) in target


@pytest.mark.parametrize("tool_input", [{"draft_id": 99999}, {}, {"draft_id": "x"}, {"draft_id": True}])
def test_an_unreadable_draft_is_denied_not_shown_by_id(ready, tool_input):
    for name in ("mcp__hokma__desk_create", "desk_create_swo"):
        assert stream.draft_unreadable(name, tool_input)
        assert "UNREADABLE" in stream.summarize_tool(name, tool_input)["target"]


def test_a_corrupt_draft_is_unreadable(ready):
    draft_id = _draft()
    with ready.db.write() as u:
        u.session.execute("UPDATE desk_drafts SET payload_json = :p WHERE id = :i", {"p": "{not json", "i": draft_id})
    assert stream.draft_unreadable("desk_create", {"draft_id": draft_id})
    assert not stream.draft_unreadable("desk_list", {"draft_id": draft_id})


def test_a_readable_draft_is_not_denied(ready):
    assert not stream.draft_unreadable("desk_create", {"draft_id": _draft()})


def _plantel_slug(ready):
    drafted = _draft(name="Mesa base")
    made, err = call("desk_create", {"draft_id": drafted})
    assert not err, made
    with ready.db.read() as u:
        return u.session.one("SELECT agent_slug FROM desk_agents LIMIT 1")["agent_slug"]


@pytest.mark.parametrize("who", ["desk-chief", "plantel"])
def test_a_desk_agent_is_refused_in_dry_run_and_create_and_nothing_is_made(ready, who):
    agent = "desk-chief" if who == "desk-chief" else _plantel_slug(ready)
    drafted = _draft(name="Otra mesa")
    with ready.db.read() as u:
        before = u.session.one("SELECT count(*) AS n FROM desks")["n"]
    out, err = call("desk_dry_run", plan(name="Tercera"), agent=agent)
    assert err, out
    for tool in ("desk_create", "desk_create_swo"):
        out, err = call(tool, {"draft_id": drafted}, agent=agent)
        assert err, out
    with ready.db.read() as u:
        assert u.session.one("SELECT count(*) AS n FROM desks")["n"] == before


def test_create_from_draft_refuses_a_desk_agent_directly(ready):
    drafted = _draft()
    with pytest.raises(DeskError) as err:
        planning.create_from_draft(drafted, None, caller=Caller({"HOKMA_AGENT": "desk-chief"}))
    assert err.value.code == "desk_agent_blocked"
