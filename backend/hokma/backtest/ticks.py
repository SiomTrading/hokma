"""Synthetic ticks of a bar (SPEC-020, section 4.3, NinjaTrader 8 fill model). The data of a bar does not say in which order the price visited the open,
the high and the low, so the order is one rule, the one of NinjaTrader 8: from the open the price goes first to the extreme that is NEAREST to the open (a tie goes
to the high), then to the other extreme, then to the close. It never depends on the position that is open. An exact tick is put at the price of the stop and of the
target when the leg of the path where the price crosses it, in the order the path crosses them, so a protective order fills at its own price and never at the far
extreme. Pure functions, no engine here."""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

PositionSide = Literal["long", "short"]

BAR_NS = 60 * 10**9              # the default span of a bar: one minute
OPEN_OFFSET_NS = 1_000           # the open tick is one microsecond after the open of the bar


@dataclass(frozen=True)
class Bar:
    """One OHLCV bar. `ts` is the OPEN time of the bar (UTC); the bar closes at ts plus its span."""
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if not self.low <= min(self.open, self.close) or not self.high >= max(self.open, self.close) or self.low > self.high:
            raise ValueError("a bar needs low <= open and close <= high")


@dataclass(frozen=True)
class SyntheticTick:
    offset_ns: int                   # from the open of the bar
    price: Decimal
    kind: Literal["open", "stop", "low", "high", "target", "close"]


class LazyBars(Sequence):
    """The bars of a run kept as columns of numbers, never as millions of objects: a bar (with its exact Decimal prices) is made when it is read. Ten years of minutes are
    3.6 million bars; as objects they take gigabytes, as columns 200 MB. It reads like a tuple of `Bar` (len, index, slice, iteration)."""

    def __init__(self, ts_ns: Any, open_: Any, high: Any, low: Any, close: Any, volume: Any) -> None:
        self.ts_ns, self.open, self.high, self.low, self.close, self.volume = ts_ns, open_, high, low, close, volume
        self._last: tuple[int, Bar] | None = None

    @classmethod
    def from_frame(cls, frame: Any) -> "LazyBars":
        """From a table with a time index and the columns open, high, low, close and volume."""
        import numpy as np
        import pandas as pd

        index = pd.DatetimeIndex(frame.index)
        index = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
        return cls(index.as_unit("ns").asi8.copy(), *(np.asarray(frame[name], dtype="float64") for name in ("open", "high", "low", "close", "volume")))

    def __len__(self) -> int:
        return len(self.ts_ns)

    def _bar(self, i: int) -> Bar:
        last = self._last
        if last is not None and last[0] == i:
            return last[1]
        ns = int(self.ts_ns[i])
        moment = _EPOCH + timedelta(microseconds=ns // 1_000)
        bar = Bar(moment, *(Decimal(repr(float(col[i]))) for col in (self.open, self.high, self.low, self.close, self.volume)))
        self._last = (i, bar)
        return bar

    def __getitem__(self, item: Any) -> Any:
        if isinstance(item, slice):
            return [self._bar(i) for i in range(*item.indices(len(self)))]
        i = int(item)
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError("bar index out of range")
        return self._bar(i)

    def __iter__(self) -> Iterator[Bar]:
        for i in range(len(self)):
            yield self._bar(i)

    def __bool__(self) -> bool:
        return len(self) > 0

    def starts_ns(self) -> list[int]:
        """The open time of every bar in whole seconds, as nanoseconds (what the engine is fed with)."""
        return [int(v) for v in (self.ts_ns // 1_000_000_000) * 1_000_000_000]

    def timestamps(self) -> list[datetime]:
        return [_EPOCH + timedelta(microseconds=int(v) // 1_000) for v in self.ts_ns]

    def columns(self) -> dict[str, Any]:
        return {"open": self.open, "high": self.high, "low": self.low, "close": self.close, "volume": self.volume}


def starts_ns(bars: Any) -> list[int]:
    """`int(bar.ts.timestamp()) * 10**9` for every bar, without making the bars when they are kept as columns."""
    return bars.starts_ns() if isinstance(bars, LazyBars) else [int(b.ts.timestamp()) * 10**9 for b in bars]


def crossed(level: Decimal | None, bar: Bar) -> bool:
    """The range of the bar passes through `level` and the bar did not open exactly on it."""
    return level is not None and bar.low <= level <= bar.high and level != bar.open


def walk(bar: Bar) -> tuple[tuple[str, Decimal], ...]:
    """The path of the price inside a bar, as NinjaTrader 8 builds it: open, the extreme nearest to the open, the other extreme, close. A tie goes to the high first."""
    near_high = bar.high - bar.open <= bar.open - bar.low
    first, second = ((("high", bar.high), ("low", bar.low)) if near_high else (("low", bar.low), ("high", bar.high)))
    return (("open", bar.open), first, second, ("close", bar.close))


def bar_to_ticks(bar: Bar, *, stop: Decimal | None = None, target: Decimal | None = None, fast: bool = False, span_ns: int = BAR_NS) -> tuple[SyntheticTick, ...]:
    """The ticks of one bar in time order along the path of `walk`, with an exact tick at the stop and at the target inside the leg where the price crosses each, in the
    order of the path. `fast` is only the open tick, for strategies with no protective orders. The strategy still receives the whole bar at its close."""
    if span_ns < 100:
        raise ValueError("a bar needs a span of at least 100 ns")
    if fast:
        return (SyntheticTick(OPEN_OFFSET_NS, bar.open, "open"),)
    steps: list[tuple[str, Decimal]] = []
    here = bar.open
    for name, price in walk(bar)[1:]:
        low, high = (here, price) if here <= price else (price, here)
        inside = [(kind, level) for kind, level in (("stop", stop), ("target", target)) if level is not None and low < level < high and level != bar.open]
        inside.sort(key=lambda item: item[1], reverse=price < here)          # the level nearest to where the price is comes first
        steps.extend(inside)
        steps.append((name, price))
        here = price
    first_at, last_at = span_ns // 6, span_ns * 59 // 60
    middle = steps[:-1]                                                     # everything but the close
    gap = (last_at - first_at) // max(len(middle), 1)
    out = [SyntheticTick(OPEN_OFFSET_NS, bar.open, "open")]
    out += [SyntheticTick(first_at + k * gap, price, kind) for k, (kind, price) in enumerate(middle)]       # type: ignore[arg-type]
    out.append(SyntheticTick(last_at, bar.close, "close"))
    return tuple(out)
