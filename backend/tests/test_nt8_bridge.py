"""The NinjaTrader 8 bridge, the connector and the P&L reader against AddOns simulated in Python (SPEC-041, wire contract v3).

The real server of the AddOn port runs on a loop of a thread (port 0: the system gives a free one) and clients that speak nt8-addon/PROTOCOL.md connect to it, so
the bytes of the handshake and of every envelope are checked from the other side. The vectors of nt8-addon/vectors/nt8_vectors_v3.json (test keys) are checked
against the code of Hokma and, in the tests of the AddOn, against the code of C#."""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from decimal import Decimal  # noqa: F401
from types import SimpleNamespace

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db, make_desk  # noqa: F401  (fixtures)
from exec_support import NQ, proposal, ready  # noqa: F401  (fixtures)
from nt8_support import FULL, MID, NAME, NOW, TEAM, VECTORS, Addon, BridgeLoop, Clock, Portal, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_desk_rules import OWNER

from account_links_support import link_principal
from hokma.broker import account_rules, external, nt8_bridge, nt8_pass, nt8_ws, pnl, service
from hokma.broker.external import ConnectorError
from hokma.broker.ninjatrader import NinjaTraderBroker
from hokma.broker.nt8_bridge import Nt8Bridge, Rejected, kid_of, open_envelope, seal, session_keys, token_bytes, token_key
from hokma.broker.nt8_pass import PassService
from hokma.broker.pnl import BrokerPnl, PnlBoard, PnlReader
from hokma.exec import levels, live, prefilter, submit
from hokma.exec.guards import live_loss  # noqa: F401  (the guard is in the filter)

SECRET_PASSWORD = "secret-pw"


@pytest.fixture
def nt(desks_db, connections, keys, monkeypatch):
    """The bridge on a real port, a signed in portal session, one token ("NinjaTrader 1"), an empty board of P&L and a reader that reads the cache."""
    clock, portal = Clock(), Portal()
    passes = PassService(transport=portal, store=keys, machine=lambda: MID, clock=clock)
    passes.login("member@example.com", SECRET_PASSWORD)
    loop = BridgeLoop()
    bridge = Nt8Bridge(passes, desks_db, clock=clock, silence=30.0, tick=0.2, heartbeat=0.4, ack=1.5, hello=3.0, port=0)
    nt8_bridge.set_bridge(bridge)
    monkeypatch.setattr(pnl, "_board", PnlBoard())
    reader = PnlReader(desks_db, notify=lambda text: None)
    monkeypatch.setattr(pnl, "_reader", reader)
    loop.run(bridge.start())
    entry, token = bridge.tokens.create(TEAM)
    addons: list[Addon] = []
    yield SimpleNamespace(bridge=bridge, loop=loop, portal=portal, passes=passes, clock=clock, db=desks_db, reader=reader, keys=keys, addons=addons, token=token,
                          kid=entry["id"], port=bridge.port)
    for addon in addons:
        addon.close()
    loop.run(bridge.stop())
    loop.stop()
    nt8_bridge.set_bridge(None)


def connect_addon(nt, version: str = "2.0.2", *, token: str | None = None, mid: str = MID, license: str = "licensed") -> Addon:
    """A new AddOn that proves the token, authenticates and is ready (the activation arrives right after)."""
    addon = Addon(nt.port, token or nt.token, now=nt.clock, version=version, mid=mid, license=license).connect()
    nt.addons.append(addon)
    assert addon.alive, (addon.fail_code, addon.close_code)
    assert wait_for(lambda: addon.got("ready"))
    return addon


def reconnect(nt) -> Addon:
    return connect_addon(nt)


def new_team(nt, name: str) -> tuple[str, str]:
    """Another token, for another NinjaTrader PC: (kid, token)."""
    entry, token = nt.bridge.tokens.create(name)
    return entry["id"], token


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
    assert wait_for(lambda: nt.bridge.cache.account_ready(FULL))
    return nt_rows(nt.db)[0][0]


def read_pnl(nt, local_id: int) -> BrokerPnl | None:
    nt.reader.read_kind("ninjatrader")
    return pnl.latest_pnl(local_id)


def raw_http(port: int, request: str, wait: float = 3.0) -> bytes:
    """Send a text to the port as it is and read what comes back until the server closes."""
    out = b""
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as sock:
        try:
            sock.sendall(request.encode())
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                out += chunk
        except OSError:
            pass
    return out


UPGRADE = "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n"


# ---------------------------------------------------------------------------------------------------- the vectors of the contract


def test_the_token_keys_kid_proofs_and_session_keys_are_the_vector():
    v = VECTORS["token"]
    raw = token_bytes(v["token"])
    assert raw is not None and raw.hex() == v["token_bytes_hex"]
    tk = token_key(raw)
    assert tk.hex() == v["tk_hex"] and kid_of(tk) == v["kid"] and len(v["kid"]) == 16
    a, h, kid, version = v["nonce_a"], v["nonce_h"], v["kid"], v["addon_version"]
    # the proofs cover the kid and the version of the hello, not only the nonces
    assert nt8_bridge.proof_of(tk, "h", kid, version, a, h) == v["proof_h"] and nt8_bridge.proof_of(tk, "a", kid, version, a, h) == v["proof_a"]
    assert nt8_bridge.hmac_hex(tk, "hokma-auth-h", kid, version, a, h) == v["proof_h"] and v["proof_a"] != v["proof_h"]
    keys = session_keys(tk, a, h)
    assert (keys.enc_a2h.hex(), keys.enc_h2a.hex(), keys.mac_a2h.hex(), keys.mac_h2a.hex()) == (v["enc_a2h_hex"], v["enc_h2a_hex"], v["mac_a2h_hex"], v["mac_h2a_hex"])
    assert len(set(keys)) == 4                                                              # the two directions never share a key
    assert nt8_bridge.hmac_bytes(tk, "hokma-session", a, h).hex() == v["session_key_hex"]


def test_the_proofs_change_with_the_kid_the_version_and_the_nonces_so_none_of_them_can_be_swapped_on_the_way():
    v = VECTORS["token"]
    tk = bytes.fromhex(v["tk_hex"])
    base = nt8_bridge.proof_of(tk, "a", v["kid"], v["addon_version"], v["nonce_a"], v["nonce_h"])
    assert base == v["proof_a"]
    assert nt8_bridge.proof_of(tk, "a", "0" * 16, v["addon_version"], v["nonce_a"], v["nonce_h"]) != base            # another kid
    assert nt8_bridge.proof_of(tk, "a", v["kid"], "9.9.9", v["nonce_a"], v["nonce_h"]) != base                       # another version
    assert nt8_bridge.proof_of(tk, "a", v["kid"], v["addon_version"], "c" * 32, v["nonce_h"]) != base
    assert nt8_bridge.proof_of(tk, "a", v["kid"], v["addon_version"], v["nonce_a"], "c" * 32) != base
    assert nt8_bridge.proof_of(tk, "h", v["kid"], v["addon_version"], v["nonce_a"], v["nonce_h"]) != base            # the two proofs are not interchangeable


def test_the_encrypted_envelope_is_the_vector_and_opens_back():
    v, t = VECTORS["envelope"], VECTORS["token"]
    enc, mac = bytes.fromhex(t["enc_h2a_hex"]), bytes.fromhex(t["mac_h2a_hex"])                  # Hokma to AddOn
    inner = json.dumps({"t": v["t"], "id": v["id"], "ts": v["ts"], "body": v["body"]}, separators=(",", ":"))
    assert inner == v["inner"]
    assert nt8_bridge.seal_inner(enc, mac, inner, v["seq"], bytes.fromhex(v["iv_hex"])) == v["outer"]
    opened = open_envelope(enc, mac, v["outer"], v["seq"] - 1)
    assert (opened["t"], opened["id"], opened["seq"], opened["ts"]) == (v["t"], v["id"], v["seq"], v["ts"]) and opened["body"]["cmd_id"] == "c1"


