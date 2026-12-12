"""The price the broker itself gives for an order that has no market price of its own (bug 1331, task 3757).

Before an order is sent to the owner only because "it has no price", the filter asks the broker: for Interactive Brokers a share or ETF takes the tick of the
account (live where subscribed, the free delayed one otherwise, bug 1314); a limit order is valued at its own limit price by the rules and says so. Nothing is
invented: with no tick the leg stays without a price and the order asks the owner. Every price carries a note that says where it came from, for the reason of the
order."""
from __future__ import annotations

from typing import Any

from hokma.i18n import t

IBKR_TICK = "ibkr_tick"
IBKR_TICK_DELAYED = "ibkr_tick_delayed"
LIMIT = "limit"


def ibkr_equity_price(symbol: str) -> tuple[float, str] | None:
    """(price, source code) of a share or ETF from the Interactive Brokers session, or None when it is not connected, has no subscription or gave no tick."""
    from hokma.broker.ibkr import session as ibkr_session
    from hokma.market.adapters import ibkr as feed

    try:
        tick = ibkr_session.get_session().first_tick_blocking(feed.equity_spec(symbol))
    except Exception:                                    # noqa: BLE001  (not connected, no subscription, no tick: the leg stays without a price)
        return None
    for value in (tick.last, tick.mark, tick.ask, tick.bid, tick.close):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value), IBKR_TICK_DELAYED if tick.market_data_type in (3, 4) else IBKR_TICK
    return None


def note(code: str, symbol: str, price: Any) -> str:
    return t(f"broker.price.{code}", symbol=symbol, price=f"{float(price):,.2f}")


def why(notes: list[str]) -> str:
    return t("broker.why.price_source", detail="; ".join(notes)) if notes else ""
