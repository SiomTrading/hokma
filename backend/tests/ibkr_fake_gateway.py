"""A fake IB Gateway on a loopback port that speaks the real binary protocol of the TWS API, the one `ib_async` decodes: the
`API\0` greeting with the version range, framed protobuf messages in both directions, `startApi`, `nextValidId`, `managedAccounts`,
ticks, historical bars (with `keepUpToDate`), option computations, contract details, account values, portfolio, P&L, orders (with the
`transmit` and `parentId` rules of a bracket), what-if, executions, errors and drops. Nothing touches the network.

Server side of the conversation only. A test pushes data, faults and drops with the methods below (safe from the test thread) and reads
what the client sent with `requests(name)`. Every account, user and price here is synthetic: accounts DU0000001 and DU0000002,
user synthuser.
"""
import asyncio
import struct
import time
from collections import defaultdict

from google.protobuf.json_format import MessageToDict

from hokma.broker.ibkr import _lib
from live_support import Thread

PB = _lib.wire_class
IDS = _lib.wire_ids()
PROTO = _lib.PROTOBUF_MSG_ID
ACCOUNT1, ACCOUNT2, USER = "DU0000001", "DU0000002", "synthuser"
SERVER_VERSION = 228

REQUESTS = {1: "MarketDataRequest", 2: "CancelMarketData", 3: "PlaceOrderRequest", 4: "CancelOrderRequest", 6: "AccountDataRequest",
            7: "ExecutionRequest", 9: "ContractDataRequest", 16: "AllOpenOrdersRequest", 20: "HistoricalDataRequest",
            25: "CancelHistoricalData", 49: "CurrentTimeRequest", 59: "MarketDataTypeRequest", 71: "StartApiRequest",
            78: "SecDefOptParamsRequest", 92: "PnLRequest", 93: "CancelPnL", 94: "PnLSingleRequest", 95: "CancelPnLSingle"}

# tick types of the TWS API: (live, delayed)
PRICE_TICKS = {"bid": (1, 66), "ask": (2, 67), "last": (4, 68), "high": (6, 72), "low": (7, 73), "close": (9, 75), "open": (14, 76), "mark": (37, 37)}
SIZE_TICKS = {"bid_size": (0, 69), "ask_size": (3, 70), "last_size": (5, 71), "volume": (8, 74)}
OPTION_SIZE_TICKS = {"call_oi": 27, "put_oi": 28, "call_volume": 29, "put_volume": 30}
MODEL_OPTION_TICK = 13


def _contract_key(c) -> str:
    if c.secType == "OPT":
        return f"{c.symbol}:{c.lastTradeDateOrContractMonth}:{c.right}:{c.strike:g}"
    if c.secType == "FUT":
        return f"{c.symbol}:{c.lastTradeDateOrContractMonth}" if c.lastTradeDateOrContractMonth else f"con:{c.conId}"
    return c.symbol


class Conn:
    def __init__(self, writer) -> None:
        self.writer = writer
        self.market: dict[int, object] = {}               # reqId -> Contract proto
        self.history: dict[int, tuple[object, bool]] = {}  # reqId -> (Contract proto, keepUpToDate)
        self.pnl: dict[int, str] = {}
        self.pnl_single: dict[int, tuple[str, int]] = {}
        self.account_sub: str | None = None
        self.client_id = 0

    def send(self, canonical: int, message) -> None:
        body = struct.pack(">I", canonical + PROTO) + message.SerializeToString()
        self.writer.write(struct.pack(">I", len(body)) + body)


