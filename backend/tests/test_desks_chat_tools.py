"""Task 3286: Hokma creates and configures money desks from the chat, with the owner's permission."""
import asyncio
import json
from pathlib import Path

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desk_draft_support import create, draft
from hardblock_support import box  # noqa: F401  (fixture)
from test_engine_direct import Server, make_ctx, oa_call, oa_text, run as run_engine

from hokma.desks import service, templates
from hokma.engine import stream
from hokma.engines import secrets
from hokma.engines.direct.loop import DirectAdapter
from hokma.kit import hokma_tools
from hokma.kit.hokma_tools import Caller
from hokma.kit.sync import sync_kit  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
SLUGS = ("desk-chief", "hugo", "risk", "iris", "signals", "axel", "vera", "bull-case", "bear-case", "judge")


@pytest.fixture
def desks_db(db):
    with db.write() as u:
        u.profile.save(owner_name="Ana", fund_name="Fondo Prueba")
        for slug in SLUGS:
            u.agents.upsert_kit(slug, slug.title(), f"{slug} agent", "balanced", f"agents/{slug}.md")
            u.agents.set_status(slug, "active")
    return db


def call(name, args, agent="hokma", conversation=None):
    env = {"HOKMA_AGENT": agent}
    if conversation is not None:
        env["HOKMA_CONVERSATION_ID"] = str(conversation)
    text, is_error = hokma_tools.call(name, args, Caller(env))
    return (json.loads(text) if not is_error else text), is_error


def as_chief(desk):
    return {"agent": "desk-chief", "conversation": service.open_conversation(desk["id"])["conversation_id"]}


def counts(db):
    with db.read() as u:
        return {t: u.session.scalar(f"SELECT count(*) FROM {t}") for t in
                ("projects", "desks", "desk_agents", "desk_assets")}


# ------------------------------------------------------------------------------------------------ desk_create

def test_the_tools_are_declared_with_strict_schemas_and_templates_match_the_service():
    listed = {d["name"]: d for d in hokma_tools.definitions()}
    create, configure = listed["desk_create"]["inputSchema"], listed["desk_configure"]["inputSchema"]
    assert create["required"] == ["draft_id"] and list(create["properties"]) == ["draft_id"] and create["additionalProperties"] is False
    assert configure["required"] == ["desk_id"] and configure["additionalProperties"] is False
    assert hokma_tools.TOOLS["desk_create"][4] and hokma_tools.TOOLS["desk_configure"][4]
    plan = listed["desk_dry_run"]["inputSchema"]
    assert plan["required"] == ["name", "style"] and plan["additionalProperties"] is False and not hokma_tools.TOOLS["desk_dry_run"][4]
    assert plan["properties"]["template"]["enum"] == ["minimal", "standard", "debate", "custom"]
    assert set(plan["properties"]["template"]["enum"]) <= set(templates.TEMPLATES)
    assert plan["properties"]["style"]["enum"] == hokma_tools.DESK_STYLES


@pytest.mark.parametrize("template", ["minimal", "standard", "debate"])
def test_desk_create_builds_the_desk_of_the_draft_with_the_template_members(desks_db, template):
    created, err = create(call, {"name": "Con debate", "capital": 25000, "template": template, "assets": ["NQ=F", "ES=F"],
                                 "rules": {"horizon": "intraday", "never": "hold overnight"}, "token_budget": 300000})
    assert not err, created
    assert created["capital"] == 25000 and created["assets"] == ["NQ=F", "ES=F"] and created["budget"]["token_budget"] == 300000
    slugs = [a["agent_slug"] for a in created["agents"]]
    assert {m.agent_slug for m in templates.get(template).members if m.role != "chief"} <= set(slugs)      # the chief of the plantel is Grant, not desk-chief
    assert "desk-manager" in slugs and "desk-chief" not in slugs
    assert "hold overnight" in created["mandate"]
    folder = Path(service.projects.projects_root(desks_db)) / "con-debate"
    assert (folder / "CLAUDE.md").is_file() and "hold overnight" in (folder / "DESK.md").read_text(encoding="utf-8")


