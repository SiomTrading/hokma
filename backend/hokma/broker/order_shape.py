"""The order of the agent tools (the OrderRequest of the Schwab Trader API, REF B.1) written as the neutral order of every other broker.

The tools `order_preview`, `order_place` and `order_replace` take ONE shape for any broker: the OrderRequest, which the rules of the desk read
(`broker.rules`). A connector of an outside broker (`external.CONNECTORS`) and the simulated broker read the neutral order of
`external.parse_order` instead, so the service writes the second from the first at the point where it calls the broker (bug 1313: a Schwab
shaped order reached the IBKR connector as it was and came back as a bare `bad_order`).

Only what the neutral order says exactly is translated: one SINGLE order of shares, ETFs or options, without nested orders. Anything else is
refused with the reason (a ConnectorError whose detail says which field or which rule), never cut or guessed.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hokma.broker import external
from hokma.broker.external import BAD_ORDER, NO_INSTRUMENT, UNSUPPORTED, ConnectorError
from hokma.contracts import symbols
from hokma.contracts.identity import NoContract, parse_canonical

_TYPES = {"MARKET": "market", "LIMIT": "limit", "STOP": "stop", "STOP_LIMIT": "stop_limit"}
_DURATIONS = {"DAY": "day", "GOOD_TILL_CANCEL": "gtc"}
_INSTRUCTIONS = {"BUY": ("buy", "open"), "SELL": ("sell", "open"), "BUY_TO_OPEN": ("buy", "open"), "SELL_TO_OPEN": ("sell", "open"),
                 "BUY_TO_CLOSE": ("buy", "close"), "SELL_TO_CLOSE": ("sell", "close"), "SELL_SHORT": ("sell", "open"),
                 "BUY_TO_COVER": ("buy", "close")}
_MULTIPLIER = {"equity": "1", "etf": "1", "option": "100"}


def _text(value: Any, what: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ConnectorError(BAD_ORDER, f"{what} must be a number or a decimal text")
    return str(value)


def _leg(n: int, leg: Any) -> dict[str, str]:
    if not isinstance(leg, Mapping):
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}] must be an object")
    instruction = leg.get("instruction")
    if instruction not in _INSTRUCTIONS:
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].instruction must be one of {', '.join(_INSTRUCTIONS)}")
    instrument = leg.get("instrument")
    if not isinstance(instrument, Mapping) or not isinstance(instrument.get("symbol"), str) or not instrument["symbol"].strip():
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].instrument.symbol is required, e.g. \"VOO\"")
    symbol = instrument["symbol"].strip()
    try:
        contract = symbols.from_provider("schwab", symbol)
        kind = parse_canonical(contract).asset_type
    except NoContract as exc:
        raise ConnectorError(NO_INSTRUMENT, f"orderLegCollection[{n}].instrument.symbol {symbol[:40]!r} is not an instrument Hokma knows") from exc
    except ConnectorError:
        raise
    except Exception as exc:
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].instrument.symbol {symbol[:40]!r} is not valid") from exc
    if kind not in _MULTIPLIER:
        raise ConnectorError(UNSUPPORTED, f"orderLegCollection[{n}]: only shares, ETFs and options are sent from this shape; "
                                          "other instruments go through a desk order proposal")
    declared = instrument.get("assetType")
    allowed = ("OPTION",) if kind == "option" else ("EQUITY", "ETF")
    if declared not in allowed:                                  # the rules of the desk read assetType: it must be what the symbol is
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].instrument.assetType {str(declared)[:16]!r} does not match the symbol, "
                                        f"which is a {kind}: it must be {' or '.join(allowed)}")
    given = leg.get("optionMultiplier", instrument.get("optionMultiplier"))
    if given is not None and (isinstance(given, bool) or str(given).strip() not in (_MULTIPLIER[kind], _MULTIPLIER[kind] + ".0")):
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].optionMultiplier {str(given)[:16]!r} differs from the {_MULTIPLIER[kind]} of the instrument")
    if isinstance(leg.get("quantity"), str) and leg["quantity"].strip().upper() == "ALL_SHARES":
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].quantity ALL_SHARES is not supported for this broker: give the number of shares")
    if leg.get("quantityType") is not None and leg.get("quantityType") != "SHARES":
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].quantityType {str(leg.get('quantityType'))[:16]!r} is not supported for this broker: only SHARES")
    quantity = _text(leg.get("quantity"), f"orderLegCollection[{n}].quantity")
    if quantity is None:
        raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}].quantity is required")
    side, effect = _INSTRUCTIONS[instruction]
    return {"contract_id": contract, "side": side, "effect": effect, "qty": quantity, "multiplier": _MULTIPLIER[kind]}


def schwab_to_neutral(order: Any, kind: str) -> dict[str, Any]:
    """The neutral order for the connector `kind` of an OrderRequest, or a ConnectorError whose detail names the field or the rule. The result is
    checked by `external.parse_order` here, so the reason reaches the caller before any broker call."""
    if not isinstance(order, Mapping):
        raise ConnectorError(BAD_ORDER, "the order must be an object")
    strategy = order.get("orderStrategyType")
    if strategy != "SINGLE":
        raise ConnectorError(UNSUPPORTED, f"orderStrategyType {str(strategy)[:24]!r} cannot go to this broker from this shape: send one SINGLE "
                                          "order and its stop or target as separate orders")
    if order.get("childOrderStrategies") or order.get("replacingOrderCollection"):
        raise ConnectorError(UNSUPPORTED, "an order with childOrderStrategies cannot go to this broker from this shape: send each order apart")
    if order.get("session") not in (None, "NORMAL"):
        raise ConnectorError(UNSUPPORTED, "session must be NORMAL for this broker")
    order_type = order.get("orderType")
    if order_type not in _TYPES:
        raise ConnectorError(BAD_ORDER, f"orderType must be one of {', '.join(_TYPES)}")
    duration = order.get("duration")
    if duration not in _DURATIONS:
        raise ConnectorError(BAD_ORDER, f"duration must be one of {', '.join(_DURATIONS)}")
    legs = order.get("orderLegCollection")
    if not isinstance(legs, (list, tuple)) or not legs:
        raise ConnectorError(BAD_ORDER, "orderLegCollection must be a list with at least one leg")
    neutral: dict[str, Any] = {"type": _TYPES[order_type], "tif": _DURATIONS[duration], "reduce_only": False,
                               "legs": [_leg(n, leg) for n, leg in enumerate(legs)]}
    if order.get("price") is not None and order_type not in ("LIMIT", "STOP_LIMIT"):
        raise ConnectorError(BAD_ORDER, f"price is only valid with orderType LIMIT or STOP_LIMIT, not {order_type}")
    if order.get("stopPrice") is not None and order_type not in ("STOP", "STOP_LIMIT"):
        raise ConnectorError(BAD_ORDER, f"stopPrice is only valid with orderType STOP or STOP_LIMIT, not {order_type}")
    for source, target in (("price", "limit_price"), ("stopPrice", "stop_price")):
        value = _text(order.get(source), source)
        if value is not None:
            neutral[target] = value
    if neutral["type"] in ("limit", "stop_limit") and "limit_price" not in neutral:
        raise ConnectorError(BAD_ORDER, f"orderType {order_type} needs price")
    if neutral["type"] in ("stop", "stop_limit") and "stop_price" not in neutral:
        raise ConnectorError(BAD_ORDER, f"orderType {order_type} needs stopPrice")
    provider = kind if kind in symbols.PROVIDERS else "schwab"
    parsed = external.parse_order(neutral, provider)           # the same reading the connector will make: its reason comes out here
    _same_as_evaluated(order, parsed)
    return neutral


def _same_as_evaluated(order: Mapping, parsed: Any) -> None:
    """What goes to the broker is what the rules of the desk evaluated: asset type, quantity, multiplier and prices of the OrderRequest equal the ones
    the neutral order carries after the connector's own reading."""
    from decimal import Decimal

    def num(value: Any) -> Decimal | None:
        return None if value is None else Decimal(str(value))

    for n, (leg, got) in enumerate(zip(order["orderLegCollection"], parsed.legs)):
        declared = leg["instrument"].get("assetType")
        same_type = (declared == "OPTION") == (got.asset_type == "option") and (declared == "OPTION" or got.asset_type in ("equity", "etf"))
        if not same_type or num(leg.get("quantity")) != got.qty or got.multiplier != Decimal(_MULTIPLIER[got.asset_type]):
            raise ConnectorError(BAD_ORDER, f"orderLegCollection[{n}] does not match what the desk rules evaluated (asset type, quantity or multiplier)")
    if num(order.get("price")) != parsed.limit_price or num(order.get("stopPrice")) != parsed.stop_price:
        raise ConnectorError(BAD_ORDER, "price or stopPrice does not match what the desk rules evaluated")


def for_broker(kind: str, order: Any) -> Any:
    """What `broker.preview_order`, `place_order` and `replace_order` of a broker of `kind` receive: the OrderRequest for Schwab (and for anything
    that is not an outside connector or the simulated broker, which is how the fakes of the tests are opened), the neutral order for the rest."""
    if kind == "schwab" or kind not in (*external.CONNECTORS, "sim"):
        return order
    return schwab_to_neutral(order, kind)


__all__ = ["for_broker", "schwab_to_neutral"]
