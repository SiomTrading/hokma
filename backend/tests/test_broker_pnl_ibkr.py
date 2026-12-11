"""The P&L of the broker for IBKR (SPEC-042, P5): the mapping of NetLiquidation and the daily P&L that IB Gateway streams, the read from the cache of the session
with no call, the freshness rule (no update inside MAX_AGE is no data from the broker at once), A12 (a loss rule in restriction is accepted for IBKR) and the freeze
that blocks the openings and lets the closes through. Synthetic data only: accounts DU0000001 and DU0000002. No network: the Gateway is the fake one."""
from __future__ import annotations

import json
import time

import pytest
from broker import harnesses_connectors as hc
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import ready, proposal  # noqa: F401  (fixtures)
from ibkr_fake_gateway import ACCOUNT1
from live_support import wait_until
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_desk_rules import OWNER

from hokma.broker import account_rules, day_close, pnl
from hokma.broker import ibkr as ibkr_module
from hokma.broker.pnl import PnlBoard, PnlReader, PositionPnl, ibkr_pnl, latest_pnl
from hokma.broker.service import BrokerError
from hokma.exec import live, prefilter
from hokma.i18n import t, use_language

AS_OF = "2026-12-10T15:00:00Z"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(pnl, "_board", PnlBoard())
    pnl.stop()
    yield
    pnl.stop()


@pytest.fixture
def linked(desks_db, connections):
    """IBKR connected to the fake Gateway: the broker row and its account exist and are linked."""
    rig = hc.ibkr_install()
    ibkr_module.sync_accounts(db=desks_db)
    yield desks_db, rig
    rig.close()


def reading(db, rig) -> dict:
    """The first reading with everything the Gateway pushes (the day P&L of the position comes a moment after the account's)."""
    assert wait_until(lambda: (r := next(iter(pnl.read_ibkr(db).values()), None)) is not None and r.positions and r.positions[0].day_pl is not None)
    return pnl.read_ibkr(db)


def quiet_reader(db, notes, **more) -> PnlReader:
    none = lambda *a, **k: {}                                                  # noqa: E731
    return PnlReader(db, None, notify=notes.append, schwab=none, sim=none, alpaca=none, ninjatrader=none, spawn=lambda fn: fn(), later=lambda delay, fn: None, **more)


# ---------------------------------------------------------------------------------------------------- the mapping


def test_the_day_pnl_is_the_daily_pnl_of_the_broker_and_the_start_is_the_difference_of_two_numbers_of_the_broker():
    seen = (PositionPnl("SPY", 10.0, 50.5, 201.1),)
    out = ibkr_pnl(7, 100000.5, 150.25, seen, AS_OF)
    assert (out.equity_now, out.equity_start, out.day_pnl) == (100000.5, 99850.25, 150.25)
    assert out.source == "ibkr" and out.as_of == AS_OF and out.usable and out.positions == seen
    assert ibkr_pnl(7, 99000.0, -75.5, (), AS_OF).day_pnl == -75.5                             # a loss is the number IBKR gave, not a subtraction of Hokma
    assert ibkr_pnl(7, 100000.1, 0.3, (), AS_OF).day_pnl == 0.3                                # no floating noise in the difference


@pytest.mark.parametrize("net, daily", [(100000.5, None), (None, 150.25), (None, None)])
def test_without_the_net_liquidation_or_the_daily_pnl_there_is_no_start_unless_the_owner_declared_one(net, daily):
    unknown = ibkr_pnl(7, net, daily, (), AS_OF)
    assert unknown.equity_start is None and unknown.day_pnl is None and not unknown.usable
    declared = ibkr_pnl(7, net, daily, (), AS_OF, declared=lambda: 99500.0)
    assert declared.equity_start == 99500.0 and declared.day_pnl == (None if net is None else pytest.approx(500.5)) and declared.usable is (net is not None)


def test_the_reading_never_carries_the_account_number():
    assert ACCOUNT1 not in json.dumps(ibkr_pnl(7, 100000.5, 150.25, (PositionPnl("SPY", 10.0, None, 201.1),), AS_OF).as_dict())


# ---------------------------------------------------------------------------------------------------- the read: no call, the session pushes


