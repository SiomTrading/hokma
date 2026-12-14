"""A strategy of a desk that takes its entries by itself (task 3784, Hokma 1.8.19).

The owner says in the chat "put the strategy X live in the desk Y with the account Sim101"; `start` writes one row (live_strategy_runs) and the server does the rest: every few
seconds `tick` looks at the running rows and, when a bar of the run has just closed, it loads the closed bars (the NinjaTrader 8 data that the AddOn pushed first, else the chain
of sources of the chart: never invented), runs the strategy over them like the backtest does, and sends what the LAST bar decided through `hokma.exec.submit`: the one door of the
orders, with the same hard limits as the agents of a desk (orders switch of the broker, capital, stop, loss of the day, size). An entry goes as a normal order (market, limit or stop) with
its stop and its target in the same order: NinjaTrader places them as an OCO when the entry fills. Never an ATM.

What it does not do, on purpose: it keeps no copy of the orders and does not reconcile them. It reads what the account holds from the broker at each bar and decides from that: a position
that exists is never entered again, a working order of the contract stops a second entry. The bar it already handled is saved before the order leaves, so a restart or a slow answer never
repeats an entry (at most once per bar). A bar that arrives late, or data that is older than the bar, is not traded.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

log = logging.getLogger("hokma.exec.live_strategy")

BROKER_KIND = "ninjatrader"
LIVE_KINDS = ("ninjatrader", "sim")             # task 3799 (SPEC-044, Hokma 1.8.23): a run goes to the account of NinjaTrader 8 or to the Sim of Hokma; the Sim first, the real one behind the orders switch of its broker
WARM_DAYS = 7                                   # the window of bars the strategy is replayed over (calendar days): a strategy that keeps a state (a VWAP of the session) needs the bars of the days before
MAX_BAR_SECONDS = 3600
LATE_MIN_SECONDS = 120                          # a bar older than this (or half of its length, the longer) when the data reaches Hokma is not traded
RETRY_SECONDS = (3, 10, 25, 60, 110)            # when, after the close of a bar, the data is asked again while it has not arrived
ZERO = Decimal(0)


class LiveStrategyError(ValueError):
    """The run cannot start or stop. `code` is stable."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(f"{code}: {text}")
        self.code, self.text = code, text


# ---------------------------------------------------------------------------------------------------------------------- the rows

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse(text: Any) -> datetime | None:
    if not text:
        return None
    return datetime.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def _view(row: dict[str, Any]) -> dict[str, Any]:
    return {"run_id": row["id"], "desk_id": row["desk_id"], "account_id": row["account_id"], "strategy_id": row["strategy_id"], "contract_id": row["contract_id"], "bar": row["bar"],
            "params": json.loads(row["params_json"] or "{}"), "status": row["status"], "last_bar_at": row["last_bar_at"], "last_event": row["last_event"],
            "last_event_at": row["last_event_at"], "orders_sent": row["orders_sent"], "started_at": str(row["started_at"]), "stopped_at": None if row["stopped_at"] is None else str(row["stopped_at"])}


def bar_seconds(bar: Any) -> int:
    from hokma.backtest.spec import SpecError, bar_seconds as seconds

    try:
        value = seconds(str(bar))
    except SpecError as exc:
        raise LiveStrategyError("bad_bar", str(exc)) from None
    if value < 60 or value > MAX_BAR_SECONDS or value % 60:
        raise LiveStrategyError("bad_bar", "a live strategy runs on bars of 1 minute to 1 hour, in whole minutes (1m, 5m, 15m, 1h)")
    return value


def registry():
    """The strategies a desk can run: the ones of the kit and the generated ones that were approved."""
    from hokma.factory.spec import default_registry

    return default_registry()


