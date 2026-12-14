"""What the IBKR session knows, shared with the other processes of Hokma (task 3732, Hokma 1.8.4).

The one session with IB Gateway lives in ONE process, the server. The MCP server of the chat tools (kit/trash_mcp.py) is another process, started by Claude: its
`get_session()` is a session that was never started, so every balance, position and order the chat read came back empty or "not connected" (the same thing that
happened to NinjaTrader in 1.7.3, see `hokma.broker.nt8_share`). While the session is live the server writes here, once a second, what Gateway streams for the
account it streams (values, positions, P&L, orders), and a process with no session of its own reads it back: only while it is fresh (MAX_AGE seconds) and only to
READ. A command (place, modify, cancel) is never answered from here: it needs the live socket, so it is refused as not connected.

An account number never goes to the file: each account is its fingerprint (HMAC with the key of the credential store) and the records carry no `account`; the
reader puts back the one account number it knows from the saved login, and only when the fingerprint says it is the same account.
"""
from __future__ import annotations

import dataclasses
import hmac
import json
import logging
import os
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path
from collections.abc import Callable
from typing import Any

from hokma.broker import external
from hokma.broker.ibkr import records as rec
from hokma.broker.ibkr import session as sessions

log = logging.getLogger("hokma.ibkr")

FILE_NAME = "ibkr_live.json"
MAX_AGE = 20.0                      # seconds: older than this, the server is not writing any more and nothing in the file is believed
EVERY = 1.0


# ---------------------------------------------------------------------------------------------------------------- records <-> plain data


def _enc(value: Any) -> Any:
    if isinstance(value, Decimal):
        return {"$d": str(value)}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _enc(getattr(value, f.name)) for f in dataclasses.fields(value) if f.name != "account"}
    if isinstance(value, (list, tuple)):
        return [_enc(v) for v in value]
    return value


def _dec(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"$d"}:
        return Decimal(value["$d"])
    if isinstance(value, list):
        return [_dec(v) for v in value]
    return value


def _build(cls: type, data: dict[str, Any], account: str | None, age: float = 0.0) -> Any:
    kwargs: dict[str, Any] = {}
    for f in dataclasses.fields(cls):
        if f.name == "account":
            kwargs[f.name] = account
        elif f.name == "spec":
            kwargs[f.name] = _build(rec.ContractSpec, data["spec"], None)
        elif f.name == "updated_at":
            kwargs[f.name] = time.monotonic() - float(data.get("age", 0.0)) - age        # the file says how old it was when it was written
        elif f.name in data:
            kwargs[f.name] = _dec(data[f.name])
    return cls(**kwargs)


def _scrub(text: Any, numbers: list[str]) -> Any:
    """A free text of IBKR (an order reference, why an order is held) with every account number of the session taken out."""
    if not isinstance(text, str):
        return text
    for number in numbers:
        text = text.replace(number, "\u2022\u2022\u2022\u2022")
    return text


def _value_entry(value: rec.AccountValueRecord, numbers: list[str]) -> dict[str, Any] | None:
    """One account value for the file. `AccountCode` is the account number itself, and any value that is a number of the session is the same: neither is written."""
    if value.tag == "AccountCode" or value.value in numbers:
        return None
    return _enc(value)


def _order_entry(order: rec.OrderRecord, numbers: list[str]) -> dict[str, Any]:
    plain = _enc(order)
    for name in ("order_ref", "why_held"):
        plain[name] = _scrub(plain.get(name), numbers)
    return plain


def _with_age(record: Any) -> dict[str, Any]:
    plain = _enc(record)
    plain["age"] = max(0.0, time.monotonic() - record.updated_at)
    plain.pop("updated_at", None)
    return plain


# ---------------------------------------------------------------------------------------------------------------- the writer (the server)


def dump(session: sessions.IbkrSession, now: float, key: bytes | None) -> dict[str, Any]:
    """The file as a dict. Not live, or no key to fingerprint the accounts with: nothing but `live: false`."""
    if not session.is_live or key is None:
        return {"at": now, "live": False, "accounts": []}
    streamed = session.watching_account()
    numbers = list(session.managed_accounts())
    accounts = []
    for identifier in numbers:
        entry: dict[str, Any] = {"fingerprint": external.fingerprint(key, identifier), "streamed": identifier == streamed}
        if identifier == streamed:
            held = [p for p in session.positions(identifier)]
            entry.update({
                "values": [e for v in session.account_values(identifier) if (e := _value_entry(v, numbers)) is not None],
                "positions": [_enc(p) for p in held],
                "pnl": None if (p := session.pnl(identifier)) is None else _with_age(p),
                "pnl_single": [_with_age(s) for p in held if p.spec.con_id and (s := session.pnl_single(identifier, p.spec.con_id)) is not None],
                "orders": [_order_entry(o, numbers) for o in session.orders() if o.account == identifier],
            })
        accounts.append(entry)
    return {"at": now, "live": True, "mode": session.mode, "accounts": accounts}


