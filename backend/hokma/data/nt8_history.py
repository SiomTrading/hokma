"""The bars of NinjaTrader 8 that Hokma saved (`hokma.market.nt8_store`) as a source of history for the backtest of futures.

The AddOn sends the minute bars of each contract and Hokma keeps them as Parquet, one folder per contract (`NQ_12-26`) and one folder per CME session
(`session=YYYY-MM-DD/velas_minuto.parquet`, the time of a row is the OPEN of the bar). That is the data the owner trades with, so a backtest of a future reads it first.
This module only reads: it never writes, never deletes and never talks to NinjaTrader. A length above one minute is built from the minute bars
(a bar is the first open, the highest high, the lowest low, the last close and the sum of the volume; a day is a CME session), and nothing is filled: a minute with no
trade stays missing. The one entry point of the backtest is `fetcher`, a bar source of `hokma.data.providers`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from hokma.data.providers import NoDataError, RawBars

NT8_SOURCE = "nt8"
NT8_NAME = "NinjaTrader 8 (saved data)"
_FUTURE = re.compile(r"^FUT:([A-Z0-9]{1,6}):(\d{4})-(\d{2})$")
_SESSION = re.compile(r"^session=(\d{4}-\d{2}-\d{2})$")
SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}


def store_dir() -> Path:
    from hokma.core.config import hokma_data_dir

    return hokma_data_dir() / "market"


def folder_of_contract(symbol: str) -> str | None:
    """`FUT:NQ:2026-12` is the contract `NQ 12-26`, whose folder is `NQ_12-26`. Anything else (a root, a share) is not a contract of this store."""
    found = _FUTURE.match(symbol)
    return None if found is None else f"{found.group(1)}_{found.group(3)}-{found.group(2)[2:]}"


def _sessions(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("session=*/velas_minuto.parquet") if _SESSION.match(p.parent.name))


def has_data(base: Path | None = None) -> bool:
    """Whether the store holds minute bars of any contract (the list of sources of the panel shows this source only then)."""
    root = base or store_dir()
    try:
        return root.is_dir() and any(_sessions(d) for d in root.iterdir() if d.is_dir())
    except OSError:
        return False


def minute_bars(folder: Path, start: datetime | None = None, end: datetime | None = None, *, first_session: str | None = None, last_session: str | None = None) -> pd.DataFrame:
    """The minute bars of a contract folder: UTC open time as index, open, high, low, close, volume, and the CME session of each bar in `session`. With `start` and `end` only the
    session files that can hold those days are read (a run of one year never opens the other nine), and the files are read by columns, not row by row."""
    from hokma.market import _lib

    first = None if start is None else (start - timedelta(days=3)).date().isoformat()
    last = None if end is None else (end + timedelta(days=3)).date().isoformat()
    frames = []
    for path in _sessions(folder):
        day = path.parent.name.removeprefix("session=")
        if (first is not None and day < first) or (last is not None and day > last):
            continue
        if (first_session is not None and day < first_session) or (last_session is not None and day > last_session):
            continue
        frame = _lib.read_frame(path, _lib.VELAS)
        if frame.empty:
            continue
        frame["session"] = day
        frames.append(frame)
    if not frames:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "session"])
    frame = pd.concat(frames)
    frame.index = pd.DatetimeIndex(frame["ts"], tz="UTC") if frame["ts"].dt.tz is None else pd.DatetimeIndex(frame["ts"])
    frame.index.name = "time"
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    return frame[["open", "high", "low", "close", "volume", "session"]]


def fold(frame: pd.DataFrame, interval: str) -> pd.DataFrame:
    """The bars of `interval` (1m, 5m, 15m, 1h or 1D) from minute bars. Clock lengths start on the clock of the exchange day; a day is one CME session labelled
    at 00:00 UTC of its date, like every daily series of Hokma."""
    if interval == "1m":
        return frame[["open", "high", "low", "close", "volume"]]
    if interval == "1D":
        keys = frame["session"].to_numpy()
        grouped = frame.groupby(keys, sort=True)
        out = pd.DataFrame({"open": grouped["open"].first(), "high": grouped["high"].max(), "low": grouped["low"].min(), "close": grouped["close"].last(),
                            "volume": grouped["volume"].sum()})
        out.index = pd.to_datetime(out.index, utc=True)
        out.index.name = "time"
        return out
    span = pd.Timedelta(seconds=SECONDS[interval])
    keys = frame.index.floor(span)
    grouped = frame.groupby(keys, sort=True)
    out = pd.DataFrame({"open": grouped["open"].first(), "high": grouped["high"].max(), "low": grouped["low"].min(), "close": grouped["close"].last(),
                        "volume": grouped["volume"].sum()})
    out.index.name = "time"
    return out


def fetcher(symbol: str, interval: str, *, base: Path | None = None, start: datetime | None = None, end: datetime | None = None) -> RawBars:
    """The bar source of one contract: `NoDataError` when the store has no minute bars for it (the run says so, it never falls to another source)."""
    folder_name = folder_of_contract(symbol)
    if folder_name is None:
        raise NoDataError(symbol, None, "source_nt8_has_contracts_only")
    if interval not in (*SECONDS, "1D"):
        raise NoDataError(symbol, None, f"source_nt8_has_no_{interval}_bars")
    folder = (base or store_dir()) / folder_name
    frame = minute_bars(folder, start, end) if folder.is_dir() else pd.DataFrame()
    if frame.empty:
        raise NoDataError(symbol, None, "source_nt8_has_no_bars_of_this_contract")
    out = fold(frame, interval)
    session = {"kind": "future", "timezone": "America/New_York", "utc_offset_seconds": -18000, "clock_aligned": False}
    return RawBars(out, datetime.now(timezone.utc), stale=False, meta={"market_source": NT8_NAME, "last_trade_at": None, "session": session})


# ---------------------------------------------------------------------------------------------------------------------------------- the continuous future
# NinjaTrader 8 builds "NQ ##-##" from its contracts by a table of rollovers and, by default, back adjusts the older contracts by the price difference of every roll (Merge
# policy: Merge back adjusted). The AddOn sends that table (data_rollovers, saved in the index of the store); the series here is built the same way, from the minute bars that
# the AddOn saved, with no hole and no duplicate: a CME session belongs to one contract only.
_FOLDER = re.compile(r"^([A-Z0-9]{1,6})_(\d{2})-(\d{2})$")
INDEX_NAME = "nt8-index.json"


@dataclass(frozen=True)
class ContractSpan:
    folder: str                 # NQ_03-26
    contract: str               # NQ 03-26
    year: int
    month: int
    first: str                  # first CME session with minute bars (YYYY-MM-DD)
    last: str
    sessions: tuple[str, ...]


@dataclass
class Segment:
    span: ContractSpan
    start: str                  # first session that this contract serves
    end: str | None             # the first session of the next contract (exclusive); None for the last one
    entered_by: str             # table (the rollover the AddOn sent), rule (Monday of the expiry week of the previous contract) or first_bar


@dataclass
class Joined:
    """The continuous series and what was done to build it (the log of the panel reads `notes`)."""
    frame: pd.DataFrame
    segments: list[Segment]
    rolls: list[dict]
    first: str
    last: str
    asked: tuple[str, str]
    used: tuple[str, str]
    notes: list[tuple[str, str]] = field(default_factory=list)       # (es, en) lines for the log
    excluded_rows: int = 0


def contract_spans(root: str, base: Path | None = None) -> list[ContractSpan]:
    """The contracts of a root that the store holds, oldest first, each with its sessions."""
    top = base or store_dir()
    out = []
    try:
        folders = [d for d in top.iterdir() if d.is_dir()]
    except OSError:
        return []
    for folder in folders:
        found = _FOLDER.match(folder.name)
        if found is None or found.group(1) != root:
            continue
        days = tuple(sorted(p.parent.name.removeprefix("session=") for p in _sessions(folder)))
        if days:
            out.append(ContractSpan(folder.name, f"{root} {found.group(2)}-{found.group(3)}", 2000 + int(found.group(3)), int(found.group(2)), days[0], days[-1], days))
    return sorted(out, key=lambda c: (c.year, c.month))


def rollover_table(root: str, base: Path | None = None) -> dict[str, str]:
    """The rollovers that the AddOn sent for a root: folder of the contract that enters -> the date it enters (YYYY-MM-DD). Empty when none came."""
    try:
        body = json.loads(((base or store_dir()) / INDEX_NAME).read_text(encoding="utf-8"))
        rows = body.get("rollovers", {}).get(root, {}).get("rows", {})
        return {str(name).replace(" ", "_"): str(row["date"]) for name, row in rows.items() if isinstance(row, dict) and row.get("date")}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def _expiry_monday(year: int, month: int) -> date:
    """The Monday of the week in which the contract of that month expires (the third Friday): the day NinjaTrader 8 rolls to the next one when the AddOn sent no table."""
    first = date(year, month, 1)
    friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    return friday - timedelta(days=4)


def segments_of(spans: list[ContractSpan], table: dict[str, str]) -> list[Segment]:
    """Who serves each session: a contract serves from the day it enters (the table of the AddOn, else the Monday of the expiry week of the one before) to the day the next one
    enters; a contract that has no bars yet on the day it should enter serves from its first bar, and the one before keeps the sessions until then."""
    out: list[Segment] = []
    previous_start = ""
    for index, span in enumerate(spans):
        if index == 0:
            wanted, how = span.first, "first_bar"
        elif span.folder in table:
            wanted, how = table[span.folder], "table"
        else:
            before = spans[index - 1]
            wanted, how = _expiry_monday(before.year, before.month).isoformat(), "rule"
        start = max(wanted, span.first)
        if start <= previous_start:                                       # a table that does not grow: the contract enters the day after the one before
            start = (date.fromisoformat(previous_start) + timedelta(days=1)).isoformat()
        out.append(Segment(span, start, None, how if start == wanted else "first_bar"))
        previous_start = start
    for segment, nxt in zip(out, out[1:]):
        segment.end = nxt.start
    return out


def coverage(root: str, base: Path | None = None) -> dict:
    """What the store holds of a root: first and last session, the contracts with theirs, the day each one enters, and whether the AddOn sent the rollovers."""
    spans = contract_spans(root, base)
    if not spans:
        return {"root": root, "first": None, "last": None, "contracts": [], "rollovers": "none"}
    table = rollover_table(root, base)
    segments = segments_of(spans, table)
    return {"root": root, "first": min(s.first for s in spans), "last": max(s.last for s in spans), "rollovers": "table" if table else "rule",
            "contracts": [{"contract": s.span.contract, "first": s.span.first, "last": s.span.last, "enters": s.start, "how": s.entered_by} for s in segments]}


def _session_start(day: str) -> datetime:
    """The first minute of a CME session (18:00 New York of the day before, the Sunday for a Monday) as UTC. The exact offset of New York does not matter for a cut by days."""
    d = date.fromisoformat(day)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) - timedelta(hours=7)


def effective_range(first: str, last: str, start: datetime, end: datetime) -> tuple[datetime, datetime, list[tuple[str, str]]]:
    """The range asked, inside what the source holds. Out of it, the range moves to the nearest edge keeping its length (a range wholly outside), or is cut to the edge; the
    notes say what was done. Never an error: there is always a range that the data can answer."""
    notes: list[tuple[str, str]] = []
    low = _session_start(first)
    high = datetime.fromisoformat(last).replace(tzinfo=timezone.utc) + timedelta(days=1)
    if end <= low or start >= high:
        length = max(end - start, timedelta(days=1))
        if end <= low:
            new_start, new_end = low, min(high, low + length)
            where_es, where_en = "antes de", "before"
        else:
            new_start, new_end = max(low, high - length), high
            where_es, where_en = "después de", "after"
        notes.append((f"El rango pedido ({start.date()} a {end.date()}) queda {where_es} los datos de NinjaTrader 8 ({first} a {last}); se usa el tramo más cercano: {new_start.date()} a {new_end.date()}.",
                      f"The range asked ({start.date()} to {end.date()}) is {where_en} the NinjaTrader 8 data ({first} to {last}); the nearest stretch is used: {new_start.date()} to {new_end.date()}."))
        return new_start, new_end, notes
    new_start, new_end = max(start, low), min(end, high)
    if new_start - start > timedelta(days=1):
        notes.append((f"Los datos empiezan el {first}: el rango se ajustó de {start.date()} a {new_start.date()}.", f"The data start on {first}: the range was moved from {start.date()} to {new_start.date()}."))
    if end - new_end > timedelta(days=1):
        notes.append((f"Los datos terminan el {last}: el rango se ajustó de {end.date()} a {new_end.date()}.", f"The data end on {last}: the range was moved from {end.date()} to {new_end.date()}."))
    return new_start, new_end, notes


def _price_at(frame: pd.DataFrame, at: pd.Timestamp) -> float | None:
    """The close of the last bar at or before `at`, or the first bar after it when there is none before."""
    if frame.empty:
        return None
    position = frame.index.searchsorted(at, side="right") - 1
    return float(frame["close"].iloc[max(position, 0)])


def join(root: str, start: datetime, end: datetime, *, base: Path | None = None) -> Joined:
    """The 1 minute bars of the continuous future of `root` between `start` and `end` (UTC), back adjusted by difference like NinjaTrader 8. The range is first brought inside
    what the store holds (`effective_range`). Raises `NoDataError` when the store has no contract of the root. The result has the CME session of each bar in `session`."""
    from hokma.data import quality

    spans = contract_spans(root, base)
    if not spans:
        raise NoDataError(f"{root} (cont.)", None, "source_nt8_has_no_bars_of_this_contract")
    top = base or store_dir()
    table = rollover_table(root, base)
    segments = segments_of(spans, table)
    first, last = min(s.first for s in spans), max(s.last for s in spans)
    asked = (start.date().isoformat(), end.date().isoformat())
    start, end, notes = effective_range(first, last, start, end)
    used = (start.date().isoformat(), (end - timedelta(seconds=1)).date().isoformat())
    parts: list[tuple[Segment, pd.DataFrame]] = []
    excluded = 0
    for segment in segments:
        if segment.end is not None and segment.end <= (start - timedelta(days=1)).date().isoformat():
            continue
        if segment.start > (end + timedelta(days=1)).date().isoformat():
            continue
        frame = minute_bars(top / segment.span.folder, start, end, first_session=segment.start)
        if segment.end is not None:
            frame = frame[frame["session"] < segment.end]
        frame = frame[(frame.index >= start) & (frame.index < end)]
        if frame.empty:
            continue
        cleaned, report = quality.drop_invalid_bars(frame[["open", "high", "low", "close", "volume"]])
        excluded += int(report.excluded_rows)
        parts.append((segment, frame.loc[cleaned.index]))
    parts = [(segment, frame) for segment, frame in parts if not frame.empty]
    if not parts:
        raise NoDataError(f"{root} (cont.)", None, "source_nt8_has_no_bars_of_this_contract")
    # The roll gaps: the price of the contract that enters against the price of the one that leaves, at the last bar of the one that leaves.
    rolls, gaps = [], []
    for (old_segment, old), (new_segment, _) in zip(parts, parts[1:]):
        at = old.index[-1]
        old_price = float(old["close"].iloc[-1])
        around = minute_bars(top / new_segment.span.folder, at.to_pydatetime(), at.to_pydatetime())
        new_price = _price_at(around, at)
        gap = 0.0 if new_price is None else new_price - old_price
        gaps.append(gap)
        rolls.append({"from": old_segment.span.contract, "to": new_segment.span.contract, "day": new_segment.start, "how": new_segment.entered_by, "gap": round(gap, 4),
                      "old_price": old_price, "new_price": new_price})
    adjusted = []
    for index, (_, frame) in enumerate(parts):
        out = frame[["open", "high", "low", "close", "volume", "session"]].copy()
        shift = float(sum(gaps[index:]))
        if shift:
            out[["open", "high", "low", "close"]] = out[["open", "high", "low", "close"]] + shift
        adjusted.append(out)
    series = pd.concat(adjusted)
    series = series[~series.index.duplicated(keep="last")].sort_index()
    names = " + ".join(f"{segment.span.contract} ({segment.start} a {segment.end or 'hoy'})" for segment, _ in parts)
    notes.append((f"Contratos cosidos ({len(parts)}): {names}.", f"Contracts joined ({len(parts)}): " + names.replace(" a ", " to ").replace("hoy", "today") + "."))
    how_es = "las fechas de rollover que envió el AddOn" if table else "la regla de NinjaTrader 8 (lunes de la semana del vencimiento)"
    how_en = "the rollover dates that the AddOn sent" if table else "the rule of NinjaTrader 8 (Monday of the expiry week)"
    notes.append((f"Cambio de contrato por {how_es}. Las barras viejas se ajustan por la diferencia de precio en cada rollover (Merge back adjusted, como NinjaTrader 8).",
                  f"Roll by {how_en}. The old bars are back adjusted by the price difference at each roll (Merge back adjusted, like NinjaTrader 8)."))
    for roll in rolls:
        notes.append((f"Rollover {roll['from']} a {roll['to']} el {roll['day']}: diferencia {roll['gap']:+.2f} puntos.", f"Roll {roll['from']} to {roll['to']} on {roll['day']}: difference {roll['gap']:+.2f} points."))
    if excluded:
        notes.append((f"Se excluyeron {excluded} barras con precios incoherentes.", f"{excluded} bars with inconsistent prices were excluded."))
    return Joined(series, [segment for segment, _ in parts], rolls, first, last, asked, used, notes, excluded)


def range_of(instrument: str, base: Path | None = None) -> dict | None:
    """The dates and contracts that the store holds for an instrument of the panel: `CONT:NQ` (the whole chain) or `FUT:NQ:2026-12` (one contract). None when it has none."""
    kind, _, rest = instrument.partition(":")
    if kind == "CONT":
        found = coverage(rest.upper(), base)
        return None if found["first"] is None else {"first": found["first"], "last": found["last"], "rollovers": found["rollovers"], "contracts": found["contracts"]}
    folder = folder_of_contract(instrument)
    if folder is None:
        return None
    spans = [s for s in contract_spans(folder.split("_")[0], base) if s.folder == folder]
    if not spans:
        return None
    span = spans[0]
    return {"first": span.first, "last": span.last, "rollovers": "none", "contracts": [{"contract": span.contract, "first": span.first, "last": span.last, "enters": span.first, "how": "first_bar"}]}
