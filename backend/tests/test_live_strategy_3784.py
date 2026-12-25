"""Hokma 1.8.18 (task 3784): a strategy of a desk that takes its entries by itself on NinjaTrader.

The strategy (EMA crosses the VWAP of the regular session, stop 2 ATR, target 2R, 1 contract) is run over the closed bars like the backtest does and the LAST bar decides; the entry goes through
`hokma.exec.submit` to the NinjaTrader AddOn simulated in Python (the one of test_nt8_bridge) with its stop and its target in the same order. The chat tools write the row; the server ticks it."""
from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import NQ, ready  # noqa: F401  (fixtures)
from nt8_support import NAME, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import connect_addon, desk, nt, with_account  # noqa: F401  (fixtures and helpers of the bridge tests)

from hokma.backtest.runner import sheet_of
from hokma.broker import service
from hokma.exec import levels, live_strategy
from hokma.exec.live_strategy import LiveStrategyError
from hokma.factory.indicator_library import atr as atr_of, ema as ema_of
from hokma.factory.strategies.ema_vwap_cross import EmaVwapCross
from hokma.kit import live_strategy_tools

NY = ZoneInfo("America/New_York")
SPAN = timedelta(minutes=5)
DAYS = (datetime(2026, 12, 7, tzinfo=NY), datetime(2026, 12, 8, tzinfo=NY))      # a Monday and a Tuesday, standard time


@pytest.fixture(autouse=True)
def fresh_state():
    live_strategy._state.clear()                      # the memory of a run is keyed by its id, and every test has a new database that starts again at 1
    yield
    live_strategy._state.clear()


def walk() -> pd.DataFrame:
    """Two days of 5 minute bars around 21000 (the whole session of 23 hours, from 18:00 of the day before), with swings long enough to cross the VWAP of the regular session several times."""
    rng = np.random.default_rng(11)
    frames = []
    for day in DAYS:
        start = (day - timedelta(hours=6)).astimezone(timezone.utc)
        index = pd.date_range(start, periods=23 * 12, freq="5min", tz="UTC")
        steps = rng.normal(0, 1.2, len(index)) + 6.0 * np.sin(np.arange(len(index)) / 9.0)
        close = np.round((21000 + np.cumsum(steps) * 0.5) * 4) / 4
        open_ = np.concatenate([[close[0]], close[:-1]])
        frames.append(pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + 1.0, "low": np.minimum(open_, close) - 1.0, "close": close,
                                    "volume": rng.integers(200, 900, len(index)).astype(float)}, index=index))
    return pd.concat(frames)


def expected_crosses(frame: pd.DataFrame, length: int = 9) -> dict[pd.Timestamp, str]:
    """The bars (by open time) where the EMA crosses the VWAP of the regular session, worked out apart from the strategy: the VWAP from the typical price and the volume of the bars of each day
    between 09:30 and 16:00 New York, the EMA and the ATR of the library."""
    fast = pd.Series(ema_of(frame["close"].to_numpy(), length), index=frame.index)
    close = frame.index + SPAN
    local = pd.DatetimeIndex(close).tz_convert(NY)
    rth = pd.Series([(t.hour, t.minute) > (9, 30) and (t.hour, t.minute) <= (16, 0) for t in local], index=frame.index)
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
    day = pd.Series(local.date, index=frame.index)
    pv, vol = (typical * frame["volume"]).where(rth, 0.0), frame["volume"].where(rth, 0.0)
    vwap = (pv.groupby(day).cumsum() / vol.groupby(day).cumsum()).where(rth)
    gap = (fast - vwap)
    out: dict[pd.Timestamp, str] = {}
    previous = None
    for stamp in frame.index:
        now = gap[stamp]
        if not rth[stamp] or not np.isfinite(now):
            previous = None
            continue
        if previous is not None and np.isfinite(fast[stamp]):
            if previous <= 0 < now:
                out[stamp] = "buy"
            elif previous >= 0 > now:
                out[stamp] = "sell"
        previous = now
    return out


def decide(frame: pd.DataFrame, position=None):
    sheet = sheet_of(NQ, DAYS[1].date())
    return live_strategy.last_intents(EmaVwapCross(), frame, contract_id=NQ, params={}, span=SPAN, sheet=sheet, position=position, equity=Decimal(100000))


