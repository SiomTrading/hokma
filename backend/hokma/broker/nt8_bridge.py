"""The bridge between Hokma and the NinjaTrader 8 AddOn (SPEC-038, wire contract v2: nt8-addon/PROTOCOL.md has the byte level detail).

The AddOn is the WebSocket client and Hokma the server, on `/api/nt8/ws`, behind the local only guard of the app. This module owns:

* the pairing, once per computer (A4 and A5): Hokma shows an 8 character code, the owner types it in NinjaTrader after confirming the fingerprint of the AddOn,
  and both derive a secret (ECDH P-256 and the code) that only this Hokma and this AddOn share. The pair is kept in the credential store. The states of the
  pairing change only through atomic claims under one lock (`_pair_claim`, `_pair_set`);
* the handshake of each connection, proved with the pair (`auth` and `auth_ok` carry HMAC proofs, no portal call), and `ready` signed. Nothing about an
  account is read before `ready`. The activation (membership, from the portal) goes to the AddOn right after `ready`;
* the signed envelopes of both directions (HMAC-SHA256, growing `seq`, `ts` inside 30 seconds; three rejections in a row close the session);
* one live session at a time (a new one replaces the old), a heartbeat every 5 seconds (15 seconds of silence is "disconnected"), a check once an hour
  of whether the activation is a day old;
* the cache that the broker reads (`NinjaTraderBroker` and the reader of the P&L make no call: the AddOn pushes);
* the commands to the AddOn (`place`, `modify`, `cancel`, `flatten`), each waiting at most 5 seconds for its `ack` or `reject`.

An account of NinjaTrader is named only by its mask in any log, error or answer: the last four characters. The activation, the pair, the session key and the
envelopes are never logged. Blocking calls (`command`, the cache reads) are for threads; the socket side runs in the loop of the server."""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import hmac
import json
import logging
import math
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from hokma.broker import external
from hokma.broker.external import ConnectorError

log = logging.getLogger("hokma.nt8")
router = APIRouter()

PROTO = 2
KEY_ENTRY = "hokma.fp.ninjatrader"
HEARTBEAT_SECONDS = 5.0
SILENCE_SECONDS = 15.0
CHECK_SECONDS = 3600.0               # how often the bridge looks at whether the activation is a day old
PAIR_CODE_SECONDS = 300.0            # a code lives 5 minutes and serves ONE attempt
PAIR_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PAIR_CODE_LENGTH = 8
PAIR_ITERATIONS = 200_000            # PBKDF2 rounds that turn the code into the key of the proof
AFTER_PAIR_SECONDS = 3.0             # how long Hokma waits for the AddOn to say hello again, as a paired AddOn, on the same connection
ACK_SECONDS = 5.0
HELLO_SECONDS = 10.0
TS_WINDOW_MS = 30_000
MAX_REJECTIONS = 3
MAX_FRAME_CHARS = 2_000_000
MAX_ORDERS = 500
MAX_EXECUTIONS = 500
MAX_ACCOUNTS = 200

# Close codes the AddOn can read. The reason is always one of these words, never a text of the portal or of a message.
CLOSE_REPLACED = 4000
CLOSE_BAD_HANDSHAKE = 4400
CLOSE_NO_SESSION = 4401
CLOSE_WRONG_MACHINE = 4403
CLOSE_OUTDATED = 4412
CLOSE_PAIR_AGAIN = 4413
CLOSE_PAIR_NOT_STARTED = 4414
CLOSE_PAIR_BUSY = 4415
CLOSE_PEER = 4416
CLOSE_TIMEOUT = 4408
CLOSE_BAD_MESSAGES = 4409

ACCOUNT_FIELDS = ("net_liq", "cash", "realized_pl", "unrealized_pl", "buying_power")


def mask_of(name: Any) -> str:
    """How an account of NinjaTrader shows anywhere: four dots and its last four characters."""
    return external.mask(str(name))


# ------------------------------------------------------------------------------------------------------------------ envelopes


def sign(session_key: bytes, t: str, msg_id: str, seq: int, ts: int, body: str) -> str:
    """hex(HMAC-SHA256(session_key, t \\n id \\n seq \\n ts \\n body)) as PROTOCOL.md fixes it."""
    text = "\n".join((t, msg_id, str(seq), str(ts), body))
    return hmac.new(session_key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def make_envelope(session_key: bytes, t: str, body: Any, seq: int, now_ms: int) -> str:
    """One signed envelope as JSON text. `body` travels as text (a serialized JSON), not as an object."""
    text = json.dumps(body, separators=(",", ":"))
    msg_id = str(uuid.uuid4())
    return json.dumps({"t": t, "id": msg_id, "seq": seq, "ts": now_ms, "body": text, "mac": sign(session_key, t, msg_id, seq, now_ms, text)},
                      separators=(",", ":"))


class Rejected(Exception):
    """An envelope that does not pass. The word says why for the tests and the debug log; it is never sent back."""


def check_envelope(session_key: bytes, raw: str, last_seq: int, now_ms: int) -> dict[str, Any]:
    """Verify one envelope: shape, mac (constant time), seq above the last accepted one, ts inside 30 seconds. Returns the envelope with `body` parsed
    into an object. Raises Rejected."""
    try:
        env = json.loads(raw)
    except ValueError:
        raise Rejected("malformed") from None
    if not isinstance(env, dict):
        raise Rejected("malformed")
    t, msg_id, seq, ts, body, mac = (env.get(k) for k in ("t", "id", "seq", "ts", "body", "mac"))
    if (not isinstance(t, str) or not isinstance(msg_id, str) or not isinstance(body, str) or not isinstance(mac, str)
            or any(isinstance(v, bool) or not isinstance(v, int) for v in (seq, ts))):
        raise Rejected("malformed")
    if not hmac.compare_digest(sign(session_key, t, msg_id, seq, ts, body).encode("ascii"), mac.encode("utf-8")):
        raise Rejected("bad_mac")
    if seq <= last_seq:
        raise Rejected("replay")
    if abs(now_ms - ts) > TS_WINDOW_MS:
        raise Rejected("stale")
    try:
        parsed = json.loads(body)
    except ValueError:
        raise Rejected("malformed") from None
    return {"t": t, "id": msg_id, "seq": seq, "ts": ts, "body": parsed}


def proof(key: bytes, label: str, *parts: str) -> str:
    """hex(HMAC-SHA256(key, label \\n part \\n part ...)): the proofs of the pairing and of the handshake."""
    return hmac.new(key, "\n".join((label, *parts)).encode("utf-8"), hashlib.sha256).hexdigest()


def derive(key: bytes, label: str, *parts: str) -> bytes:
    return hmac.new(key, "\n".join((label, *parts)).encode("utf-8"), hashlib.sha256).digest()


def shared_secret(private_key: ec.EllipticCurvePrivateKey, peer_point: bytes) -> bytes:
    """SHA-256 of the raw x coordinate of the ECDH of a P-256 key with the (uncompressed, 65 byte) point of the other side. Raises ValueError."""
    return hashlib.sha256(private_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), peer_point))).digest()


