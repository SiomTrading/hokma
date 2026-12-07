"""The NinjaTrader 8 bridge, the connector and the P&L reader against an AddOn simulated in Python (SPEC-038, wire contract v2).

A real server of the socket runs on a thread and a client that speaks nt8-addon/PROTOCOL.md connects to it, so the bytes of the handshake and of every
envelope are checked from the other side. The vectors of nt8-addon/vectors/nt8_vectors_v2.json (test keys) are checked against the code of Hokma."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db, make_desk  # noqa: F401  (fixtures)
from exec_support import NQ, proposal, ready  # noqa: F401  (fixtures)
from nt8_support import MID, NAME, NOW, VECTORS, Addon, Clock, Portal, Server, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_desk_rules import OWNER
from websockets.exceptions import ConnectionClosed

from account_links_support import link_principal
from hokma.broker import account_rules, external, nt8_bridge, nt8_pass, pnl, service
from hokma.broker.external import ConnectorError
from hokma.broker.ninjatrader import NinjaTraderBroker
from hokma.broker.nt8_bridge import Nt8Bridge, Rejected, check_envelope, derive, fingerprint, make_envelope, new_code, pair_secret, proof, sign
from hokma.broker.nt8_pass import PassService
from hokma.broker.pnl import BrokerPnl, PnlBoard, PnlReader
from hokma.exec import levels, live, prefilter, submit
from hokma.exec.guards import live_loss  # noqa: F401  (the guard is in the filter)

PAIR_CODE = "123456"
SECRET_PASSWORD = "secret-pw"


@pytest.fixture
def nt(desks_db, connections, keys, monkeypatch):
    """The bridge on a real socket, a signed in portal session, an empty board of P&L and a reader that reads the cache."""
    clock, portal = Clock(), Portal()
    passes = PassService(transport=portal, store=keys, machine=lambda: MID, clock=clock)
    passes.login("member@example.com", SECRET_PASSWORD)
    peers: list[tuple] = []
    bridge = Nt8Bridge(passes, desks_db, clock=clock, silence=30.0, tick=0.2, heartbeat=0.4, ack=1.5, hello=3.0, after_pair=0.5, pair_seconds=60.0,
                       peer=lambda host, port, server: peers.append((host, port, server)) or True)
    nt8_bridge.set_bridge(bridge)
    monkeypatch.setattr(pnl, "_board", PnlBoard())
    reader = PnlReader(desks_db, notify=lambda text: None)
    monkeypatch.setattr(pnl, "_reader", reader)
    addons: list[Addon] = []
    with Server(nt8_bridge.router) as server:
        yield SimpleNamespace(bridge=bridge, server=server, portal=portal, passes=passes, clock=clock, db=desks_db, reader=reader, keys=keys, addons=addons, peers=peers)
    for addon in addons:
        addon.close()
    nt8_bridge.set_bridge(None)


def pair_and_connect(nt, version: str = "1.0.0", rehello: bool = True) -> Addon:
    """A new AddOn that pairs (the owner starts it, confirms the fingerprint, the AddOn proves the code), authenticates and is ready. `rehello`: after the pair
    it says hello again on the same connection, as the AddOn of C# does."""
    code = nt.bridge.pair_start()["code"]
    addon = Addon(nt.server.url, version=version, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    assert nt.bridge.pair_state()["fingerprint"] == fingerprint(addon.pub())                 # the owner compares this with the NinjaTrader window
    assert nt.bridge.pair_decide(True)
    addon.pair_a5(code, rehello=rehello)
    addon.authenticate()
    assert wait_for(lambda: addon.got("ready"))
    return addon


def reconnect(nt, pair) -> Addon:
    addon = Addon(nt.server.url, pair=pair, now=nt.clock).connect()
    nt.addons.append(addon)
    addon.authenticate()
    assert wait_for(lambda: addon.got("ready"))
    return addon


def accounts_msg(*names: str) -> list[dict]:
    return [{"name": n, "connection": "Simulated data feed", "status": "connected", "currency": "USD"} for n in names]


def update(name: str = NAME, **fields) -> dict:
    return {"account": name, "net_liq": 100_000.0, "cash": 100_000.0, "realized_pl": 0.0, "unrealized_pl": 0.0, "buying_power": 400_000.0, "ts": int(NOW * 1000), **fields}


def nt_rows(db):
    with db.read() as u:
        brokers = [b for b in u.broker.list_brokers() if b.kind == "ninjatrader"]
        return [(a.id, a.name, a.status, u.broker.external_of(a.id).mask) for b in brokers for a in u.broker.list_accounts(b.id)]


def with_account(nt, addon: Addon, *, fields: dict | None = None) -> int:
    """The AddOn lists its account and the first reading; returns the local id of the account."""
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    addon.send("account_update", update(**(fields or {})))
    addon.send("positions", {"account": NAME, "items": []})                                  # the snapshot of an account is its reading AND its positions
    assert wait_for(lambda: nt.bridge.cache.account_ready(NAME))
    return nt_rows(nt.db)[0][0]


def read_pnl(nt, local_id: int) -> BrokerPnl | None:
    nt.reader.read_kind("ninjatrader")
    return pnl.latest_pnl(local_id)


# ---------------------------------------------------------------------------------------------------- the vectors of the contract


def test_the_machine_id_is_the_vector():
    v = VECTORS["machine_id"]
    assert nt8_pass.machine_id_from(v["machine_guid"], v["sid"]) == v["expected"]


def test_the_envelope_mac_is_the_vector_and_the_checks_of_the_receiver_are_the_contract():
    sample, key = VECTORS["envelope"]["sample"], bytes.fromhex(VECTORS["envelope"]["session_key_hex"])
    assert sign(key, sample["t"], sample["id"], sample["seq"], sample["ts"], sample["body"]) == sample["mac"]
    raw = json.dumps(sample)
    assert check_envelope(key, raw, 6, sample["ts"])["body"]["instrument"] == "ES 03-27"
    with pytest.raises(Rejected, match="replay"):
        check_envelope(key, raw, 7, sample["ts"])                                       # seq not above the last accepted
    with pytest.raises(Rejected, match="stale"):
        check_envelope(key, raw, 6, sample["ts"] + 31_000)                              # ts of 31 seconds ago
    check_envelope(key, raw, 6, sample["ts"] + 30_000)                                  # 30 seconds is inside
    with pytest.raises(Rejected, match="bad_mac"):
        check_envelope(key, json.dumps({**sample, "mac": "0" * 64}), 6, sample["ts"])
    with pytest.raises(Rejected, match="bad_mac"):
        check_envelope(key, json.dumps({**sample, "body": sample["body"].replace("buy", "sell")}), 6, sample["ts"])
    with pytest.raises(Rejected, match="malformed"):
        check_envelope(key, "not json", 6, sample["ts"])
    with pytest.raises(Rejected, match="malformed"):
        check_envelope(key, json.dumps({**sample, "seq": "7"}), 6, sample["ts"])             # a seq that is text is not a number


def test_a_non_ascii_mac_is_a_rejection_not_a_crash():
    sample, key = VECTORS["envelope"]["sample"], bytes.fromhex(VECTORS["envelope"]["session_key_hex"])
    with pytest.raises(Rejected, match="bad_mac"):
        check_envelope(key, json.dumps({**sample, "mac": "\u00e9" * 64}), 6, sample["ts"])


def test_what_hokma_signs_verifies_with_the_independent_computation_of_the_addon():
    key = bytes.fromhex(VECTORS["envelope"]["session_key_hex"])
    env = json.loads(make_envelope(key, "place", {"cmd_id": "x"}, 3, 1_800_000_000_000))
    assert env["mac"] == nt8_bridge.proof(key, env["t"], env["id"], "3", "1800000000000", env["body"])


def test_the_pairing_math_is_the_vector():
    import base64

    p = VECTORS["pairing"]
    addon_key = ec.derive_private_key(int(p["addon_private_d_hex"], 16), ec.SECP256R1())
    hokma_key = ec.derive_private_key(int(p["hokma_private_d_hex"], 16), ec.SECP256R1())
    pub_a, pub_h = base64.b64decode(p["addon_pub_b64"]), base64.b64decode(p["hokma_pub_b64"])
    shared = nt8_bridge.shared_secret(hokma_key, pub_a)
    assert shared.hex() == p["shared_secret_sha256_hex"] == nt8_bridge.shared_secret(addon_key, pub_h).hex()
    assert fingerprint(pub_a) == p["addon_fingerprint"]
    assert nt8_bridge.PAIR_CODE_ALPHABET == p["code_alphabet"] and nt8_bridge.PAIR_ITERATIONS == p["pbkdf2_iterations"]
    secret = pair_secret(shared, p["code"], p["nonce_a"], pub_a, pub_h)
    assert secret.hex() == p["pair_secret_k_hex"]
    assert proof(secret, "hokma-pair-a", pub_a.hex(), pub_h.hex(), p["nonce_a"]) == p["confirm_a"]
    assert proof(secret, "hokma-pair-h", pub_a.hex(), pub_h.hex(), p["nonce_a"]) == p["confirm_h"]
    pair_key = derive(secret, "hokma-pair-key", MID, p["pair_id"])
    assert pair_key.hex() == p["pair_key_hex"]
    assert proof(pair_key, "hokma-auth-h", MID, p["nonce_a"], p["nonce_h"]) == p["proof_h"]
    assert proof(pair_key, "hokma-auth-a", MID, p["nonce_a"], p["nonce_h"]) == p["proof_a"]
    assert derive(pair_key, "hokma-session", p["nonce_a"], p["nonce_h"]).hex() == p["session_key_hex"]


def test_the_values_written_by_the_csharp_tests_are_recomputed_here_from_the_two_scalars_and_the_code():
    import base64

    path = Path(__file__).resolve().parents[2] / "nt8-addon" / "vectors" / "pairing_from_csharp.json"
    if not path.exists():
        pytest.skip("the C# tests have not written their values")
    c = json.loads(path.read_text(encoding="utf-8"))
    addon_key = ec.derive_private_key(int(c["addon_private_d_hex"], 16), ec.SECP256R1())
    hokma_key = ec.derive_private_key(int(c["hokma_private_d_hex"], 16), ec.SECP256R1())
    pub_a, pub_h = base64.b64decode(c["addon_pub_b64"]), base64.b64decode(c["hokma_pub_b64"])
    shared = nt8_bridge.shared_secret(hokma_key, pub_a)
    assert shared == nt8_bridge.shared_secret(addon_key, pub_h)
    secret = pair_secret(shared, c["code"], c["nonce_a"], pub_a, pub_h)
    for field, value in (("confirm_a", proof(secret, "hokma-pair-a", pub_a.hex(), pub_h.hex(), c["nonce_a"])),
                         ("confirm_h", proof(secret, "hokma-pair-h", pub_a.hex(), pub_h.hex(), c["nonce_a"]))):
        if field in c:
            assert c[field] == value, field
    if "pair_key_hex" in c:
        assert derive(secret, "hokma-pair-key", c["mid"], c["pair_id"]).hex() == c["pair_key_hex"]


def test_a_code_is_eight_characters_of_the_alphabet_without_look_alikes_and_never_repeats_by_chance():
    codes = {new_code() for _ in range(200)}
    assert len(codes) == 200 and all(len(c) == 8 and set(c) <= set(nt8_bridge.PAIR_CODE_ALPHABET) for c in codes)
    assert not set("0O1ILl") & set(nt8_bridge.PAIR_CODE_ALPHABET)


def test_the_activation_claims_are_read_and_the_versions_are_refused_as_the_contract_says():
    good = nt8_pass.activation_of(VECTORS["activation"]["valid"])
    assert good is not None and good.exp - good.iat == 7 * 24 * 3600 and good.min_addon_version == "1.0.0"
    assert not good.refuses("1.0.0") and not good.refuses("2.3.4") and good.refuses("0.9.9") and good.refuses("garbage")
    assert nt8_pass.activation_of(VECTORS["activation"]["min_version_2"]).refuses("1.9.9")
    assert nt8_pass.activation_of(VECTORS["activation"]["blocked_1_0_0"]).refuses("1.0.0")
    assert not nt8_pass.activation_of(VECTORS["activation"]["blocked_1_0_0"]).refuses("1.0.1")
    assert nt8_pass.activation_of("not a jwt") is None


# ---------------------------------------------------------------------------------------------------- the handshake


def test_an_unpaired_addon_pairs_with_the_code_authenticates_and_gets_the_activation(nt):
    addon = pair_and_connect(nt)
    assert nt.passes.pair_get(MID) is not None and nt.passes.pair_get(MID)[0] == addon.pair[0]
    assert nt.passes.pair_get(MID)[1] == addon.pair[1]                                     # the same secret on both sides
    assert nt.bridge.pair_state()["state"] == "idle" and nt.bridge.pair_state()["result"] == "ok" and nt.bridge.pair_state()["code"] is None
    assert wait_for(lambda: addon.got("activation") and addon.got("snapshot"))
    assert addon.got("activation")[0]["body"] == {"token": VECTORS["activation"]["valid"]}
    assert wait_for(lambda: nt.bridge.status()["connected"])
    status = nt.bridge.status()
    assert status["version"] == "1.0.0" and status["pairing"] == "paired" and status["blocked"] is None
    assert nt.bridge.connected() and nt.passes.membership() == "active"
    assert [m["t"] for m in addon.inbox][0] == "ready" and addon.got("ready")[0]["body"]["session_id"]
    assert nt.peers and nt.peers[0][0] == "127.0.0.1" and nt.peers[0][2] == nt.server.port   # the client of the exact connection was checked


def test_an_addon_that_waits_for_auth_after_the_pair_without_saying_hello_again_is_authenticated_too(nt):
    addon = pair_and_connect(nt, rehello=False)
    assert wait_for(lambda: addon.got("snapshot") and nt.bridge.connected())
    assert nt.passes.pair_get(MID)[0] == addon.pair[0]


def test_the_wrong_code_is_spent_with_one_attempt_the_addon_is_told_and_nothing_is_kept(nt):
    code = nt.bridge.pair_start()["code"]
    addon = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    assert nt.bridge.pair_decide(True)
    reply = addon.pair_a5("AAAAAAAA" if code != "AAAAAAAA" else "BBBBBBBB")
    assert reply["t"] == "pair_fail" and reply["body"] == {"code": "bad_code"}
    with pytest.raises(ConnectionClosed):
        addon.plain_recv()
    assert nt.passes.pair_get(MID) is None
    state = nt.bridge.pair_state()
    assert state["state"] == "idle" and state["result"] == "bad_code" and state["code"] is None
    second = Addon(nt.server.url, now=nt.clock).connect()                                  # the right code is dead too: the owner must ask for a new one
    nt.addons.append(second)
    with pytest.raises(ConnectionClosed) as closed:
        second.plain_recv()
    assert closed.value.rcvd.code == 4414


def test_hokma_sends_nothing_verifiable_before_the_owner_confirms_and_the_owner_can_reject(nt):
    nt.bridge.pair_start()
    addon = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    with pytest.raises(TimeoutError):
        addon.plain_recv(timeout=0.5)                                                      # no pair_offer, no data derived from the code
    assert nt.bridge.pair_decide(False)
    with pytest.raises(ConnectionClosed) as closed:
        addon.plain_recv()
    assert closed.value.rcvd.code == 4400
    assert nt.bridge.pair_state()["result"] == "rejected" and nt.bridge.pair_state()["state"] == "idle"
    assert not nt.bridge.pair_decide(True)                                                 # nobody is waiting any more


def test_a_hello_with_no_pairing_started_and_a_second_hello_while_one_waits_are_closed(nt):
    lone = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(lone)
    with pytest.raises(ConnectionClosed) as closed:
        lone.plain_recv()
    assert closed.value.rcvd.code == 4414 and nt.bridge.pair_state()["state"] == "idle"
    nt.bridge.pair_start()
    first = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(first)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    second = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(second)
    assert second.plain_recv()["t"] == "pair_busy"
    with pytest.raises(ConnectionClosed) as closed:
        second.plain_recv()
    assert closed.value.rcvd.code == 4415
    assert nt.bridge.pair_state()["state"] == "confirm" and nt.bridge.pair_state()["fingerprint"] == fingerprint(first.pub())      # the first one is untouched


def test_a_client_that_is_not_ninjatrader_of_this_user_is_refused_before_any_prompt(nt):
    nt.bridge._peer = lambda host, port, server: False
    nt.bridge.pair_start()
    stranger = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(stranger)
    with pytest.raises(ConnectionClosed) as closed:
        stranger.plain_recv()
    assert closed.value.rcvd.code == 4416
    state = nt.bridge.pair_state()
    assert state["state"] == "waiting_addon" and state["fingerprint"] is None and state["result"] == "peer_refused"        # the real AddOn can still come


def test_the_code_dies_after_five_minutes_and_the_owner_can_cancel(nt):
    nt.bridge.pair_seconds = 0.4
    nt.bridge.pair_start()
    assert nt.bridge.pair_state()["state"] == "waiting_addon" and nt.bridge.pair_state()["expires_in"] in (0, 1)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "idle", 3)
    assert nt.bridge.pair_state()["result"] == "expired"
    nt.bridge.pair_seconds = 60.0
    nt.bridge.pair_start()
    nt.bridge.pair_cancel()
    assert nt.bridge.pair_state()["state"] == "idle" and nt.bridge.pair_state()["result"] == "cancelled"
    assert nt.bridge.pair_state()["code"] is None


