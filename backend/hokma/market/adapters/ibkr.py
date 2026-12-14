"""Interactive Brokers prices, candles and options by STREAMING over the one IBKR session (`hokma.broker.ibkr.session`).

* Nothing is polled. A `Quote` is the whole last state of the instrument as IBKR sent it (the session keeps the last value of every field).
  The only periodic request of the whole connection is the heartbeat of the session. A `Tick` is never made from a quote: this source says
  `ticks = False` and the hub refuses the seconds and range charts with it.
* The candle in progress is a kept-up-to-date series of 1 minute bars. Each update is the bar of its minute; the minute is marked final when a bar
  of a later minute arrives (the rule of the other broker source), so a bar closed late and a bar closed at once both give the right candles.
* `market data type` 3 or 4 (delayed) makes the source `delayed` ("delayed" state, `Quote.delayed`): it is never shown as live.
* Options: one stream line per contract. Bid, ask, last, volume, open interest, implied volatility, greeks and the theoretical price are the ones IBKR
  computes and sends; Hokma computes none of them. `OptionQuote.iv` is put in the unit the options module reads (`analytics.VOLATILITY_UNIT`),
  because IBKR sends a fraction and the hub reads one unit for every source.
* Futures: the symbol is `/ROOT` (the front contract), `/ROOTZ6` or `/ROOTZ26` (an exact month) or `conid:N` (an exact contract). A root is resolved with
  `reqContractDetails` to the nearest contract that has not expired; when the front contract changes a `Rollover` is emitted. The change is
  looked for when the session is live again after a drop and once, at the end of the last trading day of the front contract: no timer repeats.
* Everything that ends the session (Gateway closed, wrong account, competing session) comes from the session as a status; a refusal of one symbol
  (no market data permission, unknown, line limit) is a `SymbolError` or `LimitReached` for that symbol only and it is not asked again.
* Nothing secret is kept or logged here: no account, no user. Only symbols, codes and counts.
"""
import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from functools import partial

from hokma.broker.ibkr import records as rec
from hokma.broker.ibkr import session as ibkr_session
from hokma.market.errors import UNKNOWN_SYMBOL
from hokma.market.hours import ProviderHours, Segment
from hokma.market.providers import ProviderSpec
from hokma.market.stream import (QUEUE_LIMIT, BarUpdate, LimitReached, LiveSource, OptionQuote, Quote, Rollover, SourceCapabilities,
                                 SourceStatus, SymbolError)
from hokma.market.symbols import MONTH_CODES
from hokma.market.tz import NEW_YORK

log = logging.getLogger("hokma.market.ibkr")

UNKNOWN_SYMBOL_CODE = "market." + UNKNOWN_SYMBOL
NOT_ENTITLED_CODE = "market.not_entitled"
DELAYED_TYPES = (3, 4)                                   # market data types: 3 delayed, 4 delayed frozen (1 live, 2 frozen)

# The exchange IBKR needs to find a futures root. A root that is not here is asked with no exchange and IBKR answers every listing (unverified, see PROTOCOL.md).
FUTURE_EXCHANGES = {"ES": "CME", "NQ": "CME", "MES": "CME", "MNQ": "CME", "RTY": "CME", "M2K": "CME", "YM": "CBOT", "MYM": "CBOT",
                    "CL": "NYMEX", "MCL": "NYMEX", "NG": "NYMEX", "GC": "COMEX", "MGC": "COMEX", "SI": "COMEX"}
INDEX_FUTURE_ROOTS = frozenset({"NQ", "MNQ", "MES", "M2K", "MYM"})      # roots that are no share of any exchange: asked as a share they only give Error 200
_EXACT_FUTURE = re.compile(rf"([A-Z0-9]{{1,4}}?)([{MONTH_CODES}])(\d{{1,2}})")
_CONID = re.compile(r"conid:(\d{1,12})")
_OPTION_BODY = re.compile(r"(\d{2})(\d{2})(\d{2})([CP])(\d{8})")
_SPAN = re.compile(r"(\d{8}):(\d{4})-(\d{8}):(\d{4})")
_NEW_YORK_NAMES = frozenset({"America/New_York", "US/Eastern", "EST", "EST5EDT", "EDT"})


