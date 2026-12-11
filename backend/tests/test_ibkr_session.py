"""The IBKR session (hokma.broker.ibkr.session) against a fake IB Gateway that speaks the real binary protocol of the TWS API.
Nothing touches the network and every account, user and price is synthetic (accounts DU0000001 and DU0000002, user synthuser)."""
import asyncio
import io
import logging
import re
import time
from decimal import Decimal
from pathlib import Path

import pytest

from hokma.broker import external
from hokma.broker.ibkr import records as rec
from hokma.broker.ibkr import session as ibkr
from hokma.market.adapters import ADAPTERS
from hokma.market.providers import get_catalog, parse_catalog
from hokma.market.stream import BACKOFF_SECONDS, TerminalError
from ibkr_fake_gateway import ACCOUNT1, ACCOUNT2, USER, IbkrFakeGateway

BACKOFF = (0.03, 0.03, 0.06)


def run(coroutine) -> None:
    asyncio.run(coroutine)


class Harness:
    """A fake Gateway, a session on it and everything the session reported."""

    def __init__(self, fake: IbkrFakeGateway | None = None, **config) -> None:
        self.fake = fake or IbkrFakeGateway()
        self.statuses: list[ibkr.SourceStatus] = []
        self.ticks: dict[str, list[rec.MarketTick]] = {}
        self.issues: list[rec.SymbolIssue] = []
        fields = dict(heartbeat=0.2, idle_timeout=0.6, connect_timeout=3.0, messages_per_second=45)
        fields.update(config)
        self.config = ibkr.SessionConfig(ports=(("paper", 0), ("live", 0)), **fields)
        self.session: ibkr.IbkrSession | None = None

    def build(self, check=None) -> "Harness":
        port = self.fake.port
        self.config = ibkr.SessionConfig(host=self.config.host, ports=(("paper", port), ("live", port)), client_id=self.config.client_id,
                                         heartbeat=self.config.heartbeat, idle_timeout=self.config.idle_timeout,
                                         connect_timeout=self.config.connect_timeout, messages_per_second=self.config.messages_per_second)
        self.session = ibkr.IbkrSession(self.config, backoff=BACKOFF)
        self.session.add_status_listener(self.statuses.append)
        if check is not None:
            self.session.set_account_check(check)
        return self

    async def __aenter__(self) -> "Harness":
        if self.fake._thread is None:
            self.fake.start()
        if self.session is None:
            self.build()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.session.stop()
        self.fake.stop()

    async def until(self, predicate, timeout: float = 5.0) -> None:
        end = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < end:
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"not reached; statuses {self.codes()}; requests {self.fake.request_names()}")

    def codes(self) -> list[str]:
        return [f"{s.state}:{s.code}" for s in self.statuses]

    async def live(self) -> None:
        await self.session.start()
        await self.until(lambda: self.session.is_live)

    def watch(self, key: str, spec: rec.ContractSpec) -> None:
        self.ticks.setdefault(key, [])
        self.session.subscribe_market(key, spec, self.ticks[key].append, self.issues.append)

    def last(self, key: str) -> rec.MarketTick:
        return self.ticks[key][-1]


SPY = rec.ContractSpec(rec.EQUITY, "SPY")
OPTION = rec.ContractSpec(rec.OPTION, "SPY", expiry="20261218", strike=500.0, right="C", multiplier="100", trading_class="SPY")
NQ_ROOT = rec.ContractSpec(rec.FUTURE, "NQ", exchange="CME")


# ----------------------------------------------------------------------------------------------------- the address and the config


def test_check_address_accepts_only_this_machine():
    ibkr.check_address("127.0.0.1", 4002)
    for host in ("localhost", "0.0.0.0", "192.168.1.5", "10.0.0.2", "example.com", ""):
        with pytest.raises(TerminalError) as error:
            ibkr.check_address(host, 4002)
        assert error.value.code == "connections.ibkr_denied"
    for port in (0, -1, 70000, True, "4002"):
        with pytest.raises(TerminalError):
            ibkr.check_address("127.0.0.1", port)


def test_a_foreign_host_never_opens_a_socket():
    async def go():
        async with Harness() as h:
            h.config = ibkr.SessionConfig(host="192.168.1.5", ports=(("paper", h.fake.port), ("live", h.fake.port)))
            h.session = ibkr.IbkrSession(h.config, backoff=BACKOFF)
            await h.session.start()
            await h.until(lambda: h.session.status.state == "down")
            assert h.session.status.code == "connections.ibkr_denied"
            assert h.fake.connections == 0
    run(go())


def test_the_catalog_gives_the_ports_the_client_id_and_the_limits():
    spec = get_catalog().get("ibkr")
    config = ibkr.SessionConfig.from_spec(spec)
    assert (config.host, config.port("paper"), config.port("live")) == ("127.0.0.1", 4002, 4001)
    assert (config.heartbeat, config.idle_timeout, config.messages_per_second) == (15.0, 30.0, 45)
    assert config.client_id == spec.stream["client_id"] > 0
    assert spec.stream["measured_in_i1"] is False and spec.stream["pending_i1"]
    assert set(spec.asset_classes) == {"equity", "future"} and spec.enabled_by_default is False and spec.role == "broker"
    assert set(spec.stream) >= {"client_id", "heartbeat_seconds", "idle_timeout_seconds", "connect_timeout_seconds", "messages_per_second"}
    assert get_catalog().default_priority["future"].index("ibkr") == get_catalog().default_priority["future"].index("schwab") + 1