def test_a_new_code_cancels_the_request_that_waited_on_the_old_one(nt):
    nt.bridge.pair_start()
    addon = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: nt.bridge.pair_state()["state"] == "confirm")
    nt.bridge.pair_start()
    with pytest.raises(ConnectionClosed):
        addon.plain_recv()
    assert nt.bridge.pair_state()["state"] == "waiting_addon"


def test_a_paired_addon_reconnects_with_no_code_and_a_new_session_replaces_the_old_one(nt):
    first = pair_and_connect(nt)
    second = reconnect(nt, first.pair)
    assert wait_for(lambda: first.close_code == 4000)                                      # replaced
    assert nt.bridge.connected() and wait_for(lambda: second.got("snapshot"))
    assert first.session_key != second.session_key                                          # a new session, a new key


def test_an_addon_paired_with_another_hokma_is_closed_with_pair_again(nt):
    pair_and_connect(nt).close()
    stranger = Addon(nt.server.url, pair=("44444444-4444-4444-8444-444444444444", b"k" * 32)).connect()
    nt.addons.append(stranger)
    with pytest.raises(ConnectionClosed) as closed:
        stranger.plain_recv()
    assert closed.value.rcvd.code == 4413 and nt.bridge.pairing() == "pair_again"


def test_a_machine_that_is_not_this_one_and_a_wrong_proof_never_get_ready(nt):
    other = Addon(nt.server.url, mid="f" * 64).connect()
    nt.addons.append(other)
    with pytest.raises(ConnectionClosed) as closed:
        other.plain_recv()
    assert closed.value.rcvd.code == 4403
    pair_and_connect(nt).close()
    pair = nt.passes.pair_get(MID)
    liar = Addon(nt.server.url, pair=(pair[0], b"x" * 32)).connect()                       # knows the pair id but not the key
    nt.addons.append(liar)
    auth = liar.plain_recv()
    assert auth["t"] == "auth"
    liar.plain_send("auth_ok", {"proof": "0" * 64, "session_id": "s", "license": "licensed"})
    with pytest.raises(ConnectionClosed) as closed:
        liar.plain_recv()
    assert closed.value.rcvd.code == 4400 and not nt.bridge.connected()


