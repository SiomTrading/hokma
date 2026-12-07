"""Who is on the other end of the AddOn socket (hokma.broker.nt8_peer) and the pairing routes of the card (hokma.broker.nt8_pair_api)."""
from __future__ import annotations

import socket
import struct

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hokma.broker import nt8_bridge, nt8_peer
from hokma.broker.nt8_bridge import Nt8Bridge
from hokma.broker.nt8_pair_api import router as pair_router
from hokma.rpc.ws import SESSION_TOKEN

LOOP = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]
OTHER = struct.unpack("<I", socket.inet_aton("10.0.0.5"))[0]


def row(local_port: int, remote_port: int, pid: int, *, local=LOOP, remote=LOOP, state: int = 5) -> bytes:
    """A MIB_TCPROW_OWNER_PID: the ports are in network byte order in the low 16 bits of their DWORD."""
    return struct.pack("<6I", state, local, socket.htons(local_port), remote, socket.htons(remote_port), pid)


def table(*rows: bytes) -> bytes:
    return struct.pack("<I", len(rows)) + b"".join(rows)


def test_the_owner_of_the_client_end_is_found_by_the_two_ports():
    rows = table(row(8765, 51000, 111), row(51000, 8765, 222), row(52000, 8765, 333), row(51000, 9999, 444))
    assert nt8_peer.owning_pid(rows, 51000, 8765) == 222                      # the row whose local end is the client, not the server's own row
    assert nt8_peer.owning_pid(rows, 52000, 8765) == 333
    assert nt8_peer.owning_pid(rows, 53000, 8765) is None
    assert nt8_peer.owning_pid(table(row(51000, 8765, 5, remote=OTHER)), 51000, 8765) is None          # not a loopback connection
    assert nt8_peer.owning_pid(table(row(51000, 8765, 5), row(51000, 8765, 6)), 51000, 8765) is None   # two owners for one connection: not trusted
    assert nt8_peer.owning_pid(b"", 1, 2) is None and nt8_peer.owning_pid(struct.pack("<I", 9), 1, 2) is None        # a table that lies about its size


@pytest.mark.parametrize("path,expected", [(r"C:\Program Files\NinjaTrader 8\bin64\NinjaTrader.exe", True), (r"c:\x\ninjatrader.EXE", True),
                                           (r"C:\x\NinjaTrader.exe.bak", False), (r"C:\x\notninjatrader.exe", False), ("", False)])
def test_only_the_executable_of_ninjatrader_counts(path, expected):
    assert nt8_peer.is_ninjatrader(path) is expected


def test_a_client_is_trusted_only_when_it_is_ninjatrader_of_the_same_user_on_the_loopback():
    tab = lambda: table(row(51000, 8765, 4242))                               # noqa: E731
    good = dict(table=tab, image=lambda pid: r"C:\NT8\NinjaTrader.exe", sid=lambda pid: "S-1-5-21-1", own_sid=lambda: "S-1-5-21-1")
    assert nt8_peer.verify_client("127.0.0.1", 51000, 8765, **good) is True
    assert nt8_peer.verify_client("127.0.0.1", 51001, 8765, **good) is False                                  # no such connection
    assert nt8_peer.verify_client("192.168.1.9", 51000, 8765, **good) is False                                 # not the loopback
    assert nt8_peer.verify_client("127.0.0.1", 51000, 8765, **{**good, "image": lambda pid: r"C:\x\python.exe"}) is False
    assert nt8_peer.verify_client("127.0.0.1", 51000, 8765, **{**good, "sid": lambda pid: "S-1-5-21-2"}) is False   # another Windows user
    broken = {**good, "image": lambda pid: (_ for _ in ()).throw(OSError("denied"))}
    assert nt8_peer.verify_client("127.0.0.1", 51000, 8765, **broken) is False                                # what cannot be worked out is a no


def test_outside_windows_the_default_answer_is_no():
    import sys

    if sys.platform != "win32":
        assert nt8_peer.verify_client("127.0.0.1", 51000, 8765) is False


# ---------------------------------------------------------------------------------------------------- the routes of the card


@pytest.fixture
def card():
    bridge = Nt8Bridge(object(), object())
    nt8_bridge.set_bridge(bridge)
    app = FastAPI()
    app.include_router(pair_router)
    yield TestClient(app), bridge
    nt8_bridge.set_bridge(None)


AUTH = {"X-Hokma-Token": SESSION_TOKEN}


def test_every_route_needs_the_session_token(card):
    client, _bridge = card
    for method, path in (("post", "/api/nt8/pair/start"), ("get", "/api/nt8/pair"), ("post", "/api/nt8/pair/confirm"), ("post", "/api/nt8/pair/reject"),
                         ("post", "/api/nt8/pair/cancel")):
        assert getattr(client, method)(path).status_code == 401
        assert getattr(client, method)(path, headers={"X-Hokma-Token": "wrong"}).status_code == 401
    assert client.get("/api/nt8/pair?token=" + SESSION_TOKEN).status_code == 200