def test_a_gateway_provider_needs_a_loopback_host_and_both_ports():
    import json
    from hokma.market.providers import CATALOG_FILE

    raw = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    for change in ({"host": "192.168.1.5"}, {"host": None}, {"ports": {"paper": 4002}}, {"ports": {"paper": 4002, "live": 0}}, {"ports": {}}):
        bad = json.loads(json.dumps(raw))
        bad["providers"]["ibkr"].update(change)
        with pytest.raises(ValueError):
            parse_catalog(bad)
    assert parse_catalog(raw).get("ibkr").ports == {"paper": 4002, "live": 4001}


def test_the_download_urls_of_the_gateway_are_the_official_installers():
    download = get_catalog().get("ibkr")  # the card reads them through providers.json
    import json
    from hokma.market.providers import CATALOG_FILE

    urls = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))["providers"]["ibkr"]["gateway"]["download"]
    assert set(urls) == {"windows", "linux", "macos_arm", "macos_intel"}
    assert all(u.startswith("https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/") for u in urls.values())
    assert download is not None


def test_the_registry_builds_the_source_and_it_streams():
    spec = get_catalog().get("ibkr")
    source = ADAPTERS["ibkr"](spec, None, None)
    assert source.provider_id == "ibkr" and source.capabilities.streaming is True


def test_ib_async_is_imported_only_by_the_lib_file():
    root = Path(__file__).resolve().parents[1]
    found = {p.relative_to(root).as_posix() for p in root.rglob("*.py")
             if re.search(r"^\s*(?:import|from)\s+ib_async\b", p.read_text(encoding="utf-8"), re.M)}
    assert found == {"hokma/broker/ibkr/_lib.py"}


# ------------------------------------------------------------------------------------------------------------- the connection


def test_it_connects_with_the_fixed_client_id_and_reports_connecting_then_live():
    async def go():
        async with Harness(client_id=4242) as h:
            await h.live()
            assert h.codes()[-2:] == ["connecting:", "live:connected"]
            assert h.fake.client_ids == [4242]
            assert h.session.managed_accounts() == [ACCOUNT1]
    run(go())


def test_before_it_starts_it_is_down_and_nothing_can_go_out():
    async def go():
        async with Harness() as h:
            assert h.session.status.state == "down" and h.session.status.code == "not_started"
            assert h.session.managed_accounts() == []
            with pytest.raises(ibkr.Unavailable):
                await h.session.cancel_order(1)
    run(go())


def test_the_mode_picks_the_port_and_a_change_reconnects_on_the_other():
    async def go():
        paper, live = IbkrFakeGateway().start(), IbkrFakeGateway().start()
        config = ibkr.SessionConfig(ports=(("paper", paper.port), ("live", live.port)), heartbeat=1.0, idle_timeout=2.0, connect_timeout=3.0)
        session = ibkr.IbkrSession(config, backoff=BACKOFF)
        try:
            await session.start("paper")
            for _ in range(200):
                if session.is_live:
                    break
                await asyncio.sleep(0.01)
            assert paper.connections == 1 and live.connections == 0
            session.set_mode("live")
            for _ in range(300):
                if live.connections == 1 and session.is_live:
                    break
                await asyncio.sleep(0.01)
            assert live.connections == 1 and session.mode == "live" and session.is_live
            with pytest.raises(ValueError):
                session.set_mode("demo")
        finally:
            await session.stop()
            paper.stop()
            live.stop()
    run(go())


def test_it_reconnects_after_a_drop_and_puts_every_subscription_back():
    async def go():
        async with Harness() as h:
            h.watch("SPY", SPY)
            h.session.watch_account(ACCOUNT1)
            h.session.watch_pnl(ACCOUNT1)
            await h.live()
            await h.until(lambda: h.ticks["SPY"])
            before = len(h.fake.requests("MarketDataRequest"))
            h.fake.drop_clients()
            await h.until(lambda: any(c.startswith("reconnecting:") for c in h.codes()))
            await h.until(lambda: h.session.is_live and len(h.fake.requests("MarketDataRequest")) == before + 1)
            assert h.fake.lines() == {"SPY"}
            assert len(h.fake.requests("AccountDataRequest")) == 2 and len(h.fake.requests("PnLRequest")) == 2
            assert h.fake.connections == 2
    run(go())


def test_gateway_closed_is_down_with_its_code_and_it_goes_live_by_itself_when_it_opens_again():
    async def go():
        async with Harness() as h:
            h.watch("SPY", SPY)
            await h.live()
            h.fake.stop()
            await h.until(lambda: h.session.status.code == "connections.ibkr_gateway_closed")
            assert h.session.status.state == "down"
            h.fake.restart()
            await h.until(lambda: h.session.is_live and h.ticks["SPY"])
            assert h.fake.lines() == {"SPY"}
    run(go())


def test_the_backoff_is_the_one_of_the_market_streams():
    assert BACKOFF_SECONDS == (1, 2, 4, 8, 16, 30)
    assert ibkr.IbkrSession()._backoff == BACKOFF_SECONDS


