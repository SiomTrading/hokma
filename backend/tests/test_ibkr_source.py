"""The IBKR data source (hokma.market.adapters.ibkr) against the fake IB Gateway of ibkr_fake_gateway.py, which speaks the real binary protocol of
the TWS API. Nothing touches the network and every account, user and price is synthetic (accounts DU0000001 and DU0000002, user synthuser).

The source, the history fetcher and the option chain are checked end to end through the one session (hokma.broker.ibkr.session)."""
import asyncio
import dataclasses
import time
from datetime import date, datetime, timezone

import pytest

from hokma.broker.ibkr import records as rec
from hokma.broker.ibkr import session as ibkr_session
from hokma.market import history, options
from hokma.market.adapters import ADAPTERS
from hokma.market.adapters import ibkr as feed
from hokma.market.errors import UNKNOWN_SYMBOL, UPSTREAM, MarketError
from hokma.market.hours import ProviderHours
from hokma.market.models import Candle
from hokma.market.providers import get_catalog
from hokma.market.stream import BarUpdate, LimitReached, OptionQuote, Quote, Rollover, SourceCapabilities, SourceStatus, SymbolError, Tick
from hokma.market.tz import NEW_YORK
from ibkr_fake_gateway import IbkrFakeGateway
from test_live_adapters import Run

BACKOFF = (0.03, 0.03, 0.06)
OPTION_KEY = "SPY   261218C00500000"
OPTION_FAKE = "SPY:20261218:C:500"
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=NEW_YORK).timestamp()


def run(coroutine) -> None:
    asyncio.run(coroutine)


class Rig:
    """A fake Gateway, the one session on it and the source on the session, with the events the source emitted."""

    def __init__(self, fake: IbkrFakeGateway | None = None, spec=None) -> None:
        self.fake = fake or IbkrFakeGateway()
        self.spec = spec or get_catalog().get("ibkr")
        self.now = NOW

    async def __aenter__(self) -> "Rig":
        self.fake.start()
        port = self.fake.port
        config = ibkr_session.SessionConfig(ports=(("paper", port), ("live", port)), heartbeat=0.2, idle_timeout=0.6, connect_timeout=3.0,
                                            messages_per_second=45)
        self.session = ibkr_session.IbkrSession(config, backoff=BACKOFF)
        self.source = feed.IbkrSource(self.spec, self.session, clock=lambda: self.now)
        self.run = Run(self.source)
        await self.run.__aenter__()
        await self.until(lambda: self.session.is_live)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.run.__aexit__(*exc)
        await self.session.stop()
        self.fake.stop()

    @property
    def events(self) -> list:
        return list(self.run.events)

    async def until(self, predicate, timeout: float = 5.0) -> None:
        end = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < end:
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"not reached; events {self.events[-6:]}; requests {self.fake.request_names()[-10:]}")

    def quotes(self, symbol: str) -> list[Quote]:
        return [e for e in self.events if isinstance(e, Quote) and e.symbol == symbol]

    async def quote(self, symbol: str, **fields) -> Quote:
        """The first Quote of the symbol that carries these values."""
        def match() -> bool:
            return any(all(getattr(q, k) == v for k, v in fields.items()) for q in self.quotes(symbol))
        await self.until(match)
        return next(q for q in self.quotes(symbol) if all(getattr(q, k) == v for k, v in fields.items()))


# ------------------------------------------------------------------------------------------------------------------ the contract


def test_the_source_is_registered_and_says_what_it_can_do():
    spec = get_catalog().get("ibkr")
    source = ADAPTERS["ibkr"](spec, None, None)
    assert isinstance(source, feed.IbkrSource) and source.name == "Interactive Brokers" and source.provider_id == "ibkr"
    assert source.capabilities == SourceCapabilities(True, spec.max_symbols, spec.asset_classes, 0, ticks=False, clock_aligned=True,
                                                     provider_days=True, live_options=True)
    assert source.capabilities.streaming is True and source.capabilities.ticks is False and source.capabilities.max_symbols == 100
    assert "synthuser" not in repr(source) and "DU0000001" not in repr(source)
    assert not hasattr(source, "_poll_once")


