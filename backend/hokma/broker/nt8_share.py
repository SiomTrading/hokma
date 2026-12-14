"""What the NinjaTrader 8 bridge knows, shared with the other processes of Hokma (tarea 3711, Hokma 1.7.3).

The AddOns talk to ONE process, the server. The MCP server of the chat tools (kit/trash_mcp.py) is another process, started by Claude: its get_bridge() is an
empty bridge with no AddOn, so every balance and every position the chat read came back null ("ninjatrader_desconectado"). The server writes here, once a second
while it runs, the accounts, readings, positions, orders and executions it holds (a name of an account is not a secret; no token, key or activation is in the
file), and a process that has no AddOn of its own reads it back: only while it is fresh (MAX_AGE seconds) and only to READ. A command (place, modify, cancel,
flatten) is never answered from here: it needs the live socket, so it raises ninjatrader_desconectado as before.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

log = logging.getLogger("hokma.nt8")

FILE_NAME = "nt8_live.json"
MAX_AGE = 20.0                      # seconds: older than this, the server is not writing any more and nothing in the file is believed


def dump(teams: list[tuple[str, str, Any, bool]], now: float) -> dict[str, Any]:
    """The file as a dict from (kid, team name, Cache, connected). Only the teams whose AddOn is connected: what an offline team says is not believed anywhere."""
    out = []
    for _kid, name, cache, connected in teams:
        if connected:
            out.append({"name": name, **cache.export()})
    return {"at": now, "teams": out}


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
    """The file when it is there, well formed and fresh; None otherwise."""
    try:
        data = json.loads((folder / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    at = data.get("at") if isinstance(data, dict) else None
    if isinstance(at, bool) or not isinstance(at, (int, float)) or abs((time.time() if now is None else now) - at) > MAX_AGE:
        return None
    return data if isinstance(data.get("teams"), list) else None


# ---------------------------------------------------------------------------------------------------- the commands of the chat (task 3783, Hokma 1.8.17)
#
# The chat and the agents of a desk place their orders from the MCP process, which has no AddOn socket. Like the IBKR spool (hokma.broker.ibkr.share), the connector
# of that process hands the command to the server: one signed file in a folder, the server runs the same connector method with its own bridge and answers with a
# second signed file. Until 1.8.16 an order from the chat to SiomTrading Futures always came back as ninjatrader_desconectado.

COMMAND_FOLDER = "nt8_cmd"
COMMAND_MAX_AGE = 30.0                  # a request older than this is never run
COMMAND_WAIT = 30.0                     # how long the chat waits for the server (the AddOn itself answers in 5 seconds)
COMMAND_METHODS = ("place_order", "replace_order", "cancel_order", "flatten_position")
DESK_RULE_CODE = "desk_rule_refused"    # the server repeated the rules and one of them refused
REPLAY_TTL = 120.0
_executed: dict[str, float] = {}
_executed_lock = threading.Lock()
_started = False
_started_lock = threading.Lock()


def _encode(value: Any) -> Any:
    if isinstance(value, Decimal):
        return {"$d": str(value)}
    if isinstance(value, dict):
        return {k: _encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(v) for v in value]
    return value


def _decode(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"$d"}:
        return Decimal(value["$d"])
    if isinstance(value, dict):
        return {k: _decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode(v) for v in value]
    return value


def _key() -> bytes | None:
    from hokma.broker import external, nt8_bridge

    key = external.load_key(nt8_bridge.KEY_ENTRY)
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


def _first_time(ident: str, now: float) -> bool:
    """True the first time an id is seen in the last REPLAY_TTL seconds; a repeat of a command is never run twice."""
    with _executed_lock:
        for old in [i for i, at in _executed.items() if now - at > REPLAY_TTL]:
            del _executed[old]
        if ident in _executed:
            return False
        _executed[ident] = now
        return True


def forward(method: str, args: tuple, context: dict | None = None, folder: Path | None = None, wait: float = COMMAND_WAIT) -> Any:
    """From the process of the chat: run `method` of the connector in the server and return what it returned, or raise what it raised."""
    from hokma.broker import external
    from hokma.broker.contract import NotSupported
    from hokma.core.config import hokma_data_dir

    if method not in COMMAND_METHODS:
        raise external.ConnectorError(external.UNAVAILABLE, "SiomTrading Futures is not connected")
    key = _key()
    if key is None:
        log.warning("nt8 command %s not forwarded: no key in the credential store", method)
        raise external.ConnectorError(external.UNAVAILABLE, "SiomTrading Futures is not connected")
    spool = (folder or hokma_data_dir()) / COMMAND_FOLDER
    ident = uuid.uuid4().hex
    request, answer = spool / f"{ident}.req", spool / f"{ident}.res"
    _put(request, _signed(json.dumps({"id": ident, "at": time.time(), "method": method, "args": _encode(list(args)), "context": _encode(context)},
                                     separators=(",", ":")), key))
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
            log.warning("nt8 command %s: the answer of the server was not valid", method)
            raise external.ConnectorError("nt8_unconfirmed", "SiomTrading Futures did not confirm: check the orders before sending again")
        if data.get("ok"):
            return _decode(data.get("result"))
        if data.get("kind") == "not_supported":
            raise NotSupported(str(data.get("detail") or ""))
        raise external.ConnectorError(str(data.get("code") or external.UNAVAILABLE), str(data.get("detail") or "") or None)
    try:
        request.unlink()                      # still there: the server never took it, nothing was sent
    except OSError:
        log.warning("nt8 command %s: the server took it but did not answer in time", method)
        raise external.ConnectorError("nt8_unconfirmed", "SiomTrading Futures did not confirm: check the orders before sending again") from None
    log.warning("nt8 command %s: the server did not pick it up (is the server of Hokma running?)", method)
    raise external.ConnectorError(external.UNAVAILABLE, "Hokma did not answer: nothing was sent")


def run_on_server(method: str, args: list, context: dict | None = None) -> Any:
    """In the server: the connector method of the broker that owns the account (`args[0]`), with the bridge that has the AddOn socket."""
    from hokma.broker import external, service
    from hokma.broker.ninjatrader import NinjaTraderBroker
    from hokma.db.database import get_database

    with get_database().read() as u:
        broker, account = service._account(u, int(args[0]))
        if not isinstance(broker, NinjaTraderBroker):
            raise external.ConnectorError(external.UNAVAILABLE, "the account is not a SiomTrading Futures account")
        if method in ("place_order", "replace_order", "flatten_position"):
            if not service.orders_enabled(broker.row) or account.status != "active":
                raise external.ConnectorError("orders_off", "orders are off for this broker or the account is not active")       # checked again here: the switch may have moved
            if not context:
                log.warning("nt8 command %s refused: it came with no context", method)
                raise external.ConnectorError(DESK_RULE_CODE, "the order came with no context, so its rules cannot be checked: it was not sent")
            refusal = service.revalidate_queued(u, broker, account, "place" if method == "flatten_position" else method.replace("_order", ""), context) if method != "flatten_position" else None
            if refusal is not None:
                raise external.ConnectorError(DESK_RULE_CODE, str(refusal.get("why") or refusal.get("code")))
        return getattr(broker, method)(*args)


def _answer_of(method: str, args: list, context: dict | None, run: Callable[..., Any]) -> dict[str, Any]:
    from hokma.broker import external
    from hokma.broker.contract import NotSupported

    try:
        return {"ok": True, "result": _encode(run(method, args, context))}
    except NotSupported as exc:
        return {"ok": False, "kind": "not_supported", "detail": str(exc)}
    except external.ConnectorError as exc:
        log.info("nt8 command %s refused code=%s", method, exc.code)
        return {"ok": False, "kind": "connector", "code": exc.code, "detail": exc.detail}
    except Exception as exc:                                  # noqa: BLE001  (the type only)
        log.warning("nt8 command %s failed in the server: %s", method, type(exc).__name__)
        return {"ok": False, "kind": "connector", "code": "nt8_command_failed", "detail": "SiomTrading Futures could not take the command"}


def serve_commands(folder: Path, run: Callable[..., Any] = run_on_server) -> int:
    """One pass over the spool: run every fresh signed request once and answer it. Returns how many it answered. Old files are removed."""
    spool = folder / COMMAND_FOLDER
    key = None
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
            if data is None or data.get("method") not in COMMAND_METHODS or not isinstance(data.get("args"), list) or not isinstance(data.get("id"), str):
                log.warning("nt8 command ignored: not signed or not valid")
                continue
            if abs(now - float(data.get("at") or 0)) > COMMAND_MAX_AGE:
                log.warning("nt8 command %s ignored: too old", data["method"])
                continue
            if not _first_time(data["id"], now):
                log.warning("nt8 command %s ignored: the id was already run", data["method"])
                continue
            context = _decode(data.get("context")) if isinstance(data.get("context"), dict) else None
            answer = _answer_of(data["method"], _decode(data["args"]), context, run)
            answer["id"] = data["id"]
            _put(spool / f"{data['id']}.res", _signed(json.dumps(answer, separators=(",", ":")), key))
            answered += 1
        else:
            try:
                if now - path.stat().st_mtime > 120:
                    path.unlink()
            except OSError:
                pass
    return answered


def start_commands(folder: Path | None = None, run: Callable[..., Any] = run_on_server, every: float = 0.1) -> bool:
    """In the server: look at the spool every `every` seconds for as long as the process lives. False when it is already looking."""
    global _started
    from hokma.core.config import hokma_data_dir

    target = folder or hokma_data_dir()
    with _started_lock:
        if _started:
            return False
        _started = True

    def loop() -> None:
        while True:
            try:
                serve_commands(target, run)
            except Exception as exc:                          # noqa: BLE001
                log.warning("the SiomTrading Futures command spool failed: %s", type(exc).__name__)
            time.sleep(every)

    threading.Thread(target=loop, name="nt8-commands", daemon=True).start()
    return True
