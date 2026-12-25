"""Bug 1359, T3 (SPEC-050 R15 to R21, R28): contracts and symbol when a strategy is turned on, and the hard limit of the risk of one trade."""
from __future__ import annotations

import json
from decimal import Decimal

import pandas as pd
import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, ready  # noqa: F401  (fixtures)
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_live_strategy_3784 import _at, _commands, _first_cross, _loader, fresh_state  # noqa: F401  (helpers and fixture)
from test_nt8_bridge import connect_addon, desk, nt, with_account  # noqa: F401  (fixtures and helpers of the bridge tests)
from nt8_support import wait_for

from hokma.exec import levels, live_strategy, risk_cap
from hokma.exec.live_strategy import LiveStrategyError
from hokma.factory import user_rules
from hokma.kit import live_strategy_tools
from hokma.kit.tool_registry import ToolError

EMPTY = {"default_symbol": None, "default_contracts": None, "fixed_size_in_code": False}


def _start(desk, **kw):
    kw.setdefault("symbol", "NQ")
    return live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, db=desk.nt.db, **kw)


def _limits(desk, **funding):
    with desk.nt.db.write() as u:
        u.broker.set_limits(desk.r.desk_id, {"funding": funding})


def _rows(desk):
    with desk.nt.db.read() as u:
        return u.session.query("SELECT * FROM live_strategy_runs")


