"""Hokma 1.8.25 (task 3802, SPEC-046, option A): the approved versions with their live state, and "turn on from the global zone" that links, binds the account and runs, all or nothing.
The engine, the table and the one door are those of 1.8.23: these tests prove that the global zone reaches the same row and the same account, that turning off is the same call, and that nothing stays halfway."""
from __future__ import annotations

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, ready  # noqa: F401  (fixtures)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from permissions_support import HEADERS
from test_bank_tree_3466 import make
from test_live_strategy_3784 import fresh_state  # noqa: F401  (autouse fixture)
from test_strategy_runs_3799 import live_ready  # noqa: F401  (fixture: desk + Sim account, version linked)

from hokma.desks import api as desks_api
from hokma.desks import strategy_links, strategy_live, strategy_runs
from hokma.desks.errors import DeskError
from hokma.exec import live_strategy
from hokma.permissions.api import create_router
from hokma.rpc.ws import SESSION_TOKEN


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_router())
    app.include_router(desks_api.router)
    return TestClient(app)


def _state(r, registry_id):
    with r.db.read() as u:
        s = u.session
        return {"linked": s.one("SELECT 1 AS x FROM desk_strategy_versions WHERE desk_id = :d AND registry_id = :r", {"d": r.desk_id, "r": registry_id}) is not None,
                "bound": u.broker.strategy_bindings(r.desk_id).get(registry_id),
                "rows": s.query("SELECT state FROM desk_strategy_runs WHERE registry_id = :r", {"r": registry_id}),
                "engines": s.query("SELECT id FROM live_strategy_runs WHERE strategy_id = :r AND status = 'running'", {"r": registry_id})}


@pytest.fixture
def unlinked(live_ready):
    """The same desk, with a second approved version that is NOT linked to the desk."""
    r = live_ready
    r.other = make(r.db, title="Otra", tag="q")["registry_id"]
    return r


def test_t1_the_list_has_only_approved_versions_with_their_state_and_where_they_can_run(unlinked):
    r = unlinked
    listed = strategy_live.overview(r.db)["strategies"]
    ids = {x["registry_id"] for x in listed}
    assert {r.registry_id, r.other} <= ids
    one = next(x for x in listed if x["registry_id"] == r.other)
    assert one["state"] == "off" and one["live"] == [] and one["display_name"].endswith("v1")
    desk = next(d for d in one["desks"] if d["desk_id"] == r.desk_id)
    assert desk["linked"] is False and desk["accounts"] and desk["accounts"][0]["kind"] == "sim"
    with r.db.write() as u:                                                                  # a version that is not approved is not listed
        u.session.execute("UPDATE user_rule_versions SET status = 'draft' WHERE registry_id = :r", {"r": r.other})
    assert r.other not in {x["registry_id"] for x in strategy_live.overview(r.db)["strategies"]}


def test_t2_on_from_the_global_zone_links_binds_and_runs_the_same_row_as_from_the_desk(unlinked):
    r = unlinked
    out = strategy_live.turn_on(r.desk_id, r.other, r.account_id, symbol=NQ, db=r.db)
    assert out["state"] == "running" and out["account_id"] == r.account_id
    got = _state(r, r.other)
    assert got["linked"] and got["bound"] == r.account_id and [x["state"] for x in got["rows"]] == ["running"] and len(got["engines"]) == 1
    from_desk = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)                      # the desk's own door
    assert all(out[k] == from_desk[k] for k in ("desk_id", "state", "broker_kind", "source", "account_id"))                 # the same shape and the same account as the desk's own door
    again = strategy_live.turn_on(r.desk_id, r.other, r.account_id, symbol=NQ, db=r.db)                                  # idempotent: one loop, one row
    assert again["run_id"] == out["run_id"]
    assert len(_state(r, r.other)["rows"]) == 1 and len(_state(r, r.other)["engines"]) == 1


def test_off_from_either_side_removes_the_run_and_keeps_the_link(unlinked):
    r = unlinked
    strategy_live.turn_on(r.desk_id, r.other, r.account_id, symbol=NQ, db=r.db)
    strategy_runs.turn_off(r.desk_id, r.other, r.account_id, db=r.db)                                                     # the DELETE .../run of 1.8.23
    got = _state(r, r.other)
    assert got["engines"] == [] and [x["state"] for x in got["rows"]] == ["stopped"] and got["linked"] and got["bound"] == r.account_id
    assert next(x for x in strategy_live.overview(r.db)["strategies"] if x["registry_id"] == r.other)["state"] == "off"
    strategy_live.turn_on(r.desk_id, r.other, r.account_id, symbol=NQ, db=r.db)                                          # on again from the global zone
    client = _client()
    off = client.delete(f"/api/desks/{r.desk_id}/strategy-versions/{r.other}/run?account_id={r.account_id}", headers={"x-hokma-token": SESSION_TOKEN})
    assert off.status_code == 200 and off.json()["state"] == "stopped" and _state(r, r.other)["linked"]


