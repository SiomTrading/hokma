"""EMA crosses the VWAP of the regular session (task 3784, Hokma 1.8.19): the example strategy that a desk runs live on NinjaTrader.

Long when the EMA of the close crosses above the VWAP of the regular session, short when it crosses below. The VWAP starts at 09:30 New York and ends at 16:00 (typical price
times volume, over the bars of that session only); outside it the strategy gives no signal. Stop at `atr_stop` ATR from the close of the signal bar, target at `r_multiple` times that
distance (2R), `qty` contracts. It enters only when the account is flat and never adds: the stop and the target leave it. The timeframe is a parameter of the run, never of the strategy.

The strategy keeps the day of its VWAP, so it must see every bar in order (the backtest does, and so does the live run, which replays the window of bars before it decides on the last one).
"""
from __future__ import annotations

from datetime import time
from decimal import Decimal
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

import numpy as np

from hokma.factory.indicator_library import atr, ema
from hokma.factory.orders import FixedPrice, buy, sell
from hokma.factory.params import Param, ParamSchema
from hokma.factory.strategy import BARS, BarContext, InitContext

NEW_YORK = ZoneInfo("America/New_York")
RTH_OPEN, RTH_CLOSE = time(9, 30), time(16, 0)


class EmaVwapCross:
    """See the module. One instance is one run: the state of the VWAP is reset in `init`."""

    SCHEMA: ClassVar[ParamSchema] = ParamSchema((Param("ema_length", "int", 9, 2, 200), Param("atr_length", "int", 14, 2, 200), Param("atr_stop", "float", 2.0, 0.1, 20.0),
                                                 Param("r_multiple", "float", 2.0, 0.1, 20.0), Param("qty", "int", 1, 1, 50)))
    protective_orders = True

    def __init__(self, ema_length: int = 9, atr_length: int = 14, atr_stop: float = 2.0, r_multiple: float = 2.0, qty: int = 1) -> None:
        self.ema_length, self.atr_length, self.atr_stop, self.r_multiple, self.qty = ema_length, atr_length, atr_stop, r_multiple, qty
        self._reset()

    def _reset(self) -> None:
        self._day: Any = None
        self._pv = 0.0
        self._volume = 0.0
        self._prev_gap: float | None = None

    def init(self, ctx: InitContext) -> None:
        self._reset()
        ctx.indicator("ema", ema, source="close", warmup=self.ema_length, length=self.ema_length)
        ctx.indicator("atr", atr, source=BARS, warmup=self.atr_length + 1, length=self.atr_length)
        ctx.set_warmup(1)

    def _vwap(self, ctx: BarContext) -> float | None:
        """The VWAP of the regular session up to the bar that just closed, or None outside the session (and the state of the cross is forgotten)."""
        closed = ctx.as_of.astimezone(NEW_YORK)
        if not RTH_OPEN < closed.time() <= RTH_CLOSE:
            self._prev_gap = None
            return None
        if self._day != closed.date():
            self._day, self._pv, self._volume = closed.date(), 0.0, 0.0
        high, low, close, volume = (float(ctx.series(n).last) for n in ("high", "low", "close", "volume"))
        self._pv += (high + low + close) / 3.0 * volume
        self._volume += volume
        return self._pv / self._volume if self._volume > 0 else None

    def on_bar(self, ctx: BarContext) -> tuple[Any, ...]:
        vwap = self._vwap(ctx)
        fast, spread = float(ctx.series("ema").last), float(ctx.series("atr").last)
        if vwap is None or not np.isfinite(fast) or not np.isfinite(spread) or spread <= 0:
            return ()
        gap, before = fast - vwap, self._prev_gap
        self._prev_gap = gap
        if before is None or (ctx.position is not None and ctx.position.qty != 0):
            return ()
        crossed_up, crossed_down = before <= 0 < gap, before >= 0 > gap
        if not (crossed_up or crossed_down):
            return ()
        close = float(ctx.series("close").last)
        distance = self.atr_stop * spread
        sign = 1.0 if crossed_up else -1.0
        stop = FixedPrice(Decimal(repr(round(close - sign * distance, 6))))
        target = FixedPrice(Decimal(repr(round(close + sign * self.r_multiple * distance, 6))))
        make = buy if crossed_up else sell
        return (make(ctx.contract_id, self.qty, sl=stop, tp=target, tag="ema_vwap_cross"),)