def write(folder: Path, data: dict[str, Any]) -> None:
    """Atomic: write to a temporary file and replace, so a reader never sees half a file."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / FILE_NAME
    temp = folder / (FILE_NAME + ".tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)          # born 600: no moment in which it is readable by others
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        out.write(json.dumps(data, separators=(",", ":")))
    os.replace(temp, target)


def read(folder: Path, now: float | None = None) -> dict[str, Any] | None:
    """The file when it is there, well formed, fresh and live; None otherwise."""
    try:
        data = json.loads((folder / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    at = data.get("at") if isinstance(data, dict) else None
    if isinstance(at, bool) or not isinstance(at, (int, float)) or abs((time.time() if now is None else now) - at) > MAX_AGE:
        return None
    return data if data.get("live") is True and isinstance(data.get("accounts"), list) else None


_writer_lock = threading.Lock()
_writing: set[int] = set()


def start_writer(session: sessions.IbkrSession, folder: Path | None = None, every: float = EVERY) -> bool:
    """Write the file once a second while `session` is live (one writer per session). On the first not live second it writes `live: false` and ends: the
    next live status starts it again. Returns False when one is already writing."""
    from hokma.core.config import hokma_data_dir

    target = folder or hokma_data_dir()
    with _writer_lock:
        if id(session) in _writing:
            return False
        _writing.add(id(session))

    def run() -> None:
        try:
            while True:
                live = session.is_live
                try:
                    write(target, dump(session, time.time(), external.load_key(sessions.FINGERPRINT_ENTRY)))
                except Exception as exc:                          # noqa: BLE001  (never an account in the log: only the type)
                    log.warning("the IBKR share file was not written: %s", type(exc).__name__)
                if not live:
                    with _writer_lock:                           # decide to end and stop counting in ONE step, so a live status in between starts a new writer
                        if not session.is_live:
                            _writing.discard(id(session))
                            return
                    continue
                time.sleep(every)
        except BaseException:
            with _writer_lock:
                _writing.discard(id(session))
            raise

    threading.Thread(target=run, name="ibkr-share", daemon=True).start()
    return True


# ---------------------------------------------------------------------------------------------------------------- the reader (the MCP server)


class SharedSession(sessions.IbkrSession):
    """A session of ONLY READS for a process that has no Gateway of its own: the file the server wrote, as the answers of the session the connector asks for.
    Every command raises `Unavailable` at `run_blocking`, so an order from this process is refused as not connected."""

    def __init__(self, folder: Path | None = None, candidates=lambda: []) -> None:
        super().__init__()
        self._folder = folder
        self._candidates = candidates
        self._cached: tuple[float, dict[str, Any] | None, list[tuple[str, dict[str, Any]]]] = (-10.0, None, [])

    # ---- the file (read once a second: a list of accounts asks for it many times)

    def _load(self) -> tuple[dict[str, Any] | None, list[tuple[str, dict[str, Any]]]]:
        stamp, data, who = self._cached
        if time.monotonic() - stamp < 1.0:
            return data, who
        from hokma.core.config import hokma_data_dir

        data = read(self._folder or hokma_data_dir())
        who = []
        key = external.load_key(sessions.FINGERPRINT_ENTRY) if data is not None else None
        if data is not None and key is not None:
            for number in self._candidates():          # the fingerprint is the proof that the saved account is the one of the file
                for entry in data["accounts"]:
                    if isinstance(entry, dict) and entry.get("fingerprint") == external.fingerprint(key, number):
                        sessions.register_secret(number)                       # the log scrubber of this process learns the number it now holds
                        who.append((number, entry))
        self._cached = (time.monotonic(), data, who)
        return data, who

    def _data(self) -> dict[str, Any] | None:
        return self._load()[0]

    def _who(self) -> list[tuple[str, dict[str, Any]]]:
        """(account number, entry) of the accounts of the file that the saved login names."""
        return self._load()[1]

    def _entry(self, account: str) -> dict[str, Any] | None:
        return next((e for n, e in self._who() if n == account and e.get("streamed")), None)

    def _age(self) -> float:
        data = self._data()
        return max(0.0, time.time() - float(data["at"])) if data else 0.0

    # ---- what the connector asks

    @property
    def status(self) -> sessions.SourceStatus:
        return sessions.SourceStatus("live") if self._data() is not None else sessions.SourceStatus("down", "not_started")

    @property
    def mode(self) -> str:
        data = self._data()
        return data.get("mode", "paper") if data else "paper"

    @property
    def is_live(self) -> bool:
        return self._data() is not None

    def managed_accounts(self) -> list[str]:
        return [n for n, _ in self._who()]

    forwards_commands = True                                    # the connector hands its commands to the server (see `forward`)

    def run_blocking(self, coroutine, timeout: float = 30.0):
        getattr(coroutine, "close", lambda: None)()
        raise sessions.Unavailable()

    def account_values(self, account: str) -> list[rec.AccountValueRecord]:
        entry = self._entry(account)
        return [] if entry is None else [_build(rec.AccountValueRecord, v, account) for v in entry.get("values", [])]

    def account_age(self, account: str) -> float | None:
        return self._age() if self._entry(account) is not None else None

    def positions(self, account: str) -> list[rec.PositionRecord]:
        entry = self._entry(account)
        return [] if entry is None else [_build(rec.PositionRecord, p, account) for p in entry.get("positions", [])]

    def pnl(self, account: str, max_age: float | None = None) -> rec.PnlRecord | None:
        entry = self._entry(account)
        if entry is None or entry.get("pnl") is None:
            return None
        found = _build(rec.PnlRecord, entry["pnl"], account, self._age())
        return None if max_age is not None and time.monotonic() - found.updated_at > max_age else found

    def pnl_single(self, account: str, con_id: int) -> rec.PnlSingleRecord | None:
        entry = self._entry(account)
        found = next((s for s in (entry or {}).get("pnl_single", []) if s.get("con_id") == con_id), None)
        return None if found is None else _build(rec.PnlSingleRecord, found, account, self._age())

    def orders(self) -> list[rec.OrderRecord]:
        return [_build(rec.OrderRecord, o, n) for n, e in self._who() if e.get("streamed") for o in e.get("orders", [])]

    def order(self, order_id: int) -> rec.OrderRecord | None:
        return next((o for o in self.orders() if o.order_id == order_id), None)

    # ---- the streams are the server's: nothing to ask for here (ensure_streams finds everything already watched)

    def watching_account(self) -> str | None:
        return next((n for n, e in self._who() if e.get("streamed")), None)

    def watching_pnl(self, account: str) -> bool:
        return self._entry(account) is not None

    def watched_pnl_single(self, account: str) -> set[int]:
        """The positions it holds: the server streams each one, and `ensure_streams` must find nothing left to ask for."""
        return {p.spec.con_id for p in self.positions(account) if p.position and p.spec.con_id}


def install_reader(candidates) -> SharedSession:
    """For the MCP server of the chat: its one session becomes the reader of the file. `candidates()` gives the account numbers the saved login names."""
    shared = SharedSession(candidates=candidates)
    sessions.set_session(shared)
    return shared


# ---------------------------------------------------------------------------------------------------------------- commands (bug 1325)
#
# The chat reads the account from the file above, but a COMMAND (preview, place, replace, cancel) needs the live socket, and the socket is the server's. Until 1.8.9
# the reader answered every command as `Unavailable` at `run_blocking`, so `order_preview` and `order_place` of the chat said "Interactive Brokers is not connected"
# while `position_list` and `order_list` (the file) answered. Now the reader hands the command to the server through a spool folder and waits for the answer:
# the request is signed with the key of the credential store (the same one that fingerprints the accounts), it is only believed while it is fresh, and the
# server runs it through the SAME connector method the chat would have run (so the checks of the connector, the pacer and the rest are the same). A command that
# the server did not pick up in time is withdrawn: nothing is ever kept for later.

COMMAND_FOLDER = "ibkr_cmd"
COMMAND_MAX_AGE = 30.0                 # a request older than this is never run
COMMAND_WAIT = 30.0                    # how long the chat waits for the server (the connector itself waits up to 20 s for an order)
DESK_RULE_CODE = "desk_rule_refused"      # the server repeated the rules of the desk and one of them refused (bug 1330)
COMMAND_METHODS = ("preview_order", "place_order", "replace_order", "cancel_order")
# Market reads of the chat tools (bug 1332): the bars and the ticks of IBKR are the server's, so `market_quote` and `market_candles` run there through the same
# code the chart uses and the answer is plain data. They only READ: no account, no order, none of the revalidations of an order.
MARKET_METHODS = ("market_quote", "market_candles")
MARKET_WAIT = 25.0
_commanding: set[int] = set()
REPLAY_TTL = 60.0                      # an id the server already ran is remembered this long: a repeated request with the same id is never run again
REPLAY_MAX = 512
_executed: dict[str, float] = {}
_executed_lock = threading.Lock()
# Bug 1333: the market reads have their own memory of ids, so a burst of reads can never push an order id out of the table (an order that is not remembered could run twice).
_executed_reads: dict[str, float] = {}
_executed_reads_lock = threading.Lock()
READ_TIMEOUT = 20.0                    # a market read that has not answered by then is answered as unavailable (the chat gives up at MARKET_WAIT)
READ_SLOTS = threading.BoundedSemaphore(8)        # reads running at once; one more is answered "busy" at once, it never waits in front of an order


def _first_time(ident: str, now: float, table: dict[str, float] | None = None, lock: threading.Lock | None = None) -> bool:
    """True the first time an id is seen in the last REPLAY_TTL seconds (and remembers it); False for a repeat (bug 1327)."""
    table = _executed if table is None else table
    with (_executed_lock if lock is None else lock):
        for old in [i for i, at in table.items() if now - at > REPLAY_TTL]:
            del table[old]
        if ident in table:
            return False
        while len(table) >= REPLAY_MAX:
            del table[min(table, key=table.get)]
        table[ident] = now
        return True


def _serve_read(spool: Path, data: dict[str, Any], key: bytes, run: Callable[..., Any]) -> None:
    """A market read (bug 1333) runs in a thread of its own, with a time limit, and answers when it is done: orders and cancellations are never held up by it."""
    ident = data["id"]
    state = {"answered": False}
    gate = threading.Lock()

    def finish(answer: dict[str, Any]) -> None:
        with gate:
            if state["answered"]:
                return
            state["answered"] = True
        answer["id"] = ident
        _put(spool / f"{ident}.res", _signed(json.dumps(answer, default=_to_json, separators=(",", ":")), key))

    slots = READ_SLOTS
    freed = {"done": False}

    def free_slot() -> bool:
        """Gives the slot back once, whoever comes first: the thread that ended or the timeout (a read that hangs for ever must not keep its slot for ever)."""
        with gate:
            if freed["done"]:
                return False
            freed["done"] = True
        slots.release()
        return True

    if not slots.acquire(blocking=False):
        finish({"ok": False, "kind": "connector", "code": external.UNAVAILABLE, "detail": "Hokma is busy with other market reads"})
        return
    def timed_out() -> None:
        finish({"ok": False, "kind": "connector", "code": external.UNAVAILABLE, "detail": "the market read took too long"})
        if free_slot():
            log.warning("ibkr market read %s did not end in %.0f s: its slot was freed and its thread is left to end by itself", data.get("method"), READ_TIMEOUT)

    timer = threading.Timer(READ_TIMEOUT, timed_out)
    timer.daemon = True
    timer.start()

    def work() -> None:
        try:
            context = data.get("context") if isinstance(data.get("context"), dict) else None
            finish(_answer_of(data["method"], _dec_deep(data["args"]), run, context))
        except Exception as exc:                                  # noqa: BLE001
            log.warning("ibkr market read failed in the server: %s", type(exc).__name__)
            finish({"ok": False, "kind": "connector", "code": "ibkr_command_failed", "detail": "Interactive Brokers could not take the command"})
        finally:
            timer.cancel()
            free_slot()

    threading.Thread(target=work, name="ibkr-market-read", daemon=True).start()


def _to_json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return {"$d": str(value)}
    raise TypeError(type(value).__name__)


def _dec_deep(value: Any) -> Any:
    if isinstance(value, dict):
        return _dec(value) if set(value) == {"$d"} else {k: _dec_deep(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_dec_deep(v) for v in value]
    return value


def _key() -> bytes | None:
    key = external.load_key(sessions.FINGERPRINT_ENTRY)
    return None if key is None else (key if isinstance(key, bytes) else str(key).encode("utf-8"))


def _signed(body: str, key: bytes) -> str:
    return json.dumps({"body": body, "sig": hmac.new(key, body.encode("utf-8"), "sha256").hexdigest()}, separators=(",", ":"))


def _opened(text: str, key: bytes) -> dict[str, Any] | None:
    try:
        outer = json.loads(text)
        body, sig = outer["body"], outer["sig"]
        if not isinstance(body, str) or not isinstance(sig, str) or not hmac.compare_digest(sig, hmac.new(key, body.encode("utf-8"), "sha256").hexdigest()):
            return None
        data = json.loads(body)
    except (ValueError, KeyError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        out.write(text)
    os.replace(temp, path)


def forward(method: str, args: tuple, folder: Path | None = None, wait: float = COMMAND_WAIT, context: dict | None = None) -> Any:
    """From the process of the chat: run `method` of the connector in the server and return what it returned, or raise what it raised."""
    from hokma.broker.contract import NotSupported
    from hokma.core.config import hokma_data_dir

    if method not in COMMAND_METHODS and method not in MARKET_METHODS:
        raise external.ConnectorError(external.UNAVAILABLE, "Interactive Brokers is not connected")
    key = _key()
    if key is None:
        log.warning("ibkr command %s not forwarded: no key in the credential store", method)
        raise external.ConnectorError(external.UNAVAILABLE, "Interactive Brokers is not connected")
    spool = (folder or hokma_data_dir()) / COMMAND_FOLDER
    ident = uuid.uuid4().hex
    request, answer = spool / f"{ident}.req", spool / f"{ident}.res"
    _put(request, _signed(json.dumps({"id": ident, "at": time.time(), "method": method, "args": list(args), "context": context}, default=_to_json, separators=(",", ":")), key))
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            text = answer.read_text(encoding="utf-8")
        except OSError:
            time.sleep(0.05)
            continue
        try:
            answer.unlink()
        except OSError:
            pass
        data = _opened(text, key)
        if data is None or data.get("id") != ident:
            log.warning("ibkr command %s: the answer of the server was not valid", method)
            raise external.ConnectorError("ibkr_unconfirmed", "Interactive Brokers did not confirm: check the orders before sending again")
        if data.get("ok"):
            return _dec_deep(data.get("result"))
        if data.get("kind") == "not_supported":
            raise NotSupported(str(data.get("detail") or ""))
        if data.get("kind") in ("lookup", "value") and method in MARKET_METHODS:          # the words of the market source, for the model to read
            raise (LookupError if data["kind"] == "lookup" else ValueError)(str(data.get("detail") or ""))
        raise external.ConnectorError(str(data.get("code") or external.UNAVAILABLE), str(data.get("detail") or "") or None)
    try:
        request.unlink()                      # still there: the server never took it, nothing was sent
    except OSError:
        log.warning("ibkr command %s: the server took it but did not answer in time", method)
        raise external.ConnectorError("ibkr_unconfirmed", "Interactive Brokers did not confirm: check the orders before sending again") from None
    log.warning("ibkr command %s: the server did not pick it up (is the server of Hokma running?)", method)
    raise external.ConnectorError(external.UNAVAILABLE, "Hokma did not answer: nothing was sent")


def run_on_server(method: str, args: list, context: dict | None = None) -> Any:
    """In the server: the connector method of the broker that owns the account (`args[0]`), the same one the chat would have run in its own process."""
    if method in MARKET_METHODS:
        from hokma.kit import market_tools

        return (market_tools.quote_here if method == "market_quote" else market_tools.candles_here)(*args)
    from hokma.broker import service
    from hokma.broker.ibkr import IbkrBroker
    from hokma.db.database import get_database

    with get_database().read() as u:
        broker, account = service._account(u, int(args[0]))
        if not isinstance(broker, IbkrBroker):
            raise external.ConnectorError(external.UNAVAILABLE, "the account is not an Interactive Brokers account")
        if method in ("place_order", "replace_order") and (not service.orders_enabled(broker.row) or account.status != "active"):
            raise external.ConnectorError("orders_off", "orders are off for this broker or the account is not active")       # checked again here: the switch may have moved since the chat queued it (bug 1328)
        if method in ("place_order", "replace_order") and not context:
            # fail closed: an order that reaches the server with no desk context cannot be checked against the rules of its desk, so it is not sent. A cancellation needs none.
            log.warning("ibkr command %s refused: it came with no desk context", method)
            raise external.ConnectorError(DESK_RULE_CODE, "the order came with no context of its desk, so its rules cannot be checked: it was not sent")
        if method in ("place_order", "replace_order"):
            # bug 1330: the rules of the desk that the chat ran are repeated here, with what is true now: a desk paused, an account taken out of the desk or bound to another
            # strategy, a limit crossed by what was sent in between. The refusal goes back to the chat with its reason and nothing reaches IBKR.
            refusal = service.revalidate_queued(u, broker, account, method.replace("_order", ""), context)
            if refusal is not None:
                raise external.ConnectorError(DESK_RULE_CODE, str(refusal.get("why") or refusal.get("code")))
        return getattr(broker, method)(*args)


def _answer_of(method: str, args: list, run: Callable[..., Any], context: dict | None = None) -> dict[str, Any]:
    from hokma.broker.contract import NotSupported

    try:
        return {"ok": True, "result": run(method, args, context) if context else run(method, args)}
    except NotSupported as exc:
        return {"ok": False, "kind": "not_supported", "detail": str(exc)}
    except (LookupError, ValueError) as exc:
        if method not in MARKET_METHODS:
            log.warning("ibkr command %s failed in the server: %s", method, type(exc).__name__)
            return {"ok": False, "kind": "connector", "code": "ibkr_command_failed", "detail": "Interactive Brokers could not take the command"}
        return {"ok": False, "kind": "lookup" if isinstance(exc, LookupError) else "value", "detail": str(exc)}       # a market message: symbol and reason, never an account
    except external.ConnectorError as exc:
        log.info("ibkr command %s refused code=%s", method, exc.code)
        return {"ok": False, "kind": "connector", "code": exc.code, "detail": exc.detail}
    except Exception as exc:                                  # noqa: BLE001  (the type only: a text of the library can carry an account)
        log.warning("ibkr command %s failed in the server: %s", method, type(exc).__name__)
        return {"ok": False, "kind": "connector", "code": "ibkr_command_failed", "detail": "Interactive Brokers could not take the command"}


def serve_commands(folder: Path, run: Callable[[str, list], Any] = run_on_server) -> int:
    """One pass over the spool: run every fresh signed request once and answer it. Returns how many it answered. Old files are removed."""
    spool = folder / COMMAND_FOLDER
    key = None                                              # loaded only when there is a request (bug 1329)
    now, answered = time.time(), 0
    try:
        names = sorted(p for p in spool.iterdir() if p.is_file())
    except OSError:
        return 0
    for path in names:
        if path.suffix == ".req":
            work = path.with_suffix(".work")
            try:
                os.replace(path, work)                         # whoever renames it first owns it: the client withdraws a request by deleting the .req
            except OSError:
                continue
            try:
                text = work.read_text(encoding="utf-8")
            finally:
                try:
                    work.unlink()
                except OSError:
                    pass
            key = key or _key()
            data = _opened(text, key) if key is not None else None
            if data is None or data.get("method") not in COMMAND_METHODS + MARKET_METHODS or not isinstance(data.get("args"), list) or not isinstance(data.get("id"), str):
                log.warning("ibkr command ignored: not signed or not valid")
                continue
            if abs(now - float(data.get("at") or 0)) > COMMAND_MAX_AGE:
                log.warning("ibkr command %s ignored: too old", data["method"])
                continue
            reading = data["method"] in MARKET_METHODS
            if not (_first_time(data["id"], now, _executed_reads, _executed_reads_lock) if reading else _first_time(data["id"], now)):
                log.warning("ibkr command %s ignored: the id was already run", data["method"])
                continue
            if reading:
                _serve_read(spool, data, key, run)
                answered += 1
                continue
            answer = _answer_of(data["method"], _dec_deep(data["args"]), run, data.get("context") if isinstance(data.get("context"), dict) else None)
            answer["id"] = data["id"]
            _put(spool / f"{data['id']}.res", _signed(json.dumps(answer, default=_to_json, separators=(",", ":")), key))
            answered += 1
        else:
            try:
                if now - path.stat().st_mtime > 120:
                    path.unlink()
            except OSError:
                pass
    return answered


def start_commands(session: sessions.IbkrSession, folder: Path | None = None, run: Callable[[str, list], Any] = run_on_server, every: float = 0.1) -> bool:
    """In the server: look at the spool every `every` seconds for as long as the process lives (one thread per session). False when it is already looking."""
    from hokma.core.config import hokma_data_dir

    target = folder or hokma_data_dir()
    with _writer_lock:
        if id(session) in _commanding:
            return False
        _commanding.add(id(session))

    def loop() -> None:
        while True:
            try:
                serve_commands(target, run)
            except Exception as exc:                          # noqa: BLE001
                log.warning("the IBKR command spool failed: %s", type(exc).__name__)
            time.sleep(every)

    threading.Thread(target=loop, name="ibkr-commands", daemon=True).start()
    return True