def test_the_symbols_of_futures_options_and_hours_are_read_as_ibkr_gives_them():
    today = date(2026, 12, 10)
    root = feed.future_target("/NQ", today)
    assert (root.root, root.exact, root.spec.exchange, root.spec.expiry) == ("NQ", False, "CME", None)
    month = feed.future_target("/NQH7", today)
    assert (month.root, month.exact, month.spec.expiry) == ("NQ", True, "202703")
    assert feed.future_target("/MNQZ26", today).spec.expiry == "202612"
    assert feed.future_target("/M2KZ6", today).root == "M2K"
    exact = feed.future_target("conid:700002", today)
    assert exact.exact and exact.spec.con_id == 700002
    assert feed.future_target("SPY", today) is None and feed.future_target("/nq-x", today) is None
    spec = feed.option_spec(OPTION_KEY)
    assert (spec.kind, spec.symbol, spec.expiry, spec.strike, spec.right, spec.multiplier) == ("option", "SPY", "20261218", 500.0, "C", "100")
    assert feed.option_spec("SPY261218C00500000") == spec and feed.option_spec("nonsense") is None
    assert feed.equity_spec("BRK.B").symbol == "BRK B" and feed.equity_spec("brk-b").symbol == "BRK B"
    info = lambda day, month: rec.ContractInfo(rec.ContractSpec(rec.FUTURE, "NQ", con_id=1), last_trade_date=day, contract_month=month)   # noqa: E731
    assert feed.front_of([info("20270319", "202703"), info("20261218", "202612")], today).contract_month == "202612"
    assert feed.front_of([info("20261218", "202612")], date(2026, 12, 19)) is None
    assert feed.contract_name("NQ", info("20261218", "202612")) == "/NQZ26"


def test_the_hours_of_ibkr_become_the_pieces_of_the_day_and_a_missing_zone_is_unknown():
    zone = "America/New_York"
    info = rec.ContractInfo(rec.ContractSpec(rec.EQUITY, "SPY"), time_zone=zone, trading_hours="20261210:0400-20261210:2000;20261211:CLOSED",
                            liquid_hours="20261210:0930-20261210:1600;20261211:CLOSED")
    hours = feed.hours_of(info, "equity", date(2026, 12, 10))
    names = [(s.name, datetime.fromtimestamp(s.start, NEW_YORK).strftime("%H:%M"), datetime.fromtimestamp(s.end, NEW_YORK).strftime("%H:%M")) for s in hours.segments]
    assert names == [("preMarket", "04:00", "09:30"), ("regularMarket", "09:30", "16:00"), ("postMarket", "16:00", "20:00")]
    noon = datetime(2026, 12, 10, 12, 0, tzinfo=NEW_YORK).timestamp()
    assert hours.open_at(noon) is True and hours.open_at(datetime(2026, 12, 10, 21, 0, tzinfo=NEW_YORK).timestamp()) is False
    assert feed.hours_of(dataclasses.replace(info, time_zone="Mars/Base"), "equity", date(2026, 12, 10)) is None
    assert feed.hours_of(dataclasses.replace(info, time_zone=None), "equity", date(2026, 12, 10)) is None
    assert feed.hours_of(dataclasses.replace(info, trading_hours="20261210:CLOSED", liquid_hours=None), "equity", date(2026, 12, 10)) is None


# --------------------------------------------------------------------------------------------------------------------- the price


