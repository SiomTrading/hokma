"""The bars of NinjaTrader 8 that Hokma saved (`hokma.market.nt8_store`) as a source of history for the backtest of futures.

The AddOn sends the minute bars of each contract and Hokma keeps them as Parquet, one folder per contract (`NQ_12-26`) and one folder per CME session
(`session=YYYY-MM-DD/velas_minuto.parquet`, the time of a row is the OPEN of the bar). That is the data the owner trades with, so a backtest of a future reads it first.
This module only reads: it never writes, never deletes and never talks to NinjaTrader. A length above one minute is built from the minute bars
(a bar is the first open, the highest high, the lowest low, the last close and the sum of the volume; a day is a CME session), and nothing is filled: a minute with no
trade stays missing. The one entry point of the backtest is `fetcher`, a bar source of `hokma.data.providers`.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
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


def minute_bars(folder: Path, start: datetime | None = None, end: datetime | None = None) -> pd.DataFrame:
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
