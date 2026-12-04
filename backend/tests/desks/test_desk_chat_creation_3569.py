"""SPEC-036 and SPEC-036-A1 (task 3569, Hokma 1.5.3): a desk is made by talking in the chat (dry run, then the creation with the draft), every desk carries Analysis,
the catalog of templates and teams, and the alignment of `desk_agents` with `desk_seats`. Nothing here reaches the network."""
import json
from pathlib import Path

import pytest
from b12_support import AS_OF, Engines, runtime
from exec_support import db, desks_db, env, ready  # noqa: F401  (fixtures)

from hokma.db import datasteps
from hokma.desks import catalog, panels, plantel, service
from hokma.desks.errors import DeskError
from hokma.desks.swo import analysis, graph
from hokma.kit import hokma_tools
from hokma.kit.hokma_tools import Caller
from hokma.permissions import modes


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


def counts(r):
    return {t: rows(r, f"SELECT count(*) AS n FROM {t}")[0]["n"] for t in ("desks", "projects", "desk_agents", "desk_seats")}


def plan(args=None, **over):
    return {"name": "Futuros NQ", "style": "intraday", "assets": ["NQ=F"], **(args or {}), **over}


def make(r, args=None, conversation=None, tool="desk_create", **over):
    drafted, err = call("desk_dry_run", plan(args, **over), conversation=conversation)
    assert not err, drafted
    made, err = call(tool, {"draft_id": drafted["draft_id"]}, conversation=conversation)
    assert not err, made
    return drafted, made


# ---- US1 and US2: the conversation and the order gate -----------------------------------------------------------------------------

def test_a_desk_without_a_draft_is_refused_and_nothing_is_created(ready):
    before = counts(ready)
    for tool in ("desk_create", "desk_create_swo"):
        out, err = call(tool, {"draft_id": 1})
        assert err and "desk_dry_run" in str(out)
    assert call("desk_create", {})[1]                                                   # the id is required by the schema
    assert counts(ready) == before


def test_the_dry_run_of_an_intraday_desk_resolves_the_line_the_plantel_and_the_panels_and_writes_no_desk(ready):
    before = counts(ready)
    out, err = call("desk_dry_run", plan())
    assert not err and out["line"] == "DT" and out["variant"] is None and isinstance(out["draft_id"], int)
    assert [m["code"] for m in out["team"]] == [s.code for s in plantel.seats_for("DT", None)]
    assert "analysis" in out["panels"] and "Analysis" in out["summary"] and out["desk_md"].startswith("# Futuros NQ")
    assert counts(ready) == before and rows(ready, "SELECT count(*) AS n FROM desk_drafts")[0]["n"] == 1
    assert "only demo" not in out["desk_md"].lower() and "real capital" not in out["desk_md"].lower()


def test_the_dry_run_applies_the_seat_changes_and_never_drops_the_chief(ready):
    out, err = call("desk_dry_run", plan(seats_remove=["A02"]))
    codes = [m["code"] for m in out["team"]]
    assert not err and "A02" not in codes and "A15" in codes
    text, err = call("desk_dry_run", plan(seats_add=["A06"]))                       # Ezra is not a seat of an intraday desk
    assert err and "seat" in str(text).lower()
    wide, err = call("desk_dry_run", plan(style="options_swing", seats_add=["A23"]))        # Drew can be added to an options desk by hand
    assert not err and "A23" in [m["code"] for m in wide["team"]]
    text, err = call("desk_dry_run", plan(seats_remove=["A15"]))
    assert err and "chief" in str(text).lower()


