"""Plain records of the IBKR session: what `IbkrSession` hands to the data adapter, the order connector and the P&L reader.

Nothing here knows the library behind the session (`_lib.py` is the only file that imports it). A value IBKR did not give is None, never 0.
Quantities and money are Decimal; prices of ticks and bars are float (what the market layer already uses).
`account` fields hold an IBKR account number: they stay inside the connector (`hokma.broker.external` masks them); nothing here is logged.
"""
from dataclasses import dataclass, field
from decimal import Decimal

EQUITY, OPTION, FUTURE = "equity", "option", "future"


@dataclass(frozen=True)
class ContractSpec:
    """One instrument, as Hokma asks for it. `con_id` makes it exact (a futures contract is always asked by `con_id`).
    `expiry` is YYYYMMDD for an option, YYYYMM or YYYYMMDD for a future. `exchange` None means SMART for shares and options."""
    kind: str
    symbol: str
    con_id: int | None = None
    exchange: str | None = None
    currency: str = "USD"
    expiry: str | None = None
    strike: float | None = None
    right: str | None = None                  # "C" | "P"
    multiplier: str | None = None
    trading_class: str | None = None
    local_symbol: str | None = None
    primary_exchange: str | None = None


@dataclass(frozen=True)
class ContractInfo:
    """`reqContractDetails` answer for one contract: the filled spec plus the contract's own tick, hours and names."""
    spec: ContractSpec
    min_tick: Decimal | None = None
    multiplier: Decimal | None = None
    long_name: str | None = None
    time_zone: str | None = None
    trading_hours: str | None = None          # IBKR text: "20261210:0930-20261210:1600;20261211:CLOSED"
    liquid_hours: str | None = None
    contract_month: str | None = None
    last_trade_date: str | None = None
    under_con_id: int | None = None


@dataclass(frozen=True)
class OptionChain:
    """`reqSecDefOptParams` answer for one exchange: expirations (YYYYMMDD) and strikes of an underlying."""
    exchange: str
    underlying_con_id: int
    trading_class: str
    multiplier: str
    expirations: tuple[str, ...]
    strikes: tuple[float, ...]


@dataclass(frozen=True)
class MarketTick:
    """The last known value of every field of one instrument, whole (never a partial message). `market_data_type`: 1 live, 2 frozen,
    3 delayed, 4 delayed frozen (None until IBKR says). Option fields are IBKR's own computation (model greeks); `open_interest`
    is the call or put open interest that matches the contract's right."""
    ts_ms: int
    bid: float | None = None
    ask: float | None = None
    last: float | None = None
    mark: float | None = None
    bid_size: float | None = None
    ask_size: float | None = None
    last_size: float | None = None
    volume: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    market_data_type: int | None = None
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    theoretical: float | None = None
    underlying_price: float | None = None
    open_interest: float | None = None
    option_volume: float | None = None
    last_ts_ms: int | None = None


@dataclass(frozen=True)
class BarRecord:
    start_ms: int
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None


@dataclass(frozen=True)
class BarsUpdate:
    """A change of a kept-up-to-date bar series. `bars` is the whole series on `initial`, else the last two bars (the one that was
    closed by a new bar, and the new one) or just the last. `has_new_bar`: a bar started with this update."""
    key: str
    bars: tuple[BarRecord, ...]
    has_new_bar: bool
    initial: bool


@dataclass(frozen=True)
class AccountValueRecord:
    account: str
    tag: str
    value: str
    currency: str


@dataclass(frozen=True)
class PositionRecord:
    """A line of the portfolio cache (`updatePortfolio`): everything is IBKR's own number."""
    account: str
    spec: ContractSpec
    position: Decimal | None
    market_price: Decimal | None
    market_value: Decimal | None
    average_cost: Decimal | None
    unrealized_pnl: Decimal | None
    realized_pnl: Decimal | None


@dataclass(frozen=True)
class PnlRecord:
    """`reqPnL`: day, open and realized P&L of the account as IBKR streams them. `updated_at` is a monotonic clock reading
    (`time.monotonic()`) of the last update, for the freshness rule."""
    daily: Decimal | None
    unrealized: Decimal | None
    realized: Decimal | None
    updated_at: float


@dataclass(frozen=True)
class PnlSingleRecord:
    """`reqPnLSingle`: one position's P&L (about once a second)."""
    con_id: int
    position: Decimal | None
    daily: Decimal | None
    unrealized: Decimal | None
    realized: Decimal | None
    value: Decimal | None
    updated_at: float


@dataclass(frozen=True)
class OrderSpec:
    """An ordinary order and nothing else: no algorithm, no condition, no adjustment (those fields do not exist here).
    `parent_index` points at another order of the same group (a bracket child); `transmit` is the IBKR flag (a bracket sends
    every order with False but the last). `order_type`: MKT | LMT | STP | STP LMT. `stop_price` is IBKR's auxPrice."""
    action: str                               # BUY | SELL
    quantity: Decimal
    order_type: str
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    tif: str = "DAY"                          # DAY | GTC
    account: str | None = None
    order_ref: str | None = None
    parent_index: int | None = None
    oca_group: str | None = None
    oca_type: int = 1                         # 1: cancel the others with block (see PROTOCOL.md)
    transmit: bool = True
    outside_rth: bool = False


@dataclass(frozen=True)
class OrderRecord:
    order_id: int
    perm_id: int | None
    parent_id: int | None
    account: str | None
    spec: ContractSpec
    action: str
    quantity: Decimal | None
    order_type: str
    limit_price: Decimal | None
    stop_price: Decimal | None
    tif: str | None
    status: str                               # IBKR text: PendingSubmit, PreSubmitted, Submitted, Filled, Cancelled, Inactive, ...
    filled: Decimal | None
    remaining: Decimal | None
    avg_fill_price: Decimal | None
    oca_group: str | None
    order_ref: str | None
    why_held: str | None
    error_code: int | None = None             # the last error code IBKR sent about this order, if any


@dataclass(frozen=True)
class FillRecord:
    """One execution. The commission arrives later as a `CommissionRecord` with the same `exec_id`."""
    exec_id: str
    order_id: int | None
    perm_id: int | None
    order_ref: str | None
    account: str | None
    spec: ContractSpec
    side: str                                 # BOT | SLD as IBKR says
    shares: Decimal | None
    price: Decimal | None
    time_ms: int | None


@dataclass(frozen=True)
class CommissionRecord:
    exec_id: str
    commission: Decimal | None
    currency: str | None
    realized_pnl: Decimal | None


@dataclass(frozen=True)
class WhatIfRecord:
    """`whatIfOrder`: margin and commission according to IBKR. Nothing is sent."""
    init_margin_change: Decimal | None
    maint_margin_change: Decimal | None
    equity_with_loan_change: Decimal | None
    init_margin_after: Decimal | None
    commission: Decimal | None
    min_commission: Decimal | None
    max_commission: Decimal | None
    currency: str | None
    warning: str | None


@dataclass(frozen=True)
class OrderIssue:
    """An error IBKR sent about an order. `kind`: precaution (held or refused by the order precautions of Gateway), read_only,
    rejected, cancel_refused or other. `text` already went through the scrubber."""
    order_id: int
    code: int
    kind: str
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class SymbolIssue:
    """IBKR refused or ended the stream of one key. `kind`: not_entitled, unknown, limit or other."""
    key: str
    code: int
    kind: str