# ---------------------------------------------------------------------------------------------------------------- mode


def _saved_mode() -> str | None:
    """The mode the owner saved for IBKR (paper or live), so a session started by the feed uses it and not the default. None when it cannot be read."""
    try:
        from hokma.connections import runtime

        return runtime.get_service().ibkr_mode()
    except Exception as exc:                              # noqa: BLE001  (no service yet: the session keeps the mode it has)
        log.warning("the saved IBKR mode could not be read: %s", type(exc).__name__)
        return None


# ---------------------------------------------------------------------------------------------------------------- symbols


def equity_spec(symbol: str) -> rec.ContractSpec:
    """A share: IBKR writes a class share with a space (`BRK B`); the chart writes it with a dot or a dash."""
    return rec.ContractSpec(rec.EQUITY, re.sub(r"[.\-/]", " ", symbol.strip().upper()))


def normalize_option(symbol: str) -> str:
    """The key of an option as the hub follows it: `RRRRRRYYMMDDsWWWWWddd`, the root padded with spaces to 6. Both sides compare through this form."""
    text = (symbol or "").upper()
    return text[:-15].strip().ljust(6) + text[-15:] if len(text) >= 15 else text


def option_spec(key: str) -> rec.ContractSpec | None:
    """The contract of an option key (OCC form), or None when the key is not one."""
    text = normalize_option(key)
    found = _OPTION_BODY.fullmatch(text[-15:]) if len(text) >= 16 else None
    root = text[:-15].strip()
    if found is None or not root:
        return None
    year, month, day, right, strike = found.groups()
    return rec.ContractSpec(rec.OPTION, root, expiry=f"20{year}{month}{day}", strike=int(strike) / 1000.0, right=right, multiplier="100")


@dataclass(frozen=True)
class FutureTarget:
    """What a futures symbol asks for: `spec` is what is sent to `reqContractDetails`; `exact` is False for a root (the front contract is looked for)."""
    root: str
    spec: rec.ContractSpec
    exact: bool


def _year_of(digits: str, today: date, month: int | None = None) -> int:
    """A two digit year is that year. A one digit year is the nearest year that ends in it and is not over: the year of `today` only while `month` has not passed
    (bug 1326: `H6` in December 2026 is not March 2026, a contract that ended; it is the next one that ends in 6)."""
    if len(digits) == 2:
        return 2000 + int(digits)
    year = next(y for y in range(today.year, today.year + 11) if y % 10 == int(digits))
    return year + 10 if year == today.year and month is not None and month < today.month else year


def future_target(symbol: str, today: date) -> FutureTarget | None:
    """`/NQ` (front), `/NQZ6` or `/NQZ26` (that month), `conid:700002` (that contract). None when it is none of them."""
    text = symbol.strip().upper() if symbol.lower().startswith("conid:") is False else symbol.strip().lower()
    found = _CONID.fullmatch(text)
    if found:
        return FutureTarget("", rec.ContractSpec(rec.FUTURE, "", con_id=int(found.group(1))), True)
    if not text.startswith("/"):
        return None
    body = text[1:]
    exact = _EXACT_FUTURE.fullmatch(body)
    if exact:
        root, code, digits = exact.groups()
        month = MONTH_CODES.index(code) + 1
        return FutureTarget(root, rec.ContractSpec(rec.FUTURE, root, exchange=FUTURE_EXCHANGES.get(root),
                                                   expiry=f"{_year_of(digits, today, month)}{month:02d}"), True)
    if re.fullmatch(r"[A-Z0-9]{1,6}", body):
        return FutureTarget(body, rec.ContractSpec(rec.FUTURE, body, exchange=FUTURE_EXCHANGES.get(body)), False)
    return None


