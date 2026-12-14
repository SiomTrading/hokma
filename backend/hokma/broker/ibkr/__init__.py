"""The IBKR connector (SPEC-042): shares, ETFs, options and futures of an IBKR account, read and traded through IB Gateway on this same machine, by the one
session of Hokma (`hokma.broker.ibkr.session`; typed answers in `models.py`; the library behind the session is imported only by `_lib.py`).

Everything it reads comes from IBKR and is not worked out here: the balance (`NetLiquidation`, `TotalCashValue`, `BuyingPower`), the portfolio lines,
the orders of the connection (also the ones the owner put by hand) and their executions. A value IBKR did not give is None, never a made-up 0.

An order reaches IBKR only through `place_order`, `replace_order` and `cancel_order` of this class, which `hokma.exec.submit.dispatch` alone calls
(`preview_order` sends nothing: it is `whatIfOrder`). The connector never turns the orders switch on and does not decide whether an order may go out: the
prefilter and the guards of `hokma.exec` do. While the session is not live (Gateway closed, signed in to another account, connection lost) every order
call answers `unavailable` at once and nothing is queued for later.

The orders are ordinary ones: Market, Limit, Stop and Stop Limit, with a bracket (entry held with `transmit=False`, the exits with `parentId`, the last
one transmitting) or the two exits as an OCA pair, all delivered in one go: the exits live in the servers of IBKR, nothing depends on Hokma staying
alive. No algorithm, no condition, no adjustment: those fields do not exist in `records.OrderSpec`. The refusals carry a stable code `ibkr_<code>`, never
the text of IBKR; the ones that come from the order precautions of Gateway carry `ibkr_precaution`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import functools
import logging
import threading
import time
import weakref
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from hokma.broker import external
from hokma.broker.contract import NotSupported
from hokma.broker.external import ConnectorError, ExternalBroker, Neutral
from hokma.broker.ibkr import models
from hokma.broker.ibkr import records as rec
from hokma.broker.ibkr import session as sessions
from hokma.broker.ibkr import texts
from hokma.broker.types import Balance, Capabilities, Order, Position
from hokma.contracts.identity import parse_canonical
from hokma.db.timeutil import utcnow
from hokma.exec.money import ZERO

log = logging.getLogger("hokma.broker")

KIND = "ibkr"
FINGERPRINT_ENTRY = sessions.FINGERPRINT_ENTRY
CALL_SECONDS = 15.0              # a request of the connector to the session that never answers is `unavailable`
ACK_SECONDS = 5.0                # how long a new order waits for IBKR to take it before it is answered as working
ISSUE_GRACE = 0.3                # after an error about an order, how long its status event may still arrive
CANCEL_SECONDS = 5.0             # how long a cancellation waits for the cancelled status
SNAPSHOT_SECONDS = 5.0           # the first values of an account after its stream was asked for
REF_LENGTH = 44                  # of the `orderRef` of an order (the exits add three characters)
ORDER_ID_DIGITS = 19
_SEC_TYPES = {"equity": rec.EQUITY, "etf": rec.EQUITY, "option": rec.OPTION, "future": rec.FUTURE}
_ORDER_TYPES = {"market": "MKT", "limit": "LMT", "stop": "STP", "stop_limit": "STP LMT"}
_NOT_WORKING = "the order is not working"


# ----------------------------------------------------------------------------------------------------------------- the session


def _call(coroutine, timeout: float = CALL_SECONDS):
    """A coroutine of the session, from the thread of the caller. Anything that is not an answer is `unavailable` or a stable code."""
    return _run(sessions.get_session(), coroutine, timeout)


def _run(session: sessions.IbkrSession, coroutine, timeout: float):
    try:
        return session.run_blocking(coroutine, timeout)
    except sessions.Unavailable:
        state = session.status                                  # which of the reasons it was: a session that is not live, or a process with no socket of its own
        log.warning("ibkr call refused as not connected: state=%s code=%s live=%s shared=%s", state.state, state.code, session.is_live,
                    bool(getattr(session, "forwards_commands", False)))
        raise ConnectorError(external.UNAVAILABLE, "Interactive Brokers is not connected") from None
    except sessions.SessionError as error:
        raise ConnectorError(f"ibkr_{error.code}", "Interactive Brokers refused the call") from None
    except (TimeoutError, asyncio.TimeoutError):
        raise ConnectorError(external.UNAVAILABLE, "Interactive Brokers did not answer") from None
    except ValueError:
        raise ConnectorError(external.BAD_ORDER, "the order is not one Hokma can send") from None


def _command(method):
    """A command of the connector (preview, place, replace, cancel) needs the socket of IB Gateway, which only the server process has. In the process of the chat the
    session is the reader of the shared file: the command is handed to the server (`share.forward`) and the answer is the one the server's connector gave (bug 1325)."""
    @functools.wraps(method)
    def wrapper(self, *args):
        if getattr(sessions.get_session(), "forwards_commands", False):
            from hokma.broker.ibkr import share

            from hokma.backoffice import desk_owner

            context = desk_owner.current_context()
            return share.forward(method.__name__, args, context=context) if context is not None else share.forward(method.__name__, args)
        return method(self, *args)
    return wrapper


