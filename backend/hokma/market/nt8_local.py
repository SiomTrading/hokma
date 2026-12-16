"""NinjaTrader 8 local data as the source of a desk (SPEC-048, task 3824): the history that the AddOn saved (`hokma.data.nt8_history`) and the quotes it pushes live.

Two roads that never mix: the history (candles read from the Parquet store, the same files and the same contract resolver as the backtest) and the live feed (the quotes of
the AddOn socket, pushed to the hub as they arrive, never polled). The provider is `ninjatrader_local`; a desk uses it like any other connection (`desk_connections`), and it
exists only when the store has bars (`nt8_history.has_data`). A chart symbol is a root (`NQ=F`); the contract behind it is the one the store says is in force today
(the rollover table of the AddOn, else the rule of NinjaTrader), written the way NinjaTrader writes it (`NQ 12-26`).
"""
import asyncio
import logging
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from hokma.market.errors import UNKNOWN_SYMBOL, MarketError
from hokma.market.models import Candle
from hokma.market.stream import LiveSource, Quote, SourceCapabilities, SourceStatus, Tick

PROVIDER_ID = "ninjatrader_local"
_ROOT = re.compile(r"^([A-Z0-9]{1,4})=F$")
CHECK_SECONDS = 2.0                                  # how often a quiet feed looks at whether the AddOn is still there
SPAN_DAYS = {"1m": 7, "5m": 60, "15m": 60, "1h": 365, "1D": 3650}   # how far back each length asks of the store
log = logging.getLogger("hokma.market")

# The reasons a desk can show when there is nothing to read (US-3): the catalog text is `desks.nt8_local.<code>`.
NO_STORE = "no_store"                                # the store has no bars of any contract
NO_CONTRACT = "no_contract"                          # no contract of this root in the store
NO_BARS = "no_bars"                                  # the contract is there but the store has no bars of that length
NOT_A_FUTURE = "not_a_future"
ADDON_OFF = "addon_disconnected"                     # no AddOn connected: history reads, live does not


def root_of(symbol: str) -> str | None:
    found = _ROOT.match(symbol or "")
    return found.group(1) if found else None


def available(base: Path | None = None) -> bool:
    """Whether the source exists at all: the store holds minute bars of some contract."""
    from hokma.data import nt8_history

    return nt8_history.has_data(base)


def front_contract(root: str, today: date | None = None, base: Path | None = None):
    """The contract of `root` in force on `today` according to the store (a `ContractSpan`), or None. It is the segment that has entered and has not been replaced; with
    no segment entered yet it is the first one; the store is read as the backtest reads it, so a contract in any folder form (`NQ Dec26`, `NQZ26`) is found."""
    from hokma.data import nt8_history

    spans = nt8_history.contract_spans(root, base)
    if not spans:
        return None
    segments = nt8_history.segments_of(spans, nt8_history.rollover_table(root, base))
    day = (today or datetime.now(timezone.utc).date()).isoformat()
    current = [s for s in segments if s.start <= day]
    return (current[-1] if current else segments[0]).span


def instrument_of(symbol: str, today: date | None = None, base: Path | None = None) -> str | None:
    """The name NinjaTrader gives the contract behind a chart symbol (`NQ=F` becomes `NQ 12-26`), or None when the store has no contract of that root."""
    root = root_of(symbol)
    span = front_contract(root, today, base) if root else None
    return span.contract if span else None


def contract_key(span) -> str:
    return f"FUT:{span.contract.split(' ')[0]}:{span.year:04d}-{span.month:02d}"


def status(symbol: str, base: Path | None = None) -> dict[str, Any]:
    """What a desk shows for this symbol: `{ok, code, contract, live}`. `code` is None when the history is there and a reason (`no_store`, `no_contract`, `not_a_future`) when
    it is not; `live` says whether an AddOn is connected now. Never raises: a desk with nothing to read says why, it does not hang."""
    out: dict[str, Any] = {"ok": False, "code": None, "contract": None, "live": live_ready()}
    root = root_of(symbol)
    if root is None:
        out["code"] = NOT_A_FUTURE
    elif not available(base):
        out["code"] = NO_STORE
    else:
        span = front_contract(root, None, base)
        if span is None:
            out["code"] = NO_CONTRACT
        else:
            out.update(ok=True, contract=span.contract, first=span.first, last=span.last)
    out["reason"] = None if out["ok"] else _text(out["code"])
    return out


def _text(code: str) -> str:
    from hokma.i18n import t

    return {NO_STORE: lambda: t("desks.nt8_local.no_store"), NO_CONTRACT: lambda: t("desks.nt8_local.no_contract"), NO_BARS: lambda: t("desks.nt8_local.no_bars"),
            NOT_A_FUTURE: lambda: t("desks.nt8_local.not_a_future"), ADDON_OFF: lambda: t("desks.nt8_local.addon_disconnected")}[code]()