def test_the_identity_of_the_addon_is_the_vector_in_the_direction_addon_to_hokma():
    v, t = VECTORS["envelope_a2h"], VECTORS["token"]
    enc, mac = bytes.fromhex(t["enc_a2h_hex"]), bytes.fromhex(t["mac_a2h_hex"])
    assert nt8_bridge.seal_inner(enc, mac, v["inner"], v["seq"], bytes.fromhex(v["iv_hex"])) == v["outer"]
    opened = open_envelope(enc, mac, v["outer"], 0)
    assert opened["t"] == "identity" and opened["seq"] == 1 and opened["body"] == {"mid": MID, "license": "licensed"}


def test_an_envelope_sealed_in_one_direction_does_not_open_in_the_other_so_nothing_can_be_reflected():
    t = VECTORS["token"]
    keys = nt8_bridge.SessionKeys(*(bytes.fromhex(t[k]) for k in ("enc_a2h_hex", "enc_h2a_hex", "mac_a2h_hex", "mac_h2a_hex")))
    from_hokma = seal(keys.enc_h2a, keys.mac_h2a, "place", {"account": NAME}, 1, 5)
    from_addon = seal(keys.enc_a2h, keys.mac_a2h, "identity", {"mid": MID}, 1, 5)
    assert open_envelope(keys.enc_h2a, keys.mac_h2a, from_hokma, 0)["t"] == "place"          # the AddOn opens what Hokma sealed
    assert open_envelope(keys.enc_a2h, keys.mac_a2h, from_addon, 0)["t"] == "identity"       # Hokma opens what the AddOn sealed
    for raw, enc, mac in ((from_hokma, keys.enc_a2h, keys.mac_a2h), (from_addon, keys.enc_h2a, keys.mac_h2a)):    # each side given its OWN message back
        with pytest.raises(Rejected) as raised:
            open_envelope(enc, mac, raw, 0)
        assert str(raised.value) == "bad_mac"
    # even with the right mac key, the other encryption key cannot read it
    with pytest.raises(Rejected):
        open_envelope(keys.enc_a2h, keys.mac_h2a, from_hokma, 0)


def test_the_checks_of_the_receiver_are_the_contract():
    t = VECTORS["token"]
    enc, mac = bytes.fromhex(t["enc_h2a_hex"]), bytes.fromhex(t["mac_h2a_hex"])
    good = seal(enc, mac, "heartbeat", {}, 5, 1)
    assert open_envelope(enc, mac, good, 4)["seq"] == 5
    for why, raw, last in (("replay", good, 5), ("replay", good, 9), ("seq_gap", good, 3), ("seq_gap", good, 0), ("malformed", "not json", 0), ("malformed", "[]", 0),
                           ("malformed", json.dumps({"seq": 1}), 0), ("bad_mac", good.replace('"mac":"', '"mac":"0'), 4), ("bad_mac", seal(enc, bytes(32), "heartbeat", {}, 5, 1), 4)):
        with pytest.raises(Rejected) as raised:
            open_envelope(enc, mac, raw, last)
        assert str(raised.value) == why
    # a good mac over a ciphertext that cannot be decrypted is malformed, not a crash
    outer = json.loads(good)
    outer["ct"] = "AAAA"
    outer["mac"] = nt8_bridge.hmac_hex(mac, str(outer["seq"]), outer["ct"])
    with pytest.raises(Rejected):
        open_envelope(enc, mac, json.dumps(outer), 4)
    # the ts does not matter: two PCs have clocks that differ
    assert open_envelope(enc, mac, seal(enc, mac, "heartbeat", {}, 6, 0), 5)["ts"] == 0
    # a non ASCII mac is a rejection, not a crash
    with pytest.raises(Rejected):
        open_envelope(enc, mac, json.dumps({"seq": 1, "ct": outer["ct"], "mac": "\u00e9" * 64}), 0)


def test_what_hokma_seals_opens_with_the_independent_computation_of_the_addon_and_the_ciphertext_hides_the_content():
    t = VECTORS["token"]
    addon = Addon(1, t["token"])
    addon.enc_in, addon.mac_in = bytes.fromhex(t["enc_h2a_hex"]), bytes.fromhex(t["mac_h2a_hex"])
    raw = seal(addon.enc_in, addon.mac_in, "place", {"account": NAME, "instrument": "ES 03-27"}, 1, 5)
    message = addon.open_envelope(raw)
    assert message["t"] == "place" and message["body"] == {"account": NAME, "instrument": "ES 03-27"}
    assert "place" not in raw and NAME not in raw and "ES 03-27" not in raw


def test_a_token_is_hk3_and_the_base64url_of_32_bytes_and_never_repeats():
    a, b = nt8_bridge.new_token(), nt8_bridge.new_token()
    assert a != b and a.startswith("hk3_") and len(a) == 4 + 43 and token_bytes(a) is not None and len(token_bytes(a)) == 32
    for bad in (None, "", "hk3_", "hk2_" + a[4:], a[:-1], a + "A", "hk3_" + "!" * 43, 5):
        assert token_bytes(bad) is None


# ---------------------------------------------------------------------------------------------------- the tokens


def test_a_token_is_made_once_shown_once_and_kept_only_as_tk_and_its_last_four(nt):
    entry, token = nt.bridge.tokens.create("Windows VM")
    assert entry["name"] == "Windows VM" and entry["last4"] == token[-4:] and entry["id"] == kid_of(token_key(token_bytes(token)))
    assert "token" not in entry and "tk" not in entry                                       # what the panel may see
    saved = nt.keys.items[nt8_bridge.TOKENS_ENTRY]
    assert token not in saved and token[4:] not in saved                                    # the token is not kept anywhere
    assert token_key(token_bytes(token)).hex() in saved and json.loads(saved)[-1]["last4"] == token[-4:]
    assert [t["name"] for t in nt.bridge.tokens.list()] == [TEAM, "Windows VM"]


def test_the_name_of_a_team_has_a_default_and_cannot_repeat_or_be_odd(nt):
    assert nt.bridge.tokens.create(None)[0]["name"] == "NinjaTrader 2"                       # NinjaTrader 1 exists already
    assert nt.bridge.tokens.create("")[0]["name"] == "NinjaTrader 3"
    for bad, why in ((TEAM.upper(), "name_taken"), ("x" * 41, "bad_name"), ("a\nb", "bad_name")):
        with pytest.raises(ValueError, match=why):
            nt.bridge.tokens.create(bad)


def test_there_is_a_limit_of_tokens(nt):
    for n in range(nt8_bridge.MAX_TOKENS - 1):
        nt.bridge.tokens.create(f"PC {n}")
    with pytest.raises(ValueError, match="too_many"):
        nt.bridge.tokens.create("one more")


# ---------------------------------------------------------------------------------------------------- the handshake (the AddOn is the client)


def test_an_addon_with_the_token_authenticates_and_gets_the_activation(nt):
    addon = connect_addon(nt)
    assert wait_for(lambda: nt.bridge.connected())
    assert wait_for(lambda: len(addon.got("activation")) == 1) and addon.got("activation")[0]["body"]["token"] == VECTORS["activation"]["valid"]
    assert addon.got("ready")[0]["body"] == {"session_id": addon.session_id}
    assert wait_for(lambda: addon.got("snapshot"))
    (team,) = nt.bridge.teams()
    assert team["connected"] and team["name"] == TEAM and team["ip"] == "127.0.0.1" and team["version"] == "2.0.2" and team["id"] == nt.kid
    assert nt.passes.machine() == MID


def test_the_token_never_travels_and_nothing_goes_clear_after_auth_ok(nt):
    addon = connect_addon(nt)
    with_account(nt, addon)
    addon.send("order", {"account": NAME, "order_id": "o9", "instrument": "NQ 12-26", "side": "buy", "type": "market", "qty": 1, "filled": 0, "state": "working"})
    assert wait_for(lambda: nt.bridge.cache.order(FULL, "o9") is not None)
    assert addon.raw
    for frame in addon.raw:                                                                  # what Hokma sent after auth_ok: only sealed frames
        assert set(json.loads(frame)) == {"seq", "ct", "mac"}
        assert NAME not in frame and "place" not in frame and "account" not in frame and nt.token not in frame