def _live() -> sessions.IbkrSession:
    session = sessions.get_session()
    if not session.is_live:
        raise ConnectorError(external.UNAVAILABLE, texts.order_not_connected())
    return session


class _Ledger:
    """What the session said about the executions of the day (each one once, with its commission when IBKR has sent it) and the references of the
    orders sent today: the memory of this connection. One per session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._orders: dict[int, rec.OrderRecord] = {}
        self._fills: dict[str, rec.FillRecord] = {}
        self._commissions: dict[str, Decimal | None] = {}
        self._sent: dict[str, str] = {}

    def on_order(self, order: rec.OrderRecord) -> None:
        with self._lock:
            self._orders[order.order_id] = order

    def orders(self, current: list[rec.OrderRecord]) -> list[rec.OrderRecord]:
        """The orders of the connection now, plus the ones it saw before a reconnection that IBKR no longer lists (an order that filled or was cancelled is
        not an open order any more: the book still has to find its executions)."""
        with self._lock:
            seen = dict(self._orders)
        seen.update({o.order_id: o for o in current})
        return list(seen.values())

    def on_fill(self, fill: rec.FillRecord) -> None:
        with self._lock:
            self._fills.setdefault(fill.exec_id, fill)

    def on_commission(self, report: rec.CommissionRecord) -> None:
        with self._lock:
            self._commissions[report.exec_id] = report.commission

    def executions(self, order_id: int) -> list[dict[str, Any]]:
        with self._lock:
            found = [(f, self._commissions.get(f.exec_id)) for f in self._fills.values() if f.order_id == order_id]
        return [item for item in (models.execution_item(f, c) for f, c in sorted(found, key=lambda x: (x[0].time_ms or 0, x[0].exec_id))) if item]

    def sent_today(self, ref: str) -> bool:
        with self._lock:
            return self._sent.get(ref) == _today()

    def remember(self, ref: str) -> None:
        with self._lock:
            self._sent[ref] = _today()


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


_ledgers: "weakref.WeakKeyDictionary[sessions.IbkrSession, _Ledger]" = weakref.WeakKeyDictionary()
_ledgers_lock = threading.Lock()


def ledger_of(session: sessions.IbkrSession) -> _Ledger:
    """The ledger of a session; the first time, it starts to listen and asks for the executions of the day it may have missed."""
    with _ledgers_lock:
        found = _ledgers.get(session)
        if found is not None:
            return found
        found = _ledgers[session] = _Ledger()
    session.add_order_listener(found.on_order)
    session.add_fill_listener(found.on_fill)
    session.add_commission_listener(found.on_commission)
    if session.is_live:
        try:
            session.run_blocking(session.refresh_executions(), CALL_SECONDS)
        except Exception:                                      # noqa: BLE001  (the day's executions come again at the next connection)
            log.info("ibkr executions of the day could not be asked for now")
    return found


def ensure_streams(session: sessions.IbkrSession, identifier: str) -> None:
    """Make sure the account, its P&L and the P&L of each position it holds are streamed (asked once: a second call changes nothing). IBKR streams the
    values of ONE account at a time: the first account asked is the one; another account is `ibkr_account_not_streamed`."""
    watched = session.watching_account()
    if watched is not None and watched != identifier:
        raise ConnectorError("ibkr_account_not_streamed", "Interactive Brokers streams one account at a time")
    held = {p.spec.con_id for p in session.positions(identifier) if p.position and p.spec.con_id}
    if watched is None or not session.watching_pnl(identifier) or held != session.watched_pnl_single(identifier):
        _run(session, _start_streams(session, identifier, held), CALL_SECONDS)       # the requests are made on the loop of the session
        if watched is None:
            _wait_for(lambda: bool(session.account_values(identifier)), SNAPSHOT_SECONDS)


async def _start_streams(session: sessions.IbkrSession, identifier: str, held: set[int]) -> None:
    if session.watching_account() is None:
        session.watch_account(identifier)
    if not session.watching_pnl(identifier):
        session.watch_pnl(identifier)
    streamed = session.watched_pnl_single(identifier)
    for con_id in held - streamed:
        session.watch_pnl_single(identifier, con_id)
    for con_id in streamed - held:
        session.unwatch_pnl_single(identifier, con_id)


def _wait_for(ready, seconds: float) -> bool:
    """The first snapshot of a stream that was just asked for (not a poll of data: it ends as soon as the snapshot is in)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ready():
            return True
        time.sleep(0.02)
    return ready()


