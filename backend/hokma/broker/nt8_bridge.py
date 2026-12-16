"""The bridge between Hokma and the NinjaTrader 8 AddOns (SPEC-041, wire contract v3: nt8-addon/PROTOCOL.md has the byte level detail).

Hokma is the server and every AddOn is a client, like the replicator of The Shared Trading with its central broker. The bridge listens on its own port (47651),
OUTSIDE the app of the panel (the API of the panel is never exposed to the network), only on 127.0.0.1 unless the owner turns on "Permitir otros PCs", and then
only for the IPs of the list: any other IP is closed when it connects, before a byte is read (nt8_ws). This module owns:

* the tokens (one per NinjaTrader PC, made by Hokma, shown once, revocable one by one): the credential store keeps only its tk and its last four characters;
* the handshake of each connection, with a proof of knowing the token in both directions (hello with the kid, challenge, auth, auth_ok) and no portal call. The
  two proofs cover the kid and the version of the hello; the machine id and the license word travel in the first ENCRYPTED message of the AddOn (identity), after
  the AddOn checked that Hokma knows the token. Five failed handshakes from one IP in 10 minutes block that IP for 15 minutes. Nothing about an account is read
  before the session is encrypted;
* the encrypted envelopes of both directions, each direction with its own keys (AES-256-CBC and an HMAC-SHA256 over the ciphertext, seq exactly the last one plus
  one; three rejections in a row close the session);
* one token, one NinjaTrader: the token is tied to the machine id of the first NinjaTrader that completes the handshake with it. The same machine id that
  connects again replaces its old session (an encrypted token_end and then close code 4000); another machine id gets an encrypted token_end "in_use" and its own
  close code (4002), and the session in force is not touched. As many tokens as the owner made, all at once;
  a heartbeat every 5 seconds (15 seconds of silence is "disconnected"), a check once an hour of whether the activation of each machine is a day old;
* the cache that the broker reads: one Cache per team, and the view of all of them (`Caches`) that names an account "<team> / <account>";
* the commands to the AddOn that owns the account (place, modify, cancel, flatten), each waiting at most 5 seconds for its ack or reject. An order for a team that
  is not connected is refused at once with `ninjatrader_desconectado` and never queued.

The name of an account of NinjaTrader is not a secret (it is a name, it cannot operate): Hokma shows the real one (Sim101, the name of the funded account). The identifier of the account in Hokma
stays its fingerprint. The token, tk, the activation, the session keys and the
envelopes are never logged. Blocking calls (command, the cache reads) are for threads; the socket side runs in the loop of the app."""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NamedTuple

from cryptography.hazmat.primitives import padding as block_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from hokma.broker import external, nt8_share, nt8_ws
from hokma.broker.external import ConnectorError
from hokma.broker.nt8_pass import version_tuple
log = logging.getLogger("hokma.nt8")

PROTO = 3
PORT = 47651
PAIR_PREFIX = "hk-"                        # the name that Hokma gives to its orders (client_tag): the legs of a pair are <prefix><base>-sl and <prefix><base>-tp
KEY_ENTRY = "hokma.fp.ninjatrader"          # the key of the fingerprints of the accounts (not a token)
TOKENS_ENTRY = "hokma.nt8.tokens"           # JSON list: id (the kid), name, tk, last4, created, mid and bound_at (the machine the token is tied to)
NET_ENTRY = "hokma.nt8.net"                 # JSON: allow_others, ips
TOKEN_PREFIX = "hk3_"
MAX_TOKENS = 20
HEARTBEAT_SECONDS = 5.0
SILENCE_SECONDS = 15.0
CHECK_SECONDS = 3600.0               # how often the bridge looks at whether the activation of a machine is a day old
ACK_SECONDS = 5.0
HELLO_SECONDS = 10.0
MAX_REJECTIONS = 3
MAX_FRAME_CHARS = 2_000_000
MAX_ORDERS = 500
MAX_EXECUTIONS = 500
MAX_ACCOUNTS = 200
MAX_CONNECTIONS = 32                 # open connections that did not finish the handshake, all IPs
FAIL_LIMIT = 5                       # failed handshakes of one IP ...
FAIL_WINDOW_S = 600.0                # ... inside 10 minutes block it ...
BLOCK_S = 900.0                      # ... for 15 minutes
DISCONNECTED = "ninjatrader_desconectado"                    # the word of the error of an order for a PC that is not connected
DISCONNECTED_TEXT = "SiomTrading Futures is not connected"   # what the owner reads (the connector is shown as SiomTrading Futures)
SEPARATOR = " / "

# Close codes the AddOn can read. The reason is always one of these words, never a text of the portal or of a message.
CLOSE_REPLACED = 4000
CLOSE_REVOKED = 4001
CLOSE_IN_USE = 4002
CLOSE_NOT_ALLOWED = 4003
CLOSE_BAD_HANDSHAKE = 4400
CLOSE_BAD_TOKEN = 4401
CLOSE_OUTDATED = 4412
CLOSE_TIMEOUT = 4408
CLOSE_BAD_MESSAGES = 4409

FEATURES = ("data1",)                # auth_ok tells the AddOn what this Hokma receives besides orders and accounts: data1 = the data messages of adenda C (nt8_store)
DATA_LIVE = frozenset({"data_live_hello", "data_batch", "data_event"})                                       # the lane of the live flow: one worker, in order
DATA_TYPES = DATA_LIVE | {"data_stored_req", "data_block", "data_rollovers"}                              # the lane of the historic blocks: another worker, so a big block never holds the live acks

MIN_ADDON_VERSION = (2, 0, 2)        # Hokma 1.7.3: an older AddOn (2.0.1 sends accounts the Accounts tab does not show) is told to update

ACCOUNT_FIELDS = ("net_liq", "cash", "realized_pl", "unrealized_pl", "buying_power")
_HEX = re.compile(r"^[0-9a-f]+$")


def disconnected() -> ConnectorError:
    """The error of every read and every order that needs a NinjaTrader PC that is not connected. error.word is ninjatrader_desconectado."""
    error = ConnectorError(external.UNAVAILABLE, DISCONNECTED_TEXT)
    error.word = DISCONNECTED                                                  # type: ignore[attr-defined]
    return error


def mask_of(name: Any) -> str:
    """How an account of NinjaTrader shows anywhere: four dots and its last four characters."""
    return external.mask(str(name))


# ------------------------------------------------------------------------------------------------------------------ keys and envelopes


def hmac_bytes(key: bytes, *parts: str) -> bytes:
    """HMAC-SHA256 over the parts joined with a line feed (UTF-8)."""
    return hmac.new(key, "\n".join(parts).encode("utf-8"), hashlib.sha256).digest()


def hmac_hex(key: bytes, *parts: str) -> str:
    return hmac_bytes(key, *parts).hex()


def new_token() -> str:
    """hk3_ and the base64url of 32 random bytes (no padding)."""
    return TOKEN_PREFIX + base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def token_bytes(token: Any) -> bytes | None:
    """The 32 bytes of a token, or None when the text is not one."""
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX):
        return None
    body = token[len(TOKEN_PREFIX):]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (ValueError, TypeError):
        return None
    return raw if len(raw) == 32 and base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") == body else None


def token_key(token_raw: bytes) -> bytes:
    """tk = HMAC(token_bytes, "hokma-token-v3"). Hokma keeps tk, never the token."""
    return hmac_bytes(token_raw, "hokma-token-v3")


def kid_of(tk: bytes) -> str:
    """The id of a token on the wire: the first 16 hex characters of HMAC(tk, "hokma-kid"). It names the token without revealing it."""
    return hmac_hex(tk, "hokma-kid")[:16]


class SessionKeys(NamedTuple):
    """The four keys of one connection. Each direction has its own pair, so an envelope that one side sealed is never accepted back by that same side (a
    reflection): a2h is AddOn to Hokma, h2a is Hokma to AddOn."""

    enc_a2h: bytes
    enc_h2a: bytes
    mac_a2h: bytes
    mac_h2a: bytes


