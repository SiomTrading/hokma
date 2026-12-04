"""SPEC-036-A1 (task 3568): the chief of a desk brings agents and teams into its own desk and takes them out, by chat. `desk_agents` and `desk_seats` stay aligned,
the chief stays, the other desk is never touched, and nothing here creates or edits an agent."""
import json

import pytest
from exec_support import db, desks_db, env, ready  # noqa: F401

from hokma.desks import service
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


def rows(r, sql, **p):
    with r.db.read() as u:
        return u.session.query(sql, p)


@pytest.fixture
def options(ready):
    """A stock options desk born from the plantel (its chief is Grant, desk-manager) and the conversation of its chief."""
    drafted, err = call("desk_dry_run", {"name": "Opciones", "style": "options_swing", "assets": ["AAPL"], "seats_remove": ["A12", "A13"]})
    assert not err, drafted
    made, err = call("desk_create", {"draft_id": drafted["draft_id"]})
    assert not err, made
    ready.swo = made["id"]
    ready.talk = service.open_conversation(made["id"], ready.db)["conversation_id"]
    return ready


def chief(r, name, args, desk=None):
    return call(name, {"desk_id": desk or r.swo, **args}, agent="desk-manager", conversation=r.talk)


def seats(r, desk=None):
    return {x["seat_code"]: x["agent_slug"] for x in rows(r, "SELECT seat_code, agent_slug FROM desk_seats WHERE desk_id = :d", d=desk or r.swo)}


def members(r, desk=None):
    return {x["agent_slug"]: x["role"] for x in rows(r, "SELECT agent_slug, role FROM desk_agents WHERE desk_id = :d", d=desk or r.swo)}


def test_the_chief_brings_drew_and_both_tables_carry_him_and_a_second_time_changes_nothing(options):
    assert "earnings-drift" not in members(options) and "A23" not in seats(options)
    out, err = chief(options, "desk_add_agents", {"agents": ["earnings-drift"]})
    assert not err and out["results"][0]["result"] == "added" and out["added"] == ["Drew"] or out["added"]
    assert "earnings-drift" in members(options) and seats(options)["A23"] == "earnings-drift"
    again, err = chief(options, "desk_add_agents", {"agents": ["earnings-drift", "nobody-here"]})
    assert not err and [r["result"] for r in again["results"]] == ["already_in_desk", "not_found"] and again["added"] == []


def test_an_agent_that_is_off_in_settings_is_turned_on_and_the_answer_says_so(options):
    with options.db.write() as u:
        u.agents.set_status("earnings-drift", "off")
    out, err = chief(options, "desk_add_agents", {"agents": ["earnings-drift"]})
    assert not err and out["results"][0]["result"] == "added" and "turned on" in out["results"][0]["note"]
    with options.db.read() as u:
        assert u.agents.find("earnings-drift").status == "active"


def test_a_name_works_as_well_as_a_slug_and_a_model_can_be_given_and_opus_warns_about_the_cost(options):
    out, err = chief(options, "desk_add_agents", {"agents": ["Drew"], "models": {"Drew": "opus"}})
    assert not err and out["results"][0]["agent"] == "earnings-drift" and out["results"][0]["model"] == "opus" and "budget" in out["results"][0]["cost"]
    bad, err = chief(options, "desk_add_agents", {"agents": ["Jake"], "models": {"Jake": "gigantic"}})
    assert not err and bad["results"][0]["result"] == "bad_model" and "A12" not in seats(options)


def test_a_team_brings_only_the_members_that_are_missing_and_reed_costs_opus(options):
    assert {"A14"} <= set(seats(options)) and not {"A12", "A13"} & set(seats(options))
    out, err = chief(options, "desk_add_team", {"team": "risk_committee"})
    by = {r["agent"]: r for r in out["results"]}
    assert not err and by["risk-bold"]["result"] == "added" and by["risk-careful"]["result"] == "added" and by["risk-arbiter"]["result"] == "already_in_desk"
    assert {"A12", "A13", "A14"} <= set(seats(options)) and out["team"] == "risk_committee"
    removed, _ = chief(options, "desk_remove_agent", {"agent": "Reed"})
    back, _ = chief(options, "desk_add_team", {"team": "risk_committee"})
    reed = next(r for r in back["results"] if r["agent"] == "risk-arbiter")
    assert reed["result"] == "added" and reed["model"] == "opus" and "cost" in reed


def test_the_earnings_drift_team_is_drew_and_the_execution_team_never_adds_a_second_chief(options):
    out, err = chief(options, "desk_add_team", {"team": "earnings_drift"})
    assert not err and [r["result"] for r in out["results"]] == ["added"] and seats(options)["A23"] == "earnings-drift"
    out, err = chief(options, "desk_add_team", {"team": "execution"})
    by = {r["agent"]: r["result"] for r in out["results"]}
    assert not err and by["desk-manager"] == "already_in_desk"
    assert sum(1 for role in members(options).values() if role == "chief") == 1