def test_an_unknown_kid_is_refused_as_bad_token_and_counts_against_the_ip(nt):
    stranger = Addon(nt.port, nt8_bridge.new_token()).connect()
    nt.addons.append(stranger)
    assert not stranger.alive and stranger.fail_code == "bad_token"
    assert wait_for(lambda: _closed(stranger)) and stranger.close_code == 4401
    assert nt.bridge.limiter.rejected == 1 and nt.bridge.limiter.last_ip == "127.0.0.1" and not nt.bridge.connected()


def test_a_known_kid_with_a_wrong_proof_is_refused_as_bad_token_and_nothing_is_changed(nt):
    liar = Addon(nt.port, nt.token, version="9.9.9", mid="f" * 64)
    nt.addons.append(liar)
    liar.open()
    assert not liar.handshake(proof="0" * 64) and liar.fail_code == "bad_token"
    assert nt.bridge.limiter.rejected == 1 and not nt.bridge.connected() and not nt.bridge.outdated and nt.bridge.teams()[0]["version"] is None
    assert nt.passes.addon_version != "9.9.9"                                                # the version of a stranger changes nothing


def test_five_failed_handshakes_block_the_ip_and_the_sixth_is_closed_without_an_answer(nt):
    for _ in range(5):
        stranger = Addon(nt.port, nt8_bridge.new_token()).connect()
        nt.addons.append(stranger)
        assert stranger.fail_code == "bad_token"
    assert nt.bridge.limiter.blocked("127.0.0.1") and nt.bridge.status()["blocked_ips"] == ["127.0.0.1"]
    assert raw_http(nt.port, "GET /api/nt8/ws HTTP/1.1\r\nHost: x\r\n" + UPGRADE + "\r\n") == b""        # closed at the door: not a byte answered
    with pytest.raises(Exception):                                                           # not even the right token gets in while blocked
        Addon(nt.port, nt.token).connect()
    nt.clock.now += 15 * 60 + 1
    assert not nt.bridge.limiter.blocked("127.0.0.1")
    assert connect_addon(nt).alive


def test_failures_older_than_ten_minutes_do_not_add_up(nt):
    for _ in range(4):
        nt.bridge.limiter.fail("10.0.0.5")
    nt.clock.now += 601
    assert not nt.bridge.limiter.fail("10.0.0.5") and not nt.bridge.limiter.blocked("10.0.0.5")


def test_the_port_answers_404_to_any_other_path_403_to_a_web_page_and_400_to_a_plain_get(nt):
    assert raw_http(nt.port, "GET /api/nt8/other HTTP/1.1\r\nHost: x\r\n" + UPGRADE + "\r\n").startswith(b"HTTP/1.1 404")
    assert raw_http(nt.port, "GET /api/health HTTP/1.1\r\nHost: x\r\n" + UPGRADE + "\r\n").startswith(b"HTTP/1.1 404")       # the panel is not here
    assert raw_http(nt.port, "GET /api/nt8/ws HTTP/1.1\r\nHost: x\r\nOrigin: https://evil.example\r\n" + UPGRADE + "\r\n").startswith(b"HTTP/1.1 403")
    assert raw_http(nt.port, "GET /api/nt8/ws HTTP/1.1\r\nHost: x\r\n\r\n").startswith(b"HTTP/1.1 400")
    assert raw_http(nt.port, "POST /api/nt8/ws HTTP/1.1\r\nHost: x\r\n" + UPGRADE + "\r\n").startswith(b"HTTP/1.1 400")
    assert nt.bridge.limiter.rejected == 0 and not nt.bridge.connected()


def _closed(addon: Addon) -> bool:
    """True once the other end closed the connection (and the code and the word are remembered)."""
    if addon.close_code is not None:
        return True
    try:
        addon.ws.recv(timeout=0.5)
    except Exception as closed:                                                              # noqa: BLE001
        if hasattr(closed, "rcvd"):
            addon._remember(closed)                                                          # type: ignore[arg-type]
        return True
    return False


def test_a_hello_of_another_protocol_is_closed_with_4412_actualiza(nt):
    old = Addon(nt.port, nt.token)
    nt.addons.append(old)
    old.open()
    old.hello(proto=2)
    assert wait_for(lambda: _closed(old))
    assert old.close_code == 4412 and old.close_reason == "actualiza"
    assert not nt.bridge.connected() and nt.bridge.limiter.rejected == 0


def test_a_message_that_is_too_big_before_the_token_is_proved_closes_the_connection(nt):
    addon = Addon(nt.port, nt.token)
    nt.addons.append(addon)
    addon.open()
    addon.ws.send("x" * 10_000)
    assert wait_for(lambda: _closed(addon))
    assert addon.close_code == 1009


def test_a_handshake_that_does_not_finish_in_time_is_closed(nt):
    nt.bridge.hello = 0.4
    addon = Addon(nt.port, nt.token)
    nt.addons.append(addon)
    addon.open()
    assert wait_for(lambda: _closed(addon)) and addon.close_code == 4408


def test_an_addon_older_than_the_activation_allows_is_closed_with_actualiza_and_the_card_can_say_so(nt):
    nt.passes.addon_version = "1.0.0"
    nt.portal.activation = VECTORS["activation"]["min_version_2"]
    nt.passes.ensure_activation(force=True)
    assert nt.bridge.status()["outdated"] is False
    old = Addon(nt.port, nt.token, version="1.9.0").connect()                                 # the version counts only once the AddOn proved who it is
    nt.addons.append(old)
    assert wait_for(lambda: old.close_code == 4412) and old.close_reason == "actualiza"                  # the reader of the AddOn remembers the close
    assert nt.bridge.status()["outdated"] is True and not nt.bridge.connected()
    assert nt.passes.addon_version == "1.0.0"                                                # and the version of an AddOn that was refused is not the one of the portal ask


# ---------------------------------------------------------------------------------------------------- v3.1: the blockers of the review of Vera


def test_auth_carries_only_the_proof_and_the_machine_id_and_license_travel_inside_the_encrypted_identity(nt):
    sent: list[dict] = []
    addon = Addon(nt.port, nt.token)
    real = addon.plain_send
    addon.plain_send = lambda t, body: (sent.append({"t": t, "body": body}), real(t, body))[1]          # type: ignore[method-assign]
    nt.addons.append(addon)
    addon.connect()
    assert [m["t"] for m in sent] == ["hello", "auth"]
    assert set(sent[1]["body"]) == {"proof"}                                                      # no mid, no license in the clear before Hokma proved the token
    assert MID not in json.dumps(sent) and set(sent[0]["body"]) == {"proto", "addon_version", "kid", "nonce"}
    assert wait_for(lambda: nt.bridge.connected()) and nt.passes.machine() == MID


def test_an_addon_that_never_sends_its_identity_is_closed_and_changes_nothing(nt):
    nt.bridge.hello = 0.4
    silent = Addon(nt.port, nt.token, version="7.7.7", mid="f" * 64)
    nt.addons.append(silent)
    silent.silent = True                                                                          # not even a heartbeat: nothing at all
    silent.open()
    assert silent.handshake(identity=False)
    assert wait_for(lambda: silent.close_code == 4408)
    assert not nt.bridge.connected() and nt.bridge.teams()[0]["version"] is None and nt.passes.addon_version != "7.7.7" and nt.bridge.limiter.rejected == 1


@pytest.mark.parametrize("what", ["wrong_type", "bad_mid", "bad_license", "other_direction"])
def test_a_first_encrypted_message_that_is_not_a_good_identity_closes_with_4400_and_changes_nothing(nt, what):
    addon = Addon(nt.port, nt.token, version="7.7.7")
    nt.addons.append(addon)
    addon.open()
    assert addon.handshake(identity=False)
    if what == "wrong_type":
        addon.send("heartbeat", {})
    elif what == "bad_mid":
        addon.send("identity", {"mid": "not-a-machine", "license": "licensed"})
    elif what == "bad_license":
        addon.send("identity", {"mid": MID, "license": "platinum"})
    else:                                                                                           # sealed with the keys of the OTHER direction
        addon.send_raw(seal(addon.enc_in, addon.mac_in, "identity", {"mid": MID, "license": "licensed"}, 1, 0))
    assert wait_for(lambda: addon.close_code == 4400)
    assert not nt.bridge.connected() and nt.bridge.teams()[0]["version"] is None and nt.passes.addon_version != "7.7.7"