def candles(symbol: str, base_tf: str, now: int, store: Path | None = None) -> list[Candle]:
    """The candles of the contract in force behind `symbol`, read from the store with the resolver of the backtest. A symbol with no contract, or a contract with no bars of
    that length, raises `MarketError(unknown_symbol)`: the chain skips the provider and the desk can read the reason in `status`."""
    from hokma.data import nt8_history
    from hokma.data.providers import NoDataError

    root = root_of(symbol)
    span = front_contract(root, None, store) if root else None
    if span is None:
        raise MarketError(UNKNOWN_SYMBOL, 404)
    end = datetime.fromtimestamp(now, timezone.utc)
    start = datetime.fromtimestamp(now - SPAN_DAYS.get(base_tf, 7) * 86400, timezone.utc)
    try:
        raw = nt8_history.fetcher(contract_key(span), base_tf, base=store, start=start, end=end)
    except NoDataError:
        raise MarketError(UNKNOWN_SYMBOL, 404) from None
    frame = raw.frame
    out = []
    for stamp, row in zip(frame.index, frame.itertuples(index=False)):
        out.append(Candle(int(stamp.timestamp()), float(row.open), float(row.high), float(row.low), float(row.close), float(row.volume)))
    return out


# ---------------------------------------------------------------------------------------------------------------------------------- live

def _bridge():
    from hokma.broker import nt8_bridge

    return nt8_bridge.get_bridge()


def live_ready() -> bool:
    """An AddOn is connected now: the live data can arrive."""
    try:
        return bool(_bridge().connected())
    except Exception:                                    # noqa: BLE001  (a bridge that cannot answer is a source that is not ready)
        return False


def _key(name: str) -> str:
    return " ".join(str(name).upper().split())


class NinjaTraderLocalSource(LiveSource):
    """The quotes of the AddOn as a live source: the bridge hands each quote over the moment it arrives (a listener, no polling) and the hub builds the bars from the ticks.
    A trade is a tick when the last price moved; every quote is a Level 1 update. The symbols here are the instruments in NinjaTrader's own form (`NQ 12-26`)."""

    provider_id = PROVIDER_ID
    data_state = "live"

    def __init__(self, spec, backoff: tuple[float, ...] | None = None, bridge=None, check_seconds: float = CHECK_SECONDS) -> None:
        super().__init__(backoff)
        self.name = spec.name
        self.capabilities = SourceCapabilities(True, spec.max_symbols, ("future",), 0, ticks=True)
        self._bridge_override = bridge
        self._check = check_seconds
        self._inbox: asyncio.Queue | None = None
        self._by_key: dict[str, str] = {}
        self._last: dict[str, tuple[float | None, float | None]] = {}

    def _the_bridge(self):
        return self._bridge_override if self._bridge_override is not None else _bridge()

    async def subscribe(self, symbols: list[str]) -> None:
        for s in symbols:
            self._by_key[_key(s)] = s
        await super().subscribe(symbols)

    async def unsubscribe(self, symbols: list[str]) -> None:
        for s in symbols:
            self._by_key.pop(_key(s), None)
            self._last.pop(s, None)
        await super().unsubscribe(symbols)

    async def _send_subscribe(self, symbols: list[str]) -> None:
        bridge = self._the_bridge()
        try:
            bridge.subscribe(list(symbols))
        except Exception:                                # noqa: BLE001  (best effort: the AddOn gets them again when it reconnects)
            log.warning("nt8 local: the subscription was not sent")

    async def _session(self) -> None:
        bridge = self._the_bridge()
        loop = asyncio.get_running_loop()
        self._inbox = asyncio.Queue(5000)

        def listener(record: dict[str, Any]) -> None:                       # runs on the socket thread: hand over and return
            try:
                loop.call_soon_threadsafe(self._offer, record)
            except RuntimeError:
                pass                                                         # the loop is closed: the source is going away

        bridge.add_quote_listener(listener)
        up = None
        try:
            while True:
                now_up = bool(bridge.connected())
                if now_up != up:
                    up = now_up
                    if up:
                        self._mark_ready("connected")
                        if self._symbols:
                            await self._send_subscribe(sorted(self._symbols))   # an AddOn that came back knows nothing of what was asked
                    else:
                        self._ready = False
                        self.emit(SourceStatus("reconnecting", ADDON_OFF))
                try:
                    record = await asyncio.wait_for(self._inbox.get(), self._check)
                except asyncio.TimeoutError:
                    continue
                self._on_quote(record)
        finally:
            bridge.remove_quote_listener(listener)

    def _offer(self, record: dict[str, Any]) -> None:
        if self._inbox is not None and not self._inbox.full():
            self._inbox.put_nowait(record)

    def _on_quote(self, record: dict[str, Any]) -> None:
        symbol = self._by_key.get(_key(record.get("instrument") or ""))
        if symbol is None:
            return
        ts = record.get("ts")
        ts_ms = int(ts) if isinstance(ts, (int, float)) and ts > 0 else int(time.time() * 1000)
        last = record.get("last")
        self.emit(Quote(symbol, ts_ms, bid=record.get("bid"), ask=record.get("ask"), last=last,
                        bid_size=record.get("bid_size"), ask_size=record.get("ask_size")))
        previous = self._last.get(symbol)
        if last is not None and (previous is None or previous[0] != last):
            self.emit(Tick(symbol, ts_ms, float(last)))
        self._last[symbol] = (last, record.get("ts"))
