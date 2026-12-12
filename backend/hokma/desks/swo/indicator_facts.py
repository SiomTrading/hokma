"""The indicator values that the market analyst reads, computed by the indicators module on the closed daily bars of the run (bug 1340).

Adam used to write RSI, SMA, EMA and Bollinger values he took from the bars in his head, and every one came out `[unverified]` because no tool
had returned it. Here each value is the answer of a registered function of `hokma.quant.indicators` (the same functions `quant_call` reaches),
kept with its name, window and method, and handed to the analyst as a fact of the desk code, so it is in his evidence and a value he copies is
verified. The highs and lows of a window are read from the same bars. A value the bars cannot give (too few bars) is listed in `missing`: it is
a data gap, never a made up figure.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

SMA_WINDOWS = (20, 50, 100, 200)
EMA_WINDOWS = (9, 10, 21, 50)
RSI_WINDOWS = (14,)
ATR_WINDOWS = (14,)
BOLLINGER = (20, 2.0)
RANGE_WINDOWS = (20, 50, 252)               # sessions: about one month, one quarter and one year


def _latest(name: str, bars: pd.DataFrame, **params: Any) -> dict[str, Any] | None:
    """One registered indicator at the last closed bar, or None when it has no value there."""
    from hokma.quant import registry

    registry.load_all()
    result = registry.call(name, bars=bars, line="SWO", last_n=1, **params)
    if not getattr(result, "ok", False) or not isinstance(result.value, dict):
        return None
    return {"latest": {str(k): (None if v is None else float(v)) for k, v in result.value["latest"].items()}, "method": result.method,
            "params": {k: v for k, v in result.params.items() if k != "line"}}


def indicator_facts(bars: Any) -> dict[str, Any]:
    """`{"as_of_bar", "indicators": {...}, "ranges": {...}, "missing": [...], "source": ...}` from the closed daily bars, or an empty answer that
    says why. Nothing here is estimated: a figure is a function's result or it is missing."""
    if not isinstance(bars, pd.DataFrame) or bars.empty:
        return {"missing": ["indicators: no daily bars to compute them from"], "indicators": {}, "ranges": {}}
    frame = bars.copy()
    frame.columns = [str(c).lower() for c in frame.columns]
    out: dict[str, Any] = {}
    missing: list[str] = []

    def put(key: str, name: str, column: str | None = None, **params: Any) -> None:
        found = _latest(name, frame, **params)
        value = None if found is None else found["latest"].get(column or name.rsplit(".", 1)[-1])
        if value is None:
            missing.append(f"{key}: not enough bars or no value at the last bar")
            return
        out[key] = {"value": value, "function": name, "params": found["params"]}

    for w in SMA_WINDOWS:
        put(f"sma_{w}", "indicators.sma", "sma", window=w)
    for w in EMA_WINDOWS:
        put(f"ema_{w}", "indicators.ema", "ema", window=w)
    for w in RSI_WINDOWS:
        put(f"rsi_{w}", "indicators.rsi", "rsi", window=w)
    for w in ATR_WINDOWS:
        put(f"atr_{w}", "indicators.atr", "atr", window=w)
    band = _latest("indicators.bollinger", frame, window=BOLLINGER[0], num_std_dev=BOLLINGER[1])
    if band is None:
        missing.append("bollinger: not enough bars or no value at the last bar")
    else:
        for column, value in band["latest"].items():
            if value is not None:
                out[f"bollinger_{BOLLINGER[0]}_{column}"] = {"value": value, "function": "indicators.bollinger", "params": band["params"]}
    macd = _latest("indicators.macd", frame)
    if macd is not None:
        for column, value in macd["latest"].items():
            if value is not None:
                out[f"macd_{column}"] = {"value": value, "function": "indicators.macd", "params": macd["params"]}
    ranges: dict[str, Any] = {}
    for w in RANGE_WINDOWS:
        if len(frame) < w or not {"high", "low"} <= set(frame.columns):
            missing.append(f"range_{w}: fewer than {w} closed bars")
            continue
        tail = frame.iloc[-w:]
        ranges[f"high_{w}"] = float(tail["high"].max())
        ranges[f"low_{w}"] = float(tail["low"].min())
        ranges[f"close_high_{w}"] = float(tail["close"].max())
        ranges[f"close_low_{w}"] = float(tail["close"].min())
    last = frame.iloc[-1]
    return {"use": "Quote RSI, SMA, EMA, Bollinger, MACD, ATR and the highs and lows of a window only from here, copied as written; a value listed in missing is a data gap, never estimate it.",
            "as_of_bar": str(frame.index[-1]), "last_close": float(last["close"]), "indicators": out, "ranges": ranges, "missing": missing,
            "source": "hokma.quant.indicators on the closed daily bars of this run; ranges are the max and min of the bars of the window"}
