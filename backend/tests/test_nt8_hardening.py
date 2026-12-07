"""SPEC-038 hardening of the NinjaTrader 8 bridge ("SiomTrading Futures"): the age of a reading, the atomic states of the pairing, what a stranger cannot change,
the snapshot after a reconnection, the names the owner sees, the check of the client of the socket and the non blocking sign-in."""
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
from nt8_support import MID, NAME, VECTORS, Addon, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import accounts_msg, desk, nt, pair_and_connect, read_pnl, reconnect, update  # noqa: F401  (fixtures and helpers of the bridge tests)
from websockets.exceptions import ConnectionClosed

from hokma.broker import account_rules, external, nt8_bridge, nt8_peer, nt8_pass, pnl, service
from hokma.broker.external import ConnectorError
from hokma.broker.nt8_bridge import Nt8Bridge, fingerprint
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
    assert wait_for(lambda: nt.bridge.cache.positions(NAME))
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
    assert wait_for(lambda: (nt.bridge.cache.reading(NAME) or {}).get("received") == nt.clock.now)
    assert read_pnl(nt, desk.local) is not None
    again = prefilter.run(desk.r.desk_id, proposal(desk.r, side="buy", qty="1"), db=nt.db, skip=("monitor",))
    assert again.blocked_by is None or again.blocked_by.code != "broker_data_missing"


def test_the_reading_age_is_measured_with_its_own_received_stamp_not_with_the_time_the_reader_ran(desk):
    nt = desk.nt
    assert read_pnl(nt, desk.local) is not None
    stamp = nt.bridge.cache.reading(NAME)["received"]
    nt.clock.now = stamp + pnl.MAX_AGE                                         # exactly at the limit: still data
    assert read_pnl(nt, desk.local) is not None
    nt.clock.now = stamp + pnl.MAX_AGE + 0.5
    assert read_pnl(nt, desk.local) is None


@pytest.mark.parametrize("lang,words", [("es", "sin datos recientes"), ("en", "no recent data")])
def test_the_reason_of_the_missing_data_of_futures_is_in_both_languages(lang, words):
    assert "SiomTrading Futures (NinjaTrader 8)" in catalog(lang)["live.why.nt8_no_data"] and words in catalog(lang)["live.why.nt8_no_data"]


# ---------------------------------------------------------------------------------------------------- 2. the states of the pairing


def test_the_claim_of_the_pairing_is_atomic_and_every_step_needs_the_state_and_the_owner_it_expects():
    bridge = Nt8Bridge(object(), object())
    bridge.pair_start()
    verdict, epoch, first = bridge._pair_claim()
    assert verdict == "claimed" and first
    assert bridge._pair_claim()[0] == "busy"                                                # the second client finds it taken
    assert not bridge._pair_set(epoch, "confirm", by=first, state="offered")                  # the state is not the one expected
    assert not bridge._pair_set(epoch, "verifying", by="somebody-else", state="confirm", fp="AAAA-BBBB-CCCC")      # not the owner
    assert not bridge._pair_set(epoch + 1, "verifying", by=first, state="confirm", fp="AAAA-BBBB-CCCC")           # not the epoch
    assert bridge._pair_set(epoch, "verifying", by=first, state="confirm", fp="AAAA-BBBB-CCCC", decision=None)
    assert not bridge._pair_set(epoch, "verifying", by=first, state="confirm")                # the state moved: a second move from the old state is refused
    assert bridge._pair_claim()[0] == "busy"


def test_the_answer_of_the_owner_is_tied_to_the_fingerprint_and_to_the_connection_that_waits():
    bridge = Nt8Bridge(object(), object())
    bridge.pair_start()
    _verdict, epoch, owner = bridge._pair_claim()
    assert bridge._pair_set(epoch, "verifying", by=owner, state="confirm", fp="AAAA-BBBB-CCCC", decision=None)
    assert not bridge.pair_decide(True, "DDDD-EEEE-FFFF")                                     # another AddOn's fingerprint is not an answer for this one
    assert bridge._decision(epoch, owner) is None
    assert bridge.pair_decide(True, "aaaa bbbb cccc")                                          # case and separators do not matter
    assert bridge._decision(epoch, owner) == "confirm"
    assert bridge._decision(epoch, "another-connection") == "over"                            # a connection that is not the owner never reads it
    assert not bridge.pair_decide(False, "AAAA-BBBB-CCCC")                                    # one answer per request


