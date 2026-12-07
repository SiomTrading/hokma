"""Pieces shared by the tests of the NinjaTrader 8 bridge (SPEC-038): the vectors of the wire contract, a fake portal, a real server of the socket on a
thread and an AddOn simulated in Python that speaks nt8-addon/PROTOCOL.md (v2) with its own code (it does not use the functions of the bridge for the
crypto: what the bridge does is checked against it)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import queue
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from hokma.core.origin import LocalOnlyMiddleware, hosts_for_port

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "nt8-addon" / "vectors" / "nt8_vectors_v2.json").read_text(encoding="utf-8"))
MID = VECTORS["machine_id"]["expected"]
NOW = VECTORS["now_ms"] / 1000.0
NAME = "Sim101"                                      # an account of NinjaTrader: its mask is the last four characters, "m101"


def H(key: bytes, *parts: str) -> str:
    return hmac.new(key, "\n".join(parts).encode(), hashlib.sha256).hexdigest()


def HB(key: bytes, *parts: str) -> bytes:
    return hmac.new(key, "\n".join(parts).encode(), hashlib.sha256).digest()


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def wait_for(predicate, timeout: float = 5.0, step: float = 0.02) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


class Portal:
    """The SiomTrading portal as far as Hokma uses it: sign in, refresh (rotating the cookie) and the activation. `mode` changes what the activation says."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self.cookie = "refresh-0"
        self.n = 0
        self.mode = "ok"
        self.activation = VECTORS["activation"]["valid"]
        self.asks = 0
        self.retry_after: str | None = None          # the Retry-After the portal adds to its refusals

    def _answer(self, status: int, body: dict | None = None, cookie: str | None = None):
        headers = [("Content-Type", "application/json")]
        if self.retry_after is not None and status in (403, 429, 503):
            headers.append(("Retry-After", self.retry_after))
        if cookie:
            headers.append(("Set-Cookie", f"refreshToken={cookie}; Max-Age=2592000; Path=/api/auth; HttpOnly; Secure; SameSite=Strict"))
        return status, headers, json.dumps(body or {}).encode()

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None):
        path = "/" + url.split("//", 1)[1].split("/", 1)[1]
        data = json.loads(body) if body else None
        self.calls.append((method, path, dict(headers), data))
        if self.mode == "down":
            raise OSError("URLError")
        if path == "/api/auth/login":
            if data.get("password") != "secret-pw":
                return self._answer(401, {"message": "no"})
            self.n += 1
            self.cookie = f"refresh-{self.n}"
            return self._answer(200, {"accessToken": f"access-{self.n}", "user": {"id": 1234}}, self.cookie)
        if path == "/api/auth/refresh":
            if headers.get("Cookie") != f"refreshToken={self.cookie}":
                return self._answer(401, {"message": "no"})
            self.n += 1
            self.cookie = f"refresh-{self.n}"
            return self._answer(200, {"accessToken": f"access-{self.n}", "user": {"id": 1234}}, self.cookie)
        if path == "/api/hokma/nt8/activation":
            self.asks += 1
            if not headers.get("Authorization", "").startswith("Bearer access-"):
                return self._answer(401)
            assert data["machineId"] == MID and isinstance(data["addonVersion"], str)
            if self.mode == "no_membership":
                return self._answer(403, {"error": "no_membership"})
            if self.mode == "version_blocked":
                return self._answer(403, {"error": "version_blocked", "minAddonVersion": "1.2.0"})
            if self.mode == "revoked":
                return self._answer(403, {"error": "revoked"})
            if self.mode == "limited":
                return self._answer(429, {"error": "too_many"})
            if self.mode == "unavailable":
                return self._answer(503, {"error": "hokma_activation_unavailable"})
            return self._answer(200, {"activation": self.activation, "expiresIn": 604800, "expiresAt": "2027-01-06T00:00:00Z", "minAddonVersion": "1.0.0"})
        return self._answer(404)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Server:
    """The router of the bridge behind the local only guard, served by uvicorn on a thread: a real socket for the simulated AddOn."""

    def __init__(self, router) -> None:
        self.port = free_port()
        app = FastAPI()
        app.state.allowed_hosts = hosts_for_port(self.port, "hokma.localhost")
        app.add_middleware(LocalOnlyMiddleware)
        app.include_router(router)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning", lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        assert wait_for(lambda: self.server.started, 10)
        return self

    def __exit__(self, *_exc) -> None:
        self.server.should_exit = True
        self.thread.join(10)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/api/nt8/ws"