def test_a_malformed_hello_counts_against_the_ip_but_an_addon_of_another_protocol_does_not(nt):
    for n, changes in enumerate(({"kid": "short"}, {"nonce": "zz"}, {"addon_version": ""})):
        bad = Addon(nt.port, nt.token)
        nt.addons.append(bad)
        bad.open()
        bad.hello(**changes)
        assert wait_for(lambda: _closed(bad)) and bad.close_code == 4400
        assert nt.bridge.limiter.rejected == n + 1
    old = Addon(nt.port, nt.token)
    nt.addons.append(old)
    old.open()
    old.hello(proto=2)
    assert wait_for(lambda: _closed(old)) and old.close_code == 4412
    assert nt.bridge.limiter.rejected == 3                                                        # the owner who just updated is not locked out
    junk = Addon(nt.port, nt.token)
    nt.addons.append(junk)
    junk.open()
    junk.ws.send("not json")
    assert wait_for(lambda: _closed(junk)) and nt.bridge.limiter.rejected == 4


def test_a_silent_connection_counts_as_a_failed_handshake(nt):
    nt.bridge.hello = 0.3
    idle = Addon(nt.port, nt.token)
    nt.addons.append(idle)
    idle.open()
    assert wait_for(lambda: _closed(idle)) and idle.close_code == 4408 and nt.bridge.limiter.rejected == 1


def test_an_envelope_that_hokma_sent_cannot_be_given_back_to_hokma(nt):
    addon = connect_addon(nt)
    assert wait_for(lambda: addon.got("snapshot"))
    session = nt.bridge._sessions[nt.kid]
    addon.send_raw(addon.raw[0])                                                                  # the ready that Hokma sealed, reflected
    assert wait_for(lambda: session.rejections == 1)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: nt.bridge.cache.account_names() == [FULL]) and session.rejections == 0


def test_a_message_that_skips_a_seq_is_rejected_and_the_next_exact_one_is_accepted(nt):
    addon = connect_addon(nt)
    addon.silent = True
    time.sleep(0.5)                                                                               # let a heartbeat in flight pass
    session = nt.bridge._sessions[nt.kid]
    with addon.lock:
        addon.seq_out += 1                                                                        # a seq that is used and never sent
    addon.send("accounts", accounts_msg(NAME))                                                    # so this one jumps over it
    assert wait_for(lambda: session.rejections == 1) and nt.bridge.cache.account_names() == []
    with addon.lock:
        addon.seq_out -= 2
    addon.send("accounts", accounts_msg(NAME))                                                    # the exact next seq
    assert wait_for(lambda: nt.bridge.cache.account_names() == [FULL])


def test_hokma_seals_every_message_with_the_next_seq_in_its_own_direction(nt):
    addon = connect_addon(nt)
    assert wait_for(lambda: len(addon.raw) >= 3)
    assert [json.loads(r)["seq"] for r in addon.raw[:3]] == [1, 2, 3] and addon.last_seq_in >= 3


def test_revoking_a_token_tells_the_addon_inside_the_encrypted_session_before_the_close(nt):
    addon = connect_addon(nt)
    assert nt.loop.run(nt.bridge.revoke(nt.kid)) is True
    assert wait_for(lambda: addon.close_code == 4001)
    assert addon.got("token_end")[0]["body"] == {"reason": "revoked"}


def test_a_session_that_is_replaced_hears_token_end_replaced_before_the_4000(nt):
    first = connect_addon(nt)
    connect_addon(nt)
    assert wait_for(lambda: first.close_code == 4000)
    assert first.got("token_end")[0]["body"] == {"reason": "replaced"}


def test_a_token_revoked_while_the_handshake_waited_is_never_installed(nt, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    real = nt.passes.current_activation

    def slow(mid):
        entered.set()
        release.wait(5)
        return real(mid)

    monkeypatch.setattr(nt.passes, "current_activation", slow)
    addon = Addon(nt.port, nt.token)
    nt.addons.append(addon)
    addon.connect()                                                                               # the proof and the identity are good: Hokma waits in the activation
    assert entered.wait(5)
    assert nt.loop.run(nt.bridge.revoke(nt.kid)) is True
    release.set()
    assert wait_for(lambda: addon.close_code == 4001)
    assert nt.bridge._sessions == {} and not nt.bridge.connected() and addon.got("token_end")[0]["body"] == {"reason": "revoked"} and not addon.got("ready")


def test_an_ip_that_stopped_being_allowed_while_the_handshake_waited_is_not_installed(nt, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    real = nt.passes.current_activation

    def slow(mid):
        entered.set()
        release.wait(5)
        return real(mid)

    monkeypatch.setattr(nt.passes, "current_activation", slow)
    addon = Addon(nt.port, nt.token)
    nt.addons.append(addon)
    addon.connect()
    assert entered.wait(5)
    monkeypatch.setattr(nt.bridge.net, "allows", lambda ip: False)
    release.set()
    assert wait_for(lambda: addon.close_code == 4003)
    assert nt.bridge._sessions == {} and not nt.bridge.connected() and not addon.got("ready")


def test_applying_the_network_closes_the_handshakes_in_course_of_an_ip_that_is_no_longer_allowed(nt, monkeypatch):
    addon = Addon(nt.port, nt.token)
    nt.addons.append(addon)
    addon.open()
    addon.hello()
    assert addon.plain_recv()["t"] == "challenge"                                                 # in the middle of the handshake
    monkeypatch.setattr(nt.bridge.net, "allows", lambda ip: False)
    nt.loop.run(nt.bridge.apply_network(False, []))
    with pytest.raises(Exception) as closed:                                                      # noqa: PT011
        addon.plain_recv(3)
    addon._remember(closed.value)                                                                 # type: ignore[arg-type]
    assert addon.close_code == 4003


# ---------------------------------------------------------------------------------------------------- several AddOns, one per token


def test_a_new_session_with_the_same_token_replaces_the_old_one(nt):
    first = connect_addon(nt)
    second = connect_addon(nt)
    assert wait_for(lambda: first.close_code == 4000)
    assert first.close_reason == "replaced" and not first.alive and second.alive and nt.bridge.connected()
    assert len(nt.bridge.teams()) == 1 and nt.bridge.teams()[0]["connected"]


def test_two_pcs_connect_at_once_with_their_own_accounts_and_the_same_account_name(nt):
    _kid2, token2 = new_team(nt, "Parallels")
    a, b = connect_addon(nt), connect_addon(nt, token=token2, mid="e" * 64)
    a.send("accounts", accounts_msg(NAME))
    b.send("accounts", accounts_msg(NAME, "Live7788"))
    assert wait_for(lambda: sorted(nt.bridge.cache.account_names()) == sorted([FULL, "Parallels / Sim101", "Parallels / Live7788"]))
    assert sorted(t["name"] for t in nt.bridge.teams() if t["connected"]) == ["NinjaTrader 1", "Parallels"]
    assert [t["accounts"] for t in nt.bridge.teams()] == [1, 2]
    status = nt.bridge.status()
    assert status["accounts"] == 3 and status["connected"] and len(status["teams"]) == 2
    assert wait_for(lambda: len(b.got("activation")) == 1)


def test_an_order_goes_to_the_pc_that_owns_the_account_and_the_other_never_sees_it(nt):
    _kid2, token2 = new_team(nt, "Parallels")
    a, b = connect_addon(nt), connect_addon(nt, token=token2, mid="e" * 64)
    for addon in (a, b):
        addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt.bridge.cache.account_names()) == 2)
    answer = nt.bridge.command("place", {"account": "Parallels / Sim101", "instrument": "ES 03-27", "side": "buy", "type": "market", "qty": 1, "tif": "day", "client_tag": "t"})
    assert answer["t"] == "ack" and answer["order_id"] == "ord1"
    assert wait_for(lambda: len(b.commands) == 1) and b.commands[0]["account"] == NAME and not a.commands      # the AddOn is told its own name for the account