def _order_id(value: Any) -> int:
    text = str(value)
    if isinstance(value, bool) or not text.isdigit() or not 1 <= len(text) <= ORDER_ID_DIGITS:
        raise ConnectorError(external.BAD_ORDER, "an IBKR order id is a number")
    return int(text)


def _issue_code(issue: rec.OrderIssue) -> str:
    """The stable code of an error about an order: the precautions of Gateway and a read-only API have words of their own."""
    if issue.kind == "precaution":
        return "ibkr_precaution"
    if issue.kind == "read_only":
        return "ibkr_read_only"
    return f"ibkr_{issue.code}"


@dataclass(frozen=True)
class _Plan:
    """What an order becomes: the instrument exactly as IBKR defines it, the orders of the group (the entry first) and what the entry is of."""
    spec: rec.ContractSpec
    orders: list[rec.OrderSpec]
    contract_id: str
    ref: str | None


class IbkrBroker(ExternalBroker):
    capabilities = Capabilities(accounts=True, reset=False, orders=True, positions=True)
    kind_name = "IBKR"
    key_entry = FINGERPRINT_ENTRY

    # ---- the session and who the account is ----

    def status(self) -> dict[str, str]:
        """`ok`, `wrong_account` (Gateway is signed in to another account) or `unavailable`. Nothing is sent."""
        state = sessions.get_session().status
        if state.state == "live":
            return {"status": "ok"}
        return {"status": "wrong_account" if state.code == sessions.WRONG_ACCOUNT else "unavailable"}

    def live_identifiers(self) -> list[str]:
        return _live().managed_accounts()

    def _who(self, id: int) -> tuple[str, str, models.Masker, str]:
        """(account_ref, mask, masker, identifier) of a local account, after proving it is one Gateway lists now."""
        identifiers = self.live_identifiers()
        position, identifier = self._match(id, identifiers)
        masker = models.Masker(identifiers)
        return f"A{position + 1}", self.mask_of(id) or models.mask_of(identifier), masker, identifier

    def _streams(self, identifier: str) -> sessions.IbkrSession:
        session = _live()
        ledger_of(session)
        ensure_streams(session, identifier)
        return session

    # ---- reads ----

    def balance(self, id: int) -> Balance:
        """Cash, equity and buying power as IBKR streams them; None (never a made-up 0) for what it did not give or while it cannot be read."""
        account = self.account(id)
        try:
            _ref, _mask, _masker, identifier = self._who(id)
            session = self._streams(identifier)
        except ConnectorError:
            log.info("ibkr balance not available")
            return Balance(cash=None, equity=None, currency=account.currency, as_of=utcnow())

        def value(tag: str) -> float | None:
            found = session.account_value(identifier, tag)
            return None if found is None else float(found)

        return Balance(cash=value("TotalCashValue"), equity=value("NetLiquidation"), currency=account.currency, as_of=utcnow(),
                       buying_power=value("BuyingPower"))

    def positions(self, account_id: int) -> list[Position]:
        ref, masked, masker, identifier = self._who(account_id)
        session = self._streams(identifier)
        out = []
        for record in session.positions(identifier):
            p = models.parse_position(record, masker, session.pnl_single(identifier, record.spec.con_id) if record.spec.con_id else None)
            if p is None or p.qty == 0:
                continue
            out.append(self._position(account_id, ref, masked, p))
        return out

    @staticmethod
    def _position(account_id: int, ref: str, masked: str, p: models.IbkrPosition) -> Position:
        return Position(account_id, p.symbol, float(p.qty), float(p.avg_price) if p.avg_price is not None else 0.0, asset_type=p.asset_class,
                        long_qty=float(max(p.qty, ZERO)), short_qty=float(max(-p.qty, ZERO)),
                        market_value=None if p.market_value is None else float(p.market_value),
                        day_pl=None if p.day_pnl is None else float(p.day_pnl),
                        open_pl=None if p.unrealized_pnl is None else float(p.unrealized_pnl),
                        multiplier=None if p.multiplier is None else float(p.multiplier), put_call=p.put_call, account_ref=ref, mask=masked,
                        contract_id=p.contract_id, data={"conid": p.conid, "symbol": p.symbol, "asset_class": p.asset_class, "qty": str(p.qty), **p.extra})

    @staticmethod
    def _order(account_id: int, ref: str, masked: str, o: models.IbkrOrder) -> Order:
        working = o.status == "WORKING"
        status = "PARTIALLY_FILLED" if o.partially_filled else o.status
        return Order(account_id, o.symbol, o.side, float(o.qty or ZERO), type=o.order_type, limit_price=None if o.price is None else float(o.price),
                     order_id=o.order_id, status=status, duration=o.tif, stop_price=None if o.stop_price is None else float(o.stop_price),
                     filled_qty=None if o.filled is None else float(o.filled), remaining_qty=None if o.remaining is None else float(o.remaining),
                     entered_at=o.entered_at, cancelable=working, editable=working, account_ref=ref, mask=masked, contract_id=o.contract_id,
                     data={"order_id": o.order_id, "conid": o.conid, "symbol": o.symbol, "side": o.side, "status": o.raw_status, **o.extra})

    def _listed(self, account_id: int) -> list[Order]:
        ref, masked, masker, identifier = self._who(account_id)
        session = self._streams(identifier)
        ledger = ledger_of(session)
        out = []
        for record in ledger.orders(session.orders()):
            if record.account != identifier:
                continue
            o = models.parse_order(record, masker, ledger.executions(record.order_id))
            if o is not None:
                out.append(self._order(account_id, ref, masked, o))
        return out

    def orders(self, account_id: int, status: str | None = None, *_ignored: Any, **_named: Any) -> list[Order]:
        """The orders of this connection for the account: the ones Hokma sent and the ones in IBKR when it connected, also those the owner put by hand.
        `status` is a filter on the words WORKING, PARTIALLY_FILLED, FILLED, CANCELED, REJECTED, EXPIRED."""
        found = self._listed(account_id)
        if status is None:
            return found
        if status not in ("WORKING", "PARTIALLY_FILLED", "FILLED", "CANCELED", "REJECTED", "EXPIRED"):
            raise ConnectorError(external.BAD_ORDER, "status is not valid")
        return [o for o in found if o.status == status]

    def get_order(self, account_id: int, order_id: Any) -> Order | None:
        key = str(_order_id(order_id))
        return next((o for o in self._listed(account_id) if o.order_id == key), None)

    # ---- the contract of a leg ----

    def _contract(self, leg: external.Leg, tick_size: Any) -> rec.ContractSpec:
        """The instrument of a leg exactly as IBKR defines it (`reqContractDetails`): ONE contract, or NO_INSTRUMENT. A future is always one month,
        never a continuous contract, and its multiplier and tick must be the ones of the contract sheet of Hokma (`ibkr_contract_mismatch`)."""
        parsed = parse_canonical(leg.contract_id)
        if leg.asset_type in ("equity", "etf"):
            ask = rec.ContractSpec(rec.EQUITY, leg.symbol)
        elif leg.asset_type == "option":
            if parsed.expiration is None or parsed.strike is None or parsed.put_call is None:
                raise ConnectorError(external.NO_INSTRUMENT, f"IBKR has no contract for {leg.contract_id}")
            ask = rec.ContractSpec(rec.OPTION, (parsed.underlying or "").replace(".", " "), expiry=f"{parsed.expiration:%Y%m%d}",
                                   strike=float(parsed.strike), right=parsed.put_call, multiplier=format(leg.multiplier.normalize(), "f"))
        elif leg.asset_type == "future":
            if parsed.expiration is None:
                raise ConnectorError(external.NO_INSTRUMENT, "a futures order needs its contract month")
            ask = rec.ContractSpec(rec.FUTURE, parsed.root or "", expiry=f"{parsed.expiration:%Y%m}")
        else:
            raise ConnectorError(external.NO_INSTRUMENT, "IBKR trades shares, ETFs, options and futures")
        found = _call(_details(ask))
        matches = [i for i in found if i.spec.symbol == ask.symbol and i.spec.con_id and (ask.kind != rec.FUTURE or (i.spec.expiry or "").startswith(ask.expiry or ""))]
        if len(matches) != 1:
            raise ConnectorError(external.NO_INSTRUMENT, f"IBKR has no single contract for {leg.contract_id}")
        info = matches[0]
        if leg.asset_type == "future":
            tick = None if tick_size in (None, "") else _decimal(tick_size)
            if info.multiplier != leg.multiplier or (tick is not None and info.min_tick != tick):
                raise ConnectorError("ibkr_contract_mismatch", "the contract of IBKR is not the one of the contract sheet")
        return info.spec

    # ---- orders: only through these four, called only by hokma.exec.submit.dispatch ----

    def _plan(self, account_id: int, identifier: str, order: Any, neutral: Neutral, *, with_ref: bool) -> _Plan:
        """The orders of one request. Refuses, with its reason, what IBKR cannot do (it never cuts an order)."""
        leg = external.single_leg(neutral, "IBKR")
        if leg.asset_type not in _SEC_TYPES:
            raise ConnectorError(external.NO_INSTRUMENT, "IBKR trades shares, ETFs, options and futures")
        qty = leg.qty
        if neutral.reduce_only:
            held = {p.contract_id: Decimal(repr(p.qty)) for p in self.positions(account_id) if p.contract_id}
            qty = external.reduce_legs(neutral.legs, lambda cid: held.get(cid, ZERO))[0].qty
        qty = models.plain(qty)
        spec = self._contract(leg, (order.get("legs") or [{}])[0].get("tick_size"))
        side = "BUY" if leg.side == "buy" else "SELL"
        exit_side = "SELL" if side == "BUY" else "BUY"
        tif = "DAY" if neutral.tif == "day" else "GTC"
        ref = ("hk-" + neutral.fingerprint)[:REF_LENGTH] if with_ref and neutral.fingerprint else None
        bracket = neutral.stop_loss is not None or neutral.take_profit is not None
        entry = rec.OrderSpec(side, qty, _ORDER_TYPES[neutral.type], limit_price=neutral.limit_price if neutral.type in ("limit", "stop_limit") else None,
                              stop_price=neutral.stop_price if neutral.type in ("stop", "stop_limit") else None, tif=tif, account=identifier,
                              order_ref=ref, transmit=not bracket)
        orders = [entry]
        if bracket:
            group = (ref or f"hk-{time.time_ns()}") + ":oca"
            both = neutral.stop_loss is not None and neutral.take_profit is not None
            exits = []
            if neutral.stop_loss is not None:
                exits.append(("sl", rec.OrderSpec(exit_side, qty, "STP", stop_price=neutral.stop_loss, tif="GTC", account=identifier, parent_index=0)))
            if neutral.take_profit is not None:
                exits.append(("tp", rec.OrderSpec(exit_side, qty, "LMT", limit_price=neutral.take_profit, tif="GTC", account=identifier, parent_index=0)))
            for n, (name, item) in enumerate(exits):
                orders.append(dataclasses.replace(item, order_ref=None if ref is None else f"{ref}:{name}", transmit=n == len(exits) - 1,
                                                  oca_group=group if both else None))
        return _Plan(spec, orders, leg.contract_id, ref)

    @_command
    def place_order(self, account_id: int, order: dict) -> dict[str, Any]:
        session = _live()
        try:
            neutral = external.parse_order(order, "ibkr")
            _ref, _masked, _masker, identifier = self._who(account_id)
            plan = self._plan(account_id, identifier, order, neutral, with_ref=True)
            ledger = ledger_of(session)
            if plan.ref is not None and (ledger.sent_today(plan.ref) or self._duplicate(session, plan.ref)):
                return external.refused("ibkr_duplicate_order")
        except ConnectorError as error:
            if error.code in (external.UNAVAILABLE, external.NOT_LISTED):
                raise
            return external.refused(error.code)
        ids, issues, records = _call(_submit(session, plan), CALL_SECONDS + ACK_SECONDS)
        if issues and not all(r is not None and r.status in models.ALIVE for r in records):
            _call(_cancel_group(session, ids))                  # nothing of a refused group stays working (an exit without its entry, an entry without its exits)
            return external.refused(_issue_code(issues[min(issues)]))
        parent = records[0]
        if parent is not None and models.status_word(parent.status) in ("REJECTED", "CANCELED"):
            return external.refused("ibkr_rejected")
        if plan.ref is not None:
            ledger.remember(plan.ref)
        return self._result(str(ids[0]), parent)

    @staticmethod
    def _duplicate(session: sessions.IbkrSession, ref: str) -> bool:
        return any(o.order_ref == ref and o.status not in ("Cancelled", "ApiCancelled", "Inactive") for o in session.orders())

    @staticmethod
    def _result(order_id: str, record: rec.OrderRecord | None) -> dict[str, Any]:
        """What `place_order` and `replace_order` answer: the status IBKR gave (an order not yet confirmed is working: its status comes by the sync)."""
        if record is None or record.status in models.PENDING:
            return external.answer(order_id, "WORKING")
        word = models.status_word(record.status)
        if word == "WORKING" and record.filled and record.filled > 0:
            word = "PARTIALLY_FILLED"
        return external.answer(order_id, word, filled=None if record.filled is None else models.plain(record.filled),
                               avg=record.avg_fill_price if record.filled else None)

    @_command
    def replace_order(self, account_id: int, order_id: Any, order: dict) -> dict[str, Any]:
        """Replacing an order is placing one: the new order is built by `_plan`, the same function as `place_order` (one leg, the cut of a reduce-only
        order to the live position), and the change carries the quantity, prices and time in force of THAT request. IBKR changes the order in place
        (same id); a different instrument, side or type is refused, and so are exits: they are not part of a change."""
        session = _live()
        key = _order_id(order_id)
        try:
            neutral = external.parse_order(order, "ibkr")
            _ref, _masked, _masker, identifier = self._who(account_id)
            plan = self._plan(account_id, identifier, order, neutral, with_ref=False)
            current = session.order(key)
            if current is None or current.account != identifier:
                raise NotSupported(_NOT_WORKING)
            if len(plan.orders) != 1:
                raise ConnectorError(external.UNSUPPORTED, "a change does not take stop loss or take profit")
            new = plan.orders[0]
            if current.spec.con_id != plan.spec.con_id or current.action != new.action or current.order_type != new.order_type:
                raise ConnectorError(external.UNSUPPORTED, "a change keeps the instrument, side and type of the order")
        except ConnectorError as error:
            if error.code in (external.UNAVAILABLE, external.NOT_LISTED):
                raise
            return external.refused(error.code)
        changed, done = _call(_modify(session, key, new), CALL_SECONDS + ACK_SECONDS)
        if not changed:
            raise NotSupported(_NOT_WORKING)
        return self._result(str(key), done)

    @_command
    def cancel_order(self, account_id: int, order_id: Any) -> dict[str, Any]:
        session = _live()
        key = _order_id(order_id)
        _ref, _masked, _masker, identifier = self._who(account_id)
        current = session.order(key)
        if current is None or current.account != identifier or not _call(session.cancel_order(key)):
            raise NotSupported(_NOT_WORKING)
        done = _call(session.wait_order(key, lambda o: o.status in models.FINAL, CANCEL_SECONDS), CALL_SECONDS + CANCEL_SECONDS)
        if done is not None and models.status_word(done.status) == "FILLED":
            raise NotSupported(_NOT_WORKING)
        if done is None or models.status_word(done.status) != "CANCELED":
            raise ConnectorError("ibkr_cancel_timeout", "Interactive Brokers did not confirm the cancellation")
        return {"order_id": str(key), "status": "CANCELED"}

    @_command
    def preview_order(self, account_id: int, order: dict) -> dict[str, Any]:
        """What IBKR says the order would do to the margin and cost in commission (`whatIfOrder`). Nothing is sent as an order."""
        session = _live()
        neutral = external.parse_order(order, "ibkr")
        _ref, _masked, _masker, identifier = self._who(account_id)
        plan = self._plan(account_id, identifier, order, neutral, with_ref=False)
        state = _call(session.what_if(plan.spec, plan.orders[0]))

        def number(value: Decimal | None) -> float | None:
            return None if value is None else float(value)

        return {"orderStrategy": {"orderBalance": {"orderValue": None, "projectedCommission": number(state.commission)}},
                "initMarginChange": number(state.init_margin_change), "maintMarginChange": number(state.maint_margin_change),
                "equityWithLoanChange": number(state.equity_with_loan_change), "warning": state.warning, "unpriced": []}


