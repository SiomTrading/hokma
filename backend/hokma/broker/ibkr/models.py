"""Typed readers of what the IBKR session hands to the connector (the plain records of `records.py`, which come from the API of TWS). Nothing here
calls the network.

A value IBKR did not give is None (never 0) and a number stays a Decimal. An account identifier never comes out of a reader: every model carries
`account_ref` ("A1") and `mask` (four dots and the last four characters), given by a `Masker` that knows the identifiers Gateway listed.
`public(obj, masker)` makes any object safe to keep: the keys that name an account are dropped and the identifiers inside a text become their mask.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from hokma.broker.external import MASK_DOTS, Scrubber, mask as mask_of
from hokma.broker.ibkr import records as rec
from hokma.contracts import symbols
from hokma.contracts.identity import MONTH_CODES
from hokma.exec.money import MoneyError, dec_or_none

ACCOUNT_FIELDS = frozenset({"acct", "acctid", "accountid", "account", "accountvan", "accounttitle", "accountalias", "aliasacct", "displayname", "desc"})
# The words of the status of the sim broker, from the status text of IBKR. A status IBKR adds later reads as WORKING until it is mapped.
STATUS = {"pendingsubmit": "WORKING", "apipending": "WORKING", "presubmitted": "WORKING", "submitted": "WORKING", "pendingcancel": "WORKING",
          "filled": "FILLED", "cancelled": "CANCELED", "canceled": "CANCELED", "apicancelled": "CANCELED", "inactive": "REJECTED",
          "rejected": "REJECTED", "expired": "EXPIRED"}
ORDER_TYPES = {"MKT": "market", "LMT": "limit", "STP": "stop", "STP LMT": "stop_limit"}
PENDING = frozenset({"PendingSubmit", "ApiPending", ""})        # not yet taken by IBKR
ALIVE = frozenset({"PreSubmitted", "Submitted", "Filled"})        # taken by IBKR (a transmitted order, or one that already traded)
FINAL = frozenset({"Filled", "Cancelled", "ApiCancelled", "Inactive"})


def plain(value: Decimal) -> Decimal:
    """A quantity with no decimals when it has none (`10.0` is `10`): the way IBKR is told a whole number of shares or contracts."""
    whole = value.to_integral_value()
    return whole if value == whole else value


def number(value: Any) -> Decimal | None:
    """A number as Decimal; None when it is missing, not a number, or the text has a thousands comma and a currency
    ("1,001.00 USD" is read as 1001.00)."""
    if isinstance(value, str):
        cleaned = value.replace(",", "").split(" ")[0].strip()
        value = cleaned or None
    try:
        return dec_or_none(value)
    except MoneyError:
        return None


class Masker:
    """Who an account is outside the connector: `ref` and `mask` of an identifier Gateway listed (the order of the list gives the ref)."""

    def __init__(self, identifiers: list[str], masks: Mapping[str, str] | None = None) -> None:
        self._index = {identifier: n + 1 for n, identifier in enumerate(identifiers)}
        self._masks = dict(masks or {})

    def ref(self, identifier: Any) -> str | None:
        n = self._index.get(str(identifier))
        return None if n is None else f"A{n}"

    def mask(self, identifier: Any) -> str | None:
        if identifier is None or str(identifier) == "":
            return None
        return self._masks.get(str(identifier)) or mask_of(str(identifier))

    def scrubber(self) -> Scrubber:
        return Scrubber({i: self.mask(i) or MASK_DOTS for i in self._index})


def public(obj: Any, masker: Masker) -> Any:
    """`obj` made safe to keep: keys that name an account are dropped, and every listed identifier inside a text becomes its mask."""
    scrub = masker.scrubber()

    def walk(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {k: walk(v) for k, v in value.items() if str(k).lower() not in ACCOUNT_FIELDS and str(k).lower() not in Scrubber.DROP}
        if isinstance(value, (list, tuple)):
            return [walk(v) for v in value]
        return scrub.text(value) if isinstance(value, str) else value

    return walk(obj)


# ------------------------------------------------------------------------------------------------------------ instruments


def provider_symbol(spec: rec.ContractSpec) -> str | None:
    """The symbol IBKR gives an instrument written as `symbols.from_provider("ibkr", ...)` reads it: a share as it is, an option as its OCC symbol
    without padding, a future as its local symbol (`NQZ6`) or, with none, root, month code and last digit of the year."""
    if spec.kind == rec.EQUITY:
        return spec.symbol or None
    if spec.kind == rec.OPTION:
        if not (spec.expiry and len(spec.expiry) >= 8 and spec.right and spec.strike):
            return None
        return f"{spec.symbol}{spec.expiry[2:8]}{spec.right}{int((Decimal(str(spec.strike)) * 1000).to_integral_value()):08d}"
    if spec.kind == rec.FUTURE:
        if spec.local_symbol:
            return spec.local_symbol.replace(" ", "")
        if spec.expiry and len(spec.expiry) >= 6 and spec.expiry[:6].isdigit():
            return f"{spec.symbol}{MONTH_CODES[int(spec.expiry[4:6]) - 1]}{spec.expiry[3]}"
    return None


def contract_id_of(spec: rec.ContractSpec) -> str | None:
    """The canonical contract id of an instrument of IBKR, or None when Hokma has no id for it."""
    text = provider_symbol(spec)
    if text is None:
        return None
    try:
        return symbols.from_provider("ibkr", text)
    except Exception:                                          # noqa: BLE001  (a symbol Hokma has no id for)
        return None


def asset_class(spec: rec.ContractSpec) -> str:
    return {rec.EQUITY: "EQUITY", rec.OPTION: "OPTION", rec.FUTURE: "FUTURE"}.get(spec.kind, spec.kind.upper())


# ------------------------------------------------------------------------------------------------------------ positions


@dataclass(frozen=True, slots=True)
class IbkrPosition:
    conid: int | None
    symbol: str
    asset_class: str | None
    qty: Decimal
    avg_price: Decimal | None
    market_value: Decimal | None
    unrealized_pnl: Decimal | None
    day_pnl: Decimal | None
    multiplier: Decimal | None
    put_call: str | None
    contract_id: str | None
    account_ref: str | None
    mask: str | None
    extra: dict[str, Any] = field(default_factory=dict)


def parse_position(record: rec.PositionRecord, masker: Masker, single: rec.PnlSingleRecord | None = None) -> IbkrPosition | None:
    """A line of the portfolio of IBKR. IBKR gives the average cost of an option or a future per contract (price times multiplier); `avg_price` is that
    cost per unit of price (a change of unit, nothing is worked out) and the number as IBKR gave it stays in `extra["average_cost"]`. `day_pnl` comes
    from `reqPnLSingle` when it is streamed. A line with no quantity is None."""
    if not isinstance(record, rec.PositionRecord) or record.position is None:
        return None
    spec = record.spec
    multiplier = number(spec.multiplier)
    if multiplier is None and spec.kind == rec.OPTION:
        multiplier = Decimal(100)
    unit = record.average_cost
    if unit is not None and multiplier and spec.kind in (rec.OPTION, rec.FUTURE):
        unit = unit / multiplier
    return IbkrPosition(spec.con_id, provider_symbol(spec) or spec.symbol, asset_class(spec), record.position, unit, record.market_value,
                        record.unrealized_pnl, None if single is None else single.daily, multiplier, spec.right,
                        contract_id_of(spec), masker.ref(record.account), masker.mask(record.account),
                        public({"symbol": spec.symbol, "average_cost": None if record.average_cost is None else str(record.average_cost), "exchange": spec.exchange, "currency": spec.currency, "market_price": None if record.market_price is None
                                else str(record.market_price), "realized_pnl": None if record.realized_pnl is None else str(record.realized_pnl)}, masker))


# --------------------------------------------------------------------------------------------------------------- orders


@dataclass(frozen=True, slots=True)
class IbkrOrder:
    order_id: str | None
    conid: int | None
    symbol: str
    side: str
    qty: Decimal | None
    filled: Decimal | None
    remaining: Decimal | None
    order_type: str
    price: Decimal | None
    stop_price: Decimal | None
    status: str                           # WORKING, FILLED, CANCELED, REJECTED, EXPIRED (the words of the sim broker)
    raw_status: str | None
    tif: str | None
    entered_at: str | None
    contract_id: str | None
    account_ref: str | None
    mask: str | None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def partially_filled(self) -> bool:
        return self.status == "WORKING" and bool(self.filled) and self.filled > 0


def status_word(text: str | None) -> str:
    return STATUS.get((text or "").replace(" ", "").lower(), "WORKING")


def iso(ms: int | None) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_order(record: rec.OrderRecord, masker: Masker, fills: list[dict[str, Any]] | None = None) -> IbkrOrder | None:
    """An order of the cache of the session. `fills` are its executions `{id, qty, price, time, commission, side}` (see `execution_item`); they go to
    `extra["executions"]`, where the sync of the book reads them."""
    if not isinstance(record, rec.OrderRecord):
        return None
    side = {"BUY": "buy", "SELL": "sell"}.get(record.action.upper(), record.action.lower())
    extra = {"parent_id": record.parent_id, "perm_id": record.perm_id, "oca_group": record.oca_group, "order_ref": record.order_ref,
             "why_held": record.why_held, "status": record.status,
             "avg_fill_price": None if record.avg_fill_price is None else str(record.avg_fill_price),
             "executions": list(fills or [])}
    limit = record.limit_price if record.order_type in ("LMT", "STP LMT") else None          # the other types carry 0 or "unset" there: that is no price
    stop = record.stop_price if record.order_type in ("STP", "STP LMT") else None
    return IbkrOrder(str(record.order_id), record.spec.con_id, provider_symbol(record.spec) or record.spec.symbol, side, record.quantity, record.filled,
                     record.remaining, ORDER_TYPES.get(record.order_type, record.order_type.lower()), limit, stop,
                     status_word(record.status), record.status or None, record.tif, None, contract_id_of(record.spec), masker.ref(record.account),
                     masker.mask(record.account), public(extra, masker))


def execution_item(fill: rec.FillRecord, commission: Decimal | None) -> dict[str, Any] | None:
    """One execution as the sync of the book reads it. Quantity and price are IBKR's; a commission IBKR has not sent yet is 0 here and is booked, once,
    when it arrives. An execution with no quantity or price is None."""
    if fill.shares is None or fill.price is None or not fill.exec_id:
        return None
    return {"id": fill.exec_id, "qty": str(fill.shares), "price": str(fill.price), "time": iso(fill.time_ms),
            "commission": str(commission if commission is not None else Decimal(0)), "side": "buy" if fill.side.upper() in ("BOT", "BUY") else "sell"}