class IbkrFakeGateway:
    def __init__(self, accounts: tuple[str, ...] = (ACCOUNT1,), port: int = 0) -> None:
        self.accounts = list(accounts)
        self.port = port
        self.market_data_type = 1                          # the type the client asked for last (1 live, 3 delayed)
        self.data_type_answer: int | None = None           # when set, the Gateway answers every stream with this type whatever was asked (3: no live permission)
        self.max_lines = 100
        self.denied: set[str] = set()                      # keys answered with error 354 (no market data permission)
        self.denied_history: set[str] = set()              # keys whose historical bars are answered with error 162 (no market data permissions)
        self.mute_heartbeat = False                        # no answer to `reqCurrentTime`: the client must time out and reconnect
        self.refuse_orders: dict[str, int] = {}            # key -> error code answered to a new order (precaution, read-only...)
        self.requests_log: list[tuple[float, str, object]] = []
        self.connections = 0
        self.client_ids: list[int] = []
        self.quotes: dict[str, dict] = {}
        self.options: dict[str, dict] = {}
        self.histories: dict[str, list[tuple]] = {}
        self.contract_defs: list[dict] = []
        self.account_values: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        self.positions: dict[str, list[dict]] = defaultdict(list)
        self.pnl_values: dict[str, tuple[float, float, float]] = {}
        self.pnl_single_values: dict[tuple[str, int], tuple] = {}
        self.orders: dict[int, dict] = {}
        self.fills: list[dict] = []
        self.option_chains: dict[str, list[dict]] = {}
        self._conns: list[Conn] = []
        self._thread: Thread | None = None
        self._server = None
        self._next_order_id = 1000
        self._perm = 5000
        self._exec = 0
        self.default_world()

    # ---------------------------------------------------------------------------------------------- life

    @property
    def address(self) -> tuple[str, int]:
        return "127.0.0.1", self.port

    def start(self) -> "IbkrFakeGateway":
        self._thread = Thread()
        self._thread.call(self._start())
        return self

    async def _start(self) -> None:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    def stop(self) -> None:
        """Stop listening and drop every client, as if IB Gateway were closed."""
        if self._thread is None:
            return
        self._thread.call(self._stop())
        self._thread.stop()
        self._thread = None

    async def _stop(self) -> None:
        self._server.close()
        for conn in list(self._conns):
            conn.writer.close()
        await self._server.wait_closed()

    def restart(self) -> None:
        """Open the same port again (IB Gateway started again)."""
        self.start()

    def drop_clients(self) -> None:
        """Cut the sockets and keep listening."""
        async def go():
            for conn in list(self._conns):
                conn.writer.close()
        self._thread.call(go())

    def _run(self, work) -> None:
        async def go():
            work()
        self._thread.call(go())

    # ---------------------------------------------------------------------------------------------- the world

    def default_world(self) -> None:
        """SPY, an SPY option, NQ with two months, synthetic prices and one account with one position."""
        self.add_contract("SPY", "STK", 756733, exchange="SMART", min_tick=0.01, long_name="Synthetic ETF", hours="20261210:0930-20261210:1600")
        self.add_contract("SPY", "OPT", 900001, expiry="20261218", strike=500.0, right="C", multiplier="100", trading_class="SPY")
        self.add_contract("NQ", "FUT", 700001, exchange="CME", expiry="202612", multiplier="20", min_tick=0.25, trading_class="NQ",
                          long_name="Synthetic NQ Dec", real_expiry="20261218")
        self.add_contract("NQ", "FUT", 700002, exchange="CME", expiry="202703", multiplier="20", min_tick=0.25, trading_class="NQ",
                          long_name="Synthetic NQ Mar", real_expiry="20270319")
        self.quotes["SPY"] = {"bid": 500.10, "ask": 500.12, "last": 500.11, "bid_size": 3, "ask_size": 4, "last_size": 1, "volume": 123456,
                              "open": 499.0, "high": 501.0, "low": 498.5, "close": 497.9, "mark": 500.11}
        self.options["SPY:20261218:C:500"] = {"bid": 4.1, "ask": 4.2, "last": 4.15, "bid_size": 10, "ask_size": 12, "last_size": 1, "volume": 77, "call_oi": 4321, "call_volume": 55,
                                              "iv": 0.2, "delta": 0.5, "gamma": 0.03, "theta": -0.1, "vega": 0.4, "opt_price": 4.15,
                                              "und_price": 500.11}
        self.quotes["NQ:202612"] = {"bid": 21000.25, "ask": 21000.5, "last": 21000.25, "bid_size": 2, "ask_size": 2, "last_size": 1,
                                    "volume": 5000, "open": 20900.0, "high": 21050.0, "low": 20880.0, "close": 20950.0}
        self.account_values[ACCOUNT1] = [("NetLiquidation", "100000.50", "USD"), ("TotalCashValue", "60000.25", "USD"),
                                         ("BuyingPower", "200000.00", "USD"), ("NetLiquidation", "100000.50", "BASE")]
        self.positions[ACCOUNT1] = [{"key": "SPY", "position": "10", "market_price": 500.11, "market_value": 5001.1,
                                     "average_cost": 480.0, "unrealized": 201.1, "realized": 0.0}]
        self.pnl_values[ACCOUNT1] = (150.25, 201.1, 12.5)
        self.pnl_single_values[(ACCOUNT1, 756733)] = ("10", 50.5, 201.1, 0.0, 5001.1)
        self.option_chains["SPY"] = [{"exchange": "SMART", "underlying": 756733, "class": "SPY", "multiplier": "100",
                                      "expirations": ["20261218", "20270115"], "strikes": [490.0, 495.0, 500.0, 505.0]}]

    def add_contract(self, symbol, sec_type, con_id, *, exchange="SMART", expiry="", strike=0.0, right="", multiplier="", currency="USD",
                     min_tick=0.01, trading_class="", long_name="", hours="", real_expiry="") -> None:
        self.contract_defs.append(dict(symbol=symbol, sec_type=sec_type, con_id=con_id, exchange=exchange, expiry=expiry, strike=strike,
                                       right=right, multiplier=multiplier, currency=currency, min_tick=min_tick, trading_class=trading_class,
                                       long_name=long_name, hours=hours, real_expiry=real_expiry))

    def _def_of(self, c) -> dict | None:
        for d in self.contract_defs:
            if c.conId and d["con_id"] == c.conId:
                return d
        for d in self.contract_defs:
            if d["symbol"] == c.symbol and d["sec_type"] == c.secType and (not c.lastTradeDateOrContractMonth or d["expiry"] == c.lastTradeDateOrContractMonth) \
                    and (c.secType != "OPT" or (d["right"] == c.right and d["strike"] == c.strike)):
                return d
        return None

    def _key_of(self, c) -> str:
        d = self._def_of(c)
        if d is not None and d["sec_type"] == "FUT":
            return f"{d['symbol']}:{d['expiry']}"
        return _contract_key(c)

    def _contract_proto(self, d: dict):
        c = PB("Contract")()
        c.conId, c.symbol, c.secType, c.exchange, c.currency = d["con_id"], d["symbol"], d["sec_type"], d["exchange"], d["currency"]
        c.lastTradeDateOrContractMonth, c.strike, c.right = d["expiry"], d["strike"], d["right"]
        if d["multiplier"]:
            c.multiplier = float(d["multiplier"])
        c.tradingClass = d["trading_class"]
        c.localSymbol = d["symbol"]
        return c

    # ---------------------------------------------------------------------------------------------- what the client sent

    def requests(self, name: str | None = None) -> list:
        """The requests the client sent, as protobuf messages (all, or one kind by class name, for example `MarketDataRequest`)."""
        return [m for _, n, m in list(self.requests_log) if name is None or n == name]

    def request_names(self) -> list[str]:
        return [n for _, n, _ in list(self.requests_log)]

    def max_per_second(self) -> int:
        """The most requests that reached the Gateway inside any one second."""
        stamps = [t for t, _, _ in list(self.requests_log)]
        best = 0
        for i, start in enumerate(stamps):
            best = max(best, sum(1 for t in stamps[i:] if t - start < 1.0))
        return best

    def lines(self) -> set[str]:
        """The keys of the instruments the live connections stream."""
        return {self._key_of(c) for conn in self._conns for c in conn.market.values()}

    def order_state(self, order_id: int) -> dict | None:
        return self.orders.get(order_id)

    # ---------------------------------------------------------------------------------------------- the conversation

    async def _client(self, reader, writer) -> None:
        conn = Conn(writer)
        try:
            greeting = await reader.readexactly(4)
            if greeting != b"API\0":
                writer.close()
                return
            size = struct.unpack(">I", await reader.readexactly(4))[0]
            await reader.readexactly(size)
            text = f"{SERVER_VERSION}\0{time.strftime('%Y%m%d %H:%M:%S')} UTC\0".encode()
            writer.write(struct.pack(">I", len(text)) + text)
            self._conns.append(conn)
            self.connections += 1
            while True:
                size = struct.unpack(">I", await reader.readexactly(4))[0]
                body = await reader.readexactly(size)
                wire = struct.unpack(">I", body[:4])[0]
                self._handle(conn, wire - PROTO, body[4:])
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if conn in self._conns:
                self._conns.remove(conn)
            writer.close()

    def _handle(self, conn: Conn, canonical: int, payload: bytes) -> None:
        name = REQUESTS.get(canonical, f"id{canonical}")
        message = PB(name)() if canonical in REQUESTS else None
        if message is not None:
            message.ParseFromString(payload)
        self.requests_log.append((time.monotonic(), name, message))
        handler = getattr(self, f"_on_{name}", None)
        if handler is not None:
            handler(conn, message)

    def _all(self, canonical: int, message) -> None:
        for conn in list(self._conns):
            conn.send(canonical, message)

    # ---- start

    def _on_StartApiRequest(self, conn, m) -> None:
        self.client_ids.append(m.clientId)
        conn.client_id = m.clientId
        nid = PB("NextValidId")()
        nid.orderId = self._next_order_id
        conn.send(9, nid)
        accounts = PB("ManagedAccounts")()
        accounts.accountsList = ",".join(self.accounts)
        conn.send(15, accounts)

    def _on_CurrentTimeRequest(self, conn, m) -> None:
        if self.mute_heartbeat:
            return
        answer = PB("CurrentTime")()
        answer.currentTime = int(time.time())
        conn.send(49, answer)

    def _on_MarketDataTypeRequest(self, conn, m) -> None:
        self.market_data_type = m.marketDataType

    # ---- market data

    def _error(self, req_id: int, code: int, text: str):
        e = PB("ErrorMessage")()
        e.id, e.errorCode, e.errorMsg, e.errorTime = req_id, code, text, int(time.time() * 1000)
        return e

    def _on_MarketDataRequest(self, conn, m) -> None:
        key = self._key_of(m.contract)
        if len(conn.market) >= self.max_lines:
            conn.send(4, self._error(m.reqId, 101, "Max number of tickers has been reached"))
            return
        if key in self.denied:
            conn.send(4, self._error(m.reqId, 354, "Requested market data is not subscribed."))
            return
        if self._def_of(m.contract) is None:
            conn.send(4, self._error(m.reqId, 200, "No security definition has been found for the request"))
            return
        conn.market[m.reqId] = m.contract
        kind = PB("MarketDataType")()
        kind.reqId, kind.marketDataType = m.reqId, self._data_type()
        conn.send(58, kind)
        self._push_state(conn, m.reqId, key, m.contract)

    def _on_CancelMarketData(self, conn, m) -> None:
        conn.market.pop(m.reqId, None)

    def _data_type(self) -> int:
        """What a stream is answered with. `data_type_answer` forces it (3: the account has no subscription). Otherwise the account is subscribed: IBKR
        answers live (1) both when type 1 and when type 3 (delayed where there is no subscription) was asked, as the real Gateway does."""
        return self.data_type_answer or (1 if self.market_data_type == 3 else self.market_data_type)

    def _price_msg(self, req_id: int, field: str, value: float, size: float | None = None):
        tick = PB("TickPrice")()
        tick.reqId, tick.price, tick.attrMask = req_id, float(value), 0
        if size is not None:                               # bid, ask and last prices travel with their size, as IBKR sends them
            tick.size = str(size)
        tick.tickType = PRICE_TICKS[field][0 if self._data_type() in (1, 2) else 1]
        return tick

    def _size_msg(self, req_id: int, tick_type: int, value: float):
        tick = PB("TickSize")()
        tick.reqId, tick.tickType, tick.size = req_id, tick_type, str(value)
        return tick

    def _send_fields(self, conn, req_id: int, fields: dict, sizes: dict | None = None) -> None:
        sizes = sizes or fields
        for field, value in fields.items():
            if field in PRICE_TICKS:
                size = sizes.get(f"{field}_size") if field in ("bid", "ask", "last") else None
                conn.send(1, self._price_msg(req_id, field, value, size))
            elif field in SIZE_TICKS:
                conn.send(2, self._size_msg(req_id, SIZE_TICKS[field][0 if self._data_type() in (1, 2) else 1], value))
            elif field in OPTION_SIZE_TICKS:
                conn.send(2, self._size_msg(req_id, OPTION_SIZE_TICKS[field], value))
        greeks = {k: fields[k] for k in ("iv", "delta", "gamma", "theta", "vega", "opt_price", "und_price") if k in fields}
        if greeks:
            self._send_greeks(conn, req_id, greeks)

    def _send_greeks(self, conn, req_id: int, g: dict) -> None:
        comp = PB("TickOptionComputation")()
        comp.reqId, comp.tickType, comp.tickAttrib = req_id, MODEL_OPTION_TICK, 0
        comp.impliedVol, comp.delta, comp.optPrice = g.get("iv", 0.0), g.get("delta", 0.0), g.get("opt_price", 0.0)
        comp.pvDividend, comp.gamma, comp.vega = 0.0, g.get("gamma", 0.0), g.get("vega", 0.0)
        comp.theta, comp.undPrice = g.get("theta", 0.0), g.get("und_price", 0.0)
        conn.send(21, comp)

    def _push_state(self, conn, req_id: int, key: str, contract) -> None:
        state = self.options.get(key) if contract.secType == "OPT" else self.quotes.get(key)
        if state:
            self._send_fields(conn, req_id, state, state)

    def quote(self, key: str, **fields) -> None:
        """Push new field values for an instrument to every stream on it (`bid`, `ask`, `last`, sizes, `volume`, `mark`, or for an option
        also `iv`, `delta`, `gamma`, `theta`, `vega`, `opt_price`, `und_price`, `call_oi`...)."""
        def work():
            store = self.options if key.count(":") == 3 else self.quotes
            store.setdefault(key, {}).update(fields)
            for conn in list(self._conns):
                for req_id, contract in conn.market.items():
                    if self._key_of(contract) == key:
                        self._send_fields(conn, req_id, fields, store[key])
        self._run(work)

    def send_error(self, req_id: int, code: int, text: str = "synthetic") -> None:
        """Push an error or a notice (`req_id` -1 for the ones that are not about a request: 1100, 1101, 1102, 10197, 2104...)."""
        self._run(lambda: self._all(4, self._error(req_id, code, text)))

    # ---- historical bars

    def set_history(self, key: str, bars: list[tuple]) -> None:
        """Bars as (epoch_seconds, open, high, low, close, volume)."""
        self.histories[key] = list(bars)

    def _bar_proto(self, bar: tuple):
        b = PB("HistoricalDataBar")()
        b.date, b.open, b.high, b.low, b.close = str(int(bar[0])), bar[1], bar[2], bar[3], bar[4]
        b.volume, b.WAP, b.barCount = str(bar[5]), "0", 1
        return b

    def _on_HistoricalDataRequest(self, conn, m) -> None:
        key = self._key_of(m.contract)
        if key in self.denied_history:
            conn.send(4, self._error(m.reqId, 162, "Historical Market Data Service error message:No market data permissions for ARCA STK"))
            return
        bars = self.histories.get(key)
        if bars is None:
            base = int(time.time()) // 60 * 60
            last = (self.quotes.get(key) or {}).get("last", 100.0)
            bars = [(base - 60 * (3 - i), last, last + 1, last - 1, last + 0.5, 100 + i) for i in range(3)]
        data = PB("HistoricalData")()
        data.reqId = m.reqId
        data.historicalDataBars.extend(self._bar_proto(b) for b in bars)
        conn.send(17, data)
        end = PB("HistoricalDataEnd")()
        end.reqId, end.startDateStr, end.endDateStr = m.reqId, "20261210 09:30:00", "20261210 16:00:00"
        conn.send(108, end)
        if m.keepUpToDate:
            conn.history[m.reqId] = (m.contract, True)

    def _on_CancelHistoricalData(self, conn, m) -> None:
        conn.history.pop(m.reqId, None)

    def bar_update(self, key: str, start_s: int, o: float, h: float, l: float, c: float, v: float = 10) -> None:
        """A `keepUpToDate` update: the bar that starts at `start_s` (a new bar when it is later than the last one)."""
        def work():
            for conn in list(self._conns):
                for req_id, (contract, _) in conn.history.items():
                    if self._key_of(contract) == key:
                        update = PB("HistoricalDataUpdate")()
                        update.reqId = req_id
                        update.historicalDataBar.CopyFrom(self._bar_proto((start_s, o, h, l, c, v)))
                        conn.send(90, update)
        self._run(work)

    # ---- contracts

    def _details_msg(self, req_id: int, d: dict):
        data = PB("ContractData")()
        data.reqId = req_id
        data.contract.CopyFrom(self._contract_proto(d))
        details = data.contractDetails
        details.minTick = str(d["min_tick"])
        details.longName = d["long_name"] or d["symbol"]
        details.timeZoneId = "America/New_York"
        details.tradingHours = d["hours"] or "20261210:0930-20261210:1600"
        details.liquidHours = d["hours"] or "20261210:0930-20261210:1600"
        details.contractMonth = d["expiry"]
        details.realExpirationDate = d["real_expiry"]
        details.underConId = 0
        return data

    def _on_ContractDataRequest(self, conn, m) -> None:
        c = m.contract
        found = [d for d in self.contract_defs
                 if (c.conId and d["con_id"] == c.conId) or
                 (not c.conId and d["symbol"] == c.symbol and d["sec_type"] == c.secType
                  and (not c.lastTradeDateOrContractMonth or d["expiry"].startswith(c.lastTradeDateOrContractMonth))
                  and (c.secType != "OPT" or ((not c.right or d["right"] == c.right) and (not c.strike or d["strike"] == c.strike))))]
        if not found:
            conn.send(4, self._error(m.reqId, 200, "No security definition has been found for the request"))
            return
        for d in found:
            conn.send(10, self._details_msg(m.reqId, d))
        end = PB("ContractDataEnd")()
        end.reqId = m.reqId
        conn.send(52, end)

    def _on_SecDefOptParamsRequest(self, conn, m) -> None:
        for chain in self.option_chains.get(m.underlyingSymbol, []):
            p = PB("SecDefOptParameter")()
            p.reqId, p.exchange, p.underlyingConId, p.tradingClass, p.multiplier = m.reqId, chain["exchange"], chain["underlying"], chain["class"], chain["multiplier"]
            p.expirations.extend(chain["expirations"])
            p.strikes.extend(chain["strikes"])
            conn.send(75, p)
        end = PB("SecDefOptParameterEnd")()
        end.reqId = m.reqId
        conn.send(76, end)

    # ---- account, portfolio, P&L

    def set_account_value(self, account: str, tag: str, value: str, currency: str = "USD") -> None:
        def work():
            rows = [r for r in self.account_values[account] if not (r[0] == tag and r[2] == currency)]
            rows.append((tag, value, currency))
            self.account_values[account] = rows
            for conn in list(self._conns):
                if conn.account_sub == account:
                    conn.send(6, self._value_msg(account, (tag, value, currency)))
        self._run(work)

    def _value_msg(self, account: str, row: tuple):
        v = PB("AccountValue")()
        v.key, v.value, v.currency, v.accountName = row[0], row[1], row[2], account
        return v

    def _on_AccountDataRequest(self, conn, m) -> None:
        if not m.subscribe:
            conn.account_sub = None
            return
        account = m.acctCode or self.accounts[0]
        conn.account_sub = account
        for row in self.account_values.get(account, []):
            conn.send(6, self._value_msg(account, row))
        for p in self.positions.get(account, []):
            msg = PB("PortfolioValue")()
            d = next(x for x in self.contract_defs if x["symbol"] == p["key"] and x["sec_type"] == "STK")
            msg.contract.CopyFrom(self._contract_proto(d))
            msg.position, msg.marketPrice, msg.marketValue = p["position"], p["market_price"], p["market_value"]
            msg.averageCost, msg.unrealizedPNL, msg.realizedPNL, msg.accountName = p["average_cost"], p["unrealized"], p["realized"], account
            conn.send(7, msg)
        stamp = PB("AccountUpdateTime")()
        stamp.timeStamp = time.strftime("%H:%M")
        conn.send(8, stamp)
        end = PB("AccountDataEnd")()
        end.accountName = account
        conn.send(54, end)

    def _pnl_msg(self, req_id: int, values: tuple):
        p = PB("PnL")()
        p.reqId, p.dailyPnL, p.unrealizedPnL, p.realizedPnL = req_id, values[0], values[1], values[2]
        return p

    def _on_PnLRequest(self, conn, m) -> None:
        conn.pnl[m.reqId] = m.account
        if m.account in self.pnl_values:
            conn.send(94, self._pnl_msg(m.reqId, self.pnl_values[m.account]))

    def _on_CancelPnL(self, conn, m) -> None:
        conn.pnl.pop(m.reqId, None)

    def set_pnl(self, account: str, daily: float, unrealized: float, realized: float = 0.0) -> None:
        def work():
            self.pnl_values[account] = (daily, unrealized, realized)
            for conn in list(self._conns):
                for req_id, acct in conn.pnl.items():
                    if acct == account:
                        conn.send(94, self._pnl_msg(req_id, (daily, unrealized, realized)))
        self._run(work)

    def _pnl_single_msg(self, req_id: int, v: tuple):
        p = PB("PnLSingle")()
        p.reqId, p.position, p.dailyPnL, p.unrealizedPnL, p.realizedPnL, p.value = req_id, v[0], v[1], v[2], v[3], v[4]
        return p

    def _on_PnLSingleRequest(self, conn, m) -> None:
        conn.pnl_single[m.reqId] = (m.account, m.conId)
        if (m.account, m.conId) in self.pnl_single_values:
            conn.send(95, self._pnl_single_msg(m.reqId, self.pnl_single_values[(m.account, m.conId)]))

    def _on_CancelPnLSingle(self, conn, m) -> None:
        conn.pnl_single.pop(m.reqId, None)

    def set_pnl_single(self, account: str, con_id: int, position: str, daily: float, unrealized: float, realized: float, value: float) -> None:
        def work():
            values = (position, daily, unrealized, realized, value)
            self.pnl_single_values[(account, con_id)] = values
            for conn in list(self._conns):
                for req_id, key in conn.pnl_single.items():
                    if key == (account, con_id):
                        conn.send(95, self._pnl_single_msg(req_id, values))
        self._run(work)

    # ---- orders

    def _order_msgs(self, order_id: int):
        st = self.orders[order_id]
        open_order = PB("OpenOrder")()
        open_order.orderId = order_id
        open_order.contract.CopyFrom(st["contract"])
        open_order.order.CopyFrom(st["order"])
        open_order.order.permId = st["perm"]
        open_order.order.clientId = st["client"]
        open_order.orderState.status = st["status"]
        status = PB("OrderStatus")()
        status.orderId, status.status, status.filled, status.remaining = order_id, st["status"], str(st["filled"]), str(st["quantity"] - st["filled"])
        status.avgFillPrice, status.permId, status.parentId, status.lastFillPrice = st["avg"], st["perm"], st["order"].parentId, st["avg"]
        status.clientId, status.whyHeld, status.mktCapPrice = st["client"], "", 0.0
        return open_order, status

    def _announce(self, conn, order_id: int) -> None:
        open_order, status = self._order_msgs(order_id)
        conn.send(5, open_order)
        conn.send(3, status)

    def _on_PlaceOrderRequest(self, conn, m) -> None:
        order = m.order
        if order.whatIf:
            reply = PB("OpenOrder")()
            reply.orderId = m.orderId
            reply.contract.CopyFrom(m.contract)
            reply.order.CopyFrom(order)
            s = reply.orderState
            s.status, s.initMarginChange, s.maintMarginChange, s.equityWithLoanChange = "PreSubmitted", 1250.5, 1000.25, 0.0
            s.initMarginAfter, s.commissionAndFees, s.minCommissionAndFees, s.maxCommissionAndFees = 5000.0, 1.0, 1.0, 1.0
            s.commissionAndFeesCurrency, s.warningText = "USD", ""
            conn.send(5, reply)
            return
        key = self._key_of(m.contract)
        if key in self.refuse_orders and m.orderId not in self.orders:
            conn.send(4, self._error(m.orderId, self.refuse_orders[key], "synthetic refusal of the order"))
            return
        existing = self.orders.get(m.orderId)
        quantity = float(order.totalQuantity or 0)
        if existing is None:
            self._perm += 1
            self.orders[m.orderId] = {"contract": m.contract, "order": order, "status": "PendingSubmit", "filled": 0.0, "quantity": quantity,
                                      "avg": 0.0, "perm": self._perm, "client": conn.client_id, "key": key}
        else:
            if existing["status"] in ("Filled", "Cancelled"):
                conn.send(4, self._error(m.orderId, 103, "Duplicate order id"))
                return
            existing["order"], existing["quantity"] = order, quantity
        self._release(conn, m.orderId)

    def _release(self, conn, order_id: int) -> None:
        """An order with `transmit` True goes live together with the held orders of its group (the parent and its children)."""
        st = self.orders[order_id]
        if not st["order"].transmit:
            self._announce(conn, order_id)
            return
        root = st["order"].parentId or order_id
        members = [oid for oid, s in self.orders.items() if oid == root or s["order"].parentId == root]
        for oid in sorted(set(members) | {order_id}):
            if self.orders[oid]["status"] == "PendingSubmit":
                self.orders[oid]["status"] = "Submitted"
            self._announce(conn, oid)

    def _on_CancelOrderRequest(self, conn, m) -> None:
        st = self.orders.get(m.orderId)
        if st is None or st["status"] in ("Filled", "Cancelled"):
            conn.send(4, self._error(m.orderId, 161, "Cancel attempted when order is not in a cancellable state"))
            return
        for oid in [m.orderId] + [o for o, s in self.orders.items() if s["order"].parentId == m.orderId]:
            if self.orders[oid]["status"] not in ("Filled", "Cancelled"):
                self.orders[oid]["status"] = "Cancelled"
                self._announce(conn, oid)

    def _on_AllOpenOrdersRequest(self, conn, m) -> None:
        for oid, st in self.orders.items():
            if st["status"] not in ("Filled", "Cancelled"):
                self._announce(conn, oid)
        conn.send(53, PB("OpenOrdersEnd")())

    def add_manual_order(self, key: str, action: str, quantity: float, price: float, account: str = ACCOUNT1) -> int:
        """An order the owner put by hand in IBKR: it shows up in `reqAllOpenOrders`."""
        d = next(x for x in self.contract_defs if x["symbol"] == key.split(":")[0] and x["sec_type"] == "STK")
        order = PB("Order")()
        self._next_order_id += 1
        oid = self._next_order_id
        order.orderId, order.action, order.totalQuantity, order.orderType = oid, action, str(quantity), "LMT"
        order.lmtPrice, order.tif, order.transmit, order.account, order.clientId = price, "DAY", True, account, 0
        self._perm += 1
        self.orders[oid] = {"contract": self._contract_proto(d), "order": order, "status": "Submitted", "filled": 0.0, "quantity": quantity,
                            "avg": 0.0, "perm": self._perm, "client": 0, "key": key}
        return oid

    def fill_order(self, order_id: int, shares: float, price: float, commission: float = 1.0) -> None:
        """Fill (part of) a working order: its status, the execution and the commission report arrive as IBKR sends them."""
        def work():
            st = self.orders[order_id]
            st["filled"] += shares
            st["avg"] = price
            st["status"] = "Filled" if st["filled"] >= st["quantity"] else "Submitted"
            self._exec += 1
            exec_id = f"0001e0a1.{self._exec:08x}.01.01"
            self.fills.append({"order_id": order_id, "exec_id": exec_id, "shares": shares, "price": price, "commission": commission})
            for conn in list(self._conns):
                self._announce(conn, order_id)
                conn.send(11, self._exec_msg(-1, self.fills[-1]))
                conn.send(59, self._commission_msg(self.fills[-1]))
        self._run(work)

    def _exec_msg(self, req_id: int, fill: dict):
        st = self.orders[fill["order_id"]]
        msg = PB("ExecutionDetails")()
        msg.reqId = req_id
        msg.contract.CopyFrom(st["contract"])
        e = msg.execution
        e.orderId, e.execId, e.time, e.acctNumber = fill["order_id"], fill["exec_id"], time.strftime("%Y%m%d-%H:%M:%S"), st["order"].account or self.accounts[0]
        e.exchange, e.side, e.shares, e.price = "SMART", "BOT" if st["order"].action == "BUY" else "SLD", str(fill["shares"]), fill["price"]
        e.permId, e.clientId, e.cumQty, e.avgPrice, e.orderRef = st["perm"], 0, str(st["filled"]), st["avg"], st["order"].orderRef
        return msg

    def _commission_msg(self, fill: dict):
        msg = PB("CommissionAndFeesReport")()
        msg.execId, msg.commissionAndFees, msg.currency, msg.realizedPNL = fill["exec_id"], fill["commission"], "USD", 0.0
        return msg

    def _on_ExecutionRequest(self, conn, m) -> None:
        for fill in self.fills:
            conn.send(11, self._exec_msg(m.reqId, fill))
            conn.send(59, self._commission_msg(fill))
        end = PB("ExecutionDetailsEnd")()
        end.reqId = m.reqId
        conn.send(55, end)