def test_revoking_a_token_disconnects_that_pc_at_once_and_the_other_goes_on(nt):
    kid2, token2 = new_team(nt, "Parallels")
    a, b = connect_addon(nt), connect_addon(nt, token=token2, mid="e" * 64)
    started = time.monotonic()
    assert nt.loop.run(nt.bridge.revoke(kid2)) is True
    assert wait_for(lambda: b.close_code == 4001, 2) and time.monotonic() - started < 2
    assert b.close_reason == "token_revoked" and a.alive and nt.bridge.connected()
    assert [t["name"] for t in nt.bridge.teams()] == [TEAM] and nt.bridge.cache.account_names() == []
    refused = Addon(nt.port, token2).connect()                                               # the revoked token is not known any more
    nt.addons.append(refused)
    assert refused.fail_code == "bad_token"
    assert nt.loop.run(nt.bridge.revoke(kid2)) is False


def test_an_order_for_a_pc_that_is_not_connected_is_refused_at_once_and_never_kept(nt):
    _kid2, token2 = new_team(nt, "Parallels")
    a, b = connect_addon(nt), connect_addon(nt, token=token2, mid="e" * 64)
    b.send("accounts", accounts_msg(NAME))
    a.send("accounts", accounts_msg("Live7788"))
    assert wait_for(lambda: len(nt.bridge.cache.account_names()) == 2)
    b.close()
    assert wait_for(lambda: not [t for t in nt.bridge.teams() if t["name"] == "Parallels"][0]["connected"])
    assert "Parallels / Sim101" in nt.bridge.cache.account_names()                          # its account stays listed (nobody archives it) ...
    assert not nt.bridge.cache.account_ready("Parallels / Sim101")                          # ... but it is not ready: no data is believed
    began = time.monotonic()
    with pytest.raises(ConnectorError) as raised:
        nt.bridge.command("place", {"account": "Parallels / Sim101", "instrument": "ES 03-27", "side": "buy", "type": "market", "qty": 1})
    assert time.monotonic() - began < 0.5 and raised.value.code == external.UNAVAILABLE and raised.value.word == "ninjatrader_desconectado" and raised.value.detail == nt8_bridge.DISCONNECTED_TEXT
    again = connect_addon(nt, token=token2, mid="e" * 64)                                    # it comes back: nothing was kept for it
    time.sleep(0.3)
    assert again.commands == []


def test_an_account_that_no_team_has_is_not_listed(nt):
    connect_addon(nt)
    with pytest.raises(ConnectorError) as raised:
        nt.bridge.command("cancel", {"account": "Nobody / Sim101", "order_id": "1"})
    assert raised.value.code == external.NOT_LISTED


# ---------------------------------------------------------------------------------------------------- who may connect


def test_this_pc_is_always_allowed_and_the_others_only_with_the_switch_and_the_list(nt):
    net = nt.bridge.net
    assert net.allows("127.0.0.1") and not net.allows("192.168.1.20") and not net.allows("garbage")
    nt.loop.run(nt.bridge.apply_network(True, "192.168.1.20, 192.168.1.20 10.0.0.5"))
    assert net.allows("192.168.1.20") and net.allows("10.0.0.5") and not net.allows("192.168.1.21") and net.allows("127.0.0.1")
    assert nt.bridge.status()["ips"] == ["192.168.1.20", "10.0.0.5"] and nt.bridge.status()["allow_others"] is True
    nt.loop.run(nt.bridge.apply_network(False, ["192.168.1.20"]))
    assert not net.allows("192.168.1.20") and net.allows("127.0.0.1")
    with pytest.raises(ValueError, match="bad_ips"):
        nt.loop.run(nt.bridge.apply_network(True, ["192.168.1.20", "banana"]))
    with pytest.raises(ValueError, match="bad_ips"):
        nt.loop.run(nt.bridge.apply_network(True, ["fe80::1"]))


def test_the_switch_changes_the_address_the_port_listens_on_and_is_kept(nt):
    def bound() -> str:
        return nt.bridge._server.sockets[0].getsockname()[0]

    assert bound() == "127.0.0.1"
    nt.loop.run(nt.bridge.apply_network(True, ["192.168.1.20"]))
    assert bound() == "0.0.0.0" and nt.bridge.port == nt.port
    assert json.loads(nt.keys.items[nt8_bridge.NET_ENTRY]) == {"allow_others": True, "ips": ["192.168.1.20"]}
    nt.loop.run(nt.bridge.apply_network(False, []))
    assert bound() == "127.0.0.1"


def test_an_ip_that_is_not_allowed_is_closed_before_a_byte_is_read(nt):
    class Writer:
        closed = False

        def get_extra_info(self, name):
            return ("192.168.1.99", 5555)

        def close(self):
            self.closed = True

    opened: list[str] = []
    original = nt8_ws.upgrade

    async def spy(*args, **kwargs):
        opened.append("upgrade")
        return await original(*args, **kwargs)

    nt8_ws.upgrade = spy
    try:
        writer = Writer()
        nt.loop.run(nt.bridge._client(None, writer))                                         # type: ignore[arg-type]
        assert writer.closed and opened == []                                               # closed at the door: the request was never read
        blocked = Writer()
        nt.bridge.net.allow_others, nt.bridge.net.ips = True, ["192.168.1.99"]
        for _ in range(5):
            nt.bridge.limiter.fail("192.168.1.99")
        nt.loop.run(nt.bridge._client(None, blocked))                                        # type: ignore[arg-type]
        assert blocked.closed and opened == []                                              # an allowed IP that is blocked is closed the same way
    finally:
        nt8_ws.upgrade = original


def test_a_port_that_is_busy_is_reported_by_the_card(nt):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        other = Nt8Bridge(nt.passes, nt.db, port=taken.getsockname()[1])
        nt.loop.run(other.start())
        assert other.status()["listening"] is False and other.status()["listen_error"] == "port_busy"


def test_the_panel_does_not_carry_the_socket_of_the_addons():
    from hokma.core.app import create_app

    paths = {getattr(route, "path", "") for route in create_app().routes}
    assert "/api/nt8/ws" not in paths and "/api/nt8/status" in paths and "/api/nt8/tokens" in paths and "/api/nt8/network" in paths
    assert not any("/api/nt8/pair" in p for p in paths)


# ---------------------------------------------------------------------------------------------------- the anti-replay rules


def test_a_repeated_seq_and_a_wrong_mac_are_rejected_and_three_in_a_row_close_the_session_but_an_old_ts_is_not(nt):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    good = addon.envelope("account_update", update(net_liq=111.0))
    addon.send_raw(good)
    assert wait_for(lambda: (nt.bridge.cache.reading(FULL) or {}).get("net_liq") == 111.0)
    addon.send_raw(good)                                                                     # the same seq again
    addon.send_raw(addon.envelope("account_update", update(net_liq=222.0), ts=int(NOW * 1000) - 3_600_000))            # an hour old: ts is only informative, it counts
    assert wait_for(lambda: (nt.bridge.cache.reading(FULL) or {}).get("net_liq") == 222.0)
    addon.send("account_update", update(net_liq=333.0))                                      # a good one: the count of rejections starts again
    assert wait_for(lambda: (nt.bridge.cache.reading(FULL) or {}).get("net_liq") == 333.0)
    assert nt.bridge.connected()
    addon.silent = True                                                                      # a heartbeat in between would be a good message and start the count again
    tampered = json.loads(addon.envelope("account_update", update(net_liq=444.0)))
    tampered["mac"] = "0" * 64
    addon.send_raw(json.dumps(tampered))
    addon.send_raw(addon.envelope("account_update", update(net_liq=555.0), enc=bytes(32)))    # a good mac over a ciphertext of another key
    time.sleep(0.3)
    assert (nt.bridge.cache.reading(FULL) or {}).get("net_liq") == 333.0 and nt.bridge.connected()     # two in a row: none of the rejected ones changed anything
    addon.send_raw(good)
    assert wait_for(lambda: addon.close_code == 4409)                                        # three in a row
    assert wait_for(lambda: not nt.bridge.connected())