def test_the_owner_starts_a_pairing_sees_the_state_and_cancels_it(card):
    client, bridge = card
    idle = client.get("/api/nt8/pair", headers=AUTH).json()
    assert idle == {"state": "idle", "code": None, "fingerprint": None, "expires_in": None, "result": None, "detail": None}
    started = client.post("/api/nt8/pair/start", headers=AUTH).json()
    assert len(started["code"]) == 8 and started["expires_in"] == 300
    waiting = client.get("/api/nt8/pair", headers=AUTH).json()
    assert waiting["state"] == "waiting_addon" and waiting["code"] == started["code"] and waiting["fingerprint"] is None and 0 < waiting["expires_in"] <= 300
    assert client.post("/api/nt8/pair/cancel", headers=AUTH).json() == {"status": "ok"}
    done = client.get("/api/nt8/pair", headers=AUTH).json()
    assert done["state"] == "idle" and done["code"] is None and done["result"] == "cancelled"
    assert bridge.pair_state()["state"] == "idle"


def test_confirm_and_reject_need_an_addon_that_is_waiting(card):
    client, bridge = card
    for path in ("/api/nt8/pair/confirm", "/api/nt8/pair/reject"):
        answer = client.post(path, headers=AUTH, json={"fingerprint": "AAAA-BBBB-CCCC"})
        assert answer.status_code == 409 and answer.json()["detail"]["code"] == "no_request"
    assert client.post("/api/nt8/pair/confirm", headers=AUTH).status_code == 400                    # confirming says WHICH fingerprint
    assert client.post("/api/nt8/pair/confirm", headers=AUTH, json={"fingerprint": 5}).status_code == 400
    client.post("/api/nt8/pair/start", headers=AUTH)
    assert client.post("/api/nt8/pair/confirm", headers=AUTH, json={"fingerprint": "AAAA-BBBB-CCCC"}).status_code == 409        # a code with no AddOn yet
    verdict, epoch, owner = bridge._pair_claim()                                                    # an AddOn asked to pair
    assert bridge._pair_set(epoch, "verifying", by=owner, state="confirm", fp="AAAA-BBBB-CCCC", decision=None)
    assert client.get("/api/nt8/pair", headers=AUTH).json()["fingerprint"] == "AAAA-BBBB-CCCC"
    wrong = client.post("/api/nt8/pair/confirm", headers=AUTH, json={"fingerprint": "DDDD-EEEE-FFFF"})
    assert wrong.status_code == 409 and wrong.json()["detail"]["code"] == "fingerprint_mismatch"      # the screen was showing another AddOn
    assert bridge._pair["decision"] is None
    assert client.post("/api/nt8/pair/confirm", headers=AUTH, json={"fingerprint": "AAAA-BBBB-CCCC"}).json() == {"status": "ok"}
    assert bridge._pair["decision"] == {"verdict": "confirm", "owner": owner, "fp": "AAAA-BBBB-CCCC"}
    assert client.post("/api/nt8/pair/reject", headers=AUTH).status_code == 409                      # one answer per request


def test_the_card_state_route_gives_the_states_of_the_card_and_never_a_secret(card):
    client, bridge = card
    assert client.get("/api/nt8/pair/state").status_code == 401
    idle = client.get("/api/nt8/pair/state", headers=AUTH).json()
    assert idle["state"] == "idle" and idle["code"] is None and idle["fingerprint"] is None and idle["expires_in"] is None and idle["reason"] is None
    started = client.post("/api/nt8/pair/start", headers=AUTH).json()
    assert started["state"] == "waiting_addon" and len(started["code"]) == 8 and started["expires_in"] == 300
    waiting = client.get("/api/nt8/pair/state", headers=AUTH).json()
    assert waiting["state"] == "waiting_addon" and waiting["code"] == started["code"] and 0 < waiting["expires_in"] <= 300
    _verdict, epoch, owner = bridge._pair_claim()
    bridge._pair_set(epoch, "verifying", by=owner, state="confirm", fp="AAAA-BBBB-CCCC", decision=None)
    assert client.get("/api/nt8/pair/state", headers=AUTH).json()["state"] == "confirm"
    assert client.post("/api/nt8/pair/reject", headers=AUTH, json={"fingerprint": "AAAA-BBBB-CCCC"}).json() == {"status": "ok"}
    bridge._pair_set(epoch, "confirm", by=owner, state="offered")
    assert client.get("/api/nt8/pair/state", headers=AUTH).json()["state"] == "waiting_proof"
    client.post("/api/nt8/pair/cancel", headers=AUTH)
    failed = client.get("/api/nt8/pair/state", headers=AUTH).json()
    assert failed["state"] == "failed" and failed["reason"] == "cancelled" and failed["code"] is None
