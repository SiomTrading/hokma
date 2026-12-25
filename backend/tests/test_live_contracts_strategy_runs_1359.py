"""Bug 1359, T3 (SPEC-050 R14, R15, R28): the switch with contracts, the supervisor after a restart and the route of the risk."""
from __future__ import annotations

import json

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, ready  # noqa: F401  (fixtures)
from test_live_strategy_3784 import _at, _first_cross, _loader, fresh_state  # noqa: F401  (fresh_state: autouse fixture of the 3784 tests)
from test_strategy_runs_3799 import _client, live_ready  # noqa: F401  (fixtures and helpers of the 3799 tests)

from hokma.desks import strategy_runs
from hokma.desks.errors import DeskError
from hokma.factory import user_rules


def _rows(r):
    with r.db.read() as u:
        return u.session.query("SELECT * FROM live_strategy_runs ORDER BY id")


def test_the_switch_takes_the_contracts_and_keeps_them_in_the_run(live_ready):
    r = live_ready
    view = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, contracts=3, db=r.db)
    assert view["state"] == "running" and json.loads(_rows(r)[0]["params_json"])["qty"] == 3          # the strategy of these tests sizes with its own qty (R16c)


def test_the_switch_without_symbol_and_without_a_default_is_refused_not_started_on_nq(live_ready, monkeypatch):
    r = live_ready
    monkeypatch.setattr(user_rules, "version_defaults", lambda registry_id, db=None: {"default_symbol": None, "default_contracts": None, "fixed_size_in_code": False})
    with pytest.raises(DeskError) as err:
        strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, db=r.db)
    assert err.value.code == "strategy_run_refused" and not _rows(r)


def test_the_switch_without_symbol_takes_the_default_symbol_and_contracts_of_the_version(live_ready, monkeypatch):
    r = live_ready
    monkeypatch.setattr(user_rules, "version_defaults", lambda registry_id, db=None: {"default_symbol": "MNQ", "default_contracts": 2, "fixed_size_in_code": False})
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, db=r.db)
    row = _rows(r)[0]
    assert row["contract_id"].startswith("FUT:MNQ") and json.loads(row["params_json"]).get("qty", json.loads(row["params_json"]).get("sizer_n")) == 2


def test_c9_after_a_restart_the_run_comes_back_with_the_symbol_and_the_contracts_it_had(live_ready):
    r = live_ready
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, contracts=4, db=r.db)
    with r.db.write() as u:
        u.session.execute("UPDATE live_strategy_runs SET status = 'stopped'")                    # the engine row was lost
    assert strategy_runs.resume(r.db) == [(r.desk_id, r.registry_id, r.account_id, "running")]
    last = _rows(r)[-1]
    params = json.loads(last["params_json"])
    assert last["status"] == "running" and last["contract_id"] == NQ and 4 in (params.get("qty"), params.get("sizer_n"))


def test_r28_a_run_that_no_longer_fits_its_version_goes_to_error_on_resume(live_ready, monkeypatch):
    r = live_ready
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, contracts=1, db=r.db)
    with r.db.write() as u:
        u.session.execute("UPDATE live_strategy_runs SET status = 'stopped'")
    monkeypatch.setattr(user_rules, "version_defaults", lambda registry_id, db=None: {"default_symbol": "MNQ", "default_contracts": 4, "fixed_size_in_code": True})
    assert strategy_runs.resume(r.db) == [(r.desk_id, r.registry_id, r.account_id, "error")]
    view = strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"][0]
    assert view["state"] == "error" and "fixed_size_version" in view["error_detail"]


def test_the_routes_take_contracts_and_the_risk_route_answers_without_writing(live_ready, monkeypatch):
    r = live_ready
    client, headers = _client()
    base = f"/api/desks/{r.desk_id}/strategy-versions/{r.registry_id}"
    on = client.post(f"{base}/run", json={"account_id": r.account_id, "symbol": NQ, "contracts": 2}, headers=headers)
    assert on.status_code == 200 and on.json()["state"] == "running"
    risk = client.get(f"{base}/risk?account_id={r.account_id}&symbol=NQ&contracts=2", headers=headers)
    assert risk.status_code == 200 and {"risk_usd", "cap_usd", "cap_base_usd", "cap_source", "ok"} <= set(risk.json())
    assert client.get(f"{base}/risk?account_id={r.account_id}", headers=headers).status_code == 200          # the defaults of the version
    monkeypatch.setattr(user_rules, "version_defaults", lambda registry_id, db=None: {"default_symbol": None, "default_contracts": None, "fixed_size_in_code": False})
    assert client.get(f"{base}/risk?account_id={r.account_id}", headers=headers).status_code == 409          # no symbol and none by default: refused, never NQ
    assert client.get(f"{base}/risk?account_id={r.account_id}&symbol=NQ").status_code == 401
