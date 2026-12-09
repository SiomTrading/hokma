"""SPEC-038 hardening of the NinjaTrader 8 bridge ("SiomTrading Futures"): the age of a reading, the snapshot after a reconnection, a session that was
replaced, the names the owner sees and the non blocking sign-in."""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from pathlib import Path

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, proposal, ready  # noqa: F401  (fixtures)
from nt8_support import FULL, MID, NAME, VECTORS, Addon, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import accounts_msg, connect_addon, desk, nt, read_pnl, reconnect, update  # noqa: F401  (fixtures and helpers of the bridge tests)
from websockets.exceptions import ConnectionClosed

from hokma.broker import account_rules, external, nt8_bridge, nt8_pass, pnl, service
from hokma.broker.external import ConnectorError
from hokma.broker.nt8_bridge import Nt8Bridge
from hokma.broker.nt8_pass import PassService
from hokma.exec import live, prefilter
from hokma.i18n import catalog, use_language
from test_desk_rules import OWNER

NQ_LEG = {"contract_id": NQ, "symbol": "x", "side": "buy", "effect": "open", "qty": "1", "multiplier": "20", "tick_size": "0.25", "asset_type": "future"}


def neutral(effect: str = "open", side: str = "buy") -> dict:
    return {"fingerprint": "f" * 16, "type": "market", "tif": "day", "limit_price": None, "stop_price": None, "stop_loss": None, "take_profit": None,
            "reduce_only": False, "legs": [{**NQ_LEG, "effect": effect, "side": side}]}


# ---------------------------------------------------------------------------------------------------- 1. the age of a reading


def test_a_reading_older_than_the_limit_is_no_data_the_opening_is_refused_with_the_reason_and_the_close_goes_through(desk):
    nt = desk.nt
    account_rules.set_rule(desk.r.desk_id, desk.local, "daily_loss", 500, OWNER, mode="restriction", on_trip="block_entries", db=nt.db)
    assert pnl.MAX_AGE == 20.0
    desk.addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": 0.0}]})     # a long to close
    assert wait_for(lambda: nt.bridge.cache.positions(FULL))
    assert read_pnl(nt, desk.local) is not None
    nt.clock.now += pnl.MAX_AGE + 1                                           # the AddOn stopped pushing: the reading is older than the limit (clock of the cache)
    assert read_pnl(nt, desk.local) is None                                   # an old reading counts as a failed read: no data, at once
    assert nt.reader.board.view(desk.local, "ninjatrader")["state"] == "no_data"
    opening = prefilter.run(desk.r.desk_id, proposal(desk.r, side="buy", qty="1"), db=nt.db, skip=("monitor",))
    assert opening.blocked_by is not None and (opening.blocked_by.guard, opening.blocked_by.code) == ("live_loss", "broker_data_missing")
    assert "SiomTrading Futures (NinjaTrader 8)" in opening.blocked_by.why
    closing = prefilter.run(desk.r.desk_id, proposal(desk.r, side="sell", qty="1", effect="close", stop_loss=None), db=nt.db, skip=("monitor",))
    assert closing.blocked_by is None or closing.blocked_by.guard != "live_loss"          # closing is never stopped by the freeze
    desk.addon.send("account_update", update())                               # fresh data comes back: the account is measured again
    assert wait_for(lambda: (nt.bridge.cache.reading(FULL) or {}).get("received") == nt.clock.now)
    assert read_pnl(nt, desk.local) is not None
    again = prefilter.run(desk.r.desk_id, proposal(desk.r, side="buy", qty="1"), db=nt.db, skip=("monitor",))
    assert again.blocked_by is None or again.blocked_by.code != "broker_data_missing"


def test_the_reading_age_is_measured_with_its_own_received_stamp_not_with_the_time_the_reader_ran(desk):
    nt = desk.nt
    assert read_pnl(nt, desk.local) is not None
    stamp = nt.bridge.cache.reading(FULL)["received"]
    nt.clock.now = stamp + pnl.MAX_AGE                                         # exactly at the limit: still data
    assert read_pnl(nt, desk.local) is not None
    nt.clock.now = stamp + pnl.MAX_AGE + 0.5
    assert read_pnl(nt, desk.local) is None