class Addon:
    """An AddOn of NinjaTrader 8 in Python. `connect` does the whole handshake (the pairing when it has no pair); after `ready` a thread reads what Hokma
    sends, checks it, answers the commands and keeps the heartbeat. Everything Hokma sent is in `inbox`."""

    def __init__(self, url: str, *, mid: str = MID, version: str = "1.0.0", pair: tuple[str, bytes] | None = None, now: Any = None) -> None:
        self.url, self.mid, self.version, self.pair = url, mid, version, pair
        self.now = now or (lambda: NOW)
        self.ws = None
        self.session_key = b""
        self.seq_out = 0
        self.last_seq_in = 0
        self.inbox: list[dict[str, Any]] = []
        self.commands: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.mute = False                     # True: commands get no answer
        self.silent = False                   # True: no heartbeat
        self.license = "licensed"
        self.refuse_activation: str | None = None
        self.alive = False
        self.close_code: int | None = None
        self.nonce_a = uuid.uuid4().hex
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.order_no = 0

    # ---- plain frames ----

    def plain_send(self, t: str, body: dict) -> None:
        self.ws.send(json.dumps({"t": t, "body": body}))

    def plain_recv(self, timeout: float = 5.0) -> dict:
        return json.loads(self.ws.recv(timeout=timeout))

    def pub(self) -> bytes:
        return self.private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)

    def hello(self) -> None:
        body = {"proto": 2, "addon_version": self.version, "mid": self.mid, "nonce": self.nonce_a, "paired": self.pair is not None}
        if self.pair is None:
            body["pub"] = base64.b64encode(self.pub()).decode()
        else:
            body["pair_id"] = self.pair[0]
        self.plain_send("hello", body)

    def pair_a5(self, code: str, rehello: bool = True) -> dict | None:
        """The AddOn side of the pairing (contract A5), with its own computation: read the offer, prove the code FIRST, check the proof of Hokma, keep the pair.
        Returns the frame of Hokma when it is not pair_ok (pair_fail)."""
        offer = self.plain_recv()
        assert offer["t"] == "pair_offer" and set(offer["body"]) == {"pub"}              # an offer is a public key and nothing else
        pub_h = base64.b64decode(offer["body"]["pub"])
        shared = self.private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_h))
        secret = hashlib.sha256(shared).digest()
        salt = ("hokma-pair-v2\n" + self.nonce_a + "\n" + self.pub().hex() + "\n" + pub_h.hex()).encode()
        k = hmac.new(secret, hashlib.pbkdf2_hmac("sha256", code.encode(), salt, 200000, 32), hashlib.sha256).digest()
        self.plain_send("pair_begin", {"confirm": H(k, "hokma-pair-a", self.pub().hex(), pub_h.hex(), self.nonce_a)})
        reply = self.plain_recv()
        if reply["t"] != "pair_ok":
            return reply
        assert hmac.compare_digest(reply["body"]["confirm"], H(k, "hokma-pair-h", self.pub().hex(), pub_h.hex(), self.nonce_a)), "Hokma did not prove the code"
        pair_id = reply["body"]["pair_id"]
        self.pair = (pair_id, HB(k, "hokma-pair-key", self.mid, pair_id))
        if rehello:                                    # the AddOn of C# goes on in the same connection with a new hello, now as a paired AddOn
            self.nonce_a = uuid.uuid4().hex
            self.hello()
        return None

    def connect(self, *, handshake: bool = True) -> "Addon":
        self._cm = connect(self.url, open_timeout=5, max_size=None)
        self.ws = self._cm.__enter__()
        if handshake:
            self.hello()
        return self

    def authenticate(self) -> None:
        """After the pair: read auth, check its proof, answer auth_ok, read ready."""
        auth = self.plain_recv()
        assert auth["t"] == "auth"
        nonce_h = auth["body"]["nonce"]
        pair_key = self.pair[1]
        assert hmac.compare_digest(auth["body"]["proof"], H(pair_key, "hokma-auth-h", self.mid, self.nonce_a, nonce_h))
        self.session_key = HB(pair_key, "hokma-session", self.nonce_a, nonce_h)
        self.plain_send("auth_ok", {"proof": H(pair_key, "hokma-auth-a", self.mid, self.nonce_a, nonce_h), "session_id": str(uuid.uuid4()), "license": self.license})
        self.alive = True
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._beats, daemon=True).start()

    # ---- signed envelopes ----

    def mac(self, t: str, i: str, seq: int, ts: int, body: str) -> str:
        return H(self.session_key, t, i, str(seq), str(ts), body)

    def envelope(self, t: str, body: Any, *, seq: int | None = None, ts: int | None = None, mac: str | None = None) -> str:
        with self.lock:
            if seq is None:
                self.seq_out += 1
                seq = self.seq_out
        text = json.dumps(body, separators=(",", ":"))
        msg_id, ts = str(uuid.uuid4()), int(self.now() * 1000) if ts is None else ts
        return json.dumps({"t": t, "id": msg_id, "seq": seq, "ts": ts, "body": text, "mac": mac or self.mac(t, msg_id, seq, ts, text)})

    def send(self, t: str, body: Any) -> None:
        raw = self.envelope(t, body)
        with self.lock:
            self.ws.send(raw)

    def send_raw(self, raw: str) -> None:
        with self.lock:
            self.ws.send(raw)

    def _reader(self) -> None:
        try:
            while self.alive:
                raw = self.ws.recv()
                env = json.loads(raw)
                assert hmac.compare_digest(self.mac(env["t"], env["id"], env["seq"], env["ts"], env["body"]), env["mac"]), "Hokma sent a bad mac"
                assert env["seq"] > self.last_seq_in, "Hokma repeated a seq"
                self.last_seq_in = env["seq"]
                body = json.loads(env["body"])
                with self.lock:
                    self.inbox.append({"t": env["t"], "body": body})
                self._answer(env["t"], body)
        except ConnectionClosed as closed:
            self.close_code = closed.rcvd.code if closed.rcvd else None
        finally:
            self.alive = False

    def _answer(self, t: str, body: Any) -> None:
        if t == "activation":
            if self.refuse_activation:
                self.send("reject", {"cmd_id": "activation", "code": "activation_refused", "detail": self.refuse_activation})
            else:
                self.send("ack", {"cmd_id": "activation"})
        elif t == "revoke":
            self.send("ack", {"cmd_id": "revoke"})
        elif t in ("place", "modify", "cancel", "flatten"):
            with self.lock:
                self.commands.append({"t": t, **body})
            if self.mute:
                return
            self.reply(t, body)

    def reply(self, t: str, body: dict) -> None:
        """What a working AddOn does with a command."""
        if t == "place":
            self.order_no += 1
            order_id = f"ord{self.order_no}"
            self.send("ack", {"cmd_id": body["cmd_id"], "order_id": order_id})
            self.send("order", {"account": body["account"], "order_id": order_id, "client_tag": body["client_tag"], "instrument": body["instrument"],
                                "side": body["side"], "type": body["type"], "qty": body["qty"], "filled": 0, "tif": body["tif"], "state": "working"})
        else:
            self.send("ack", {"cmd_id": body["cmd_id"]})

    def _beats(self) -> None:
        while self.alive:
            time.sleep(0.25)
            if not self.silent and self.alive:
                try:
                    self.send("heartbeat", {})
                except Exception:                                      # noqa: BLE001
                    return

    def got(self, t: str) -> list[dict]:
        with self.lock:
            return [m for m in self.inbox if m["t"] == t]

    def close(self) -> None:
        self.alive = False
        try:
            self.ws.close()
            self._cm.__exit__(None, None, None)
        except Exception:                                              # noqa: BLE001
            pass