def proof_of(tk: bytes, who: str, kid: str, version: str, nonce_a: str, nonce_h: str) -> str:
    """The proof of the handshake, who = "a" (the AddOn) or "h" (Hokma): hex(HMAC(tk, "hokma-auth-<who>", kid, addon_version, nonce_a, nonce_h)). It covers what the
    hello said (the kid and the version), so neither can change on the way without the proof failing."""
    return hmac_hex(tk, "hokma-auth-" + who, kid, version, nonce_a, nonce_h)


def session_keys(tk: bytes, nonce_a: str, nonce_h: str) -> SessionKeys:
    """The keys of one connection: HMAC(session_key, "enc-a2h" | "enc-h2a" | "mac-a2h" | "mac-h2a"), session_key = HMAC(tk, "hokma-session" nonce_a nonce_h)."""
    session = hmac_bytes(tk, "hokma-session", nonce_a, nonce_h)
    return SessionKeys(hmac_bytes(session, "enc-a2h"), hmac_bytes(session, "enc-h2a"), hmac_bytes(session, "mac-a2h"), hmac_bytes(session, "mac-h2a"))


def seal(enc_key: bytes, mac_key: bytes, t: str, body: Any, seq: int, now_ms: int, *, msg_id: str | None = None, iv: bytes | None = None) -> str:
    """One envelope as JSON text: {"seq", "ct", "mac"}. ct = base64(iv + AES-256-CBC PKCS7 of {"t","id","ts","body"}); the body travels as text (a serialized JSON).
    mac = hex(HMAC(mac_key, seq \n ct))."""
    inner = json.dumps({"t": t, "id": msg_id or str(uuid.uuid4()), "ts": now_ms, "body": json.dumps(body, separators=(",", ":"))}, separators=(",", ":"))
    return seal_inner(enc_key, mac_key, inner, seq, iv)


def seal_inner(enc_key: bytes, mac_key: bytes, inner: str, seq: int, iv: bytes | None = None) -> str:
    iv = iv if iv is not None else secrets.token_bytes(16)
    padder = block_padding.PKCS7(128).padder()
    encryptor = Cipher(algorithms.AES(enc_key), modes.CBC(iv)).encryptor()
    ct = base64.b64encode(iv + encryptor.update(padder.update(inner.encode("utf-8")) + padder.finalize()) + encryptor.finalize()).decode("ascii")
    return json.dumps({"seq": seq, "ct": ct, "mac": hmac_hex(mac_key, str(seq), ct)}, separators=(",", ":"))


class Rejected(Exception):
    """An envelope that does not pass. The word says why for the tests and the debug log; it is never sent back."""


def open_envelope(enc_key: bytes, mac_key: bytes, raw: str, last_seq: int) -> dict[str, Any]:
    """Open one envelope: shape, mac (constant time) FIRST, seq exactly the last accepted one plus one, and only then the decryption. Returns the message with its body
    parsed into an object. The keys are the ones of the direction the envelope comes IN: an envelope sealed in the other direction does not pass the mac. ts is
    informative: two PCs may have clocks that differ by more than 30 seconds. Raises Rejected ("replay" for a seq already seen, "seq_gap" for one that skips)."""
    try:
        outer = json.loads(raw)
    except ValueError:
        raise Rejected("malformed") from None
    if not isinstance(outer, dict):
        raise Rejected("malformed")
    seq, ct, mac = outer.get("seq"), outer.get("ct"), outer.get("mac")
    if isinstance(seq, bool) or not isinstance(seq, int) or not isinstance(ct, str) or not isinstance(mac, str):
        raise Rejected("malformed")
    if not hmac.compare_digest(hmac_hex(mac_key, str(seq), ct).encode("ascii"), mac.encode("utf-8")):
        raise Rejected("bad_mac")
    if seq <= last_seq:
        raise Rejected("replay")
    if seq != last_seq + 1:
        raise Rejected("seq_gap")
    try:
        blob = base64.b64decode(ct, validate=True)
        if len(blob) < 32 or len(blob) % 16:
            raise ValueError
        decryptor = Cipher(algorithms.AES(enc_key), modes.CBC(blob[:16])).decryptor()
        unpadder = block_padding.PKCS7(128).unpadder()
        inner = json.loads((unpadder.update(decryptor.update(blob[16:]) + decryptor.finalize()) + unpadder.finalize()).decode("utf-8"))
        t, msg_id, ts, body = (inner.get(k) for k in ("t", "id", "ts", "body"))
        if not isinstance(t, str) or not isinstance(msg_id, str) or isinstance(ts, bool) or not isinstance(ts, int) or not isinstance(body, str):
            raise ValueError
        parsed = json.loads(body)
    except (ValueError, TypeError, AttributeError):
        raise Rejected("malformed") from None
    return {"t": t, "id": msg_id, "seq": seq, "ts": ts, "body": parsed}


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
            self.received = 0                         # how many accounts the last list of the AddOn had, before dropping the ones without a usable name
            self.last_data: float | None = None

    def export(self) -> dict[str, Any]:
        """Everything the cache holds that a reader needs, as plain data (see nt8_share)."""
        with self._lock:
            return {"accounts": {n: dict(v) for n, v in self._accounts.items()}, "readings": {n: dict(v) for n, v in self._readings.items()},
                    "positions": {n: [dict(i) for i in v] for n, v in self._positions.items()},
                    "orders": {n: [dict(o) for o in book.values()] for n, book in self._orders.items()},
                    "executions": {n: [dict(r) for r in v] for n, v in self._executions.items()},
                    "last_data": self.last_data}

    @classmethod
    def load(cls, data: dict[str, Any], clock: Callable[[], float] = time.time) -> "Cache":
        """A cache filled from `export`, for a process that has no AddOn of its own."""
        cache = cls(clock)
        accounts = data.get("accounts") if isinstance(data.get("accounts"), dict) else {}
        cache.set_accounts([{"name": n, **{k: v.get(k) for k in ("connection", "status", "currency")}} for n, v in accounts.items() if isinstance(v, dict)])
        for name, reading in (data.get("readings") or {}).items():
            if isinstance(reading, dict) and name in accounts:
                fields = {k: _num(reading.get(k)) for k in ACCOUNT_FIELDS}
                cache.set_reading(name, fields, reading.get("ts") if isinstance(reading.get("ts"), int) else None)
        for name, rows in (data.get("positions") or {}).items():
            if isinstance(rows, list) and name in accounts:
                cache.set_positions(name, [r for r in rows if isinstance(r, dict)])
        for rows in (data.get("orders") or {}).values():
            for record in rows if isinstance(rows, list) else []:
                if isinstance(record, dict) and record.get("account") and record.get("order_id"):
                    cache.put_order(record)
        for rows in (data.get("executions") or {}).values():
            for record in rows if isinstance(rows, list) else []:
                if isinstance(record, dict) and record.get("account") and record.get("exec_id"):
                    cache.put_execution(record)
        last = data.get("last_data")
        cache.last_data = float(last) if isinstance(last, (int, float)) and not isinstance(last, bool) else None
        return cache

    def mark_offline(self) -> None:
        """The AddOn of this team is gone: its accounts stay listed (the others must not archive them) but nothing it said is believed any more."""
        with self._lock:
            self._readings, self._positions, self._orders, self._executions, self._quotes = {}, {}, {}, {}, {}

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



# ------------------------------------------------------------------------------------------------------------------ tokens, network, attempts