@pytest.mark.parametrize("lang,words", [("es", "sin datos recientes"), ("en", "no recent data")])
def test_the_reason_of_the_missing_data_of_futures_is_in_both_languages(lang, words):
    assert "SiomTrading Futures (NinjaTrader 8)" in catalog(lang)["live.why.nt8_no_data"] and words in catalog(lang)["live.why.nt8_no_data"]


# ---------------------------------------------------------------------------------------------------- 4. the snapshot after a reconnection


def test_after_a_reconnection_the_account_stays_blocked_until_its_snapshot_is_complete(desk, caplog):
    nt = desk.nt
    account_rules.set_rule(desk.r.desk_id, desk.local, "daily_loss", 500, OWNER, mode="restriction", on_trip="block_entries", db=nt.db)
    assert read_pnl(nt, desk.local) is not None and nt.bridge.status()["snapshot_complete"] is True
    with caplog.at_level("INFO", logger="hokma.nt8"):
        desk.addon.ws.close(1000, "overflow")                                                  # the AddOn closes the connection when its queue is full
        assert wait_for(lambda: not nt.bridge.connected())
    assert any("overflow" in rec.getMessage() for rec in caplog.records)
    assert wait_for(lambda: pnl.latest_pnl(desk.local) is None)                                # the state is unknown the moment the connection is gone
    back = reconnect(nt)                                                      # it comes back and says nothing yet
    assert wait_for(lambda: nt.bridge.connected())
    assert back.got("snapshot")                                                                 # Hokma asked for the whole state
    assert read_pnl(nt, desk.local) is None and nt.bridge.status()["snapshot_complete"] is False
    measure, evals = live.evaluations(nt.db, desk.local, desk.r.desk_id)
    assert not measure.measured and [e.status for e in evals] == ["unmeasured"]
    back.send("accounts", accounts_msg(NAME))                                                   # the list of accounts is not the snapshot of the account
    assert wait_for(lambda: nt.bridge.cache.account_names() == [FULL])
    assert read_pnl(nt, desk.local) is None
    with submit_broker(desk) as broker:
        with pytest.raises(ConnectorError) as refused:
            broker.place_order(desk.local, neutral("open"))                                     # no new exposure while the state of the account is unknown
        assert refused.value.code == external.UNAVAILABLE and "SiomTrading Futures" in refused.value.detail and not back.commands
        assert broker.place_order(desk.local, neutral("close", "sell"))["status"] in ("WORKING", "FILLED")        # closing goes through
        assert back.commands[-1]["t"] == "place"
        back.send("account_update", update())
        assert wait_for(lambda: nt.bridge.cache.reading(FULL) is not None)
        assert read_pnl(nt, desk.local) is None                                                 # the reading alone is not the snapshot: the positions are missing
        with pytest.raises(ConnectorError):
            broker.place_order(desk.local, neutral("open"))
        back.send("positions", {"account": NAME, "items": []})
        assert wait_for(lambda: nt.bridge.status()["snapshot_complete"])
        assert wait_for(lambda: read_pnl(nt, desk.local) is not None)                           # complete: released
        assert broker.place_order(desk.local, neutral("open"))["status"] in ("WORKING", "FILLED")
        assert back.commands[-1]["t"] == "place" and len(back.commands) == 2


class submit_broker:
    """The live broker of the desk of the fixture, as a context."""

    def __init__(self, desk) -> None:
        from hokma.exec import submit

        self._cm = submit.open_broker(desk.nt.db, desk.r.desk_id, desk.local)

    def __enter__(self):
        return self._cm.__enter__()[0]

    def __exit__(self, *exc):
        return self._cm.__exit__(*exc)