def test_the_quote_is_the_whole_state_of_the_symbol_and_never_a_tick():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["SPY"])
            first = await rig.quote("SPY", last=500.11, bid=500.10, ask=500.12, volume=123456, open=499.0, high=501.0, low=498.5,
                                    prev_close=497.9, mark=500.11, mark_calculated=False)          # the ticks arrive one by one: wait for the whole state
            assert (first.bid_size, first.ask_size, first.prev_close, first.mark, first.delayed, first.mark_calculated) == (3, 4, 497.9, 500.11, False, False)
            rig.fake.quote("SPY", last=500.30)
            second = await rig.quote("SPY", last=500.30)
            assert second.bid == 500.10 and second.volume == 123456 and second.prev_close == 497.9       # what did not change is still there
            assert not [e for e in rig.events if isinstance(e, Tick)]
            assert rig.fake.lines() == {"SPY"} and rig.fake.market_data_type == 3             # asked delayed (bug 1314): live where subscribed, delayed where not
    run(go())


def test_a_quote_without_mark_gets_the_mean_of_bid_and_ask_marked_as_calculated():
    async def go():
        fake = IbkrFakeGateway()
        fake.quotes["SPY"].pop("mark")
        async with Rig(fake) as rig:
            await rig.source.subscribe(["SPY"])
            q = await rig.quote("SPY", bid=500.10, ask=500.12, mark_calculated=True)
            assert q.mark == 500.11
    run(go())


def test_the_candle_in_progress_is_a_barupdate_and_is_final_when_the_next_minute_arrives():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["SPY"])
            await rig.until(lambda: any(isinstance(e, BarUpdate) for e in rig.events))
            first = next(e for e in rig.events if isinstance(e, BarUpdate))
            minute = first.start_ms // 1000
            assert first.symbol == "SPY" and first.final is False and first.tf == "1m"
            rig.fake.bar_update("SPY", minute, 500.0, 502.0, 499.5, 501.5, 40)           # the same minute again: still not final
            await rig.until(lambda: any(isinstance(e, BarUpdate) and e.c == 501.5 and not e.final for e in rig.events))
            rig.fake.bar_update("SPY", minute + 60, 501.5, 501.9, 501.0, 501.7, 5)
            await rig.until(lambda: any(isinstance(e, BarUpdate) and e.start_ms == (minute + 60) * 1000 for e in rig.events))
            finals = [e for e in rig.events if isinstance(e, BarUpdate) and e.final]
            assert len(finals) == 1 and finals[0].start_ms == minute * 1000 and finals[0].c == 501.5 and finals[0].h == 502.0
            fresh = [e for e in rig.events if isinstance(e, BarUpdate) and e.start_ms == (minute + 60) * 1000][-1]
            assert (fresh.o, fresh.c, fresh.v, fresh.final) == (501.5, 501.7, 5.0, False)
    run(go())


def test_delayed_data_of_type_3_is_told_delayed_and_never_live():
    async def go():
        fake = IbkrFakeGateway()
        fake.data_type_answer = 3
        async with Rig(fake) as rig:
            await rig.source.subscribe(["SPY"])
            await rig.until(lambda: rig.quotes("SPY"))
            assert all(q.delayed for q in rig.quotes("SPY"))
            assert SourceStatus("delayed", "data") in rig.events and rig.source.data_state == "delayed"
            assert not [e for e in rig.events if isinstance(e, SourceStatus) and e.state == "live" and e.code == "data"]
    run(go())


# ------------------------------------------------------------------------------------------------------------------ the options