def test_two_addons_that_race_for_the_same_code_only_one_pairs_and_the_other_gets_pair_busy(nt):
    calls: list[int] = []

    def slow_peer(host, port, server):
        calls.append(port)
        time.sleep(0.5)                                                                       # the window in which a second hello used to find the code free
        return True

    nt.bridge._peer = slow_peer
    code = nt.bridge.pair_start()["code"]
    one, two = Addon(nt.server.url, now=nt.clock), Addon(nt.server.url, now=nt.clock)
    nt.addons.extend((one, two))
    one.connect()
    two.connect()
    busy = []
    for addon in (one, two):
        try:
            frame = addon.plain_recv(timeout=0.2)
        except TimeoutError:
            continue
        if frame["t"] == "pair_busy":
            busy.append(addon)
    assert len(busy) == 1 and len(calls) == 1                                                 # the loser never reached the check of the client
    winner = one if busy[0] is two else two
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    assert nt.bridge.pair_state()["fingerprint"] == fingerprint(winner.pub())                 # the state is the winner's, not overwritten by the other
    assert nt.bridge.pair_decide(True, fingerprint(winner.pub()))
    assert winner.pair_a5(code) is None
    pair_id = nt.passes.pair_get(MID)[0]
    assert pair_id == winner.pair[0]
    with pytest.raises(ConnectionClosed):
        busy[0].plain_recv()                                                                   # the loser stays closed and has no pair


def test_a_new_hello_does_not_inherit_the_answer_given_to_an_addon_that_left(nt):
    nt.bridge.pair_start()
    first = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(first)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    assert nt.bridge.pair_decide(True, fingerprint(first.pub()))
    first.close()
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "waiting_addon")             # the code waits for another AddOn, with no answer left behind
    second = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(second)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    with pytest.raises(TimeoutError):
        second.plain_recv(timeout=0.6)                                                         # no offer: the owner has not answered for THIS fingerprint
    assert nt.bridge.pair_state()["fingerprint"] == fingerprint(second.pub())


def test_a_new_code_while_the_proof_is_computed_aborts_the_pairing_and_nothing_is_kept(nt, monkeypatch):
    original = nt8_bridge.pair_secret

    def secret_then_new_code(*args):
        result = original(*args)
        nt.bridge.pair_start()                                                                 # the owner asks for a new code while the AddOn's proof is being checked
        return result

    monkeypatch.setattr(nt8_bridge, "pair_secret", secret_then_new_code)
    code = nt.bridge.pair_start()["code"]
    addon = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    assert nt.bridge.pair_decide(True, fingerprint(addon.pub()))
    with pytest.raises(ConnectionClosed):
        addon.pair_a5(code)                                                                    # the proof was right, but the pairing it belonged to is gone: no pair_ok
    assert nt.passes.pair_get(MID) is None
    state = nt.bridge.pair_state()
    assert state["state"] == "waiting_addon" and state["code"] not in (None, code)             # the new code is intact and waiting


def test_a_wrong_code_kills_the_code_in_force_even_when_the_epoch_changed_meanwhile(nt, monkeypatch):
    original = nt8_bridge.pair_secret

    def secret_then_new_code(*args):
        result = original(*args)
        nt.bridge.pair_start()
        return result

    monkeypatch.setattr(nt8_bridge, "pair_secret", secret_then_new_code)
    code = nt.bridge.pair_start()["code"]
    addon = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    assert nt.bridge.pair_decide(True, fingerprint(addon.pub()))
    reply = addon.pair_a5("AAAAAAAA" if code != "AAAAAAAA" else "BBBBBBBB")
    assert reply["t"] == "pair_fail"
    state = nt.bridge.pair_state()
    assert state["state"] == "idle" and state["code"] is None and state["result"] == "bad_code"     # the code in force (the new one) died too
    assert nt.passes.pair_get(MID) is None


def test_the_card_sees_the_states_of_the_pairing_as_the_owner_lives_them(nt):
    assert nt.bridge.pair_card()["state"] == "idle"
    code = nt.bridge.pair_start()["code"]
    card = nt.bridge.pair_card()
    assert card["state"] == "waiting_addon" and card["code"] == code and 0 < card["expires_in"] <= 60
    addon = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: nt.bridge.pair_card()["state"] == "confirm")
    assert nt.bridge.pair_card()["fingerprint"] == fingerprint(addon.pub())
    assert nt.bridge.pair_decide(True, fingerprint(addon.pub()))
    assert wait_for(lambda: nt.bridge.pair_card()["state"] == "waiting_proof")
    assert addon.pair_a5(code) is None
    assert wait_for(lambda: nt.bridge.pair_card()["state"] == "paired")
    nt.bridge.pair_start()
    wrong = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(wrong)
    assert wait_for(lambda: nt.bridge.pair_card()["state"] == "confirm")
    assert nt.bridge.pair_decide(True, fingerprint(wrong.pub()))
    assert wrong.pair_a5("AAAAAAAA")["t"] == "pair_fail"
    failed = nt.bridge.pair_card()
    assert failed["state"] == "failed" and failed["reason"] == "bad_code" and failed["code"] is None