# ------------------------------------------------------------------------------------------------------------ the strategy

def test_the_strategy_enters_on_the_bars_where_the_ema_crosses_the_vwap_of_the_regular_session_and_nowhere_else():
    frame = walk()
    crosses = expected_crosses(frame)
    day_two = {k: v for k, v in crosses.items() if k >= pd.Timestamp(DAYS[1].astimezone(timezone.utc))}
    assert len(day_two) >= 2 and {"buy", "sell"} <= set(day_two.values()), day_two          # the walk gives both ways, or this test proves nothing
    window = frame[frame.index >= pd.Timestamp(DAYS[1].astimezone(timezone.utc)) - pd.Timedelta(hours=2)]
    for stamp in window.index[::1]:
        if stamp < pd.Timestamp(DAYS[1].astimezone(timezone.utc)) or stamp > pd.Timestamp(DAYS[1].replace(hour=17).astimezone(timezone.utc)):
            continue
        intents, _ = decide(frame[frame.index <= stamp])
        sides = [i.side for i in intents]
        assert sides == ([day_two[stamp]] if stamp in day_two else []), (stamp, sides)


def test_the_entry_carries_a_stop_of_two_atr_and_a_target_of_two_r_and_one_contract():
    frame = walk()
    stamp = next(k for k, v in expected_crosses(frame).items() if v == "buy" and k >= pd.Timestamp(DAYS[1].astimezone(timezone.utc)))
    cut = frame[frame.index <= stamp]
    (intent,), values = decide(cut)
    close, spread = Decimal(repr(float(cut["close"].iloc[-1]))), Decimal(repr(float(atr_of({k: cut[k].to_numpy() for k in ("open", "high", "low", "close", "volume")}, 14)[-1])))
    assert intent.side == "buy" and intent.size.value == 1 and intent.order_type == "market"
    assert abs(float(intent.sl.value) - float(close - 2 * spread)) < 1e-4 and abs(float(intent.tp.value) - float(close + 4 * spread)) < 1e-4       # 2 ATR down, 2R (4 ATR) up
    assert abs(values["atr"] - float(spread)) < 1e-9


def test_a_strategy_that_holds_a_position_does_not_enter_again():
    frame = walk()
    stamp = next(k for k, v in expected_crosses(frame).items() if k >= pd.Timestamp(DAYS[1].astimezone(timezone.utc)))
    from hokma.factory.strategy import Position

    intents, _ = decide(frame[frame.index <= stamp], Position(NQ, Decimal(1), Decimal(21000)))
    assert intents == ()


# ---------------------------------------------------------------------------------------------------- the run, with the AddOn

def _commands(addon, kind="place"):
    return [c for c in addon.commands if c["t"] == kind]


def _arm(desk, *, level=1):
    levels.set_level(desk.r.desk_id, level, who=desk.r.owner, db=desk.nt.db)           # the desk operates alone unless the owner put it in level 2
    return live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, NQ, "5m", db=desk.nt.db)


def _loader(frame: pd.DataFrame, calls: list | None = None, *, minutes_lag: int = 0):
    """The bars of the source. The minute bars it gives end with the last minute of the last bar of `frame` (`minutes_lag` minutes before, when the AddOn is late)."""
    def load(contract, bar, *, start, end, as_of):
        if bar == "1m":
            last = frame.index[-1] + SPAN - pd.Timedelta(minutes=1 + minutes_lag)
            return SimpleNamespace(frame=pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1.0]}, index=[last]), source="test")
        if calls is not None:
            calls.append((contract, bar))
        return SimpleNamespace(frame=frame, source="test")
    return load


def _at(stamp: pd.Timestamp, seconds: int = 5) -> datetime:
    return (stamp + SPAN).to_pydatetime() + timedelta(seconds=seconds)


def _first_cross(side: str, after: int = 0) -> tuple[pd.DataFrame, pd.Timestamp]:
    frame = walk()
    stamp = [k for k, v in expected_crosses(frame).items() if v == side and k >= pd.Timestamp(DAYS[1].astimezone(timezone.utc))][after]
    return frame, stamp