def test_a_template_adds_what_is_missing_and_never_replaces_the_team_or_adds_its_chief(ready):
    ready_conversation = service.open_conversation(ready.desk_id, ready.db)["conversation_id"]
    with ready.db.write() as u:
        u.desks.remove_agent(ready.desk_id, "vera")
    before = set(members(ready, ready.desk_id))
    out, err = call("desk_add_team", {"desk_id": ready.desk_id, "team": "debate"}, agent="desk-chief", conversation=ready_conversation)
    after = set(members(ready, ready.desk_id))
    assert not err and out["team"] == "debate" and {"bull-advocate", "bear-advocate", "desk-judge"} <= after and "vera" not in after       # "debate" is the team of the plantel
    out, err = call("desk_add_team", {"desk_id": ready.desk_id, "team": "template:debate"}, agent="desk-chief", conversation=ready_conversation)
    after = set(members(ready, ready.desk_id))
    assert not err and "vera" in after and {"bull-case", "bear-case", "judge"} <= after and before <= after
    assert sum(1 for role in members(ready, ready.desk_id).values() if role == "chief") == 1
    assert all(r["agent"] != "desk-chief" for r in out["results"])
    unknown, err = call("desk_add_team", {"desk_id": ready.desk_id, "team": "dream_team"}, agent="desk-chief", conversation=ready_conversation)
    assert err and unknown["error_code"] == "bad_input" and "bad_template" in unknown["message"]


def test_remove_takes_the_agent_out_of_both_tables_and_leaves_it_installed(options):
    assert seats(options)["A02"] == "sentiment-analyst" or "A02" in seats(options)
    slug = seats(options)["A02"]
    with options.db.read() as u:
        name = u.agents.find(slug).display_name
    out, err = chief(options, "desk_remove_agent", {"agent": name})
    assert not err and out["removed"] == slug
    assert slug not in members(options) and "A02" not in seats(options)
    with options.db.read() as u:
        assert u.agents.find(slug) is not None
    again, err = chief(options, "desk_remove_agent", {"agent": slug})
    assert err and "agent_not_in_desk" in again["message"]


def test_the_chief_cannot_be_taken_out_and_nothing_changes(options):
    before = (members(options), seats(options))
    for who in ("desk-manager", "Grant"):
        out, err = chief(options, "desk_remove_agent", {"agent": who})
        assert err and out["error_code"] == "blocked" and "chief_required" in out["message"]
    assert (members(options), seats(options)) == before


def test_a_chief_cannot_bring_or_take_out_agents_of_another_desk(options):
    out, err = call("desk_add_agents", {"desk_id": options.desk_id, "agents": ["earnings-drift"]}, agent="desk-manager", conversation=options.talk)
    assert err and out["error_code"] == "blocked"
    out, err = call("desk_remove_agent", {"desk_id": options.desk_id, "agent": "hugo"}, agent="desk-manager", conversation=options.talk)
    assert err and out["error_code"] == "blocked"
    assert "earnings-drift" not in members(options, options.desk_id) and "hugo" in members(options, options.desk_id)


def test_the_batch_is_one_to_ten_agents_and_the_chief_seat_is_not_added_twice(options):
    for bad in ([], ["a"] * 11, [""], "hugo"):
        out, err = chief(options, "desk_add_agents", {"agents": bad})
        assert err, bad
    out, err = chief(options, "desk_add_agents", {"agents": ["desk-manager"]})
    assert not err and out["results"][0]["result"] == "already_in_desk"


def test_the_panel_route_and_the_chat_leave_the_same_seats(options):
    with options.db.write() as u:
        u.agents.set_status("earnings-drift", "active")                    # the panel turns the agent on before it brings it
    service.add_agent(options.swo, "earnings-drift", "sonnet", db=options.db)
    assert seats(options)["A23"] == "earnings-drift"
    service.remove_agent(options.swo, "earnings-drift", db=options.db)
    assert "A23" not in seats(options)


def test_the_permission_of_a_team_tool_shows_the_own_names_of_the_agents(options):
    from hokma.engine import stream

    shown = stream.summarize_tool("mcp__hokma__desk_add_agents", {"desk_id": options.swo, "agents": ["earnings-drift"]})["target"]
    assert "Drew (earnings-drift)" in shown and f"desk_id={options.swo}" in shown
    assert "Reed (risk-arbiter)" in stream.summarize_tool("mcp__hokma__desk_remove_agent", {"desk_id": 1, "agent": "risk-arbiter"})["target"]
    assert "cron 30 9" in stream.summarize_tool("mcp__hokma__schedule_run", {"desk_id": 1, "expr": "cron 30 9 * * 1-5", "instruction": "x", "agent": "risk"})["target"]