def start(desk_id: Any, strategy_id: Any, account_id: Any, symbol: Any = "NQ", bar: Any = "5m", params: Any = None, *, who: str = "owner", db: Any = None) -> dict[str, Any]:
    """Put a strategy live in a desk with an account of SiomTrading Futures (NinjaTrader 8). Refuses, with the reason, what cannot run; changes nothing then."""
    from hokma.broker import desk_accounts, owner_orders, service
    from hokma.broker.service import BrokerError
    from hokma.db import get_database
    from hokma.exec import submit
    from hokma.factory import user_rules
    from hokma.factory.params import ParamError, validate

    database = db or get_database()
    if isinstance(desk_id, bool) or not isinstance(desk_id, int) or isinstance(account_id, bool) or not isinstance(account_id, int):
        raise LiveStrategyError("bad_input", "desk_id and account_id are ids (see desk_list and broker_list)")
    if not isinstance(strategy_id, str) or not 1 <= len(strategy_id) <= 80:
        raise LiveStrategyError("bad_input", "strategy_id is the id of a strategy (see factory_list, or the registry id of a version of the bank)")
    if params is not None and not isinstance(params, dict):
        raise LiveStrategyError("bad_input", "params is an object with the parameters of the strategy")
    bar_seconds(bar)
    try:
        contract = owner_orders.contract_of(symbol)
    except BrokerError as exc:
        raise LiveStrategyError(exc.code, "the instrument is not one Hokma knows: use a futures root (NQ, MNQ) or a contract (NQ 12-26)") from None
    if not contract.startswith("FUT:"):
        raise LiveStrategyError("bad_instrument", "a live strategy trades a future of NinjaTrader (NQ, MNQ, ES...)")
    found = registry().entries.get(strategy_id)
    if found is None or found.kind != "strategy":
        raise LiveStrategyError("unknown_strategy", f"{strategy_id!r} is not a strategy that can run live (see factory_list; a generated one must be approved)")
    try:
        user_rules.live_gate(strategy_id, db=database)
        values = validate(found.cls.SCHEMA, {**dict(found.params), **dict(params or {})})
    except (ParamError, user_rules.UserRuleError) as exc:
        raise LiveStrategyError("bad_strategy", str(exc)[:300]) from None
    if submit.profile_line(database, desk_id) is None:
        raise LiveStrategyError("no_line", "the desk has no line set (desk_profile)")
    with database.read() as u:
        desk = u.desks.find(desk_id)
        if desk is None:
            raise LiveStrategyError("desk_not_found", f"no desk {desk_id}")
        if desk.status != "active":
            raise LiveStrategyError("desk_inactive", "the desk is not active")
        try:
            broker, account = service.broker_of(u, desk_id, account_id)
        except BrokerError as exc:
            raise LiveStrategyError(exc.code, "the account is not one of this desk: add it first with desk_add_account") from None
        if broker.kind not in LIVE_KINDS:
            raise LiveStrategyError("not_ninjatrader", "a live strategy trades through an account of SiomTrading Futures (NinjaTrader 8) or of the Sim of Hokma")
        if account.status != "active" or not service.orders_enabled(broker.row):
            raise LiveStrategyError("orders_off", "the orders switch of the broker is off or the account is not active: the owner turns it on in Connections, Agents can trade in this account")
    with database.read() as u:
        if u.session.one("SELECT id FROM live_strategy_runs WHERE desk_id = :d AND strategy_id = :s AND status = 'running'", {"d": desk_id, "s": strategy_id}) is not None:
            raise LiveStrategyError("already_running", "that strategy is already running in this desk: stop it first or leave it as it is")
    desk_accounts.bind_strategy(desk_id, strategy_id, account_id, db=database)          # the Strategies screen reads this link to say that it is on
    try:
        with database.write() as u:
            run_id = u.session.insert("live_strategy_runs", {"desk_id": desk_id, "account_id": account_id, "strategy_id": strategy_id, "contract_id": contract, "bar": str(bar),
                                                         "params_json": json.dumps(values, sort_keys=True, default=str), "status": "running", "last_event": "started",
                                                         "last_event_at": _stamp(_now()), "orders_sent": 0, "started_by": str(who)[:80]})
    except Exception as exc:                                                                  # noqa: BLE001  (the unique index: two chats asked at the same moment)
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise LiveStrategyError("already_running", "that strategy is already running in this desk") from None
        raise
    return get(run_id, db=database)