def is_expired(target: FutureTarget, today: date) -> bool:
    """True for an exact contract whose last trading day (third Friday for the quarterly roots of the index futures, as the table of roots says) is before `today`.
    IBKR does not list an ended contract (Error 200), so it is never asked. A root, a conId or a rule that cannot be worked out is not expired."""
    month = target.spec.expiry
    if not target.exact or target.spec.con_id or not month or len(month) < 6 or not month[:6].isdigit():
        return False
    try:
        from hokma.contracts import expiry as contract_expiry

        return contract_expiry.rules(target.root).expiry(int(month[:4]), int(month[4:6])).day < today
    except Exception:                                                  # noqa: BLE001  (an unknown root: IBKR is asked and says)
        return False


def _day_of(text: str | None) -> date | None:
    try:
        return datetime.strptime((text or "")[:8], "%Y%m%d").date() if text and len(text) >= 8 else None
    except ValueError:
        return None


def _last_day(info: rec.ContractInfo) -> date | None:
    """The last trading day of a contract as IBKR says it (`realExpirationDate`); a contract that has no day says its month, and the month's last day stands."""
    day = _day_of(info.last_trade_date) or _day_of(info.spec.expiry if info.spec.expiry and len(info.spec.expiry) >= 8 else None)
    if day is not None:
        return day
    month = info.contract_month or info.spec.expiry
    if month and len(month) >= 6 and month[:6].isdigit():
        first = date(int(month[:4]), int(month[4:6]), 1)
        return (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return None


def front_of(infos: list[rec.ContractInfo], today: date) -> rec.ContractInfo | None:
    """The nearest contract that has not expired (the one that trades first), or None. Ties keep the order IBKR gave."""
    live = [(day, index, info) for index, info in enumerate(infos) if (day := _last_day(info)) is not None and day >= today]
    return min(live, key=lambda item: (item[0], item[1]))[2] if live else None


def contract_name(root: str, info: rec.ContractInfo) -> str:
    """The name a `Rollover` gives to a contract: `/NQZ26` (root, month code, two digit year), the form the chart already knows."""
    month = (info.contract_month or info.spec.expiry or "")[:6]
    if len(month) == 6 and month.isdigit() and 1 <= int(month[4:6]) <= 12:
        return f"/{root or info.spec.symbol}{MONTH_CODES[int(month[4:6]) - 1]}{month[2:4]}"
    return f"/{root or info.spec.symbol}"


# ---------------------------------------------------------------------------------------------------------------- records to events


def quote_of(symbol: str, tick: rec.MarketTick, delayed: bool) -> Quote:
    """A `Quote` from the whole state of a stream. `mark` is IBKR's when it sends one; without it the mean of bid and ask, marked as calculated."""
    bid, ask, mark = tick.bid, tick.ask, tick.mark
    calculated = False
    if mark is None and bid is not None and ask is not None:
        mark, calculated = round((bid + ask) / 2, 6), True
    return Quote(symbol, tick.ts_ms, bid=bid, ask=ask, last=tick.last, mark=mark, bid_size=tick.bid_size, ask_size=tick.ask_size,
                 last_size=tick.last_size, volume=tick.volume, open=tick.open, high=tick.high, low=tick.low, prev_close=tick.close,
                 delayed=delayed, mark_calculated=calculated)


def _iv_in_unit(value: float | None) -> float | None:
    """IBKR sends the implied volatility as a fraction. The options module reads `OptionQuote.iv` in the unit of `analytics.VOLATILITY_UNIT`."""
    if value is None:
        return None
    from hokma.schwab import analytics

    return round(value * 100.0, 6) if analytics.VOLATILITY_UNIT == "percent" else value


def option_quote_of(key: str, tick: rec.MarketTick, delayed: bool) -> OptionQuote:
    volume = tick.volume if tick.volume is not None else tick.option_volume
    return OptionQuote(key, tick.ts_ms, bid=tick.bid, ask=tick.ask, last=tick.last, mark=tick.mark, bid_size=tick.bid_size,
                       ask_size=tick.ask_size, volume=volume, open_interest=tick.open_interest, iv=_iv_in_unit(tick.iv), delta=tick.delta,
                       gamma=tick.gamma, theta=tick.theta, vega=tick.vega, theoretical=tick.theoretical,
                       underlying_price=tick.underlying_price, delayed=delayed)


def _says_something(tick: rec.MarketTick) -> bool:
    return any(v is not None for v in (tick.bid, tick.ask, tick.last, tick.mark, tick.close, tick.open, tick.volume, tick.iv, tick.delta))


def bar_of(key: str, bar: rec.BarRecord) -> BarUpdate | None:
    if None in (bar.open, bar.high, bar.low, bar.close) or not bar.start_ms:
        return None
    return BarUpdate(key, bar.start_ms, bar.open, bar.high, bar.low, bar.close, bar.volume or 0.0)


# ---------------------------------------------------------------------------------------------------------------- hours


def _zone_of(name: str | None) -> tzinfo | None:
    if not name:
        return None
    if name in _NEW_YORK_NAMES:
        return NEW_YORK
    if name in ("UTC", "GMT"):
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:                                     # noqa: BLE001  (an unknown zone is "no hours", never a guess)
        return None


def _spans(text: str | None, zone: tzinfo) -> list[tuple[int, int]]:
    """`20261210:0930-20261210:1600;20261211:CLOSED` as (start, end) epoch seconds in the contract's zone. A closed day has no span."""
    out: list[tuple[int, int]] = []
    for part in (text or "").split(";"):
        found = _SPAN.fullmatch(part.strip())
        if not found:
            continue
        d1, t1, d2, t2 = found.groups()
        try:
            start = datetime.strptime(d1 + t1, "%Y%m%d%H%M").replace(tzinfo=zone).timestamp()
            end = datetime.strptime(d2 + t2, "%Y%m%d%H%M").replace(tzinfo=zone).timestamp()
        except ValueError:
            continue
        if end > start:
            out.append((int(start), int(end)))
    return sorted(out)


def hours_of(info: rec.ContractInfo, market: str, today: date) -> ProviderHours | None:
    """The hours IBKR gives for a contract: `tradingHours` is the whole session, `liquidHours` its regular part. The pieces are named like the other
    broker's (preMarket, regularMarket, postMarket). No zone or no hours: None ("unknown"), never a schedule of ours."""
    zone = _zone_of(info.time_zone)
    if zone is None:
        return None
    trading, liquid = _spans(info.trading_hours, zone), _spans(info.liquid_hours, zone)
    segments: list[Segment] = []
    for start, end in trading or liquid:
        inside = [(max(start, a), min(end, b)) for a, b in liquid if a < end and b > start] if trading else [(start, end)]
        if not inside:
            segments.append(Segment("regularMarket", start, end))
            continue
        cursor = start
        for a, b in inside:
            if a > cursor:
                segments.append(Segment("preMarket" if cursor == start else "regularMarket", cursor, a))
            segments.append(Segment("regularMarket", a, b))
            cursor = b
        if cursor < end:
            segments.append(Segment("postMarket", cursor, end))
    if not segments:
        return None
    return ProviderHours(market, None, today.isoformat(), None, tuple(sorted(segments, key=lambda s: s.start)))


# ---------------------------------------------------------------------------------------------------------------- the source


@dataclass
class _Front:
    root: str
    info: rec.ContractInfo
    name: str
    exact: bool
    timer: asyncio.TimerHandle | None = None


class IbkrSource(LiveSource):
    provider_id = "ibkr"
    data_state = "live"

    def __init__(self, spec: ProviderSpec, session: "ibkr_session.IbkrSession | None" = None, *, today: Callable[[], date] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        super().__init__()
        self.spec = spec
        self.name = spec.name
        self.capabilities = SourceCapabilities(True, spec.max_symbols, spec.asset_classes, 0, ticks=False, clock_aligned=True,
                                               provider_days=True, live_options=True)
        self._session = session
        self._clock = clock
        self._today_fn = today or (lambda: datetime.fromtimestamp(clock(), NEW_YORK).date())
        self._options: set[str] = set()
        self._last_bar: dict[str, BarUpdate] = {}                       # symbol -> the minute in progress
        self._front: dict[str, _Front] = {}                             # futures symbol -> the contract behind it now
        self._tasks: set[asyncio.Task] = set()
        self._future_lock: asyncio.Lock | None = None
        self._unlisten: Callable[[], None] | None = None
        self._seen_live = False

    # ---- contract (the session has its own reconnection: the run loop of `LiveSource` is not used) ----

    def _live_session(self) -> "ibkr_session.IbkrSession":
        if self._session is None:
            self._session = ibkr_session.get_session()
        return self._session

    async def connect(self) -> None:
        self._queue = self._queue or asyncio.Queue(QUEUE_LIMIT)
        self._future_lock = self._future_lock or asyncio.Lock()
        self._closing = False
        session = self._live_session()
        if self._unlisten is None:
            self._unlisten = session.add_status_listener(self._on_status)
        await session.start(_saved_mode())

    async def subscribe(self, symbols: list[str]) -> None:
        over: list[str] = []
        for symbol in symbols:
            if symbol in self._symbols:
                continue
            if self._lines_used() >= self.capabilities.max_symbols:
                over.append(symbol)                                     # the limit of lines: it does not enter and is not asked again
                continue
            self._symbols.add(symbol)
            if symbol.startswith("/") or symbol.lower().startswith("conid:"):
                self._spawn(self._open_future(symbol))
            elif symbol.upper() in INDEX_FUTURE_ROOTS:                   # bug 1326: NQ is a future, never a share
                self._symbols.discard(symbol)
                self._symbols.add("/" + symbol.upper())
                self._spawn(self._open_future("/" + symbol.upper()))
            else:
                self._open_equity(symbol)
        if over:
            self.emit(LimitReached("equity", tuple(over)))

    async def unsubscribe(self, symbols: list[str]) -> None:
        session = self._live_session()
        for symbol in symbols:
            if symbol not in self._symbols:
                continue
            self._symbols.discard(symbol)
            session.unsubscribe_market(symbol)
            session.unsubscribe_bars(symbol)
            self._last_bar.pop(symbol, None)
            front = self._front.pop(symbol, None)
            if front is not None and front.timer is not None:
                front.timer.cancel()

    async def subscribe_options(self, keys: list[str]) -> None:
        """Option contracts to follow (keys as the chain gives them: they are put in the OCC form of the hub)."""
        session = self._live_session()
        over: list[str] = []
        for raw in keys:
            key = normalize_option(raw)
            if key in self._options:
                continue
            spec = option_spec(key)
            if spec is None:
                self.emit(SymbolError(key, UNKNOWN_SYMBOL_CODE))
                continue
            if self._lines_used() >= self.capabilities.max_symbols:
                over.append(key)
                continue
            self._options.add(key)
            session.subscribe_market(key, spec, partial(self._on_option_tick, key), partial(self._on_issue, key, True))
        if over:
            self.emit(LimitReached("options", tuple(over)))

    async def unsubscribe_options(self, keys: list[str]) -> None:
        session = self._live_session()
        for raw in keys:
            key = normalize_option(raw)
            if key in self._options:
                self._options.discard(key)
                session.unsubscribe_market(key)

    async def close(self) -> None:
        self._closing = True
        session = self._session
        if self._unlisten is not None:
            self._unlisten()
            self._unlisten = None
        for task in list(self._tasks):
            task.cancel()
        if session is not None:
            for symbol in list(self._symbols):
                session.unsubscribe_market(symbol)
                session.unsubscribe_bars(symbol)
            for key in list(self._options):
                session.unsubscribe_market(key)
        for front in self._front.values():
            if front.timer is not None:
                front.timer.cancel()
        self._symbols.clear()
        self._options.clear()
        self._front.clear()
        self._last_bar.clear()
        if self._queue is not None and not self._queue.full():
            from hokma.market.stream import _STOP

            self._queue.put_nowait(_STOP)

    def _lines_used(self) -> int:
        return len(self._symbols) + len(self._options)

    def _spawn(self, work: Awaitable) -> None:
        async def guarded() -> None:
            try:
                await work
            except asyncio.CancelledError:
                raise
            except Exception:                                           # noqa: BLE001  (the text of the error is never shown)
                log.warning("ibkr source task failed")

        task = asyncio.ensure_future(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ---- hours ----

    async def market_hours(self, asset_class: str, days: tuple[str, ...] = ()) -> ProviderHours | None:
        """The hours of the market of this asset class as IBKR says them (`tradingHours` and `liquidHours` of `reqContractDetails`), or None when it cannot say.
        Shares and options use the test symbol of the provider; futures use the front contract of a symbol that is followed, else ES. IBKR's text
        already carries the coming days, so `days` adds nothing."""
        market = {"equity": "equity", "option": "option", "future": "future"}.get(asset_class)
        if market is None:
            return None
        today = self._today_fn()
        if market == "future":
            front = next(iter(self._front.values()), None)
            root = front.root if front is not None and front.root else "ES"
            spec = rec.ContractSpec(rec.FUTURE, root, exchange=FUTURE_EXCHANGES.get(root))
        else:
            spec = equity_spec(self.spec.test_symbol)
        try:
            infos = await self._live_session().contract_details(spec)
        except Exception:                                               # noqa: BLE001  (no hours is "unknown", never a guess)
            return None
        info = (front_of(infos, today) if market == "future" else (infos[0] if infos else None))
        return hours_of(info, asset_class, today) if info is not None else None

    # ---- what the session reports ----

    def _on_status(self, status: SourceStatus) -> None:
        if status.state == "live":
            self.emit(SourceStatus(self.data_state, "connected"))
            if self._front or any(s.startswith(("/", "conid:")) for s in self._symbols):
                self._spawn(self._refresh_futures())                    # after a drop the front contract may have changed
            self._seen_live = True
        elif status.state == "reconnecting":
            self.emit(SourceStatus("reconnecting", status.code, status.detail))
        elif status.state == "down" and status.code != "not_started":
            self.emit(SourceStatus("down", status.code, status.detail))

    def _data_state_of(self, delayed: bool) -> None:
        state = "delayed" if delayed else "live"
        if state != self.data_state:
            self.data_state = state
            self.emit(SourceStatus(state, "data"))

    def _on_issue(self, key: str, option: bool, issue: rec.SymbolIssue) -> None:
        if issue.kind == "not_entitled":
            self.emit(SymbolError(key, NOT_ENTITLED_CODE))
        elif issue.kind == "unknown":
            self.emit(SymbolError(key, UNKNOWN_SYMBOL_CODE))
        elif issue.kind == "limit":
            (self._options if option else self._symbols).discard(key)
            self.emit(LimitReached("options" if option else "equity", (key,)))

    # ---- shares ----

    def _open_equity(self, symbol: str) -> None:
        self._open_lines(symbol, equity_spec(symbol))

    def _open_lines(self, key: str, spec: rec.ContractSpec) -> None:
        """One level 1 stream and one kept-up-to-date 1 minute series under the same key. The session applies them now or when it is live and puts
        them back after every reconnection."""
        session = self._live_session()
        session.subscribe_market(key, spec, partial(self._on_tick, key), partial(self._on_issue, key, False))
        session.subscribe_bars(key, spec, partial(self._on_bars, key), bar_size="1 min", duration="1 D", what="TRADES", use_rth=False)

    def _on_tick(self, key: str, tick: rec.MarketTick) -> None:
        if key not in self._symbols or not _says_something(tick):
            return
        delayed = tick.market_data_type in DELAYED_TYPES
        self._data_state_of(delayed)
        self.emit(quote_of(key, tick, delayed))

    def _on_option_tick(self, key: str, tick: rec.MarketTick) -> None:
        if key not in self._options or not _says_something(tick):
            return
        delayed = tick.market_data_type in DELAYED_TYPES
        self._data_state_of(delayed)
        self.emit(option_quote_of(key, tick, delayed))

    def _on_bars(self, key: str, update: rec.BarsUpdate) -> None:
        if key not in self._symbols:
            return
        bars = update.bars[-1:] if update.initial else update.bars       # the first answer is the day's series: only its last bar is the candle in progress
        for bar in bars:
            made = bar_of(key, bar)
            if made is not None:
                self._emit_bar(key, made)

    def _emit_bar(self, key: str, bar: BarUpdate) -> None:
        """A candle of one minute: each message updates its minute, and the minute is final when one of a later minute arrives."""
        before = self._last_bar.get(key)
        if before is not None and bar.start_ms > before.start_ms:
            self.emit(BarUpdate(key, before.start_ms, before.o, before.h, before.l, before.c, before.v, final=True))
        if before is None or bar.start_ms >= before.start_ms:
            self._last_bar[key] = bar
        self.emit(bar)

    # ---- futures ----

    async def _refresh_futures(self) -> None:
        for key in [s for s in list(self._symbols) if s.startswith(("/", "conid:"))]:
            await self._open_future(key)

    async def _open_future(self, key: str) -> None:
        """Resolve the contract behind a futures symbol (nearest unexpired for a root) and follow it. When it is not the contract followed before, the
        old stream is replaced under the same key and a `Rollover` is emitted."""
        self._future_lock = self._future_lock or asyncio.Lock()
        async with self._future_lock:
            if key not in self._symbols or self._closing:
                return
            session = self._live_session()
            target = future_target(key, self._today_fn())
            if target is None or is_expired(target, self._today_fn()):
                self.emit(SymbolError(key, UNKNOWN_SYMBOL_CODE))          # an ended contract is not asked (bug 1326)
                return
            try:
                infos = await session.contract_details(target.spec)
            except ibkr_session.Unavailable:
                return                                                  # asked again when the session is live
            if not infos and not session.is_live:
                return
            if key not in self._symbols:
                return
            if target.exact:
                info = min(infos, key=lambda i: i.spec.expiry or "") if infos else None
                info = info if info is not None and (info.spec.con_id or target.spec.con_id) else None
            else:
                info = front_of(infos, self._today_fn())
            if info is None:
                self.emit(SymbolError(key, UNKNOWN_SYMBOL_CODE))
                return
            root = target.root or info.spec.symbol
            name = contract_name(root, info)
            before = self._front.get(key)
            same = before is not None and before.info.spec.con_id == info.spec.con_id
            if before is not None and before.timer is not None:
                before.timer.cancel()
            front = self._front[key] = _Front(root, info, name, target.exact)
            if not same:
                if before is not None:
                    self.emit(Rollover(key, before.name, name, int(self._clock() * 1000)))
                    self._last_bar.pop(key, None)
                self._open_lines(key, info.spec)
            if not target.exact:
                self._arm_rollover(key, front)

    def _arm_rollover(self, key: str, front: _Front) -> None:
        """One timer, at the end of the last trading day of the front contract: not a poll, it is armed again only by a rollover."""
        last = _last_day(front.info)
        if last is None:
            return
        end = datetime(last.year, last.month, last.day, tzinfo=NEW_YORK) + timedelta(days=1)
        delay = end.timestamp() - self._clock()
        if delay <= 0:
            return
        front.timer = asyncio.get_running_loop().call_later(delay + 1.0, self._rollover_due, key)

    def _rollover_due(self, key: str) -> None:
        front = self._front.get(key)
        if front is not None:
            front.timer = None
            self._spawn(self._open_future(key))
