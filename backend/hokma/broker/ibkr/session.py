"""The IBKR session: ONE connection per installation from Hokma to IB Gateway on this same machine (API of TWS over a loopback socket),
shared by market data, the account, the P&L reader and the orders.

What this module keeps (it copies the shape of `hokma.schwab.stream`):
* the desired subscriptions (prices, kept-up-to-date bars, account, P&L), so a reconnection replays all of them;
* the state of the connection as `SourceStatus` (`connecting`, `live`, `reconnecting` with a code, `down` with a `connections.*` code);
* the reconnection with `BACKOFF_SECONDS`, endless while IB Gateway is on, and the heartbeat (`reqCurrentTime`, the only periodic request);
* a queue that never lets more than `messages_per_second` requests go out in a second, orders first;
* the account check: the fingerprint of every managed account against the account saved in the keyring. Another account: `down`
  with `connections.ibkr_wrong_account`, no subscription is made and no order goes out.

Nothing secret outside memory: account numbers and the user live in local variables and in the records handed to the connector. Logs carry
the kind of call, the code and milliseconds, never an account, a user or a message body; the logging filter also passes every text of the
library through `external.Scrubber`. The library itself is imported only by `_lib.py`.

States and codes the session reports (`SourceStatus.state` / `code`):
  connecting / ""                                  first connection in progress
  live / connected                                  connected and verified; prices may still be delayed (see `MarketTick.market_data_type`)
  reconnecting / network | timeout | lost | dropped | client_id_busy | mode   lost, retrying with BACKOFF_SECONDS (lost = code 1100)
  down / connections.ibkr_gateway_closed            nothing listens on the port (Gateway closed): it keeps retrying and goes live by itself
  down / connections.ibkr_wrong_account             Gateway is signed in to another account: keeps retrying, no order can go out
  down / connections.ibkr_competing_session         code 10197: another session took the market data; the socket stays, data resumes on its own
  down / connections.ibkr_denied                    the address is not loopback: terminal, nothing was opened
  down / stopped | not_started                      `stop()` was called / never started
"""
import asyncio
import heapq
import hmac
import itertools
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

from hokma.broker import external
from hokma.broker.ibkr import _lib
from hokma.broker.ibkr import records as rec
from hokma.market.providers import ProviderSpec, get_catalog
from hokma.market.stream import BACKOFF_SECONDS, SourceStatus, TerminalError

log = logging.getLogger("hokma.broker.ibkr.session")

KIND = "ibkr"
LOOPBACK = "127.0.0.1"
MODES = ("paper", "live")
FINGERPRINT_ENTRY = "ibkr.fingerprint_key"

GATEWAY_CLOSED = "connections.ibkr_gateway_closed"
COMPETING = "connections.ibkr_competing_session"
WRONG_ACCOUNT = "connections.ibkr_wrong_account"
DENIED = "connections.ibkr_denied"
NOT_ENTITLED = "market.not_entitled"

CODE_LOST, CODE_RESTORED_LOST_DATA, CODE_RESTORED_KEPT_DATA = 1100, 1101, 1102
CODE_COMPETING = 10197
CODE_SOCKET_REFUSED = 502
CODES_NO_DATA_PERMISSION = frozenset({354, 10089, 10186})       # 10089 is not in the official table (PROTOCOL.md): treated like 354; 10186 is 354 with delayed data off
CODE_UNKNOWN_CONTRACT, CODE_MAX_TICKERS = 200, 101
# The market data type asked at every connection. 3 (delayed): an instrument the account has a subscription for still streams live (its ticks say
# `market_data_type` 1) and one it has none for streams the free delayed prices (ticks say 3 or 4, the adapter marks them delayed) instead of
# the refusal 354 that type 1 gets. Bug 1314: a share or ETF without a subscription came back as "no data".
DEFAULT_DATA_TYPE = 3
FIRST_TICK_SECONDS = 8.0
FIRST_TICK_GRACE = 1.0                                    # seconds a bid or an ask that came alone waits for the last trade
FARM_OK_CODES = frozenset({2104, 2106, 2158})
CODE_CLIENT_ID_BUSY = 326

ORDER_PRIORITY, OTHER_PRIORITY = 0, 1
OPTION_GENERIC_TICKS = "100,101,106"                      # option volume, open interest, implied volatility
DEFAULT_GENERIC_TICKS = "221"                              # mark price
_ACCOUNT_LIKE = re.compile(r"\b[A-Z]{1,3}\d{5,9}\b")