def get(run_id: int, *, db: Any = None) -> dict[str, Any]:
    from hokma.db import get_database

    with (db or get_database()).read() as u:
        row = u.session.one("SELECT * FROM live_strategy_runs WHERE id = :i", {"i": run_id})
    if row is None:
        raise LiveStrategyError("run_not_found", f"no live run {run_id}")
    return _view(row)


def list_runs(desk_id: int | None = None, *, running_only: bool = False, db: Any = None) -> list[dict[str, Any]]:
    from hokma.db import get_database

    sql, params = "SELECT * FROM live_strategy_runs WHERE 1 = 1", {}
    if desk_id is not None:
        sql, params["d"] = sql + " AND desk_id = :d", desk_id
    if running_only:
        sql += " AND status = 'running'"
    with (db or get_database()).read() as u:
        return [_view(r) for r in u.session.query(sql + " ORDER BY id DESC LIMIT 100", params)]


def stop(run_id: Any = None, desk_id: Any = None, strategy_id: Any = None, *, db: Any = None) -> dict[str, Any]:
    """Stop a run (by its id, or by the desk and the strategy). It stops deciding: the position it holds and its stop and target stay at the broker."""
    from hokma.db import get_database

    database = db or get_database()
    with database.write() as u:
        if run_id is not None:
            row = u.session.one("SELECT id, status FROM live_strategy_runs WHERE id = :i", {"i": run_id})
        else:
            if desk_id is None or strategy_id is None:
                raise LiveStrategyError("bad_input", "say the run_id, or the desk_id and the strategy_id")
            row = u.session.one("SELECT id, status FROM live_strategy_runs WHERE desk_id = :d AND strategy_id = :s AND status = 'running' ORDER BY id DESC",
                                {"d": desk_id, "s": strategy_id})
        if row is None:
            raise LiveStrategyError("run_not_found", "no run like that")
        if row["status"] != "running":
            raise LiveStrategyError("not_running", "that run was already stopped")
        u.session.execute("UPDATE live_strategy_runs SET status = 'stopped', stopped_at = :t, last_event = 'stopped', last_event_at = :t WHERE id = :i", {"i": row["id"], "t": _stamp(_now())})
        full = u.session.one("SELECT desk_id, strategy_id, account_id FROM live_strategy_runs WHERE id = :i", {"i": row["id"]})
        u.session.execute("UPDATE desk_strategy_runs SET state = 'stopped', stopped_at = :t, stopped_reason = 'stopped' WHERE desk_id = :d AND registry_id = :s AND account_id = :a AND state = 'running'",
                          {"t": _stamp(_now()), "d": full["desk_id"], "s": full["strategy_id"], "a": full["account_id"]})          # the owner's switch follows the engine: a restart never revives a run that was stopped (from the chat or the screen)
    _state.pop(int(row["id"]), None)
    return get(int(row["id"]), db=database)


def _event(database: Any, run_id: int, text: str, *, bar_at: datetime | None = None, sent: int = 0) -> None:
    sets, values = "last_event = :e, last_event_at = :t, orders_sent = orders_sent + :n", {"i": run_id, "e": text[:400], "t": _stamp(_now()), "n": sent}
    if bar_at is not None:
        sets, values["b"] = sets + ", last_bar_at = :b", _stamp(bar_at)
    with database.write() as u:
        u.session.execute(f"UPDATE live_strategy_runs SET {sets} WHERE id = :i AND status = 'running'", values)


# ------------------------------------------------------------------------------------------------------------ what the last bar decided