def test_desk_create_has_no_budget_of_its_own_unless_given(desks_db):
    created, err = create(call, {"name": "Basic", "capital": 1000})
    assert not err and created["budget"]["token_budget"] is None and created["assets"] == []


def test_desk_create_answer_tells_when_the_desk_only_has_the_fallback(desks_db, monkeypatch):
    class Nothing:
        loaded = True

        def __init__(self):
            from hokma.market.providers import get_catalog

            self.catalog = get_catalog()

        def is_added(self, provider_id):
            return False

        def order(self, asset_class):
            return []

    monkeypatch.setattr(service, "_market_service", Nothing)
    created, err = create(call, {"name": "Solo respaldo", "capital": 1000})
    assert not err and created["connections"]["fallback_only"] is True
    assert "Yahoo" in created["connections"]["notice"] and created["connections"]["link"] == "connections"


def test_a_repeated_name_is_refused_with_a_clear_error_and_creates_nothing(desks_db):
    assert not create(call, {"name": "Futuros NQ", "capital": 1000})[1]
    before = counts(desks_db)
    text, err = create(call, {"name": "  futuros   nq ", "capital": 1000})
    assert err and "already exists" in text and "Futuros NQ" in text
    assert counts(desks_db) == before


@pytest.mark.parametrize("args,fragment", [
    ({"name": "   ", "capital": 1000}, "name"),
    ({"name": "x" * 81, "capital": 1000}, "80"),
    ({"name": "A", "capital": 0}, "capital"),
    ({"name": "A", "capital": 1000, "assets": ["bad symbol!!"]}, "symbol"),
    ({"name": "A", "capital": 1000, "token_budget": -5}, "token budget"),
    ({"name": "A", "capital": 1000, "rules": {"never": "m" * 501}}, "mandate"),
])
def test_invalid_values_give_a_readable_error_and_create_nothing(desks_db, args, fragment):
    before = counts(desks_db)
    text, err = create(call, args)
    assert err and fragment.lower() in text.lower(), text
    assert counts(desks_db) == before


def test_the_schema_refuses_an_unknown_template_and_unknown_fields(desks_db):
    assert draft(call, {"name": "A", "capital": 1000, "template": "huge"})[1]
    assert draft(call, {"name": "A", "capital": 1000, "real_money": True})[1]
    assert draft(call, {"name": "A", "style": "yolo"})[1]
    assert call("desk_create", {"draft_id": 1, "name": "A"})[1]
    assert counts(desks_db)["desks"] == 0


def test_a_desk_chief_cannot_create_a_desk(desks_db):
    text, err = call("desk_create", {"draft_id": 1}, agent="desk-chief")
    assert err and "chief" in text and counts(desks_db)["desks"] == 0


# -------------------------------------------------------------------------------------------- desk_configure

@pytest.fixture
def two(desks_db):
    first = service.create_desk("Alpha", 10000, template="standard", assets=["NQ=F"], db=desks_db)
    second = service.create_desk("Beta", 5000, template="minimal", mandate="Beta mandate", db=desks_db)
    return first, second


def test_desk_configure_changes_only_the_desk_and_fields_given(two):
    first, second = two
    changed, err = call("desk_configure", {"desk_id": first["id"], "name": "Alpha 2", "capital": 8000,
                                           "assets": ["ES=F", "NQ=F"], "mandate": "New", "token_budget": 500})
    assert not err
    assert (changed["name"], changed["capital"], changed["assets"], changed["mandate"]) == (
        "Alpha 2", 8000, ["ES=F", "NQ=F"], "New")
    assert changed["budget"]["token_budget"] == 500 and changed["template"] == "standard"
    other, _ = call("desk_show", {"desk_id": second["id"]})
    assert (other["name"], other["capital"], other["mandate"], other["assets"]) == ("Beta", 5000, "Beta mandate", [])
    only, err = call("desk_configure", {"desk_id": first["id"], "capital": 6000})     # the capital only goes down here
    assert not err and only["capital"] == 6000 and only["name"] == "Alpha 2" and only["mandate"] == "New"


