"""The one file that imports `ib_async` (the library that speaks the API of TWS over a socket). Everything above it (`session.py`, the
adapters, the connector) sees only the plain records of `records.py`: no library object leaves this file.

`Link` is ONE connection to IB Gateway with its caches. `IbkrSession` creates a new `Link` for every connection attempt, so a
reconnection starts from clean caches and the session replays what it wants. This file never logs: the session does, and only call
kinds, codes and milliseconds. A value IBKR does not give is None.
"""
import importlib
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from ib_async import IB, Contract, IBDefaults, Order
from ib_async import _pb_msgids as msgids
from ib_async.ib import StartupFetchNONE

from hokma.broker.ibkr import records as rec

PROTOBUF_MSG_ID = msgids.PROTOBUF_MSG_ID
LIBRARY_LOGGERS = ("ib_async", "ib_async.client", "ib_async.wrapper", "ib_async.ib", "ib_async.Decoder", "ib_async.requests")

_SEC = {rec.EQUITY: "STK", rec.OPTION: "OPT", rec.FUTURE: "FUT"}
_KIND = {value: key for key, value in _SEC.items()}
_UNSET_LIMIT = 1e300                                     # IBKR's "no value" is the largest double
PRECAUTION_CODES = frozenset({109, 163, 399, 404})       # price out of range, held for the order precautions (see PROTOCOL.md)
CANCEL_REFUSED_CODES = frozenset({161, 10147, 10148})
READ_ONLY_CODES = frozenset({321})                       # unverified alone: only counted as read_only on an order (see PROTOCOL.md)


def wire_class(name: str):
    """A protobuf message class of the wire format by its name (`TickPrice`, `PlaceOrderRequest`, ...). For the fake Gateway of the tests."""
    return getattr(importlib.import_module(f"ib_async._pb.{name}_pb2"), name)


def wire_ids():
    """The canonical message ids of the requests (`REQ_MKT_DATA`, ...). For the fake Gateway of the tests."""
    return msgids


# ---------------------------------------------------------------------------------------------------------------- conversions


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, InvalidOperation):
        return None
    return None if math.isnan(number) or abs(number) >= _UNSET_LIMIT else number


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return None if number.is_nan() or not number.is_finite() or abs(number) >= Decimal(str(_UNSET_LIMIT)) else number


def _ms(moment: Any) -> int | None:
    if isinstance(moment, datetime):
        stamp = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
        return int(stamp.timestamp() * 1000)
    if isinstance(moment, date):
        return int(datetime(moment.year, moment.month, moment.day, tzinfo=timezone.utc).timestamp() * 1000)
    return None