def test_the_heartbeat_is_the_only_periodic_request():
    async def go():
        async with Harness(heartbeat=0.1, idle_timeout=2.0) as h:
            h.watch("SPY", SPY)
            await h.live()
            await h.until(lambda: h.ticks["SPY"])
            await asyncio.sleep(0.3)
            count = len(h.fake.requests())
            await asyncio.sleep(1.0)
            fresh = h.fake.request_names()[count:]
            assert len(fresh) >= 5 and set(fresh) == {"CurrentTimeRequest"}
    run(go())


def test_no_answer_to_the_heartbeat_closes_and_reconnects():
    async def go():
        async with Harness(heartbeat=0.1, idle_timeout=0.3) as h:
            await h.live()
            h.fake.mute_heartbeat = True
            await h.until(lambda: "reconnecting:timeout" in h.codes())
            h.fake.mute_heartbeat = False
            await h.until(lambda: h.session.is_live and h.fake.connections >= 2)
    run(go())


# ------------------------------------------------------------------------------------------------------------------- the codes


def test_code_1100_reconnecting_1102_live_and_1101_asks_for_every_stream_again():
    async def go():
        async with Harness() as h:
            h.watch("SPY", SPY)
            h.session.watch_pnl(ACCOUNT1)
            await h.live()
            await h.until(lambda: h.ticks["SPY"])
            h.fake.send_error(-1, 1100, "connectivity lost")
            await h.until(lambda: h.session.status.code == "lost" and h.session.status.state == "reconnecting")
            h.fake.send_error(-1, 1102, "restored, data maintained")
            await h.until(lambda: h.session.is_live)
            assert len(h.fake.requests("MarketDataRequest")) == 1
            h.fake.send_error(-1, 1100, "connectivity lost")
            await h.until(lambda: h.session.status.code == "lost")
            h.fake.send_error(-1, 1101, "restored, data lost")
            await h.until(lambda: h.session.is_live and len(h.fake.requests("MarketDataRequest")) == 2)
            assert len(h.fake.requests("PnLRequest")) == 2 and len(h.fake.requests("CancelMarketData")) == 1
    run(go())


def test_a_competing_session_is_down_with_its_code_and_data_comes_back_when_the_farm_is_ok_again():
    async def go():
        async with Harness() as h:
            h.watch("SPY", SPY)
            await h.live()
            h.fake.send_error(-1, 10197, "competing live session")
            await h.until(lambda: h.session.status.code == "connections.ibkr_competing_session")
            assert h.session.status.state == "down" and not h.session.is_live
            h.fake.send_error(-1, 2104, "market data farm connection is OK")
            await h.until(lambda: h.session.is_live and len(h.fake.requests("MarketDataRequest")) == 2)
    run(go())


def test_farm_notices_do_not_change_the_state():
    async def go():
        async with Harness() as h:
            await h.live()
            for code in (2104, 2106, 2158):
                h.fake.send_error(-1, code, "farm is OK")
            await asyncio.sleep(0.2)
            assert h.codes()[-1] == "live:connected" and len(h.statuses) == 3     # not_started, connecting, live
    run(go())


def test_a_symbol_without_data_permission_fails_alone_and_the_others_go_on():
    async def go():
        async with Harness() as h:
            h.fake.denied.add("SPY")
            h.watch("SPY", SPY)
            h.watch("NQ", rec.ContractSpec(rec.FUTURE, "NQ", con_id=700001, exchange="CME"))
            await h.live()
            await h.until(lambda: h.issues and h.ticks["NQ"])
            assert h.issues == [rec.SymbolIssue("SPY", 354, "not_entitled")]
            assert h.session.is_live and "SPY" not in h.session.subscribed_keys()
    run(go())


def test_code_10089_is_treated_like_354():
    async def go():
        async with Harness() as h:
            h.watch("SPY", SPY)
            await h.live()
            await h.until(lambda: h.ticks["SPY"])
            req_id = h.fake.requests("MarketDataRequest")[0].reqId
            h.fake.send_error(req_id, 10089, "requires additional subscription")
            await h.until(lambda: h.issues)
            assert h.issues[0].kind == "not_entitled" and h.issues[0].code == 10089
    run(go())


def test_the_line_limit_of_ibkr_is_reported_as_a_limit_and_not_retried():
    async def go():
        fake = IbkrFakeGateway()
        fake.max_lines = 1
        async with Harness(fake) as h:
            h.watch("SPY", SPY)
            await h.live()
            await h.until(lambda: h.ticks["SPY"])
            h.watch("NQ", rec.ContractSpec(rec.FUTURE, "NQ", con_id=700001, exchange="CME"))
            await h.until(lambda: h.issues)
            assert h.issues[0].kind == "limit" and h.issues[0].key == "NQ"
            await asyncio.sleep(0.2)
            assert len(h.fake.requests("MarketDataRequest")) == 2
    run(go())


def test_an_unknown_symbol_is_reported_and_dropped():
    async def go():
        async with Harness() as h:
            h.watch("ZZZ", rec.ContractSpec(rec.EQUITY, "ZZZ"))
            await h.live()
            await h.until(lambda: h.issues)
            assert h.issues[0].kind == "unknown" and h.session.is_live
    run(go())


# ------------------------------------------------------------------------------------------------------------- the account check