def test_desk_configure_changes_the_model_of_one_agent_of_that_desk(two):
    first, second = two
    changed, err = call("desk_configure", {"desk_id": first["id"], "agent": "iris", "model": "opus"})
    assert not err
    assert {a["agent_slug"]: a["model"] for a in changed["agents"]}["iris"] == "opus"
    assert all(a["model"] != "opus" for a in call("desk_show", {"desk_id": second["id"]})[0]["agents"])
    assert call("desk_configure", {"desk_id": second["id"], "agent": "iris", "model": "opus"})[1]   # not in minimal
    assert call("desk_configure", {"desk_id": first["id"], "agent": "iris"})[1]                    # model missing


def test_a_bad_field_changes_nothing_even_when_another_field_is_good(two):
    first, _ = two
    for bad in ({"assets": ["bad symbol!!"]}, {"agent": "ghost", "model": "haiku"}, {"capital": -1},
                {"name": "Beta"}):
        text, err = call("desk_configure", {"desk_id": first["id"], "mandate": "CHANGED", **bad})
        assert err, bad
        assert call("desk_show", {"desk_id": first["id"]})[0]["mandate"] != "CHANGED", bad
    assert "already exists" in call("desk_configure", {"desk_id": first["id"], "name": "beta"})[0]


def test_renaming_a_desk_to_its_own_name_is_fine_and_an_empty_change_or_unknown_desk_is_an_error(two):
    first, _ = two
    assert not call("desk_configure", {"desk_id": first["id"], "name": "Alpha"})[1]
    assert "nothing to change" in call("desk_configure", {"desk_id": first["id"]})[0]
    assert call("desk_configure", {"desk_id": 9999, "name": "X"})[1]


def test_the_chief_changes_its_own_desk_and_is_refused_on_another(two):
    first, second = two
    chief = as_chief(first)
    ok, err = call("desk_configure", {"desk_id": first["id"], "mandate": "Chief edit"}, **chief)
    assert not err and ok["mandate"] == "Chief edit"
    text, err = call("desk_configure", {"desk_id": second["id"], "mandate": "Hacked", "capital": 99999}, **chief)
    assert err and f"only desk {first['id']}" in text
    other, _ = call("desk_show", {"desk_id": second["id"]})
    assert other["mandate"] == "Beta mandate" and other["capital"] == 5000


def test_a_chief_without_a_desk_project_is_refused(two):
    first, _ = two
    text, err = call("desk_configure", {"desk_id": first["id"], "capital": 1}, agent="desk-chief")
    assert err and "no" in text and call("desk_show", {"desk_id": first["id"]})[0]["capital"] == 10000


def test_hokma_changes_any_desk_from_outside_a_desk(two):
    _, second = two
    assert not call("desk_configure", {"desk_id": second["id"], "capital": 4000}, agent="hokma")[1]


# ------------------------------------------------------------------------------------------ the permission

def test_the_request_shows_what_will_be_created_or_changed(desks_db):
    made_draft, err = draft(call, {"name": "Con debate", "capital": 5000, "assets": ["NQ=F", "ES=F"]})
    assert not err
    made = stream.summarize_tool("mcp__hokma__desk_create", {"draft_id": made_draft["draft_id"]})
    assert made["kind"] == "other"
    for part in (f"draft={made_draft['draft_id']}", "Con debate", "Intraday", "NQ=F, ES=F", "Grant (chief,", "Analysis"):
        assert part in made["target"]
    changed = stream.summarize_tool("desk_configure", {"desk_id": 4, "agent": "iris", "model": "opus"})
    assert changed["target"] == "desk 4 | agent=iris | model=opus"
    assert stream.summarize_tool("mcp__hokma__task_list", {})["target"] == ""
    for part in ("capital=5000", "token_budget=", "objective_pct=", "horizon=", "never=", "mandate={", "DESK.md=", "## Team", "## Rules"):
        assert part in made["target"], part
    assert "UNREADABLE" in stream.summarize_tool("desk_create_swo", {"draft_id": 987})["target"]       # no draft to read: denied, never shown by id only