@dataclasses.dataclass
class _Sim:
    """What the strategy believes it holds while it is replayed over the past bars: its own entries filled at the open of the next bar and left by their stop or target. Nothing real."""

    sheet: Any
    qty: Decimal = ZERO
    avg: Decimal = ZERO
    stop: Decimal | None = None
    target: Decimal | None = None
    pending: list[tuple[Any, Decimal]] = dataclasses.field(default_factory=list)

    def position(self, contract_id: str):
        from hokma.factory.strategy import Position

        return None if self.qty == 0 else Position(contract_id, self.qty, self.avg)

    def _close(self) -> None:
        self.qty, self.avg, self.stop, self.target = ZERO, ZERO, None, None

    def _level(self, unit: Any, side: str, kind: str, entry: Decimal) -> Decimal | None:
        from hokma.factory.orders import protective_price

        if unit is None:
            return None
        try:
            return protective_price(unit, side=side, kind=kind, entry=entry, sheet=self.sheet)       # type: ignore[arg-type]
        except Exception:                                                                       # noqa: BLE001  (a level the replay cannot work out is no level)
            return None

    def bar(self, open_: Decimal, high: Decimal, low: Decimal) -> None:
        """The bar opens: what the last bar decided is filled; then the stop or the target of what is held may be reached in it."""
        for intent, qty in self.pending:
            signed = qty if intent.side == "buy" else -qty
            if self.qty != 0 and (self.qty > 0) != (signed > 0):                            # the other side: it closes, and what is left opens
                closing = min(abs(self.qty), qty)
                self.qty += signed * closing / qty if qty else ZERO
                if self.qty == 0:
                    self._close()
                left = qty - closing
                if intent.reduce_only or left <= 0:
                    continue
                signed = left if intent.side == "buy" else -left
            elif self.qty != 0:
                continue                                                                      # the same side: it never adds
            if intent.reduce_only:
                continue
            self.qty, self.avg = signed, open_
            self.stop, self.target = self._level(intent.sl, intent.side, "sl", open_), self._level(intent.tp, intent.side, "tp", open_)
        self.pending = []
        if self.qty > 0:
            if self.stop is not None and low <= self.stop:
                self._close()
            elif self.target is not None and high >= self.target:
                self._close()
        elif self.qty < 0:
            if self.stop is not None and high >= self.stop:
                self._close()
            elif self.target is not None and low <= self.target:
                self._close()


def last_intents(strategy: Any, frame: pd.DataFrame, *, contract_id: str, params: dict[str, Any], span: timedelta, sheet: Any, position: Any, equity: Decimal) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """What the strategy decides on the LAST bar of `frame`, the way the backtest feeds it: every bar in order, the strategy seeing its own simulated entries on the bars before and the
    REAL position on the last one. Returns the intents and the last value of the indicators (an ATR distance needs it)."""
    from hokma.backtest.runner import bars_of
    from hokma.factory.orders import OrderIntent, intent_quantity
    from hokma.factory.params import validate
    from hokma.factory.strategy import BadStrategy, InitContext, build_context, check_strategy, compute_indicator

    values = validate(check_strategy(strategy), params)
    init = InitContext(values)
    strategy.init(init)
    arrays = {name: frame[name].to_numpy(dtype="float64") for name in ("open", "high", "low", "close", "volume")}
    times = [ts.to_pydatetime() + span for ts in frame.index]
    computed: dict[str, np.ndarray] = {}
    for decl in init.indicators:
        computed[decl.name] = compute_indicator(decl, arrays, computed)
    prepare = getattr(strategy, "prepare", None)
    if prepare is not None:                                                                   # a strategy in pandas gives its signals for the whole table at once
        prepare(bars_of(frame), int(span.total_seconds() * 1_000_000_000))
    wait, count, sim = max(init.warmup_bars, 1), len(times), _Sim(sheet)
    if count < wait + 1:
        raise LiveStrategyError("not_enough_bars", f"{count} closed bars: the strategy needs {wait + 1} to decide")
    for cursor in range(1, count + 1):
        i, last = cursor - 1, cursor == count
        sim.bar(Decimal(repr(float(arrays["open"][i]))), Decimal(repr(float(arrays["high"][i]))), Decimal(repr(float(arrays["low"][i]))))
        if cursor < wait:
            continue
        ctx = build_context(cursor=cursor, times=times, contract_id=contract_id, bars=arrays, indicators=computed, params=values,
                            position=position if last else sim.position(contract_id), equity=equity)
        emitted = strategy.on_bar(ctx)
        intents = () if emitted is None else tuple(emitted)
        if not all(isinstance(x, OrderIntent) for x in intents):
            raise BadStrategy(f"{type(strategy).__name__}.on_bar must return a list of OrderIntent")
        if last:
            return intents, {name: float(series[i]) for name, series in computed.items() if np.isfinite(series[i])}
        close = Decimal(repr(float(arrays["close"][i])))
        for intent in intents:
            try:
                sim.pending.append((intent, intent_quantity(intent, sheet=sheet, price=close, equity=equity)[0]))
            except Exception:                                                                 # noqa: BLE001  (a size the replay cannot work out is no order of the replay)
                continue
    return (), {}