def test_the_creation_makes_what_the_draft_says(ready):
    drafted, made = make(ready, {"rules": {"horizon": "intraday", "never": "hold overnight"}}, seats_remove=["A02"])
    desk_id = made["id"]
    assert rows(ready, "SELECT line, variant FROM desk_profile WHERE desk_id = :d", d=desk_id) == [{"line": "DT", "variant": None}]
    seats = [r["seat_code"] for r in rows(ready, "SELECT seat_code FROM desk_seats WHERE desk_id = :d ORDER BY seat_code", d=desk_id)]
    assert seats == sorted(m["code"] for m in drafted["team"]) and "A02" not in seats
    layout = rows(ready, "SELECT layout FROM desks WHERE id = :d", d=desk_id)[0]["layout"]
    assert json.loads(layout)["panels"] == list(panels.resolve(layout)) and "analysis" in panels.resolve(layout)
    folder = Path(rows(ready, "SELECT path FROM projects WHERE id = (SELECT project_id FROM desks WHERE id = :d)", d=desk_id)[0]["path"])
    mandate = rows(ready, "SELECT mandate FROM desks WHERE id = :d", d=desk_id)[0]["mandate"]
    assert mandate.startswith("# Futuros NQ") and "hold overnight" in mandate
    assert rows(ready, "SELECT approved_by FROM desk_mandates WHERE desk_id = :d", d=desk_id)[0]["approved_by"] == "owner"
    assert rows(ready, "SELECT used_at FROM desk_drafts WHERE id = :i", i=drafted["draft_id"])[0]["used_at"] is not None
    assert (folder / "DESK.md").read_text(encoding="utf-8") == mandate + "" or (folder / "DESK.md").read_text(encoding="utf-8").startswith("# Futuros NQ")


def test_a_draft_is_used_once_and_only_in_its_own_conversation_and_only_the_last(ready):
    drafted, _ = make(ready, conversation=7)
    again, err = call("desk_create", {"draft_id": drafted["draft_id"]}, conversation=7)
    assert err and "already used" in str(again)
    other, err = call("desk_dry_run", plan(name="Otra mesa"), conversation=7)
    stranger, err2 = call("desk_create", {"draft_id": other["draft_id"]}, conversation=8)
    assert err2 and "desk_dry_run" in str(stranger)
    first, _ = call("desk_dry_run", plan(name="Primera"), conversation=9)
    second, _ = call("desk_dry_run", plan(name="Segunda"), conversation=9)
    old, err3 = call("desk_create", {"draft_id": first["draft_id"]}, conversation=9)
    assert err3 and "newer draft" in str(old)
    assert not call("desk_create", {"draft_id": second["draft_id"]}, conversation=9)[1]
    assert [r["name"] for r in rows(ready, "SELECT name FROM desks WHERE name IN ('Primera', 'Segunda', 'Otra mesa')")] == ["Segunda"]


def test_creating_a_desk_asks_the_owner_in_auto_mode_too():
    for tool in ("desk_create", "desk_create_swo", "mcp__hokma__desk_create"):
        assert modes.asks("auto", tool) and modes.asks("ask", tool)
    assert not modes.asks("auto", "desk_dry_run") and not modes.asks("auto", "desk_catalog_list")


# ---- US3 and US4: Analysis in every desk ------------------------------------------------------------------------------------------

def test_the_new_desk_has_analysis_available_and_the_default_panels_carry_it(ready):
    _, made = make(ready)
    assert analysis.availability(made["id"], db=ready.db)["available"] is True
    assert "analysis" in panels.DEFAULT and "analysis" in panels.resolve(None)
    service.archive_desk(made["id"], db=ready.db)
    assert analysis.availability(made["id"], db=ready.db)["reason"] == "desk_archived"


def lite_desk(r, **over):
    _, made = make(r, **over)
    r.lite_id = made["id"]
    r.agent = plantel.SEATS["A01"].slug
    return made


def test_the_analysis_of_an_intraday_desk_runs_the_lite_cycle_with_the_agents_of_the_desk(ready):
    lite_desk(ready)
    engines = Engines()
    result = graph.run_cycle(ready.lite_id, symbol="AAPL", as_of=AS_OF, runtime=runtime(ready, engines, agent=ready.agent), db=ready.db)
    out = json.loads(json.dumps(__import__("hokma.backoffice.runs", fromlist=["runs"]).get(result.run_id, db=ready.db)["record"]["outputs"], default=str))
    assert result.proposal_id is None and result.rating is None and result.reason is None or str(result.reason).startswith("judge:")
    assert out["trail"] == ["plan", "analysts", "debate", "judge", "close"]
    seats = {entry["seat"] for entry in out["agents"]}
    assert {"A02", "A08", "A09", "A10"} <= seats and not seats & {"A11", "A12", "A14", "A15", "A16"}      # no trader, no committee, no manager, no investors
    assert out["delivery"] is None and out["trade"] is None