def test_a_session_that_was_replaced_cannot_write_into_the_cache_of_the_new_one(nt):
    first = connect_addon(nt)
    second = reconnect(nt)
    assert wait_for(lambda: first.close_code == 4000)
    second.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: nt.bridge.cache.account_names() == [FULL])
    assert not nt.bridge.cache.account_ready(FULL)


# ---------------------------------------------------------------------------------------------------- 5. the name the owner sees


def test_the_owner_sees_siomtrading_futures_and_the_platform_behind_it(desk):
    nt = desk.nt
    assert external.BROKER_NAMES["ninjatrader"] == "SiomTrading Futures" and external.PLATFORMS["ninjatrader"] == "via NinjaTrader 8"
    status = nt.bridge.status()
    assert status["platform"] == "via NinjaTrader 8" and status["name"] == "SiomTrading Futures"
    with nt.db.read() as u:
        broker = next(b for b in u.broker.list_brokers() if b.kind == "ninjatrader")
    assert broker.name == "SiomTrading Futures"
    accounts = service.list_accounts(broker.id, db=nt.db)
    assert accounts and all(a["platform"] == "via NinjaTrader 8" and a["broker"] == "SiomTrading Futures" and a["name"].startswith("SiomTrading Futures") for a in accounts)
    assert not any("NinjaTrader" in a["name"] or "NinjaTrader" in a["broker"] for a in accounts)
    shown = [b for b in service.list_brokers(db=nt.db) if b["kind"] == "ninjatrader"]
    assert shown and shown[0]["name"] == "SiomTrading Futures" and shown[0]["platform"] == "via NinjaTrader 8"
    assert all("platform" not in b for b in service.list_brokers(db=nt.db) if b["kind"] != "ninjatrader")


def test_the_texts_a_user_can_read_do_not_name_the_connector_ninjatrader(desk):
    nt = desk.nt
    desk.addon.close()
    assert wait_for(lambda: not nt.bridge.connected())
    from hokma.broker.ninjatrader import NinjaTraderBroker

    with pytest.raises(ConnectorError) as raised:
        NinjaTraderBroker.bridge()
    assert "NinjaTrader" not in raised.value.detail and raised.value.detail == "SiomTrading Futures is not connected"


# ---------------------------------------------------------------------------------------------------- 8. the book


def test_ninjatrader_is_not_a_source_of_the_book_until_its_schema_allows_it():
    from hokma.backoffice import provenance

    migration = (Path(nt8_bridge.__file__).resolve().parents[1] / "db" / "migrations" / "0022_execution.sql").read_text(encoding="utf-8")
    allowed = set(re.search(r"source\s+TEXT NOT NULL CHECK \(source IN \(([^)]*)\)\)", migration).group(1).replace("'", "").replace(" ", "").split(","))
    assert allowed == set(provenance.SOURCES)                                                 # the code and the CHECK of the table say the same
    assert "ninjatrader" not in provenance.SOURCES and "ninjatrader" not in allowed          # adding it needs a migration (see NT8_API.md)
    from hokma.exec import levels

    assert "ninjatrader" not in levels.PROTECTIVE_STOP_KINDS                                  # the stop of NT8 is placed after the entry fills: not an atomic bracket


# ---------------------------------------------------------------------------------------------------- 9. Windows


# ---------------------------------------------------------------------------------------------------- 7. the sign-in does not block the loop


def test_the_signin_runs_off_the_loop_so_the_loop_keeps_ticking(keys):
    from nt8_support import Clock, Portal

    portal = Portal()
    plain = portal.__call__

    def slow(method, url, headers, body):
        time.sleep(0.4)
        return plain(method, url, headers, body)

    passes = PassService(transport=slow, store=keys, machine=lambda: MID, clock=Clock())

    async def scenario():
        ticks = 0
        done = asyncio.ensure_future(passes.login_async("member@example.com", "secret-pw"))
        while not done.done():
            await asyncio.sleep(0.02)
            ticks += 1
        await done
        return ticks

    assert asyncio.run(scenario()) >= 5                                                         # the loop ran many times while the portal was slow
    assert passes.membership() == "active"
    assert asyncio.run(passes.membership_async()) == "active"