def new_code() -> str:
    """A pairing code: 8 characters of an alphabet with no look-alikes, from the random source of the system."""
    return "".join(secrets.choice(PAIR_CODE_ALPHABET) for _ in range(PAIR_CODE_LENGTH))


def fingerprint(pub: bytes) -> str:
    """The short fingerprint of the key of the AddOn that both screens show: XXXX-XXXX-XXXX, the first 12 hex characters of SHA-256 of the point."""
    digest = hashlib.sha256(pub).hexdigest()[:12].upper()
    return "-".join((digest[0:4], digest[4:8], digest[8:12]))


def pair_secret(shared: bytes, code: str, nonce_a: str, pub_a: bytes, pub_h: bytes) -> bytes:
    """K = HMAC-SHA256(S, PBKDF2-HMAC-SHA256(code, salt "hokma-pair-v2" nonce_a hex(pub_a) hex(pub_h), 200000, 32)). Blocking for a moment: call it from a thread."""
    salt = "\n".join(("hokma-pair-v2", nonce_a, pub_a.hex(), pub_h.hex())).encode("utf-8")
    code_key = hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), salt, PAIR_ITERATIONS, 32)
    return hmac.new(shared, code_key, hashlib.sha256).digest()


FAILED_RESULTS = ("bad_code", "rejected", "expired", "cancelled", "peer_refused", "store_failed")


def _plain_fp(text: str) -> str:
    """A fingerprint as compared: upper case, no dashes and no spaces."""
    return "".join(ch for ch in str(text).upper() if ch.isalnum())


