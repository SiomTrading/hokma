"""The NinjaTrader 8 connector (SPEC-038, point 5), shown to the owner as "SiomTrading Futures" (via NinjaTrader 8): the accounts of the desktop platform of the owner, through the Hokma AddOn.

There is no client and no key here. The AddOn pushes accounts, balances, positions, orders and executions to the bridge (`hokma.broker.nt8_bridge`), and
every read of this class is a read of the cache of the bridge: zero calls. An order goes out only through `place_order`, `replace_order` and
`cancel_order`, called only by `hokma.exec.submit.dispatch`; each sends one signed command to the AddOn and waits at most 5 seconds for its `ack` or
`reject`. The connector never turns the orders switch of its broker on and never decides whether an order may go out.

The identifier of an account is "<team> / <its name in NinjaTrader>" ("NinjaTrader 1 / Sim101"): the team is the token of the PC, so two PCs can both have a Sim101. In Hokma it is its fingerprint and its mask (the last four characters).
With no AddOn connected every read and every order raises ConnectorError(UNAVAILABLE, "SiomTrading Futures is not connected") whose word is ninjatrader_desconectado: nothing is answered from a cache
that nobody keeps fresh. An order for a team that is not connected is refused at once and never queued. Blocking: call it from a thread."""
from __future__ import annotations

import functools
import logging
import re
import uuid
from decimal import Decimal
from typing import Any

from hokma.broker import external, nt8_bridge, nt8_share
from hokma.broker.contract import NotSupported
from hokma.broker.external import ConnectorError, ExternalBroker, Neutral
from hokma.broker.types import Balance, Capabilities, Order, Position
from hokma.contracts import symbols
from hokma.contracts.identity import parse_canonical
from hokma.db.timeutil import utcnow
from hokma.exec.money import ZERO

log = logging.getLogger("hokma.broker")

KIND = "ninjatrader"
KEY_ENTRY = nt8_bridge.KEY_ENTRY                # "hokma.fp.ninjatrader": the key of the fingerprints of the accounts
MAX_ORDERS = 500
_ORDER_ID = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")
_STATUS = {"submitted": "WORKING", "accepted": "WORKING", "working": "WORKING", "partfilled": "PARTIALLY_FILLED", "filled": "FILLED",
           "cancelled": "CANCELED", "rejected": "REJECTED"}
_ASSET = {"equity": "EQUITY", "etf": "EQUITY", "future": "FUTURE"}


def _decimal(value: Any) -> Decimal | None:
    return None if value is None else Decimal(repr(value))


def _qty(value: Decimal) -> int | float:
    """A quantity as a JSON number: a whole number when it is whole."""
    return int(value) if value == value.to_integral_value() else float(value)


def _forwarded(method):
    """A command of the connector (place, replace, cancel) needs the socket of the AddOn, which only the server has. In the process of the chat (the MCP server: no socket
    of its own, only the state the server wrote) the command is handed to the server and the answer is the one its connector gave (task 3783, Hokma 1.8.17)."""
    @functools.wraps(method)
    def wrapper(self, account_id, *args):
        bridge = nt8_bridge.get_bridge()
        if bridge.share_dir is None and not bridge.connected() and nt8_bridge.shared_view() is not None:
            from hokma.backoffice import desk_owner

            return nt8_share.forward(method.__name__, (account_id, *args), context=desk_owner.current_context())
        return method(self, account_id, *args)
    return wrapper