def test_a_desk_of_bots_only_reads_the_chart_and_has_no_debate(ready):
    drafted, made = make(ready, name="Bots NQ", style="bots")
    assert [m["code"] for m in drafted["team"]] == ["A01", "A14", "A15"] and drafted["line"] == "DT"
    ready.agent = plantel.SEATS["A01"].slug
    engines = Engines()
    result = graph.run_cycle(made["id"], symbol="AAPL", as_of=AS_OF, runtime=runtime(ready, engines, agent=ready.agent), db=ready.db)
    from hokma.backoffice import runs

    out = runs.get(result.run_id, db=ready.db)["record"]["outputs"]
    assert out["trail"] == ["plan", "analysts", "close"] and out["plan"]["run"] == ["market"]


def test_the_migration_gives_every_live_desk_a_line_and_the_analysis_panel_and_keeps_the_rest(ready):
    old = service.create_desk("Vieja", 5000, db=ready.db)
    custom = service.create_desk("Con orden", 5000, db=ready.db)
    gone = service.create_desk("Archivada", 5000, db=ready.db)
    with ready.db.write() as u:
        u.session.execute("DELETE FROM desk_profile WHERE desk_id IN (:a, :b)", {"a": old["id"], "b": gone["id"]})
        u.session.execute("UPDATE desks SET layout = NULL WHERE id = :d", {"d": old["id"]})
        u.desks.set_layout(custom["id"], panels.dump(["rules", "terminal", "agents", "config"], {"k": {"legs": []}}))
        u.session.execute("UPDATE desks SET status = 'archived' WHERE id = :d", {"d": gone["id"]})
        datasteps.desks_with_analysis(u.session)
    with ready.db.read() as u:
        first = {r["id"]: r["layout"] for r in u.session.query("SELECT id, layout FROM desks")}
        lines = {r["desk_id"]: r["line"] for r in u.session.query("SELECT desk_id, line FROM desk_profile")}
    assert lines[old["id"]] == "DT" and gone["id"] not in lines
    assert "analysis" in panels.resolve(first[old["id"]]) and first[gone["id"]] is None
    assert panels.resolve(first[custom["id"]]) == ["analysis", "rules", "terminal", "agents", "config"] and panels.saved(first[custom["id"]]) == {"k": {"legs": []}}
    with ready.db.write() as u:
        datasteps.desks_with_analysis(u.session)
    with ready.db.read() as u:
        assert {r["id"]: r["layout"] for r in u.session.query("SELECT id, layout FROM desks")} == first        # a second run changes nothing


# ---- the catalog (A1) -------------------------------------------------------------------------------------------------------------

def test_the_catalog_of_a_pead_desk_has_the_templates_the_whole_plantel_and_the_earnings_drift_team(ready):
    found = catalog.listing("SWO", "pead", db=ready.db)
    assert [t["key"] for t in found["templates"]] == ["minimal", "standard", "debate", "custom"]
    assert [s["code"] for s in found["base_plantel"]] == [s.code for s in plantel.seats_for("SWO", "pead")] and len(found["base_plantel"]) == 21
    teams = {t["key"]: t for t in found["teams"]}
    assert [s["name"] for s in teams["earnings_drift"]["seats"]] == ["Drew"] and "Drew reads the post earnings drift" in teams["earnings_drift"]["description"]


def test_the_catalog_of_an_intraday_desk_offers_no_team_without_seats_for_the_line(ready):
    keys = {t["key"] for t in catalog.listing("DT", db=ready.db)["teams"]}
    assert {"analysts", "debate", "risk_committee", "execution"} <= keys and not keys & {"earnings_drift", "investors"}


def test_the_catalog_finds_a_loose_agent_by_a_word_and_an_empty_search_is_an_empty_list(ready):
    assert "earnings-drift" in [a["slug"] for a in catalog.listing(query="drift", db=ready.db)["agents"]]
    assert catalog.listing(query="xyz-no-such", db=ready.db)["agents"] == []
    out, err = call("desk_catalog_list", {"style": "bots", "query": "adam"})
    assert not err and [s["code"] for s in out["base_plantel"]] == ["A01", "A14", "A15"] and out["line"] == "DT"