def same(a: Any, b: str) -> bool:
    """Constant time comparison of a text of the AddOn with the one expected."""
    return isinstance(a, str) and hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _num(value: Any) -> float | None:
    """A number of the AddOn, or None. A field the AddOn leaves out is None, never 0; a bool or a non finite number is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


# ------------------------------------------------------------------------------------------------------------------ the cache


class Cache:
    """What the AddOn pushed: accounts, the last reading of each, positions, orders, executions and quotes. Thread safe. A reading is the LAST
    `account_update` as it came (not merged with older ones), so the three numbers of the P&L are always of one moment."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.clear()

    def clear(self) -> None:
        with self._lock:
            self._accounts: dict[str, dict[str, Any]] = {}
            self._readings: dict[str, dict[str, Any]] = {}
            self._positions: dict[str, list[dict[str, Any]]] = {}
            self._orders: dict[str, dict[str, dict[str, Any]]] = {}
            self._executions: dict[str, list[dict[str, Any]]] = {}
            self._quotes: dict[str, dict[str, Any]] = {}
            self._listed = False                      # the AddOn has said which accounts it has since the connection began
            self.last_data: float | None = None

    def _touch(self) -> None:
        self.last_data = self._clock()

    def now(self) -> float:
        """The clock that stamps `received` (the age of a reading is measured with this one)."""
        return self._clock()

    def account_ready(self, name: str) -> bool:
        """True when the snapshot of this account has arrived since the connection began: it is listed, and its reading (account_update) and its positions are in.
        Until then the state of the account is unknown, whatever an older connection left (the cache is emptied at each new session)."""
        with self._lock:
            return self._listed and name in self._accounts and name in self._readings and name in self._positions

    def snapshot_complete(self) -> bool:
        """True when the accounts are listed and every one of them is ready."""
        with self._lock:
            return self._listed and all(n in self._readings and n in self._positions for n in self._accounts)

    def set_accounts(self, items: list[dict[str, Any]]) -> list[str]:
        with self._lock:
            self._listed = True
            self._accounts = {i["name"]: {"connection": i.get("connection"), "status": i.get("status"), "currency": i.get("currency")} for i in items}
            for gone in [n for n in self._readings if n not in self._accounts]:
                self._readings.pop(gone, None)
                self._positions.pop(gone, None)
                self._orders.pop(gone, None)
                self._executions.pop(gone, None)
            self._touch()
            return list(self._accounts)

    def account_names(self) -> list[str]:
        with self._lock:
            return list(self._accounts)

    def account_info(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            info = self._accounts.get(name)
            return None if info is None else dict(info)

    def set_reading(self, name: str, fields: dict[str, float | None], ts_ms: int | None) -> None:
        with self._lock:
            self._readings[name] = {**fields, "ts": ts_ms, "received": self._clock()}
            self._touch()

    def reading(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            found = self._readings.get(name)
            return None if found is None else dict(found)

    def set_positions(self, name: str, items: list[dict[str, Any]]) -> None:
        with self._lock:
            self._positions[name] = items
            self._touch()

    def positions(self, name: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(i) for i in self._positions.get(name, [])]

    def put_order(self, record: dict[str, Any]) -> None:
        with self._lock:
            book = self._orders.setdefault(record["account"], {})
            book[record["order_id"]] = record
            while len(book) > MAX_ORDERS:
                book.pop(next(iter(book)))
            self._touch()

    def orders(self, name: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(o) for o in self._orders.get(name, {}).values()]

    def order(self, name: str, order_id: str) -> dict[str, Any] | None:
        with self._lock:
            found = self._orders.get(name, {}).get(order_id)
            return None if found is None else dict(found)

    def put_execution(self, record: dict[str, Any]) -> None:
        with self._lock:
            rows = self._executions.setdefault(record["account"], [])
            if not any(r["exec_id"] == record["exec_id"] for r in rows):
                rows.append(record)
                del rows[:-MAX_EXECUTIONS]
            self._touch()

    def executions(self, name: str, order_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._executions.get(name, []) if order_id is None or r["order_id"] == order_id]

    def put_quote(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._quotes[record["instrument"]] = record
            self._touch()

    def quote(self, instrument: str) -> dict[str, Any] | None:
        with self._lock:
            found = self._quotes.get(instrument)
            return None if found is None else dict(found)


def _text(value: Any, limit: int = 64) -> str | None:
    return value[:limit] if isinstance(value, str) and value.strip() else None


def clean_order(body: dict[str, Any]) -> dict[str, Any] | None:
    """An `order` message as the cache keeps it: the fields of the protocol, numbers as numbers. None when it has no account or order id."""
    account, order_id = _text(body.get("account")), body.get("order_id")
    order_id = str(order_id)[:64] if isinstance(order_id, (str, int)) and not isinstance(order_id, bool) and str(order_id).strip() else None
    if account is None or order_id is None:
        return None
    out: dict[str, Any] = {"account": account, "order_id": order_id}
    for key in ("client_tag", "instrument", "side", "type", "tif", "state"):
        out[key] = _text(body.get(key))
    for key in ("qty", "filled", "avg_price", "limit", "stop"):
        out[key] = _num(body.get(key))
    return out


def clean_execution(body: dict[str, Any]) -> dict[str, Any] | None:
    account, exec_id, order_id = _text(body.get("account")), body.get("exec_id"), body.get("order_id")
    exec_id = str(exec_id)[:64] if isinstance(exec_id, (str, int)) and not isinstance(exec_id, bool) and str(exec_id).strip() else None
    order_id = str(order_id)[:64] if isinstance(order_id, (str, int)) and not isinstance(order_id, bool) and str(order_id).strip() else None
    if account is None or exec_id is None or order_id is None:
        return None
    return {"account": account, "exec_id": exec_id, "order_id": order_id, "instrument": _text(body.get("instrument")), "side": _text(body.get("side")),
            "qty": _num(body.get("qty")), "price": _num(body.get("price")), "time": body.get("time") if isinstance(body.get("time"), (int, float, str)) else None}


# ------------------------------------------------------------------------------------------------------------------ the session


class _Session:
    def __init__(self, ws: WebSocket, key: bytes, session_id: str, version: str, mid: str, license_state: str, loop: asyncio.AbstractEventLoop,
                 now: float) -> None:
        self.ws, self.key, self.id, self.version, self.mid, self.license, self.loop = ws, key, session_id, version, mid, license_state, loop
        self.seq_out = 0
        self.last_seq_in = 0
        self.rejections = 0
        self.last_rx = now                       # monotonic seconds of the last accepted envelope
        self.last_tx = now
        self.pending: dict[str, asyncio.Future] = {}
        self.send_lock = asyncio.Lock()
        self.closed = False


class _Frames:
    """The unsigned frames of the handshake, one at a time. A wait that times out does not lose the frame that arrives later: the read stays pending."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.task: asyncio.Future | None = None

    async def next(self, wait: float) -> dict[str, Any] | None:
        """The next frame {"t", "body": object}; None when it is not one. Raises asyncio.TimeoutError and WebSocketDisconnect."""
        if self.task is None:
            self.task = asyncio.ensure_future(self.ws.receive_text())
        done, _pending = await asyncio.wait({self.task}, timeout=wait)
        if not done:
            raise asyncio.TimeoutError
        task, self.task = self.task, None
        raw = task.result()
        if len(raw) > MAX_FRAME_CHARS:
            return None
        try:
            frame = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(frame, dict) or not isinstance(frame.get("t"), str) or not isinstance(frame.get("body"), dict):
            return None
        return frame

    def close(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
        elif self.task is not None:
            self.task.exception()                       # the answer is not wanted any more: do not leave it unread
        self.task = None


class Nt8Bridge:
    """The server side of the AddOn socket and the cache of what it pushes. One per process (`get_bridge`); tests build their own."""

    def __init__(self, passes: Any = None, db: Any = None, *, clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 tick: float = 1.0, heartbeat: float = HEARTBEAT_SECONDS, silence: float = SILENCE_SECONDS, check: float = CHECK_SECONDS,
                 ack: float = ACK_SECONDS, hello: float = HELLO_SECONDS, pair_seconds: float = PAIR_CODE_SECONDS, after_pair: float = AFTER_PAIR_SECONDS,
                 peer: Callable[[str, int, int], bool] | None = None) -> None:
        self._passes = passes
        self._db = db
        self._clock, self._mono = clock, mono
        self.tick, self.heartbeat, self.silence, self.check, self.ack, self.hello = tick, heartbeat, silence, check, ack, hello
        self.pair_seconds, self.after_pair = pair_seconds, after_pair
        self._peer = peer
        self._pair_lock = threading.Lock()
        self._pair: dict[str, Any] = {"state": "idle", "code": None, "expires": 0.0, "fp": None, "decision": None, "result": None, "detail": None, "owner": None,
                                      "epoch": 0}
        self.cache = Cache(clock)
        self._session: _Session | None = None
        self._lock = threading.Lock()
        self.outdated = False                    # the last AddOn that came was refused for its version
        self.pair_again = False                  # the last AddOn that came said it was paired but Hokma has no such pair
        self.license: str | None = None          # what the AddOn said of its licence in the last handshake
        self.loop: asyncio.AbstractEventLoop | None = None       # the loop of the socket, for the callers that live in a thread
        self._background: set[asyncio.Future] = set()            # tasks that nobody awaits (the activation after ready): kept so they are not collected half way

    # ---- collaborators ----

    def passes(self) -> Any:
        if self._passes is not None:
            return self._passes
        from hokma.broker import nt8_pass

        return nt8_pass.service()

    def database(self) -> Any:
        if self._db is not None:
            return self._db
        from hokma.db import get_database

        return get_database()

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    def now(self) -> float:
        """The clock of the bridge in seconds (the one that stamps `received` in the cache)."""
        return self._clock()

    # ---- state for the readers and the card ----

    def connected(self) -> bool:
        with self._lock:
            session = self._session
        return session is not None and not session.closed and self._mono() - session.last_rx <= self.silence

    def pairing(self) -> str:
        """waiting_addon | confirm | offered (a pairing the owner started is under way) | pair_again (the AddOn says it is paired, Hokma has no such pair) | paired | unpaired."""
        state = self.pair_state()["state"]
        if state != "idle":
            return state
        if self.pair_again:
            return "pair_again"
        with self._lock:
            session = self._session
        if session is not None:
            return "paired"
        try:
            return "paired" if self.passes().pair_get(self.passes().machine()) is not None else "unpaired"
        except Exception:                                                  # noqa: BLE001  (no machine id: not Windows, so there is no pair)
            return "unpaired"

    def status(self) -> dict[str, Any]:
        """For the card of the Connections screen: {connected, version, accounts, last_data_age_s, pairing, license, outdated, blocked, snapshot_complete, platform,
        name, pair_again}. `snapshot_complete` is False from the connection until every account has sent its reading and its positions."""
        with self._lock:
            session = self._session
        connected = self.connected()
        last = self.cache.last_data
        return {"connected": connected, "version": session.version if connected and session else None, "accounts": len(self.cache.account_names()),
                "last_data_age_s": None if last is None else max(0, int(self._clock() - last)), "pairing": self.pairing(),
                "license": self.license if connected else None, "outdated": self.outdated, "blocked": self.passes().blocked(),
                "snapshot_complete": connected and self.cache.snapshot_complete(), "platform": external.PLATFORMS["ninjatrader"], "name": external.BROKER_NAMES["ninjatrader"],
                "pair_again": self.pair_again}

    # ---- the pairing the owner starts (wire contract A4 and A5) ----

    def _reset(self, result: str | None, detail: str | None = None) -> None:
        """Inside the pair lock: the pairing is over. The code dies and every connection that was working on it is left behind (the epoch moves)."""
        p = self._pair
        p.update(state="idle", code=None, fp=None, decision=None, owner=None, result=result, detail=detail, epoch=p["epoch"] + 1)

    def _expire(self) -> None:
        """Inside the pair lock: a code that has lived its 5 minutes dies, whatever the AddOn was doing."""
        if self._pair["state"] != "idle" and self._mono() >= self._pair["expires"]:
            self._reset("expired")

    def pair_start(self) -> dict[str, Any]:
        """The owner pressed Pair: a new code (the old one, and any request waiting on it, is cancelled). The code is shown in Hokma and typed in NinjaTrader."""
        with self._pair_lock:
            p = self._pair
            p.update(state="waiting_addon", code=new_code(), expires=self._mono() + self.pair_seconds, fp=None, decision=None, owner=None, result=None,
                     detail=None, epoch=p["epoch"] + 1)
            return {"code": p["code"], "expires_in": int(self.pair_seconds)}

    def pair_cancel(self) -> None:
        """The owner cancelled. A pair that is being written right now (a few milliseconds) is not cut in half: it finishes."""
        with self._pair_lock:
            if self._pair["state"] not in ("idle", "storing"):
                self._reset("cancelled")

    def pair_decide(self, accept: bool, fingerprint: str | None = None) -> bool:
        """The owner compared the fingerprint with the one of the NinjaTrader window and pressed Confirm (or Reject). The answer is tied to the AddOn that is
        waiting (its owner token) and to its fingerprint: when `fingerprint` is given it must be the one shown. False when no AddOn is waiting for it, when the
        answer was already given, or when the fingerprint is not the one of the AddOn that waits."""
        with self._pair_lock:
            self._expire()
            p = self._pair
            if p["state"] != "confirm" or p["decision"] is not None or p["owner"] is None:
                return False
            if fingerprint is not None and not same(_plain_fp(fingerprint), _plain_fp(p["fp"] or "")):
                return False
            p["decision"] = {"verdict": "confirm" if accept else "reject", "owner": p["owner"], "fp": p["fp"]}
            return True

    def pair_state(self) -> dict[str, Any]:
        """For the card: {state: idle | waiting_addon | confirm | offered, code, fingerprint, expires_in, result, detail}. `result` is how the last pairing ended: ok,
        bad_code, rejected, expired, cancelled, peer_refused, store_failed or None; `detail` is a short code that says why (never a name, a path or a key)."""
        with self._pair_lock:
            self._expire()
            p = self._pair
            live = p["state"] != "idle"
            shown = {"verifying": "waiting_addon", "storing": "offered"}.get(p["state"], p["state"])
            return {"state": shown, "code": p["code"] if live else None, "fingerprint": p["fp"] if live else None,
                    "expires_in": max(0, int(p["expires"] - self._mono())) if live else None, "result": p["result"], "detail": p.get("detail")}

    def pair_card(self) -> dict[str, Any]:
        """The pairing as the card shows it: {state: idle | waiting_addon | confirm | waiting_proof | paired | failed, code, fingerprint, expires_in, reason}.
        `paired` and `failed` are the end of the last try (until the owner starts another); `reason` is the result code of a failed one, `detail` says why when it
        is known (for a refused client: a code of nt8_peer.REASONS) and `hint` is a short English sentence for it (no name, path or key)."""
        raw = self.pair_state()
        state = raw["state"]
        if state == "offered":
            state = "waiting_proof"
        elif state == "idle":
            state = "paired" if raw["result"] == "ok" else "failed" if raw["result"] in FAILED_RESULTS else "idle"
        from hokma.broker import nt8_peer

        failed = state == "failed" or raw["detail"] is not None and state == "waiting_addon"          # a refused client leaves the code waiting for the real AddOn
        detail = raw["detail"] if failed else None
        return {"state": state, "code": raw["code"], "fingerprint": raw["fingerprint"], "expires_in": raw["expires_in"],
                "reason": raw["result"] if failed else None, "detail": detail, "hint": nt8_peer.hint(detail)}

    def _pair_set(self, epoch: int, expected_state: str | tuple[str, ...] | None = None, /, *, by: str | None = None, **changes: Any) -> bool:
        """Change the pairing ONLY if, in the same step under the lock, it is still the one this connection started with: the same epoch, not idle, in the
        state it expected (`expected_state`) and, when `by` is given, claimed by that owner token. False means somebody else moved it: do nothing more."""
        with self._pair_lock:
            self._expire()
            p = self._pair
            states = (expected_state,) if isinstance(expected_state, str) else expected_state
            if p["epoch"] != epoch or p["state"] == "idle" or (states is not None and p["state"] not in states) or (by is not None and p["owner"] != by):
                return False
            p.update(changes)
            return True

    def _pair_burn(self, result: str) -> None:
        """A proof of the code failed: the code in force dies, whatever the epoch of the connection that failed (one attempt per code, and a code that was
        tried in a connection that lost the race is not safe either)."""
        with self._pair_lock:
            if self._pair["state"] != "idle":
                self._reset(result)

    def _pair_claim(self) -> tuple[str, int | None, str | None]:
        """A client that said hello without a pair. Atomically: the one that finds the code waiting takes it (waiting_addon -> verifying, with an owner token).
        Returns (verdict, epoch, owner): verdict is `claimed`, `busy` (another AddOn has it) or `none` (no pairing under way)."""
        with self._pair_lock:
            self._expire()
            p = self._pair
            if p["state"] == "waiting_addon":
                p.update(state="verifying", owner=secrets.token_hex(8), fp=None, decision=None)
                return "claimed", p["epoch"], p["owner"]
            return ("none" if p["state"] == "idle" else "busy"), None, None

    # ---- the socket ----

    async def serve(self, ws: WebSocket) -> None:
        self.loop = asyncio.get_running_loop()
        await ws.accept()
        session: _Session | None = None
        frames = _Frames(ws)
        try:
            session = await self._handshake(ws, frames)
            if session is not None:
                frames.close()
                await self._run(session)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception as error:                                         # noqa: BLE001  (never the text: it may quote a frame)
            log.warning("the SiomTrading Futures socket ended with an error: %s", type(error).__name__)
        finally:
            frames.close()
            if session is not None:
                await self._drop(session)

    async def _close(self, ws: WebSocket, code: int, reason: str) -> None:
        try:
            await ws.close(code=code, reason=reason)
        except Exception:                                                  # noqa: BLE001  (already closed)
            pass

    @staticmethod
    async def _send_plain(ws: WebSocket, t: str, body: dict[str, Any]) -> None:
        await ws.send_text(json.dumps({"t": t, "body": body}, separators=(",", ":")))

    @staticmethod
    def _hello(frame: dict[str, Any] | None) -> dict[str, Any] | None:
        """The hello of an AddOn, checked in shape; None when it is not a good one."""
        body = frame["body"] if frame and frame["t"] == "hello" else None
        if body is None or body.get("proto") != PROTO or not isinstance(body.get("paired"), bool):
            return None
        nonce, mid, version = body.get("nonce"), body.get("mid"), body.get("addon_version")
        hexa = "0123456789abcdef"
        if (not isinstance(nonce, str) or len(nonce) != 32 or any(c not in hexa for c in nonce) or not isinstance(mid, str) or len(mid) != 64
                or any(c not in hexa for c in mid) or not isinstance(version, str) or not 1 <= len(version) <= 32):
            return None
        if body["paired"] and not isinstance(body.get("pair_id"), str):
            return None
        if not body["paired"]:
            try:
                pub = base64.b64decode(str(body.get("pub")), validate=True)
            except ValueError:
                return None
            if len(pub) != 65 or pub[0] != 4:
                return None
        return body

    async def _handshake(self, ws: WebSocket, frames: _Frames) -> _Session | None:
        """The hello, the pairing when there is none, and the proofs of both sides. NOTHING of what the client says changes the state of Hokma (its version, the
        `outdated` flag, the activation ask, the card) until its `auth_ok` has been verified and the session installed: until then it is a stranger."""
        try:
            frame = await frames.next(self.hello)
        except (asyncio.TimeoutError, WebSocketDisconnect):
            await self._close(ws, CLOSE_TIMEOUT, "hello_timeout")
            return None
        hello = self._hello(frame)
        if hello is None:
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "bad_hello")
            return None
        passes = self.passes()
        try:
            mine = await asyncio.to_thread(passes.machine)
        except Exception as error:                                         # noqa: BLE001  (PortalError: only its code is used)
            log.info("the machine id is not available: %s", str(getattr(error, "code", "") or type(error).__name__)[:32])
            await self._close(ws, CLOSE_WRONG_MACHINE, "no_machine_id")
            return None
        if not same(hello["mid"], mine):
            await self._close(ws, CLOSE_WRONG_MACHINE, "wrong_machine")
            return None
        version = hello["addon_version"]                                    # kept here, in the handshake: it is applied only after auth_ok
        if not hello["paired"]:
            hello = await self._pairing(ws, frames, hello, mine)
            if hello is None:
                return None
            version = hello["addon_version"]
        found = await asyncio.to_thread(passes.pair_get, mine)
        if found is None or not same(hello.get("pair_id"), found[0]):
            if await self._peer_reason(ws) == "ok":                         # only a client that is NinjaTrader of this user can make the card say "pair again"
                self.pair_again = True
            log.info("the AddOn is paired with another Hokma: it must be paired again")
            await self._close(ws, CLOSE_PAIR_AGAIN, "pair_again")
            return None
        pair_key = found[1]
        nonce_a, nonce_h = hello["nonce"], secrets.token_hex(16)
        await self._send_plain(ws, "auth", {"nonce": nonce_h, "proof": proof(pair_key, "hokma-auth-h", mine, nonce_a, nonce_h)})
        try:
            reply = await frames.next(self.hello)
        except (asyncio.TimeoutError, WebSocketDisconnect):
            await self._close(ws, CLOSE_TIMEOUT, "auth_timeout")
            return None
        if reply is None or reply["t"] != "auth_ok":
            code = reply["body"].get("code") if reply and reply["t"] == "auth_fail" and isinstance(reply["body"].get("code"), str) else "bad_reply"
            log.info("the AddOn did not accept the proof: %s", str(code)[:32])
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "auth_failed")
            return None
        body = reply["body"]
        session_id, license_state = body.get("session_id"), body.get("license")
        if not same(body.get("proof"), proof(pair_key, "hokma-auth-a", mine, nonce_a, nonce_h)) or not isinstance(session_id, str):
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "bad_proof")
            return None
        # ---- the AddOn is who it says: from here its version and its state count ----
        current = await asyncio.to_thread(passes.current_activation)
        if current is not None and current.refuses(version):
            self.outdated = True
            log.info("the AddOn %s is older than the activation allows", version[:32])
            await self._close(ws, CLOSE_OUTDATED, "addon_outdated")
            return None
        self.outdated = False
        self.pair_again = False
        passes.addon_version = version[:32]
        key = derive(pair_key, "hokma-session", nonce_a, nonce_h)
        session = _Session(ws, key, session_id[:64], version[:32], mine, license_state if license_state in ("licensed", "expired", "none") else "none",
                           asyncio.get_running_loop(), self._mono())
        self.cache.clear()                                                  # the state of the new session starts empty: only its snapshot fills it
        with self._lock:
            old, self._session = self._session, session
        if old is not None:
            await self._replaced(old)
        self.license = session.license
        await self._send(session, "ready", {"session_id": session.id})
        task = asyncio.ensure_future(self._activate(session))
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        await self._send(session, "snapshot", {})
        log.info("the SiomTrading Futures AddOn %s is connected", session.version or "(no version)")
        return session

    async def _peer_reason(self, ws: WebSocket) -> str:
        """Who is on the other end of this TCP connection: `ok` when it is NinjaTrader of this Windows user, else a short code that says why not (never a path,
        a name or a pid). The check is the one injected in the tests, or the one of Windows."""
        client, server = ws.client, ws.scope.get("server")
        if client is None or server is None:
            return "no_peer_address"
        verify = self._peer or self._default_peer
        try:
            answer = await asyncio.to_thread(verify, client[0], client[1], server[1])
        except Exception as error:                                         # noqa: BLE001
            log.info("the check of the client of the AddOn socket failed: %s", type(error).__name__)
            return "check_failed"
        if answer is True:
            return "ok"
        return answer if isinstance(answer, str) and answer else "refused"

    async def _pairing(self, ws: WebSocket, frames: _Frames, hello: dict[str, Any], mid: str) -> dict[str, Any] | None:
        """An AddOn with no pair (wire contract A5). Only while the owner has a pairing under way: the client must be NinjaTrader.exe of this user; the owner
        compares the fingerprint and confirms; Hokma offers its public key and nothing else; the AddOn proves the code FIRST; then Hokma proves it too. Returns the
        hello to go on with (the one the AddOn sends again as a paired AddOn) or None when the connection ended.

        The states are claimed atomically: the first client takes the waiting code (`verifying`, with an owner token) and every other hello meets `pair_busy`; each
        step changes the state only if it is still the one this connection set (`_pair_set`)."""
        pub_a, nonce_a = base64.b64decode(hello["pub"]), hello["nonce"]
        verdict, epoch, owner = self._pair_claim()
        if verdict == "busy":
            await self._send_plain(ws, "pair_busy", {})
            await self._close(ws, CLOSE_PAIR_BUSY, "pair_busy")
            return None
        if verdict != "claimed" or epoch is None or owner is None:
            await self._close(ws, CLOSE_PAIR_NOT_STARTED, "pair_not_started")
            return None
        try:
            reason = await self._peer_reason(ws)
            if reason != "ok":
                self._pair_set(epoch, "verifying", by=owner, state="waiting_addon", owner=None, result="peer_refused", detail=reason)
                log.info("a client of the AddOn socket was refused: it is not NinjaTrader of this user (%s)", reason)
                await self._close(ws, CLOSE_PEER, "peer_refused")
                return None
            if not self._pair_set(epoch, "verifying", by=owner, state="confirm", fp=fingerprint(pub_a), decision=None):
                await self._close(ws, CLOSE_PAIR_BUSY, "pair_busy")
                return None
            return await self._pair_dialogue(ws, frames, mid, pub_a, nonce_a, epoch, owner, hello["addon_version"])
        except (WebSocketDisconnect, asyncio.CancelledError):
            return None
        finally:
            with self._pair_lock:                                          # the AddOn left before the end: the code still lives for another AddOn, once
                p = self._pair
                if p["epoch"] == epoch and p["owner"] == owner and p["state"] in ("verifying", "confirm", "offered", "storing"):
                    p.update(state="waiting_addon", fp=None, decision=None, owner=None)

    @staticmethod
    def _default_peer(host: str, port: int, server_port: int) -> str:
        from hokma.broker import nt8_peer

        return nt8_peer.check_client(host, port, server_port)

    def _left(self, epoch: int, owner: str) -> float | None:
        """Seconds the code still lives, or None when this pairing is over for this connection (cancelled, replaced by another code, expired or not its)."""
        with self._pair_lock:
            self._expire()
            p = self._pair
            if p["epoch"] != epoch or p["state"] == "idle" or p["owner"] != owner:
                return None
            return p["expires"] - self._mono()

    def _decision(self, epoch: int, owner: str) -> str | None:
        """What the owner answered for THIS connection: `confirm`, `reject`, None while nothing was said, `over` when the pairing is no longer this connection's.
        An answer counts only if it was given to this owner token and for the fingerprint this connection showed."""
        with self._pair_lock:
            self._expire()
            p = self._pair
            if p["epoch"] != epoch or p["state"] != "confirm" or p["owner"] != owner:
                return "over"
            d = p["decision"]
            if d is None:
                return None
            return d["verdict"] if d["owner"] == owner and same(d["fp"] or "", p["fp"] or "") else None

    async def _pair_dialogue(self, ws: WebSocket, frames: _Frames, mid: str, pub_a: bytes, nonce_a: str, epoch: int, owner: str,
                             version: str) -> dict[str, Any] | None:
        # 1. the owner confirms the fingerprint (or not)
        while True:
            decision = self._decision(epoch, owner)
            if decision == "over":
                await self._close(ws, CLOSE_PAIR_NOT_STARTED, "pair_over")
                return None
            if decision == "reject":
                self._pair_set(epoch, "confirm", by=owner, state="idle", code=None, fp=None, decision=None, owner=None, result="rejected", detail=None,
                               epoch=epoch + 1)
                await self._close(ws, CLOSE_BAD_HANDSHAKE, "pair_rejected")
                return None
            if decision == "confirm":
                break
            try:
                await frames.next(0.1)                                          # an unpaired AddOn says nothing until the offer: anything else ends it
            except asyncio.TimeoutError:
                continue
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "unexpected")
            return None
        # 2. Hokma offers its key, only its key
        ours = ec.generate_private_key(ec.SECP256R1())
        pub_h = ours.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        try:
            shared = shared_secret(ours, pub_a)
        except ValueError:
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "bad_key")
            return None
        if not self._pair_set(epoch, "confirm", by=owner, state="offered"):
            await self._close(ws, CLOSE_PAIR_NOT_STARTED, "pair_over")
            return None
        await self._send_plain(ws, "pair_offer", {"pub": base64.b64encode(pub_h).decode("ascii")})
        # 3. the AddOn proves the code first
        left = self._left(epoch, owner)
        if left is None:
            await self._close(ws, CLOSE_PAIR_NOT_STARTED, "pair_over")
            return None
        try:
            begin = await frames.next(left)
        except asyncio.TimeoutError:
            self._pair_set(epoch, "offered", by=owner, state="idle", code=None, fp=None, decision=None, owner=None, result="expired", detail=None, epoch=epoch + 1)
            await self._close(ws, CLOSE_TIMEOUT, "pair_timeout")
            return None
        if begin is None or begin["t"] != "pair_begin" or not isinstance(begin["body"].get("confirm"), str):
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "bad_begin")
            return None
        with self._pair_lock:                                              # the code, the epoch and the state are read in ONE step: a code that is not the one of this try is not used
            self._expire()
            p = self._pair
            code = p["code"] if p["epoch"] == epoch and p["state"] == "offered" and p["owner"] == owner else None
        if not code:
            await self._close(ws, CLOSE_PAIR_NOT_STARTED, "pair_over")
            return None
        secret = await asyncio.to_thread(pair_secret, shared, code, nonce_a, pub_a, pub_h)
        if not same(begin["body"]["confirm"], proof(secret, "hokma-pair-a", pub_a.hex(), pub_h.hex(), nonce_a)):
            self._pair_burn("bad_code")                                     # one attempt: the code in force dies, whatever happened to the epoch meanwhile
            log.info("the AddOn did not prove the code: the code is spent")
            await self._send_plain(ws, "pair_fail", {"code": "bad_code"})
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "bad_code")
            return None
        # 4. Hokma keeps the pair, but only after claiming the step again: if the owner cancelled or asked for a new code while the proof was computed, nothing is saved
        if not self._pair_set(epoch, "offered", by=owner, state="storing"):
            await self._close(ws, CLOSE_PAIR_NOT_STARTED, "pair_over")
            return None
        pair_id = str(uuid.uuid4())
        try:
            await asyncio.to_thread(self.passes().pair_set, mid, pair_id, derive(secret, "hokma-pair-key", mid, pair_id))
        except Exception as error:                                         # noqa: BLE001  (the store is not available: the pair cannot be kept)
            log.warning("the pair could not be saved: %s", str(getattr(error, "code", "") or type(error).__name__)[:32])
            self._pair_set(epoch, "storing", by=owner, state="idle", code=None, fp=None, decision=None, owner=None, result="store_failed", detail=None,
                           epoch=epoch + 1)
            await self._send_plain(ws, "pair_fail", {"code": "store_failed"})
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "store_failed")
            return None
        self._pair_set(epoch, "storing", by=owner, state="idle", code=None, fp=None, decision=None, owner=None, result="ok", detail=None, epoch=epoch + 1)
        await self._send_plain(ws, "pair_ok", {"pair_id": pair_id, "confirm": proof(secret, "hokma-pair-h", pub_a.hex(), pub_h.hex(), nonce_a)})
        log.info("the SiomTrading Futures AddOn is paired")
        # The pair is made. The AddOn goes on in this connection with a hello as a paired AddOn (a new nonce); an AddOn that waits for auth gets it with the old one.
        try:
            frame = await frames.next(self.after_pair)
        except asyncio.TimeoutError:
            return {"proto": PROTO, "paired": True, "pair_id": pair_id, "mid": mid, "nonce": nonce_a, "addon_version": version}
        again = self._hello(frame)
        if again is None or not again["paired"] or not same(again["mid"], mid):
            await self._close(ws, CLOSE_BAD_HANDSHAKE, "bad_hello")
            return None
        return again

    async def _replaced(self, old: _Session) -> None:
        old.closed = True
        self._fail_pending(old)
        await self._close(old.ws, CLOSE_REPLACED, "replaced")

    @staticmethod
    def _fail_pending(session: _Session) -> None:
        for future in list(session.pending.values()):
            if not future.done():
                future.set_exception(ConnectorError(external.UNAVAILABLE, "SiomTrading Futures is not connected"))
        session.pending.clear()

    async def _drop(self, session: _Session) -> None:
        was_current = False
        with self._lock:
            if self._session is session:
                self._session, was_current = None, True
        session.closed = True
        self._fail_pending(session)
        if was_current:
            log.info("the SiomTrading Futures AddOn is disconnected")
            await asyncio.to_thread(self._lose_data)

    def _lose_data(self) -> None:
        """The AddOn is gone: the accounts have no data from the broker from now on (the board says so at once, not after three reads)."""
        try:
            from hokma.broker import pnl

            pnl.lose_kind("ninjatrader", self.database())
        except Exception:                                                  # noqa: BLE001  (the reader finds out by itself in a few seconds)
            log.info("the readings of SiomTrading Futures could not be marked as lost")

    async def _send(self, session: _Session, t: str, body: Any) -> None:
        async with session.send_lock:
            session.seq_out += 1
            await session.ws.send_text(make_envelope(session.key, t, body, session.seq_out, self._now_ms()))
            session.last_tx = self._mono()

    async def _run(self, session: _Session) -> None:
        tasks = [asyncio.create_task(self._beat(session)), asyncio.create_task(self._daily(session))]
        try:
            while not session.closed:
                try:
                    raw = await session.ws.receive_text()
                except WebSocketDisconnect as gone:
                    reason = str(getattr(gone, "reason", "") or "")[:24]
                    log.info("the AddOn closed the connection (code %s%s)%s", getattr(gone, "code", "?"), f", {reason}" if reason else "",
                             ": Hokma has no valid state until the next snapshot" if reason == "overflow" else "")
                    raise
                try:
                    if len(raw) > MAX_FRAME_CHARS:
                        raise Rejected("too_big")
                    env = check_envelope(session.key, raw, session.last_seq_in, self._now_ms())
                except Rejected as why:
                    session.rejections += 1
                    log.info("a message of the AddOn was rejected (%s), %d in a row", why, session.rejections)
                    if session.rejections >= MAX_REJECTIONS:
                        await self._close(session.ws, CLOSE_BAD_MESSAGES, "too_many_rejections")
                        return
                    continue
                session.rejections = 0
                session.last_seq_in = env["seq"]
                session.last_rx = self._mono()
                await self._handle(session, env["t"], env["body"])
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _beat(self, session: _Session) -> None:
        """The heartbeat out, and the watch of the heartbeat in."""
        while not session.closed:
            await asyncio.sleep(self.tick)
            if self._mono() - session.last_rx > self.silence:
                log.info("the SiomTrading Futures AddOn sent nothing for %d seconds", int(self.silence))
                await self._close(session.ws, CLOSE_TIMEOUT, "silence")
                return
            if self._mono() - session.last_tx >= self.heartbeat:
                await self._send(session, "heartbeat", {})

    async def _daily(self, session: _Session) -> None:
        """Once an hour: when the activation is a day old, ask the portal for a new one (never more than once a day) and give it to the AddOn."""
        while not session.closed:
            await asyncio.sleep(self.check)
            try:
                if await asyncio.to_thread(self.passes().activation_due):
                    await self._activate(session)
            except Exception as error:                                     # noqa: BLE001
                log.info("the daily check of the activation failed: %s", type(error).__name__)

    async def _activate(self, session: _Session) -> None:
        """Give the AddOn the activation in force (asking the portal when it is a day old). A portal that switched the AddOn off makes the AddOn stop."""
        passes = self.passes()
        try:
            found = await asyncio.to_thread(passes.ensure_activation)
        except Exception as error:                                         # noqa: BLE001  (PortalError: only its code is kept)
            code = str(getattr(error, "code", "") or type(error).__name__)
            log.info("the AddOn got no activation: %s", code[:32])
            if code in ("version_blocked", "revoked") and not session.closed:
                try:
                    await self._ask(session, "revoke", {"reason": code}, "revoke", self.ack)
                except ConnectorError:
                    log.info("the AddOn did not acknowledge the revoke")
            return
        if session.closed:
            return
        try:
            answer = await self._ask(session, "activation", {"token": found.token}, "activation", self.ack)
        except ConnectorError:
            log.info("the activation was not acknowledged")
            return
        if answer["t"] != "ack":
            log.info("the AddOn refused the activation: %s", str(answer.get("detail") or answer.get("code") or "")[:32])
        else:
            self.license = "licensed"

    # ---- what the AddOn says ----

    async def _handle(self, session: _Session, t: str, body: Any) -> None:
        if not isinstance(body, (dict, list)):
            return
        if session.closed or self._session is not session:
            return                                             # a session that was replaced or closed leaves nothing in the cache of the new one
        if t in ("ack", "reject") and isinstance(body, dict):
            future = session.pending.get(str(body.get("cmd_id")))
            if future is not None and not future.done():
                future.set_result({"t": t, **body})
            return
        if t == "accounts" and isinstance(body, list):
            await self._accounts(body)
        elif isinstance(body, dict):
            self._data(t, body)

    async def _accounts(self, items: list[Any]) -> None:
        listed = [{"name": n, "connection": _text(i.get("connection")), "status": _text(i.get("status")), "currency": _text(i.get("currency"), 8)}
                  for i in items[:MAX_ACCOUNTS] if isinstance(i, dict) and (n := _text(i.get("name"))) is not None]
        names = self.cache.set_accounts(listed)
        known = {n: self.cache.reading(n) for n in names}
        listing = [{"identifier": n, "nick": None, "equity": (known[n] or {}).get("net_liq")} for n in names]
        try:
            await asyncio.to_thread(external.sync_accounts, "ninjatrader", listing, key_entry=KEY_ENTRY, db=self.database())
        except Exception as error:                                         # noqa: BLE001  (an account that is not linked has no orders, and says so)
            log.warning("the SiomTrading Futures accounts could not be saved: %s", type(error).__name__)

    def _data(self, t: str, body: dict[str, Any]) -> None:
        if t == "account_update":
            name = _text(body.get("account"))
            if name is None or name not in self.cache.account_names():
                return
            ts = body.get("ts")
            self.cache.set_reading(name, {k: _num(body.get(k)) for k in ACCOUNT_FIELDS}, int(ts) if _num(ts) is not None else None)
            self._activity()
        elif t == "positions":
            name, items = _text(body.get("account")), body.get("items")
            if name is None or not isinstance(items, list):
                return
            rows = [{"instrument": _text(i.get("instrument")), "qty_signed": _num(i.get("qty_signed")), "avg_price": _num(i.get("avg_price")),
                     "open_pl": _num(i.get("open_pl"))} for i in items[:500] if isinstance(i, dict) and _text(i.get("instrument"))]
            self.cache.set_positions(name, rows)
            self._activity()                                   # the last piece of the snapshot of an account can be this one: the reader looks again at once
        elif t == "order":
            record = clean_order(body)
            if record is not None:
                self.cache.put_order(record)
        elif t == "execution":
            record = clean_execution(body)
            if record is not None:
                self.cache.put_execution(record)
        elif t == "quote":
            instrument = _text(body.get("instrument"))
            if instrument is not None:
                self.cache.put_quote({"instrument": instrument, **{k: _num(body.get(k)) for k in ("bid", "ask", "last", "bid_size", "ask_size", "ts")}})

    @staticmethod
    def _activity() -> None:
        """An account changed: the reader of the P&L reads again at once (it keeps its own gap between reads)."""
        try:
            from hokma.broker import pnl

            pnl.on_account_activity("ninjatrader", "UPDATE")
        except Exception:                                                  # noqa: BLE001
            log.info("the reader of the P&L could not be told about an account update")

    # ---- commands to the AddOn ----

    async def _ask(self, session: _Session, t: str, body: dict[str, Any], cmd_id: str, wait: float) -> dict[str, Any]:
        future: asyncio.Future = session.loop.create_future()
        session.pending[cmd_id] = future
        try:
            await self._send(session, t, body)
            return await asyncio.wait_for(future, wait)
        except asyncio.TimeoutError:
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures did not answer") from None
        finally:
            session.pending.pop(cmd_id, None)

    def command(self, t: str, body: dict[str, Any], *, wait: float | None = None) -> dict[str, Any]:
        """Send `place`, `modify`, `cancel` or `flatten` and wait for the answer: {"t": "ack", "cmd_id", "order_id"?} or {"t": "reject", "cmd_id", "code",
        "detail"}. Raises ConnectorError(UNAVAILABLE) when the AddOn is not connected or does not answer in time. Blocking: call it from a thread."""
        if not self.connected():
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures is not connected")
        with self._lock:
            session = self._session
        if session is None:
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures is not connected")
        wait = self.ack if wait is None else wait
        cmd_id = uuid.uuid4().hex
        future = asyncio.run_coroutine_threadsafe(self._ask(session, t, {"cmd_id": cmd_id, **body}, cmd_id, wait), session.loop)
        try:
            return future.result(wait + 2.0)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures did not answer") from None
        except (ConnectorError, asyncio.CancelledError):
            raise
        except Exception:                                                  # noqa: BLE001  (the socket broke while sending)
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures is not connected") from None

    def subscribe(self, instruments: list[str]) -> None:
        """Ask the AddOn to push the quotes of these instruments. Best effort: with no AddOn connected nothing is sent."""
        with self._lock:
            session = self._session
        if session is not None and self.connected():
            asyncio.run_coroutine_threadsafe(self._send(session, "subscribe", {"instruments": list(instruments)}), session.loop)

    async def stop(self) -> None:
        with self._lock:
            session, self._session = self._session, None
        if session is not None:
            session.closed = True
            self._fail_pending(session)
            await self._close(session.ws, 1001, "going_away")


_bridge: Nt8Bridge | None = None
_bridge_lock = threading.Lock()


def get_bridge() -> Nt8Bridge:
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = Nt8Bridge()
        return _bridge


def set_bridge(value: Nt8Bridge | None) -> None:
    """Tests only: the bridge the module uses. None puts the default back."""
    global _bridge
    with _bridge_lock:
        _bridge = value


def addon_status() -> dict[str, Any]:
    return get_bridge().status()


async def startup() -> None:
    """With the app: if a portal session is saved, find out the state of the membership in the background (the card shows it). At most one ask a day."""
    def probe() -> None:
        try:
            service = get_bridge().passes()
            if service.has_session():
                service.ensure_activation()
        except Exception as error:                                         # noqa: BLE001
            log.info("the first check of the membership failed: %s", str(getattr(error, "code", "") or type(error).__name__)[:32])

    threading.Thread(target=probe, daemon=True, name="nt8-membership").start()


async def shutdown() -> None:
    bridge = _bridge
    if bridge is not None:
        await bridge.stop()


@router.websocket("/api/nt8/ws")
async def nt8_socket(ws: WebSocket) -> None:
    await get_bridge().serve(ws)