def test_an_addon_older_than_the_activation_allows_is_closed_and_the_card_can_say_so(nt):
    pair_and_connect(nt).close()
    assert wait_for(lambda: not nt.bridge.connected())
    nt.passes.addon_version = "1.0.0"
    nt.portal.activation = VECTORS["activation"]["min_version_2"]
    nt.passes.ensure_activation(force=True)
    assert nt.bridge.status()["outdated"] is False
    old = Addon(nt.server.url, pair=nt.passes.pair_get(MID), version="1.9.0").connect()
    nt.addons.append(old)
    old.authenticate()                                                                      # the version counts only once the AddOn proved who it is
    assert wait_for(lambda: old.close_code == 4412)
    assert nt.bridge.status()["outdated"] is True and not nt.bridge.connected()
    assert nt.passes.addon_version == "1.0.0"                                               # and the version of an AddOn that was refused is not the one of the portal ask


def test_the_portal_switching_the_addon_off_makes_hokma_send_revoke(nt):
    nt.portal.mode = "version_blocked"
    nt.clock.now += 2 * 24 * 3600                                                            # the saved activation is two days old: due
    addon = pair_and_connect(nt)
    assert wait_for(lambda: addon.got("revoke"))
    assert addon.got("revoke")[0]["body"] == {"reason": "version_blocked"}
    assert nt.passes.current_activation() is None and nt.passes.blocked() == "version_blocked"
    assert nt.bridge.status()["blocked"] == "version_blocked"