def test_an_addon_that_connects_without_an_activation_asks_for_it_each_time_and_the_hourly_check_keeps_the_wait(nt):
    connect_addon(nt).close()
    assert wait_for(lambda: not nt.bridge.connected())
    nt.passes._forget(nt8_pass.ACTIVATION_ENTRY + "." + MID)                                 # a session and no activation in force
    assert nt.passes.current_activation(MID) is None
    nt.portal.mode = "no_membership"

    def posts() -> int:
        return len([c for c in nt.portal.calls if c[1] == "/api/hokma/nt8/activation"])

    before = posts()
    for turn in range(3):                                                                    # Connect pressed again: an action of the user, it asks again
        addon = reconnect(nt)
        assert wait_for(lambda: posts() - before == turn + 1)
        addon.close()
        assert wait_for(lambda: not nt.bridge.connected())
    assert nt.passes.next_attempt_at() is None and nt.passes.membership() == "no_membership"   # no_membership schedules no wait: nothing says "next attempt"
    nt.portal.mode = "limited"                                                               # a portal that limits does make the automatic asks wait
    addon = reconnect(nt)
    assert wait_for(lambda: posts() - before == 4) and nt.passes.next_attempt_at() is not None
    nt.loop.run(nt.bridge._activate(nt.bridge._sessions[nt.kid]))                           # what the hourly check does: it respects the wait
    assert posts() - before == 4
    addon.close()


def test_an_activation_the_addon_refuses_is_logged_by_its_code_and_does_not_end_the_session(nt, caplog):
    caplog.set_level(logging.INFO)
    refusing = Addon(nt.port, nt.token, now=nt.clock)
    refusing.refuse_activation = "wrong_machine"
    refusing.connect()
    nt.addons.append(refusing)
    assert wait_for(lambda: refusing.got("ready"))
    assert wait_for(lambda: any("refused the activation: wrong_machine" in r.getMessage() for r in caplog.records))
    assert nt.bridge.connected()


def test_status_gives_the_count_of_live_accounts_and_never_their_names_not_even_masked(nt):
    addon = connect_addon(nt)
    with_account(nt, addon)
    status = nt.bridge.status()
    assert status["accounts"] == 1 and [t["accounts"] for t in status["teams"]] == [1]
    assert "account_masks" not in status and all("account_masks" not in t for t in status["teams"])
    assert NAME not in json.dumps(status) and NAME[-4:] not in json.dumps(status["teams"])


def test_the_activation_claims_are_read_and_the_versions_are_refused_as_the_contract_says():
    good = nt8_pass.activation_of(VECTORS["activation"]["valid"])
    assert good is not None and good.exp - good.iat == 7 * 24 * 3600 and good.min_addon_version == "1.0.0"
    assert not good.refuses("1.0.0") and not good.refuses("2.3.4") and good.refuses("0.9.9") and good.refuses("garbage")
    assert nt8_pass.activation_of(VECTORS["activation"]["min_version_2"]).refuses("1.9.9")
    assert nt8_pass.activation_of(VECTORS["activation"]["blocked_1_0_0"]).refuses("1.0.0")
    assert not nt8_pass.activation_of(VECTORS["activation"]["blocked_1_0_0"]).refuses("1.0.1")
    assert nt8_pass.activation_of("not a jwt") is None


def test_the_portal_switching_the_addon_off_makes_hokma_send_revoke(nt):
    nt.portal.mode = "version_blocked"
    nt.clock.now += 2 * 24 * 3600                                                            # the saved activation is two days old: due
    addon = connect_addon(nt)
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


def test_hokma_sends_a_heartbeat_and_fifteen_seconds_of_silence_is_disconnected(nt):
    nt.bridge.silence = 1.0
    addon = connect_addon(nt)
    assert wait_for(lambda: len(addon.got("heartbeat")) >= 2, 5)
    assert nt.bridge.connected()
    addon.silent = True
    assert wait_for(lambda: not nt.bridge.connected(), 5)
    assert wait_for(lambda: addon.close_code == 4408, 5)


def test_the_accounts_are_created_once_and_a_reconnection_does_not_duplicate_them(nt):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME, "Live7788"))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 2)
    first = {row[1]: row for row in nt_rows(nt.db)}
    addon.close()
    assert wait_for(lambda: not nt.bridge.connected())
    again = reconnect(nt)
    again.send("accounts", accounts_msg(NAME, "Live7788"))
    assert wait_for(lambda: nt.bridge.cache.account_names() == [FULL, f"{TEAM} / Live7788"])
    rows = nt_rows(nt.db)
    assert sorted(r[0] for r in rows) == sorted(r[0] for r in first.values()) and len(rows) == 2
    assert sorted(r[3] for r in rows) == ["Live7788", "Sim101"]                              # the mask of a short name is the name itself (the column holds 16 characters)
    assert sorted(row[1] for row in rows) == ["Live7788", NAME]                              # the account is shown with its name in NinjaTrader (1.7.3: a name is not a secret)
    again.send("accounts", accounts_msg(NAME))                                               # the list changes: the other one is archived, not deleted

    def statuses():
        with nt.db.read() as u:
            return sorted(r["status"] for r in u.session.query("SELECT status FROM broker_accounts WHERE name IN (:a, :b)", {"a": NAME, "b": "Live7788"}))

    assert wait_for(lambda: statuses() == ["active", "archived"])


def test_an_account_update_gives_the_pnl_of_the_broker_with_the_subtraction_of_five(nt):
    addon = connect_addon(nt)
    local = with_account(nt, addon, fields={"net_liq": 99_300.0, "realized_pl": -500.0, "unrealized_pl": -200.0})
    addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": -200.0},
                                                         {"instrument": "AAPL", "qty_signed": -5, "avg_price": 190.5}]})
    assert wait_for(lambda: len(nt.bridge.cache.positions(FULL)) == 2)
    found = read_pnl(nt, local)
    assert isinstance(found, BrokerPnl) and found.source == "ninjatrader" and found.usable
    assert (found.equity_now, found.equity_start, found.day_pnl) == (99_300.0, 100_000.0, -700.0)         # start = 99300 + 500 + 200
    nq, aapl = found.positions
    assert (nq.symbol, nq.qty, nq.open_pl, nq.day_pl) == ("NQ 12-26", 1.0, -200.0, None)
    assert (aapl.qty, aapl.open_pl) == (-5.0, None)                                          # a field the AddOn leaves out is None, never 0
    assert nt.reader.board.view(local, "ninjatrader")["state"] == "ok"


@pytest.mark.parametrize("missing", ["net_liq", "realized_pl", "unrealized_pl"])
def test_a_field_the_addon_leaves_out_is_none_never_zero(nt, missing):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    body = update(net_liq=50_000.0, realized_pl=-10.0, unrealized_pl=-20.0)
    del body[missing]
    addon.send("account_update", body)
    assert wait_for(lambda: nt.bridge.cache.reading(FULL) is not None)
    assert nt.bridge.cache.reading(FULL)[missing] is None                                    # kept as None in the cache, not as 0
    found = pnl.ninjatrader_pnl(nt_rows(nt.db)[0][0], nt.bridge.cache.reading(FULL), [], "2026-12-06T00:00:00Z")
    assert found.equity_now == (None if missing == "net_liq" else 50_000.0)
    assert found.equity_start is None and found.day_pnl is None                              # with any of the three missing the day P&L is unknown
    assert not found.usable


def test_an_account_update_makes_the_reader_read_at_once(nt):
    addon = connect_addon(nt)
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
    addon = connect_addon(nt)
    local = with_account(nt, addon)
    assert read_pnl(nt, local) is not None
    addon.close()
    assert wait_for(lambda: pnl.latest_pnl(local) is None, 5)
    assert nt.reader.board.view(local, "ninjatrader")["state"] == "no_data"
    assert read_pnl(nt, local) is None                                                       # and reading again gives nothing while it is away