class SessionError(Exception):
    """Base of what the session raises. `code` is a stable word, never the text of IBKR."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Unavailable(SessionError):
    """The session is not live (or not on the saved account): nothing was sent and nothing is queued for later."""

    def __init__(self) -> None:
        super().__init__("unavailable")


# ----------------------------------------------------------------------------------------------------------------- address


def check_address(host: str, port: int) -> None:
    """Refuse any address that is not this machine. The socket is never opened for another host (copy of `check_address` of the Schwab
    streamer and of the `check_base` of the old gateway client)."""
    if host != LOOPBACK or isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise TerminalError(DENIED, "address not allowed")


# ------------------------------------------------------------------------------------------------------------------ config


@dataclass(frozen=True)
class SessionConfig:
    """The values of `providers.json` (`host`, `ports`, section `stream` of the ibkr provider)."""
    host: str = LOOPBACK
    ports: tuple[tuple[str, int], ...] = (("paper", 4002), ("live", 4001))
    client_id: int = 17
    heartbeat: float = 15.0
    idle_timeout: float = 30.0
    connect_timeout: float = 10.0
    messages_per_second: int = 45

    @classmethod
    def from_spec(cls, spec: ProviderSpec) -> "SessionConfig":
        stream = spec.stream or {}
        ports = tuple((str(k), int(v)) for k, v in (spec.ports or {}).items()) or cls.ports
        return cls(spec.host or LOOPBACK, ports, int(stream.get("client_id", cls.client_id)),
                   float(stream.get("heartbeat_seconds", cls.heartbeat)), float(stream.get("idle_timeout_seconds", cls.idle_timeout)),
                   float(stream.get("connect_timeout_seconds", cls.connect_timeout)),
                   int(stream.get("messages_per_second", cls.messages_per_second)))

    def port(self, mode: str) -> int:
        return dict(self.ports)[mode]


# ------------------------------------------------------------------------------------------------------------------ pacing


class Pacer:
    """Lets at most `per_second` requests through in any sliding second. A waiting order always goes before any other request."""

    def __init__(self, per_second: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._limit = max(1, int(per_second))
        self._clock = clock
        self._window: deque[float] = deque()
        self._released: deque[float] = deque(maxlen=4096)           # the time of every request let through, for the tests and the diagnostics
        self._heap: list[tuple[int, int, int, asyncio.Future]] = []
        self._seq = itertools.count()
        self._task: asyncio.Task | None = None

    async def acquire(self, priority: int = OTHER_PRIORITY, weight: int = 1) -> None:
        """Wait for room for `weight` requests. Call right before sending them, with no await in between."""
        weight = max(1, min(int(weight), self._limit))
        future = asyncio.get_running_loop().create_future()
        heapq.heappush(self._heap, (priority, next(self._seq), weight, future))
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._pump())
        await future

    def peak(self) -> int:
        """The most requests let through inside any one second since this pacer exists (up to the last 4096)."""
        times = list(self._released)
        return max((sum(1 for t in times[i:] if t - start < 1.0) for i, start in enumerate(times)), default=0)

    async def _pump(self) -> None:
        while self._heap:
            now = self._clock()
            while self._window and now - self._window[0] >= 1.0:
                self._window.popleft()
            _, _, weight, future = self._heap[0]
            if future.done():
                heapq.heappop(self._heap)
                continue
            if len(self._window) + weight <= self._limit:
                heapq.heappop(self._heap)
                self._window.extend([now] * weight)
                self._released.extend([now] * weight)
                future.set_result(None)
                continue
            await asyncio.sleep(max(0.001, self._window[0] + 1.0 - now))
        self._task = None


# ------------------------------------------------------------------------------------------------------------------ secrets in logs

_known: dict[str, str] = {}
_known_lock = threading.Lock()


def register_secret(identifier: str, masked: str | None = None) -> None:
    """Teach the scrubber an identifier (an account, the user) so every text of the library shows its mask instead."""
    if identifier:
        with _known_lock:
            _known[identifier] = masked or external.mask(identifier)


def scrub(text: str) -> str:
    """A text of IBKR or of the library with every known identifier, and anything shaped like an account number, masked."""
    with _known_lock:
        known = dict(_known)
    text = external.Scrubber(known).text(str(text))
    return _ACCOUNT_LIKE.sub(lambda m: external.mask(m.group(0)), text)


class _NoIbkrSecrets(logging.Filter):
    """The library logs message bodies at debug level and error texts that can name the account. Debug records are dropped; every other
    record is rewritten through `scrub` (the copy of `_NoStreamerSecrets` of Schwab, plus `external.Scrubber`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno <= logging.DEBUG:
            return False
        text = scrub(record.getMessage())
        if record.exc_info:
            text += f" ({record.exc_info[0].__name__})"                  # the traceback and the text of the exception are dropped
        record.msg, record.args, record.exc_info, record.exc_text = text, None, None, None
        return True


_filter = _NoIbkrSecrets()
for _name in _lib.LIBRARY_LOGGERS:
    logging.getLogger(_name).addFilter(_filter)


def fingerprint_check(saved_account: Callable[[], str | None]) -> Callable[[list[str]], bool]:
    """The account check of the session: True when the account saved in the keyring (`saved_account()`) is one of the managed accounts,
    compared by HMAC fingerprint with the local key. Nothing saved: nothing to compare, accepted."""

    def check(accounts: list[str]) -> bool:
        saved = saved_account()
        if not saved:
            return True
        key = external.load_key(FINGERPRINT_ENTRY, create=True)
        if key is None:
            return False
        wanted = external.fingerprint(key, saved)
        return any(hmac.compare_digest(external.fingerprint(key, a), wanted) for a in accounts)

    return check


# ------------------------------------------------------------------------------------------------------------------ the session


class _Retry(Exception):
    def __init__(self, state: str, code: str) -> None:
        super().__init__(code)
        self.state, self.code = state, code


@dataclass
class _Market:
    spec: rec.ContractSpec
    generic: str
    on_tick: Callable[[rec.MarketTick], None]
    on_issue: Callable[[rec.SymbolIssue], None] | None


@dataclass
class _Bars:
    spec: rec.ContractSpec
    bar_size: str
    duration: str
    what: str
    use_rth: bool
    on_update: Callable[[rec.BarsUpdate], None]


class IbkrSession:
    """The one session. Every method below that says "never blocks" returns at once and applies now (connected) or after the next
    connection. Nobody but this class talks to the library (`_lib.py`)."""

    def __init__(self, config: SessionConfig | None = None, *, backoff: tuple[float, ...] | None = None,
                 link_factory: Callable[[], "_lib.Link"] | None = None) -> None:
        self._cfg = config or SessionConfig()
        self._backoff = backoff if backoff is not None else BACKOFF_SECONDS
        self._link_factory = link_factory or _lib.Link
        self._mode = "paper"
        self._status = SourceStatus("down", "not_started")
        self._listeners: list[Callable[[SourceStatus], None]] = []
        self._runner: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closing = False
        self._link: _lib.Link | None = None
        self._current: _lib.Link | None = None                  # the link of the attempt in course: events of older ones are ignored
        self._gone: asyncio.Future | None = None
        self._accounts: list[str] = []
        self._account_check: Callable[[list[str]], bool] | None = None
        self._pacer = Pacer(self._cfg.messages_per_second)
        self._market: dict[str, _Market] = {}
        self._lines: dict[rec.ContractSpec, tuple[object, set[str]]] = {}
        self._handle_keys: dict[int, set[str]] = {}
        self._bars: dict[str, _Bars] = {}
        self._bar_handles: dict[str, object] = {}
        self._watch_account: str | None = None
        self._pnl_want: dict[str, Callable[[rec.PnlRecord], None] | None] = {}
        self._pnl_single_want: dict[tuple[str, int], Callable[[rec.PnlSingleRecord], None] | None] = {}
        self._pnl: dict[str, rec.PnlRecord] = {}
        self._pnl_single: dict[tuple[str, int], rec.PnlSingleRecord] = {}
        self._account_stamp: dict[str, float] = {}
        self._data_type = DEFAULT_DATA_TYPE
        self._resolved: dict[rec.ContractSpec, rec.ContractSpec] = {}      # spec without conId -> the spec IBKR filled in (conIds do not change)
        self._competing = False
        self._was_live = False
        self._tasks: set[asyncio.Task] = set()
        self._order_listeners: list[Callable[[rec.OrderRecord], None]] = []
        self._fill_listeners: list[Callable[[rec.FillRecord], None]] = []
        self._commission_listeners: list[Callable[[rec.CommissionRecord], None]] = []
        self._issue_listeners: list[Callable[[rec.OrderIssue], None]] = []

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._status.state}>"             # nothing the session holds is ever shown

    # ------------------------------------------------------------------------------------------------ state

    @property
    def status(self) -> SourceStatus:
        return self._status

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_live(self) -> bool:
        """Connected, on the saved account and with nothing reported against the data. Orders go out only when this is True."""
        return self._status.state == "live" and self._link is not None

    def require_live(self) -> None:
        if not self.is_live:
            raise Unavailable()

    def add_status_listener(self, listener: Callable[[SourceStatus], None]) -> Callable[[], None]:
        """Called with every change of status (it also gets the current one at once). Returns the function that removes it."""
        self._listeners.append(listener)
        listener(self._status)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def run_blocking(self, coroutine: Awaitable, timeout: float = 30.0):
        """Run a coroutine of the session on its own loop and wait for the answer: the way for the synchronous code of Hokma (the connector and the
        readers run in worker threads) to use the session. Raises `Unavailable` when the session has no running loop, and RuntimeError when it
        is called from that loop itself (it would never return)."""
        loop = self._loop
        if loop is None or not loop.is_running():
            getattr(coroutine, "close", lambda: None)()
            raise Unavailable()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            getattr(coroutine, "close", lambda: None)()
            raise RuntimeError("a blocking call was made from the loop of the IBKR session")
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout)

    def set_account_check(self, check: Callable[[list[str]], bool] | None) -> None:
        """`check(accounts)` is True when Gateway is on the account Hokma expects (see `fingerprint_check`). Applied at every connection."""
        self._account_check = check

    def managed_accounts(self) -> list[str]:
        """The account numbers Gateway is signed in to. ONLY for the connector: outside it an account is its local id and its mask."""
        return list(self._accounts) if self.is_live else []

    def set_mode(self, mode: str) -> None:
        """`paper` (port 4002) or `live` (port 4001). A running session drops its connection and reconnects on the new port."""
        if mode not in MODES:
            raise ValueError("mode must be paper or live")
        changed = mode != self._mode
        self._mode = mode
        if changed and self._runner is not None and not self._runner.done():
            self._drop("mode")

    def set_market_data_type(self, kind: int) -> None:
        """1 live, 2 frozen, 3 delayed, 4 delayed frozen. Default 1. Sent now and after every reconnection."""
        if kind not in (1, 2, 3, 4):
            raise ValueError("market data type is 1 to 4")
        self._data_type = kind
        if self.is_live:
            self._spawn(self._send(self._link, lambda link: link.set_market_data_type(kind)))

    def _set(self, state: str, code: str = "", detail: str = "") -> None:
        status = SourceStatus(state, code, detail)
        if status == self._status:
            return
        self._status = status
        log.info("ibkr status state=%s code=%s", state, code)
        for listener in list(self._listeners):
            try:
                listener(status)
            except Exception:
                log.warning("ibkr status listener failed")

    # ------------------------------------------------------------------------------------------------ life

    async def start(self, mode: str | None = None) -> None:
        if mode is not None:
            self.set_mode(mode)
        if self._runner is not None and not self._runner.done():
            return
        self._closing = False
        self._loop = asyncio.get_running_loop()
        self._set("connecting")
        self._runner = asyncio.create_task(self._run(), name="ibkr-session")

    async def stop(self) -> None:
        self._closing = True
        runner, self._runner = self._runner, None
        if runner is not None:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)
        self._teardown()
        for task in list(self._tasks):
            task.cancel()
        self._set("down", "stopped")

    def _drop(self, code: str) -> None:
        if self._gone is not None and not self._gone.done():
            self._gone.set_result(code)

    def _spawn(self, coroutine: Awaitable) -> None:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _teardown(self) -> None:
        link, self._link = self._link, None
        self._accounts = []
        self._pnl, self._pnl_single, self._account_stamp = {}, {}, {}
        self._lines, self._handle_keys, self._bar_handles = {}, {}, {}
        if link is not None:
            try:
                link.disconnect()
            except Exception:
                log.warning("ibkr disconnect failed")

    async def _run(self) -> None:
        attempt = 0
        while not self._closing:
            self._was_live = False
            try:
                await self._connection()
                state, code = "reconnecting", "closed"
            except asyncio.CancelledError:
                raise
            except TerminalError as error:
                self._set("down", error.code)
                return
            except _Retry as error:
                state, code = error.state, error.code
            except Exception as error:                              # a drop: classified, the text of the exception is never shown
                state, code = self._classify(error)
                log.warning("ibkr connection ended kind=%s", type(error).__name__)
            self._teardown()
            if self._closing:
                return
            attempt = 0 if self._was_live else attempt + 1
            self._set(state, code)
            await asyncio.sleep(self._backoff[min(attempt, len(self._backoff) - 1)])

    @staticmethod
    def _classify(error: BaseException) -> tuple[str, str]:
        if isinstance(error, ConnectionRefusedError):
            return "down", GATEWAY_CLOSED
        if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
            return "reconnecting", "timeout"
        if f"Error {CODE_CLIENT_ID_BUSY}" in str(error):
            return "reconnecting", "client_id_busy"
        if f"Error {CODE_SOCKET_REFUSED}" in str(error):
            return "down", GATEWAY_CLOSED
        if isinstance(error, OSError):
            return "reconnecting", "network"
        return "reconnecting", "dropped"

    async def _connection(self) -> None:
        port = self._cfg.port(self._mode)
        check_address(self._cfg.host, port)
        link = self._link_factory()
        self._current = link
        self._bind(link)
        link.throttle(self._cfg.messages_per_second)
        self._gone = asyncio.get_running_loop().create_future()
        started = time.monotonic()
        try:
            await link.connect(self._cfg.host, port, self._cfg.client_id, self._cfg.connect_timeout)
        except BaseException:
            link.disconnect()
            raise
        log.info("ibkr call=connect ms=%d", int((time.monotonic() - started) * 1000))
        try:
            accounts = link.managed_accounts()
            for account in accounts:
                register_secret(account)
            if not accounts or (self._account_check is not None and not self._account_check(accounts)):
                raise _Retry("down", WRONG_ACCOUNT)
            self._accounts = accounts
            self._link = link
            self._competing = False
            await self._replay(link)
            self._was_live = True
            self._set("live", "connected")
            await self._watch(link)
        finally:
            if self._link is not link:
                link.disconnect()

    async def _watch(self, link: "_lib.Link") -> None:
        beat = asyncio.create_task(self._heartbeat(link))
        try:
            done, _ = await asyncio.wait({beat, self._gone}, return_when=asyncio.FIRST_COMPLETED)
            if self._gone in done:
                raise _Retry("reconnecting", self._gone.result())
            beat.result()
        finally:
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)

    async def _heartbeat(self, link: "_lib.Link") -> None:
        """The only periodic request: `reqCurrentTime` every `heartbeat` seconds; no answer in `idle_timeout` closes the connection."""
        while True:
            await asyncio.sleep(self._cfg.heartbeat)
            await self._pacer.acquire(OTHER_PRIORITY)
            started = time.monotonic()
            try:
                await asyncio.wait_for(link.current_time(), self._cfg.idle_timeout)
            except (TimeoutError, asyncio.TimeoutError):
                raise _Retry("reconnecting", "timeout") from None
            log.debug("ibkr call=heartbeat ms=%d", int((time.monotonic() - started) * 1000))

    # ------------------------------------------------------------------------------------------------ what the link tells

    def _bind(self, link: "_lib.Link") -> None:
        h = link.handlers
        h.on_disconnected = lambda: self._on_disconnected(link)
        h.on_error = lambda req_id, code, text: self._on_error(link, req_id, code, text)
        h.on_ticks = self._on_ticks
        h.on_stream_error = self._on_stream_error
        h.on_bars = self._on_bars
        h.on_order = lambda order: self._fan(self._order_listeners, order)
        h.on_fill = lambda fill: self._fan(self._fill_listeners, fill)
        h.on_commission = lambda report: self._fan(self._commission_listeners, report)
        h.on_pnl = self._on_pnl
        h.on_pnl_single = self._on_pnl_single
        h.on_account_activity = lambda account: self._account_stamp.__setitem__(account, time.monotonic())

    @staticmethod
    def _fan(listeners: list, item) -> None:
        for listener in list(listeners):
            try:
                listener(item)
            except Exception:
                log.warning("ibkr listener failed")

    def _on_disconnected(self, link: "_lib.Link") -> None:
        if link is self._current:
            self._drop("network")

    def _on_error(self, link: "_lib.Link", req_id: int, code: int, text: str) -> None:
        if link is not self._current:
            return
        log.info("ibkr error code=%d", code)
        if code == CODE_LOST:
            self._set("reconnecting", "lost")
        elif code in (CODE_RESTORED_LOST_DATA, CODE_RESTORED_KEPT_DATA):
            self._competing = False
            self._set("live", "connected")
            if code == CODE_RESTORED_LOST_DATA:
                self._spawn(self._refresh(link))
        elif code == CODE_COMPETING:
            self._competing = True
            self._set("down", COMPETING)
        elif code in FARM_OK_CODES and self._competing:
            self._competing = False
            self._set("live", "connected")
            self._spawn(self._refresh(link))
        elif req_id >= 0 and code >= 100 and not 2100 <= code < 2200 and link.knows_order(req_id):
            self._fan(self._issue_listeners, rec.OrderIssue(req_id, code, self._issue_kind(code), scrub(text)))

    @staticmethod
    def _issue_kind(code: int) -> str:
        if code in _lib.PRECAUTION_CODES:
            return "precaution"
        if code in _lib.READ_ONLY_CODES:
            return "read_only"
        if code in _lib.CANCEL_REFUSED_CODES:
            return "cancel_refused"
        return "rejected"

    def _on_ticks(self, items: list) -> None:
        for handle, tick in items:
            for key in list(self._handle_keys.get(id(handle), ())):
                want = self._market.get(key)
                if want is not None:
                    try:
                        want.on_tick(tick)
                    except Exception:
                        log.warning("ibkr tick callback failed")

    def _on_stream_error(self, handle: object, code: int, text: str, ended: bool) -> None:
        keys = list(self._handle_keys.get(id(handle), ()))
        if not keys:
            for key, bars_handle in self._bar_handles.items():
                if bars_handle is handle:
                    keys.append(key)
        if code in CODES_NO_DATA_PERMISSION:
            kind = "not_entitled"
        elif code == CODE_UNKNOWN_CONTRACT:
            kind = "unknown"
        elif code == CODE_MAX_TICKERS:
            kind = "limit"
        else:
            kind = "other"
        log.info("ibkr stream error code=%d kind=%s", code, kind)
        for key in keys:
            self._issue(key, code, kind)

    def _issue(self, key: str, code: int, kind: str) -> None:
        """IBKR refused a key. Unless the kind is "other" the key is dropped and not asked again (Schwab does the same)."""
        want = self._market.get(key)
        if kind != "other":
            if want is not None:
                self._forget_market(key)
            self._bars.pop(key, None)
            self._bar_handles.pop(key, None)
        if want is not None and want.on_issue is not None:
            try:
                want.on_issue(rec.SymbolIssue(key, code, kind))
            except Exception:
                log.warning("ibkr issue callback failed")

    def _on_bars(self, handle: object, bars: tuple, has_new_bar: bool) -> None:
        for key, bars_handle in list(self._bar_handles.items()):
            if bars_handle is handle and key in self._bars:
                self._bars[key].on_update(rec.BarsUpdate(key, bars, has_new_bar, False))

    def _on_pnl(self, account: str, pnl: rec.PnlRecord) -> None:
        self._pnl[account] = pnl
        callback = self._pnl_want.get(account)
        if callback is not None:
            callback(pnl)

    def _on_pnl_single(self, account: str, pnl: rec.PnlSingleRecord) -> None:
        self._pnl_single[(account, pnl.con_id)] = pnl
        callback = self._pnl_single_want.get((account, pnl.con_id))
        if callback is not None:
            callback(pnl)

    # ------------------------------------------------------------------------------------------------ replay

    async def _send(self, link: "_lib.Link | None", call: Callable, priority: int = OTHER_PRIORITY, weight: int = 1):
        """One request through the queue. Nothing is sent when the link is not the live one."""
        if link is None or link is not self._link:
            return None
        await self._pacer.acquire(priority, weight)
        started = time.monotonic()
        result = call(link)
        if asyncio.iscoroutine(result):
            result = await result
        log.debug("ibkr call ms=%d", int((time.monotonic() - started) * 1000))
        return result

    async def _replay(self, link: "_lib.Link") -> None:
        """After a connection (and after code 1101): put back the data type, the account, the open orders and every wanted stream."""
        timeout = self._cfg.connect_timeout
        await self._send(link, lambda l: l.set_market_data_type(self._data_type))
        if self._watch_account:
            await self._guard(self._send(link, lambda l: l.account_updates(self._watch_account)), timeout)
        await self._guard(self._send(link, lambda l: l.request_open_orders()), timeout)
        await self._guard(self._send(link, lambda l: l.request_executions()), timeout)
        await self._replay_streams(link)

    async def _replay_streams(self, link: "_lib.Link") -> None:
        for account in list(self._pnl_want):
            await self._send(link, lambda l, a=account: l.req_pnl(a))
        for account, con_id in list(self._pnl_single_want):
            await self._send(link, lambda l, a=account, c=con_id: l.req_pnl_single(a, c))
        for key in list(self._market):
            await self._open_market(link, key)
        for key in list(self._bars):
            await self._open_bars(link, key)

    async def _guard(self, work: Awaitable, timeout: float) -> None:
        try:
            await asyncio.wait_for(work, timeout)
        except (TimeoutError, asyncio.TimeoutError):
            log.warning("ibkr startup request timed out")

    async def _refresh(self, link: "_lib.Link") -> None:
        """Code 1101 or the end of a competing session: IBKR lost the streams, ask for all of them again."""
        if link is not self._link:
            return
        for spec, (handle, keys) in list(self._lines.items()):
            await self._send(link, lambda l, h=handle: l.cancel_market(h))
        for key, handle in list(self._bar_handles.items()):
            await self._send(link, lambda l, h=handle: l.cancel_bars(h))
        self._lines, self._handle_keys, self._bar_handles = {}, {}, {}
        for account in list(self._pnl_want):
            await self._send(link, lambda l, a=account: l.cancel_pnl(a))
        for account, con_id in list(self._pnl_single_want):
            await self._send(link, lambda l, a=account, c=con_id: l.cancel_pnl_single(a, c))
        if self._watch_account:
            await self._guard(self._send(link, lambda l: l.account_updates(self._watch_account)), self._cfg.connect_timeout)
        await self._replay_streams(link)

    # ------------------------------------------------------------------------------------------------ market data

    def subscribe_market(self, key: str, spec: rec.ContractSpec, on_tick: Callable[[rec.MarketTick], None],
                         on_issue: Callable[[rec.SymbolIssue], None] | None = None, generic_ticks: str | None = None) -> None:
        """Stream the level 1 of one instrument under `key` (never blocks). `on_tick(MarketTick)` gets the whole state at every update;
        `on_issue(SymbolIssue)` hears that IBKR refused it (no permission, unknown, line limit) and then the key is dropped and not retried.
        Two keys on the same instrument share one line. Options default to the generic ticks 100, 101, 106; the rest to 221 (mark)."""
        if key in self._market:
            self.unsubscribe_market(key)
        generic = generic_ticks if generic_ticks is not None else (OPTION_GENERIC_TICKS if spec.kind == rec.OPTION else DEFAULT_GENERIC_TICKS)
        self._market[key] = _Market(spec, generic, on_tick, on_issue)
        if self.is_live:
            self._spawn(self._open_market(self._link, key))

    async def _resolve(self, link: "_lib.Link", spec: rec.ContractSpec) -> rec.ContractSpec | None:
        """The library needs a conId on every stream. A spec without one is looked up once (`reqContractDetails`); None when IBKR knows
        no such contract or the spec points at several of them."""
        if spec.con_id:
            return spec
        known = self._resolved.get(spec)
        if known is not None:
            return known
        found = await self._send(link, lambda l: l.contract_details(spec)) or []
        if len(found) > 1 and spec.kind == rec.EQUITY:
            exact = [i for i in found if i.spec.primary_exchange == spec.primary_exchange or i.spec.symbol == spec.symbol]
            found = exact[:1] if exact else found
        if len(found) != 1:
            return None
        self._resolved[spec] = found[0].spec
        return found[0].spec

    async def _open_market(self, link: "_lib.Link", key: str) -> None:
        want = self._market.get(key)
        if want is None or link is not self._link:
            return
        spec = await self._resolve(link, want.spec)
        if spec is None:
            self._issue(key, 200, "unknown")
            return
        line = self._lines.get(want.spec)
        if line is not None:
            line[1].add(key)
            self._handle_keys[id(line[0])] = line[1]
            return
        handle = await self._send(link, lambda l: l.market_data(spec, want.generic))
        if handle is None:
            return
        line = self._lines.get(want.spec)                       # another key on the same instrument may have opened it while this one waited
        if line is not None:
            if key in self._market:
                line[1].add(key)
            return
        if key not in self._market:                             # it was dropped while the request waited in the queue
            self._spawn(self._send(link, lambda l: l.cancel_market(handle)))
            return
        keys = {key}
        self._lines[want.spec] = (handle, keys)
        self._handle_keys[id(handle)] = keys

    def unsubscribe_market(self, key: str) -> None:
        """Stop the stream of a key (never blocks). The line is cancelled when no other key uses it."""
        self._forget_market(key)

    def _forget_market(self, key: str) -> _Market | None:
        want = self._market.pop(key, None)
        if want is None:
            return None
        line = self._lines.get(want.spec)
        if line is not None:
            line[1].discard(key)
            if not line[1]:
                self._lines.pop(want.spec, None)
                self._handle_keys.pop(id(line[0]), None)
                link = self._link
                if link is not None and self.is_live:
                    self._spawn(self._send(link, lambda l, h=line[0]: l.cancel_market(h)))
        return want

    def subscribed_keys(self) -> set[str]:
        return set(self._market) | set(self._bars)

    # ------------------------------------------------------------------------------------------------ bars

    def subscribe_bars(self, key: str, spec: rec.ContractSpec, on_update: Callable[[rec.BarsUpdate], None], *, bar_size: str = "1 min",
                       duration: str = "1 D", what: str = "TRADES", use_rth: bool = False) -> None:
        """Keep a bar series up to date under `key` (never blocks): `reqHistoricalData(keepUpToDate=True)`. `on_update` first gets the
        whole series (`initial=True`), then every change (the last bar, or the last two when a new bar started: `has_new_bar`).
        After a reconnection the series arrives whole again."""
        if key in self._bars:
            self.unsubscribe_bars(key)
        self._bars[key] = _Bars(spec, bar_size, duration, what, use_rth, on_update)
        if self.is_live:
            self._spawn(self._open_bars(self._link, key))

    async def _open_bars(self, link: "_lib.Link", key: str) -> None:
        want = self._bars.get(key)
        if want is None or link is not self._link:
            return
        spec = await self._resolve(link, want.spec)
        if spec is None:
            self._issue(key, 200, "unknown")
            return
        try:
            result = await self._send(link, lambda l: l.bars(spec, want.duration, want.bar_size, want.what, want.use_rth, True,
                                                              "", self._cfg.connect_timeout))
        except Exception:
            log.warning("ibkr bars request failed")
            return
        if result is None or key not in self._bars:
            return
        handle, bars = result
        if handle is not None:
            self._bar_handles[key] = handle
        want.on_update(rec.BarsUpdate(key, bars, False, True))

    def unsubscribe_bars(self, key: str) -> None:
        self._bars.pop(key, None)
        handle = self._bar_handles.pop(key, None)
        if handle is not None and self.is_live:
            self._spawn(self._send(self._link, lambda l: l.cancel_bars(handle)))

    async def history(self, spec: rec.ContractSpec, duration: str, bar_size: str, what: str = "TRADES", use_rth: bool = False,
                      end: str = "") -> tuple[rec.BarRecord, ...]:
        """One historical answer (`reqHistoricalData`, no stream). `end` is "" for now. Raises `Unavailable` when not live."""
        self.require_live()
        link = self._link
        resolved = await self._resolve(link, spec)
        if resolved is None:
            raise SessionError("unknown_contract")
        try:
            result = await self._send(link, lambda l: l.bars(resolved, duration, bar_size, what, use_rth, False, end, 60.0))
        except _lib.NotEntitled:
            raise SessionError("not_entitled") from None
        if result is None:
            raise Unavailable()
        return result[1]

    def history_blocking(self, spec: rec.ContractSpec, duration: str, bar_size: str, what: str = "TRADES", use_rth: bool = False,
                         end: str = "", timeout: float = 90.0) -> tuple[rec.BarRecord, ...]:
        """`history` for a worker thread (the history fetchers are synchronous): it runs on the loop of the session and waits."""
        if self._loop is None or not self.is_live:
            raise Unavailable()
        return asyncio.run_coroutine_threadsafe(self.history(spec, duration, bar_size, what, use_rth, end), self._loop).result(timeout)

    async def first_tick(self, spec: rec.ContractSpec, timeout: float = FIRST_TICK_SECONDS) -> rec.MarketTick:
        """The level 1 of one instrument as it stands once a price arrived (the last trade, or after `FIRST_TICK_GRACE` seconds the bid or the
        ask that came alone), then the line is closed: a one shot read of the price, for what is not worth a stream. Delayed when the account has
        no subscription (see `DEFAULT_DATA_TYPE`). Raises `SessionError` with `not_entitled`, `unknown_contract`, `line_limit` or `no_price`
        (nothing came in `timeout`), `Unavailable` when not live."""
        self.require_live()
        loop = asyncio.get_running_loop()
        key = f"once:{id(spec)}:{time.monotonic_ns()}"
        seen: list[rec.MarketTick] = []
        first_at: list[float] = []
        refused: list[str] = []

        def on_tick(tick: rec.MarketTick) -> None:
            if any(v is not None for v in (tick.last, tick.bid, tick.ask, tick.close)):
                seen[:] = [tick]
                if not first_at:
                    first_at.append(loop.time())

        def on_issue(issue: rec.SymbolIssue) -> None:
            refused.append({"not_entitled": "not_entitled", "unknown": "unknown_contract", "limit": "line_limit"}.get(issue.kind, "no_price"))

        self.subscribe_market(key, spec, on_tick, on_issue)
        try:
            deadline = loop.time() + timeout
            while True:
                if refused and not seen:
                    raise SessionError(refused[0])
                if seen and (seen[0].last is not None or loop.time() - first_at[0] >= FIRST_TICK_GRACE):
                    return seen[0]
                if loop.time() >= deadline:
                    raise SessionError("no_price")
                await asyncio.sleep(0.02)
        finally:
            self.unsubscribe_market(key)

    def first_tick_blocking(self, spec: rec.ContractSpec, timeout: float = FIRST_TICK_SECONDS) -> rec.MarketTick:
        """`first_tick` for a worker thread."""
        if self._loop is None or not self.is_live:
            raise Unavailable()
        return asyncio.run_coroutine_threadsafe(self.first_tick(spec, timeout), self._loop).result(timeout + 5)

    # ------------------------------------------------------------------------------------------------ contracts

    async def contract_details(self, spec: rec.ContractSpec) -> list[rec.ContractInfo]:
        """`reqContractDetails`: every contract that matches the spec, filled in (conId, tick, multiplier, hours). Empty when none."""
        self.require_live()
        return await self._send(self._link, lambda l: l.contract_details(spec)) or []

    async def option_params(self, symbol: str, con_id: int, sec_type: str = "STK", fut_fop_exchange: str = "") -> list[rec.OptionChain]:
        """`reqSecDefOptParams`: expirations and strikes of the options of an underlying, one entry per exchange."""
        self.require_live()
        return await self._send(self._link, lambda l: l.option_params(symbol, fut_fop_exchange, sec_type, con_id)) or []

    # ------------------------------------------------------------------------------------------------ account

    def watch_account(self, account: str) -> None:
        """Stream the account values and the portfolio of one account (`reqAccountUpdates`: IBKR allows ONE at a time). Never blocks."""
        register_secret(account)
        self._watch_account = account
        if self.is_live:
            self._spawn(self._guard(self._send(self._link, lambda l: l.account_updates(account)), self._cfg.connect_timeout))

    def account_values(self, account: str) -> list[rec.AccountValueRecord]:
        """The cache of `reqAccountUpdates`. Empty when the session is not live."""
        return self._link.account_values(account) if self.is_live else []

    def account_value(self, account: str, tag: str, currency: str | None = None) -> Decimal | None:
        """One number of the account (`NetLiquidation`, `TotalCashValue`, `BuyingPower`...): the entry in `currency`, else the BASE one,
        else the first. None when IBKR has not given it (never 0)."""
        found = [v for v in self.account_values(account) if v.tag == tag]
        if not found:
            return None
        pick = next((v for v in found if currency and v.currency == currency), None) or next((v for v in found if v.currency == "BASE"), found[0])
        try:
            return Decimal(pick.value)
        except Exception:
            return None

    def account_age(self, account: str) -> float | None:
        """Seconds since the last account or portfolio update of that account, None if there was none."""
        stamp = self._account_stamp.get(account)
        return None if stamp is None else time.monotonic() - stamp

    def positions(self, account: str) -> list[rec.PositionRecord]:
        """The cache of the portfolio (`updatePortfolio`), every number IBKR's own. Empty when not live."""
        return self._link.portfolio(account) if self.is_live else []

    def watch_pnl(self, account: str, on_pnl: Callable[[rec.PnlRecord], None] | None = None) -> None:
        """Stream the day, open and realized P&L of the account (`reqPnL`). Never blocks; read with `pnl`."""
        register_secret(account)
        self._pnl_want[account] = on_pnl
        if self.is_live:
            self._spawn(self._send(self._link, lambda l: l.req_pnl(account)))

    def unwatch_pnl(self, account: str) -> None:
        self._pnl_want.pop(account, None)
        self._pnl.pop(account, None)
        if self.is_live:
            self._spawn(self._send(self._link, lambda l: l.cancel_pnl(account)))

    def pnl(self, account: str, max_age: float | None = None) -> rec.PnlRecord | None:
        """The last `reqPnL` update. None when the session is not live, there is none yet, or it is older than `max_age` seconds
        (the freshness rule of the P&L reader: no data from the broker, at once)."""
        if not self.is_live:
            return None
        pnl = self._pnl.get(account)
        if pnl is None or (max_age is not None and time.monotonic() - pnl.updated_at > max_age):
            return None
        return pnl

    def watch_pnl_single(self, account: str, con_id: int, on_pnl: Callable[[rec.PnlSingleRecord], None] | None = None) -> None:
        """Stream one position's P&L (`reqPnLSingle`, about once a second)."""
        self._pnl_single_want[(account, con_id)] = on_pnl
        if self.is_live:
            self._spawn(self._send(self._link, lambda l: l.req_pnl_single(account, con_id)))

    def unwatch_pnl_single(self, account: str, con_id: int) -> None:
        self._pnl_single_want.pop((account, con_id), None)
        self._pnl_single.pop((account, con_id), None)
        if self.is_live:
            self._spawn(self._send(self._link, lambda l: l.cancel_pnl_single(account, con_id)))

    def pnl_single(self, account: str, con_id: int) -> rec.PnlSingleRecord | None:
        return self._pnl_single.get((account, con_id)) if self.is_live else None

    def watching_account(self) -> str | None:
        """The account whose values and portfolio are streamed now (IBKR allows one at a time), or None."""
        return self._watch_account

    def watching_pnl(self, account: str) -> bool:
        return account in self._pnl_want

    def watched_pnl_single(self, account: str) -> set[int]:
        """The contract ids whose `reqPnLSingle` is wanted for the account."""
        return {con_id for acct, con_id in self._pnl_single_want if acct == account}

    # ------------------------------------------------------------------------------------------------ orders

    def add_order_listener(self, listener: Callable[[rec.OrderRecord], None]) -> Callable[[], None]:
        """Every new order and every change of status, also those the owner put by hand in IBKR. Survives reconnections."""
        self._order_listeners.append(listener)
        return lambda: self._order_listeners.remove(listener) if listener in self._order_listeners else None

    def add_fill_listener(self, listener: Callable[[rec.FillRecord], None]) -> Callable[[], None]:
        """Every execution (also the day's ones after a reconnection: the same `exec_id` can come twice, the listener deduplicates)."""
        self._fill_listeners.append(listener)
        return lambda: self._fill_listeners.remove(listener) if listener in self._fill_listeners else None

    def add_commission_listener(self, listener: Callable[[rec.CommissionRecord], None]) -> Callable[[], None]:
        self._commission_listeners.append(listener)
        return lambda: self._commission_listeners.remove(listener) if listener in self._commission_listeners else None

    def add_issue_listener(self, listener: Callable[[rec.OrderIssue], None]) -> Callable[[], None]:
        """Errors IBKR sends about an order (refused, held by the order precautions of Gateway, cancel refused)."""
        self._issue_listeners.append(listener)
        return lambda: self._issue_listeners.remove(listener) if listener in self._issue_listeners else None

    async def place_orders(self, spec: rec.ContractSpec, orders: list[rec.OrderSpec]) -> list[int]:
        """Send one group of ordinary orders in a single go (a bracket or an OCO pair is a group of 2 or 3) and return their order ids.
        Orders go first in the queue. Raises `Unavailable` at once when the session is not live: nothing is ever kept for later."""
        self.require_live()
        link = self._link
        await self._pacer.acquire(ORDER_PRIORITY, len(orders))
        if link is not self._link or not self.is_live:
            raise Unavailable()
        started = time.monotonic()
        ids = link.place_group(spec, orders)
        log.info("ibkr call=place_orders n=%d ms=%d", len(orders), int((time.monotonic() - started) * 1000))
        return ids

    async def modify_order(self, order_id: int, *, quantity: Decimal | None = None, limit_price: Decimal | None = None,
                           stop_price: Decimal | None = None, tif: str | None = None) -> bool:
        """Change a working order in place (same order id). False when the order is not working."""
        self.require_live()
        link = self._link
        await self._pacer.acquire(ORDER_PRIORITY)
        if link is not self._link or not self.is_live:
            raise Unavailable()
        return link.modify(order_id, quantity, limit_price, stop_price, tif)

    async def cancel_order(self, order_id: int) -> bool:
        """Cancel a working order. False when it does not work any more (done or unknown)."""
        self.require_live()
        link = self._link
        await self._pacer.acquire(ORDER_PRIORITY)
        if link is not self._link or not self.is_live:
            raise Unavailable()
        return link.cancel(order_id)

    async def what_if(self, spec: rec.ContractSpec, order: rec.OrderSpec) -> rec.WhatIfRecord:
        """Margin and commission according to IBKR (`whatIfOrder`). Nothing is sent to the market."""
        self.require_live()
        return await self._send(self._link, lambda l: l.what_if(spec, order), ORDER_PRIORITY)

    def order(self, order_id: int) -> rec.OrderRecord | None:
        return self._link.order(order_id) if self.is_live else None

    def orders(self) -> list[rec.OrderRecord]:
        """Every order of this connection's cache: the ones Hokma placed and the ones in IBKR (loaded at connection)."""
        return self._link.orders() if self.is_live else []

    async def refresh_open_orders(self) -> list[rec.OrderRecord]:
        self.require_live()
        return await self._send(self._link, lambda l: l.request_open_orders()) or []

    async def refresh_executions(self) -> list[rec.FillRecord]:
        """Ask for the executions of the day again: each one reaches the fill and commission listeners (the same `exec_id` can come twice)."""
        self.require_live()
        return await self._send(self._link, lambda l: l.request_executions()) or []

    async def wait_order(self, order_id: int, done: Callable[[rec.OrderRecord], bool], timeout: float) -> rec.OrderRecord | None:
        """Wait (without polling) until `done(order)` is True for that order, up to `timeout` seconds. The last known record on timeout."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()

        def hear(order: rec.OrderRecord) -> None:
            if order.order_id == order_id and done(order) and not future.done():
                future.set_result(order)

        remove = self.add_order_listener(hear)
        try:
            current = self.order(order_id)
            if current is not None and done(current):
                return current
            try:
                return await asyncio.wait_for(future, timeout)
            except (TimeoutError, asyncio.TimeoutError):
                return self.order(order_id)
        finally:
            remove()


# ------------------------------------------------------------------------------------------------------------- the only one

_lock = threading.Lock()
_session: IbkrSession | None = None


def get_session() -> IbkrSession:
    """The one session of this installation, shared by data, orders and the P&L reader. Built from `providers.json` on first use."""
    global _session
    with _lock:
        if _session is None:
            spec = get_catalog().get(KIND)
            _session = IbkrSession(SessionConfig.from_spec(spec) if spec is not None else SessionConfig())
        return _session


def set_session(session: IbkrSession | None) -> None:
    """Tests only: swap the one session."""
    global _session
    with _lock:
        _session = session