def proposals_of(intents: Sequence[Any], *, row: dict[str, Any], line: str, sheet: Any, price: Decimal, equity: Decimal, atr: Decimal | None, held: Decimal,
                 working: bool, bar_at: datetime, broker_kind: str = BROKER_KIND) -> tuple[list[Any], list[str]]:
    """The proposals that go out for the intents of the last bar, and what was left out and why. An entry on the side the account already holds, or while an order of the contract is
    still working, is left out (it never adds and never doubles an entry); a close that goes with an opposite entry leaves first."""
    from hokma.backtest.broker_bridge import to_proposal
    from hokma.factory.orders import Size, SizeType, intent_quantity

    out: list[Any] = []
    notes: list[str] = []
    for intent in intents:
        try:
            qty = intent_quantity(intent, sheet=sheet, price=price, equity=equity, atr=atr)[0]
        except Exception as exc:                                                              # noqa: BLE001
            notes.append(f"no_size: {str(exc)[:120]}")
            continue
        if qty <= 0:
            notes.append("no_size: the size rounds to zero")
            continue
        opposite = held != 0 and ((held > 0) == (intent.side == "sell"))
        if held != 0 and not opposite:
            notes.append("entry_ignored: the account already holds that side")
            continue
        parts = [intent]
        if opposite and not intent.reduce_only:                                              # a reversal: the close first, then what is left opens
            closing = min(abs(held), qty)
            parts = [dataclasses.replace(intent, size=Size(SizeType.CONTRACTS, closing), reduce_only=True, sl=None, tp=None)]
            if qty > closing:
                parts.append(dataclasses.replace(intent, size=Size(SizeType.CONTRACTS, qty - closing)))
        elif intent.reduce_only and held == 0:
            notes.append("close_ignored: nothing to close")
            continue
        for part in parts:
            opens = not part.reduce_only
            if opens and working:
                notes.append("entry_waits: an order of the contract is still working")
                continue
            proposal = to_proposal(part, desk_id=row["desk_id"], line=line, broker_kind=broker_kind, sheet=sheet, price=price, equity=equity, atr=atr, held_qty=held,
                                   created_by=f"strategy:{row['strategy_id']}"[:80])
            out.append(dataclasses.replace(proposal, strategy_key=row["strategy_id"], thesis=f"{row['strategy_id']} live on {row['bar']} bars: signal on the bar of {_stamp(bar_at)} UTC"))
    return out, notes


def _load(contract: str, bar: str, *, start: datetime, end: datetime, as_of: datetime):
    from hokma.backtest import data_feed

    return data_feed.load(contract, bar, start=start, end=end, as_of=as_of)


def _account_state(database: Any, row: dict[str, Any], contract: str) -> tuple[Decimal, Decimal, bool, Decimal | None]:
    """What the broker says now: the signed quantity held of the contract and its average price, whether an order of it is working, and the equity of the account."""
    from hokma.exec import submit
    from hokma.exec.guards import _DONE

    with submit.open_broker(database, row["desk_id"], row["account_id"]) as live:
        broker, account = live
        mine = [p for p in broker.positions(account.id) if p.contract_id == contract]
        held = sum((Decimal(repr(float(p.qty))) for p in mine), ZERO)
        avg = ZERO if held == 0 else sum((Decimal(repr(float(p.avg_price))) * abs(Decimal(repr(float(p.qty)))) for p in mine), ZERO) / sum((abs(Decimal(repr(float(p.qty)))) for p in mine), ZERO)
        working = any(o.contract_id == contract and str(o.status or "").upper() not in _DONE for o in (broker.orders(account.id) or ()))
        equity = broker.balance(account.id).equity
    return held, avg, working, None if equity is None else Decimal(repr(float(equity)))