def test_an_option_moves_cell_by_cell_with_the_iv_and_greeks_of_ibkr():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe_options([OPTION_KEY])
            await rig.until(lambda: any(isinstance(e, OptionQuote) and e.delta is not None and e.bid is not None and e.open_interest for e in rig.events))
            q = next(e for e in rig.events if isinstance(e, OptionQuote) and e.delta is not None and e.bid is not None and e.open_interest)
            assert q.symbol == OPTION_KEY
            assert (q.bid, q.ask, q.last, q.volume, q.open_interest) == (4.1, 4.2, 4.15, 77, 4321)
            assert (q.delta, q.gamma, q.theta, q.vega, q.theoretical, q.underlying_price) == (0.5, 0.03, -0.1, 0.4, 4.15, 500.11)
            assert q.delayed is False and q.rho is None
            assert options._iv(q.iv) == pytest.approx(0.2)                                           # IBKR's fraction, in the unit the options module reads
            sent = [r for r in rig.fake.requests("MarketDataRequest") if r.contract.secType == "OPT"]
            assert sent and sent[0].genericTickList == "100,101,106" and sent[0].snapshot is False
            rig.fake.quote(OPTION_FAKE, bid=4.3, iv=0.2, delta=0.55, gamma=0.03, theta=-0.1, vega=0.4, opt_price=4.15, und_price=500.11)   # IBKR sends the whole computation
            await rig.until(lambda: any(isinstance(e, OptionQuote) and e.bid == 4.3 and e.delta == 0.55 for e in rig.events))
            moved = next(e for e in rig.events if isinstance(e, OptionQuote) and e.bid == 4.3 and e.delta == 0.55)
            assert moved.ask == 4.2 and moved.open_interest == 4321 and options._iv(moved.iv) == pytest.approx(0.2)    # the rest of the cell stays
    run(go())


# ------------------------------------------------------------------------------------------------------------------- the futures


def test_a_futures_root_resolves_to_the_nearest_contract_and_a_rollover_is_told_when_it_changes():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["/NQ"])
            q = await rig.quote("/NQ", last=21000.25, bid=21000.25, ask=21000.5)
            assert q.mark == 21000.375 and q.mark_calculated is True
            assert rig.fake.lines() == {"NQ:202612"}
            assert rig.source._front["/NQ"].timer is not None                      # one timer, at the end of the last trading day
            rig.now += 9 * 86400                                                   # 19 December: the December contract has expired
            rig.source._rollover_due("/NQ")
            await rig.until(lambda: any(isinstance(e, Rollover) for e in rig.events))
            roll = next(e for e in rig.events if isinstance(e, Rollover))
            assert (roll.symbol, roll.from_contract, roll.to_contract) == ("/NQ", "/NQZ26", "/NQH27")
            await rig.until(lambda: rig.fake.lines() == {"NQ:202703"})
            rig.fake.quote("NQ:202703", bid=21100.5, ask=21100.75, last=21100.75)
            await rig.quote("/NQ", last=21100.75)
            assert len([e for e in rig.events if isinstance(e, Rollover)]) == 1
    run(go())


def test_the_front_contract_is_looked_for_again_when_the_session_comes_back_live():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["/NQ"])
            await rig.quote("/NQ", last=21000.25)
            rig.now += 9 * 86400
            rig.fake.drop_clients()
            await rig.until(lambda: any(isinstance(e, Rollover) for e in rig.events), 8)
            await rig.until(lambda: rig.fake.lines() == {"NQ:202703"}, 8)
    run(go())


def test_an_exact_contract_is_asked_by_its_con_id_and_never_rolls():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["/NQH7", "conid:700001"])
            await rig.until(lambda: rig.fake.lines() == {"NQ:202703", "NQ:202612"})
            await rig.quote("conid:700001", last=21000.25)
            rig.fake.quote("NQ:202703", bid=21100.5, ask=21100.75, last=21100.75)
            await rig.quote("/NQH7", last=21100.75)
            assert rig.source._front["/NQH7"].timer is None and rig.source._front["conid:700001"].timer is None
            exact = [r for r in rig.fake.requests("MarketDataRequest")]
            assert {r.contract.conId for r in exact} == {700001, 700002}
            assert not [e for e in rig.events if isinstance(e, Rollover)]
    run(go())


def test_a_futures_root_that_ibkr_does_not_know_is_an_unknown_symbol_and_the_rest_goes_on():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["/ZZZ", "SPY"])
            await rig.until(lambda: SymbolError("/ZZZ", "market.unknown_symbol") in rig.events)
            await rig.quote("SPY", last=500.11)
    run(go())


# ----------------------------------------------------------------------------------------------- refusals and the limit of lines