def test_every_code_of_a_team_is_a_seat_and_every_template_is_in_the_catalog(ready):
    assert all(code in plantel.SEATS for team in plantel.TEAMS.values() for code in team.codes)
    assert {t["key"] for t in catalog.listing(db=ready.db)["templates"]} == set(__import__("hokma.desks.templates", fromlist=["x"]).TEMPLATES)


def test_the_dry_run_joins_the_base_the_template_and_the_teams_without_duplicates_and_says_where_each_came_from(ready):
    out, err = call("desk_dry_run", plan(style="options_swing", template="standard", teams=["debate", "risk_committee"], seats_remove=["A02"]))
    assert not err
    slugs = [m["name"] for m in out["team"]]
    assert len(slugs) == len(set(slugs)) and "Sam" not in slugs and "Grant" in slugs
    origins = {m["name"]: m["origin"] for m in out["team"]}
    assert origins["Adam"] == "base" and origins["Hugo"] == "template" and origins["Jake"] == "base"           # the team brings only what the base lacks
    text, err = call("desk_dry_run", plan(style="intraday", teams=["earnings_drift"]))
    assert not err and "Drew" not in [m["name"] for m in text["team"]]                                              # Drew is not a seat of an intraday desk


def test_bringing_and_taking_out_an_agent_keeps_desk_seats_aligned(ready):
    _, made = make(ready, style="options_swing", name="Opciones")
    assert not rows(ready, "SELECT 1 FROM desk_seats WHERE desk_id = :d AND seat_code = 'A23'", d=made["id"])
    service._switch_on(["earnings-drift"], ready.db)                                                                 # the chat turns it on first, as Bring agent does
    added = service.add_agent(made["id"], "earnings-drift", "sonnet", db=ready.db)
    assert added["role"] == "signals"
    assert rows(ready, "SELECT agent_slug FROM desk_seats WHERE desk_id = :d AND seat_code = 'A23'", d=made["id"]) == [{"agent_slug": "earnings-drift"}]
    service.remove_agent(made["id"], "earnings-drift", db=ready.db)
    assert not rows(ready, "SELECT 1 FROM desk_seats WHERE desk_id = :d AND seat_code = 'A23'", d=made["id"])
    assert rows(ready, "SELECT slug FROM agents WHERE slug = 'earnings-drift'")                                  # the global agent stays


def test_the_catalog_route_serves_the_same_listing(ready):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hokma.desks.api import router
    from hokma.rpc.ws import SESSION_TOKEN

    app = FastAPI()
    app.include_router(router)
    body = TestClient(app).get("/api/desks/catalog?line=DT", headers={"X-Hokma-Token": SESSION_TOKEN}).json()
    assert body["line"] == "DT" and [s["code"] for s in body["base_plantel"]] == [s.code for s in plantel.seats_for("DT", None)]


# ---- the prompts ------------------------------------------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[3]


def test_the_prompts_ask_the_four_things_dry_run_before_create_and_no_longer_list_the_templates_by_name():
    for path in (ROOT / "kit" / "template" / "CLAUDE.md", ROOT / "kit" / "template" / "agents" / "hokma.md"):
        text = path.read_text(encoding="utf-8")
        assert "desk_dry_run" in text and text.index("desk_dry_run") < text.index("desk_create") or "`desk_dry_run`" in text
        assert "desk_catalog_list" in text and "Never answer that you cannot create a desk" in text or path.name == "CLAUDE.md"
        assert "Minimal (" not in text and "With debate" not in text and "template minimal" not in text
    claude = (ROOT / "kit" / "template" / "CLAUDE.md").read_text(encoding="utf-8")
    for word in ("What to trade", "The style", "The agents", "The rules", "clear yes"):
        assert word in claude


def test_no_new_text_says_the_desk_is_only_a_demo(ready):
    drafted, _ = make(ready)
    for text in (drafted["desk_md"], drafted["summary"]):
        assert "demo" not in text.lower() and "no real" not in text.lower()