def test_the_activation_is_asked_once_a_day_and_the_one_in_force_serves_when_the_portal_is_down(nt):
    asks = nt.portal.asks                                                                    # the sign in already asked once
    nt.passes.ensure_activation()
    nt.passes.ensure_activation()
    assert nt.portal.asks == asks                                                            # less than a day old: no new ask
    nt.clock.now += 25 * 3600
    assert nt.passes.activation_due()
    nt.portal.mode = "down"
    assert nt.passes.ensure_activation().token == VECTORS["activation"]["valid"]            # the portal is down: the one in force keeps serving
    nt.portal.mode = "ok"
    nt.passes.ensure_activation()
    assert nt.portal.asks == asks                                                            # it failed a moment ago: no new try for five minutes
    nt.clock.now += 301
    nt.passes.ensure_activation()
    assert nt.portal.asks == asks + 1


def test_an_addon_reconnecting_in_a_loop_without_an_activation_does_not_multiply_the_posts_to_the_portal(nt):
    pair = pair_and_connect(nt)
    pair.close()
    assert wait_for(lambda: not nt.bridge.connected())
    saved = nt.passes.pair_get(MID)
    nt.passes._forget(nt8_pass.ACTIVATION_ENTRY)                              # a session and no activation in force
    assert nt.passes.current_activation() is None
    nt.portal.mode = "no_membership"

    def posts() -> int:
        return len([c for c in nt.portal.calls if c[1] == "/api/hokma/nt8/activation"])

    before = posts()
    for turn in range(6):                                                                    # the AddOn drops and comes back, again and again
        addon = reconnect(nt, saved)
        assert wait_for(lambda: nt.bridge.connected())
        if turn == 0:
            assert wait_for(lambda: posts() - before == 1)                                   # the ask after auth_ok runs in the background
        addon.close()
        assert wait_for(lambda: not nt.bridge.connected())
    assert posts() - before == 1                                                             # the first reconnect asked; the other five did not
    assert nt.passes.next_attempt_at() is not None and nt.passes.membership() == "no_membership"
    nt.clock.now = nt.passes.next_attempt_at() + 1
    addon = reconnect(nt, saved)
    assert wait_for(lambda: posts() - before == 2)                                           # when the wait is over, one more


