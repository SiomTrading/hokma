"""The two lists the panel Backtest reads (task 3447): the commission tables and the sources of bars. Both are read only. They live apart from `api.py` because the route
module has no road to the broker or to the market (a test reads its text)."""
from __future__ import annotations

from typing import Any

# The name each commission table shows in the list: the broker and the product, in the two languages of the screen. A table with no entry shows its file name.
FEE_NAMES = {
    "alpaca": ("Alpaca", "Alpaca"), "coinbase": ("Coinbase Advanced (cripto)", "Coinbase Advanced (crypto)"), "kraken": ("Kraken Pro (cripto)", "Kraken Pro (crypto)"),
    "ibkr_cfd": ("Interactive Brokers, CFD", "Interactive Brokers, CFDs"), "ibkr_futures": ("Interactive Brokers, futuros", "Interactive Brokers, futures"),
    "ibkr_micro_futures": ("Interactive Brokers, micro futuros", "Interactive Brokers, micro futures"), "ibkr_options": ("Interactive Brokers, opciones", "Interactive Brokers, options"),
    "ibkr_stocks": ("Interactive Brokers, acciones", "Interactive Brokers, stocks"), "schwab": ("Charles Schwab", "Charles Schwab"), "tastytrade": ("Tastytrade", "Tastytrade"),
    "tradestation": ("TradeStation", "TradeStation"), "zero": ("Sin comisi\u00f3n", "No commission"),
}


def _short(text: str, limit: int = 160) -> str:
    first = text.split(". ")[0].strip().rstrip(".")
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "..."


def fee_tables(language: str) -> list[dict[str, Any]]:
    """Every table of `backend/hokma/broker/fees/`: `id` (the file name a run sends as `fee_table`), the readable name, the first sentence of the reference and the currency."""
    from hokma.broker import fees

    index = 0 if language == "es" else 1
    out = []
    for name in fees.tables():
        table = fees.load(name)
        names = FEE_NAMES.get(name)
        out.append({"id": name, "name": names[index] if names else name, "reference": _short(table.reference), "currency": table.currency})
    return out


def data_sources() -> list[dict[str, Any]]:
    """The sources of bars the owner can pick for a run: the providers connected now (the ones the chart draws from) and Yahoo, the fallback of the chart. The first is the one in
    use today (the source of live data the owner chose, else the first connected one, else Yahoo)."""
    from hokma.market import api as market_api

    source = market_api.get_source()
    connected = source.connected() if hasattr(source, "connected") else []
    from hokma.data import nt8_history

    items = [{"id": pid, "name": name} for pid, name in connected]
    if not any(item["id"] == "yahoo" for item in items):
        items.append({"id": "yahoo", "name": str(getattr(source, "name", "Yahoo Finance"))})
    if nt8_history.has_data():          # the minute bars of NinjaTrader 8 that Hokma saved: a source of futures, last in the list (the screen picks it for a future)
        items.append({"id": nt8_history.NT8_SOURCE, "name": nt8_history.NT8_NAME})
    items = [{**item, "futures": item["id"] in ("yahoo", nt8_history.NT8_SOURCE)} for item in items]    # the futures history that is known to answer: the screen picks NinjaTrader 8, else Yahoo, for a future (never a crypto source)
    return [{**item, "default": index == 0} for index, item in enumerate(items)]