def _text(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def to_contract(spec: rec.ContractSpec) -> Contract:
    sec = _SEC.get(spec.kind)
    if sec is None:
        raise ValueError("unknown instrument kind")
    exchange = spec.exchange if spec.exchange is not None else ("SMART" if spec.kind != rec.FUTURE else "")
    return Contract(secType=sec, conId=int(spec.con_id or 0), symbol=spec.symbol, exchange=exchange, currency=spec.currency,
                    lastTradeDateOrContractMonth=spec.expiry or "", strike=float(spec.strike or 0.0), right=spec.right or "",
                    multiplier=spec.multiplier or "", tradingClass=spec.trading_class or "", localSymbol=spec.local_symbol or "",
                    primaryExchange=spec.primary_exchange or "")


def from_contract(contract: Contract | None) -> rec.ContractSpec:
    if contract is None:
        return rec.ContractSpec("unknown", "")
    strike = _num(contract.strike)
    return rec.ContractSpec(
        kind=_KIND.get(contract.secType, (contract.secType or "unknown").lower()), symbol=contract.symbol or "",
        con_id=int(contract.conId) or None, exchange=_text(contract.exchange), currency=contract.currency or "USD",
        expiry=_text(contract.lastTradeDateOrContractMonth), strike=strike if strike else None, right=_text(contract.right),
        multiplier=_text(contract.multiplier), trading_class=_text(contract.tradingClass), local_symbol=_text(contract.localSymbol),
        primary_exchange=_text(contract.primaryExchange))


def _tick(ticker, right: str | None) -> rec.MarketTick:
    greeks = ticker.modelGreeks
    open_interest = ticker.callOpenInterest if right == "C" else ticker.putOpenInterest if right == "P" else None
    option_volume = ticker.callVolume if right == "C" else ticker.putVolume if right == "P" else None
    stamp = _ms(ticker.time) or int(time.time() * 1000)
    return rec.MarketTick(
        ts_ms=stamp, bid=_num(ticker.bid), ask=_num(ticker.ask), last=_num(ticker.last), mark=_num(ticker.markPrice),
        bid_size=_num(ticker.bidSize), ask_size=_num(ticker.askSize), last_size=_num(ticker.lastSize), volume=_num(ticker.volume),
        open=_num(ticker.open), high=_num(ticker.high), low=_num(ticker.low), close=_num(ticker.close),
        market_data_type=int(ticker.marketDataType) if ticker.marketDataType else None,
        iv=_num(greeks.impliedVol) if greeks else _num(ticker.impliedVolatility),
        delta=_num(greeks.delta) if greeks else None, gamma=_num(greeks.gamma) if greeks else None,
        theta=_num(greeks.theta) if greeks else None, vega=_num(greeks.vega) if greeks else None,
        theoretical=_num(greeks.optPrice) if greeks else None, underlying_price=_num(greeks.undPrice) if greeks else None,
        open_interest=_num(open_interest), option_volume=_num(option_volume),
        last_ts_ms=_ms(ticker.lastTimestamp or ticker.delayedLastTimestamp))


def _bar(bar) -> rec.BarRecord:
    return rec.BarRecord(_ms(bar.date) or 0, _num(bar.open), _num(bar.high), _num(bar.low), _num(bar.close), _num(bar.volume))


def _order_record(trade, error_code: int | None = None) -> rec.OrderRecord:
    order, status = trade.order, trade.orderStatus
    return rec.OrderRecord(
        order_id=int(order.orderId), perm_id=(status.permId or order.permId or None), parent_id=(order.parentId or None),
        account=_text(order.account), spec=from_contract(trade.contract), action=order.action or "",
        quantity=_dec(order.totalQuantity), order_type=order.orderType or "", limit_price=_dec(order.lmtPrice),
        stop_price=_dec(order.auxPrice), tif=_text(order.tif), status=status.status or "", filled=_dec(status.filled),
        remaining=_dec(status.remaining), avg_fill_price=_dec(status.avgFillPrice), oca_group=_text(order.ocaGroup),
        order_ref=_text(order.orderRef), why_held=_text(status.whyHeld), error_code=error_code)


def _fill_record(contract, execution) -> rec.FillRecord:
    return rec.FillRecord(
        exec_id=execution.execId, order_id=(execution.orderId or None), perm_id=(execution.permId or None),
        order_ref=_text(execution.orderRef), account=_text(execution.acctNumber), spec=from_contract(contract), side=execution.side or "",
        shares=_dec(execution.shares), price=_dec(execution.price), time_ms=_ms(execution.time))


def _build_order(spec: rec.OrderSpec, order_id: int, parent_id: int) -> Order:
    """An ordinary order: only the fields of OrderSpec exist, so no algorithm, condition or adjustment can be set."""
    if spec.order_type not in ("MKT", "LMT", "STP", "STP LMT"):
        raise ValueError("order type not allowed")
    if spec.action not in ("BUY", "SELL") or spec.tif not in ("DAY", "GTC"):
        raise ValueError("order action or time in force not allowed")
    order = Order(orderId=order_id, action=spec.action, totalQuantity=spec.quantity, orderType=spec.order_type, tif=spec.tif,
                  outsideRth=bool(spec.outside_rth), transmit=bool(spec.transmit), parentId=parent_id)
    if spec.limit_price is not None:
        order.lmtPrice = spec.limit_price
    if spec.stop_price is not None:
        order.auxPrice = spec.stop_price
    if spec.account:
        order.account = spec.account
    if spec.order_ref:
        order.orderRef = spec.order_ref
    if spec.oca_group:
        order.ocaGroup = spec.oca_group
        order.ocaType = int(spec.oca_type)
    return order


# ---------------------------------------------------------------------------------------------------------------------- the link


@dataclass
class Handlers:
    """What the session wants to hear. All run in the event loop and must not block."""
    on_disconnected: Callable[[], None] = lambda: None
    on_error: Callable[[int, int, str], None] = lambda req_id, code, text: None             # req_id -1: not about a request
    on_ticks: Callable[[list], None] = lambda items: None                                    # [(handle, MarketTick)]
    on_stream_error: Callable[[object, int, str, bool], None] = lambda handle, code, text, ended: None
    on_bars: Callable[[object, tuple, bool], None] = lambda handle, bars, has_new_bar: None
    on_order: Callable[[rec.OrderRecord], None] = lambda order: None
    on_fill: Callable[[rec.FillRecord], None] = lambda fill: None
    on_commission: Callable[[rec.CommissionRecord], None] = lambda report: None
    on_pnl: Callable[[str, rec.PnlRecord], None] = lambda account, pnl: None
    on_pnl_single: Callable[[str, rec.PnlSingleRecord], None] = lambda account, pnl: None
    on_account_activity: Callable[[str], None] = lambda account: None


NO_PERMISSION_CODES = frozenset({354, 10089, 10186})     # 354 not subscribed, 10089 needs an additional subscription, 10186 not subscribed and delayed not enabled
DENIAL_WINDOW = 120.0                                    # seconds a refusal waits for the request it belongs to


class NotEntitled(Exception):
    """IBKR answered a request of this account with "no market data permission" (code 354, 10089, 10186 or 162 with permissions in its text). `code`
    is the number of IBKR, never its text."""

    def __init__(self, code: int) -> None:
        super().__init__(f"ibkr code {code}")
        self.code = code


def is_no_permission(code: int, text: str) -> bool:
    """162 is also "HMDS query returned no data": only the one that talks of permissions is a missing subscription."""
    return code in NO_PERMISSION_CODES or (code == 162 and "permission" in (text or "").lower())


def _contract_key(contract: Any) -> Any:
    if contract is None:
        return None
    return int(getattr(contract, "conId", 0) or 0) or getattr(contract, "symbol", None) or None


@dataclass
class _Line:
    ticker: Any
    right: str | None


@dataclass
class Link:
    """One connection. `handle` values returned by the subscribe calls are opaque tokens to give back to the matching cancel call."""
    handlers: Handlers = field(default_factory=Handlers)

    def __post_init__(self) -> None:
        self._ib = IB(IBDefaults(emptyPrice=None, emptySize=None))      # a side with no quote (price -1, size 0) is None, never -1 or 0
        self._lines: dict[int, _Line] = {}                     # id(ticker) -> line
        self._bars: dict[int, Any] = {}                        # id(bars) -> bars
        self._orders: set[int] = set()
        self._last_error: dict[int, int] = {}
        self._denials: list[tuple[float, int, Any]] = []        # (monotonic time, code, contract key or None) of the refusals for lack of permission
        ib = self._ib
        ib.disconnectedEvent += lambda: self.handlers.on_disconnected()
        ib.errorEvent += self._on_error
        ib.streamErrorEvent += self._on_stream_error
        ib.pendingTickersEvent += self._on_tickers
        ib.openOrderEvent += self._on_trade
        ib.orderStatusEvent += self._on_trade
        ib.execDetailsEvent += lambda trade, fill: self.handlers.on_fill(_fill_record(fill.contract, fill.execution))
        ib.commissionReportEvent += self._on_commission
        ib.pnlEvent += self._on_pnl
        ib.pnlSingleEvent += self._on_pnl_single
        ib.accountValueEvent += lambda value: self.handlers.on_account_activity(value.account)
        ib.updatePortfolioEvent += lambda item: self.handlers.on_account_activity(item.account)
        ib.client.MaxRequests = 0                              # the pacing is the session's own queue (it never lets more than 45 a second through)

    # ---- connection

    def throttle(self, per_second: int) -> None:
        """The library's own limiter stays as a backstop one message above the session's queue."""
        self._ib.client.MaxRequests = per_second + 5 if per_second else 0
        self._ib.client.RequestsInterval = 1

    async def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        await self._ib.connectAsync(host, port, client_id, timeout=timeout, readonly=False, fetchFields=StartupFetchNONE)

    def disconnect(self) -> None:
        self._ib.disconnect()

    def is_connected(self) -> bool:
        return self._ib.isConnected()

    def managed_accounts(self) -> list[str]:
        return list(self._ib.managedAccounts())

    def set_market_data_type(self, kind: int) -> None:
        self._ib.reqMarketDataType(int(kind))

    async def current_time(self) -> datetime:
        return await self._ib.reqCurrentTimeAsync()

    # ---- market data

    def market_data(self, spec: rec.ContractSpec, generic_ticks: str) -> object:
        ticker = self._ib.reqMktData(to_contract(spec), generic_ticks, False, False)
        self._lines[id(ticker)] = _Line(ticker, spec.right)
        return ticker

    def cancel_market(self, handle: object) -> None:
        self._lines.pop(id(handle), None)
        self._ib.cancelMktData(handle.contract)

    async def bars(self, spec: rec.ContractSpec, duration: str, bar_size: str, what: str, use_rth: bool, keep_up_to_date: bool,
                   end: str = "", timeout: float = 60.0) -> tuple[object, tuple[rec.BarRecord, ...]]:
        started = time.monotonic()
        series = await self._ib.reqHistoricalDataAsync(to_contract(spec), end, duration, bar_size, what, use_rth, 2, keep_up_to_date,
                                                      (), timeout)
        if not series:                                         # no bars and a refusal for lack of permission while it ran: that is the reason
            wanted = int(spec.con_id or 0) or spec.symbol
            denial = next((d for d in reversed(self._denials) if d[0] >= started and d[2] in (None, wanted)), None)
            if denial is not None:
                raise NotEntitled(denial[1])
        if series is None:
            return series, ()
        if keep_up_to_date:
            self._bars[id(series)] = series
            series.updateEvent += lambda bars, has_new: self._on_bar_update(bars, has_new)
        return series, tuple(_bar(b) for b in series)

    def cancel_bars(self, handle: object) -> None:
        self._bars.pop(id(handle), None)
        self._ib.cancelHistoricalData(handle)

    # ---- contracts

    async def contract_details(self, spec: rec.ContractSpec) -> list[rec.ContractInfo]:
        answer = await self._ib.reqContractDetailsAsync(to_contract(spec))
        out = []
        for item in answer or []:
            filled = from_contract(item.contract)
            multiplier = _dec(filled.multiplier)
            out.append(rec.ContractInfo(
                spec=filled, min_tick=_dec(item.minTick), multiplier=multiplier, long_name=_text(item.longName),
                time_zone=_text(item.timeZoneId), trading_hours=_text(item.tradingHours), liquid_hours=_text(item.liquidHours),
                contract_month=_text(item.contractMonth), last_trade_date=_text(item.realExpirationDate),
                under_con_id=(item.underConId or None)))
        return out

    async def option_params(self, symbol: str, fut_fop_exchange: str, sec_type: str, con_id: int) -> list[rec.OptionChain]:
        answer = await self._ib.reqSecDefOptParamsAsync(symbol, fut_fop_exchange, sec_type, int(con_id))
        return [rec.OptionChain(item.exchange, int(item.underlyingConId), item.tradingClass, item.multiplier,
                                tuple(sorted(item.expirations)), tuple(sorted(float(s) for s in item.strikes))) for item in answer or []]

    # ---- account

    async def account_updates(self, account: str) -> None:
        await self._ib.reqAccountUpdatesAsync(account)

    def account_values(self, account: str) -> list[rec.AccountValueRecord]:
        return [rec.AccountValueRecord(v.account, v.tag, v.value, v.currency) for v in self._ib.accountValues(account)]

    def portfolio(self, account: str) -> list[rec.PositionRecord]:
        return [rec.PositionRecord(i.account, from_contract(i.contract), _dec(i.position), _dec(i.marketPrice), _dec(i.marketValue),
                                   _dec(i.averageCost), _dec(i.unrealizedPNL), _dec(i.realizedPNL)) for i in self._ib.portfolio(account)]

    def req_pnl(self, account: str) -> object:
        return self._ib.reqPnL(account, "")

    def cancel_pnl(self, account: str) -> None:
        self._ib.cancelPnL(account, "")

    def req_pnl_single(self, account: str, con_id: int) -> object:
        return self._ib.reqPnLSingle(account, "", int(con_id))

    def cancel_pnl_single(self, account: str, con_id: int) -> None:
        self._ib.cancelPnLSingle(account, "", int(con_id))

    # ---- orders

    def next_order_id(self) -> int:
        return self._ib.client.getReqId()

    def place_group(self, spec: rec.ContractSpec, orders: list[rec.OrderSpec]) -> list[int]:
        """Send the orders of one group in order. A bracket is the entry first (transmit False), its children with `parent_index`
        (the last one with transmit True): IBKR keeps them, nothing depends on Hokma staying alive."""
        contract = to_contract(spec)
        ids = [self.next_order_id() for _ in orders]
        built = []
        for index, item in enumerate(orders):
            parent = ids[item.parent_index] if item.parent_index is not None else 0
            built.append(_build_order(item, ids[index], parent))
        for order in built:
            self._orders.add(order.orderId)
            self._ib.placeOrder(contract, order)
        return ids

    def modify(self, order_id: int, quantity: Decimal | None, limit_price: Decimal | None, stop_price: Decimal | None,
               tif: str | None) -> bool:
        trade = self._trade(order_id)
        if trade is None or trade.isDone():
            return False
        order = trade.order
        if quantity is not None:
            order.totalQuantity = quantity
        if limit_price is not None:
            order.lmtPrice = limit_price
        if stop_price is not None:
            order.auxPrice = stop_price
        if tif is not None:
            order.tif = tif
        self._ib.placeOrder(trade.contract, order)
        return True

    def cancel(self, order_id: int) -> bool:
        trade = self._trade(order_id)
        if trade is None or trade.isDone():
            return False
        self._ib.cancelOrder(trade.order)
        return True

    def order(self, order_id: int) -> rec.OrderRecord | None:
        trade = self._trade(order_id)
        return None if trade is None else _order_record(trade, self._last_error.get(order_id))

    def orders(self) -> list[rec.OrderRecord]:
        return [_order_record(t, self._last_error.get(int(t.order.orderId))) for t in self._ib.trades()]

    async def request_open_orders(self) -> list[rec.OrderRecord]:
        await self._ib.reqAllOpenOrdersAsync()
        return self.orders()

    async def request_executions(self) -> list[rec.FillRecord]:
        """The executions of the day. The library hands them back as history (no event), so each one, and its commission when IBKR has
        sent it, is delivered to the handlers here."""
        fills = await self._ib.reqExecutionsAsync()
        records = []
        for fill in fills:
            record = _fill_record(fill.contract, fill.execution)
            records.append(record)
            self.handlers.on_fill(record)
            report = fill.commissionReport
            if report is not None and report.execId:
                self.handlers.on_commission(rec.CommissionRecord(report.execId, _dec(report.commissionAndFees), _text(report.currency),
                                                                 _dec(report.realizedPNL)))
        return records

    async def what_if(self, spec: rec.ContractSpec, order: rec.OrderSpec) -> rec.WhatIfRecord:
        state = await self._ib.whatIfOrderAsync(to_contract(spec), _build_order(order, 0, 0))
        return rec.WhatIfRecord(
            init_margin_change=_dec(state.initMarginChange), maint_margin_change=_dec(state.maintMarginChange),
            equity_with_loan_change=_dec(state.equityWithLoanChange), init_margin_after=_dec(state.initMarginAfter),
            commission=_dec(state.commissionAndFees), min_commission=_dec(state.minCommission),
            max_commission=_dec(state.maxCommission), currency=_text(state.commissionCurrency),
            warning=_text(state.warningText) or _text(state.whatIfErrorString))

    def _trade(self, order_id: int):
        for trade in self._ib.trades():
            if int(trade.order.orderId) == int(order_id):
                return trade
        return None

    def knows_order(self, order_id: int) -> bool:
        return order_id in self._orders or self._trade(order_id) is not None

    # ---- events of the library

    def _on_error(self, req_id: int, code: int, text: str, contract) -> None:
        if req_id >= 0 and self.knows_order(req_id):
            self._last_error[req_id] = code
        if req_id >= 0 and is_no_permission(code, text):
            now = time.monotonic()
            self._denials = [d for d in self._denials if now - d[0] < DENIAL_WINDOW][-32:]
            self._denials.append((now, code, _contract_key(contract)))
        self.handlers.on_error(req_id, code, text)

    def _on_stream_error(self, stream, code: int, text: str, ended: bool) -> None:
        handle = getattr(stream, "ticker", None) or getattr(stream, "bars", None)
        if handle is not None:
            self.handlers.on_stream_error(handle, code, text, ended)

    def _on_tickers(self, tickers) -> None:
        items = []
        for ticker in tickers:
            line = self._lines.get(id(ticker))
            if line is not None:
                items.append((ticker, _tick(ticker, line.right)))
        if items:
            self.handlers.on_ticks(items)

    def _on_bar_update(self, bars, has_new_bar: bool) -> None:
        if id(bars) not in self._bars or not len(bars):
            return
        tail = tuple(_bar(b) for b in (list(bars)[-2:] if has_new_bar else list(bars)[-1:]))
        self.handlers.on_bars(bars, tail, bool(has_new_bar))

    def _on_trade(self, trade, *rest) -> None:
        self.handlers.on_order(_order_record(trade, self._last_error.get(int(trade.order.orderId))))

    def _on_commission(self, trade, fill, report) -> None:
        self.handlers.on_commission(rec.CommissionRecord(report.execId, _dec(report.commissionAndFees), _text(report.currency),
                                                         _dec(report.realizedPNL)))

    def _on_pnl(self, pnl) -> None:
        self.handlers.on_pnl(pnl.account, rec.PnlRecord(_dec(pnl.dailyPnL), _dec(pnl.unrealizedPnL), _dec(pnl.realizedPnL),
                                                        time.monotonic()))

    def _on_pnl_single(self, pnl) -> None:
        self.handlers.on_pnl_single(pnl.account, rec.PnlSingleRecord(
            int(pnl.conId), _dec(pnl.position), _dec(pnl.dailyPnL), _dec(pnl.unrealizedPnL), _dec(pnl.realizedPnL), _dec(pnl.value),
            time.monotonic()))

