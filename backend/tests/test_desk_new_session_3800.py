"""SPEC-045 (task 3800, 1.8.24): the button "Nueva sesion" of the desk chat. The open conversation of the chief is archived (never deleted), a clean one is born
with the same chief, model and connection, the chat engine of the old one is stopped by its id, and nothing else moves: not the budget of the desk, not the live strategy."""
import inspect

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db, make_desk  # noqa: F401  (fixtures)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hokma.desks import api as desks_api, budget, service
from hokma.desks.errors import DeskError
from hokma.rpc.ws import SESSION_TOKEN


class FakeEngine:
    def __init__(self):
        self.forgotten: list[str] = []

    async def forget(self, conversation_id: str) -> None:
        self.forgotten.append(conversation_id)


@pytest.fixture
def client(desks_db, monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr("hokma.engine.api.get_engine", lambda: engine)
    app = FastAPI()
    app.include_router(desks_api.router)
    with TestClient(app) as c:
        c.headers.update({"X-Hokma-Token": SESSION_TOKEN})
        c.engine = engine
        yield c


def _count(db, table):
    with db.read() as u:
        return u.session.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def test_ca1_with_a_thread_the_old_one_is_archived_and_the_new_one_is_clean_with_the_same_chief_and_model(desks_db):
    desk = make_desk(desks_db)
    first = service.open_conversation(desk["id"], db=desks_db)
    with desks_db.write() as u:
        u.conversations.rename(first["conversation_id"], "keep me")
    out, old_id = service.new_conversation(desk["id"], db=desks_db)
    assert old_id == first["conversation_id"] and out["created"] is True
    assert out["conversation_id"] != first["conversation_id"]
    assert (out["agent_slug"], out["model"], out["engine"]) == (first["agent_slug"], first["model"], first["engine"])
    with desks_db.read() as u:
        old = u.conversations.get(old_id)
        assert old.archived and old.title == "keep me"                   # archived, not deleted
        assert not u.conversations.get(out["conversation_id"]).archived
        assert u.conversations.get(out["conversation_id"]).project_mode == "fixed"
    assert service.open_conversation(desk["id"], db=desks_db)["conversation_id"] == out["conversation_id"]   # the desk now opens the new one


def test_ca2_without_a_thread_it_just_creates_one(desks_db):
    desk = make_desk(desks_db)
    out, old_id = service.new_conversation(desk["id"], db=desks_db)
    assert old_id is None and out["created"] is True
    assert service.open_conversation(desk["id"], db=desks_db)["conversation_id"] == out["conversation_id"]


def test_ca2_twice_in_a_row_leaves_one_open_conversation_and_keeps_both_old_ones(desks_db):
    desk = make_desk(desks_db)
    a, _ = service.new_conversation(desk["id"], db=desks_db)
    b, old = service.new_conversation(desk["id"], db=desks_db)
    assert old == a["conversation_id"]
    with desks_db.read() as u:
        open_ids = [c.id for c in u.conversations.list(project_id=desk["project_id"], archived=False)]
    assert open_ids == [b["conversation_id"]]


def test_ca3_the_route_stops_only_the_chat_engine_of_the_old_conversation(client, desks_db):
    desk = make_desk(desks_db)
    first = service.open_conversation(desk["id"], db=desks_db)
    res = client.post(f"/api/desks/{desk['id']}/conversation/new")
    assert res.status_code == 200
    body = res.json()
    assert client.engine.forgotten == [str(first["conversation_id"])]
    assert body["conversation_id"] != first["conversation_id"] and body["agent_slug"] == first["agent_slug"] and body["model"] == first["model"]


def test_ca3_without_an_old_conversation_nothing_is_forgotten(client, desks_db):
    desk = make_desk(desks_db)
    assert client.post(f"/api/desks/{desk['id']}/conversation/new").status_code == 200
    assert client.engine.forgotten == []


def test_ca4_the_budget_of_the_desk_is_the_same_before_and_after(desks_db):
    desk = make_desk(desks_db)
    service.open_conversation(desk["id"], db=desks_db)
    before = budget.usage(desk["id"], db=desks_db)
    with desks_db.read() as u:
        cap = u.desks.get(desk["id"]).token_budget
    service.new_conversation(desk["id"], db=desks_db)
    assert budget.usage(desk["id"], db=desks_db) == before
    with desks_db.read() as u:
        assert u.desks.get(desk["id"]).token_budget == cap


def test_ca5_the_strategy_runs_are_not_touched_and_the_code_has_no_way_to_them(desks_db):
    desk = make_desk(desks_db)
    runs = _count(desks_db, "desk_strategy_runs")
    service.new_conversation(desk["id"], db=desks_db)
    assert _count(desks_db, "desk_strategy_runs") == runs
    code = inspect.getsource(service.new_conversation) + inspect.getsource(desks_api.desk_conversation_new)
    for word in ("strategy_runs", "live_strategy", "scheduler", "stop_run", "turn_off", "set_state"):
        assert word not in code


def test_ca8_a_desk_without_chief_and_an_archived_desk_are_refused(desks_db, client):
    desk = make_desk(desks_db)
    with desks_db.write() as u:
        u.session.execute("DELETE FROM desk_agents WHERE desk_id = :d AND role = 'chief'", {"d": desk["id"]})
    with pytest.raises(DeskError) as e:
        service.new_conversation(desk["id"], db=desks_db)
    assert (e.value.code, e.value.status) == ("chief_required", 409)
    res = client.post(f"/api/desks/{desk['id']}/conversation/new")
    assert res.status_code == 409 and res.json()["detail"]["code"] == "chief_required"
    other = make_desk(desks_db, name="Otra")
    service.archive_desk(other["id"], db=desks_db)
    with pytest.raises(DeskError) as e:
        service.new_conversation(other["id"], db=desks_db)
    assert e.value.code == "desk_archived"
    assert client.post(f"/api/desks/{other['id']}/conversation/new").status_code == 409


def test_the_route_needs_the_token(desks_db):
    app = FastAPI()
    app.include_router(desks_api.router)
    with TestClient(app) as c:
        assert c.post("/api/desks/1/conversation/new").status_code in (401, 403)