def test_a_client_that_cannot_be_checked_leaves_a_reason_the_card_can_show(nt):
    nt.bridge._peer = lambda host, port, server: "no_connection_row"
    nt.bridge.pair_start()
    stranger = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(stranger)
    with pytest.raises(ConnectionClosed) as closed:
        stranger.plain_recv()
    assert closed.value.rcvd.code == 4416
    card = nt.bridge.pair_card()
    assert card["state"] == "waiting_addon" and card["reason"] == "peer_refused" and card["detail"] == "no_connection_row"
    assert card["hint"] == nt8_peer.REASONS["no_connection_row"]
    nt.bridge.pair_start()
    assert nt.bridge.pair_card()["reason"] is None and nt.bridge.pair_card()["hint"] is None           # a new code clears it


# ---------------------------------------------------------------------------------------------------- 3. nothing changes before auth_ok


def test_a_hello_with_a_false_version_from_a_client_that_never_proves_itself_changes_nothing_and_asks_nothing(nt):
    paired = pair_and_connect(nt)
    pair = paired.pair
    paired.close()
    assert wait_for(lambda: not nt.bridge.connected())
    nt.portal.activation = VECTORS["activation"]["min_version_2"]
    nt.passes.ensure_activation(force=True)
    asks, before = nt.portal.asks, nt.passes.addon_version
    assert before == "1.0.0"
    liar = Addon(nt.server.url, pair=pair, version="0.0.1").connect()                          # a version the activation refuses, said by a client with no proof
    nt.addons.append(liar)
    assert liar.plain_recv()["t"] == "auth"
    liar.plain_send("auth_ok", {"proof": "0" * 64, "session_id": "x", "license": "licensed"})      # a proof that is not the right one
    with pytest.raises(ConnectionClosed):
        liar.plain_recv()
    ghost = Addon(nt.server.url, pair=pair, version="9.9.9").connect()
    nt.addons.append(ghost)
    assert ghost.plain_recv()["t"] == "auth"
    ghost.close()                                                                               # one that does not even finish the handshake
    time.sleep(0.3)
    assert nt.passes.addon_version == before and nt.bridge.outdated is False and nt.bridge.pair_again is False
    assert nt.portal.asks == asks and not nt.bridge.connected()
    assert nt.bridge.status()["outdated"] is False


def test_only_a_client_that_is_ninjatrader_of_this_user_can_make_the_card_say_pair_again(nt):
    pair_and_connect(nt).close()
    nt.bridge._peer = lambda host, port, server: False
    stranger = Addon(nt.server.url, pair=("44444444-4444-4444-8444-444444444444", b"k" * 32)).connect()
    nt.addons.append(stranger)
    with pytest.raises(ConnectionClosed) as closed:
        stranger.plain_recv()
    assert closed.value.rcvd.code == 4413 and nt.bridge.pair_again is False and nt.bridge.pairing() != "pair_again"