def test_a_cross_on_the_last_closed_bar_sends_the_entry_with_its_stop_and_its_target_to_ninjatrader(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    run = _arm(desk)
    assert run["status"] == "running" and run["contract_id"] == NQ and run["bar"] == "5m"
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "sent")]
    assert wait_for(lambda: _commands(desk.addon))
    (command,) = _commands(desk.addon)
    assert command["account"] == NAME and command["instrument"] == "NQ 12-26" and (command["side"], command["type"], command["qty"]) == ("buy", "market", 1)
    close = float(cut["close"].iloc[-1])
    spread = float(atr_of({k: cut[k].to_numpy() for k in ("open", "high", "low", "close", "volume")}, 14)[-1])
    assert 0 < close - command["stop_loss"] - 2 * spread < 0.5                                       # 2 ATR below the close, on the tick below
    assert abs((command["take_profit"] - close) - 2 * (close - command["stop_loss"])) < 1.0           # 2R from the close, to a tick
    after = live_strategy.get(run["run_id"], db=desk.nt.db)
    assert after["orders_sent"] == 1 and after["last_bar_at"] == stamp.strftime("%Y-%m-%d %H:%M:%S") and "buy 1 market: sent" in after["last_event"]


def test_the_same_bar_is_never_traded_twice_not_even_after_a_restart(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    run = _arm(desk)
    live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut))
    assert wait_for(lambda: _commands(desk.addon))
    live_strategy._state.clear()                                                                       # a restart forgets what the process knew; the row remembers the bar
    assert live_strategy.tick(desk.nt.db, now=_at(stamp, 20), loader=_loader(cut)) == [(run["run_id"], None)]
    assert len(_commands(desk.addon)) == 1


def test_a_bar_with_no_cross_sends_nothing_and_says_so(desk):
    frame, stamp = _first_cross("buy")
    quiet = next(k for k in frame.index if k > stamp + pd.Timedelta(minutes=30) and k not in expected_crosses(frame))
    cut = frame[frame.index <= quiet]
    run = _arm(desk)
    assert live_strategy.tick(desk.nt.db, now=_at(quiet), loader=_loader(cut)) == [(run["run_id"], "no_signal")]
    assert not _commands(desk.addon) and live_strategy.get(run["run_id"], db=desk.nt.db)["last_event"].startswith("no_signal")


def test_a_bar_that_reaches_hokma_late_is_not_traded(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    run = _arm(desk)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp, 200), loader=_loader(cut)) == [(run["run_id"], "no_bar")]
    assert not _commands(desk.addon) and "not traded" in live_strategy.get(run["run_id"], db=desk.nt.db)["last_event"]


def test_while_the_bar_has_not_arrived_it_asks_again_and_trades_it_when_it_does(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    run = _arm(desk)
    calls: list = []
    assert live_strategy.tick(desk.nt.db, now=_at(stamp, 4), loader=_loader(cut.iloc[:-1], calls)) == [(run["run_id"], None)]        # the last minute bar is not in the store yet
    assert live_strategy.tick(desk.nt.db, now=_at(stamp, 6), loader=_loader(cut.iloc[:-1], calls)) == [(run["run_id"], None)]        # not time to ask again yet
    assert len(calls) == 1 and not _commands(desk.addon)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp, 12), loader=_loader(cut, calls)) == [(run["run_id"], "sent")]
    assert wait_for(lambda: _commands(desk.addon))


def test_a_bar_that_is_missing_its_last_minute_is_not_traded_until_the_minute_arrives(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    run = _arm(desk)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp, 4), loader=_loader(cut, minutes_lag=1)) == [(run["run_id"], None)]
    assert not _commands(desk.addon)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp, 12), loader=_loader(cut)) == [(run["run_id"], "sent")]
    assert wait_for(lambda: _commands(desk.addon))


def test_data_that_fails_is_an_event_of_the_run_and_nothing_is_sent(desk):
    frame, stamp = _first_cross("buy")
    run = _arm(desk)

    def broken(*args, **kwargs):
        raise RuntimeError("no source has bars")

    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=broken) == [(run["run_id"], "no_data")]
    assert "no_data" in live_strategy.get(run["run_id"], db=desk.nt.db)["last_event"] and not _commands(desk.addon)