def test_another_account_in_gateway_is_down_wrong_account_with_no_subscription_and_no_order(monkeypatch):
    monkeypatch.setattr(external, "load_key", lambda entry, create=False: b"k" * 32)

    async def go():
        fake = IbkrFakeGateway(accounts=(ACCOUNT2,))
        async with Harness(fake) as h:
            h.build(check=ibkr.fingerprint_check(lambda: ACCOUNT1))
            h.watch("SPY", SPY)
            h.session.watch_account(ACCOUNT1)
            await h.session.start()
            await h.until(lambda: h.session.status.code == "connections.ibkr_wrong_account")
            await asyncio.sleep(0.15)
            assert h.session.status.state == "down" and not h.session.is_live and h.session.managed_accounts() == []
            assert h.fake.requests("MarketDataRequest") == [] and h.fake.requests("AccountDataRequest") == []
            with pytest.raises(ibkr.Unavailable):
                await h.session.place_orders(SPY, [rec.OrderSpec("BUY", Decimal(1), "MKT")])
            assert h.fake.requests("PlaceOrderRequest") == []
            fake.accounts = [ACCOUNT1]                      # the owner signs in to the right account: it recovers by itself
            await h.until(lambda: h.session.is_live)
    run(go())


def test_the_fingerprint_check_compares_by_hmac_and_accepts_when_nothing_is_saved(monkeypatch):
    monkeypatch.setattr(external, "load_key", lambda entry, create=False: b"k" * 32)
    check = ibkr.fingerprint_check(lambda: ACCOUNT1)
    assert check([ACCOUNT1]) and check([ACCOUNT2, ACCOUNT1]) and not check([ACCOUNT2]) and not check([])
    assert ibkr.fingerprint_check(lambda: None)([ACCOUNT2])
    monkeypatch.setattr(external, "load_key", lambda entry, create=False: None)
    assert not ibkr.fingerprint_check(lambda: ACCOUNT1)([ACCOUNT1])


# -------------------------------------------------------------------------------------------------------------------- market data


def test_a_tick_is_the_whole_state_and_an_update_changes_only_its_field():
    async def go():
        async with Harness() as h:
            h.watch("SPY", SPY)
            await h.live()
            await h.until(lambda: h.ticks["SPY"] and h.last("SPY").mark is not None)
            first = h.last("SPY")
            assert (first.bid, first.ask, first.last, first.bid_size, first.ask_size, first.volume) == (500.1, 500.12, 500.11, 3.0, 4.0, 123456.0)
            assert (first.open, first.high, first.low, first.close, first.mark) == (499.0, 501.0, 498.5, 497.9, 500.11)
            assert first.market_data_type == 1 and first.iv is None and first.open_interest is None
            h.fake.quote("SPY", last=500.5, last_size=7)
            await h.until(lambda: h.last("SPY").last == 500.5)
            second = h.last("SPY")
            assert second.bid == 500.1 and second.last_size == 7.0 and second.volume == 123456.0
            assert h.fake.requests("MarketDataRequest")[0].genericTickList == "221"
    run(go())


def test_a_side_without_quote_is_none_never_minus_one_or_zero():
    async def go():
        fake = IbkrFakeGateway()
        fake.quotes["SPY"] = {"last": 500.0, "last_size": 1}
        async with Harness(fake) as h:
            h.watch("SPY", SPY)
            await h.live()
            await h.until(lambda: h.ticks["SPY"])
            h.fake.quote("SPY", bid=-1.0, bid_size=0)
            await h.until(lambda: len(h.ticks["SPY"]) >= 2)
            tick = h.last("SPY")
            assert tick.bid is None and tick.bid_size is None and tick.ask is None and tick.volume is None and tick.mark is None
    run(go())


def test_an_option_comes_with_the_greeks_and_open_interest_of_ibkr():
    async def go():
        async with Harness() as h:
            h.watch("OPT", OPTION)
            await h.live()
            await h.until(lambda: h.ticks["OPT"] and h.last("OPT").delta is not None and h.last("OPT").open_interest is not None)
            t = h.last("OPT")
            assert (t.bid, t.ask, t.last) == (4.1, 4.2, 4.15)
            assert (t.iv, t.delta, t.gamma, t.theta, t.vega, t.theoretical, t.underlying_price) == (0.2, 0.5, 0.03, -0.1, 0.4, 4.15, 500.11)
            assert t.open_interest == 4321.0 and t.option_volume == 55.0
            assert h.fake.requests("MarketDataRequest")[0].genericTickList == "100,101,106"
            h.fake.quote("SPY:20261218:C:500", delta=0.55, iv=0.21)
            await h.until(lambda: h.last("OPT").delta == 0.55)
            assert h.last("OPT").iv == 0.21
    run(go())


def test_delayed_data_says_so_in_every_tick():
    async def go():
        fake = IbkrFakeGateway()
        fake.data_type_answer = 3                       # the account has no live permission: IBKR answers delayed whatever was asked
        async with Harness(fake) as h:
            h.watch("SPY", SPY)
            await h.live()
            await h.until(lambda: h.ticks["SPY"] and h.last("SPY").bid is not None)
            assert h.last("SPY").market_data_type == 3
    run(go())


def test_the_data_type_is_asked_at_connection_and_again_after_a_reconnection():
    async def go():
        async with Harness() as h:
            h.session.set_market_data_type(3)
            await h.live()
            await h.until(lambda: h.fake.requests("MarketDataTypeRequest"))
            assert [m.marketDataType for m in h.fake.requests("MarketDataTypeRequest")] == [3]
            h.fake.drop_clients()
            await h.until(lambda: len(h.fake.requests("MarketDataTypeRequest")) == 2 and h.session.is_live)
            with pytest.raises(ValueError):
                h.session.set_market_data_type(9)
    run(go())


