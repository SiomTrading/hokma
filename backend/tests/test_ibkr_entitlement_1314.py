"""Bug 1314 (task 3435): a share or ETF with Interactive Brokers as the only source gave no price and the agent read "no data".

Causes found in the code, each one fixed here and checked against the fake IB Gateway (it speaks the real protocol; nothing touches the network):
1. the session never asked IBKR for delayed data (reqMarketDataType stayed at 1), so an account without the subscription of a symbol got the refusal
   354 and no price at all: now it asks for type 3 (live when subscribed, free delayed otherwise, each tick says which);
2. the bars of an account without the subscription come back empty with error 162 "No market data permissions": the fetcher folded that into a generic
   `upstream_error` and the chain into "no bars": now it is `not_entitled`, in the chain, the chart and the agent tool;
3. `market_quote` read the price only from bars: it now falls back to the ticks of IBKR (delayed, marked as such) and, when the account has no price
   at all, says that the account has no market data subscription."""
from __future__ import annotations

import asyncio

import pytest
from ibkr_fake_gateway import IbkrFakeGateway
from test_ibkr_source import NOW, Rig, run

from hokma.broker.ibkr import records as rec
from hokma.broker.ibkr import session as ibkr_session
from hokma.kit import market_tools
from hokma.market import history
from hokma.market.errors import NOT_ENTITLED, UNKNOWN_SYMBOL, UPSTREAM, MarketError
from hokma.market.providers import get_catalog

SPY = rec.ContractSpec(rec.EQUITY, "SPY")


class Config:
    """The `ConnectionService` of a user who only has IBKR: switched on, no key, no other provider."""
    loaded = True

    def is_enabled(self, provider_id):
        return provider_id == "ibkr"

    def has_key(self, provider_id):
        return False

    def order(self, use):
        return ["schwab", "ibkr", "alpaca"]

    def data_source(self):
        return None

    def signed_in(self, provider_id):
        return False

    def read_secret(self, provider_id):
        return None


class NoYahoo:
    name = "Yahoo Finance"

    def history(self, symbol, timeframe):
        raise AssertionError("with a broker connected Yahoo is never asked for a share")

    def search(self, query):
        return []


def chain(tmp_path):
    return history.ConnectedSource(NoYahoo(), Config(), get_catalog(), tmp_path, clock=lambda: NOW)


# ------------------------------------------------------------------------------------------------------ cause 1: delayed data

def test_the_session_asks_for_delayed_data_at_every_connection_and_its_ticks_say_so():
    assert ibkr_session.DEFAULT_DATA_TYPE == 3

    async def go():
        fake = IbkrFakeGateway()
        fake.data_type_answer = 3                       # an account with no subscription for SPY: the Gateway answers delayed
        async with Rig(fake) as rig:
            await rig.until(lambda: fake.requests("MarketDataTypeRequest"))
            assert [m.marketDataType for m in fake.requests("MarketDataTypeRequest")] == [3]
            await rig.source.subscribe(["SPY"])
            quote = await rig.quote("SPY", delayed=True)
            assert quote.last == 500.11 and rig.source.data_state == "delayed"
    run(go())


def test_first_tick_gives_the_delayed_price_and_the_reason_when_there_is_none():
    async def go():
        fake = IbkrFakeGateway()
        fake.data_type_answer = 3
        fake.denied.add("QQQ")
        fake.add_contract("QQQ", "STK", 900200, exchange="SMART")
        async with Rig(fake) as rig:
            tick = await rig.session.first_tick(SPY)
            assert tick.last == 500.11 and tick.market_data_type == 3
            with pytest.raises(ibkr_session.SessionError) as refused:
                await rig.session.first_tick(rec.ContractSpec(rec.EQUITY, "QQQ"))
            assert refused.value.code == "not_entitled"
            with pytest.raises(ibkr_session.SessionError) as unknown:
                await rig.session.first_tick(rec.ContractSpec(rec.EQUITY, "ZZZZ"))
            assert unknown.value.code == "unknown_contract"
            await asyncio.sleep(0.1)
            assert not rig.session._market                  # a one shot read leaves no line open
    run(go())


# ------------------------------------------------------------------------------------------------ cause 2: the bars without a subscription

def test_bars_of_an_account_without_the_subscription_are_not_entitled_not_unknown_and_not_empty():
    async def go():
        fake = IbkrFakeGateway()
        fake.denied_history.add("SPY")
        async with Rig(fake) as rig:
            ibkr_session.set_session(rig.session)
            try:
                with pytest.raises(MarketError) as error:
                    await asyncio.to_thread(history._ibkr, None, "", "SPY", "equity", "5m", NOW)
                assert error.value.code == NOT_ENTITLED
                with pytest.raises(MarketError) as other:                  # a symbol IBKR does not know stays unknown
                    await asyncio.to_thread(history._ibkr, None, "", "QQQ", "equity", "5m", NOW)
                assert other.value.code == UNKNOWN_SYMBOL
            finally:
                ibkr_session.set_session(None)
    run(go())