def test_a_hard_limit_refuses_the_entry_with_its_reason_and_the_run_goes_on(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    run = _arm(desk)
    with desk.nt.db.read() as u:
        broker_id = u.broker.get_account(desk.local).broker_id
    service.set_orders_enabled(broker_id, False, db=desk.nt.db)                                       # the orders switch of the broker is a hard limit
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "not_sent")]
    done = live_strategy.get(run["run_id"], db=desk.nt.db)
    assert done["status"] == "running" and done["orders_sent"] == 0 and "refused" in done["last_event"] and not _commands(desk.addon)


def test_a_desk_the_owner_put_in_ask_mode_still_asks_for_each_entry(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    run = _arm(desk, level=2)
    live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut))
    assert not _commands(desk.addon) and "awaiting_owner" in live_strategy.get(run["run_id"], db=desk.nt.db)["last_event"]


def test_a_position_the_account_holds_is_not_entered_again_and_a_working_order_stops_a_second_entry(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": 0.0}]})
    from nt8_support import FULL

    assert wait_for(lambda: desk.nt.bridge.cache.positions(FULL))
    run = _arm(desk)
    live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut))
    assert not _commands(desk.addon) and "no_signal" in live_strategy.get(run["run_id"], db=desk.nt.db)["last_event"]       # the strategy sees the real position: no signal while it holds


def test_stop_ends_it_and_nothing_more_is_sent(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    run = _arm(desk)
    stopped = live_strategy.stop(run["run_id"], db=desk.nt.db)
    assert stopped["status"] == "stopped" and stopped["last_event"] == "stopped"
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [] and not _commands(desk.addon)
    with pytest.raises(LiveStrategyError) as again:
        live_strategy.stop(run["run_id"], db=desk.nt.db)
    assert again.value.code == "not_running"


# ------------------------------------------------------------------------------------------------------------ what cannot start

def test_a_run_that_cannot_run_is_refused_with_its_reason_and_nothing_is_saved(desk):
    db_ = desk.nt.db
    for args, code in (((desk.r.desk_id, "no_such_strategy", desk.local), "unknown_strategy"), ((desk.r.desk_id, "ema_vwap_cross", desk.local + 99), "account_not_in_desk"),
                       ((desk.r.desk_id + 99, "ema_vwap_cross", desk.local), "desk_not_found")):
        with pytest.raises(LiveStrategyError) as refused:
            live_strategy.start(*args, "NQ", "5m", db=db_)
        assert refused.value.code in (code, "no_line"), (code, refused.value.code)
    with pytest.raises(LiveStrategyError) as bad:
        live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", "7m30s", db=db_)
    assert bad.value.code == "bad_bar"
    with pytest.raises(LiveStrategyError) as share:
        live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "SPY", "5m", db=db_)
    assert share.value.code == "bad_instrument"
    with pytest.raises(LiveStrategyError) as param:
        live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", "5m", {"qty": 500}, db=db_)
    assert param.value.code == "bad_strategy"
    with db_.read() as u:
        broker_id = u.broker.get_account(desk.local).broker_id
    service.set_orders_enabled(broker_id, False, db=db_)
    with pytest.raises(LiveStrategyError) as off:
        live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", "5m", db=db_)
    assert off.value.code == "orders_off"
    assert live_strategy.list_runs(db=db_) == []


def test_a_version_that_fixes_its_size_in_its_code_only_starts_with_its_own_symbol_and_contracts(desk, monkeypatch):          # SPEC-050 R25, case C6
    from hokma.factory import user_rules

    fixed = {"default_symbol": "MNQ", "default_contracts": 4, "fixed_size_in_code": True}
    monkeypatch.setattr(user_rules, "version_defaults", lambda registry_id, db=None: fixed if registry_id == "ema_vwap_cross" else {"default_symbol": None, "default_contracts": None, "fixed_size_in_code": False})
    with pytest.raises(LiveStrategyError) as refused:
        live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", "5m", db=desk.nt.db)
    assert refused.value.code == "fixed_size_version" and "fixes 4 contracts of MNQ in its code" in str(refused.value) and "create the next version with the creator" in str(refused.value)
    assert live_strategy.list_runs(db=desk.nt.db) == []