def test_two_keys_on_one_instrument_share_one_line_and_it_is_cancelled_with_the_last():
    async def go():
        async with Harness() as h:
            await h.live()
            h.watch("A", SPY)
            h.watch("B", SPY)
            await h.until(lambda: h.ticks["A"] and h.ticks["B"])
            assert len(h.fake.requests("MarketDataRequest")) == 1
            h.session.unsubscribe_market("A")
            await asyncio.sleep(0.1)
            assert h.fake.requests("CancelMarketData") == []
            h.session.unsubscribe_market("B")
            await h.until(lambda: len(h.fake.requests("CancelMarketData")) == 1)
            assert h.fake.lines() == set()
    run(go())


def test_bars_come_whole_first_then_by_update_with_the_new_bar_flag():
    async def go():
        async with Harness() as h:
            base = 1_765_000_000 // 60 * 60
            h.fake.set_history("SPY", [(base, 1.0, 2.0, 0.5, 1.5, 10), (base + 60, 1.5, 2.5, 1.0, 2.0, 11)])
            updates: list[rec.BarsUpdate] = []
            h.session.subscribe_bars("SPY", SPY, updates.append)
            await h.live()
            await h.until(lambda: updates)
            first = updates[0]
            assert first.initial and not first.has_new_bar and [b.start_ms for b in first.bars] == [base * 1000, (base + 60) * 1000]
            assert first.bars[1] == rec.BarRecord((base + 60) * 1000, 1.5, 2.5, 1.0, 2.0, 11.0)
            request = h.fake.requests("HistoricalDataRequest")[0]
            assert request.keepUpToDate is True and request.barSizeSetting == "1 min" and request.formatDate == 2
            h.fake.bar_update("SPY", base + 60, 1.5, 2.6, 1.0, 2.1, 12)
            await h.until(lambda: len(updates) == 2)
            assert not updates[1].has_new_bar and [b.close for b in updates[1].bars] == [2.1]
            h.fake.bar_update("SPY", base + 120, 2.1, 2.2, 2.0, 2.15, 1)
            await h.until(lambda: len(updates) == 3)
            assert updates[2].has_new_bar and [b.start_ms for b in updates[2].bars] == [(base + 60) * 1000, (base + 120) * 1000]
            h.fake.drop_clients()
            await h.until(lambda: len(updates) == 4 and updates[3].initial)
    run(go())


def test_history_is_one_answer_and_the_blocking_form_serves_a_worker_thread():
    async def go():
        async with Harness() as h:
            base = 1_765_000_000 // 60 * 60
            h.fake.set_history("SPY", [(base, 1.0, 2.0, 0.5, 1.5, 10)])
            await h.live()
            bars = await h.session.history(SPY, "1 D", "1 min")
            assert bars == (rec.BarRecord(base * 1000, 1.0, 2.0, 0.5, 1.5, 10.0),)
            assert h.fake.requests("HistoricalDataRequest")[0].keepUpToDate is False
            again = await asyncio.to_thread(h.session.history_blocking, SPY, "1 D", "1 min")
            assert again == bars
    run(go())


def test_the_futures_root_resolves_to_its_contracts_and_the_option_params_come_from_ibkr():
    async def go():
        async with Harness() as h:
            await h.live()
            found = await h.session.contract_details(NQ_ROOT)
            assert [i.spec.con_id for i in found] == [700001, 700002] and [i.spec.expiry for i in found] == ["202612", "202703"]
            first = found[0]
            assert first.multiplier == Decimal("20") and first.min_tick == Decimal("0.25") and first.time_zone == "America/New_York"
            assert first.trading_hours and first.liquid_hours and first.last_trade_date == "20261218"
            exact = await h.session.contract_details(rec.ContractSpec(rec.FUTURE, "NQ", con_id=700002))
            assert [i.spec.expiry for i in exact] == ["202703"]
            assert await h.session.contract_details(rec.ContractSpec(rec.EQUITY, "ZZZ")) == []
            chains = await h.session.option_params("SPY", 756733)
            assert chains == [rec.OptionChain("SMART", 756733, "SPY", "100", ("20261218", "20270115"), (490.0, 495.0, 500.0, 505.0))]
    run(go())


# ---------------------------------------------------------------------------------------------------------- account and P&L


def test_account_values_positions_and_pnl_are_what_ibkr_streams_and_none_where_it_says_nothing():
    async def go():
        async with Harness() as h:
            h.session.watch_account(ACCOUNT1)
            h.session.watch_pnl(ACCOUNT1)
            await h.live()
            s = h.session
            assert s.account_value(ACCOUNT1, "NetLiquidation") == Decimal("100000.50")
            assert s.account_value(ACCOUNT1, "TotalCashValue") == Decimal("60000.25")
            assert s.account_value(ACCOUNT1, "BuyingPower", "USD") == Decimal("200000.00")
            assert s.account_value(ACCOUNT1, "InitMarginReq") is None and s.account_value(ACCOUNT2, "NetLiquidation") is None
            [position] = s.positions(ACCOUNT1)
            assert (position.spec.symbol, position.position, position.market_value, position.average_cost, position.unrealized_pnl) == \
                ("SPY", Decimal("10"), Decimal("5001.1"), Decimal("480.0"), Decimal("201.1"))
            assert position.spec.con_id == 756733
            await h.until(lambda: s.pnl(ACCOUNT1) is not None)
            pnl = s.pnl(ACCOUNT1)
            assert (pnl.daily, pnl.unrealized, pnl.realized) == (Decimal("150.25"), Decimal("201.1"), Decimal("12.5"))
            assert s.account_age(ACCOUNT1) is not None and s.account_age(ACCOUNT2) is None
            h.fake.set_pnl(ACCOUNT1, -75.5, 10.0, 12.5)
            await h.until(lambda: s.pnl(ACCOUNT1).daily == Decimal("-75.5"))
            h.fake.set_account_value(ACCOUNT1, "NetLiquidation", "99000.00", "USD")
            await h.until(lambda: s.account_value(ACCOUNT1, "NetLiquidation", "USD") == Decimal("99000.00"))
    run(go())