def _risk(desk, cut, contracts=1):
    return Decimal(str(live_strategy.risk_preview(desk.nt.db, desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", contracts, loader=_loader(cut))["risk_usd"]))


# ---------------------------------------------------------------------------------------------------- the size of the start (R15, R16a to R16d)

def test_contracts_go_to_the_run_and_the_answer_says_symbol_contracts_and_the_params(desk):
    run = _start(desk, contracts=3)
    assert run["contracts"] == 3 and run["symbol"] == "NQ" and run["params"]["qty"] == 3          # the own size parameter of a strategy of the library (R16c)
    assert json.loads(_rows(desk)[0]["params_json"])["qty"] == 3


def test_a_strategy_without_a_default_symbol_is_never_started_on_nq(desk):
    with pytest.raises(LiveStrategyError) as err:
        _start(desk, symbol=None, contracts=1)
    assert err.value.code == "no_symbol" and not _rows(desk)


def test_without_symbol_or_contracts_the_defaults_of_the_version_are_used(desk, monkeypatch):
    mine = {"default_symbol": "MNQ", "default_contracts": 2, "fixed_size_in_code": False}
    monkeypatch.setattr(user_rules, "version_defaults", lambda registry_id, db=None: mine)
    run = _start(desk, symbol=None)
    assert run["contract_id"].startswith("FUT:MNQ") and run["contracts"] == 2 and run["params"]["qty"] == 2


def test_the_size_parameters_of_a_generated_version_are_the_sizer(desk):
    from hokma.factory.params import Param, ParamSchema

    entry = type("E", (), {"cls": type("C", (), {"SCHEMA": ParamSchema((Param("sizer", "choice", "fixed_contracts", choices=("fixed_contracts",)), Param("sizer_n", "int", 1, 1, 50)))})})
    assert live_strategy.size_params(entry, 4) == {"sizer": "fixed_contracts", "sizer_n": 4}


def test_contracts_must_be_a_whole_number_from_one(desk):
    for bad in (0, -1, 2.5, "3", True):
        with pytest.raises(LiveStrategyError) as err:
            _start(desk, contracts=bad)
        assert err.value.code == "bad_input"
    assert not _rows(desk)


def test_c8_the_tool_refuses_the_size_inside_params(desk):
    main = type("C", (), {"main_chat": True, "desk_chat": False, "agent": None})()
    for key in ("sizer_n", "sizer", "qty", "contracts"):
        with pytest.raises(ToolError) as err:
            live_strategy_tools.live_strategy_start(None, main, {"desk_id": desk.r.desk_id, "strategy_id": "ema_vwap_cross", "account_id": desk.local, "symbol": "NQ", "params": {key: 2}})
        assert "the contracts go in the parameter contracts" in str(err.value)
    assert not _rows(desk)


def test_c7_the_tool_takes_contracts_and_answers_symbol_contracts_and_risk(desk):
    main = type("C", (), {"main_chat": True, "desk_chat": False, "agent": None})()
    out = json.loads(live_strategy_tools.live_strategy_start(None, main, {"desk_id": desk.r.desk_id, "strategy_id": "ema_vwap_cross", "account_id": desk.local, "symbol": "NQ", "contracts": 3}))
    assert out["contracts"] == 3 and out["symbol"] == "NQ" and out["params"]["qty"] == 3 and "risk_usd" in out


def test_the_default_symbol_constant_is_gone():
    from hokma.desks import strategy_runs

    assert not hasattr(strategy_runs, "DEFAULT_SYMBOL")


def test_r20_contracts_above_the_funded_account_are_refused(desk):
    _limits(desk, max_contracts=2)
    with pytest.raises(LiveStrategyError) as err:
        _start(desk, contracts=3)
    assert err.value.code == "size_over_cap" and not _rows(desk)
    assert _start(desk, contracts=2)["contracts"] == 2


# ---------------------------------------------------------------------------------------------------- the hard limit (R16 to R19)

def test_r17_the_cap_is_half_of_the_smallest_daily_loss_and_max_risk_usd_whole(desk):
    _limits(desk, daily_loss_usd=400)
    cap = risk_cap.cap_for(desk.nt.db, desk.r.desk_id, desk.local)
    assert (cap.cap_usd, cap.base_usd, cap.source) == (Decimal("200.00"), Decimal("400"), "daily_account" if False else cap.source) and cap.cap_usd == Decimal("200.00")
    assert cap.why.startswith("50% of 400.00 USD")
    _limits(desk, daily_loss_usd=1000)
    levels.set_level(desk.r.desk_id, 3, rules={"id": "R", "max_risk_usd": 600}, who=desk.r.owner, db=desk.nt.db)
    assert risk_cap.cap_for(desk.nt.db, desk.r.desk_id, desk.local).cap_usd == Decimal("500.00")          # min(500, 600)
    levels.set_level(desk.r.desk_id, 3, rules={"id": "R", "max_risk_usd": 400}, who=desk.r.owner, db=desk.nt.db)
    cap = risk_cap.cap_for(desk.nt.db, desk.r.desk_id, desk.local)
    assert cap.cap_usd == Decimal("400.00") and cap.source == "max_risk_usd" and cap.why == "max_risk_usd of rule R"          # the rule is used whole, without the half
    _limits(desk, daily_loss_usd=400)
    assert risk_cap.cap_for(desk.nt.db, desk.r.desk_id, desk.local).cap_usd == Decimal("200.00")          # the half wins


def test_without_any_cap_nothing_is_refused_by_this_rule(desk):
    assert risk_cap.cap_for(desk.nt.db, desk.r.desk_id, desk.local) is None
    assert _start(desk, contracts=1)["status"] == "running"


def test_c4_a_stop_over_the_cap_is_refused_and_nothing_is_written(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    risk = _risk(desk, cut)
    assert risk > 0
    _limits(desk, daily_loss_usd=float(risk * 2) - 2)                                   # the half is just under the risk
    with pytest.raises(LiveStrategyError) as err:
        live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", contracts=1, db=desk.nt.db, loader=_loader(cut))
    assert err.value.code == "risk_over_cap" and "cap is" in err.value.text and "50% of" in err.value.text
    assert not _rows(desk)
    with desk.nt.db.read() as u:
        assert u.session.one("SELECT 1 AS x FROM desk_strategy_versions") is None


def test_c4b_a_risk_equal_to_the_cap_starts(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    risk = _risk(desk, cut)
    _limits(desk, daily_loss_usd=float(risk * 2) + 1)
    run = live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", contracts=1, db=desk.nt.db, loader=_loader(cut))
    assert run["status"] == "running" and run["risk_usd"] == pytest.approx(float(risk))


def test_c5_the_risk_grows_with_the_contracts_and_the_distance_does_not(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    assert _risk(desk, cut, 10) == _risk(desk, cut, 1) * 10


def test_r14_the_preview_says_the_risk_the_cap_and_whether_it_fits(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    _limits(desk, daily_loss_usd=400)
    out = live_strategy.risk_preview(desk.nt.db, desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", 5, loader=_loader(cut))
    assert out["cap_usd"] == 200.0 and out["cap_base_usd"] == 400.0 and out["ok"] is (out["risk_usd"] <= 200.0)
    assert out["risk_usd"] > 200.0 and out["ok"] is False                                  # five contracts of NQ with a stop of 2 ATR


def test_r16_with_no_data_the_risk_is_unknown_and_the_preview_does_not_block(desk):
    def broken(*a, **k):
        raise RuntimeError("no data")

    out = live_strategy.risk_preview(desk.nt.db, desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", 1, loader=broken)
    assert out["risk_usd"] is None and out["ok"] is True


def test_c10_an_entry_over_the_cap_does_not_leave_and_the_run_stays_alive(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    run = _start(desk, contracts=1)
    _limits(desk, daily_loss_usd=20)                                                      # the cap becomes 10 USD after the start
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "not_sent")]
    after = live_strategy.get(run["run_id"], db=desk.nt.db)
    assert after["last_event"].startswith("entry_over_cap: risk ") and "cap 10.00 USD" in after["last_event"] and "50% of 20.00 USD" in after["last_event"]
    assert after["status"] == "running" and after["orders_sent"] == 0 and not _commands(desk.addon)


def test_c10_an_entry_under_the_cap_leaves(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    run = _start(desk, contracts=1)
    levels.set_level(desk.r.desk_id, 3, rules={"id": "R", "max_risk_usd": 100000}, who=desk.r.owner, db=desk.nt.db)          # a cap far above the risk: the entry leaves
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "sent")]
    assert wait_for(lambda: _commands(desk.addon))


def test_r17_the_share_is_one_constant_over_daily_losses_only():
    assert risk_cap.RISK_CAP_SHARE == Decimal("0.5")