def test_a_symbol_without_permission_is_not_entitled_and_only_that_symbol():
    async def go():
        fake = IbkrFakeGateway()
        fake.add_contract("MSFT", "STK", 900100, exchange="SMART")
        fake.quotes["MSFT"] = {"bid": 300.1, "ask": 300.2, "last": 300.15}
        fake.denied.add("SPY")
        async with Rig(fake) as rig:
            await rig.source.subscribe(["SPY", "MSFT", "QQQ"])
            await rig.until(lambda: SymbolError("SPY", "market.not_entitled") in rig.events and SymbolError("QQQ", "market.unknown_symbol") in rig.events)
            await rig.quote("MSFT", last=300.15)
            assert not rig.quotes("SPY") and not rig.quotes("QQQ")
            count = len(fake.requests("MarketDataRequest"))
            await asyncio.sleep(0.4)
            assert len(fake.requests("MarketDataRequest")) == count               # nothing is asked again
    run(go())


def test_passing_max_symbols_gives_limit_reached_and_nothing_is_retried():
    async def go():
        fake = IbkrFakeGateway()
        spec = dataclasses.replace(get_catalog().get("ibkr"), max_symbols=2)
        async with Rig(fake, spec) as rig:
            await rig.source.subscribe(["SPY", "/NQ"])
            await rig.source.subscribe(["MSFT"])
            await rig.source.subscribe_options([OPTION_KEY])
            await rig.until(lambda: LimitReached("equity", ("MSFT",)) in rig.events and LimitReached("options", (OPTION_KEY,)) in rig.events)
            await rig.quote("SPY", last=500.11)
            await asyncio.sleep(0.4)
            assert fake.lines() == {"SPY", "NQ:202612"}
            assert len(fake.requests("MarketDataRequest")) == 2
    run(go())


def test_the_line_limit_of_ibkr_itself_gives_limit_reached_for_that_symbol_only():
    async def go():
        fake = IbkrFakeGateway()
        fake.max_lines = 1
        fake.add_contract("MSFT", "STK", 900100, exchange="SMART")
        fake.quotes["MSFT"] = {"bid": 300.1, "ask": 300.2, "last": 300.15}
        async with Rig(fake) as rig:
            await rig.source.subscribe(["SPY", "MSFT"])
            await rig.until(lambda: any(isinstance(e, LimitReached) for e in rig.events))
            limited = next(e for e in rig.events if isinstance(e, LimitReached))
            served = ({"SPY", "MSFT"} - set(limited.symbols)).pop()
            assert limited.kind == "equity" and len(limited.symbols) == 1
            await rig.quote(served, last=500.11 if served == "SPY" else 300.15)
            count = len(fake.requests("MarketDataRequest"))
            await asyncio.sleep(0.4)
            assert len(fake.requests("MarketDataRequest")) == count
    run(go())


def test_unsubscribing_and_closing_cancel_every_line():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["SPY", "/NQ"])
            await rig.source.subscribe_options([OPTION_KEY])
            await rig.until(lambda: rig.fake.lines() == {"SPY", "NQ:202612", OPTION_FAKE})
            await rig.source.unsubscribe(["SPY"])
            await rig.source.unsubscribe_options([OPTION_KEY])
            await rig.until(lambda: rig.fake.lines() == {"NQ:202612"})
            await rig.source.close()
            await rig.until(lambda: rig.fake.lines() == set())
    run(go())


# ---------------------------------------------------------------------------------------------------------------- hours of the market