# ---------------------------------------------------------------------------------------------------- the anti-replay rules


def test_a_repeated_seq_an_old_ts_and_a_wrong_mac_are_rejected_and_three_in_a_row_close_the_session(nt):
    addon = pair_and_connect(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    good = addon.envelope("account_update", update(net_liq=111.0))
    addon.send_raw(good)
    assert wait_for(lambda: (nt.bridge.cache.reading(NAME) or {}).get("net_liq") == 111.0)
    addon.send_raw(good)                                                                     # the same seq again
    addon.send_raw(addon.envelope("account_update", update(net_liq=222.0), ts=int(NOW * 1000) - 31_000))            # 31 seconds old
    addon.send("account_update", update(net_liq=333.0))                                      # a good one: the count of rejections starts again
    assert wait_for(lambda: (nt.bridge.cache.reading(NAME) or {}).get("net_liq") == 333.0)
    assert nt.bridge.connected()
    tampered = json.loads(addon.envelope("account_update", update(net_liq=444.0)))
    tampered["mac"] = "0" * 64
    addon.send_raw(json.dumps(tampered))
    addon.send_raw(addon.envelope("account_update", update(net_liq=555.0), ts=int(NOW * 1000) - 40_000))
    addon.send_raw(good)
    assert wait_for(lambda: addon.close_code == 4409)                                        # three in a row
    assert (nt.bridge.cache.reading(NAME) or {}).get("net_liq") == 333.0                      # none of the rejected ones changed anything
    assert wait_for(lambda: not nt.bridge.connected())


def test_hokma_sends_a_heartbeat_and_fifteen_seconds_of_silence_is_disconnected(nt):
    nt.bridge.silence = 1.0
    addon = pair_and_connect(nt)
    assert wait_for(lambda: len(addon.got("heartbeat")) >= 2, 5)
    assert nt.bridge.connected()
    addon.silent = True
    assert wait_for(lambda: not nt.bridge.connected(), 5)
    assert wait_for(lambda: addon.close_code == 4408, 5)


# ---------------------------------------------------------------------------------------------------- the accounts


def test_the_accounts_are_created_once_and_a_reconnection_does_not_duplicate_them(nt):
    addon = pair_and_connect(nt)
    addon.send("accounts", accounts_msg(NAME, "Live7788"))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 2)
    first = {row[1]: row for row in nt_rows(nt.db)}
    addon.close()
    assert wait_for(lambda: not nt.bridge.connected())
    again = reconnect(nt, addon.pair)
    again.send("accounts", accounts_msg(NAME, "Live7788"))
    assert wait_for(lambda: nt.bridge.cache.account_names() == [NAME, "Live7788"])
    rows = nt_rows(nt.db)
    assert sorted(r[0] for r in rows) == sorted(r[0] for r in first.values()) and len(rows) == 2
    assert sorted(r[3] for r in rows) == ["••••7788", "••••m101"]                              # the mask is the last four characters
    assert all(NAME not in row[1] and "Live7788" not in row[1] for row in rows)             # the full name is nowhere in Hokma
    again.send("accounts", accounts_msg(NAME))                                               # the list changes: the other one is archived, not deleted

    def statuses():
        with nt.db.read() as u:
            return sorted(r["status"] for r in u.session.query("SELECT status FROM broker_accounts WHERE name LIKE :n", {"n": "SiomTrading Futures%"}))

    assert wait_for(lambda: statuses() == ["active", "archived"])


# ---------------------------------------------------------------------------------------------------- the P&L


def test_an_account_update_gives_the_pnl_of_the_broker_with_the_subtraction_of_five(nt):
    addon = pair_and_connect(nt)
    local = with_account(nt, addon, fields={"net_liq": 99_300.0, "realized_pl": -500.0, "unrealized_pl": -200.0})
    addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": -200.0},
                                                         {"instrument": "AAPL", "qty_signed": -5, "avg_price": 190.5}]})
    assert wait_for(lambda: len(nt.bridge.cache.positions(NAME)) == 2)
    found = read_pnl(nt, local)
    assert isinstance(found, BrokerPnl) and found.source == "ninjatrader" and found.usable
    assert (found.equity_now, found.equity_start, found.day_pnl) == (99_300.0, 100_000.0, -700.0)         # start = 99300 + 500 + 200
    nq, aapl = found.positions
    assert (nq.symbol, nq.qty, nq.open_pl, nq.day_pl) == ("NQ 12-26", 1.0, -200.0, None)
    assert (aapl.qty, aapl.open_pl) == (-5.0, None)                                          # a field the AddOn leaves out is None, never 0
    assert nt.reader.board.view(local, "ninjatrader")["state"] == "ok"