@pytest.fixture
def desk(nt, ready):
    """A desk whose only account is the NinjaTrader account of an AddOn that is connected, with its orders switched on."""
    addon = connect_addon(nt)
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
            assert raised.value.code == external.UNAVAILABLE and raised.value.detail == nt8_bridge.DISCONNECTED_TEXT
        assert broker.balance(desk.local).equity is None


def test_a_loss_restriction_is_accepted_for_ninjatrader_blocks_an_opening_at_the_cap_and_lets_the_close_through(desk):
    account_rules.set_rule(desk.r.desk_id, desk.local, "daily_loss", 500, OWNER, mode="restriction", on_trip="block_entries", db=desk.nt.db)    # A12: it is accepted now
    addon = desk.addon
    addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": -100.0}]})
    addon.send("account_update", update(net_liq=99_800.0, realized_pl=-100.0, unrealized_pl=-100.0))                  # -200 today, under the cap of 500
    assert wait_for(lambda: (desk.nt.bridge.cache.reading(FULL) or {}).get("net_liq") == 99_800.0 and desk.nt.bridge.cache.positions(FULL))
    read_pnl(desk.nt, desk.local)

    def check(**kw):
        return prefilter.run(desk.r.desk_id, proposal(desk.r, **kw), db=desk.nt.db, skip=("monitor",))

    def code(result):
        return None if result.blocked_by is None else (result.blocked_by.guard, result.blocked_by.code)

    assert code(check(side="buy", qty="1")) != ("live_loss", "day_loss_reached")
    addon.send("account_update", update(net_liq=99_300.0, realized_pl=-500.0, unrealized_pl=-200.0))                  # -700 today: over the cap
    assert wait_for(lambda: (desk.nt.bridge.cache.reading(FULL) or {}).get("net_liq") == 99_300.0)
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


def test_a_new_activation_is_given_to_the_addon_when_the_one_in_force_is_a_day_old(nt):
    nt.bridge.check = 0.2
    addon = connect_addon(nt)
    assert wait_for(lambda: len(addon.got("activation")) == 1)
    asks = nt.portal.asks
    nt.clock.now += 25 * 3600
    assert wait_for(lambda: len(addon.got("activation")) >= 2 and nt.portal.asks == asks + 1, 8)
    assert nt.bridge.connected() and addon.alive


def test_no_log_error_or_answer_has_the_activation_the_token_or_the_session_key(nt, caplog):
    caplog.set_level(logging.DEBUG)
    addon = connect_addon(nt)
    local = with_account(nt, addon)
    addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": 5.0}]})
    addon.send("order", {"account": NAME, "order_id": "o1", "instrument": "NQ 12-26", "side": "buy", "type": "market", "qty": 1, "filled": 1, "avg_price": 21000.0, "state": "filled"})
    addon.send("execution", {"account": NAME, "exec_id": "e1", "order_id": "o1", "instrument": "NQ 12-26", "side": "buy", "qty": 1, "price": 21000.0, "time": 1})
    assert wait_for(lambda: nt.bridge.cache.order(FULL, "o1") is not None and nt.bridge.cache.executions(FULL, "o1"))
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
    secrets = [VECTORS["activation"]["valid"], nt.token, addon.tk.hex(), addon.enc.hex(), addon.mac_key.hex(), addon.enc_in.hex(), addon.mac_in.hex(), SECRET_PASSWORD, "member@example.com", "access-", "refresh-"]
    text = "\n".join(r.getMessage() for r in caplog.records) + "\n" + "\n".join(shown)
    for secret in secrets:
        assert secret not in text, secret
    assert NAME in text                                                                      # the name of the account is shown as NinjaTrader names it (1.7.3)


# ---------------------------------------------------------------------------------------------------- Hokma 1.7.1: one token, one NinjaTrader; the activation at connect

OTHER = "e" * 64
PLACE = {"instrument": "ES 03-27", "side": "buy", "type": "market", "qty": 1, "tif": "day", "client_tag": "t"}


def test_a_token_is_tied_to_the_machine_id_of_the_first_ninjatrader_that_completes_the_handshake(nt):
    assert "mid" not in nt.bridge.tokens.get(nt.kid)                                          # an entry without a machine (new, or from before 1.7.1)
    connect_addon(nt)
    entry = nt.bridge.tokens.get(nt.kid)
    assert entry["mid"] == MID and entry["bound_at"]
    assert MID not in json.dumps(nt.bridge.tokens.list())                                     # the card never gets it


def test_the_same_token_in_another_ninjatrader_is_refused_with_in_use_and_the_first_one_is_not_touched(nt):                         # criterion 5
    a = connect_addon(nt)
    a.send("accounts", accounts_msg(NAME, "Live7788"))
    assert wait_for(lambda: len(nt.bridge.cache.account_names()) == 2)
    b = Addon(nt.port, nt.token, now=nt.clock, mid=OTHER).connect()                          # another machine id, the same token
    nt.addons.append(b)
    assert wait_for(lambda: b.close_code is not None)
    assert b.got("token_end")[0]["body"] == {"reason": "in_use"}                              # inside its encrypted session
    assert b.close_code == nt8_bridge.CLOSE_IN_USE == 4002 and b.close_code != nt8_bridge.CLOSE_REPLACED and b.close_reason == "in_use"
    assert not b.got("ready") and not b.got("activation")
    assert a.alive and a.close_code is None and nt.bridge.connected()                         # the first one was not closed
    assert not a.got("token_end")
    assert sorted(nt.bridge.cache.account_names()) == sorted([FULL, "NinjaTrader 1 / Live7788"])      # nor did it lose its accounts
    assert nt.bridge.tokens.get(nt.kid)["mid"] == MID and [t["connected"] for t in nt.bridge.teams()] == [True]
    answer = nt.bridge.command("place", {"account": FULL, **PLACE})                           # an order to A works after the attempt of B
    assert answer["t"] == "ack" and answer["order_id"] == "ord1" and len(a.commands) == 1 and not b.commands


def test_an_order_waiting_for_its_ack_is_not_lost_when_another_ninjatrader_tries_the_token(nt):
    a = connect_addon(nt)
    a.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: nt.bridge.cache.account_names() == [FULL])
    a.mute = True                                                                             # A takes the order and answers it later
    result: dict = {}
    worker = threading.Thread(target=lambda: result.update(nt.bridge.command("place", {"account": FULL, **PLACE}, wait=4.0)), daemon=True)
    worker.start()
    assert wait_for(lambda: len(a.commands) == 1)
    b = Addon(nt.port, nt.token, now=nt.clock, mid=OTHER).connect()
    nt.addons.append(b)
    assert wait_for(lambda: b.close_code == 4002)
    a.reply("place", a.commands[0])
    worker.join(5)
    assert result.get("t") == "ack" and a.alive


def test_the_same_machine_reconnecting_comes_back_by_itself_without_a_refusal(nt):                                                    # criterion 6
    first = connect_addon(nt)
    first.close()                                                                             # NinjaTrader closed and opened again
    assert wait_for(lambda: not nt.bridge.connected())
    again = connect_addon(nt)
    assert again.alive and again.close_code is None and not again.got("token_end") and nt.bridge.connected()
    third = connect_addon(nt)                                                                 # the same machine while the old session is still there: it replaces it
    assert wait_for(lambda: again.close_code == 4000) and third.alive and not third.got("token_end")
    assert again.got("token_end")[0]["body"] == {"reason": "replaced"} and nt.bridge.tokens.get(nt.kid)["mid"] == MID