def test_market_hours_are_the_ones_ibkr_says_and_unknown_without_a_live_session():
    async def go():
        async with Rig() as rig:
            equity = await rig.source.market_hours("equity")
            assert isinstance(equity, ProviderHours) and [s.name for s in equity.segments] == ["regularMarket"]
            start = datetime(2026, 12, 10, 9, 30, tzinfo=NEW_YORK).timestamp()
            assert equity.segments[0].start == start and equity.open_at(start + 60) is True and equity.open_at(start - 60) is False
            assert await rig.source.market_hours("crypto") is None
            await rig.source.subscribe(["/NQ"])
            await rig.quote("/NQ", last=21000.25)
            future = await rig.source.market_hours("future")
            assert isinstance(future, ProviderHours) and future.market == "future" and future.segments
        idle = feed.IbkrSource(get_catalog().get("ibkr"), ibkr_session.IbkrSession(ibkr_session.SessionConfig()))
        assert await idle.market_hours("equity") is None
    run(go())


# ----------------------------------------------------------------------------------------------------- the fall and the way back


def test_a_fall_is_told_at_once_and_the_way_back_puts_every_subscription_back_by_itself():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["SPY", "/NQ"])
            await rig.source.subscribe_options([OPTION_KEY])
            await rig.until(lambda: rig.fake.lines() == {"SPY", "NQ:202612", OPTION_FAKE})
            await rig.quote("SPY", last=500.11)
            before = len(rig.events)
            cut = time.monotonic()
            rig.fake.stop()
            await rig.until(lambda: any(isinstance(e, SourceStatus) and e.state == "reconnecting" for e in rig.events[before:]), 4)
            assert time.monotonic() - cut < 4
            await rig.until(lambda: SourceStatus("down", "connections.ibkr_gateway_closed") in rig.events[before:])
            mid = len(rig.events)
            await asyncio.sleep(0.3)
            assert not [e for e in rig.events[mid:] if isinstance(e, (Quote, OptionQuote, BarUpdate))]         # nothing moves while it is down
            rig.fake.restart()
            await rig.until(lambda: SourceStatus("live", "connected") in rig.events[mid:], 8)
            await rig.until(lambda: rig.fake.lines() == {"SPY", "NQ:202612", OPTION_FAKE}, 8)                   # no action of the user
            rig.fake.quote("SPY", last=501.25)
            await rig.quote("SPY", last=501.25)
            assert rig.fake.connections == 2
    run(go())


def test_only_the_heartbeat_is_periodic():
    async def go():
        async with Rig() as rig:
            await rig.source.subscribe(["SPY", "/NQ"])
            await rig.source.subscribe_options([OPTION_KEY])
            await rig.quote("SPY", last=500.11)
            await rig.quote("/NQ", last=21000.25)
            await rig.until(lambda: any(isinstance(e, OptionQuote) for e in rig.events))
            await asyncio.sleep(0.5)
            start = len(rig.fake.request_names())
            await asyncio.sleep(1.2)
            later = rig.fake.request_names()[start:]
            assert len(later) >= 3 and set(later) == {"CurrentTimeRequest"}
    run(go())


# ------------------------------------------------------------------------------------------------------------------- the history