# ------------------------------------------------------------------------------------------------ coroutines of the session


async def _details(spec: rec.ContractSpec) -> list[rec.ContractInfo]:
    return await sessions.get_session().contract_details(spec)


async def _submit(session: sessions.IbkrSession, plan: _Plan) -> tuple[list[int], dict[int, rec.OrderIssue], list[rec.OrderRecord | None]]:
    """Send the group and wait, without polling, until IBKR took every order of it, or said why not, or ACK_SECONDS passed."""
    issues: dict[int, rec.OrderIssue] = {}
    changed = asyncio.Event()
    mine: set[int] = set()

    def on_issue(issue: rec.OrderIssue) -> None:
        if not mine or issue.order_id in mine:
            issues.setdefault(issue.order_id, issue)
            changed.set()

    removers = [session.add_issue_listener(on_issue), session.add_order_listener(lambda order: changed.set())]
    try:
        ids = await session.place_orders(plan.spec, plan.orders)
        mine.update(ids)
        loop = asyncio.get_running_loop()
        deadline, told = loop.time() + ACK_SECONDS, None
        for found in list(issues.values()):
            if found.order_id not in mine:
                del issues[found.order_id]
        while True:
            records = [session.order(i) for i in ids]
            told = told if told is not None else (loop.time() if issues else None)
            if all(r is not None and r.status not in models.PENDING for r in records):
                break
            limit = deadline if told is None else min(deadline, told + ISSUE_GRACE)
            if loop.time() >= limit:
                break
            changed.clear()
            try:
                await asyncio.wait_for(changed.wait(), limit - loop.time())
            except (TimeoutError, asyncio.TimeoutError):
                pass
        return ids, issues, [session.order(i) for i in ids]
    finally:
        for remove in removers:
            remove()