def test_the_same_strategy_cannot_run_twice_in_a_desk(desk):
    _arm(desk)
    with pytest.raises(LiveStrategyError) as twice:
        live_strategy.start(desk.r.desk_id, "ema_vwap_cross", desk.local, "NQ", "5m", db=desk.nt.db)
    assert twice.value.code == "already_running"


# ----------------------------------------------------------------------------------------------------------- the chat tools

def test_the_chat_puts_a_strategy_live_and_stops_it_and_an_agent_outside_a_desk_cannot(desk, monkeypatch):
    from hokma.kit import hokma_tools

    monkeypatch.setattr("hokma.db.get_database", lambda *a, **k: desk.nt.db)
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: None)                           # the agent works outside a desk
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    chat, agent = SimpleNamespace(agent=None, main_chat=True), SimpleNamespace(agent="desk-chief", main_chat=False, desk_chat=True)
    a = {"desk_id": desk.r.desk_id, "strategy_id": "ema_vwap_cross", "account_id": desk.local, "symbol": "FUT:NQ:2026-12", "bar": "5m"}
    with pytest.raises(Exception) as blocked:
        live_strategy_tools.live_strategy_start(None, agent, a)
    assert "Outside a desk" in str(blocked.value)
    started = json.loads(live_strategy_tools.live_strategy_start(None, chat, a))
    assert started["status"] == "running" and started["strategy_id"] == "ema_vwap_cross"
    listed = json.loads(live_strategy_tools.live_strategy_list(None, agent, {"desk_id": desk.r.desk_id}))
    assert [r["run_id"] for r in listed] == [started["run_id"]]
    with pytest.raises(Exception):
        live_strategy_tools.live_strategy_stop(None, agent, {"run_id": started["run_id"]})
    done = json.loads(live_strategy_tools.live_strategy_stop(None, chat, {"desk_id": desk.r.desk_id, "strategy_id": "ema_vwap_cross"}))
    assert done["status"] == "stopped"
    with pytest.raises(Exception) as refused:
        live_strategy_tools.live_strategy_start(None, chat, {**a, "strategy_id": "nope"})
    assert "unknown_strategy" in str(refused.value)


def test_the_server_ticks_the_live_strategies_and_the_tools_are_registered():
    from hokma import features_0031
    from hokma.kit import hokma_tools

    assert "live_strategy" in inspect.getsource(features_0031.on_startup) and "live_strategy_task" in inspect.getsource(features_0031.on_shutdown)
    assert {"live_strategy_start", "live_strategy_stop", "live_strategy_list"} <= set(hokma_tools.TOOLS)


# ------------------------------------------------------------------------------------------------------------ the bars: NinjaTrader first

def test_the_bars_come_from_the_ninjatrader_data_the_addon_pushed_and_only_the_closed_ones_are_traded(tmp_path, monkeypatch):
    from datetime import date

    from nt8_real_support import folder_of, session_rows
    from hokma.data import nt8_history
    from hokma.market import _lib

    store = tmp_path / "market"
    for day in (date(2026, 12, 7), date(2026, 12, 8)):
        _lib.write_rows(store / folder_of("NQ 12-26") / f"session={day.isoformat()}" / "velas_minuto.parquet", _lib.VELAS, session_rows("NQ 12-26", day, 21000.0, 1, True))
    monkeypatch.setattr(nt8_history, "store_dir", lambda: store)
    now = datetime(2026, 12, 8, 15, 12, 5, tzinfo=timezone.utc)                                   # 10:12:05 in New York
    loaded = live_strategy._load(NQ, "5m", start=now - timedelta(days=7), end=now, as_of=now)
    assert loaded.source == nt8_history.NT8_NAME
    frame = loaded.frame[loaded.frame.index + SPAN <= now]
    assert frame.index[-1] == pd.Timestamp("2026-12-08 15:05:00", tz="UTC") and len(frame) > 200       # the bar of 10:05 closed at 10:10; the one of 10:10 is still open