def test_the_history_of_ibkr_is_asked_of_the_session_and_not_by_http(monkeypatch):
    assert history.HISTORY_CLASSES["ibkr"] == ("equity", "future") and "ibkr" in history.CLOCK_ALIGNED and history.FETCHERS["ibkr"] is history._ibkr

    async def go():
        async with Rig() as rig:
            ibkr_session.set_session(rig.session)
            try:
                base = int(NOW) // 60 * 60
                rig.fake.set_history("SPY", [(base + 120, 3.0, 4.0, 2.5, 3.5, 30), (base, 1.0, 2.0, 0.5, 1.5, 10), (base + 60, 2.0, 3.0, 1.5, 2.5, 20)])
                got = await asyncio.to_thread(history._ibkr, None, "", "SPY", "equity", "5m", NOW)
                assert got == [Candle(base, 1.0, 2.0, 0.5, 1.5, 10.0), Candle(base + 60, 2.0, 3.0, 1.5, 2.5, 20.0), Candle(base + 120, 3.0, 4.0, 2.5, 3.5, 30.0)]
                sent = rig.fake.requests("HistoricalDataRequest")[-1]
                assert (sent.barSizeSetting, sent.duration, sent.whatToShow, sent.useRTH, sent.keepUpToDate) == ("5 mins", "60 D", "TRADES", False, False)
                midnight = int(datetime(2026, 12, 8, tzinfo=timezone.utc).timestamp())
                rig.fake.set_history("SPY", [(midnight, 1.0, 2.0, 0.5, 1.5, 10)])
                day = await asyncio.to_thread(history._ibkr, None, "", "SPY", "equity", "1D", NOW)
                assert day[0].t == int(datetime(2026, 12, 8, tzinfo=NEW_YORK).timestamp())                    # the day starts at midnight New York
                assert rig.fake.requests("HistoricalDataRequest")[-1].duration == "10 Y"
                rig.fake.set_history("NQ:202612", [(base, 21000.0, 21001.0, 20999.0, 21000.5, 7)])
                future = await asyncio.to_thread(history._ibkr, None, "", "NQ=F", "future", "1m", NOW)
                assert future == [Candle(base, 21000.0, 21001.0, 20999.0, 21000.5, 7.0)]
                with pytest.raises(MarketError) as error:
                    await asyncio.to_thread(history._ibkr, None, "", "QQQ", "equity", "1m", NOW)
                assert error.value.code == UNKNOWN_SYMBOL
            finally:
                ibkr_session.set_session(None)
    run(go())


def test_history_without_a_live_session_is_skipped_not_made_up():
    ibkr_session.set_session(ibkr_session.IbkrSession(ibkr_session.SessionConfig()))
    try:
        for asset, symbol in (("equity", "SPY"), ("future", "NQ=F")):
            with pytest.raises(MarketError) as error:
                history._ibkr(None, "", symbol, asset, "1m", NOW)
            assert error.value.code == UPSTREAM
    finally:
        ibkr_session.set_session(None)


# ------------------------------------------------------------------------------------------------------------- the option chain


class Service:
    loaded = True

    def order(self, use):
        return ["ibkr"]

    def is_enabled(self, provider_id):
        return provider_id == "ibkr"

    def has_key(self, provider_id):
        return False

    def read_secret(self, provider_id):
        return None


@pytest.fixture
def chain_env(monkeypatch):
    from hokma.connections import runtime

    monkeypatch.setenv("HOKMA_LANG", "en")
    options.reset()
    monkeypatch.setattr(options, "_clock", lambda: NOW)
    monkeypatch.setattr(runtime, "get_service", lambda: Service())
    monkeypatch.setattr(runtime, "_desk_providers", lambda desk_id: None)
    monkeypatch.setattr(options, "_hub_spot", lambda symbol: 500.11)
    monkeypatch.setattr(options, "_hub_quote", lambda symbol: None)
    monkeypatch.setattr(options, "_underlying_price", lambda symbol, desk_id: 500.11)
    yield
    ibkr_session.set_session(None)
    options.reset()


def test_the_expirations_and_the_structure_come_from_ibkr_with_no_prices(chain_env):
    async def go():
        async with Rig() as rig:
            ibkr_session.set_session(rig.session)
            expirations = await asyncio.to_thread(options.expirations, "SPY")
            assert expirations == {"symbol": "SPY", "source": "Interactive Brokers", "expirations": [
                {"date": "2026-12-18", "days": 8, "multiplier": 100}, {"date": "2027-01-15", "days": 36, "multiplier": 100}]}
            structure = await asyncio.to_thread(options.structure, "SPY", "2026-12-18", 500.11, "ibkr")
            group = structure["groups"][0]
            assert [r["strike"] for r in group["rows"]] == [490.0, 495.0, 500.0, 505.0] and structure["delayed"] is False
            call = group["rows"][2]["call"]
            assert call["symbol"] == OPTION_KEY and call["last"] is None and call["bid"] is None and call["iv"] is None
            assert group["rows"][2]["put"]["symbol"] == "SPY   261218P00500000" and group["multiplier"] == 100
            assert not [r for r in rig.fake.requests() if type(r).__name__ == "MarketDataRequest"]                # the structure opens no line
    run(go())