async def _modify(session: sessions.IbkrSession, order_id: int, new: rec.OrderSpec) -> tuple[bool, rec.OrderRecord | None]:
    """Change the order in place and wait, without polling, for the next event of that order: IBKR repeating it (its answer to the change)."""
    echoed: asyncio.Future = asyncio.get_running_loop().create_future()

    def hear(order: rec.OrderRecord) -> None:
        if order.order_id == order_id and not echoed.done():
            echoed.set_result(order)

    remove = session.add_order_listener(hear)
    try:
        if not await session.modify_order(order_id, quantity=new.quantity, limit_price=new.limit_price, stop_price=new.stop_price, tif=new.tif):
            return False, None
        try:
            return True, await asyncio.wait_for(echoed, ACK_SECONDS)
        except (TimeoutError, asyncio.TimeoutError):
            return True, session.order(order_id)
    finally:
        remove()


async def _cancel_group(session: sessions.IbkrSession, ids: list[int]) -> None:
    for order_id in ids:
        try:
            await session.cancel_order(order_id)
        except sessions.Unavailable:
            return


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except Exception:                                          # noqa: BLE001
        return None


def sync_accounts(db=None) -> list[int]:
    """Gateway is signed in: make sure the broker row and one local account per IBKR account exist (see `external.sync_accounts`). Needs the live session:
    the accounts are the ones Gateway lists. The first account is also streamed (balance, positions, P&L), and its net liquidation is the capital it opens with."""
    from hokma.db import get_database

    session = sessions.get_session()
    if not session.is_live:
        raise ConnectorError(external.UNAVAILABLE, "Interactive Brokers is not connected: open IB Gateway first")
    identifiers = session.managed_accounts()
    equity = None
    try:
        ledger_of(session)
        if identifiers:
            ensure_streams(session, identifiers[0])
            equity = session.account_value(identifiers[0], "NetLiquidation")
    except Exception as exc:                                    # noqa: BLE001  (the streams are not what makes the row: the broker and its account exist anyway, with no equity yet)
        log.info("ibkr streams were not started while the accounts were opened: %s", type(exc).__name__)
        equity = None
    listing = [{"identifier": i, "nick": None, "equity": equity if n == 0 else None} for n, i in enumerate(identifiers)]
    return external.sync_accounts(KIND, listing, key_entry=FINGERPRINT_ENTRY, db=db or get_database())