def test_the_pnl_reads_none_when_it_is_old_or_the_session_is_not_live():
    async def go():
        async with Harness() as h:
            h.session.watch_pnl(ACCOUNT1)
            await h.live()
            await h.until(lambda: h.session.pnl(ACCOUNT1) is not None)
            assert h.session.pnl(ACCOUNT1, max_age=5.0) is not None
            await asyncio.sleep(0.15)
            assert h.session.pnl(ACCOUNT1, max_age=0.05) is None                  # older than the freshness rule: no data from the broker
            h.fake.stop()
            await h.until(lambda: not h.session.is_live)
            assert h.session.pnl(ACCOUNT1) is None and h.session.positions(ACCOUNT1) == [] and h.session.account_values(ACCOUNT1) == []
    run(go())


def test_pnl_single_is_streamed_per_position():
    async def go():
        async with Harness() as h:
            seen: list[rec.PnlSingleRecord] = []
            h.session.watch_pnl_single(ACCOUNT1, 756733, seen.append)
            await h.live()
            await h.until(lambda: seen)
            assert (seen[0].con_id, seen[0].position, seen[0].daily, seen[0].unrealized, seen[0].value) == \
                (756733, Decimal("10"), Decimal("50.5"), Decimal("201.1"), Decimal("5001.1"))
            h.fake.set_pnl_single(ACCOUNT1, 756733, "10", 60.0, 210.0, 0.0, 5100.0)
            await h.until(lambda: h.session.pnl_single(ACCOUNT1, 756733).daily == Decimal("60.0"))
    run(go())


# ------------------------------------------------------------------------------------------------------------------- orders


def test_orders_go_out_with_type_price_tif_and_account_and_the_open_orders_are_loaded_at_connection():
    async def go():
        fake = IbkrFakeGateway()
        manual = fake.add_manual_order("SPY", "BUY", 5, 400.0)
        async with Harness(fake) as h:
            seen: list[rec.OrderRecord] = []
            h.session.add_order_listener(seen.append)
            await h.live()
            await h.until(lambda: any(o.order_id == manual for o in seen))
            assert h.session.order(manual).limit_price == Decimal("400.0")
            [oid] = await h.session.place_orders(SPY, [rec.OrderSpec("BUY", Decimal(2), "LMT", limit_price=Decimal("490.5"), account=ACCOUNT1,
                                                                      order_ref="hk-abc")])
            await h.until(lambda: (h.session.order(oid) or rec.OrderRecord).__class__ is rec.OrderRecord and h.session.order(oid).status == "Submitted")
            order = h.session.order(oid)
            assert (order.action, order.quantity, order.order_type, order.limit_price, order.tif, order.order_ref) == \
                ("BUY", Decimal(2), "LMT", Decimal("490.5"), "DAY", "hk-abc")
            sent = h.fake.requests("PlaceOrderRequest")[0]
            assert sent.order.account == ACCOUNT1 and sent.order.outsideRth is False and sent.order.transmit is True
            assert sent.contract.symbol == "SPY" and sent.order.tif == "DAY"
            await h.session.modify_order(oid, limit_price=Decimal("491.0"), quantity=Decimal(3))
            await h.until(lambda: h.session.order(oid).limit_price == Decimal("491.0"))
            assert h.session.order(oid).quantity == Decimal(3)
            assert await h.session.cancel_order(oid) is True
            done = await h.session.wait_order(oid, lambda o: o.status == "Cancelled", 2.0)
            assert done.status == "Cancelled"
            assert await h.session.cancel_order(oid) is False            # it does not work any more
    run(go())


def test_a_bracket_is_one_delivery_the_parent_held_and_only_the_last_child_transmits():
    async def go():
        async with Harness() as h:
            await h.live()
            ids = await h.session.place_orders(SPY, [
                rec.OrderSpec("BUY", Decimal(1), "LMT", limit_price=Decimal("500"), transmit=False, tif="GTC"),
                rec.OrderSpec("SELL", Decimal(1), "STP", stop_price=Decimal("490"), parent_index=0, transmit=False, tif="GTC"),
                rec.OrderSpec("SELL", Decimal(1), "LMT", limit_price=Decimal("520"), parent_index=0, transmit=True, tif="GTC")])
            await h.until(lambda: len(h.fake.requests("PlaceOrderRequest")) == 3)
            parent, stop, target = h.fake.requests("PlaceOrderRequest")
            assert (parent.order.transmit, stop.order.transmit, target.order.transmit) == (False, False, True)
            assert stop.order.parentId == parent.orderId == ids[0] and target.order.parentId == ids[0] and parent.order.parentId == 0
            assert (stop.order.orderType, stop.order.auxPrice, target.order.lmtPrice) == ("STP", 490.0, 520.0)
            await h.until(lambda: all(h.session.order(i) and h.session.order(i).status == "Submitted" for i in ids))
            await h.session.cancel_order(ids[0])                          # cancelling the entry cancels the children in IBKR
            await h.until(lambda: all(h.session.order(i).status == "Cancelled" for i in ids))
    run(go())