def test_the_rest_chain_has_the_values_ibkr_streams_for_each_cell(chain_env):
    async def go():
        async with Rig() as rig:
            ibkr_session.set_session(rig.session)
            got = await asyncio.to_thread(options.chain, "SPY", "2026-12-18", 8)
            assert (got["source"], got["price_feed"], got["greeks"], got["delayed"]) == ("Interactive Brokers", "ibkr", "provider", False)
            cell = next(r for r in got["expirations"][0]["rows"] if r["strike"] == 500.0)["call"]
            assert (cell["bid"], cell["ask"], cell["last"], cell["volume"], cell["open_interest"]) == (4.1, 4.2, 4.15, 77, 4321)
            assert (cell["delta"], cell["theta"], cell["iv"]) == (0.5, -0.1, 0.2)                              # IBKR's own, no calculation
            other = next(r for r in got["expirations"][0]["rows"] if r["strike"] == 495.0)["call"]
            assert other["bid"] is None and other["delta"] is None and other["iv"] is None                      # a contract IBKR has no values for: None, never 0
            await rig.until(lambda: rig.fake.lines() == set())                                                  # the lines opened to read are closed again
    run(go())


def test_the_agent_tool_reads_the_contracts_nearest_the_price_from_ibkr(chain_env):
    async def go():
        async with Rig() as rig:
            ibkr_session.set_session(rig.session)
            got = await asyncio.to_thread(options.options_chain, "SPY", "2026-12-18")
            assert (got["source"], got["price_feed"], got["greeks"], got["delayed"]) == ("Interactive Brokers", "ibkr", "provider", False)
            assert got["scanned"] == 1 and got["matched"] == 1
            row = got["contracts"][0]
            assert (row["symbol"], row["type"], row["strike"], row["expiration"], row["bid"], row["ask"]) == (OPTION_KEY, "call", 500.0, "2026-12-18", 4.1, 4.2)
            assert (row["delta"], row["iv"], row["open_interest"], row["volume"]) == (0.5, 0.2, 4321, 77)
    run(go())


def test_without_a_live_session_ibkr_is_not_a_source_of_the_chain(chain_env):
    ibkr_session.set_session(ibkr_session.IbkrSession(ibkr_session.SessionConfig()))
    with pytest.raises(options.OptionsError) as error:
        options.expirations("SPY")
    assert error.value.code == "no_connection"


def test_a_futures_root_goes_to_ibkr_with_its_slash_like_the_other_futures_sources():
    from hokma.market import symbols

    assert symbols.to_provider("ibkr", "NQ=F", "future") == "/NQ"
    assert symbols.to_provider("ibkr", "/NQZ26", "future") == "/NQZ26"
    assert symbols.to_provider("ibkr", "AAPL", "equity") == "AAPL"
    assert symbols.to_provider("ibkr", "NQ=F", "equity") is None
    assert feed.future_target(symbols.to_provider("ibkr", "NQ=F", "future"), date(2026, 12, 10)).root == "NQ"


def test_the_source_starts_the_session_on_the_mode_the_owner_saved(monkeypatch):
    from types import SimpleNamespace

    from hokma.connections import runtime

    monkeypatch.setattr(runtime, "get_service", lambda: SimpleNamespace(ibkr_mode=lambda: "live"))

    async def go():
        fake = IbkrFakeGateway().start()
        config = ibkr_session.SessionConfig(ports=(("paper", fake.port), ("live", fake.port)), heartbeat=0.2, idle_timeout=0.6, connect_timeout=3.0)
        session = ibkr_session.IbkrSession(config, backoff=BACKOFF)
        source = feed.IbkrSource(get_catalog().get("ibkr"), session, clock=lambda: NOW)
        try:
            assert session.mode == "paper"
            await source.connect()
            assert session.mode == "live"
        finally:
            await source.close()
            await session.stop()
            fake.stop()
    run(go())