class TokenBook:
    """The tokens Hokma made, in the credential store (entry hokma.nt8.tokens). Per token: id (its kid), the name of the team, tk, the last four characters of the
    token and the date. The token itself is not kept: when it is lost it is revoked and another one is made."""

    def __init__(self, store: Callable[[], Any], clock: Callable[[], float] = time.time) -> None:
        self._store, self._clock = store, clock
        self._lock = threading.Lock()
        self._memory: list[dict[str, Any]] | None = None       # read once: the broker asks for the teams on every read of an account

    def _load(self) -> list[dict[str, Any]]:
        if self._memory is None:
            saved = self._store().get(TOKENS_ENTRY)
            try:
                data = json.loads(saved) if saved else []
            except ValueError:
                data = []
            self._memory = [e for e in data if isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("tk"), str)] if isinstance(data, list) else []
        return [dict(e) for e in self._memory]

    def _save(self, entries: list[dict[str, Any]]) -> None:
        self._store().set(TOKENS_ENTRY, json.dumps(entries, separators=(",", ":")))
        self._memory = [dict(e) for e in entries]

    @staticmethod
    def public(entry: dict[str, Any]) -> dict[str, Any]:
        """What the panel may see of a token: never tk."""
        return {"id": entry["id"], "name": entry.get("name") or "", "last4": entry.get("last4") or "", "created_at": entry.get("created")}

    def list(self) -> list[dict[str, Any]]:
        return [self.public(e) for e in self._load()]

    def entries(self) -> list[dict[str, Any]]:
        return self._load()

    def get(self, kid: str) -> dict[str, Any] | None:
        for entry in self._load():
            if entry["id"] == kid:
                return entry
        return None

    def create(self, name: str | None = None) -> tuple[dict[str, Any], str]:
        """A new token for a team. Returns (public entry, the full token): the full token is shown ONCE and never kept. ValueError("name_taken" | "bad_name" |
        "too_many") when it cannot be made."""
        with self._lock:
            entries = self._load()
            if len(entries) >= MAX_TOKENS:
                raise ValueError("too_many")
            taken = {str(e.get("name") or "").casefold() for e in entries}
            if name is None or not str(name).strip():
                n = 1
                while f"NinjaTrader {n}".casefold() in taken:
                    n += 1
                name = f"NinjaTrader {n}"
            name = str(name).strip()
            if len(name) > 40 or any(ord(c) < 32 for c in name):
                raise ValueError("bad_name")
            if name.casefold() in taken:
                raise ValueError("name_taken")
            token = new_token()
            tk = token_key(token_bytes(token) or b"")
            entry = {"id": kid_of(tk), "name": name, "tk": tk.hex(), "last4": token[-4:], "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._clock()))}
            entries.append(entry)
            self._save(entries)
            return self.public(entry), token

    def bind(self, kid: str, mid: str) -> bool | None:
        """Tie the token to the machine id of the first NinjaTrader that completes the handshake with it (an old entry without one is tied by its next
        connection). True when the token is tied to `mid` (now or before), False when it is tied to another machine, None when there is no such token."""
        with self._lock:
            entries = self._load()
            entry = next((e for e in entries if e["id"] == kid), None)
            if entry is None:
                return None
            if isinstance(entry.get("mid"), str) and entry["mid"]:
                return same(entry["mid"], mid)
            entry["mid"] = mid
            entry["bound_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._clock()))
            self._save(entries)
            return True

    def revoke(self, kid: str) -> dict[str, Any] | None:
        """Delete a token (and with it the machine id it was tied to). Returns its public entry, or None when there is none with that id."""
        with self._lock:
            entries = self._load()
            kept = [e for e in entries if e["id"] != kid]
            if len(kept) == len(entries):
                return None
            found = next(e for e in entries if e["id"] == kid)
            self._save(kept)
            return self.public(found)


class NetSettings:
    """Who may connect: only this PC, or also the IPs of a list (entry hokma.nt8.net)."""

    def __init__(self, store: Callable[[], Any]) -> None:
        self._store = store
        self.allow_others = False
        self.ips: list[str] = []

    def load(self) -> None:
        try:
            data = json.loads(self._store().get(NET_ENTRY) or "{}")
        except Exception:                                                  # noqa: BLE001  (no store: only this PC)
            data = {}
        if isinstance(data, dict):
            self.allow_others = data.get("allow_others") is True
            self.ips = [i for i in data.get("ips", []) if isinstance(i, str)] if isinstance(data.get("ips"), list) else []

    @staticmethod
    def parse_ips(value: Any) -> list[str]:
        """A list of IPv4 addresses from a list or a text separated by commas, spaces or semicolons. ValueError("bad_ips") when one is not an IPv4 address."""
        items = re.split(r"[,; \t\r\n]+", value) if isinstance(value, str) else value
        if not isinstance(items, list):
            raise ValueError("bad_ips")
        out: list[str] = []
        for item in items:
            if not isinstance(item, str) or not item.strip():
                continue
            try:
                found = str(ipaddress.IPv4Address(item.strip()))
            except ValueError:
                raise ValueError("bad_ips") from None
            if found not in out:
                out.append(found)
        return out

    def save(self, allow_others: bool, ips: Any) -> None:
        parsed = self.parse_ips(ips)
        self._store().set(NET_ENTRY, json.dumps({"allow_others": bool(allow_others), "ips": parsed}, separators=(",", ":")))
        self.allow_others, self.ips = bool(allow_others), parsed

    def allows(self, ip: str) -> bool:
        """This PC always; any other IP only with the switch on and in the list."""
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if address.is_loopback:
            return True
        return self.allow_others and str(address) in self.ips


class Limiter:
    """Five failed handshakes from one IP in 10 minutes block it for 15 minutes. A blocked IP is closed before a byte is read."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}
        self._blocked: dict[str, float] = {}
        self.rejected = 0
        self.last_ip: str | None = None

    def blocked(self, ip: str) -> bool:
        with self._lock:
            until = self._blocked.get(ip)
            if until is None:
                return False
            if self._clock() < until:
                return True
            self._blocked.pop(ip, None)
            return False

    def blocked_ips(self) -> list[str]:
        with self._lock:
            now = self._clock()
            for ip in [i for i, until in self._blocked.items() if now >= until]:
                self._blocked.pop(ip)
            return list(self._blocked)

    def fail(self, ip: str) -> bool:
        """Count a failed handshake. True when this one blocked the IP."""
        with self._lock:
            now = self._clock()
            self.rejected += 1
            self.last_ip = ip
            if len(self._fails) >= 512 and ip not in self._fails:
                self._fails = {i: [t for t in times if now - t < FAIL_WINDOW_S] for i, times in self._fails.items()}
                self._fails = {i: times for i, times in self._fails.items() if times}
            times = [t for t in self._fails.get(ip, []) if now - t < FAIL_WINDOW_S] + [now]
            if len(times) >= FAIL_LIMIT:
                self._blocked[ip] = now + BLOCK_S
                self._fails.pop(ip, None)
                return True
            self._fails[ip] = times
            return False


# ------------------------------------------------------------------------------------------------------------------ the session


class _Session:
    def __init__(self, ws: nt8_ws.Ws, keys: SessionKeys, kid: str, name: str, ip: str, session_id: str, version: str, mid: str, license_state: str,
                 loop: asyncio.AbstractEventLoop, now: float, cache: "Cache") -> None:
        self.ws, self.keys, self.kid, self.name, self.ip = ws, keys, kid, name, ip
        self.id, self.version, self.mid, self.license, self.loop, self.cache = session_id, version, mid, license_state, loop, cache
        self.seq_out = 0
        self.last_seq_in = 0
        self.rejections = 0
        self.last_rx = now                       # monotonic seconds of the last accepted envelope
        self.last_tx = now
        self.pending: dict[str, asyncio.Future] = {}
        self.send_lock = asyncio.Lock()
        self.closed = False
        self.abrupt = False                      # it ended without a close frame (the PC or the network went away) or with no sign of life: the only end that is told


class Caches:
    """What the broker reads: the cache of every team in one view. An account is named "<team> / <account>", so two PCs can both have a Sim101. A team that is
    not connected keeps its accounts listed (they must not be archived) with no readings, so the account is "not ready" until it comes back."""

    def __init__(self, bridge: "Nt8Bridge") -> None:
        self._bridge = bridge

    def _teams(self) -> list[tuple[str, "Cache", bool]]:
        return self._bridge._teams()

    def resolve(self, full: Any) -> tuple[str, str, "Cache", bool] | None:
        """(kid, native account, cache, connected) of the team that owns the account named "<team> / <account>", or None."""
        text = str(full)
        for kid, name, cache, connected in self._bridge._team_rows():
            prefix = name + SEPARATOR
            if text.startswith(prefix) and text[len(prefix):] in cache.account_names():
                return kid, text[len(prefix):], cache, connected
        return None

    def _one(self, full: str) -> tuple[str, "Cache"] | None:
        found = self.resolve(full)
        return None if found is None else (found[1], found[2])

    def now(self) -> float:
        return self._bridge.now()

    @property
    def last_data(self) -> float | None:
        stamps = [c.last_data for _n, c, _ok in self._teams() if c.last_data is not None]
        return max(stamps) if stamps else None

    def account_names(self) -> list[str]:
        return [f"{name}{SEPARATOR}{a}" for name, cache, _ok in self._teams() for a in cache.account_names()]

    def account_info(self, name: str) -> dict[str, Any] | None:
        one = self._one(name)
        return None if one is None else one[1].account_info(one[0])

    def account_ready(self, name: str) -> bool:
        found = self.resolve(name)
        return found is not None and found[3] and found[2].account_ready(found[1])

    def snapshot_complete(self) -> bool:
        live = [c for _n, c, ok in self._teams() if ok]
        return bool(live) and all(c.snapshot_complete() for c in live)

    def reading(self, name: str) -> dict[str, Any] | None:
        one = self._one(name)
        return None if one is None else one[1].reading(one[0])

    def positions(self, name: str) -> list[dict[str, Any]]:
        one = self._one(name)
        return [] if one is None else one[1].positions(one[0])

    def orders(self, name: str) -> list[dict[str, Any]]:
        one = self._one(name)
        return [] if one is None else one[1].orders(one[0])

    def order(self, name: str, order_id: str) -> dict[str, Any] | None:
        one = self._one(name)
        return None if one is None else one[1].order(one[0], order_id)

    def executions(self, name: str, order_id: str | None = None) -> list[dict[str, Any]]:
        one = self._one(name)
        return [] if one is None else one[1].executions(one[0], order_id)

    def quote(self, instrument: str) -> dict[str, Any] | None:
        for _n, cache, ok in self._teams():
            found = cache.quote(instrument) if ok else None
            if found is not None:
                return found
        return None


class Nt8Bridge:
    """The server of the AddOn sockets and the cache of what they push. One per process (get_bridge); tests build their own."""

    def __init__(self, passes: Any = None, db: Any = None, *, clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 tick: float = 1.0, heartbeat: float = HEARTBEAT_SECONDS, silence: float = SILENCE_SECONDS, check: float = CHECK_SECONDS,
                 ack: float = ACK_SECONDS, hello: float = HELLO_SECONDS, port: int = PORT, host_ip: str | None = None, data: Any = None) -> None:
        self._passes = passes
        self._db = db
        self._data_store = data                   # the store of the data messages (hokma.market.nt8_store.Nt8Store); made on first use in the data folder of Hokma
        self._data_pools: dict[str, ThreadPoolExecutor] = {}
        self._clock, self._mono = clock, mono
        self.tick, self.heartbeat, self.silence, self.check, self.ack, self.hello = tick, heartbeat, silence, check, ack, hello
        self.port = port
        self.host_ip = host_ip                    # test hook: the address to bind when the network switch is off (default 127.0.0.1)
        self.tokens = TokenBook(lambda: self.passes().store(), clock)
        self.net = NetSettings(lambda: self.passes().store())
        self.limiter = Limiter(clock)
        self.cache = Caches(self)
        self._sessions: dict[str, _Session] = {}         # by kid: the AddOns connected now
        self._offline: dict[str, Cache] = {}             # by kid: the last accounts of a team whose AddOn went away
        self._seen: dict[str, dict[str, Any]] = {}       # by kid: {ip, version, at} of the last session of each team
        self._lock = threading.Lock()
        self._quote_listeners: list[Callable[[dict[str, Any]], None]] = []   # who wants every quote the moment it arrives (the live data of a desk, task 3824)
        self.outdated: set[str] = set()                  # kids whose AddOn was refused for its version
        self.loop: asyncio.AbstractEventLoop | None = None       # the loop of the sockets, for the callers that live in a thread
        self._server: asyncio.base_events.Server | None = None
        self.listen_error: str | None = None
        self._open = 0
        self._handshaking: dict[int, tuple[nt8_ws.Ws, str]] = {}   # the sockets that did not finish the handshake: (ws, ip) by id
        self._background: set[asyncio.Future] = set()    # tasks that nobody awaits (the activation after ready): kept so they are not collected half way
        self.share_dir: Any = None                       # where the state is written for the other processes (the app sets it; tests leave it None)
        self._shared_mono = 0.0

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
        """The clock of the bridge in seconds (the one that stamps received in the cache)."""
        return self._clock()

    # ---- the teams ----

    def _team_rows(self) -> list[tuple[str, str, "Cache", bool]]:
        """(kid, team name, cache, connected) for every token that exists."""
        try:
            entries = self.tokens.entries()
        except Exception:                                                  # noqa: BLE001  (the store is not available: no teams)
            return []
        rows = []
        with self._lock:
            sessions, offline = dict(self._sessions), dict(self._offline)
        for entry in entries:
            session = sessions.get(entry["id"])
            if session is not None and not session.closed:
                rows.append((entry["id"], entry.get("name") or "", session.cache, True))
            elif entry["id"] in offline:
                rows.append((entry["id"], entry.get("name") or "", offline[entry["id"]], False))
        return rows

    def _teams(self) -> list[tuple[str, "Cache", bool]]:
        return [(name, cache, ok) for _kid, name, cache, ok in self._team_rows()]

    # ---- state for the readers and the card ----

    def _alive(self, session: _Session) -> bool:
        return not session.closed and self._mono() - session.last_rx <= self.silence

    def add_quote_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        """`listener(record)` runs for every quote an AddOn pushes, on the socket thread: it must not block (hand the record to another loop and return)."""
        with self._lock:
            if listener not in self._quote_listeners:
                self._quote_listeners.append(listener)

    def remove_quote_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if listener in self._quote_listeners:
                self._quote_listeners.remove(listener)

    def _push_quote(self, record: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._quote_listeners)
        for listener in listeners:
            try:
                listener(dict(record))
            except Exception:                                              # noqa: BLE001  (a listener never breaks the data path; its error is not logged with the data)
                log.warning("a quote listener failed")

    def connected(self) -> bool:
        """True when at least one AddOn is connected."""
        with self._lock:
            sessions = list(self._sessions.values())
        return any(self._alive(s) for s in sessions)

    def teams(self) -> list[dict[str, Any]]:
        """For the card: one row per token, {id, name, last4, created_at, connected, ip, version, accounts, account_masks, last_seen}. Accounts only by mask."""
        try:
            tokens = self.tokens.list()
        except Exception:                                                  # noqa: BLE001
            return []
        with self._lock:
            sessions, offline, seen = dict(self._sessions), dict(self._offline), dict(self._seen)
        rows = []
        for token in tokens:
            session = sessions.get(token["id"])
            live = session is not None and self._alive(session)
            cache = session.cache if live else offline.get(token["id"])
            names = cache.account_names() if cache is not None else []
            last = seen.get(token["id"]) or {}
            rows.append({**token, "connected": live, "ip": session.ip if live else last.get("ip"), "version": session.version if live else last.get("version"),
                         "outdated": token["id"] in self.outdated, "accounts": len(names), "accounts_received": cache.received if cache is not None else 0,
                         "last_seen": last.get("at")})
        return rows

    def status(self) -> dict[str, Any]:
        """For the card of the Connections screen: {connected, version, accounts, account_masks, last_data_age_s, license, outdated, blocked, snapshot_complete,
        platform, name, teams, listening, listen_error, allow_others, ips, port, rejected, last_ip, blocked_ips}."""
        teams = self.teams()
        live = [t for t in teams if t["connected"]]
        last = self.cache.last_data
        with self._lock:
            licenses = [s.license for s in self._sessions.values() if not s.closed]
        license_state = "licensed" if "licensed" in licenses else (licenses[0] if licenses else None)
        return {"connected": bool(live), "version": live[0]["version"] if live else None, "accounts": sum(t["accounts"] for t in live),
                "accounts_received": sum(t.get("accounts_received", 0) for t in live),
                "last_data_age_s": None if last is None else max(0, int(self._clock() - last)),
                "license": license_state, "outdated": bool(self.outdated), "blocked": self.passes().blocked(),
                "snapshot_complete": bool(live) and self.cache.snapshot_complete(), "platform": external.PLATFORMS["ninjatrader"],
                "name": external.BROKER_NAMES["ninjatrader"], "teams": teams, "listening": self._server is not None, "listen_error": self.listen_error,
                "allow_others": self.net.allow_others, "ips": list(self.net.ips), "port": self.port, "rejected": self.limiter.rejected,
                "last_ip": self.limiter.last_ip, "blocked_ips": self.limiter.blocked_ips()}

    # ---- tokens and network: what the card asks ----

    async def revoke(self, kid: str) -> bool:
        """Revoke a token: the team stops at once (its session closes with 4001), the others go on."""
        found = await asyncio.to_thread(self.tokens.revoke, kid)
        if found is None:
            return False
        with self._lock:
            session = self._sessions.pop(kid, None)
            self._offline.pop(kid, None)
            self._seen.pop(kid, None)
        self.outdated.discard(kid)
        if session is not None:
            session.closed = True
            self._fail_pending(session)
            await self._token_end(session, "revoked")
            await session.ws.close(CLOSE_REVOKED, "token_revoked")
            await asyncio.to_thread(self._after_loss)
        return True

    async def apply_network(self, allow_others: bool, ips: Any) -> None:
        """The owner pressed Aplicar: save the switch and the list, listen again on the right address and close the remote sessions that are no longer allowed."""
        await asyncio.to_thread(self.net.save, allow_others, ips)
        await self._listen()
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            if not self.net.allows(session.ip):
                await session.ws.close(CLOSE_NOT_ALLOWED, "not_allowed")
        for ws, ip in list(self._handshaking.values()):                    # a handshake in course of an IP that is no longer allowed ends too
            if not self.net.allows(ip):
                await ws.close(CLOSE_NOT_ALLOWED, "not_allowed")

    # ---- the server ----

    async def start(self) -> None:
        """Start listening (on its own port, outside the app of the panel)."""
        self.loop = asyncio.get_running_loop()
        await asyncio.to_thread(self._load_net)
        await self._listen()

    def _load_net(self) -> None:
        try:
            self.net.load()
        except Exception:                                                  # noqa: BLE001  (no store: only this PC)
            log.info("the network settings of the AddOn port could not be read: only this PC is allowed")

    async def _listen(self) -> None:
        if self._server is not None:
            # close() already releases the listening sockets, so the port can be bound again at once. wait_closed() is not awaited: from Python 3.12 it waits for
            # every open connection too, and the sessions that are live (and the handshakes in course) end only after this call
            self._server.close()
            self._server = None
        host = "0.0.0.0" if self.net.allow_others else (self.host_ip or "127.0.0.1")
        try:
            self._server = await asyncio.start_server(self._client, host, self.port, limit=nt8_ws.MAX_BYTES + 64)
        except OSError as error:
            self.listen_error = "port_busy"
            log.warning("the AddOn port is not available: %s", type(error).__name__)
            return
        self.listen_error = None
        if self.port == 0:
            self.port = self._server.sockets[0].getsockname()[1]

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        ip = str(peer[0]) if peer else ""
        # the door: an IP that is not allowed, or is blocked, is closed before a byte is read
        if not self.net.allows(ip) or self.limiter.blocked(ip) or self._open >= MAX_CONNECTIONS:
            writer.close()
            return
        self._open += 1
        counted = True
        ws = None
        session: _Session | None = None
        try:
            ws = await nt8_ws.upgrade(reader, writer, self.hello)
            if ws is None:
                return
            self._handshaking[id(ws)] = (ws, ip)
            try:
                session = await self._handshake(ws, ip)
            finally:
                self._handshaking.pop(id(ws), None)
            self._open -= 1
            counted = False
            if session is not None:
                await self._run(session)
        except nt8_ws.WsClosed as gone:
            if session is not None and gone.code == 1006:                  # a write to a dead socket: it fell
                session.abrupt = True
        except asyncio.CancelledError:
            pass
        except Exception as error:                                         # noqa: BLE001  (never the text: it may quote a frame)
            log.warning("the NinjaTrader socket ended with an error: %s", type(error).__name__)
        finally:
            if counted:
                self._open -= 1
            if session is not None:
                await self._drop(session)
            if ws is not None:
                await ws.close()

    @staticmethod
    def _plain(raw: str) -> dict[str, Any] | None:
        """A frame of the handshake {"t", "body": object}; None when it is not one."""
        try:
            frame = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(frame, dict) or not isinstance(frame.get("t"), str) or not isinstance(frame.get("body"), dict):
            return None
        return frame

    @staticmethod
    async def _send_plain(ws: nt8_ws.Ws, t: str, body: dict[str, Any]) -> None:
        await ws.send(json.dumps({"t": t, "body": body}, separators=(",", ":")))

    async def _recv_raw(self, ws: nt8_ws.Ws, ip: str) -> str:
        """The next raw frame of the handshake within the time of the handshake. A client that stays silent counts as a failed handshake of its IP. Raises WsClosed."""
        try:
            return await asyncio.wait_for(ws.recv(), self.hello)
        except asyncio.TimeoutError:
            self.limiter.fail(ip)
            await ws.close(CLOSE_TIMEOUT, "handshake_timeout")
            raise nt8_ws.WsClosed(CLOSE_TIMEOUT, "handshake_timeout") from None

    async def _next(self, ws: nt8_ws.Ws, ip: str) -> dict[str, Any] | None:
        """The next plain frame of the handshake; None when it is not a frame. Raises WsClosed."""
        return self._plain(await self._recv_raw(ws, ip))

    async def _refuse(self, ws: nt8_ws.Ws, ip: str, code: str) -> None:
        """A handshake that failed: count it against the IP (five in ten minutes block it), say so and close."""
        blocked = self.limiter.fail(ip)
        log.info("an AddOn handshake was refused (%s)%s", code, ", the IP is blocked for 15 minutes" if blocked else "")
        try:
            await self._send_plain(ws, "auth_fail", {"code": code})
        except nt8_ws.WsClosed:
            pass
        await ws.close(CLOSE_BAD_TOKEN, code)

    async def _malformed(self, ws: nt8_ws.Ws, ip: str, word: str) -> None:
        """A hello, an auth or an identity that is not what the contract says: it counts against the IP like a wrong proof, and the connection closes (4400)."""
        blocked = self.limiter.fail(ip)
        log.info("an AddOn handshake was malformed (%s)%s", word, ", the IP is blocked for 15 minutes" if blocked else "")
        await ws.close(CLOSE_BAD_HANDSHAKE, word)

    async def _handshake(self, ws: nt8_ws.Ws, ip: str) -> _Session | None:
        """hello, challenge, auth, auth_ok, and then the first encrypted message of the AddOn (identity). NOTHING of what the client says changes the state of Hokma
        (its version, the activation, the card) until its proof has been verified: until then it is a stranger. The machine id and the license word are only read
        from the encrypted identity, so they are authenticated by the session itself."""
        frame = await self._next(ws, ip)
        body = frame["body"] if frame and frame["t"] == "hello" else None
        if body is None:
            await self._malformed(ws, ip, "bad_hello")
            return None
        if body.get("proto") != PROTO:
            # not counted: an AddOn of another version is not an attack, and counting it would block the IP of the owner right after he updates
            await ws.close(CLOSE_OUTDATED, "actualiza")
            return None
        kid, nonce_a, version = body.get("kid"), body.get("nonce"), body.get("addon_version")
        if (not isinstance(kid, str) or len(kid) != 16 or not _HEX.match(kid) or not isinstance(nonce_a, str) or len(nonce_a) != 32 or not _HEX.match(nonce_a)
                or not isinstance(version, str) or not 1 <= len(version) <= 32):
            await self._malformed(ws, ip, "bad_hello")
            return None
        entry = await asyncio.to_thread(self.tokens.get, kid)
        if entry is None:
            await self._refuse(ws, ip, "bad_token")
            return None
        tk = bytes.fromhex(entry["tk"])
        nonce_h = secrets.token_hex(16)
        await self._send_plain(ws, "challenge", {"nonce": nonce_h})
        reply = await self._next(ws, ip)
        auth = reply["body"] if reply and reply["t"] == "auth" else None
        if auth is None or not isinstance(auth.get("proof"), str):
            await self._malformed(ws, ip, "bad_auth")
            return None
        if not same(auth.get("proof"), proof_of(tk, "a", kid, version, nonce_a, nonce_h)):
            await self._refuse(ws, ip, "bad_token")
            return None
        # ---- the AddOn knows the token. Hokma proves it too and the rest of the talk is encrypted, in its own key for each direction ----
        session_id = str(uuid.uuid4())
        await self._send_plain(ws, "auth_ok", {"proof": proof_of(tk, "h", kid, version, nonce_a, nonce_h), "session_id": session_id, "features": list(FEATURES)})
        keys = session_keys(tk, nonce_a, nonce_h)
        try:
            first = open_envelope(keys.enc_a2h, keys.mac_a2h, await self._recv_raw(ws, ip), 0)
        except Rejected:
            await ws.close(CLOSE_BAD_HANDSHAKE, "bad_identity")
            return None
        who = first["body"]
        mid, license_state = (who.get("mid"), who.get("license")) if isinstance(who, dict) else (None, None)
        if first["t"] != "identity" or not isinstance(mid, str) or len(mid) != 64 or not _HEX.match(mid) or license_state not in ("licensed", "expired", "none"):
            await ws.close(CLOSE_BAD_HANDSHAKE, "bad_identity")
            return None
        # ---- the AddOn is who it says: from here its version and its state count ----
        passes = self.passes()
        current = await asyncio.to_thread(passes.current_activation, mid)
        seen = version_tuple(version)
        if (seen is not None and seen < MIN_ADDON_VERSION) or (current is not None and current.refuses(version)):
            self.outdated.add(kid)
            log.info("the AddOn %s is older than the activation allows", version[:32])
            await ws.close(CLOSE_OUTDATED, "actualiza")
            return None
        self.outdated.discard(kid)
        session = _Session(ws, keys, kid, str(entry.get("name") or ""), ip, session_id, version[:32], mid, license_state, asyncio.get_running_loop(), self._mono(),
                           Cache(self._clock))
        session.last_seq_in = first["seq"]
        # The token and the IP were checked a few awaits ago: the owner may have revoked the token or closed the door since. They are checked again, under the lock
        # that revoke and apply_network take to look for sessions, so a session that is installed here is always seen by them.
        with self._lock:
            refused = None
            old = None
            bound = self._bind(kid, mid)
            if bound is None:
                refused = "revoked"
            elif not self.net.allows(ip):
                refused = "not_allowed"
            elif bound is False:
                refused = "in_use"
            else:
                old = self._sessions.get(kid)
                self._sessions[kid] = session
                self._offline.pop(kid, None)
                self._seen[kid] = {"ip": ip, "version": session.version, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._clock()))}
        if refused == "revoked":
            await self._token_end(session, "revoked")
            await ws.close(CLOSE_REVOKED, "token_revoked")
            return None
        if refused == "in_use":
            # Another NinjaTrader owns this token: only this connection ends. The session in force is not touched (nothing was installed, nothing is closed).
            await self._token_end(session, "in_use")
            await ws.close(CLOSE_IN_USE, "in_use")
            log.info("a second NinjaTrader tried to use a token that is in use")
            return None
        if refused is not None:
            await ws.close(CLOSE_NOT_ALLOWED, "not_allowed")
            return None
        ws.max_bytes = nt8_ws.MAX_BYTES
        passes.use_machine(mid)
        passes.addon_version = version[:32]
        if old is not None:
            await self._replaced(old)
        await self._send(session, "ready", {"session_id": session.id})
        task = asyncio.ensure_future(self._activate(session, at_connect=True))
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        await self._send(session, "snapshot", {})
        log.info("the SiomTrading Futures AddOn %s is connected", session.version or "(no version)")
        return session

    async def _token_end(self, session: _Session, reason: str) -> None:
        """Tell the AddOn, inside its encrypted session, that this token is over (revoked, or taken by another NinjaTrader): only that message, never a close code,
        makes the AddOn stop trying. Best effort: the socket may be gone."""
        try:
            await self._send(session, "token_end", {"reason": reason})
        except (nt8_ws.WsClosed, OSError):
            pass

    async def _replaced(self, old: _Session) -> None:
        old.closed = True
        self._fail_pending(old)
        await self._token_end(old, "replaced")
        await old.ws.close(CLOSE_REPLACED, "replaced")

    @staticmethod
    def _fail_pending(session: _Session) -> None:
        for future in list(session.pending.values()):
            if not future.done():
                future.set_exception(disconnected())
        session.pending.clear()

    async def _drop(self, session: _Session) -> None:
        was_current = False
        with self._lock:
            if self._sessions.get(session.kid) is session:
                self._sessions.pop(session.kid, None)
                was_current = True
                session.cache.mark_offline()
                if self.tokens_has(session.kid):
                    self._offline[session.kid] = session.cache
        session.closed = True
        self._fail_pending(session)
        if was_current:
            log.info("a SiomTrading Futures AddOn is disconnected")
            await asyncio.to_thread(self._after_loss, session.abrupt)

    def _bind(self, kid: str, mid: str) -> bool | None:
        """TokenBook.bind that never raises: None (no token, or the store is not available), True (tied to this machine), False (tied to another one)."""
        try:
            return self.tokens.bind(kid, mid)
        except Exception:                                                  # noqa: BLE001
            return None

    def tokens_has(self, kid: str) -> bool:
        try:
            return self.tokens.get(kid) is not None
        except Exception:                                                  # noqa: BLE001
            return False

    def _after_loss(self, abrupt: bool = False) -> None:
        """An AddOn is gone: when it was the last one, the accounts have no data from the broker from now on (the board says so at once, not after three reads).
        The owner is told (after a grace) only when it fell: ended without a close frame, or went silent. A revoked token, Desconectar or NinjaTrader closing tell nothing."""
        with self._lock:
            any_left = any(not s.closed for s in self._sessions.values())
        if any_left:
            return
        try:
            from hokma.broker import pnl

            pnl.lose_kind("ninjatrader", self.database(), notify=abrupt)
        except Exception:                                                  # noqa: BLE001  (the reader finds out by itself in a few seconds)
            log.info("the readings of SiomTrading Futures could not be marked as lost")

    async def _send(self, session: _Session, t: str, body: Any) -> None:
        async with session.send_lock:
            session.seq_out += 1
            await session.ws.send(seal(session.keys.enc_h2a, session.keys.mac_h2a, t, body, session.seq_out, self._now_ms()))
            session.last_tx = self._mono()

    async def _run(self, session: _Session) -> None:
        tasks = [asyncio.create_task(self._beat(session)), asyncio.create_task(self._daily(session))]
        try:
            while not session.closed:
                try:
                    raw = await session.ws.recv()
                except nt8_ws.WsClosed as gone:
                    session.abrupt = gone.code == 1006                  # a close frame (the Desconectar button, NinjaTrader closing) is deliberate; none is a fall
                    log.info("the AddOn closed the connection (code %s%s)%s", gone.code, f", {gone.reason[:24]}" if gone.reason else "",
                             ": Hokma has no valid state until the next snapshot" if gone.reason == "overflow" else "")
                    return
                try:
                    if len(raw) > MAX_FRAME_CHARS:
                        raise Rejected("too_big")
                    env = open_envelope(session.keys.enc_a2h, session.keys.mac_a2h, raw, session.last_seq_in)
                except Rejected as why:
                    session.rejections += 1
                    log.info("a message of the AddOn was rejected (%s), %d in a row", why, session.rejections)
                    if session.rejections >= MAX_REJECTIONS:
                        await session.ws.close(CLOSE_BAD_MESSAGES, "too_many_rejections")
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
                session.abrupt = True
                await session.ws.close(CLOSE_TIMEOUT, "silence")
                return
            if self._mono() - session.last_tx >= self.heartbeat:
                await self._send(session, "heartbeat", {})
            await self.publish()

    async def publish(self, force: bool = False) -> None:
        """Write the state for the other processes (the MCP server of the chat), at most once a second. Never raises."""
        if self.share_dir is None or (not force and self._mono() - self._shared_mono < 1.0):
            return
        self._shared_mono = self._mono()
        try:
            with self._lock:
                live = {k for k, s in self._sessions.items() if self._alive(s)}
            rows = [(kid, name, cache, kid in live) for kid, name, cache, _ok in self._team_rows()]
            await asyncio.to_thread(nt8_share.write, self.share_dir, nt8_share.dump(rows, time.time()))
        except Exception as error:                                         # noqa: BLE001
            log.info("the shared state of SiomTrading Futures could not be written: %s", type(error).__name__)

    async def _daily(self, session: _Session) -> None:
        """Once an hour: when the activation of this machine is a day old, ask the portal for a new one (never more than once a day) and give it to the AddOn."""
        while not session.closed:
            await asyncio.sleep(self.check)
            try:
                if await asyncio.to_thread(self.passes().activation_due, session.mid):
                    await self._activate(session)
            except Exception as error:                                     # noqa: BLE001
                log.info("the daily check of the activation failed: %s", type(error).__name__)

    async def _activate(self, session: _Session, at_connect: bool = False) -> None:
        """Give the AddOn the activation in force (asking the portal when it is a day old). A portal that switched the AddOn off makes the AddOn stop."""
        passes = self.passes()
        try:
            # The AddOn just said its machine id: when this machine has no activation in force it is asked for NOW, whatever wait a failed ask left (R3).
            force = at_connect and await asyncio.to_thread(passes.current_activation, session.mid) is None
            found = await asyncio.to_thread(passes.ensure_activation, force, session.mid)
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
            session.license = "licensed"

    # ---- what the AddOn says ----

    async def _handle(self, session: _Session, t: str, body: Any) -> None:
        if not isinstance(body, (dict, list)):
            return
        with self._lock:
            current = self._sessions.get(session.kid) is session
        if session.closed or not current:
            return                                             # a session that was replaced or closed leaves nothing in the cache of the new one
        if t in DATA_TYPES:
            if isinstance(body, dict):
                self._data_dispatch(session, t, body)          # never awaited here: the loop that serves orders goes on at once
            return
        if t in ("ack", "reject") and isinstance(body, dict):
            future = session.pending.get(str(body.get("cmd_id")))
            if future is not None and not future.done():
                future.set_result({"t": t, **body})
            return
        if t == "accounts" and isinstance(body, list):
            await self._accounts(session, body)
        elif isinstance(body, dict):
            self._data(session, t, body)

    async def _accounts(self, session: _Session, items: list[Any]) -> None:
        listed = [{"name": n, "connection": _text(i.get("connection")), "status": _text(i.get("status")), "currency": _text(i.get("currency"), 8)}
                  for i in items[:MAX_ACCOUNTS] if isinstance(i, dict) and (n := _text(i.get("name"))) is not None]
        session.cache.set_accounts(listed)
        session.cache.received = len(items)                                # what the AddOn said, to compare with what was kept (a name that is empty is dropped)
        if len(listed) != len(items):
            log.warning("the AddOn listed %d accounts and Hokma kept %d (the others have no usable name or are over the limit)", len(items), len(listed))
        rows = self._team_rows()
        known = {n: self.cache.reading(n) for n in self.cache.account_names()}
        listing = []
        for _kid, team, cache, _ok in rows:
            for native in cache.account_names():
                full = f"{team}{SEPARATOR}{native}"
                same = sum(1 for _k, _t, c, _o in rows if native in c.account_names())
                # the name of the account is the one of NinjaTrader (it is a name, not a secret); two PCs with the same name are told apart by the team
                listing.append({"identifier": full, "nick": native if same == 1 else f"{native} ({team})", "mask": native[-16:],
                                "equity": (known.get(full) or {}).get("net_liq"), "rename": True})
        try:
            await asyncio.to_thread(external.sync_accounts, "ninjatrader", listing, key_entry=KEY_ENTRY, db=self.database())
        except Exception as error:                                         # noqa: BLE001  (an account that is not linked has no orders, and says so)
            log.warning("the SiomTrading Futures accounts could not be saved: %s", type(error).__name__)

    def _data(self, session: _Session, t: str, body: dict[str, Any]) -> None:
        cache = session.cache
        if t == "account_update":
            name = _text(body.get("account"))
            if name is None or name not in cache.account_names():
                return
            ts = body.get("ts")
            cache.set_reading(name, {k: _num(body.get(k)) for k in ACCOUNT_FIELDS}, int(ts) if _num(ts) is not None else None)
            self._activity()
        elif t == "positions":
            name, items = _text(body.get("account")), body.get("items")
            if name is None or not isinstance(items, list):
                return
            rows = [{"instrument": _text(i.get("instrument")), "qty_signed": _num(i.get("qty_signed")), "avg_price": _num(i.get("avg_price")),
                     "open_pl": _num(i.get("open_pl"))} for i in items[:500] if isinstance(i, dict) and _text(i.get("instrument"))]
            cache.set_positions(name, rows)
            self._activity()                                   # the last piece of the snapshot of an account can be this one: the reader looks again at once
        elif t == "order":
            record = clean_order(body)
            if record is not None:
                cache.put_order(record)
                self._pair_guard(session, cache, record)
        elif t == "execution":
            record = clean_execution(body)
            if record is not None:
                cache.put_execution(record)
        elif t == "quote":
            instrument = _text(body.get("instrument"))
            if instrument is not None:
                record = {"instrument": instrument, **{k: _num(body.get(k)) for k in ("bid", "ask", "last", "bid_size", "ask_size", "ts")}}
                cache.put_quote(record)
                self._push_quote(record)

    _WORKING = ("submitted", "accepted", "working", "partfilled")

    def _pair_guard(self, session: _Session, cache: "Cache", record: dict[str, Any]) -> None:
        """Task 3785: the stop and the target of an entry are ONE pair. The AddOn names them <tag>-sl and <tag>-tp and asks NinjaTrader for an OCO; when one leg fills (or part fills)
        or is cancelled and the other still works, the other is cancelled here too, whatever NinjaTrader did with the OCO. A normal order (never an ATM), and nothing is kept: the
        decision comes from the order messages of the AddOn."""
        tag, state = record.get("client_tag") or "", record.get("state")
        if state not in ("filled", "partfilled", "cancelled") or not tag.startswith(PAIR_PREFIX) or not tag.endswith(("-sl", "-tp")) or len(tag) <= len(PAIR_PREFIX) + 3:
            return                                                       # only the legs that Hokma named, with a base: an order of the owner or of another tool is never touched
        other = tag[:-3] + ("-tp" if tag.endswith("-sl") else "-sl")
        account = record["account"]
        for sibling in cache.orders(account):
            if sibling.get("client_tag") != other or sibling.get("state") not in self._WORKING or sibling.get("instrument") != record.get("instrument"):
                continue
            full = f"{session.name} / {account}"
            if state == "partfilled":
                # a leg filled in part: the position that is left is the unfilled part of that leg, so the other leg keeps covering exactly that (never a cancel: the stop would go)
                left = (record.get("qty") or 0) - (record.get("filled") or 0)
                if left > 0 and sibling.get("qty") != left:
                    threading.Thread(target=self._shrink_leg, args=(full, sibling["order_id"], left), daemon=True, name="nt8-pair").start()
            else:
                threading.Thread(target=self._cancel_leg, args=(full, sibling["order_id"]), daemon=True, name="nt8-pair").start()

    def _cancel_leg(self, full: str, order_id: str) -> None:
        try:
            self.command("cancel", {"account": full, "order_id": order_id})
        except Exception as error:                                         # noqa: BLE001  (the AddOn also cancels the pair by itself: this is the second chance)
            log.info("the other leg of a stop and target pair was not canceled: %s", type(error).__name__)

    def _shrink_leg(self, full: str, order_id: str, qty: float) -> None:
        try:
            self.command("modify", {"account": full, "order_id": order_id, "qty": int(qty) if float(qty).is_integer() else qty})
        except Exception as error:                                         # noqa: BLE001
            log.info("the other leg of a stop and target pair was not adjusted: %s", type(error).__name__)

    @staticmethod
    def _activity() -> None:
        """An account changed: the reader of the P&L reads again at once (it keeps its own gap between reads)."""
        try:
            from hokma.broker import pnl

            pnl.on_account_activity("ninjatrader", "UPDATE")
        except Exception:                                                  # noqa: BLE001
            log.info("the reader of the P&L could not be told about an account update")

    # ---- the data messages (adenda C): reading, checking and writing Parquet run on their own threads ----

    def data(self) -> Any:
        """The store of the data of NinjaTrader (Parquet in the data folder of Hokma). The module is imported here, not at the top: it loads pandas and the Parquet
        engine only when the first data message or the card asks."""
        with self._lock:
            if self._data_store is None:
                from hokma.core.config import hokma_data_dir
                from hokma.market.nt8_store import Nt8Store

                self._data_store = Nt8Store(hokma_data_dir() / "market")
            return self._data_store

    def _data_pool(self, lane: str) -> ThreadPoolExecutor:
        with self._lock:
            pool = self._data_pools.get(lane)
            if pool is None:
                pool = self._data_pools[lane] = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"nt8-data-{lane}")
            return pool

    def _data_dispatch(self, session: _Session, t: str, body: dict[str, Any]) -> None:
        task = asyncio.ensure_future(self._data_task(session, t, body))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _data_task(self, session: _Session, t: str, body: dict[str, Any]) -> None:
        pool = self._data_pool("live" if t in DATA_LIVE else "block")
        try:
            answer = await asyncio.get_running_loop().run_in_executor(pool, self._data_work, t, body)
        except asyncio.CancelledError:
            raise
        except Exception as error:                                         # noqa: BLE001  (only the type goes to the log: a data message can quote anything)
            log.warning("a data message (%s) could not be handled: %s", t, type(error).__name__)
            return
        if answer is None or session.closed:
            return
        try:
            await self._send(session, answer[0], answer[1])
        except Exception:                                                  # noqa: BLE001  (the AddOn went away: it sends again what it did not get an answer for)
            log.info("the answer to a data message (%s) could not be sent", t)

    def _data_work(self, t: str, body: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """Blocking, on a data thread: (type, body) of the answer, or None when there is none."""
        store = self.data()
        req = body.get("req")
        if t == "data_stored_req":
            try:
                return "data_stored", {"req": req, "keys": store.stored_keys(str(body.get("provider") or ""), str(body.get("contract") or ""))}
            except Exception as error:                                     # noqa: BLE001  (the AddOn reads an error as "could not ask": it assumes nothing)
                return "data_stored", {"req": req, "error": str(getattr(error, "message", "") or "unavailable")[:120]}
        if t == "data_block":
            reply = store.ingest_block(body.get("headers"), body.get("gz"))
            return "data_block_ack", {"req": req, "http": reply.http, "retry_after": reply.retry_after, "body": reply.body}
        if t == "data_rollovers":
            reply = store.ingest_rollovers(body)
            return "data_rollovers_ack", {"req": req, "http": reply.http, "body": reply.body}
        if t == "data_live_hello":
            instruments = body.get("instruments")
            store.set_live_assets(instruments if isinstance(instruments, list) else [])
            return None
        ack = store.ingest_batch(body) if t == "data_batch" else store.record_event(body)
        return ("data_batch_ack", ack) if ack is not None else None

    def _close_data(self) -> None:
        with self._lock:
            pools, self._data_pools = list(self._data_pools.values()), {}
            store = self._data_store
        for pool in pools:
            pool.shutdown(wait=False, cancel_futures=True)
        if store is not None:
            try:
                store.close()
            except Exception as error:                                     # noqa: BLE001
                log.warning("the data store did not close cleanly: %s", type(error).__name__)

    # ---- commands to the AddOn ----

    async def _ask(self, session: _Session, t: str, body: dict[str, Any], cmd_id: str, wait: float) -> dict[str, Any]:
        future: asyncio.Future = session.loop.create_future()
        session.pending[cmd_id] = future
        try:
            await self._send(session, t, body)
            return await asyncio.wait_for(future, wait)
        except asyncio.TimeoutError:
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures did not answer") from None
        except nt8_ws.WsClosed:
            raise disconnected() from None
        finally:
            session.pending.pop(cmd_id, None)

    def command(self, t: str, body: dict[str, Any], *, wait: float | None = None) -> dict[str, Any]:
        """Send place, modify, cancel or flatten to the AddOn that owns the account (body["account"] is "<team> / <account>") and wait for the answer:
        {"t": "ack", "cmd_id", "order_id"?} or {"t": "reject", "cmd_id", "code", "detail"}. Raises ConnectorError(UNAVAILABLE) with error.word "ninjatrader_desconectado" AT ONCE when
        that team is not connected (an order is never kept for later). Blocking: call it from a thread."""
        found = self.cache.resolve(body.get("account"))
        if found is None:
            raise ConnectorError(external.NOT_LISTED, "that account is not listed")
        kid, native, _cache, _connected = found
        with self._lock:
            session = self._sessions.get(kid)
        if session is None or not self._alive(session) or session.loop is None:
            raise disconnected()
        wait = self.ack if wait is None else wait
        cmd_id = uuid.uuid4().hex
        future = asyncio.run_coroutine_threadsafe(self._ask(session, t, {**body, "account": native, "cmd_id": cmd_id}, cmd_id, wait), session.loop)
        try:
            return future.result(wait + 2.0)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures did not answer") from None
        except (ConnectorError, asyncio.CancelledError):
            raise
        except Exception:                                                  # noqa: BLE001  (the socket broke while sending)
            raise disconnected() from None

    def subscribe(self, instruments: list[str]) -> None:
        """Ask every connected AddOn to push the quotes of these instruments. Best effort: with none connected nothing is sent."""
        with self._lock:
            sessions = [s for s in self._sessions.values() if self._alive(s)]
        for session in sessions:
            asyncio.run_coroutine_threadsafe(self._send(session, "subscribe", {"instruments": list(instruments)}), session.loop)

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        with self._lock:
            sessions, self._sessions = list(self._sessions.values()), {}
        for session in sessions:
            session.closed = True
            self._fail_pending(session)
            await session.ws.close(1001, "going_away")
        if server is not None:
            await server.wait_closed()
        await asyncio.to_thread(self._close_data)


class SharedBridge:
    """A bridge of ONLY READS for a process that has no AddOn of its own (the MCP server of the chat): the state the server wrote (nt8_share), as the same Caches the
    broker reads. A command needs the live socket of the server: the connector of the chat process hands it over (nt8_share.forward); here it is refused as ninjatrader_desconectado."""

    def __init__(self, data: dict[str, Any]) -> None:
        teams = [t for t in data.get("teams", []) if isinstance(t, dict)]
        self._rows = [(f"shared-{n}", str(t.get("name") or ""), Cache.load(t), True) for n, t in enumerate(teams)]
        self.cache = Caches(self)                                          # type: ignore[arg-type]

    def _team_rows(self) -> list[tuple[str, str, "Cache", bool]]:
        return list(self._rows)

    def _teams(self) -> list[tuple[str, "Cache", bool]]:
        return [(name, cache, ok) for _kid, name, cache, ok in self._rows]

    def now(self) -> float:
        return time.time()

    def connected(self) -> bool:
        return bool(self._rows)

    def command(self, t: str, body: dict[str, Any], *, wait: float | None = None) -> dict[str, Any]:
        raise disconnected()

    def subscribe(self, instruments: list[str]) -> None:
        return None

    def add_quote_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        return None

    def remove_quote_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        return None


_shared: tuple[float, SharedBridge | None] = (0.0, None)
_shared_lock = threading.Lock()


def shared_view(folder: Any = None) -> SharedBridge | None:
    """The read only view of what the server of the AddOns wrote, or None when there is none or it is old. Kept one second: a list of 200 accounts asks for it 200 times."""
    global _shared
    with _shared_lock:
        stamp, view = _shared
        if folder is None and time.monotonic() - stamp < 1.0:
            return view
        from pathlib import Path

        from hokma.core.config import hokma_data_dir

        data = nt8_share.read(Path(folder) if folder is not None else hokma_data_dir())
        view = SharedBridge(data) if data is not None and data.get("teams") else None
        if folder is None:
            _shared = (time.monotonic(), view)
        return view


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
    """With the app: start the AddOn ports and, if a portal session is saved, find out the state of the membership in the background (the card shows it)."""
    try:
        from hokma.core.config import hokma_data_dir

        get_bridge().share_dir = hokma_data_dir()                          # the chat tools run in another process: they read the state from here
        nt8_share.start_commands(hokma_data_dir())                         # ... and hand their orders here (task 3783)
        await get_bridge().start()
    except Exception as error:                                             # noqa: BLE001
        log.warning("the NinjaTrader AddOn port could not start: %s", type(error).__name__)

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