def _kind_of(database: Any, row: dict[str, Any]) -> str:
    """The kind of broker of the account of the run (ninjatrader or sim): the proposal is shaped for the connector that will take it."""
    from hokma.exec import submit

    with submit.open_broker(database, row["desk_id"], row["account_id"]) as live:
        return live[0].kind if live[0].kind in LIVE_KINDS else BROKER_KIND


def evaluate(row: dict[str, Any], *, db: Any, now: datetime | None = None, loader: Callable[..., Any] | None = None) -> str | None:
    """One pass over one running row. Returns what happened (None when it was not the moment). Never raises: a failure is the last event of the run."""
    from hokma.backtest.runner import sheet_of
    from hokma.exec import submit
    from hokma.exec.submit import SENT_STATUSES

    now = now or _now()
    span = timedelta(seconds=bar_seconds(row["bar"]))
    seconds = int(span.total_seconds())
    closed_edge = datetime.fromtimestamp((int(now.timestamp()) // seconds) * seconds, tz=timezone.utc)
    expected = closed_edge - span                                                            # the open of the bar that closed last
    last = _parse(row["last_bar_at"])
    if last is not None and last >= expected:
        return None
    state = _state.setdefault(int(row["id"]), {"bar": None, "tries": 0, "misses": 0})
    if state["bar"] != expected:
        state.update(bar=expected, tries=0)
    since = (now - closed_edge).total_seconds()
    if since > max(LATE_MIN_SECONDS, seconds / 2):                                            # a bar that is this old when Hokma meets it is not traded: the market is closed or the data is late
        state["misses"] += 1
        _event(db, row["id"], f"no_bar: the bar of {_stamp(expected)} UTC did not arrive in time (market closed or data late): not traded", bar_at=expected)
        return "no_bar"
    allowed = RETRY_SECONDS if state["misses"] == 0 else RETRY_SECONDS[2:3]                   # while the market is closed the data is asked once per bar, not five times
    due = [s for s in allowed if s <= since]
    if len(due) <= state["tries"]:
        return None
    state["tries"] = len(due)
    contract = row["contract_id"]
    try:
        loaded = (loader or _load)(contract, row["bar"], start=now - timedelta(days=WARM_DAYS), end=now, as_of=now)
        frame = loaded.frame[["open", "high", "low", "close", "volume"]]
        frame = frame[frame.index + span <= now]                                              # closed bars only
    except Exception as exc:                                                                  # noqa: BLE001  (no data is an event of the run, never a crash of the loop)
        _event(db, row["id"], f"no_data: {type(exc).__name__}: {str(exc)[:200]}")
        return "no_data"
    if frame.empty or (last is not None and frame.index[-1].to_pydatetime() <= last):
        return None                                                                           # the bar has not reached Hokma yet: it asks again
    bar_at = frame.index[-1].to_pydatetime()
    if bar_at < expected:
        return None                                                                           # the newest closed bar is an old one: the data is late, it asks again until the window ends
    if not _complete(loader or _load, contract, bar_at, span, now):
        return None                                                                           # a bar of 5 minutes made of 4 minute bars is not the bar: it asks again
    state["misses"] = 0
    _event(db, row["id"], f"bar {_stamp(bar_at)} UTC", bar_at=bar_at)                         # saved before anything leaves: at most one decision per bar
    try:
        return _decide(row, frame, bar_at, span=span, database=db, now=now, sheet=sheet_of(contract, now.date()), sent_statuses=SENT_STATUSES, submit_module=submit)
    except Exception as exc:                                                                  # noqa: BLE001
        log.warning("live strategy %s failed on its bar: %s", row["id"], type(exc).__name__)
        _event(db, row["id"], f"error: {type(exc).__name__}: {str(exc)[:300]}")
        return "error"


def _complete(load: Callable[..., Any], contract: str, bar_at: datetime, span: timedelta, now: datetime) -> bool:
    """Whether the data holds the LAST minute of the bar. The bars of NinjaTrader 8 are folded from the minute bars the AddOn pushes, and the fold of a bar closes by the clock: a bar that is
    still missing its last minute would be traded with a wrong high, low or close. A source that serves no minute bars is not asked twice: the bar it gave is the bar."""
    if span <= timedelta(minutes=1):
        return True
    try:
        minutes = load(contract, "1m", start=bar_at, end=now, as_of=now).frame
    except Exception:                                                                         # noqa: BLE001  (no minute bars from this source: nothing to check against)
        return True
    return bool(len(minutes)) and minutes.index[-1].to_pydatetime() >= bar_at + span - timedelta(minutes=1)


def _decide(row: dict[str, Any], frame: pd.DataFrame, bar_at: datetime, *, span: timedelta, database: Any, now: datetime, sheet: Any, sent_statuses: Any, submit_module: Any) -> str:
    from hokma.broker.service import Who

    params = json.loads(row["params_json"] or "{}")
    contract = row["contract_id"]
    held, avg, working, equity = _account_state(database, row, contract)
    equity = equity if equity is not None and equity > 0 else Decimal(100000)
    from hokma.factory.strategy import Position

    position = None if held == 0 else Position(contract, held, avg)
    strategy = registry().build(row["strategy_id"], params)
    intents, values = last_intents(strategy, frame, contract_id=contract, params=params, span=span, sheet=sheet, position=position, equity=equity)
    if not intents:
        _event(database, row["id"], f"no_signal on the bar {_stamp(bar_at)} UTC")
        return "no_signal"
    line = submit_module.profile_line(database, row["desk_id"]) or "DT"
    price = Decimal(repr(float(frame["close"].iloc[-1])))
    atr = values.get("atr")
    proposals, notes = proposals_of(intents, row=row, line=line, sheet=sheet, price=price, equity=equity, atr=None if atr is None else Decimal(repr(atr)), held=held, working=working, bar_at=bar_at,
                                    broker_kind=_kind_of(database, row))
    sent, said = 0, list(notes)
    for proposal in proposals:
        with database.read() as u:                                                           # a stop that arrived while the bar was being worked on is respected before each order
            still = u.session.one("SELECT status FROM live_strategy_runs WHERE id = :i", {"i": row["id"]})
        if still is None or still["status"] != "running":
            said.append("stopped before sending")
            break
        result = submit_module.submit(proposal, who=Who(), db=database, account_id=row["account_id"])
        said.append(f"{proposal.legs[0].side} {proposal.legs[0].qty} {proposal.order_type}: {result.status} {result.code}".strip())
        if result.status in sent_statuses:
            sent += 1
        elif result.status == "refused":
            said[-1] += f" ({result.why[:120]})"
    _event(database, row["id"], f"bar {_stamp(bar_at)} UTC: " + "; ".join(said or ["nothing to send"]), sent=sent)
    return "sent" if sent else "not_sent"


_state: dict[int, dict[str, Any]] = {}
_tick_lock = threading.Lock()


def tick(db: Any = None, *, now: datetime | None = None, loader: Callable[..., Any] | None = None) -> list[tuple[int, str | None]]:
    """Look at every running row once. Called by the server every few seconds; the tests call it with their own clock and loader."""
    from hokma.db import get_database

    database = db or get_database()
    if not _tick_lock.acquire(blocking=False):
        return []
    try:
        out: list[tuple[int, str | None]] = []
        with database.read() as u:
            rows = u.session.query("SELECT * FROM live_strategy_runs WHERE status = 'running' ORDER BY id")
        for row in rows:
            out.append((int(row["id"]), evaluate(row, db=database, now=now, loader=loader)))
        return out
    finally:
        _tick_lock.release()


async def keep_running(app: Any, interval: float = 5.0) -> None:
    """The task of the app: it looks at the running strategies every few seconds."""
    while True:
        try:
            await asyncio.to_thread(tick, app.state.db)
        except Exception:                                                                      # noqa: BLE001
            log.exception("a pass of the live strategies failed")
        await asyncio.sleep(interval)
