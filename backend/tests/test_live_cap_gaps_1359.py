"""Bug 1359, SPEC-050 R19: an entry with no stop does not leave when a cap exists, and a daily loss rule that needs the equity says cap_unmeasured when the broker gives none."""
from __future__ import annotations

import dataclasses

from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, ready  # noqa: F401  (fixtures)
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_live_contracts_1359 import _limits, _start
from test_live_strategy_3784 import _at, _commands, _first_cross, _loader, fresh_state  # noqa: F401  (helpers and fixture)
from test_nt8_bridge import connect_addon, desk, nt, with_account  # noqa: F401  (fixtures and helpers of the bridge tests)
from nt8_support import wait_for

from hokma.exec import levels, live_strategy


def _armed(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    return cut, stamp, _start(desk, contracts=1)


def _without_stop(monkeypatch):
    real = live_strategy.proposals_of

    def wrapped(*a, **k):
        proposals, notes = real(*a, **k)
        return [dataclasses.replace(p, stop_loss=None) for p in proposals], notes

    monkeypatch.setattr(live_strategy, "proposals_of", wrapped)


def test_an_entry_without_stop_does_not_leave_when_a_cap_exists_and_the_run_stays_alive(desk, monkeypatch):
    cut, stamp, run = _armed(desk)
    _limits(desk, daily_loss_usd=100000)                                                  # a cap far above any risk: only the missing stop can stop the entry
    _without_stop(monkeypatch)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "not_sent")]
    after = live_strategy.get(run["run_id"], db=desk.nt.db)
    assert after["last_event"].startswith("entry_without_stop") and after["status"] == "running" and after["orders_sent"] == 0 and not _commands(desk.addon)


def test_an_entry_without_stop_is_not_held_by_this_rule_when_there_is_no_cap(desk, monkeypatch):
    cut, stamp, run = _armed(desk)
    _without_stop(monkeypatch)
    live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut))
    assert "entry_without_stop" not in live_strategy.get(run["run_id"], db=desk.nt.db)["last_event"]          # this rule is only about the cap; what the entry does without a stop is up to the guards


def test_without_equity_a_percentage_rule_is_unmeasured_and_nothing_is_blocked(desk, monkeypatch):
    cut, stamp, run = _armed(desk)
    with desk.nt.db.write() as u:
        u.broker.set_limits(desk.r.desk_id, {"max_daily_loss_pct": 2})
    real = live_strategy._account_state
    monkeypatch.setattr(live_strategy, "_account_state", lambda *a, **k: (*real(*a, **k)[:3], None))
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "sent")]
    after = live_strategy.get(run["run_id"], db=desk.nt.db)
    assert after["last_event"].startswith("cap_unmeasured") and "percentage" in after["last_event"]
    assert wait_for(lambda: _commands(desk.addon))


def test_with_equity_nothing_is_unmeasured(desk):
    cut, stamp, run = _armed(desk)
    with desk.nt.db.write() as u:
        u.broker.set_limits(desk.r.desk_id, {"max_daily_loss_pct": 2})
    live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut))
    assert "cap_unmeasured" not in live_strategy.get(run["run_id"], db=desk.nt.db)["last_event"]
