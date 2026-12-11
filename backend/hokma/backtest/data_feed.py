"""Bars for a backtest, through `hokma.data` (SPEC-020: B-16, N-39).

The only source of bars is `hokma.data.bars`: it applies the quality controls of `hokma.data.quality` (rows with a missing, not finite or
inconsistent OHLC are excluded and counted) and the retries of the providers live in `hokma.data.providers`; this module repeats
neither. A simulation must not run on repaired history, so what the data module excluded is turned into a failed load that says why
and on which date. Minutes with no trade stay missing; nothing is filled.

The strategy has no timeframe: any time interval of the chart (`7m`, `2h`, `1d`, `1w`) is a valid bar. The five lengths the data module serves (1m, 5m, 15m, 1h, 1D) are asked
as they are; any other is built like the charts do (`hokma.data.timeframe`) from the best base that divides it, with the session grid of the
instrument. How far back the data goes depends on the provider: when it does not reach, the run says so with the base used, the provider and the bars it got; it never
refuses to build the timeframe.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pandas as pd

from hokma.backtest.catalog import Catalog
from hokma.data import ohlcv
from hokma.data.sentinels import DataResult
from hokma.i18n import t
from hokma.data.timeframe import SERVED, IntervalError, TimeInterval, bases_for, fold, parse_bar, session_of
from hokma.quant import limits
from hokma.quant.errors import BadInput

MIN_BUILT_BARS = 2                              # a built timeframe with fewer bars than this is "not enough data"


class DataFeedError(ValueError):
    """The bars cannot be used. `code` is stable: unsupported_bar, insufficient_data, no_data, data_unavailable, stale_data, invalid_ohlc,
    negative_volume. `at` is the date of the first bad bar when there is one."""

    def __init__(self, code: str, detail: str, at: str | None = None) -> None:
        self.code, self.at, self.detail = code, at, detail
        super().__init__(f"{code}{' at ' + at if at else ''}: {detail}")


@dataclass(frozen=True)
class LoadedBars:
    symbol: str
    bar: str
    frame: pd.DataFrame
    data_hash: str
    source: str
    warnings: tuple[str, ...]
    from_catalog: bool = False


def data_hash(frame: pd.DataFrame) -> str:
    """The fingerprint of the bars of a run: the same rows give the same hash on any machine (shortest round-trip text of each value)."""
    digest = hashlib.sha256()
    for first in range(0, max(len(frame), 1), 200_000):                  # the same text as `frame.to_csv()`, in pieces: ten years of minutes are not one string of 300 MB
        digest.update(frame.iloc[first:first + 200_000].to_csv(header=first == 0).encode("utf-8"))
    return digest.hexdigest()


def market_symbol(symbol: str) -> str:
    """The symbol the market source understands: a share or an ETF canonical id (`EQ:AAPL`, `ETF:SPY`) and a crypto pair (`CRY:BTC-USD`) are asked as their ticker, and an exact future
    (`FUT:NQ:2026-12`) as the key of the broker for that contract (`/NQZ26`, `hokma.contracts.symbols`). Any other id goes as it is
    (the market source answers unknown_symbol and the run says so)."""
    kind, _, rest = symbol.partition(":")
    if kind == "FUT" and rest:
        from hokma.contracts import symbols as contract_symbols

        try:
            return contract_symbols.to_provider(symbol, "schwab")
        except Exception:                                   # noqa: BLE001 - an id that cannot be written for the provider goes as it is
            return symbol
    return rest if kind in ("EQ", "ETF", "CRY") and rest and ":" not in rest else symbol


def _nt8_fetch(symbol: str, interval: str, *, start: datetime, end: datetime, as_of: datetime) -> DataResult:
    """The bars of a contract from the NinjaTrader 8 data that Hokma saved (`hokma.data.nt8_history`)."""
    from dataclasses import replace

    from hokma.data.providers import BarService
    from hokma.data import nt8_history

    service = BarService({nt8_history.NT8_SOURCE: lambda sym, itv: nt8_history.fetcher(sym, itv, start=start, end=end)})
    result = ohlcv.bars(f"{nt8_history.NT8_SOURCE}|{symbol}", interval, start=start, end=end, as_of=as_of, service=service)
    name = result.meta.get("market_source") if result.ok else None
    return replace(result, source=str(name)) if name else result


def _default_fetch(symbol: str, interval: str, *, start: datetime, end: datetime, as_of: datetime) -> DataResult:
    """The chain of the chart, except for an exact future: the minute bars of NinjaTrader 8 that Hokma saved are the data the owner trades with, so they are read first
    and the chain of providers only answers when that store has no bars of the contract."""
    import hokma.data as hokma_data
    from hokma.data import nt8_history

    if symbol.startswith("FUT:") and nt8_history.has_data():
        saved = _nt8_fetch(symbol, interval, start=start, end=end, as_of=as_of)
        if saved.ok:
            return saved
    return hokma_data.bars(market_symbol(symbol), interval, start=start, end=end, as_of=as_of)


def source_fetch(source_id: str) -> Callable[..., DataResult]:
    """The fetch of a run that was told its source (the list "Fuente de datos" of the panel): the bars come from that one source of `hokma.market` and from no other. A source
    that does not have the asset or the length answers no data, and the run says which source and why; nothing falls to another source (task 3447). `nt8` is the
    NinjaTrader 8 data that Hokma saved: it serves exact futures contracts only (`FUT:NQ:2026-12`)."""
    def fetch(symbol: str, interval: str, *, start: datetime, end: datetime, as_of: datetime) -> DataResult:
        from dataclasses import replace

        from hokma.data.providers import BarService
        from hokma.data import nt8_history

        if source_id == nt8_history.NT8_SOURCE:
            return _nt8_fetch(symbol, interval, start=start, end=end, as_of=as_of)
        service = BarService({source_id: ohlcv.market_fetcher_for(source_id)})
        result = ohlcv.bars(f"{source_id}|{market_symbol(symbol)}", interval, start=start, end=end, as_of=as_of, service=service)
        name = result.meta.get("market_source") if result.ok else None
        return replace(result, source=str(name)) if name else result
    return fetch


def _checked(symbol: str, interval: str, *, start: datetime, end: datetime, as_of: datetime, fetch: Callable[..., DataResult] | None) -> tuple[pd.DataFrame, DataResult]:
    """The bars of one length the data module serves, with the controls of the feed. Raises `DataFeedError` as `load` documents."""
    try:
        result = (fetch or _default_fetch)(symbol, interval, start=start, end=end, as_of=as_of)
    except BadInput as error:
        raise DataFeedError("unsupported_bar", str(error)) from error
    quality = result.meta.get("quality") or {}
    if quality.get("excluded_rows"):
        raise DataFeedError("invalid_ohlc", f"{quality['excluded_rows']} bars with a bad {', '.join(quality.get('latest_excluded_fields') or ())} "
                            f"were excluded by the data module", quality.get("latest_excluded_record_at"))
    if not result.ok:
        raise DataFeedError(result.status.lower(), f"{result.reason} (asked {symbol} as {market_symbol(symbol)}, {interval} bars, source {result.source})")
    frame = result.value
    negative = frame.index[frame["volume"] < 0]
    if len(negative):
        raise DataFeedError("negative_volume", f"{len(negative)} bars with a negative volume", negative[0].isoformat())
    return frame, result


def _interval(bar: str) -> TimeInterval:
    try:
        return parse_bar(bar)
    except IntervalError:
        raise DataFeedError("unsupported_bar", f"{bar!r} is not a time interval: use one such as 2m, 7m, 1h, 4h, 1d or 1w") from None


def _insufficient(timeframe: str, base: str, provider: str, bars: int, detail: str) -> DataFeedError:
    return DataFeedError("insufficient_data", t("backtest.insufficient_data", timeframe=timeframe, base=base, provider=provider, bars=bars, detail=detail).strip())


def load(symbol: str, bar: str, *, start: datetime, end: datetime, as_of: datetime,
         fetch: Callable[..., DataResult] | None = None, catalog: Catalog | None = None) -> LoadedBars:
    """The closed bars of `symbol` between `start` and `end` as known at `as_of`, in any time interval.

    With a `catalog`, bars already loaded for the same request are read from it and `hokma.data` is not called. Raises
    `DataFeedError` when the data module says there is no data, excluded bad rows, or a row has a negative volume. A length the data module does not
    serve is built from the best base the provider has; if no base gives enough bars the error is `insufficient_data` and says which base and provider.
    """
    interval = _interval(bar)
    key = catalog.key(symbol, interval.canonical, start, end, as_of) if catalog is not None else None
    if catalog is not None and key is not None:
        cached = catalog.get(key)
        if cached is not None:
            return LoadedBars(symbol, bar, cached, data_hash(cached), "catalog", (), True)
    if interval.canonical in SERVED:
        frame, result = _checked(symbol, interval.canonical, start=start, end=end, as_of=as_of, fetch=fetch)
        warnings: tuple[str, ...] = tuple(result.warnings)
    else:
        frame, result, warnings = _derived(symbol, interval, start=start, end=end, as_of=as_of, fetch=fetch)
    if catalog is not None and key is not None:
        catalog.put(key, frame)
    # The run names the provider that really served the bars (`Charles Schwab`, `Yahoo Finance`), never the internal id of the service (`hokma_market`).
    return LoadedBars(symbol, bar, frame, data_hash(frame), str(result.meta.get("market_source") or result.source), warnings)


def _derived(symbol: str, interval: TimeInterval, *, start: datetime, end: datetime, as_of: datetime,
             fetch: Callable[..., DataResult] | None) -> tuple[pd.DataFrame, DataResult, tuple[str, ...]]:
    """A time interval the data module does not serve, folded from the first base (best first) that gives enough bars."""
    bases = bases_for(interval)
    if not bases:
        raise _insufficient(interval.canonical, "none", "none", 0, "a length in seconds needs ticks, which the bar sources do not give")
    cut = min(end, as_of)
    last: DataFeedError | None = None
    seen = ("none", "none", 0)
    for base in bases:
        try:
            frame, result = _checked(symbol, base, start=start, end=end, as_of=as_of, fetch=fetch)
        except DataFeedError as error:
            if error.code in ("invalid_ohlc", "negative_volume", "unsupported_bar"):
                raise
            last = error
            seen = (base, "none", 0)
            continue
        built = fold(frame, interval, session_of(result.meta), int(cut.timestamp()))
        provider = str(result.meta.get("market_source") or result.source)
        if len(built) >= MIN_BUILT_BARS:
            note = f"built_from_{base}:{len(frame)}_bars_to_{len(built)}_{interval.canonical}"
            return built, result, (*result.warnings, note)
        seen = (base, provider, len(built))
    detail = f"{last.code}: {last.detail}" if last is not None else ""
    raise _insufficient(interval.canonical, seen[0], seen[1], seen[2], detail)


NT8_BASES = ("1m", "5m", "15m", "1h", "1D")


def load_nt8_continuous(root: str, bar: str, *, start: datetime, end: datetime, as_of: datetime) -> LoadedBars:
    """The continuous future of `root` from the NinjaTrader 8 minute bars that Hokma saved, joined by the rollovers of the AddOn and back adjusted by difference (task 3435, 1.8.6).
    The range asked is brought inside what the store holds and the log of the panel says so; the freshness rule of the chain of providers does not apply (a contract that ended
    last year is not stale, it is a contract). Raises `DataFeedError` when the store has no bars of the root."""
    from hokma.backtest import runlog
    from hokma.data import nt8_history, ohlcv
    from hokma.data import timeframe as tf
    from hokma.data.providers import NoDataError

    interval = _interval(bar)
    cut = min(end, as_of)
    runlog.add(f"Fuente: {nt8_history.NT8_NAME}. Instrumento: {root} continuo. Intervalo {interval.canonical}. Rango pedido: {start.date()} a {cut.date()}.",
               f"Source: {nt8_history.NT8_NAME}. Instrument: {root} continuous. Interval {interval.canonical}. Range asked: {start.date()} to {cut.date()}.")
    try:
        joined = nt8_history.join(root, start, cut)
    except NoDataError as error:
        runlog.add(f"La fuente NinjaTrader 8 no tiene barras de {root}.", f"The NinjaTrader 8 source has no bars of {root}.", level="error")
        raise DataFeedError("no_data", f"{root} (cont.): {error.detail or 'no bars'}") from error
    for es, en in joined.notes:
        runlog.add(es, en, level="warn" if "ajust" in es.lower() and "rango" in es.lower() else "info")
    minutes = joined.frame
    runlog.add(f"Rango efectivo: {joined.used[0]} a {joined.used[1]}. Barras de 1 minuto cosidas: {len(minutes):,}.".replace(",", "."),
               f"Effective range: {joined.used[0]} to {joined.used[1]}. 1 minute bars joined: {len(minutes):,}.")
    session = {"kind": "future", "timezone": "America/New_York", "utc_offset_seconds": -18000, "clock_aligned": False}
    if interval.canonical in NT8_BASES:
        frame = nt8_history.fold(minutes, interval.canonical)
        note = None
    else:
        frame, note = pd.DataFrame(), None
        for base in bases_for(interval):
            if base not in NT8_BASES:
                continue
            built = tf.fold(nt8_history.fold(minutes, base), interval, session, int(cut.timestamp()))
            if len(built) >= MIN_BUILT_BARS:
                frame, note = built, f"built_from_{base}:{len(built)}_{interval.canonical}"
                break
    span = {"1D": pd.Timedelta(days=1)}.get(interval.canonical, pd.Timedelta(seconds=nt8_history.SECONDS.get(interval.canonical, 60)))
    if interval.canonical in nt8_history.SECONDS or interval.canonical == "1D":
        closes = frame.index.normalize() + pd.Timedelta(days=1) if interval.canonical == "1D" else frame.index + span
        frame = frame[closes <= pd.Timestamp(cut)]
    if len(frame) < MIN_BUILT_BARS:
        runlog.add(f"Con el rango {joined.used[0]} a {joined.used[1]} solo hay {len(frame)} barras de {interval.canonical}: se necesitan al menos {MIN_BUILT_BARS}. Amplía el rango.",
                   f"The range {joined.used[0]} to {joined.used[1]} gives only {len(frame)} bars of {interval.canonical}: at least {MIN_BUILT_BARS} are needed. Widen the range.", level="error")
        raise _insufficient(interval.canonical, "1m", nt8_history.NT8_NAME, len(frame), f"range {joined.used[0]} to {joined.used[1]}")
    runlog.add(f"Barras de {interval.canonical} para la corrida: {len(frame):,}.".replace(",", "."), f"Bars of {interval.canonical} for the run: {len(frame):,}.")
    warnings = ["continuous_adjusted:difference", f"nt8_continuous:{len(joined.segments)}_contracts",
                "nt8_rollovers:" + ("table_of_the_addon" if nt8_history.rollover_table(root) else "rule_of_ninjatrader")]
    if joined.asked != joined.used:
        warnings.append(f"range_adjusted:{joined.asked[0]}..{joined.asked[1]}_to_{joined.used[0]}..{joined.used[1]}")
    if note:
        warnings.append(note)
    return LoadedBars(f"CONT:{root}", bar, frame, data_hash(frame), nt8_history.NT8_NAME, tuple(warnings))