class NinjaTraderBroker(ExternalBroker):
    capabilities = Capabilities(accounts=True, reset=False, orders=True, positions=True)
    kind_name = "SiomTrading Futures"
    key_entry = KEY_ENTRY

    # ---- the bridge and who the account is ----

    @staticmethod
    def bridge() -> Any:
        bridge = nt8_bridge.get_bridge()
        if bridge.connected():
            return bridge
        shared = nt8_bridge.shared_view() if getattr(bridge, "share_dir", None) is None else None      # a process with no AddOn of its own (the MCP server of the chat): the reads of what the server wrote, never a command
        if shared is not None:
            return shared
        raise nt8_bridge.disconnected()

    def live_identifiers(self) -> list[str]:
        return self.bridge().cache.account_names()

    def _who(self, id: int) -> tuple[str, str, str | None]:
        """(NinjaTrader name, account_ref, mask) of a local account, after proving that NinjaTrader lists it now."""
        identifiers = self.live_identifiers()
        position, name = self._match(id, identifiers)
        return name, f"A{position + 1}", self.mask_of(id)

    # ---- reads ----

    def balance(self, id: int) -> Balance:
        """Cash, NetLiquidation and buying power as the AddOn last pushed them; None (never a made-up 0) when there is nothing."""
        account = self.account(id)
        try:
            name, _ref, _mask = self._who(id)
        except ConnectorError:
            log.info("ninjatrader balance not available")
            return Balance(cash=None, equity=None, currency=account.currency, as_of=utcnow())
        reading = self.bridge().cache.reading(name) or {}
        return Balance(cash=reading.get("cash"), equity=reading.get("net_liq"), currency=account.currency, as_of=utcnow(),
                       buying_power=reading.get("buying_power"))

    def positions(self, account_id: int) -> list[Position]:
        name, ref, masked = self._who(account_id)
        out = []
        for item in self.bridge().cache.positions(name):
            instrument = str(item["instrument"])
            try:
                contract_id: str | None = symbols.from_provider(KIND, instrument)
                asset = _ASSET.get(parse_canonical(contract_id).asset_type) if contract_id else None
            except Exception:                                  # noqa: BLE001  (an instrument Hokma has no id for)
                contract_id, asset = None, None
            qty = item.get("qty_signed") or 0.0
            out.append(Position(account_id, instrument, float(qty), float(item.get("avg_price") or 0.0), asset_type=asset,
                                long_qty=max(qty, 0.0), short_qty=max(-qty, 0.0), open_pl=item.get("open_pl"),
                                multiplier=1.0 if asset == "EQUITY" else None, account_ref=ref, mask=masked,
                                data={"instrument": instrument, "qty_signed": item.get("qty_signed"), "avg_price": item.get("avg_price")}, contract_id=contract_id))
        return out

    def _order(self, account_id: int, ref: str, masked: str | None, name: str, raw: dict[str, Any]) -> Order:
        status = _STATUS.get(str(raw.get("state")), "WORKING")
        working = status in ("WORKING", "PARTIALLY_FILLED")
        instrument = str(raw.get("instrument") or "")
        try:
            contract_id: str | None = symbols.from_provider(KIND, instrument)
        except Exception:                                      # noqa: BLE001
            contract_id = None
        qty, filled = raw.get("qty"), raw.get("filled")
        executions = [{"id": e["exec_id"], "qty": e["qty"], "price": e["price"], "time": e["time"], "symbol": e["instrument"], "side": e["side"]}
                      for e in self.bridge().cache.executions(name, raw["order_id"]) if e["qty"] is not None and e["price"] is not None]
        return Order(account_id, instrument, str(raw.get("side") or ""), float(qty or 0.0), type=str(raw.get("type") or "market"), limit_price=raw.get("limit"),
                     order_id=raw["order_id"], status=status, duration=raw.get("tif"), stop_price=raw.get("stop"), filled_qty=filled,
                     remaining_qty=None if qty is None else float(qty - (filled or 0.0)), cancelable=working, editable=working, account_ref=ref, mask=masked,
                     contract_id=contract_id,
                     data={"id": raw["order_id"], "client_tag": raw.get("client_tag"), "state": raw.get("state"), "filled_avg_price": raw.get("avg_price"),
                           "executions": executions})

    def orders(self, account_id: int, status: str | None = None, limit: int | None = None, **_ignored: Any) -> list[Order]:
        """The orders of the account the AddOn reported. `status` is open, closed or all (default open); `limit` is at most 500."""
        if status not in (None, "open", "closed", "all") or (limit is not None and (not isinstance(limit, int) or isinstance(limit, bool)
                                                                                      or not 1 <= limit <= MAX_ORDERS)):
            raise ConnectorError(external.BAD_ORDER, "status must be open, closed or all and limit between 1 and 500")
        name, ref, masked = self._who(account_id)
        found = [self._order(account_id, ref, masked, name, raw) for raw in self.bridge().cache.orders(name)]
        if status in (None, "open"):
            found = [o for o in found if o.status in ("WORKING", "PARTIALLY_FILLED")]
        elif status == "closed":
            found = [o for o in found if o.status not in ("WORKING", "PARTIALLY_FILLED")]
        return found[:limit or 100]

    def get_order(self, account_id: int, order_id: Any) -> Order | None:
        key = self._order_key(order_id)
        name, ref, masked = self._who(account_id)
        raw = self.bridge().cache.order(name, key)
        return None if raw is None else self._order(account_id, ref, masked, name, raw)

    @staticmethod
    def _order_key(order_id: Any) -> str:
        if not isinstance(order_id, str) or not _ORDER_ID.fullmatch(order_id):
            raise ConnectorError(external.BAD_ORDER, "an order id of SiomTrading Futures is a short text")
        return order_id

    # ---- orders: only through these three, called only by hokma.exec.submit.dispatch ----

    def _parsed(self, account_id: int, order: dict) -> tuple[Neutral, Any, Decimal]:
        """The neutral order, its one leg and the quantity to send (cut to the position the AddOn reports when the order is reduce-only)."""
        parsed = external.parse_order(order, KIND)
        leg = external.single_leg(parsed, "SiomTrading Futures")
        if leg.asset_type not in ("equity", "etf", "future"):
            raise ConnectorError(external.NO_INSTRUMENT, "SiomTrading Futures trades shares, ETFs and futures here")
        if leg.asset_type == "future":
            from hokma.contracts import expiry
            from hokma.contracts.identity import NoContract

            try:
                expiry.check_listed(leg.contract_id)                    # task 3785: a month that the root does not list never reaches NinjaTrader
            except NoContract as exc:
                raise ConnectorError(external.NO_INSTRUMENT, str(exc)[:200]) from None
        qty = leg.qty
        if parsed.reduce_only:
            held = {p.contract_id: Decimal(repr(p.qty)) for p in self.positions(account_id) if p.contract_id}
            qty = external.reduce_legs(parsed.legs, lambda cid: held.get(cid, ZERO))[0].qty
        return parsed, leg, qty

    def _result(self, name: str, answer: dict[str, Any], fallback_id: str | None = None) -> dict[str, Any]:
        """What `place_order` and `replace_order` return from the answer of the AddOn."""
        if answer["t"] == "reject":
            return external.refused(str(answer.get("code") or "rejected_by_broker")[:64])
        order_id = answer.get("order_id")
        order_id = str(order_id) if order_id is not None else fallback_id
        raw = self.bridge().cache.order(name, order_id) if order_id else None
        if raw is None:
            return external.answer(order_id, "WORKING")
        return external.answer(order_id, _STATUS.get(str(raw.get("state")), "WORKING"), filled=_decimal(raw.get("filled")), avg=_decimal(raw.get("avg_price")))

    def _needs_snapshot(self, name: str, parsed: Neutral) -> None:
        """A new exposure is not sent while the state of the account is unknown: after a connection (a reconnection included) the cache is empty until the
        snapshot of the account (its reading and its positions) arrives. A closing order does go: closing is always allowed."""
        closing = parsed.reduce_only or all(leg.effect == "close" for leg in parsed.legs)
        if not closing and not self.bridge().cache.account_ready(name):
            raise ConnectorError(external.UNAVAILABLE, "SiomTrading Futures has not sent the full state of the account yet")

    @_forwarded
    def place_order(self, account_id: int, order: dict) -> dict[str, Any]:
        name, _ref, _mask = self._who(account_id)
        try:
            parsed, leg, qty = self._parsed(account_id, order)
        except ConnectorError as error:
            if error.code in (external.UNAVAILABLE, external.NOT_LISTED, external.NO_KEYS):
                raise
            return external.refused(error.code)
        self._needs_snapshot(name, parsed)
        body: dict[str, Any] = {"account": name, "instrument": leg.symbol, "side": leg.side, "type": parsed.type, "qty": _qty(qty), "tif": parsed.tif,
                                "client_tag": ("hk-" + (parsed.fingerprint or uuid.uuid4().hex))[:48]}
        for key, value in (("limit", parsed.limit_price), ("stop", parsed.stop_price), ("stop_loss", parsed.stop_loss), ("take_profit", parsed.take_profit),
                           ("stop_loss_dist", parsed.stop_loss_dist), ("take_profit_dist", parsed.take_profit_dist)):   # bug 1345: the AddOn places the exits at fill +/- the distance
            if value is not None:
                body[key] = float(value)
        return self._result(name, self.bridge().command("place", body))

    @_forwarded
    def replace_order(self, account_id: int, order_id: Any, order: dict) -> dict[str, Any]:
        """Replacing is placing a change: the new quantity and prices are those of the order after the same checks as `place_order` (one leg, the cut of a
        reduce-only order to the live position)."""
        name, _ref, _mask = self._who(account_id)
        key = self._order_key(order_id)
        try:
            parsed, _leg, qty = self._parsed(account_id, order)
        except ConnectorError as error:
            if error.code in (external.UNAVAILABLE, external.NOT_LISTED, external.NO_KEYS):
                raise
            return external.refused(error.code)
        self._needs_snapshot(name, parsed)
        body: dict[str, Any] = {"account": name, "order_id": key, "qty": _qty(qty)}
        for field, value in (("limit", parsed.limit_price), ("stop", parsed.stop_price)):
            if value is not None:
                body[field] = float(value)
        return self._result(name, self.bridge().command("modify", body), key)

    @_forwarded
    def cancel_order(self, account_id: int, order_id: Any) -> dict[str, Any]:
        name, _ref, _mask = self._who(account_id)
        key = self._order_key(order_id)
        answer = self.bridge().command("cancel", {"account": name, "order_id": key})
        if answer["t"] == "reject":
            if str(answer.get("code")) in ("bad_order", "unknown_account"):
                raise NotSupported("the order is not working")
            raise ConnectorError(str(answer.get("code") or external.UNAVAILABLE)[:64], "SiomTrading Futures refused to cancel the order")
        return {"order_id": key, "status": "CANCELED"}

    @_forwarded
    def flatten_position(self, account_id: int, contract_id: str) -> dict[str, Any]:
        """Close what the account holds in one instrument and cancel its working orders, with the own command of the AddOn (NinjaTrader's Flatten). The owner's close in the chat."""
        name, _ref, _mask = self._who(account_id)
        try:
            instrument = symbols.to_provider(contract_id, KIND)
        except Exception:                                                  # noqa: BLE001
            raise ConnectorError(external.NO_INSTRUMENT, "SiomTrading Futures does not carry that instrument") from None
        answer = self.bridge().command("flatten", {"account": name, "instrument": instrument})
        if answer["t"] == "reject":
            return external.refused(str(answer.get("code") or "rejected_by_broker")[:64])
        return {"order_id": None, "status": "FLATTENED"}

    def preview_order(self, account_id: int, order: dict) -> dict[str, Any]:
        raise NotSupported("SiomTrading Futures gives no preview of an order")
