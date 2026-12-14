"""Hokma 1.8.23 (task 3799, SPEC-044): the on/off in live of a strategy version, per account, against the Sim broker of Hokma.

The engine is the one of 1.8.19 (exec.live_strategy): these tests prove the switch around it, CA-1 to CA-9 of the SPEC, with the strategy of the 3784 tests (EMA crosses the VWAP) on the same walk of
bars, and the Sim as the account. Nothing here touches NinjaTrader: a real account is the same runner behind the orders switch of its broker (off by default)."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pandas as pd
import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, ready  # noqa: F401  (fixtures)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_bank_tree_3466 import make
from test_live_strategy_3784 import SPAN, _at, _first_cross, _loader, fresh_state  # noqa: F401  (fresh_state: autouse fixture of the 3784 tests, the memory of a run)

from hokma.broker import service
from hokma.desks import api as desks_api
from hokma.desks import strategy_links, strategy_runs
from hokma.desks.errors import DeskError
from hokma.exec import levels, live, live_strategy
from hokma.factory.spec import default_registry
from hokma.rpc.ws import SESSION_TOKEN

ROOT = Path(__file__).resolve().parents[2]


class Alias:
    """The registry with a version of the bank that runs the same strategy as ema_vwap_cross (the code of the bank is not what these tests are about)."""

    def __init__(self, base, alias, target):
        self.base, self.alias, self.target = base, alias, target

    @property
    def entries(self):
        return {**self.base.entries, self.alias: self.base.entries[self.target]}

    def build(self, strategy_id, params):
        return self.base.build(self.target if strategy_id == self.alias else strategy_id, params)


@pytest.fixture
def live_ready(ready, monkeypatch):
    """A desk with a Sim account, a version of the bank linked to it (Vinculada), the desk in level 1 (it operates alone) and the strategy known to the engine."""
    registry_id = make(ready.db)["registry_id"]
    monkeypatch.setattr(live_strategy, "registry", lambda: Alias(default_registry(), registry_id, "ema_vwap_cross"))
    strategy_links.set_enabled(ready.desk_id, registry_id, True, db=ready.db)
    levels.set_level(ready.desk_id, 1, who=ready.owner, db=ready.db)
    ready.registry_id = registry_id
    sent: list[str] = []
    monkeypatch.setattr(live, "_notify", lambda database, text: sent.append(text))
    ready.notices = sent
    return ready


def _held(r) -> float:
    from hokma.exec import submit

    with submit.open_broker(r.db, r.desk_id, r.account_id) as (broker, account):
        return float(sum(p.qty for p in broker.positions(account.id) if p.contract_id == NQ))


def _working(r) -> list[tuple[str, str]]:
    """Every order of the account with its status: what stays and what is cancelled is read from here."""
    from hokma.exec import submit

    with submit.open_broker(r.db, r.desk_id, r.account_id) as (broker, account):
        return sorted((str(o.order_id), str(o.status)) for o in (broker.orders(account.id) or ()))


def _proposals(r) -> int:
    with r.db.read() as u:
        return int(u.session.one("SELECT count(*) AS n FROM exec_proposals WHERE desk_id = :d", {"d": r.desk_id})["n"])


def _enter(r, after: int = 0):
    """Turn it on and let the first closed bar with a cross decide: returns the run, the frame and the stamp."""
    frame, stamp = _first_cross("buy", after)
    cut = frame[frame.index <= stamp]
    close = str(cut["close"].iloc[-1])
    r.board.feed(NQ, bid=str(float(close) - 0.25), ask=close, last=close)
    return frame, stamp, cut


# ----------------------------------------------------------------------------------------------------------------- CA-1: on in Sim sends the entry by the door

def test_ca1_turning_on_in_sim_runs_and_the_entry_leaves_by_exec_submit(live_ready):
    r = live_ready
    frame, stamp, cut = _enter(r)
    view = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    assert view["state"] == "running" and view["broker_kind"] == "sim" and view["registry_id"] == r.registry_id and view["bar"] == "5m"
    assert live_strategy.tick(r.db, now=_at(stamp), loader=_loader(cut)) == [(view["run_id"], "sent")]
    assert _held(r) == 1.0 and _proposals(r) == 1
    with r.db.read() as u:
        proposal = u.session.one("SELECT strategy_key, status, account_id FROM exec_proposals WHERE desk_id = :d", {"d": r.desk_id})
        record = u.session.one("SELECT count(*) AS n FROM broker_orders WHERE account_id = :a", {"a": r.account_id})
    assert proposal["strategy_key"] == r.registry_id and proposal["status"] in ("sent", "filled") and proposal["account_id"] == r.account_id and record["n"] >= 1      # the record of the door, not another way
    shown = strategy_runs.runs_of_desk(r.desk_id, r.db)
    assert [(x["state"], x["orders_sent"]) for x in shown["runs"]] == [("running", 1)]
    assert shown["accounts"] == [{"id": r.account_id, "name": "Sim A", "status": "active", "kind": "sim", "real": False, "orders_enabled": True}]


# --------------------------------------------------------------------------------------------------------------------- CA-2 and CA-3: off, and the position stays

def test_ca2_off_stops_the_decisions_and_ca3_leaves_the_position_and_its_orders(live_ready):
    r = live_ready
    frame, stamp, cut = _enter(r)
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    live_strategy.tick(r.db, now=_at(stamp), loader=_loader(cut))
    held, working, count = _held(r), _working(r), _proposals(r)
    assert held == 1.0 and working                                                                 # the entry, and what goes with it
    off = strategy_runs.turn_off(r.desk_id, r.registry_id, r.account_id, db=r.db)
    assert off["state"] == "stopped" and "flatten" not in off
    assert (_held(r), _working(r)) == (held, working)                                              # CA-3: nothing was closed, nothing was cancelled
    later = next(k for k in frame.index if k > stamp + pd.Timedelta(minutes=20))
    assert live_strategy.tick(r.db, now=_at(later), loader=_loader(frame[frame.index <= later])) == []        # CA-2: no run is looked at any more
    assert _proposals(r) == count
    with r.db.read() as u:
        row = u.session.one("SELECT state, stopped_reason FROM desk_strategy_runs WHERE desk_id = :d", {"d": r.desk_id})
    assert (row["state"], row["stopped_reason"]) == ("stopped", "owner")
    assert strategy_runs.turn_off(r.desk_id, r.registry_id, r.account_id, db=r.db)["state"] == "stopped"      # off twice is the same


def test_ca4_off_and_flatten_closes_the_account_after_the_loop_stopped(live_ready):
    r = live_ready
    frame, stamp, cut = _enter(r)
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    live_strategy.tick(r.db, now=_at(stamp), loader=_loader(cut))
    assert _held(r) == 1.0
    off = strategy_runs.turn_off(r.desk_id, r.registry_id, r.account_id, flatten=True, db=r.db)
    assert off["state"] == "stopped" and off["flatten"]["ok"] is True and off["flatten"]["closed"]
    assert _held(r) == 0.0 and not [o for o in _working(r) if o[1].upper() in ("WORKING", "PENDING", "ACCEPTED", "OPEN")]
    with r.db.read() as u:
        assert u.session.one("SELECT stopped_reason FROM desk_strategy_runs WHERE desk_id = :d", {"d": r.desk_id})["stopped_reason"] == "owner_flatten"
        assert u.session.one("SELECT count(*) AS n FROM live_strategy_runs WHERE status = 'running'")["n"] == 0


# ------------------------------------------------------------------------------------------------------------------------- CA-5: the hard limits are not jumped

def test_ca5_a_day_stop_or_the_orders_switch_refuses_the_entry_and_the_run_goes_on(live_ready):
    r = live_ready
    frame, stamp, cut = _enter(r)
    view = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    with r.db.write() as u:                                                                        # the stop of the day of the desk tripped
        u.session.execute("INSERT INTO desk_day_stops (desk_id, account_id, rule_id, loss, on_trip, closed_at, lifted_at, expires_at) "
                          "VALUES (:d, 0, 'daily_loss', '900', 'block', '2026-01-01 00:00:00', NULL, '2999-01-01 00:00:00')", {"d": r.desk_id})
    assert live_strategy.tick(r.db, now=_at(stamp), loader=_loader(cut)) == [(view["run_id"], "not_sent")]
    assert _held(r) == 0.0
    state = strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"][0]
    assert state["state"] == "running" and state["orders_sent"] == 0 and "refused" in state["last_event"]
    with r.db.write() as u:
        u.session.execute("DELETE FROM desk_day_stops")
    service.set_orders_enabled(r.broker_id, False, db=r.db)                                      # and the switch of the broker is a hard limit as well
    later_frame, later = _first_cross("buy", 1)
    cut2 = later_frame[later_frame.index <= later]
    assert live_strategy.tick(r.db, now=_at(later), loader=_loader(cut2)) == [(view["run_id"], "not_sent")]
    assert _held(r) == 0.0


def test_a_run_never_goes_to_an_account_whose_orders_switch_is_off(live_ready):
    r = live_ready
    service.set_orders_enabled(r.broker_id, False, db=r.db)
    with pytest.raises(DeskError) as refused:
        strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    assert refused.value.code == "strategy_run_refused" and refused.value.extra["reason"] == "orders_off"
    assert strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"] == []                              # nothing saved


# ------------------------------------------------------------------------------------------------------------------------------------ CA-6: idempotence

def test_ca6_turning_on_twice_is_one_loop_and_one_row(live_ready):
    r = live_ready
    first = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    second = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    assert first["run_id"] == second["run_id"] and second["state"] == "running"
    with r.db.read() as u:
        assert u.session.one("SELECT count(*) AS n FROM desk_strategy_runs")["n"] == 1
        assert u.session.one("SELECT count(*) AS n FROM live_strategy_runs WHERE status = 'running'")["n"] == 1
    with pytest.raises(Exception) as dup, r.db.write() as u:                                       # the database itself refuses a second row of the triple
        u.session.insert_row("desk_strategy_runs", {"desk_id": r.desk_id, "registry_id": r.registry_id, "account_id": r.account_id, "state": "running"})
    assert "unique" in str(dup.value).lower() or "constraint" in str(dup.value).lower()


def test_only_a_version_linked_to_the_desk_can_be_turned_on_and_unlinking_it_turns_it_off(live_ready):
    r = live_ready
    other = make(r.db, title="Otra", tag="z")["registry_id"]
    with pytest.raises(DeskError) as refused:
        strategy_runs.turn_on(r.desk_id, other, r.account_id, db=r.db)                          # Vinculada first
    assert refused.value.extra["reason"] == "not_linked"
    for bad in ((r.desk_id, r.registry_id, "1"), (r.desk_id, "", r.account_id), (True, r.registry_id, r.account_id)):
        with pytest.raises(DeskError) as err:
            strategy_runs.turn_on(*bad, db=r.db)
        assert err.value.code == "bad_strategy_run"
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    strategy_links.set_enabled(r.desk_id, r.registry_id, False, db=r.db)
    assert strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"][0]["state"] == "stopped"
    assert live_strategy.list_runs(r.desk_id, running_only=True, db=r.db) == []


# ------------------------------------------------------------------------------------------------------------------------------------ CA-7: the restart

def test_ca7_after_a_restart_the_running_switch_is_hooked_up_again_without_a_second_loop(live_ready):
    r = live_ready
    frame, stamp, cut = _enter(r)
    view = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    live_strategy._state.clear()                                                                   # a restart forgets what the process knew
    assert strategy_runs.resume(r.db) == [(r.desk_id, r.registry_id, r.account_id, "running")]
    assert [x["run_id"] for x in strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"]] == [view["run_id"]]
    with r.db.write() as u:                                                                        # the engine row was lost: the supervisor makes it again, once
        u.session.execute("UPDATE live_strategy_runs SET status = 'stopped'")
    assert strategy_runs.resume(r.db) == [(r.desk_id, r.registry_id, r.account_id, "running")]
    (again,) = live_strategy.list_runs(r.desk_id, running_only=True, db=r.db)
    assert again["run_id"] != view["run_id"]
    assert live_strategy.tick(r.db, now=_at(stamp), loader=_loader(cut)) == [(again["run_id"], "sent")]       # and it trades the bar that just closed, nothing of what was lost


def test_ca7_what_cannot_be_hooked_up_goes_to_error_with_its_reason_the_owner_is_told_and_nothing_is_sent(live_ready):
    r = live_ready
    frame, stamp, cut = _enter(r)
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    service.set_orders_enabled(r.broker_id, False, db=r.db)                                       # the account is not available when the server comes back
    assert strategy_runs.resume(r.db) == [(r.desk_id, r.registry_id, r.account_id, "error")]
    (view,) = strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"]
    assert view["state"] == "error" and "orders switch" in view["error_detail"] and view["stopped_reason"] == "resume_failed"
    assert len(r.notices) == 1 and "NOT started" in r.notices[0]
    assert live_strategy.tick(r.db, now=_at(stamp), loader=_loader(cut)) == [] and _held(r) == 0.0 and _proposals(r) == 0
    assert strategy_runs.resume(r.db) == []                                                        # an error is not retried by itself: the owner turns it on again
    service.set_orders_enabled(r.broker_id, True, db=r.db)
    assert strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)["state"] == "running"


def test_a_run_the_owner_stopped_from_the_chat_is_not_revived_by_a_restart(live_ready):
    r = live_ready
    view = strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    live_strategy.stop(view["run_id"], db=r.db)                                                    # the same stop the chat tool uses
    assert strategy_runs.resume(r.db) == []
    assert live_strategy.list_runs(r.desk_id, running_only=True, db=r.db) == []


# ------------------------------------------------------------------------------------------------------------------- CA-9: closed bars only

def test_ca9_only_the_closed_bar_is_traded_never_the_one_in_progress(live_ready):
    r = live_ready
    frame, stamp, cut = _enter(r)
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, db=r.db)
    forming = pd.DataFrame({"open": [1.0], "high": [99999.0], "low": [0.5], "close": [2.0], "volume": [1.0]}, index=[stamp + SPAN])        # the bar that is open when the answer comes
    with_forming = pd.concat([cut, forming])
    live_strategy.tick(r.db, now=_at(stamp), loader=_loader(with_forming))
    (run,) = strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"]
    assert run["last_bar_at"] == stamp.strftime("%Y-%m-%d %H:%M:%S") and _held(r) == 1.0           # it decided on the closed bar, with the real quote of the bar before


# ------------------------------------------------------------------------------------------------------------------------------------ the API

def _client():
    app = FastAPI()
    app.include_router(desks_api.router)
    return TestClient(app), {"x-hokma-token": SESSION_TOKEN}


def test_the_routes_turn_on_list_and_turn_off_with_the_flag_and_need_the_token(live_ready):
    r = live_ready
    client, headers = _client()
    base = f"/api/desks/{r.desk_id}"
    assert client.get(f"{base}/runs").status_code == 401
    assert client.post(f"{base}/strategy-versions/{r.registry_id}/run", json={"account_id": r.account_id}).status_code == 401
    refused = client.post(f"{base}/strategy-versions/{r.registry_id}/run", json={"account_id": r.account_id + 50, "symbol": NQ}, headers=headers)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "strategy_run_refused" and refused.json()["detail"]["reason"] == "account_not_in_desk"
    assert client.post(f"{base}/strategy-versions/{r.registry_id}/run", json={}, headers=headers).status_code == 400
    on = client.post(f"{base}/strategy-versions/{r.registry_id}/run", json={"account_id": r.account_id, "symbol": NQ}, headers=headers)
    assert on.status_code == 200 and on.json()["state"] == "running"
    listed = client.get(f"{base}/runs", headers=headers).json()
    assert [x["state"] for x in listed["runs"]] == ["running"] and listed["accounts"][0]["kind"] == "sim"
    off = client.delete(f"{base}/strategy-versions/{r.registry_id}/run?account_id={r.account_id}", headers=headers)
    assert off.status_code == 200 and off.json()["state"] == "stopped" and "flatten" not in off.json()
    assert client.get(f"{base}/runs", headers=headers).json()["runs"][0]["state"] == "stopped"


def test_the_agents_have_no_write_on_the_table_and_no_tool_turns_a_run_on():
    from hokma.db import transfer

    assert "desk_strategy_runs" in transfer.LIVE_RUN_TABLES                                       # the role of the agents is revoked the write on every table of that list
    routes = {(m, route.path) for route in desks_api.router.routes for m in getattr(route, "methods", ())}
    assert ("POST", "/api/desks/{desk_id}/strategy-versions/{registry_id}/run") in routes
    from hokma.kit import hokma_tools

    assert not [name for name in hokma_tools.TOOLS if "strategy_run" in name]                      # the switch is the owner's, by the screen: the chat tools of 1.8.19 are the only ones, and they are the main chat's


# -------------------------------------------------------------------------------------------------------- CA-8: the one door (architecture)

ORDER_METHODS = {"place_order", "replace_order", "cancel_order", "submit_order", "create_order", "edit_order", "close_position", "close_all_positions", "cancel_all_orders", "place_orders"}
# the files that may call exec.submit.dispatch, the only function that calls the order methods of a broker (and takes the lock of the account)
DISPATCH_CALLERS = {"backend/hokma/exec/submit.py", "backend/hokma/exec/approvals.py", "backend/hokma/exec/live.py", "backend/hokma/broker/owner_orders.py", "backend/hokma/broker/service.py"}
RUNNER_FILES = ("backend/hokma/exec/live_strategy.py", "backend/hokma/desks/strategy_runs.py")


def _tree(rel: str) -> ast.AST:
    return ast.parse((ROOT / rel).read_text(encoding="utf-8"))


def test_ca8_the_runner_has_no_way_to_a_broker_but_exec_submit():
    for rel in RUNNER_FILES:
        tree = _tree(rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                assert name not in ORDER_METHODS and name not in ("dispatch", "account_lock"), f"{rel}:{node.lineno} calls {name}"
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, "module", None) or ""
                names = {a.name for a in node.names}
                assert not (module.startswith("hokma.broker.") and module.split(".")[-1] in ("ninjatrader", "sim", "sim_engine", "nt8_bridge", "schwab", "alpaca", "ibkr", "crypto")), f"{rel} imports a connector"
                assert "dispatch" not in names, f"{rel}:{node.lineno} imports dispatch"
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in ("submit", "submit_module")}
        assert used <= {"submit", "flatten", "profile_line", "open_broker"} | {"SENT_STATUSES"}, f"{rel} uses {used - {'submit', 'flatten', 'profile_line', 'open_broker', 'SENT_STATUSES'}} of exec.submit"


def test_ca8_only_the_known_files_call_dispatch():
    callers = set()
    for path in (ROOT / "backend/hokma").rglob("*.py"):
        if path.name == "hardblock.py":                                                            # the command parser has a function of its own named dispatch: nothing to do with orders
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and (getattr(node.func, "id", None) in ("dispatch", "exec_dispatch") or (isinstance(node.func, ast.Attribute) and node.func.attr == "dispatch" and getattr(node.func.value, "id", "") in ("submit", "exec_submit"))):
                callers.add(path.relative_to(ROOT).as_posix())
    assert callers <= DISPATCH_CALLERS, sorted(callers - DISPATCH_CALLERS)