@pytest.mark.parametrize("missing", ["net_liq", "realized_pl", "unrealized_pl"])
def test_a_field_the_addon_leaves_out_is_none_never_zero(nt, missing):
    addon = pair_and_connect(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    body = update(net_liq=50_000.0, realized_pl=-10.0, unrealized_pl=-20.0)
    del body[missing]
    addon.send("account_update", body)
    assert wait_for(lambda: nt.bridge.cache.reading(NAME) is not None)
    assert nt.bridge.cache.reading(NAME)[missing] is None                                    # kept as None in the cache, not as 0
    found = pnl.ninjatrader_pnl(nt_rows(nt.db)[0][0], nt.bridge.cache.reading(NAME), [], "2026-12-06T00:00:00Z")
    assert found.equity_now == (None if missing == "net_liq" else 50_000.0)
    assert found.equity_start is None and found.day_pnl is None                              # with any of the three missing the day P&L is unknown
    assert not found.usable


def test_an_account_update_makes_the_reader_read_at_once(nt):
    addon = pair_and_connect(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    before = nt.reader.reads["ninjatrader"]
    addon.send("account_update", update(net_liq=100_500.0, realized_pl=200.0, unrealized_pl=300.0))
    addon.send("positions", {"account": NAME, "items": []})
    assert wait_for(lambda: nt.reader.reads["ninjatrader"] > before)
    local = nt_rows(nt.db)[0][0]
    assert wait_for(lambda: pnl.latest_pnl(local) is not None)                                # the reading counts once the positions of the snapshot are in too
    assert pnl.latest_pnl(local).equity_start == 100_000.0 and pnl.latest_pnl(local).day_pnl == 500.0


def test_when_the_addon_goes_away_the_accounts_have_no_data_from_the_broker_at_once(nt):
    addon = pair_and_connect(nt)
    local = with_account(nt, addon)
    assert read_pnl(nt, local) is not None
    addon.close()
    assert wait_for(lambda: pnl.latest_pnl(local) is None, 5)
    assert nt.reader.board.view(local, "ninjatrader")["state"] == "no_data"
    assert read_pnl(nt, local) is None                                                       # and reading again gives nothing while it is away


# ---------------------------------------------------------------------------------------------------- the orders and the freeze


@pytest.fixture
def desk(nt, ready):
    """A desk whose only account is the NinjaTrader account of an AddOn that is connected, with its orders switched on."""
    addon = pair_and_connect(nt)
    local = with_account(nt, addon, fields={"net_liq": 100_000.0, "realized_pl": 0.0, "unrealized_pl": 0.0})
    made = make_desk(nt.db, name="NT desk", capital=1_000_000)
    desk_id = made["id"] if isinstance(made, dict) else made.id
    with nt.db.write() as u:
        link_principal(u, desk_id, local)
        u.session.insert_row("desk_profile", {"desk_id": desk_id, "line": "DT"})
        broker_id = u.broker.get_account(local).broker_id
    service.set_orders_enabled(broker_id, True, db=nt.db)
    levels.set_level(desk_id, 2, who=ready.owner, db=nt.db)                                  # level 2: the owner confirms what the desk proposes; the owner's own orders go out
    r = SimpleNamespace(desk_id=desk_id, board=ready.board, account_id=local, db=nt.db, owner=ready.owner)
    return SimpleNamespace(nt=nt, addon=addon, r=r, local=local)


def test_an_order_from_submit_reaches_the_addon_as_place_and_comes_back_acknowledged(desk):
    result = submit.submit(proposal(desk.r, side="buy", qty="2", origin="chat"), who=desk.r.owner, db=desk.nt.db)
    assert result.status == "sent", (result.status, result.code, result.why)
    assert wait_for(lambda: desk.addon.commands)
    (command,) = desk.addon.commands
    assert command["t"] == "place" and command["account"] == NAME and command["instrument"] == "NQ 12-26"
    assert (command["side"], command["type"], command["qty"], command["tif"]) == ("buy", "market", 2, "day")
    assert command["stop_loss"] == 20995.0 and command["client_tag"].startswith("hk-") and command["cmd_id"]
    with desk.nt.db.read() as u:
        sent = [row for row in u.session.query("SELECT broker_order_id FROM broker_orders WHERE account_id = :a", {"a": desk.local})]
    assert sent and sent[-1]["broker_order_id"] == "ord1"                                    # the ack carried the order id of NinjaTrader
    with submit.open_broker(desk.nt.db, desk.r.desk_id, desk.local) as live_broker:
        orders = live_broker[0].orders(desk.local)
    assert [(o.order_id, o.status, o.contract_id) for o in orders] == [("ord1", "WORKING", NQ)]


def test_an_order_the_addon_rejects_is_a_refusal_with_its_code_and_no_answer_is_unavailable(desk):
    desk.addon.reply = lambda t, body: desk.addon.send("reject", {"cmd_id": body["cmd_id"], "code": "license_expired", "detail": "blocked"})      # type: ignore[method-assign]
    order = {"fingerprint": "f" * 16, "type": "market", "tif": "day", "limit_price": None, "stop_price": None, "stop_loss": None, "take_profit": None,
             "reduce_only": False, "legs": [{"contract_id": NQ, "symbol": "x", "side": "buy", "effect": "open", "qty": "1", "multiplier": "20", "tick_size": "0.25",
                                             "asset_type": "future"}]}
    with submit.open_broker(desk.nt.db, desk.r.desk_id, desk.local) as live_broker:
        broker = live_broker[0]
        refusal = broker.place_order(desk.local, order)
        assert refusal["status"] == "REJECTED" and refusal["reason"] == "license_expired"
        desk.addon.mute = True
        desk.nt.bridge.ack = 0.5
        with pytest.raises(ConnectorError) as raised:
            broker.place_order(desk.local, order)
        assert raised.value.code == external.UNAVAILABLE and NAME not in raised.value.detail


def test_cancel_and_the_unavailable_addon(desk):
    with submit.open_broker(desk.nt.db, desk.r.desk_id, desk.local) as live_broker:
        broker = live_broker[0]
        assert broker.cancel_order(desk.local, "ord9") == {"order_id": "ord9", "status": "CANCELED"}
        assert desk.addon.commands[-1]["t"] == "cancel" and desk.addon.commands[-1]["order_id"] == "ord9" and desk.addon.commands[-1]["account"] == NAME
        desk.addon.close()
        assert wait_for(lambda: not desk.nt.bridge.connected())
        for call in (lambda: broker.cancel_order(desk.local, "ord9"), lambda: broker.positions(desk.local), lambda: broker.orders(desk.local),
                     lambda: broker.place_order(desk.local, {})):
            with pytest.raises(ConnectorError) as raised:
                call()
            assert raised.value.code == external.UNAVAILABLE and raised.value.detail == "SiomTrading Futures is not connected"
        assert broker.balance(desk.local).equity is None


def test_a_loss_restriction_is_accepted_for_ninjatrader_blocks_an_opening_at_the_cap_and_lets_the_close_through(desk):
    account_rules.set_rule(desk.r.desk_id, desk.local, "daily_loss", 500, OWNER, mode="restriction", on_trip="block_entries", db=desk.nt.db)    # A12: it is accepted now
    addon = desk.addon
    addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": -100.0}]})
    addon.send("account_update", update(net_liq=99_800.0, realized_pl=-100.0, unrealized_pl=-100.0))                  # -200 today, under the cap of 500
    assert wait_for(lambda: (desk.nt.bridge.cache.reading(NAME) or {}).get("net_liq") == 99_800.0 and desk.nt.bridge.cache.positions(NAME))
    read_pnl(desk.nt, desk.local)

    def check(**kw):
        return prefilter.run(desk.r.desk_id, proposal(desk.r, **kw), db=desk.nt.db, skip=("monitor",))

    def code(result):
        return None if result.blocked_by is None else (result.blocked_by.guard, result.blocked_by.code)

    assert code(check(side="buy", qty="1")) != ("live_loss", "day_loss_reached")
    addon.send("account_update", update(net_liq=99_300.0, realized_pl=-500.0, unrealized_pl=-200.0))                  # -700 today: over the cap
    assert wait_for(lambda: (desk.nt.bridge.cache.reading(NAME) or {}).get("net_liq") == 99_300.0)
    assert read_pnl(desk.nt, desk.local).day_pnl == -700.0
    assert code(check(side="buy", qty="1")) == ("live_loss", "day_loss_reached")                                   # the opening is blocked
    closing = check(side="sell", qty="1", effect="close", stop_loss=None)
    assert code(closing) != ("live_loss", "day_loss_reached") and (closing.blocked_by is None or closing.blocked_by.guard != "live_loss")   # the close passes this guard


def test_with_no_data_from_the_broker_the_loss_rule_fails_closed_as_broker_data_missing(desk):
    account_rules.set_rule(desk.r.desk_id, desk.local, "daily_loss", 500, OWNER, mode="restriction", on_trip="block_entries", db=desk.nt.db)
    assert read_pnl(desk.nt, desk.local) is not None
    assert pnl.board().lose(desk.local, pnl.iso_now())                                       # what the bridge does the moment the AddOn is gone
    result = prefilter.run(desk.r.desk_id, proposal(desk.r, side="buy", qty="1"), db=desk.nt.db, skip=("monitor",))
    assert result.blocked_by is not None and (result.blocked_by.guard, result.blocked_by.code) == ("live_loss", "broker_data_missing")


def test_with_the_addon_gone_the_measure_is_unknown_and_the_guard_blocks_while_the_order_cannot_even_be_read(desk):
    account_rules.set_rule(desk.r.desk_id, desk.local, "daily_loss", 500, OWNER, mode="restriction", on_trip="block_entries", db=desk.nt.db)
    assert read_pnl(desk.nt, desk.local) is not None
    desk.addon.close()
    assert wait_for(lambda: pnl.latest_pnl(desk.local) is None, 5)
    measure, evals = live.evaluations(desk.nt.db, desk.local, desk.r.desk_id)
    assert not measure.measured and measure.reason == live.NO_DATA and [e.status for e in evals] == ["unmeasured"]
    blocked = live_loss.LiveLossGuard().check(SimpleNamespace(state={"live:evals": tuple(evals)}))
    assert blocked.code == "broker_data_missing"
    with pytest.raises(ConnectorError) as raised:                                            # and an order is not sent: the broker says it is not connected
        prefilter.run(desk.r.desk_id, proposal(desk.r, side="buy", qty="1"), db=desk.nt.db, skip=("monitor",))
    assert raised.value.code == external.UNAVAILABLE


# ---------------------------------------------------------------------------------------------------- what is shown and logged


def test_no_log_error_or_answer_has_the_full_account_name_the_activation_the_pair_or_the_session_key(nt, caplog):
    caplog.set_level(logging.DEBUG)
    addon = pair_and_connect(nt)
    local = with_account(nt, addon)
    addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": 5.0}]})
    addon.send("order", {"account": NAME, "order_id": "o1", "instrument": "NQ 12-26", "side": "buy", "type": "market", "qty": 1, "filled": 1, "avg_price": 21000.0, "state": "filled"})
    addon.send("execution", {"account": NAME, "exec_id": "e1", "order_id": "o1", "instrument": "NQ 12-26", "side": "buy", "qty": 1, "price": 21000.0, "time": 1})
    assert wait_for(lambda: nt.bridge.cache.order(NAME, "o1") is not None and nt.bridge.cache.executions(NAME, "o1"))
    read_pnl(nt, local)
    addon.send_raw(addon.envelope("account_update", update(), ts=0))                          # one rejected message
    with nt.db.read() as u:
        row = u.broker.get_account(local)
        kind_row = next(b for b in u.broker.list_brokers() if b.kind == "ninjatrader")
        connector = NinjaTraderBroker(u.broker, kind_row)
        shown = [repr(connector.positions(local)), repr(connector.orders(local, status="all")), repr(connector.balance(local)),
                 json.dumps(nt.bridge.status()), json.dumps(pnl.latest_pnl(local).as_dict()), json.dumps(pnl.views(nt.db), default=str), row.name]
        addon.close()
        assert wait_for(lambda: not nt.bridge.connected())
        with pytest.raises(ConnectorError) as raised:
            connector.positions(local)
        shown.append(str(raised.value.detail))
    session_key_hex = addon.session_key.hex()
    secrets = [NAME, VECTORS["activation"]["valid"], addon.pair[1].hex(), session_key_hex, SECRET_PASSWORD, "member@example.com", "access-", "refresh-"]
    text = "\n".join(r.getMessage() for r in caplog.records) + "\n" + "\n".join(shown)
    for secret in secrets:
        assert secret not in text, secret
    assert "m101" in text                                                                    # the mask is what is shown


# ---------------------------------------------------------------------------------------------------- symbols


@pytest.mark.parametrize("canonical,nt_name", [("FUT:ES:2027-03", "ES 03-27"), ("FUT:NQ:2026-12", "NQ 12-26"), ("FUT:MES:2027-09", "MES 09-27"), ("FUT:6E:2027-06", "6E 06-27"),
                                                ("EQ:AAPL", "AAPL"), ("ETF:SPY", "SPY")])
def test_symbols_go_to_ninjatrader_and_back_exactly(canonical, nt_name):
    from hokma.contracts import symbols

    assert symbols.to_provider(canonical, "ninjatrader") == nt_name
    back = symbols.from_provider("ninjatrader", nt_name)
    if canonical.startswith("FUT:"):
        assert back == canonical                                                             # a future goes back to the very same id
    else:
        assert back in (canonical, "EQ:" + nt_name)                                          # shares and ETFs are the symbol; an ETF reads back as the symbol


@pytest.mark.parametrize("bad", ["ES 13-27", "ES 00-27", "ES 3-27", "ES 03-2027", "es  03-27"])
def test_a_future_name_that_is_not_the_month_year_form_is_not_a_future(bad):
    from hokma.contracts import symbols
    from hokma.contracts.identity import NoContract

    try:
        out = symbols.from_provider("ninjatrader", bad)
    except NoContract:
        return
    assert not out.startswith("FUT:")


def test_options_and_crypto_are_not_carried_by_ninjatrader():
    from hokma.contracts import symbols
    from hokma.contracts.identity import NoContract

    for cid in ("OPT:SPY:2026-12-18:C:600", "CRY:BTC-USD"):
        with pytest.raises(NoContract):
            symbols.to_provider(cid, "ninjatrader")


# ---------------------------------------------------------------------------------------------------- the door, the daily activation and the app


def test_a_connection_with_a_host_that_is_not_local_is_closed_at_the_door(nt):
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect

    with pytest.raises(InvalidStatus):                                                       # refused before the socket opens: nothing is read from this client
        with connect(nt.server.url, additional_headers={"Host": "evil.example.com"}, open_timeout=5):
            pass
    assert not nt.bridge.connected() and nt.bridge.pairing() == "unpaired"


def test_the_app_mounts_the_socket_of_the_addon_and_the_card_routes():
    from hokma.core.app import create_app

    paths = {getattr(route, "path", "") for route in create_app().routes}
    assert "/api/nt8/ws" in paths and "/api/nt8/status" in paths


def test_a_new_activation_is_given_to_the_addon_when_the_one_in_force_is_a_day_old(nt):
    nt.bridge.check = 0.2
    addon = pair_and_connect(nt)
    assert wait_for(lambda: len(addon.got("activation")) == 1)
    asks = nt.portal.asks
    nt.clock.now += 25 * 3600
    assert wait_for(lambda: len(addon.got("activation")) >= 2 and nt.portal.asks == asks + 1, 8)
    assert nt.bridge.connected() and addon.alive


def test_an_activation_the_addon_refuses_is_logged_by_its_code_and_does_not_end_the_session(nt, caplog):
    caplog.set_level(logging.INFO)
    pair_and_connect(nt).close()
    assert wait_for(lambda: not nt.bridge.connected())
    refusing = Addon(nt.server.url, pair=nt.passes.pair_get(MID), now=nt.clock)
    refusing.refuse_activation = "wrong_machine"
    refusing.connect()
    nt.addons.append(refusing)
    refusing.authenticate()
    assert wait_for(lambda: refusing.got("ready"))
    assert wait_for(lambda: any("refused the activation: wrong_machine" in r.getMessage() for r in caplog.records))
    assert nt.bridge.connected()