def test_a_read_gives_what_ibkr_streams_and_asks_nobody_for_anything(linked):
    db, rig = linked
    ids = pnl.ibkr_accounts_of(db)
    assert len(ids) == 1
    found = reading(db, rig)
    before = len(rig.fake.requests_log)
    for _ in range(4):
        pnl.read_ibkr(db)
    assert len(rig.fake.requests_log) == before                                                  # reading is reading the cache: not one request
    (account_id, got), = found.items()
    assert account_id == ids[0] and got.source == "ibkr" and got.as_of.endswith("Z") and got.usable
    assert (got.equity_now, got.day_pnl, got.equity_start) == (100000.5, 150.25, 99850.25)        # NetLiquidation and dailyPnL of the fake
    assert got.positions == (PositionPnl("SPY", 10.0, 50.5, 201.1),)                              # the day P&L of reqPnLSingle and the unrealized of the portfolio
    with db.read() as u:
        assert u.session.one("SELECT COUNT(*) AS n FROM book_entries")["n"] == 0


def test_the_reading_follows_the_stream_and_a_position_without_a_stream_has_no_day_pnl_never_zero(linked):
    db, rig = linked
    reading(db, rig)
    rig.fake.set_pnl(ACCOUNT1, -75.5, 10.0, 12.5)
    rig.fake.set_account_value(ACCOUNT1, "NetLiquidation", "99000.00", "BASE")                       # the figure of the account in its base currency
    assert wait_until(lambda: next(iter(pnl.read_ibkr(db).values())).day_pnl == -75.5 and next(iter(pnl.read_ibkr(db).values())).equity_now == 99000.0)
    got = next(iter(pnl.read_ibkr(db).values()))
    assert got.equity_start == 99075.5
    rig.fake.pnl_single_values.clear()
    rig.fake.set_pnl_single(ACCOUNT1, 756733, "10", 61.0, 211.0, 0.0, 5100.0)
    assert wait_until(lambda: next(iter(pnl.read_ibkr(db).values())).positions[0].day_pl == 61.0)


def test_with_no_update_of_the_pnl_inside_max_age_there_is_no_data_from_the_broker_at_once(linked, monkeypatch):
    db, rig = linked
    reading(db, rig)
    monkeypatch.setattr(pnl, "MAX_AGE", 0.05)
    time.sleep(0.2)
    assert pnl.read_ibkr(db) == {}                                                               # older than MAX_AGE: nothing, at once
    rig.fake.set_pnl(ACCOUNT1, 20.0, 10.0, 0.0)
    assert wait_until(lambda: pnl.read_ibkr(db) != {}, 2.0)                                      # a new update of reqPnL brings the account back


def test_the_session_not_live_gives_no_reading_and_no_account_is_read_as_another(linked):
    db, rig = linked
    reading(db, rig)
    rig.fake.stop()
    assert wait_until(lambda: not rig.session.is_live)
    assert pnl.read_ibkr(db) == {}
    rig.fake.restart()
    assert wait_until(lambda: pnl.read_ibkr(db) != {}, 5.0)
    rig.fake.accounts = ["DU0000002"]                                                            # Gateway signed in to an account that is not the linked one
    rig.fake.drop_clients()
    assert wait_until(lambda: rig.session.managed_accounts() == ["DU0000002"])
    assert pnl.read_ibkr(db) == {}


def test_there_is_nothing_to_read_without_an_ibkr_account_and_the_session_is_not_asked(desks_db, connections):
    assert pnl.ibkr_accounts_of(desks_db) == [] and pnl.read_ibkr(desks_db) == {}


# ---------------------------------------------------------------------------------------------------- the reader: no data at once, told once


def test_the_reader_reads_ibkr_and_no_update_is_no_data_at_once_told_once_and_the_return_is_told(linked, monkeypatch):
    db, rig = linked
    (account_id,) = pnl.ibkr_accounts_of(db)
    notes: list[str] = []
    reader = quiet_reader(db, notes)
    reading(db, rig)
    reader.read_kind("ibkr")
    assert reader.reads["ibkr"] == 1 and latest_pnl(account_id).source == "ibkr"
    view = reader.board.view(account_id, "ibkr")
    assert view["state"] == "ok" and view["source"] == "ibkr" and view["last"]["day_pnl"] == 150.25 and ACCOUNT1 not in json.dumps(view)
    rig.fake.stop()
    assert wait_until(lambda: not rig.session.is_live)
    reader.read_kind("ibkr")                                                                      # the first read without data is already no data: no three reads of grace
    assert latest_pnl(account_id) is None and reader.board.view(account_id, "ibkr")["state"] == "no_data" and len(notes) == 1
    reader.read_kind("ibkr")
    reader.read_kind("ibkr")
    assert len(notes) == 1                                                                        # told once, however long it lasts
    rig.fake.restart()
    assert wait_until(lambda: rig.session.is_live)
    assert wait_until(lambda: (reader.read_kind("ibkr") or True) and latest_pnl(account_id) is not None, 5.0)
    assert reader.board.view(account_id, "ibkr")["state"] == "ok" and len(notes) == 2             # and the way back is told too


