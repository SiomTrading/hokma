"""The orders of the owner in the chat on an account, with no desk (task 3783, Hokma 1.8.17).

The owner writes "buy 1 MNQ on Sim101 with a stop at X and a target at Y" and the order goes out as his, in any account he connected, even one that no desk uses.
It is the same road as every other order: the neutral order of an outside broker (`hokma.broker.external`), `hokma.exec.submit.dispatch`, the connector of the broker
(for SiomTrading Futures, `hokma.broker.ninjatrader` and the AddOn). What is different is what is asked first: only the orders switch of the broker and the state of
the account. The limits of a desk are about the orders of its agents and do not apply here. Hokma works out the contract (the front month of a future) and the
protection goes in the same order: the AddOn places the stop and the target as an OCO when the entry fills.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from hokma.broker import external, rules
from hokma.broker.service import BrokerError, _account, _db, orders_enabled
from hokma.broker.external import ConnectorError
from hokma.contracts import discipline, symbols
from hokma.contracts.identity import NoContract, canonical_id, parse_canonical
from hokma.db import Database
from hokma.exec import submit as exec_submit
from hokma.exec.money import MoneyError, dec, text as dtext

log = logging.getLogger("hokma.broker")

ROLL_DAYS = 8                       # NinjaTrader rolls a future to the next month this many days before the last day of trading
KINDS = tuple(external.CONNECTORS) + ("sim",)
_TYPES = ("market", "limit", "stop", "stop_limit")


def _error(code: str, text: str, status: int = 409) -> BrokerError:
    return BrokerError(code, status, text=text)


def _reason(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(text) <= 2000:
        return "order of the owner in the chat"
    return text


# ------------------------------------------------------------------------------------------------------------------ the contract

def front_future(root: str, today: Any = None) -> str:
    """The canonical id of the front month of a future root: the first listed month whose roll day (ROLL_DAYS before its last day of trading) has not passed."""
    import datetime as dt

    from hokma.contracts import expiry

    day = today or dt.datetime.now(dt.UTC).date()
    rule = expiry.rules(root)
    for month in expiry.listed_months(root, day.replace(day=1), (day.replace(day=1) + dt.timedelta(days=500))):
        if day < rule.expiry(month.year, month.month).day - dt.timedelta(days=ROLL_DAYS):
            return _future_id(root, month)
    raise NoContract(root, "no listed month ahead")


def _future_id(root: str, month: Any) -> str:
    from hokma.contracts.identity import Parsed

    return canonical_id(Parsed("future", root=root, expiration=month))


def contract_of(symbol: Any, held: list[Any] | None = None) -> str:
    """The canonical contract id of what the owner wrote: a canonical id (FUT:NQ:2026-12), the name NinjaTrader gives it (MNQ 03-27), a share or ETF (SPY), or a bare
    future root (MNQ). A bare root is the contract the account already holds in that root, else the front month."""
    if not isinstance(symbol, str) or not symbol.strip():
        raise _error("bad_order", "symbol is required, for example MNQ, NQ, SPY or MNQ 03-27", 422)
    text = symbol.strip().upper()
    try:
        if ":" in text:
            parsed = parse_canonical(text)
            from hokma.contracts import expiry as _expiry

            _expiry.check_listed(canonical_id(parsed))
            return canonical_id(parsed)
        from hokma.contracts import expiry

        if " " in text:                                                  # the name NinjaTrader gives a contract: "MNQ 03-27"
            named = symbols.from_provider("ninjatrader", text)
            expiry.check_listed(named)                                   # a month the root does not list (MNQ 01-27) is refused, never sent
            return named
        if text in expiry.roots():
            for position in held or []:
                cid = getattr(position, "contract_id", None)
                if cid and cid.startswith(f"FUT:{text}:"):
                    return cid
            return front_future(text)
        return symbols.from_provider("ninjatrader", text)
    except NoContract as exc:
        raise _error("no_instrument", f"{text[:40]} is not an instrument Hokma knows: {exc}"[:300], 422) from None


def _tick_round(value: Any, tick: Decimal | None, what: str) -> Decimal | None:
    if value is None:
        return None
    try:
        out = dec(value, what)
    except MoneyError as exc:
        raise _error("bad_order", f"{what}: {exc}", 422) from None
    if out <= 0:
        raise _error("bad_order", f"{what} must be above zero", 422)
    if tick:
        out = (out / tick).quantize(Decimal(1), rounding=ROUND_HALF_UP) * tick
    return out


# ---------------------------------------------------------------------------------------------------------------------- the account

def _open(u: Any, account_id: Any):
    """(broker, account) of an account the owner named, after the gate: a broker that takes orders, its switch on, the account active. The broker holds the unit `u`."""
    if isinstance(account_id, bool) or not isinstance(account_id, int):
        raise _error("bad_order", "account_id is the id of the account (see broker_list)", 422)
    broker, account = _account(u, account_id)
    if broker.kind not in KINDS:
        raise _error("not_supported", "this broker takes its orders in a desk (order_place with a desk_id); this tool is for SiomTrading Futures, Alpaca, IBKR and crypto accounts")
    trading = account.status == "active" and broker.capabilities.orders
    refusal = rules.gate(orders_enabled(broker.row), "active", trading, "ok")
    if refusal is not None:
        raise _error(refusal["code"], refusal["why"])
    return broker, account


def _held(broker: Any, account_id: int) -> list[Any]:
    try:
        return list(broker.positions(account_id))
    except Exception:                                                   # noqa: BLE001  (a read that fails never stops the order: the front month is used)
        return []


def _sheet(cid: str) -> Any:
    try:
        sheets = discipline.load_sheets([cid])
        sheet = sheets.get(cid)
        if sheet is None:
            raise discipline.DisciplineError("no_contract", f"no contract sheet for {cid}")
        discipline.check_sheet(sheet, cid)
        return sheet
    except discipline.DisciplineError as exc:
        raise _error(exc.code, exc.why, 422) from None


def _neutral(cid: str, sheet: Any, *, side: str, qty: Any, effect: str, order_type: str, tif: str, limit: Any, stop: Any, stop_loss: Any, take_profit: Any,
             reduce_only: bool) -> dict[str, Any]:
    if side not in ("buy", "sell"):
        raise _error("bad_order", "side must be buy or sell", 422)
    if order_type not in _TYPES:
        raise _error("bad_order", f"order_type must be one of {', '.join(_TYPES)}", 422)
    if tif not in ("day", "gtc"):
        raise _error("bad_order", "tif must be day or gtc", 422)
    try:
        amount = dec(qty, "qty")
    except MoneyError as exc:
        raise _error("bad_order", f"qty: {exc}", 422) from None
    if amount <= 0:
        raise _error("bad_order", "qty must be above zero", 422)
    tick = sheet.tick_size
    limit_p, stop_p = _tick_round(limit, tick, "limit_price"), _tick_round(stop, tick, "stop_price")
    sl, tp = _tick_round(stop_loss, tick, "stop_loss"), _tick_round(take_profit, tick, "take_profit")
    if sl is not None and tp is not None and ((side == "buy" and not sl < tp) or (side == "sell" and not sl > tp)):
        raise _error("bad_order", f"for a {side} the stop_loss is {'below' if side == 'buy' else 'above'} the take_profit", 422)
    if order_type == "market" and (limit_p is not None or stop_p is not None):
        raise _error("bad_order", "a market order has no limit_price or stop_price", 422)
    order: dict[str, Any] = {"fingerprint": uuid.uuid4().hex, "type": order_type, "tif": tif, "reduce_only": reduce_only,
                             "legs": [{"contract_id": cid, "side": side, "effect": effect, "qty": dtext(amount), "multiplier": dtext(sheet.multiplier),
                                       "tick_size": dtext(tick) if tick else "0.01", "asset_type": sheet.asset_type}]}
    for key, value in (("limit_price", limit_p), ("stop_price", stop_p), ("stop_loss", sl), ("take_profit", tp)):
        if value is not None:
            order[key] = dtext(value)
    return order


@dataclass(slots=True)
class _Attempt:
    """One attempt of the owner: what was asked and what the broker answered. It is written to the order log after the unit of the broker is closed."""
    broker_kind: str
    account_id: int
    action: str
    order: Any
    order_id: Any
    reason: str
    who: Any
    sent: dict | None = None
    status: int | None = None
    failure: BrokerError | None = None


def _dispatch(broker: Any, account: Any, action: str, order: Any, order_id: Any, who: Any, reason: str) -> _Attempt:
    """The one send: under the lock of the account, through `exec.submit.dispatch`. A refusal of the broker is kept in the attempt, never lost."""
    attempt = _Attempt(broker.kind, account.id, action, order, order_id, reason, who)
    context = {"desk_id": None, "strategy_key": None, "by_owner": True, "agent": getattr(who, "agent", None), "order": order, "order_id": order_id}
    try:
        if action in ("place", "replace"):
            external.parse_order(order, broker.kind if broker.kind in symbols.PROVIDERS else "ninjatrader")        # the reason of a bad order comes out before the broker is called
        with exec_submit.account_lock(account.id):
            if action == "flatten":                                     # the own command of NinjaTrader: it closes the position and cancels the working orders of the instrument
                from hokma.backoffice import desk_owner

                with desk_owner.placing(None, None, context=context):
                    attempt.sent, attempt.status = broker.flatten_position(account.id, order), 200
            else:
                attempt.sent, attempt.status, _word = exec_submit.dispatch(broker, account.id, action, order, order_id, owner=(None, None), context=context)
    except ConnectorError as exc:
        attempt.failure = _error(exc.code, str(exc.detail or exc)[:300])
    except Exception as exc:                                            # noqa: BLE001  (NotSupported and the rest: the words of the connector)
        attempt.failure = _error(str(getattr(exc, "code", "") or "rejected")[:64], str(exc)[:300])
    word = str((attempt.sent or {}).get("status") or "").upper()
    if attempt.failure is None and word in ("REJECTED", "EXPIRED"):
        attempt.failure = _error("rejected", str((attempt.sent or {}).get("reason") or word.lower()))
    return attempt


def _finish(database: Database, attempt: _Attempt, *, raises: bool = True) -> dict[str, Any]:
    """Write the attempt to the order log (with no desk) and return the answer, or raise the refusal. An order that left is never lost to a failed record."""
    sent, failure = attempt.sent or {}, attempt.failure
    try:
        with database.write() as u:
            flat = attempt.action == "flatten"
            u.broker.record_order(broker_kind=attempt.broker_kind, action="place" if flat else attempt.action, desk_id=None, account_id=attempt.account_id,
                                  agent_slug=getattr(attempt.who, "agent", None), conversation_id=getattr(attempt.who, "conversation_id", None),
                                  task_id=getattr(attempt.who, "task_id", None), reason=attempt.reason, request={"flatten": attempt.order} if flat else attempt.order,
                                  rule_result="refused" if failure else "auto", rule_why=failure.message[:4000] if failure else None,
                                  approved_by=None if failure else "owner", http_status=attempt.status,
                                  broker_order_id=None if sent.get("order_id") is None else str(sent["order_id"])[:64],
                                  replaces_order_id=None if attempt.action == "place" or attempt.order_id is None else str(attempt.order_id)[:64],
                                  response={k: v for k, v in sent.items() if k in ("order_id", "status", "filled_qty", "avg_price", "reason")})
    except Exception:                                                   # noqa: BLE001
        log.error("an order of the owner was handled but its record could not be written (%s)", attempt.action)
    if failure is not None:
        if raises:
            raise failure
        return {"status": "refused", "why": failure.message}
    return {"status": {"place": "sent", "replace": "replaced", "cancel": "canceled", "flatten": "closed"}[attempt.action], "order_id": sent.get("order_id"),
            "broker_status": sent.get("status"), "filled_qty": sent.get("filled_qty"), "avg_price": sent.get("avg_price"), "approved_by": "owner"}


# ------------------------------------------------------------------------------------------------------------------------ the tools

def place(account_id: Any, symbol: Any, side: Any, qty: Any, *, order_type: str = "market", limit_price: Any = None, stop_price: Any = None,
          stop_loss: Any = None, take_profit: Any = None, tif: str | None = None, reduce_only: bool = False, reason: Any = None, who: Any = None,
          db: Database | None = None) -> dict[str, Any]:
    """An entry (or any order) of the owner on an account. A stop_loss and a take_profit go in the same order and the broker places them as an OCO when the entry fills."""
    database = _db(db)
    with database.read() as u:
        broker, account = _open(u, account_id)
        cid = contract_of(symbol, _held(broker, account.id))
        sheet = _sheet(cid)
        neutral = _neutral(cid, sheet, side=side, qty=qty, effect="close" if reduce_only else "open", order_type=order_type,
                           tif=tif or ("day" if order_type == "market" else "gtc"), limit=limit_price, stop=stop_price, stop_loss=stop_loss,
                           take_profit=take_profit, reduce_only=bool(reduce_only))
        attempt = _dispatch(broker, account, "place", neutral, None, who, _reason(reason))
        kind = broker.kind
    out = _finish(database, attempt)
    return {**out, "contract_id": cid, "instrument": symbols.to_provider(cid, "ninjatrader") if kind == "ninjatrader" else cid,
            "side": side, "qty": neutral["legs"][0]["qty"], "type": order_type, "stop_loss": neutral.get("stop_loss"), "take_profit": neutral.get("take_profit")}


def replace(account_id: Any, order_id: Any, *, qty: Any = None, limit_price: Any = None, stop_price: Any = None, reason: Any = None, who: Any = None,
            db: Database | None = None) -> dict[str, Any]:
    """Change an order that is working (move a stop: stop_price; move a limit: limit_price; the quantity: qty). The rest of the order stays as it is."""
    database = _db(db)
    with database.read() as u:
        broker, account = _open(u, account_id)
        current = broker.get_order(account.id, order_id)
        if current is None:
            raise _error("order_not_found", "that order is not working in the account", 404)
        if current.editable is not True:
            raise _error("not_editable", "that order can no longer be changed", 409)
        cid = current.contract_id
        if not cid:
            raise _error("not_editable", "Hokma cannot tell the contract of that order", 409)
        side = "buy" if str(current.side).lower().startswith("b") else "sell"
        sheet = _sheet(cid)
        kind = str(current.type or "market").lower()
        neutral = _neutral(cid, sheet, side=side, qty=qty if qty is not None else current.qty, effect="open", order_type=kind if kind in _TYPES else "market",
                           tif="gtc" if str(current.duration or "").lower() == "gtc" else "day",
                           limit=limit_price if limit_price is not None else current.limit_price, stop=stop_price if stop_price is not None else current.stop_price,
                           stop_loss=None, take_profit=None, reduce_only=False)
        attempt = _dispatch(broker, account, "replace", neutral, order_id, who, _reason(reason))
    return {**_finish(database, attempt), "contract_id": cid, "replaces_order_id": str(order_id)}


def cancel(account_id: Any, order_id: Any, *, reason: Any = None, who: Any = None, db: Database | None = None) -> dict[str, Any]:
    database = _db(db)
    with database.read() as u:
        broker, account = _open(u, account_id)
        attempt = _dispatch(broker, account, "cancel", None, order_id, who, _reason(reason))
    return {**_finish(database, attempt), "order_id": str(order_id)}


def close_position(account_id: Any, symbol: Any, *, qty: Any = None, reason: Any = None, who: Any = None, db: Database | None = None) -> dict[str, Any]:
    """Close what the account holds in an instrument. The whole position goes with the own command of NinjaTrader (Flatten: it closes and cancels the working orders of the
    instrument, its stop and its target). A part (`qty`), or a broker with no such command, cancels the working orders of the instrument and sends a market order in the other
    side, reduce only. With nothing held it says so and sends nothing."""
    database = _db(db)
    attempts: list[_Attempt] = []
    with database.read() as u:
        broker, account = _open(u, account_id)
        held = _held(broker, account.id)
        cid = contract_of(symbol, held)
        mine = [p for p in held if getattr(p, "contract_id", None) == cid and abs(float(getattr(p, "qty", 0) or 0)) > 0]
        if not mine:
            raise _error("nothing_to_close", f"the account holds no position in {str(symbol)[:40]}", 409)
        position = mine[0]
        size = abs(Decimal(repr(float(position.qty))))
        try:
            amount = size if qty is None else min(size, dec(qty, "qty"))
        except MoneyError as exc:
            raise _error("bad_order", f"qty: {exc}", 422) from None
        reason_text = _reason(reason)
        if amount == size and hasattr(broker, "flatten_position"):
            closing = _dispatch(broker, account, "flatten", cid, None, who, reason_text)
            closed_qty = dtext(size)
        else:
            try:
                for order in broker.orders(account.id):
                    if getattr(order, "contract_id", None) == cid and order.order_id and order.cancelable:
                        attempts.append(_dispatch(broker, account, "cancel", None, order.order_id, who, reason_text))
            except Exception:                                           # noqa: BLE001  (the close goes on)
                log.info("the working orders could not be read before the close")
            sheet = _sheet(cid)
            neutral = _neutral(cid, sheet, side="sell" if float(position.qty) > 0 else "buy", qty=amount, effect="close", order_type="market", tif="day",
                               limit=None, stop=None, stop_loss=None, take_profit=None, reduce_only=True)
            closing = _dispatch(broker, account, "place", neutral, None, who, reason_text)
            closed_qty = neutral["legs"][0]["qty"]
    canceled = [str(a.order_id) for a in attempts if a.failure is None]
    for a in attempts:
        _finish(database, a, raises=False)
    out = {**_finish(database, closing), "contract_id": cid, "closed_qty": closed_qty, "canceled_orders": canceled}
    if canceled:
        out["warning"] = "the stop and the target of this instrument were canceled and the rest of the position has none: tell the owner and place a new stop if he wants one"
    return out


def positions(account_id: Any, db: Database | None = None) -> dict[str, Any]:
    """What the account holds and its working orders (read only)."""
    database = _db(db)
    if isinstance(account_id, bool) or not isinstance(account_id, int):
        raise _error("bad_order", "account_id is the id of the account (see broker_list)", 422)
    with database.read() as u:
        broker, account = _account(u, account_id)
        if not broker.capabilities.positions:
            raise _error("not_supported", "this account reports no positions")
        try:
            found = broker.positions(account.id)
            open_orders = broker.orders(account.id) if broker.capabilities.orders else []
        except ConnectorError as exc:
            raise _error(exc.code, str(exc.detail or exc)[:300]) from None
        return {"account_id": account.id, "broker": broker.kind,
                "positions": [{"symbol": p.symbol, "contract_id": p.contract_id, "qty": p.qty, "average_price": p.avg_price, "open_pnl": p.open_pl} for p in found],
                "working_orders": [{"order_id": o.order_id, "symbol": o.symbol, "side": o.side, "qty": o.qty, "type": o.type, "limit_price": o.limit_price,
                                    "stop_price": o.stop_price, "status": o.status} for o in open_orders]}
