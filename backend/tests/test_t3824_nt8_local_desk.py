"""Task 3824 (SPEC-048): the local data of NinjaTrader 8 as the source of a desk, history (Parquet store) and live (quotes of the AddOn)."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from desks_support import db, desks_db, env  # noqa: F401  (fixtures)

from hokma.broker import nt8_bridge
from hokma.desks import service
from hokma.desks.errors import DeskError
from hokma.market import _lib, nt8_local, symbols
from hokma.market.errors import MarketError
from hokma.market.history import ConnectedSource
from hokma.market.models import Candle, Series
from hokma.market.providers import get_catalog
from hokma.market.stream import Quote, SourceStatus, Tick

UTC = timezone.utc
OPEN = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
NOW = int((OPEN + timedelta(hours=3)).timestamp())
NAME = "NinjaTrader (datos locales)"


def rows(first, count):
    return [(int((first + timedelta(minutes=i)).timestamp()) * 10**9, 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i, 5, None, None, "HISTORICO") for i in range(count)]


def make(base, name, first=OPEN, count=30):
    _lib.write_rows(base / name / f"session={first.date().isoformat()}" / "velas_minuto.parquet", _lib.VELAS, rows(first, count))


@pytest.fixture
def store(tmp_path, monkeypatch):
    from hokma.data import nt8_history

    monkeypatch.setattr(nt8_history, "store_dir", lambda: tmp_path)
    return tmp_path


class Yahoo:
    name = "Yahoo Finance"

    def __init__(self):
        self.calls = []

    def search(self, query):
        return []

    def history(self, symbol, timeframe):
        self.calls.append((symbol, timeframe))
        return Series(symbol, symbol, "future", "CME", "USD", "America/New_York", -18000, [Candle(NOW, 1, 2, 0.5, 1.5, 10)], None, NOW, None, NOW, False, self.name)


class Config:
    loaded = True

    def __init__(self, off=("ibkr",), broker=False):
        self.off, self.broker = off, broker
        self.catalog = get_catalog()

    def is_enabled(self, pid):
        if pid == "ninjatrader_local":
            return nt8_local.available()
        if pid == "schwab":
            return self.broker
        return pid not in self.off

    def has_key(self, pid):
        return pid == "schwab" and self.broker

    def signed_in(self, pid):
        return pid == "schwab" and self.broker

    def order(self, asset_class):
        return list(self.catalog.default_priority.get(asset_class, ()))

    def read_secret(self, pid):
        return "x"


def chain(tmp_path, **kw):
    yahoo = Yahoo()
    return ConnectedSource(yahoo, Config(**kw), get_catalog(), tmp_path / "cache", fetch=lambda *a, **k: (500, ""), clock=lambda: NOW), yahoo


# ------------------------------------------------------------------------------------------------------------------------- history (US-1)

def test_the_provider_is_in_the_catalog_for_futures_with_no_key():
    spec = get_catalog().get("ninjatrader_local")
    assert spec.name == NAME and spec.asset_classes == ("future",) and spec.needs_key is False and spec.auth == "local" and spec.data_state == "live"


def test_the_chart_of_a_root_reads_the_saved_bars_of_the_contract_in_force(store, tmp_path):
    make(store, "NQ Dec26")                                         # a folder in a form other than the canonical one (bug 1350)
    source, yahoo = chain(tmp_path)
    series = source.history("NQ=F", "1m")
    assert series.source == NAME and len(series.candles) == 30 and yahoo.calls == []
    assert series.candles[0] == Candle(int(OPEN.timestamp()), 100.0, 102.0, 99.0, 101.0, 5.0)
    assert nt8_local.status("NQ=F")["contract"] == "NQ 12-26"


def test_a_length_above_one_minute_is_built_from_the_saved_minutes(store, tmp_path):
    make(store, "NQ_12-26")
    source, _ = chain(tmp_path)
    five = source.history("NQ=F", "5m")
    assert five.source == NAME and len(five.candles) == 6 and five.candles[0].h == 106.0 and five.candles[0].v == 25.0


def test_the_front_contract_is_the_one_the_rollover_says_is_in_force(store):
    make(store, "NQ_09-26", OPEN - timedelta(days=60))
    make(store, "NQ_12-26", OPEN)
    assert nt8_local.instrument_of("NQ=F", OPEN.date()) == "NQ 12-26"
    assert nt8_local.instrument_of("NQ=F", (OPEN - timedelta(days=30)).date()) == "NQ 09-26"


def test_a_desk_that_chose_only_local_data_reads_it_even_with_a_broker_connected(store, tmp_path):
    make(store, "NQ_12-26")
    source, _ = chain(tmp_path, broker=True)
    assert source.providers_for("NQ=F", {"ninjatrader_local"}.__contains__) == ["ninjatrader_local"]
    assert source.providers_for("NQ=F", {"schwab"}.__contains__) == ["schwab"]                  # the broker case does not change
    assert source.for_desk({"ninjatrader_local"}).history("NQ=F", "1m").source == NAME


# ------------------------------------------------------------------------------------------------------------------------- no data (US-3)

def test_with_an_empty_store_the_source_is_not_there_and_says_why(store, tmp_path):
    assert nt8_local.available() is False
    info = nt8_local.status("NQ=F")
    assert info["ok"] is False and info["code"] == "no_store" and info["reason"]
    assert nt8_local.instrument_of("NQ=F") is None and symbols.to_provider("ninjatrader_local", "NQ=F", "future") is None
    with pytest.raises(MarketError):
        nt8_local.candles("NQ=F", "1m", NOW)
    source, yahoo = chain(tmp_path)
    assert source.history("NQ=F", "1m").source == "Yahoo Finance"                                 # no hang, no crash: the next source answers


def test_a_root_the_store_does_not_have_says_no_contract_and_a_share_says_not_a_future(store):
    make(store, "NQ_12-26")
    assert nt8_local.status("ES=F")["code"] == "no_contract" and nt8_local.status("AAPL")["code"] == "not_a_future"
    with pytest.raises(MarketError):
        nt8_local.candles("ES=F", "1m", NOW)


def test_the_provider_symbol_is_the_name_ninjatrader_uses(store):
    make(store, "NQ_12-26")
    assert symbols.to_provider("ninjatrader_local", "NQ=F", "future", OPEN.date()) == "NQ 12-26"
    assert symbols.to_provider("ninjatrader_local", "AAPL", "equity") is None


# ------------------------------------------------------------------------------------------------------------------------- live (US-2)

class FakeBridge:
    def __init__(self):
        self.up, self.listeners, self.asked = True, [], []

    def connected(self):
        return self.up

    def subscribe(self, instruments):
        self.asked.append(list(instruments))

    def add_quote_listener(self, fn):
        self.listeners.append(fn)

    def remove_quote_listener(self, fn):
        self.listeners.remove(fn)

    def push(self, **record):
        for fn in list(self.listeners):
            fn(dict(record))


async def drain(source, count, timeout=2.0):
    out = []
    it = source.events().__aiter__()
    for _ in range(count):
        out.append(await asyncio.wait_for(it.__anext__(), timeout))
    return out


def run(coro):
    return asyncio.run(coro)


def test_the_quotes_of_the_addon_reach_the_hub_as_they_arrive_and_a_tick_only_when_the_price_moved():
    async def go():
        bridge = FakeBridge()
        source = nt8_local.NinjaTraderLocalSource(get_catalog().get("ninjatrader_local"), bridge=bridge, check_seconds=0.05)
        await source.connect()
        await source.subscribe(["NQ 12-26"])
        first = await drain(source, 1)
        assert isinstance(first[0], SourceStatus) and first[0].state == "live"
        await asyncio.sleep(0.1)
        assert bridge.asked and bridge.asked[0] == ["NQ 12-26"]
        bridge.push(instrument="NQ 12-26", bid=20000.25, ask=20000.5, last=20000.5, bid_size=3, ask_size=4, ts=1_700_000_000_000)
        bridge.push(instrument="NQ  12-26", bid=20000.0, ask=20000.5, last=20000.5, ts=1_700_000_000_500)     # same last: a quote, no tick
        bridge.push(instrument="ES 12-26", last=1.0)                                                         # not asked: ignored
        bridge.push(instrument="nq 12-26", last=20001.0, ts=1_700_000_001_000)
        got = await drain(source, 5)
        await source.close()
        return got

    got = run(go())
    kinds = [type(e).__name__ for e in got]
    assert kinds == ["Quote", "Tick", "Quote", "Quote", "Tick"]
    assert got[0].bid == 20000.25 and got[0].ask == 20000.5 and got[0].last == 20000.5 and got[0].symbol == "NQ 12-26"
    assert got[1] == Tick("NQ 12-26", 1_700_000_000_000, 20000.5) and got[4].price == 20001.0


def test_when_the_addon_goes_away_the_source_says_so_and_asks_again_when_it_returns():
    async def go():
        bridge = FakeBridge()
        source = nt8_local.NinjaTraderLocalSource(get_catalog().get("ninjatrader_local"), bridge=bridge, check_seconds=0.05)
        await source.connect()
        await source.subscribe(["NQ 12-26"])
        events = await drain(source, 1)
        bridge.up = False
        events += await drain(source, 1)
        bridge.up = True
        events += await drain(source, 1)
        await asyncio.sleep(0.1)
        await source.close()
        return events, bridge

    events, bridge = run(go())
    assert [(e.state, e.code) for e in events] == [("live", "connected"), ("reconnecting", "addon_disconnected"), ("live", "connected")]
    assert bridge.asked.count(["NQ 12-26"]) >= 2 and bridge.listeners == []


def test_the_real_bridge_hands_every_quote_to_its_listeners_and_a_broken_listener_does_not_stop_the_others():
    bridge = nt8_bridge.Nt8Bridge()
    seen = []

    def broken(record):
        raise RuntimeError("boom")

    bridge.add_quote_listener(broken)
    bridge.add_quote_listener(seen.append)
    bridge.add_quote_listener(seen.append)                                                                  # the same listener twice is one
    bridge._push_quote({"instrument": "NQ 12-26", "last": 1.0})
    assert seen == [{"instrument": "NQ 12-26", "last": 1.0}]
    bridge.remove_quote_listener(seen.append)
    bridge._push_quote({"instrument": "NQ 12-26", "last": 2.0})
    assert seen == [{"instrument": "NQ 12-26", "last": 1.0}]                                                # the listener that was removed hears nothing more


def test_live_data_is_offered_to_the_hub_only_while_an_addon_is_connected(monkeypatch):
    monkeypatch.setattr(nt8_local, "_bridge", lambda: type("B", (), {"connected": staticmethod(lambda: False)})())
    assert nt8_local.live_ready() is False
    monkeypatch.setattr(nt8_local, "_bridge", lambda: type("B", (), {"connected": staticmethod(lambda: True)})())
    assert nt8_local.live_ready() is True


# ------------------------------------------------------------------------------------------------------------------------- the desk

class _Connections:
    """The connection service as the desks see it: the real catalog, local data present or not."""

    loaded = True

    def __init__(self, added=()):
        self.catalog, self._added = get_catalog(), list(added)

    def is_enabled(self, pid):
        return nt8_local.available() if pid == "ninjatrader_local" else pid in self._added

    def is_added(self, pid):
        return self.is_enabled(pid)

    def has_key(self, pid):
        return pid in self._added

    def order(self, use):
        return list(self.catalog.default_priority.get(use, ()))


def test_the_desk_is_offered_local_data_only_when_the_store_has_data_and_never_gets_it_by_itself(desks_db, store, monkeypatch):
    monkeypatch.setattr(service, "_market_service", lambda: _Connections(["finnhub"]))
    made = service.create_desk("Futuros", 10000, db=desks_db)
    offered = {c["provider_id"] for c in service.list_connections(made["id"], desks_db)}
    assert "ninjatrader_local" not in offered                                                       # empty store: not offered
    with pytest.raises(DeskError) as error:
        service.set_connection(made["id"], "ninjatrader_local", True, desks_db)
    assert error.value.code == "nt8_local_no_data"
    make(store, "NQ_12-26")
    rows_now = {c["provider_id"]: c for c in service.list_connections(made["id"], desks_db)}
    assert rows_now["ninjatrader_local"]["name"] == NAME and rows_now["ninjatrader_local"]["enabled"] is False     # offered, not on
    assert service.activate_my_connections(made["id"], desks_db) == {"activated": [], "providers": ["finnhub"], "fallback_only": False}   # local data is never given
    assert "ninjatrader_local" not in service.activate_my_connections(made["id"], desks_db)["providers"]
    assert service.set_connection(made["id"], "ninjatrader_local", True, desks_db) == {"provider_id": "ninjatrader_local", "enabled": True}
    info = service.nt8_local_status(made["id"], "NQ=F", desks_db)
    assert info["used"] is True and info["ok"] is True and info["contract"] == "NQ 12-26" and info["available"] is True


def test_a_desk_with_local_data_but_no_contract_for_its_symbol_gets_the_reason(desks_db, store, monkeypatch):
    monkeypatch.setattr(service, "_market_service", lambda: _Connections())
    make(store, "NQ_12-26")
    made = service.create_desk("Futuros", 10000, db=desks_db)
    info = service.nt8_local_status(made["id"], "ES=F", desks_db)
    assert info["ok"] is False and info["code"] == "no_contract" and info["reason"]
    json.dumps(info)                                                                                  # it goes to the panel as is


# ------------------------------------------------------------------------------------------------------------------------- the hub

def test_the_hub_offers_local_data_as_a_live_candidate_only_while_the_addon_is_connected(store, monkeypatch):
    from hokma.market.hub import MarketHub

    make(store, "NQ_12-26")
    hub = MarketHub(get_catalog(), Config(), lambda: Yahoo(), clock=lambda: float(NOW), desk_providers=lambda desk_id: None)
    monkeypatch.setattr(nt8_local, "live_ready", lambda: False)
    assert [r.id for r, _ in hub._candidates("NQ=F", "future", frozenset())] == []
    monkeypatch.setattr(nt8_local, "live_ready", lambda: True)
    found = [(r.id, upstream) for r, upstream in hub._candidates("NQ=F", "future", frozenset())]
    assert found == [("ninjatrader_local", "NQ 12-26")]                                               # the AddOn subscribes to the contract in NinjaTrader's own name
    assert "ninjatrader_local" not in [c["id"] for c in hub.cards()] and "ninjatrader_local" not in get_catalog().default_priority["future"]