def test_t2_it_refuses_what_is_not_approved_or_has_no_account_and_changes_nothing(unlinked):
    r = unlinked
    with r.db.write() as u:
        u.session.execute("UPDATE user_rule_versions SET status = 'draft' WHERE registry_id = :r", {"r": r.other})
    with pytest.raises(DeskError) as bad:
        strategy_live.turn_on(r.desk_id, r.other, r.account_id, db=r.db)
    assert bad.value.code == "strategy_version_unavailable"
    with r.db.write() as u:
        u.session.execute("UPDATE user_rule_versions SET status = 'generated' WHERE registry_id = :r", {"r": r.other})
    for account in (None, "1", True, r.account_id + 50):
        with pytest.raises(DeskError):
            strategy_live.turn_on(r.desk_id, r.other, account, db=r.db)
    got = _state(r, r.other)
    assert not got["linked"] and got["bound"] is None and got["rows"] == [] and got["engines"] == []


def test_t2_atomic_a_failure_at_the_last_step_leaves_nothing_behind(unlinked, monkeypatch):
    r = unlinked
    real = strategy_runs._upsert

    def boom(*a, **k):
        raise RuntimeError("the row could not be written")
    monkeypatch.setattr(strategy_runs, "_upsert", boom)
    with pytest.raises(RuntimeError):
        strategy_live.turn_on(r.desk_id, r.other, r.account_id, symbol=NQ, db=r.db)
    got = _state(r, r.other)
    assert not got["linked"] and got["bound"] is None and got["rows"] == [] and got["engines"] == []
    monkeypatch.setattr(strategy_runs, "_upsert", real)


def test_t2_atomic_a_refusal_of_the_engine_after_the_link_undoes_the_link_and_the_binding(unlinked, monkeypatch):
    r = unlinked
    from hokma.broker import desk_accounts

    original = live_strategy.start

    def bind_then_fail(*a, **k):
        desk_accounts.bind_strategy(a[0], a[1], a[2], db=k.get("db"))
        raise live_strategy.LiveStrategyError("orders_off", "the orders switch is off")
    monkeypatch.setattr(live_strategy, "start", bind_then_fail)
    with pytest.raises(DeskError) as refused:
        strategy_live.turn_on(r.desk_id, r.other, r.account_id, symbol=NQ, db=r.db)
    assert refused.value.extra["reason"] == "orders_off"
    got = _state(r, r.other)
    assert not got["linked"] and got["bound"] is None and got["rows"] == [] and got["engines"] == []
    monkeypatch.setattr(live_strategy, "start", original)


def test_a_failure_never_unlinks_or_stops_what_was_already_there(live_ready, monkeypatch):
    r = live_ready                                                                           # linked before
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(strategy_runs, "turn_on", boom)
    with pytest.raises(RuntimeError):
        strategy_live.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    assert _state(r, r.registry_id)["linked"]


def test_the_routes_need_token_and_owner_and_the_agents_have_no_route_or_tool(unlinked):
    r = unlinked
    c = _client()
    only_token = {"X-Hokma-Token": SESSION_TOKEN}
    assert c.get("/api/strategy-bank/live").status_code == 401
    listed = c.get("/api/strategy-bank/live", headers=only_token)
    assert listed.status_code == 200 and any(x["registry_id"] == r.other for x in listed.json()["strategies"])
    body = {"desk_id": r.desk_id, "account_id": r.account_id, "symbol": NQ}
    assert c.post(f"/api/strategy-bank/live/{r.other}/on", json=body).status_code == 401
    assert c.post(f"/api/strategy-bank/live/{r.other}/on", json=body, headers=only_token).status_code == 403          # an agent reads no owner confirmation
    assert c.post(f"/api/strategy-bank/live/{r.other}/on", json={"desk_id": r.desk_id}, headers=HEADERS).status_code == 400   # no account
    on = c.post(f"/api/strategy-bank/live/{r.other}/on", json=body, headers=HEADERS)
    assert on.status_code == 200 and on.json()["state"] == "running" and _state(r, r.other)["linked"]
    from hokma.kit import hokma_tools

    assert not [n for n in hokma_tools.TOOLS if "strategy_live" in n or "live_on" in n or "strategy_run" in n]


def test_the_strategies_tab_of_the_options_is_untouched_by_this_delivery():
    import subprocess

    out = subprocess.run(["git", "diff", "--name-only", "d32b037a", "HEAD"], capture_output=True, text=True, cwd=__file__.rsplit("/backend/", 1)[0]).stdout
    assert "desks/tabs/StrategiesTab.tsx" not in out