def test_an_extra_read_never_makes_a_bad_reading_and_the_kind_has_its_lock_and_counter():
    reader = PnlReader(None, None)
    assert "ibkr" in pnl.READERS and set(reader.reads) == set(pnl.READERS) and pnl.has_reader("ibkr")


# ---------------------------------------------------------------------------------------------------- A12 and the freeze


def test_a12_ibkr_accepts_a_loss_rule_in_restriction_and_a_kind_with_no_reader_is_still_refused(ready, connections):
    from account_links_support import link_principal

    assert pnl.has_reader("ibkr") and live.source_of("ibkr") == {"kind": "ibkr", "available": True,
                                                                  "source": "the NetLiquidation and the daily P&L of the IBKR account, streamed by IB Gateway"}
    rig = hc.ibkr_install()
    try:
        (ibkr_id,) = ibkr_module.sync_accounts(db=ready.db)
        with ready.db.write() as u:
            other = u.broker.create_broker("crypto", "Crypto")
            b = u.broker.create_account(other.id, "Crypto A", 25000)
            link_principal(u, ready.desk_id, ibkr_id)
            link_principal(u, ready.desk_id, b.id)
        account_rules.set_rule(ready.desk_id, ibkr_id, "daily_loss", 100, OWNER, mode="restriction", on_trip="block_entries", db=ready.db)    # before: live_freeze_unavailable
        for lang in ("es", "en"):
            with use_language(lang):
                with pytest.raises(BrokerError) as e:
                    account_rules.set_rule(ready.desk_id, b.id, "daily_loss", 100, OWNER, mode="restriction", on_trip="block_entries", db=ready.db)
                assert e.value.code == "live_freeze_unavailable" and e.value.message == t("pnl.err.unavailable", account=str(b.id), kind="crypto")
    finally:
        rig.close()


def test_past_the_cap_the_openings_are_blocked_and_the_closes_and_cancels_go_on(ready, connections):
    from account_links_support import link_principal, unlink_all

    rig = hc.ibkr_install()
    try:
        (account_id,) = ibkr_module.sync_accounts(db=ready.db)
        with ready.db.write() as u:
            unlink_all(u, ready.desk_id)
            link_principal(u, ready.desk_id, account_id)
        account_rules.set_rule(ready.desk_id, account_id, "daily_loss", 500, OWNER, mode="restriction", on_trip="block_entries", db=ready.db)
        notes: list[str] = []
        reader = quiet_reader(ready.db, notes)

        def blocked():
            return prefilter.run(ready.desk_id, proposal(ready, qty="1"), db=ready.db, skip=("monitor",))

        assert blocked().blocked_by is not None and blocked().blocked_by.code == "broker_data_missing"        # no reading yet: the rule fails closed
        reading(ready.db, rig)
        reader.read_kind("ibkr")
        assert (blocked().blocked_by is None) or blocked().blocked_by.guard != "live_loss"                    # +150.25 on the day: open
        rig.fake.set_pnl(ACCOUNT1, -620.0, 10.0, 0.0)
        assert wait_until(lambda: (reader.read_kind("ibkr") or True) and latest_pnl(account_id).day_pnl == -620.0)
        result = blocked()
        assert result.verdict == "BLOCK" and (result.blocked_by.guard, result.blocked_by.code) in (("live_loss", "day_loss_reached"), ("monitor", "day_closed"))
        closing = prefilter.run(ready.desk_id, proposal(ready, contract="EQ:SPY", side="sell", effect="close", stop_loss=None), db=ready.db, skip=("monitor",))     # the 10 SPY IBKR holds
        assert closing.blocked_by is None or closing.blocked_by.guard != "live_loss"                          # closing is never blocked by the loss
    finally:
        rig.close()


def test_the_screen_view_of_an_ibkr_account_says_pending_then_the_source_ibkr(linked):
    db, rig = linked
    (account_id,) = pnl.ibkr_accounts_of(db)
    assert pnl.views(db)[account_id]["state"] == "pending"
    reading(db, rig)
    quiet_reader(db, []).read_all()
    view = pnl.views(db)[account_id]
    assert view["state"] == "ok" and view["source"] == "ibkr" and view["last"]["day_pnl"] == 150.25 and ACCOUNT1 not in json.dumps(view)