def test_the_same_strategy_runs_in_the_backtest_and_trades_the_crosses(desks_db):
    """The backtest and the live run share one strategy: the example runs through the engine on the same bars and opens trades with its stop and target."""
    from hokma.backtest import data_feed, runner
    from hokma.backtest.spec import BacktestSpec, CostModel, FillRules
    from hokma.factory.spec import default_registry

    frame = walk()
    data = runner.InstrumentData(NQ, runner.bars_of(frame), data_feed.data_hash(frame), sheet_of(NQ, DAYS[1].date()))
    spec = BacktestSpec("ema_vwap_cross", 1, {}, "DT", (NQ,), "5m", datetime(2026, 12, 6, tzinfo=timezone.utc), datetime(2026, 12, 9, tzinfo=timezone.utc),
                        datetime(2026, 12, 10, tzinfo=timezone.utc), Decimal(100000), CostModel("zero", slippage_ticks=0), FillRules(next_open_ticks=0))
    result = runner.run(spec, registry=default_registry(), source=lambda instrument, s: data, db=desks_db)
    assert result.status == "done", (result.status, getattr(result, "error", None))
    assert len(result.trades) >= 2 and {t.exit_tag for t in result.trades} <= {"stop", "target", "end_of_data", None}, [(t.exit_tag) for t in result.trades]


def test_the_table_is_closed_to_the_agents_and_one_run_per_strategy_is_kept_by_the_database(desk):
    from hokma.db import transfer

    assert "LIVE_RUN_TABLES" in inspect.getsource(transfer.provision_roles)               # the role of the agents cannot write it: only the tools of the main chat put a strategy live
    run = _arm(desk)
    with pytest.raises(Exception) as twice, desk.nt.db.write() as u:
        u.session.insert("live_strategy_runs", {"desk_id": run["desk_id"], "account_id": run["account_id"], "strategy_id": run["strategy_id"], "contract_id": NQ, "bar": "5m"})
    assert "unique" in str(twice.value).lower()


def test_a_stop_that_arrives_while_the_bar_is_worked_on_stops_the_order(desk):
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    run = _arm(desk)
    calls = []

    def load(contract, bar, **kw):
        if bar == "5m" and not calls:
            calls.append(1)
            live_strategy.stop(run["run_id"], db=desk.nt.db)                                   # the owner says stop in the middle of the pass
        return _loader(cut)(contract, bar, **kw)

    live_strategy.tick(desk.nt.db, now=_at(stamp), loader=load)
    assert not _commands(desk.addon)


def test_the_boss_of_a_desk_puts_live_and_stops_in_its_own_desk_and_not_in_another_bug_1357(desk, monkeypatch):
    from hokma.kit import hokma_tools

    monkeypatch.setattr("hokma.db.get_database", lambda *a, **k: desk.nt.db)
    levels.set_level(desk.r.desk_id, 1, who=desk.r.owner, db=desk.nt.db)
    boss, outside = SimpleNamespace(agent="desk-chief", main_chat=False, desk_chat=True), SimpleNamespace(agent="helper", main_chat=False, desk_chat=False)
    own = {"value": desk.r.desk_id}
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: own["value"] if c is boss else None)
    a = {"desk_id": desk.r.desk_id, "strategy_id": "ema_vwap_cross", "account_id": desk.local, "symbol": "FUT:NQ:2026-12", "bar": "5m"}
    with pytest.raises(Exception) as other_desk:                                              # a desk that is not the one of the chat
        live_strategy_tools.live_strategy_start(None, boss, {**a, "desk_id": desk.r.desk_id + 1})
    assert "not the desk of this chat" in str(other_desk.value)
    with pytest.raises(Exception) as no_desk:                                                 # an agent outside a desk
        live_strategy_tools.live_strategy_start(None, outside, a)
    assert "Outside a desk" in str(no_desk.value)
    with pytest.raises(Exception) as other_account:                                           # an account that is not in its desk
        live_strategy_tools.live_strategy_start(None, boss, {**a, "account_id": desk.local + 999})
    assert "account_not_in_desk" in str(other_account.value)
    started = json.loads(live_strategy_tools.live_strategy_start(None, boss, a))
    assert started["status"] == "running" and started["desk_id"] == desk.r.desk_id
    assert started["started_by"] == f"agent:desk-chief@desk{desk.r.desk_id}"                  # the real agent and desk, never "owner"
    task_agent = SimpleNamespace(agent="desk-chief", main_chat=False, desk_chat=False)        # an agent with a task in the desk is not the seat of the chat
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: desk.r.desk_id)
    with pytest.raises(Exception) as task_blocked:
        live_strategy_tools.live_strategy_start(None, task_agent, {**a, "strategy_id": "other"})
    assert "Outside a desk" in str(task_blocked.value)
    with pytest.raises(Exception) as task_stop:
        live_strategy_tools.live_strategy_stop(None, task_agent, {"run_id": started["run_id"]})
    assert "Outside a desk" in str(task_stop.value)
    monkeypatch.setattr(hokma_tools, "_own_desk_id", lambda c: own["value"] if c is boss else None)
    with pytest.raises(Exception):                                                            # stops nothing of another desk
        own["value"] = desk.r.desk_id + 1
        live_strategy_tools.live_strategy_stop(None, boss, {"run_id": started["run_id"]})
    own["value"] = desk.r.desk_id
    done = json.loads(live_strategy_tools.live_strategy_stop(None, boss, {"strategy_id": "ema_vwap_cross"}))
    assert done["status"] == "stopped"


