"""Bug 1359, findings of the security review on T1 and T2: the fixed size needs the sizer, it also rules the runs that already exist and its mark fails closed."""
from __future__ import annotations

import json

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, ready  # noqa: F401  (fixtures)
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_live_strategy_3784 import _at, _commands, _first_cross, _loader, fresh_state  # noqa: F401  (helpers and fixture)
from test_nt8_bridge import connect_addon, desk, nt, with_account  # noqa: F401  (fixtures and helpers of the bridge tests)
from test_strategy_runs_3799 import live_ready  # noqa: F401  (fixture)

from hokma.desks import strategy_runs
from hokma.exec import levels, live_strategy
from hokma.factory import user_rules
from hokma.factory.usercode import static_check

FIXED = {"default_symbol": "MNQ", "default_contracts": 4, "fixed_size_in_code": True}
FREE = {"default_symbol": None, "default_contracts": None, "fixed_size_in_code": False}


def _defaults(monkeypatch, answer):
    monkeypatch.setattr(user_rules, "version_defaults", lambda registry_id, db=None: answer)


# ---------------------------------------------------------------------------------------------------- 1: the sizer

def test_a_fixed_version_needs_the_sizer_fixed_contracts_not_only_the_number(monkeypatch):
    _defaults(monkeypatch, FIXED)
    user_rules.check_fixed_size("u_x", "MNQ", 4, "fixed_contracts")
    for sizer in ("fixed_risk", "vol_target", None, "other"):
        with pytest.raises(user_rules.UserRuleError) as err:
            user_rules.check_fixed_size("u_x", "MNQ", 4, sizer)
        assert "fixed_size_version" in str(err.value) and "sizer fixed_contracts" in str(err.value)


def test_start_passes_the_sizer_of_the_run_to_the_check(desk, monkeypatch):
    seen = {}
    monkeypatch.setattr(user_rules, "check_fixed_size", lambda registry_id, symbol, contracts, sizer="fixed_contracts", db=None: seen.update(symbol=symbol, contracts=contracts, sizer=sizer))
    live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", contracts=2, db=desk.nt.db)
    assert seen == {"symbol": "NQ", "contracts": 2, "sizer": None}                         # a strategy of the library has no sizer: for a fixed version that is a refusal


# ---------------------------------------------------------------------------------------------------- 2: the runs that already exist

def test_a_run_that_stops_fitting_its_version_is_stopped_with_the_event_before_it_trades(desk, monkeypatch):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    run = live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", contracts=1, db=desk.nt.db)
    _defaults(monkeypatch, FIXED)                                                              # the version was marked as fixed after the run started
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "fixed_size_version")]
    after = live_strategy.get(run["run_id"], db=desk.nt.db)
    assert after["status"] == "stopped" and after["last_event"].startswith("fixed_size_version: ") and "fixes 4 contracts of MNQ" in after["last_event"]
    assert after["orders_sent"] == 0 and not _commands(desk.addon)


def test_a_run_that_fits_its_version_keeps_trading(desk, monkeypatch):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    run = live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", contracts=1, db=desk.nt.db)
    _defaults(monkeypatch, FREE)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "sent")]


def test_the_supervisor_sends_a_surviving_run_that_does_not_fit_to_error(live_ready, monkeypatch):
    r = live_ready
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, contracts=1, db=r.db)          # the engine row survives the restart
    _defaults(monkeypatch, FIXED)
    assert strategy_runs.resume(r.db) == [(r.desk_id, r.registry_id, r.account_id, "error")]
    view = strategy_runs.runs_of_desk(r.desk_id, r.db)["runs"][0]
    assert view["state"] == "error" and "fixed_size_version" in view["error_detail"]
    assert live_strategy.list_runs(r.desk_id, running_only=True, db=r.db) == []             # and the engine was stopped


def test_the_supervisor_keeps_a_surviving_run_that_fits(live_ready, monkeypatch):
    r = live_ready
    strategy_runs.turn_on(r.desk_id, r.registry_id, r.account_id, symbol=NQ, contracts=1, db=r.db)
    _defaults(monkeypatch, FREE)
    assert strategy_runs.resume(r.db) == [(r.desk_id, r.registry_id, r.account_id, "running")]


# ---------------------------------------------------------------------------------------------------- 3: the mark fails closed

@pytest.mark.parametrize("code, names", [
    ("CONTRACTS, MULTIPLIER = 4, 2\n", ["CONTRACTS", "MULTIPLIER"]),
    ("[QTY, LOTS] = (3, 5)\n", ["QTY", "LOTS"]),
    ("CONTRACTS, other = load()\n", ["CONTRACTS"]),
    ("QTY: int\n", ["QTY"]),
    ("SIZE += 1\n", ["SIZE"]),
    ("n_contracts = int(read())\n", ["n_contracts"]),
    ("a = b = 1\nBIG_POINT, *rest = 2, 3\n", ["BIG_POINT"]),
])
def test_the_mark_and_the_finding_see_the_same_names(code, names):
    assert static_check.declared_size(code)["names"] == names
    assert [f.message.split()[0] for f in static_check.size_findings(code)] == names


def test_the_values_of_a_tuple_are_read_and_the_ones_that_cannot_be_read_still_mark_the_version():
    assert static_check.declared_size("CONTRACTS, MULTIPLIER = 4, 2\n") == {"names": ["CONTRACTS", "MULTIPLIER"], "contracts": 4, "symbol": "MNQ"}
    unreadable = static_check.declared_size("CONTRACTS, x = f()\n")
    assert unreadable == {"names": ["CONTRACTS"], "contracts": None, "symbol": None}

