"""Bug 1332 (task 3758): in the chat, `market_quote` and the market read of the desk said `interval_unavailable` for a share the screen of Hokma showed (VOO at 651.20).

The chat runs in the MCP process, whose IBKR session is the READER of the file (share.SharedSession): no socket, so the bars and the ticks of Interactive Brokers could not be
read there. The market read now goes to the server through the signed spool and runs the same code the chart runs. Synthetic data only."""
from __future__ import annotations

import threading

import pytest
from broker_orders_support import connections, desks_db, env, db, keys  # noqa: F401  (fixtures)
from test_ibkr_orders import ibkr  # noqa: F401  (fixture: the fake Gateway, the live session and the connector)

from hokma.broker.ibkr import session as sessions
from hokma.broker.ibkr import share
from hokma.kit import market_tools
from hokma.market.errors import INTERVAL_UNAVAILABLE, MarketError

QUOTE = {"symbol": "VOO", "name": "VOO", "last": 651.2, "change": 1.0, "change_pct": 0.15, "previous_close": 650.2, "high": 652.0, "low": 649.0,
         "volume": 10, "range": "tick", "currency": "USD", "time": 1, "market_open": None, "delayed": True, "stale": False,
         "source": "Interactive Brokers (delayed)", "quality": "indicative"}


@pytest.fixture
def chat(ibkr, tmp_path, monkeypatch):
    """The process of the chat: its session is the reader, and the spool is the one folder both sides use."""
    monkeypatch.setattr(sessions, "get_session", lambda: share.SharedSession())
    real = share.forward
    monkeypatch.setattr(share, "forward", lambda method, args, folder=None, wait=share.COMMAND_WAIT: real(method, args, tmp_path, min(wait, 3.0)))
    return tmp_path


def serving(folder):
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            share.serve_commands(folder, share.run_on_server)
            stop.wait(0.02)

    threading.Thread(target=loop, daemon=True).start()
    return stop


def test_the_quote_of_the_chat_is_the_one_the_server_reads(chat, monkeypatch):
    seen = []
    monkeypatch.setattr(market_tools, "quote_here", lambda symbol, desk_id: seen.append((symbol, desk_id)) or QUOTE)
    stop = serving(chat)
    try:
        answer = market_tools.quote("voo", 7)
    finally:
        stop.set()
    assert answer["last"] == 651.2 and answer["delayed"] is True and answer["quality"] == "indicative"
    assert seen == [("VOO", 7)]


def test_the_candles_of_the_chat_are_the_ones_the_server_reads(chat, monkeypatch):
    bars = {"symbol": "VOO", "interval": "5m", "currency": "USD", "count": 1, "source": "Interactive Brokers", "quality": "real", "stale": False,
            "candles": [{"t": 1, "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 3}]}
    seen = []
    monkeypatch.setattr(market_tools, "candles_here", lambda *a: seen.append(a) or bars)
    stop = serving(chat)
    try:
        answer = market_tools.candles("VOO", "5m", 10, 3)
    finally:
        stop.set()
    assert answer == bars and seen == [("VOO", "5m", 10, 3)]


def test_what_the_server_could_not_read_comes_back_in_its_own_words(chat, monkeypatch):
    def refuse(symbol, desk_id):
        raise LookupError(f"no market data for {symbol} (5m): the broker account has no market data subscription [not_entitled]")

    monkeypatch.setattr(market_tools, "quote_here", refuse)
    stop = serving(chat)
    try:
        with pytest.raises(LookupError, match="not_entitled"):
            market_tools.quote("VOO")
    finally:
        stop.set()


def test_with_no_server_the_error_says_so_and_is_not_interval_unavailable(chat, monkeypatch):
    def local(symbol, desk_id):
        raise LookupError("no market data for VOO (5m): x") from MarketError(INTERVAL_UNAVAILABLE)

    monkeypatch.setattr(market_tools, "quote_here", local)
    monkeypatch.setattr(market_tools, "candles_here", lambda *a: local("VOO", None))
    for call in (lambda: market_tools.quote("VOO"), lambda: market_tools.candles("VOO", "5m", 5)):
        with pytest.raises(LookupError) as raised:
            call()
        assert "server_unavailable" in str(raised.value) and INTERVAL_UNAVAILABLE not in str(raised.value)


def test_a_process_with_its_own_session_reads_locally_and_never_asks_the_spool(ibkr, tmp_path, monkeypatch):
    monkeypatch.setattr(share, "forward", lambda *a, **k: pytest.fail("a process with its own session must not use the spool"))
    monkeypatch.setattr(market_tools, "quote_here", lambda symbol, desk_id: QUOTE)
    assert market_tools.quote("VOO")["last"] == 651.2


def test_the_market_methods_are_reads_and_the_spool_still_refuses_other_names(chat):
    from hokma.broker.external import ConnectorError

    with pytest.raises(ConnectorError):
        share.forward("drop_everything", ())