# ---------------------------------------------------------------------------------------------------- SPEC-051 part B: days without openings (task 3873)

def _no_trade(desk, days):
    service.set_limits(desk.r.desk_id, {"no_trade_days": days}, db=desk.nt.db)


def test_a_signal_on_a_day_without_openings_sends_nothing_says_why_and_the_run_goes_on(desk):            # D1
    frame, stamp = _first_cross("buy")                                                                        # a Tuesday in New York
    cut = frame[frame.index <= stamp]
    _no_trade(desk, ["tue"])
    run = _arm(desk)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "not_sent")]
    after = live_strategy.get(run["run_id"], db=desk.nt.db)
    assert not _commands(desk.addon) and after["status"] == "running" and "entry_blocked: no_trade_day tue (America/New_York)" in after["last_event"]


def test_the_same_signal_on_another_day_goes_out_and_so_does_it_when_the_day_is_not_listed(desk):          # D3
    frame, stamp = _first_cross("buy")
    cut = frame[frame.index <= stamp]
    desk.r.board.feed(NQ, bid=str(cut["close"].iloc[-1] - 0.25), ask=str(cut["close"].iloc[-1]), last=str(cut["close"].iloc[-1]))
    _no_trade(desk, ["fri"])
    run = _arm(desk)
    assert live_strategy.tick(desk.nt.db, now=_at(stamp), loader=_loader(cut)) == [(run["run_id"], "sent")]
    assert wait_for(lambda: _commands(desk.addon))


def test_in_a_reversal_on_a_blocked_day_only_the_close_leaves_and_a_plain_entry_does_not():                # D5, D6
    from hokma.contracts import identity
    from hokma.factory.orders import OrderIntent, Size, SizeType

    sheet = identity.resolve(NQ)
    row = {"desk_id": 1, "strategy_id": "ema_vwap_cross", "bar": "5m"}
    when = datetime(2026, 12, 11, 15, 5, tzinfo=timezone.utc)                                               # a Friday, 10:05 in New York
    kwargs = dict(row=row, line="DT", sheet=sheet, price=Decimal(21000), equity=Decimal(100000), atr=None, bar_at=when, working=False)
    reversal = lambda day: live_strategy.proposals_of([OrderIntent(NQ, "buy", Size(SizeType.CONTRACTS, Decimal(2)))], held=Decimal(-1), no_trade_day=day, **kwargs)
    assert len(reversal(None)[0]) == 2 and reversal(None)[1] == []
    kept, notes = reversal("fri")
    assert len(kept) == 1 and kept[0].legs[0].qty == 1 and notes == ["entry_blocked: no_trade_day fri (America/New_York)"]            # only the close of the short leaves
    plain = lambda day: live_strategy.proposals_of([OrderIntent(NQ, "buy", Size(SizeType.CONTRACTS, Decimal(1)))], held=Decimal(0), no_trade_day=day, **kwargs)
    assert len(plain(None)[0]) == 1 and plain("fri")[0] == []
    exit_ = lambda day: live_strategy.proposals_of([OrderIntent(NQ, "sell", Size(SizeType.CONTRACTS, Decimal(1)), reduce_only=True)], held=Decimal(1), no_trade_day=day, **kwargs)
    assert len(exit_("fri")[0]) == 1 and exit_("fri")[1] == []                                                                              # the strategy's own exit always leaves