def test_revoking_frees_the_machine_and_a_new_token_connects_the_other_ninjatrader(nt):                                             # criterion 7
    a = connect_addon(nt)
    started = time.monotonic()
    assert nt.loop.run(nt.bridge.revoke(nt.kid)) is True
    assert wait_for(lambda: a.close_code == 4001, 2) and time.monotonic() - started < 2
    assert a.got("token_end")[0]["body"] == {"reason": "revoked"} and not nt.bridge.connected()
    assert nt.bridge.tokens.get(nt.kid) is None and MID not in (nt.keys.get(nt8_bridge.TOKENS_ENTRY) or "")      # the entry went with its machine id
    _kid2, token2 = new_team(nt, "Second")
    b = connect_addon(nt, token=token2, mid=OTHER)
    assert b.alive and nt.bridge.connected()
    _kid3, token3 = new_team(nt, "Third")                                                      # a new token is tied to the first NinjaTrader that uses it, whichever it is
    c = connect_addon(nt, token=token3, mid=MID)
    assert c.alive and nt.bridge.tokens.get(_kid3)["mid"] == MID


def test_an_addon_older_than_2_0_2_is_closed_with_actualiza_once_and_nothing_is_tied_or_asked(nt):                                  # criterion 11
    asks = nt.portal.asks
    old = Addon(nt.port, nt.token, now=nt.clock, version="2.0.0").connect()                  # the AddOn of Hokma 1.7.0
    nt.addons.append(old)
    assert wait_for(lambda: old.close_code == 4412) and old.close_reason == "actualiza"
    assert not old.got("ready") and not nt.bridge.connected()                                  # one close: Hokma does not answer anything else
    assert nt.bridge.status()["outdated"] is True and nt.portal.asks == asks
    assert "mid" not in nt.bridge.tokens.get(nt.kid)                                          # an AddOn that must update does not take the token
    fresh = connect_addon(nt)                                                                 # after updating, it connects and the card stops saying "update"
    assert fresh.alive and nt.bridge.status()["outdated"] is False
    for version in ("1.0.0", "2.0.0", "2.0.1", "1.9.9"):
        assert nt8_bridge.version_tuple(version) < nt8_bridge.MIN_ADDON_VERSION
    assert nt8_bridge.version_tuple("2.0.2") >= nt8_bridge.MIN_ADDON_VERSION and nt8_bridge.version_tuple("2.1.0") >= nt8_bridge.MIN_ADDON_VERSION


def test_the_activation_is_asked_when_the_handshake_completes_even_in_a_wait_and_never_without_a_machine_id(nt, caplog):         # criterion 8
    caplog.set_level(logging.DEBUG)
    nt.passes._forget(nt8_pass.ACTIVATION_ENTRY + "." + MID)                                 # Hokma just opened: a session, a membership, no activation saved
    nt.portal.mode = "limited"
    with pytest.raises(nt8_pass.PortalError):
        nt.passes.ensure_activation(force=True)                                              # an earlier failed ask left a wait
    nt.portal.mode = "ok"
    assert nt.passes.next_attempt_at() is not None and nt.passes.current_activation(MID) is None
    nt.passes._machine, nt.passes._mid = None, None                                          # no AddOn has said its machine id
    asks = nt.portal.asks
    with pytest.raises(nt8_pass.PortalError) as raised:
        nt.passes.ensure_activation(force=True)
    assert raised.value.code == "machine_id_unavailable" and nt.portal.asks == asks          # nothing is asked without a machine id
    started = time.monotonic()
    addon = connect_addon(nt)                                                                 # Connect is pressed
    assert wait_for(lambda: len(addon.got("activation")) == 1, 10) and time.monotonic() - started < 10
    assert nt.portal.asks == asks + 1 and nt.passes.current_activation(MID) is not None      # asked at that moment, handed over in the same session
    assert addon.got("activation")[0]["body"]["token"] == VECTORS["activation"]["valid"]
    assert nt.passes.membership() == "active" and nt.passes.next_attempt_at() is None
    assert all(call[3]["machineId"] == MID for call in nt.portal.calls if call[1] == "/api/hokma/nt8/activation")
    assert "machine_id_unavailable" not in caplog.text and "next_attempt" not in caplog.text


def test_the_live_accounts_of_a_session_follow_the_accounts_message_and_the_status_counts_them(nt):                                 # criterion 4, Hokma side
    a = connect_addon(nt)
    base = ["Sim101", "Demo1", "Fund1"]
    a.send("accounts", accounts_msg(*base))
    assert wait_for(lambda: nt.bridge.status()["accounts"] == 3)
    a.send("accounts", accounts_msg(*base, "Apex1", "Apex2"))                                 # a connection went to Connected: its accounts join
    assert wait_for(lambda: nt.bridge.status()["accounts"] == 5, 5)
    assert nt.bridge.teams()[0]["accounts"] == 5
    a.send("accounts", accounts_msg(*base))                                                   # and it left Connected: back to 3
    assert wait_for(lambda: nt.bridge.status()["accounts"] == 3, 5)
    assert sorted(nt.bridge.cache.account_names()) == sorted(f"{TEAM} / {n}" for n in base)


def test_the_count_of_the_card_is_the_sum_of_the_connected_pcs_only(nt):
    _kid2, token2 = new_team(nt, "Parallels")
    a, b = connect_addon(nt), connect_addon(nt, token=token2, mid=OTHER)
    a.send("accounts", accounts_msg("Sim101", "Demo1", "Fund1"))
    b.send("accounts", accounts_msg("Sim101", "Live1"))
    assert wait_for(lambda: nt.bridge.status()["accounts"] == 5)
    b.close()
    assert wait_for(lambda: nt.bridge.status()["accounts"] == 3)


# ---------------------------------------------------------------------------------------------------- Hokma 1.7.2: one notice, only when NinjaTrader FALLS


def _notices(nt) -> list[str]:
    notes: list[str] = []
    nt.reader._notify = notes.append
    return notes


def _grace_passes(nt) -> None:
    now = nt.reader._clock()
    nt.reader._clock = lambda: now + pnl.NT8_GRACE + 1
    nt.reader._nt8_check()


def test_hokma_starts_without_ninjatrader_and_it_never_connects_is_zero_notices(nt):
    notes = _notices(nt)
    for _ in range(3):
        nt.reader._nt8_check()
    _grace_passes(nt)
    assert notes == [] and nt.reader._nt8_down is None


def test_a_clean_close_of_the_addon_arms_nothing(nt):
    notes = _notices(nt)
    addon = connect_addon(nt)
    addon.close()                                                          # the close frame, as the Desconectar button or NinjaTrader closing send it
    assert wait_for(lambda: not nt.bridge.connected(), 5)
    assert wait_for(lambda: nt.reader._nt8_down is None, 1) and not nt.reader._nt8_told
    _grace_passes(nt)
    assert notes == []


@pytest.mark.parametrize("code, abrupt", [(1006, True), (1000, False), (1005, False), (1001, False), (4001, False)])
def test_only_a_close_with_no_frame_marks_the_session_as_fallen(nt, code, abrupt):
    """The socket of the AddOn ends: WsClosed(1006) is "it just went away"; any close frame (1000 Desconectar, 1005 empty frame of NinjaTrader closing) is on purpose."""
    class Gone:
        async def recv(self):
            raise nt8_bridge.nt8_ws.WsClosed(code, "")

    session = SimpleNamespace(ws=Gone(), closed=False, abrupt=False, last_rx=0.0, last_tx=0.0, kid="k")
    nt.loop.run(nt.bridge._run(session))
    assert session.abrupt is abrupt


def test_an_abrupt_fall_arms_the_one_notice_and_a_clean_one_does_not(nt):
    notes = _notices(nt)
    pnl.lose_kind("ninjatrader", nt.db, notify=False)
    _grace_passes(nt)
    assert notes == [] and nt.reader._nt8_down is None
    pnl.lose_kind("ninjatrader", nt.db, notify=True)
    nt.reader._nt8_check()
    assert notes == []                                                     # inside the grace
    _grace_passes(nt)
    _grace_passes(nt)
    assert len(notes) == 1


def test_an_addon_that_goes_silent_is_a_fall_and_a_revoked_token_is_not(nt):
    notes = _notices(nt)
    nt.bridge.silence = 1.0
    addon = connect_addon(nt)
    addon.silent = True
    assert wait_for(lambda: not nt.bridge.connected(), 5)
    assert wait_for(lambda: nt.reader._nt8_down is not None, 5)
    _grace_passes(nt)
    assert len(notes) == 1
