"""Pieces shared by the tests of the NinjaTrader 8 bridge (SPEC-041): the vectors of the wire contract, a fake portal, a loop on a thread that runs the real
server of the AddOn port and an AddOn simulated in Python that speaks nt8-addon/PROTOCOL.md (v3) with its own code (it does not use the functions of the bridge
for the crypto: what the bridge does is checked against it)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import padding as block_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "nt8-addon" / "vectors" / "nt8_vectors_v3.json").read_text(encoding="utf-8"))
MID = VECTORS["machine_id"]["expected"]
NOW = VECTORS["now_ms"] / 1000.0
NAME = "Sim101"                                      # an account of NinjaTrader: its mask is the last four characters, "m101"
TEAM = "NinjaTrader 1"                               # the name of the team (token) of the first AddOn
FULL = f"{TEAM} / {NAME}"                            # how Hokma names that account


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
            assert data["machineId"] in (MID, "e" * 64) and isinstance(data["addonVersion"], str)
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


class BridgeLoop:
    """The event loop of the server of the AddOn port, on a thread, as the app runs it. Test code calls coroutines of the bridge with run()."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro, timeout: float = 10.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        async def cancel_all() -> None:
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            self.run(cancel_all(), 5)
        except Exception:                                              # noqa: BLE001
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


def _hb(key: bytes, *parts: str) -> bytes:
    return hmac.new(key, "\n".join(parts).encode(), hashlib.sha256).digest()