def test_an_oco_pair_shares_the_group_and_the_type_that_cancels_the_other_with_block():
    async def go():
        async with Harness() as h:
            await h.live()
            await h.session.place_orders(SPY, [
                rec.OrderSpec("SELL", Decimal(1), "STP", stop_price=Decimal("490"), oca_group="hk-oco-1"),
                rec.OrderSpec("SELL", Decimal(1), "LMT", limit_price=Decimal("520"), oca_group="hk-oco-1")])
            await h.until(lambda: len(h.fake.requests("PlaceOrderRequest")) == 2)
            first, second = h.fake.requests("PlaceOrderRequest")
            assert first.order.ocaGroup == second.order.ocaGroup == "hk-oco-1" and first.order.ocaType == second.order.ocaType == 1
    run(go())


def test_no_order_carries_an_algorithm_a_condition_or_an_adjustment_and_odd_types_are_refused():
    async def go():
        async with Harness() as h:
            await h.live()
            await h.session.place_orders(SPY, [rec.OrderSpec("BUY", Decimal(1), "STP LMT", limit_price=Decimal("500"), stop_price=Decimal("499"))])
            await h.until(lambda: h.fake.requests("PlaceOrderRequest"))
            order = h.fake.requests("PlaceOrderRequest")[0].order
            assert order.algoStrategy == "" and not order.algoParams and not order.conditions and order.adjustedOrderType == ""
            assert not order.HasField("triggerPrice") and not order.conditionsCancelOrder and not order.smartComboRoutingParams
            for bad in (rec.OrderSpec("BUY", Decimal(1), "TRAIL"), rec.OrderSpec("BUY", Decimal(1), "MKT", tif="IOC"),
                        rec.OrderSpec("HOLD", Decimal(1), "MKT")):
                with pytest.raises(ValueError):
                    await h.session.place_orders(SPY, [bad])
            assert len(h.fake.requests("PlaceOrderRequest")) == 1
    run(go())


def test_what_if_gives_margin_and_commission_and_sends_nothing_to_the_market():
    async def go():
        async with Harness() as h:
            await h.live()
            state = await h.session.what_if(SPY, rec.OrderSpec("BUY", Decimal(1), "LMT", limit_price=Decimal("500")))
            assert state.init_margin_change == Decimal("1250.5") and state.commission == Decimal("1.0") and state.currency == "USD"
            assert h.fake.orders == {}
    run(go())


def test_an_order_with_the_session_down_is_unavailable_at_once_and_never_goes_out_when_it_comes_back():
    async def go():
        async with Harness() as h:
            await h.live()
            h.fake.stop()
            await h.until(lambda: not h.session.is_live)
            started = time.monotonic()
            with pytest.raises(ibkr.Unavailable):
                await h.session.place_orders(SPY, [rec.OrderSpec("BUY", Decimal(1), "MKT")])
            assert time.monotonic() - started < 0.2
            h.fake.restart()
            await h.until(lambda: h.session.is_live)
            await asyncio.sleep(0.2)
            assert h.fake.requests("PlaceOrderRequest") == []
    run(go())


def test_fills_and_their_commissions_reach_the_listeners_and_the_day_is_asked_again_after_a_reconnection():
    async def go():
        async with Harness() as h:
            fills: list[rec.FillRecord] = []
            commissions: list[rec.CommissionRecord] = []
            h.session.add_fill_listener(fills.append)
            h.session.add_commission_listener(commissions.append)
            await h.live()
            [oid] = await h.session.place_orders(SPY, [rec.OrderSpec("BUY", Decimal(2), "LMT", limit_price=Decimal("500"), account=ACCOUNT1)])
            await h.until(lambda: oid in h.fake.orders and h.fake.orders[oid]["status"] == "Submitted")
            h.fake.fill_order(oid, 2, 499.9, commission=1.25)
            await h.until(lambda: fills and commissions)
            fill = fills[0]
            assert (fill.order_id, fill.side, fill.shares, fill.price, fill.spec.symbol) == (oid, "BOT", Decimal(2), Decimal("499.9"), "SPY")
            assert commissions[0] == rec.CommissionRecord(fill.exec_id, Decimal("1.25"), "USD", Decimal("0.0"))
            assert h.session.order(oid).status == "Filled" and h.session.order(oid).filled == Decimal(2)
            assert await h.session.cancel_order(oid) is False
            h.fake.drop_clients()
            await h.until(lambda: len(fills) >= 2 and h.session.is_live)
            assert {f.exec_id for f in fills} == {fill.exec_id}            # the same execution again: the connector deduplicates by exec_id
    run(go())