def test_the_version_and_the_flags_apply_when_the_addon_has_proved_who_it_is(nt):
    first = pair_and_connect(nt, version="1.4.2")
    assert nt.passes.addon_version == "1.4.2" and nt.bridge.status()["version"] == "1.4.2" and nt.bridge.outdated is False
    assert wait_for(lambda: nt.portal.asks >= 1)                                                # the activation ask started once the session was installed
    first.close()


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
    back = reconnect(nt, desk.addon.pair)                                                      # it comes back and says nothing yet
    assert wait_for(lambda: nt.bridge.connected())
    assert back.got("snapshot")                                                                 # Hokma asked for the whole state
    assert read_pnl(nt, desk.local) is None and nt.bridge.status()["snapshot_complete"] is False
    measure, evals = live.evaluations(nt.db, desk.local, desk.r.desk_id)
    assert not measure.measured and [e.status for e in evals] == ["unmeasured"]
    back.send("accounts", accounts_msg(NAME))                                                   # the list of accounts is not the snapshot of the account
    assert wait_for(lambda: nt.bridge.cache.account_names() == [NAME])
    assert read_pnl(nt, desk.local) is None
    with submit_broker(desk) as broker:
        with pytest.raises(ConnectorError) as refused:
            broker.place_order(desk.local, neutral("open"))                                     # no new exposure while the state of the account is unknown
        assert refused.value.code == external.UNAVAILABLE and "SiomTrading Futures" in refused.value.detail and not back.commands
        assert broker.place_order(desk.local, neutral("close", "sell"))["status"] in ("WORKING", "FILLED")        # closing goes through
        assert back.commands[-1]["t"] == "place"
        back.send("account_update", update())
        assert wait_for(lambda: nt.bridge.cache.reading(NAME) is not None)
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
    first = pair_and_connect(nt)
    second = reconnect(nt, first.pair)
    assert wait_for(lambda: first.close_code == 4000)
    second.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: nt.bridge.cache.account_names() == [NAME])
    assert not nt.bridge.cache.account_ready(NAME)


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


def machine_row(**kw):
    return {"table": lambda: b"", "image": lambda pid: r"C:\Program Files\NinjaTrader 8\bin64\NinjaTrader.exe", "sid": lambda pid: "S-1-5-21-1", "own_sid": lambda: "S-1-5-21-1", **kw}


def test_the_check_of_the_client_says_why_it_said_no_and_never_reveals_names_or_paths():
    import struct

    def table(port):
        return struct.pack("<I", 1) + struct.pack("<6I", 5, 0x0100007F, int.from_bytes(port.to_bytes(2, "big"), "little"), 0x0100007F,
                                                  int.from_bytes((8765).to_bytes(2, "big"), "little"), 4242)

    good = machine_row(table=lambda: table(51000))
    assert nt8_peer.check_client("127.0.0.1", 51000, 8765, **good) == "ok"
    assert nt8_peer.check_client("::1", 51000, 8765, **good) == "not_loopback"
    assert nt8_peer.check_client("127.0.0.1", 51001, 8765, **good) == "no_connection_row"
    assert nt8_peer.check_client("127.0.0.1", 51000, 8765, **{**good, "image": lambda pid: r"C:\x\python.exe"}) == "not_ninjatrader"
    assert nt8_peer.check_client("127.0.0.1", 51000, 8765, **{**good, "sid": lambda pid: "S-1-5-21-2"}) == "other_user"
    assert nt8_peer.check_client("127.0.0.1", 51000, 8765, **{**good, "own_sid": lambda: (_ for _ in ()).throw(OSError("x"))}) == "own_user_unreadable"

    def denied(pid):
        raise nt8_peer.PeerError("process_unreadable")

    assert nt8_peer.check_client("127.0.0.1", 51000, 8765, **{**good, "image": denied}) == "process_unreadable"

    def broken_table():
        raise nt8_peer.PeerError("table_unreadable")

    assert nt8_peer.check_client("127.0.0.1", 51000, 8765, **{**good, "table": broken_table}) == "table_unreadable"
    assert nt8_peer.check_client("127.0.0.1", 51000, 8765, **{**good, "image": lambda pid: (_ for _ in ()).throw(OSError("secret path"))}) == "process_unreadable"
    for code, text in nt8_peer.REASONS.items():
        assert nt8_peer.hint(code) == text and not re.search(r"[A-Za-z]:\\|S-1-5|\bpid\b", text), code
    assert nt8_peer.hint("nothing") is None and nt8_peer.hint(None) is None
    if not __import__("sys").platform.startswith("win"):
        assert nt8_peer.check_client("127.0.0.1", 51000, 8765) == "not_windows"


def test_the_machine_id_is_the_hash_of_the_two_strings_joined_with_nothing_between_them():
    guid, sid = "0f6c5f3a-1111-2222-3333-444455556666", "S-1-5-21-1004336348-1177238915-682003330-1001"
    assert nt8_pass.machine_id_from(guid, sid) == hashlib.sha256((guid + sid).encode("utf-8")).hexdigest()
    assert nt8_pass.machine_id_from(guid, sid) != nt8_pass.machine_id_from(guid.upper(), sid)          # the case of the MachineGuid is kept as the registry has it
    if not __import__("sys").platform.startswith("win"):
        with pytest.raises(nt8_pass.PortalError) as raised:
            nt8_pass.machine_id()
        assert raised.value.code == "machine_id_unavailable"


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