class Addon:
    """An AddOn of NinjaTrader 8 in Python, the client. connect() does the whole handshake (hello, challenge, auth, auth_ok, and reads ready); after it a thread
    reads what Hokma sends, checks it, answers the commands and keeps the heartbeat. Everything Hokma sent is in inbox."""

    def __init__(self, port: int, token: str, *, host: str = "127.0.0.1", mid: str = MID, version: str = "1.0.0", now: Any = None, license: str = "licensed") -> None:
        self.url = f"ws://{host}:{port}/api/nt8/ws"
        self.token, self.mid, self.version, self.license = token, mid, version, license
        self.now = now or (lambda: NOW)
        self.ws = None
        self._cm = None
        self.enc = b""                        # AddOn to Hokma: what this AddOn seals with
        self.mac_key = b""
        self.enc_in = b""                     # Hokma to AddOn: what this AddOn opens with
        self.mac_in = b""
        self.tk = b""
        self.kid = ""
        self.seq_out = 0
        self.last_seq_in = 0
        self.inbox: list[dict[str, Any]] = []
        self.raw: list[str] = []              # every frame Hokma sent after auth_ok, as it came over the wire
        self.commands: list[dict[str, Any]] = []
        self.lock = threading.RLock()
        self.mute = False                     # True: commands get no answer
        self.silent = False                   # True: no heartbeat
        self.refuse_activation: str | None = None
        self.alive = False
        self.close_code: int | None = None
        self.close_reason = ""
        self.fail_code: str | None = None     # the code of an auth_fail Hokma sent
        self.session_id = ""
        self.nonce_a = uuid.uuid4().hex
        self.order_no = 0
        raw = base64.urlsafe_b64decode(token[4:] + "=" * (-len(token[4:]) % 4)) if token.startswith("hk3_") else b"\0" * 32
        self.tk = _hb(raw, "hokma-token-v3")
        self.kid = hmac.new(self.tk, b"hokma-kid", hashlib.sha256).hexdigest()[:16]

    # ---- plain frames ----

    def plain_send(self, t: str, body: dict) -> None:
        self.ws.send(json.dumps({"t": t, "body": body}))

    def plain_recv(self, timeout: float = 5.0) -> dict:
        return json.loads(self.ws.recv(timeout=timeout))

    def proof(self, who: str, nonce_h: str, **changes: str) -> str:
        """hex(HMAC(tk, "hokma-auth-<who>", kid, addon_version, nonce_a, nonce_h)): the proof of the handshake, computed here with its own code."""
        parts = {"kid": self.kid, "version": self.version, "nonce_a": self.nonce_a, "nonce_h": nonce_h, **changes}
        return hmac.new(self.tk, "\n".join(("hokma-auth-" + who, parts["kid"], parts["version"], parts["nonce_a"], parts["nonce_h"])).encode(), hashlib.sha256).hexdigest()

    def hello(self, **changes: Any) -> None:
        body = {"proto": 3, "addon_version": self.version, "kid": self.kid, "nonce": self.nonce_a, **changes}
        self.plain_send("hello", body)

    def open(self) -> "Addon":
        self._cm = connect(self.url, open_timeout=5, max_size=None)
        self.ws = self._cm.__enter__()
        return self

    def connect(self, *, handshake: bool = True) -> "Addon":
        """Open the socket and, by default, finish the handshake. After a refusal alive is False and fail_code or close_code say why."""
        self.open()
        if handshake:
            self.handshake()
        return self

    def handshake(self, *, proof: str | None = None, identity: bool = True, mid: str | None = None, license: str | None = None) -> bool:
        """hello, challenge, auth, auth_ok and (identity=True) the first encrypted message with the machine id and the license word. With identity=False the AddOn
        stops after auth_ok, as a client that never sends it."""
        self.hello()
        try:
            frame = self.plain_recv()
        except ConnectionClosed as closed:
            self._remember(closed)
            return False
        if frame["t"] == "auth_fail":
            self.fail_code = frame["body"].get("code")
            return False
        assert frame["t"] == "challenge", frame
        nonce_h = frame["body"]["nonce"]
        mine = proof or self.proof("a", nonce_h)
        self.plain_send("auth", {"proof": mine})
        try:
            frame = self.plain_recv()
        except ConnectionClosed as closed:
            self._remember(closed)
            return False
        if frame["t"] == "auth_fail":
            self.fail_code = frame["body"].get("code")
            return False
        assert frame["t"] == "auth_ok", frame
        assert hmac.compare_digest(frame["body"]["proof"], self.proof("h", nonce_h)), "Hokma did not prove the token"
        self.session_id = frame["body"]["session_id"]
        session = _hb(self.tk, "hokma-session", self.nonce_a, nonce_h)
        self.enc, self.mac_key = _hb(session, "enc-a2h"), _hb(session, "mac-a2h")
        self.enc_in, self.mac_in = _hb(session, "enc-h2a"), _hb(session, "mac-h2a")
        if identity:
            self.send("identity", {"mid": mid or self.mid, "license": license or self.license})
        self.alive = True
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._beats, daemon=True).start()
        return True

    def _remember(self, closed: ConnectionClosed) -> None:
        self.close_code = closed.rcvd.code if closed.rcvd else None
        self.close_reason = closed.rcvd.reason if closed.rcvd else ""

    # ---- encrypted envelopes ----

    def mac_of(self, seq: int, ct: str) -> str:
        return hmac.new(self.mac_key, f"{seq}\n{ct}".encode(), hashlib.sha256).hexdigest()

    def seal_inner(self, inner: str, seq: int, *, mac: str | None = None, iv: bytes | None = None, enc: bytes | None = None) -> str:
        iv = iv or uuid.uuid4().bytes
        padder = block_padding.PKCS7(128).padder()
        encryptor = Cipher(algorithms.AES(enc or self.enc), modes.CBC(iv)).encryptor()
        ct = base64.b64encode(iv + encryptor.update(padder.update(inner.encode()) + padder.finalize()) + encryptor.finalize()).decode()
        return json.dumps({"seq": seq, "ct": ct, "mac": mac or self.mac_of(seq, ct)})

    def envelope(self, t: str, body: Any, *, seq: int | None = None, ts: int | None = None, mac: str | None = None, enc: bytes | None = None) -> str:
        with self.lock:
            if seq is None:
                self.seq_out += 1
                seq = self.seq_out
        inner = json.dumps({"t": t, "id": str(uuid.uuid4()), "ts": int(self.now() * 1000) if ts is None else ts, "body": json.dumps(body, separators=(",", ":"))},
                           separators=(",", ":"))
        return self.seal_inner(inner, seq, mac=mac, enc=enc)

    def send(self, t: str, body: Any) -> None:
        with self.lock:                                            # the seq is taken and the frame leaves in one step: the order on the wire is the order of the seq
            self.ws.send(self.envelope(t, body))

    def send_raw(self, raw: str) -> None:
        with self.lock:
            self.ws.send(raw)

    def open_envelope(self, raw: str) -> dict:
        outer = json.loads(raw)
        theirs = hmac.new(self.mac_in, f"{outer['seq']}\n{outer['ct']}".encode(), hashlib.sha256).hexdigest()
        assert hmac.compare_digest(theirs, outer["mac"]), "Hokma sent a bad mac"
        assert outer["seq"] == self.last_seq_in + 1, "Hokma did not send the next seq"
        self.last_seq_in = outer["seq"]
        blob = base64.b64decode(outer["ct"])
        decryptor = Cipher(algorithms.AES(self.enc_in), modes.CBC(blob[:16])).decryptor()
        unpadder = block_padding.PKCS7(128).unpadder()
        inner = json.loads((unpadder.update(decryptor.update(blob[16:]) + decryptor.finalize()) + unpadder.finalize()).decode())
        return {"t": inner["t"], "body": json.loads(inner["body"]), "ts": inner["ts"], "seq": outer["seq"]}

    def _reader(self) -> None:
        try:
            while self.alive:
                frame = self.ws.recv()
                self.raw.append(frame)
                message = self.open_envelope(frame)
                with self.lock:
                    self.inbox.append({"t": message["t"], "body": message["body"]})
                self._answer(message["t"], message["body"])
        except ConnectionClosed as closed:
            self._remember(closed)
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