def test_errors_about_an_order_are_told_by_kind_and_the_text_is_scrubbed():
    async def go():
        fake = IbkrFakeGateway()
        fake.refuse_orders["SPY"] = 163
        async with Harness(fake) as h:
            issues: list[rec.OrderIssue] = []
            h.session.add_issue_listener(issues.append)
            await h.live()
            [oid] = await h.session.place_orders(SPY, [rec.OrderSpec("BUY", Decimal(1), "LMT", limit_price=Decimal("1"))])
            await h.until(lambda: issues)
            assert (issues[0].order_id, issues[0].code, issues[0].kind) == (oid, 163, "precaution")
            fake.send_error(oid, 201, f"Order rejected for account {ACCOUNT1} user {USER}")
            await h.until(lambda: len(issues) == 2)
            assert issues[1].kind == "rejected" and ACCOUNT1 not in issues[1].text and "••••0001" in issues[1].text
    run(go())


# ------------------------------------------------------------------------------------------------------------------- the pacing


def test_orders_go_before_other_requests_in_the_queue():
    async def go():
        pacer = ibkr.Pacer(5)
        for _ in range(5):
            await pacer.acquire(ibkr.OTHER_PRIORITY)
        order: list[str] = []

        async def ask(name: str, priority: int):
            await pacer.acquire(priority)
            order.append(name)

        tasks = [asyncio.ensure_future(ask(f"data{i}", ibkr.OTHER_PRIORITY)) for i in range(5)]
        await asyncio.sleep(0.05)
        tasks += [asyncio.ensure_future(ask("order1", ibkr.ORDER_PRIORITY)), asyncio.ensure_future(ask("order2", ibkr.ORDER_PRIORITY))]
        await asyncio.gather(*tasks)
        assert order[:2] == ["order1", "order2"] and len(order) == 7
    run(go())


def test_the_queue_never_lets_more_requests_through_than_the_limit_in_one_second():
    async def go():
        fake = IbkrFakeGateway()
        for i in range(30):
            fake.add_contract(f"T{i:02d}", "STK", 800000 + i)
        async with Harness(fake, messages_per_second=20) as h:
            await h.live()
            fake.requests_log.clear()
            for i in range(30):
                h.watch(f"T{i:02d}", rec.ContractSpec(rec.EQUITY, f"T{i:02d}"))
            await h.until(lambda: len(fake.requests("MarketDataRequest")) == 30, timeout=10)
            assert len(fake.requests()) >= 60                                   # a lookup and a stream per symbol
            assert h.session._pacer.peak() <= 20                                # what the queue lets through, to the request
            assert fake.max_per_second() <= 40                                  # what the Gateway sees, with the jitter of a loaded machine (60 without the queue)
    run(go())


# --------------------------------------------------------------------------------------------------------------- secrets in logs


def test_no_log_line_of_the_library_or_the_session_carries_an_account_or_the_user():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.DEBUG)
    watched = [logging.getLogger(n) for n in ("ib_async", "ib_async.client", "ib_async.wrapper", "ib_async.ib", "ib_async.Decoder",
                                               "ib_async.requests", "hokma.broker.ibkr.session")]
    saved = [(lg, lg.level, lg.propagate) for lg in watched]
    for lg in watched:
        lg.setLevel(logging.DEBUG)
        lg.addHandler(handler)

    async def go():
        async with Harness() as h:
            ibkr.register_secret(USER, "••••user")
            h.session.watch_account(ACCOUNT1)
            h.session.watch_pnl(ACCOUNT1)
            h.watch("SPY", SPY)
            await h.live()
            await h.until(lambda: h.ticks["SPY"])
            [oid] = await h.session.place_orders(SPY, [rec.OrderSpec("BUY", Decimal(1), "LMT", limit_price=Decimal("1"), account=ACCOUNT1)])
            h.fake.send_error(-1, 2104, f"farm ok for {ACCOUNT1} and {ACCOUNT2} user {USER}")
            h.fake.send_error(oid, 201, f"rejected {ACCOUNT1} {USER}")
            await asyncio.sleep(0.2)
            logging.getLogger("ib_async.wrapper").error(f"Order for {ACCOUNT1} by {USER} failed", exc_info=ValueError(ACCOUNT1))
            logging.getLogger("ib_async.client").debug(f"<<< {ACCOUNT1},{USER}")
    try:
        run(go())
    finally:
        for lg, level, propagate in saved:
            lg.removeHandler(handler)
            lg.setLevel(level)
            lg.propagate = propagate
    text = stream.getvalue()
    assert text and ACCOUNT1 not in text and ACCOUNT2 not in text and USER not in text
    assert "••••0001" in text


def test_scrub_masks_known_identifiers_and_anything_shaped_like_an_account():
    ibkr.register_secret(USER)
    out = ibkr.scrub(f"Error for {ACCOUNT1}, {ACCOUNT2}, F1234567 and {USER}: DU12 is not an account")
    assert ACCOUNT1 not in out and ACCOUNT2 not in out and "F1234567" not in out and USER not in out and "DU12" in out
    assert "••••0001" in out and "••••0002" in out


def test_scrub_masks_a_three_letter_prefix_account():
    out = ibkr.scrub("Error for DUA000003 and U00005 but DUAB00003 stays")
    assert "DUA000003" not in out and "U00005" not in out and "••••0003" in out


def test_the_session_and_its_records_never_show_an_account_in_their_repr():
    async def go():
        async with Harness() as h:
            await h.live()
            assert ACCOUNT1 not in repr(h.session) and ACCOUNT1 not in str(h.statuses)
    run(go())