def test_the_chain_says_not_entitled_for_a_share_when_ibkr_is_the_source_and_remembers_why(tmp_path):
    async def go():
        fake = IbkrFakeGateway()
        fake.denied_history.add("SPY")
        async with Rig(fake) as rig:
            ibkr_session.set_session(rig.session)
            try:
                source = chain(tmp_path)
                assert source.providers_for("SPY") == ["ibkr"]                 # a share is asked of IBKR first and only
                for _ in range(2):                                              # the second read is inside the memory of the failure: same reason
                    with pytest.raises(MarketError) as error:
                        await asyncio.to_thread(source.history, "SPY", "5m")
                    assert error.value.code == NOT_ENTITLED
                assert len(fake.requests("HistoricalDataRequest")) == 1
            finally:
                ibkr_session.set_session(None)
    run(go())


def test_a_share_that_gives_no_bars_for_another_reason_stays_upstream(tmp_path):
    ibkr_session.set_session(ibkr_session.IbkrSession(ibkr_session.SessionConfig()))        # a session that is not live
    try:
        with pytest.raises(MarketError) as error:
            chain(tmp_path).history("SPY", "5m")
        assert error.value.code == UPSTREAM
    finally:
        ibkr_session.set_session(None)


# ----------------------------------------------------------------------------------------------------------- cause 3: the quote tool

def _no_bars(code):
    def fail(symbol, interval, keep=None, desk_id=None):
        try:
            raise MarketError(code, 403)
        except MarketError as cause:
            raise LookupError(f"no market data for {symbol} ({interval}): [{code}]") from cause
    return fail


def _tool_rig(monkeypatch, tmp_path, code=NOT_ENTITLED):
    monkeypatch.setattr(market_tools, "_chart", _no_bars(code))
    monkeypatch.setattr(market_tools, "_source", lambda desk_id=None: (chain(tmp_path), lambda: NOW))


def test_the_quote_falls_back_to_the_delayed_ticks_and_says_it(monkeypatch, tmp_path):
    _tool_rig(monkeypatch, tmp_path)

    async def go():
        fake = IbkrFakeGateway()
        fake.data_type_answer = 3
        async with Rig(fake) as rig:
            ibkr_session.set_session(rig.session)
            try:
                got = await asyncio.to_thread(market_tools.quote, "spy")
                assert got["last"] == 500.11 and got["delayed"] is True and got["quality"] == "indicative"
                assert got["source"] == "Interactive Brokers (delayed)" and got["previous_close"] == 497.9
                assert round(got["change"], 2) == 2.21 and got["high"] == 501.0 and got["low"] == 498.5
            finally:
                ibkr_session.set_session(None)
    run(go())


def test_a_live_tick_is_not_marked_delayed(monkeypatch, tmp_path):
    _tool_rig(monkeypatch, tmp_path, UPSTREAM)

    async def go():
        fake = IbkrFakeGateway()
        fake.data_type_answer = 1                       # an account with the subscription: asking for type 3 still streams live
        async with Rig(fake) as rig:
            ibkr_session.set_session(rig.session)
            try:
                got = await asyncio.to_thread(market_tools.quote, "SPY")
                assert got["delayed"] is False and got["quality"] == "real" and got["source"] == "Interactive Brokers"
            finally:
                ibkr_session.set_session(None)
    run(go())


def test_with_no_price_at_all_the_agent_is_told_the_account_has_no_subscription(monkeypatch, tmp_path):
    _tool_rig(monkeypatch, tmp_path)

    async def go():
        fake = IbkrFakeGateway()
        fake.denied.add("SPY")
        async with Rig(fake) as rig:
            ibkr_session.set_session(rig.session)
            try:
                with pytest.raises(LookupError) as error:
                    await asyncio.to_thread(market_tools.quote, "SPY")
                assert "no market data subscription" in str(error.value) and "[not_entitled]" in str(error.value)
            finally:
                ibkr_session.set_session(None)
    run(go())


def test_the_chart_reason_of_not_entitled_is_in_plain_words_for_the_agent():
    assert "no market data subscription" in market_tools._WHY[NOT_ENTITLED]


def test_a_broker_that_is_not_ibkr_keeps_its_first_reason(monkeypatch, tmp_path):
    _tool_rig(monkeypatch, tmp_path)

    class Alpaca(Config):
        def is_enabled(self, provider_id):
            return provider_id == "alpaca"

        def has_key(self, provider_id):
            return provider_id == "alpaca"

    monkeypatch.setattr(market_tools, "_source", lambda desk_id=None: (history.ConnectedSource(NoYahoo(), Alpaca(), get_catalog(), tmp_path), lambda: NOW))
    with pytest.raises(LookupError) as error:
        market_tools.quote("SPY")
    assert "[not_entitled]" in str(error.value) and "Interactive Brokers" not in str(error.value)