class DeskToolBox:
    """The Hokma tools as the direct engine sees them, on the real handlers."""

    def __init__(self):
        self.calls = []

    def definitions(self):
        return [{"name": d["name"], "description": d["description"], "schema": d["inputSchema"]}
                for d in hokma_tools.definitions()]

    def owns(self, name):
        return name in hokma_tools.TOOLS

    def broker_request(self, name, args):
        return "mcp__hokma__" + name, args

    def run(self, name, args):
        self.calls.append(name)
        return hokma_tools.call(name, args, Caller({"HOKMA_AGENT": "hokma"}))


def _chat(box, monkeypatch, answer):
    monkeypatch.setattr(secrets, "get", lambda cid: "sk-test")
    args = json.dumps({"draft_id": draft(call, {"name": "Con debate", "capital": 5000, "template": "debate"})[0]["draft_id"]})
    srv = Server([oa_call("c1", "desk_create", args), oa_text("done")])
    toolbox = DeskToolBox()
    try:
        events, _ = asyncio.run(run_engine(DirectAdapter(lambda ctx: toolbox), make_ctx(box, srv.url, mode="ask"),
                                           answer=answer))
    finally:
        srv.stop()
    return events, toolbox


def test_without_permission_nothing_is_created(desks_db, box, monkeypatch):
    events, toolbox = _chat(box, monkeypatch, answer=False)
    asked = next(e for e in events if e["type"] == "permission_request")
    assert asked["tool"] == "desk_create" and "draft_id" in asked["input"]
    assert toolbox.calls == [] and counts(desks_db)["desks"] == 0
    assert next(e for e in events if e["type"] == "tool_result")["is_error"]


def test_with_permission_the_desk_is_created_after_the_answer(desks_db, box, monkeypatch):
    events, toolbox = _chat(box, monkeypatch, answer=True)
    assert any(e["type"] == "permission_request" for e in events)
    assert toolbox.calls == ["desk_create"] and counts(desks_db)["desks"] == 1
    result = next(e for e in events if e["type"] == "tool_result")
    assert not result["is_error"] and json.loads(result["text"])["name"] == "Con debate"


# ------------------------------------------------------------------------------------------------ the agents

def _tools(slug):
    from hokma.db.seeds import parse_frontmatter

    meta = parse_frontmatter((ROOT / "kit" / "template" / "agents" / f"{slug}.md").read_text(encoding="utf-8"))
    return {t.strip() for t in meta["tools"].split(",")}


def test_who_has_which_tool():
    assert {"mcp__hokma__desk_create", "mcp__hokma__desk_configure", "mcp__hokma__desk_dry_run", "mcp__hokma__desk_catalog_list"} <= _tools("hokma")
    chief = _tools("desk-chief")
    assert "mcp__hokma__desk_configure" in chief and "mcp__hokma__desk_create" not in chief
    for slug in ("signals", "risk", "bull-case", "bear-case", "judge"):
        assert not {"mcp__hokma__desk_create", "mcp__hokma__desk_configure"} & _tools(slug), slug


def test_hokma_never_says_it_cannot_create_a_desk():
    text = (ROOT / "kit" / "template" / "agents" / "hokma.md").read_text(encoding="utf-8")
    assert "Never answer that you cannot create a desk" in text and "`desk_create`" in text
    claude = (ROOT / "kit" / "template" / "CLAUDE.md").read_text(encoding="utf-8")
    assert "do not create anything" not in claude and "only from the app" not in claude
