"""Hokma 1.8.5 (task 3435): the futures backtest reads the NinjaTrader 8 data that Hokma saved (`hokma.data.nt8_history`)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pandas as pd
import pytest

from hokma.backtest import data_feed
from hokma.data import nt8_history
from hokma.market import _lib

UTC = timezone.utc
OPEN = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)                  # 09:00 New York, inside the CME session of 2026-12-07


def ns(moment):
    return int(moment.timestamp()) * 10**9


def minute_rows(first, count, *, base=20000.0):
    rows = []
    for i in range(count):
        px = base + i
        rows.append((ns(first + timedelta(minutes=i)), px, px + 2, px - 1, px + 1, 10 + i, None, None, "HISTORICO"))
    return rows


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("HOKMA_DATA_DIR", str(tmp_path))
    folder = tmp_path / "market" / "NQ_12-26"
    _lib.write_rows(folder / "session=2026-12-07" / "velas_minuto.parquet", _lib.VELAS, minute_rows(OPEN, 30))
    _lib.write_rows(folder / "session=2026-12-08" / "velas_minuto.parquet", _lib.VELAS, minute_rows(OPEN + timedelta(days=1), 30, base=20100.0))
    return tmp_path


def test_the_store_says_whether_it_has_minute_bars(tmp_path, monkeypatch):
    monkeypatch.setenv("HOKMA_DATA_DIR", str(tmp_path))
    assert nt8_history.has_data() is False
    (tmp_path / "market" / "NQ_12-26").mkdir(parents=True)
    assert nt8_history.has_data() is False
    _lib.write_rows(tmp_path / "market" / "NQ_12-26" / "session=2026-12-07" / "velas_minuto.parquet", _lib.VELAS, minute_rows(OPEN, 3))
    assert nt8_history.has_data() is True


def test_a_contract_id_is_the_folder_of_its_ninjatrader_name():
    assert nt8_history.folder_of_contract("FUT:NQ:2026-12") == "NQ_12-26" and nt8_history.folder_of_contract("FUT:ES:2027-03") == "ES_03-27"
    assert nt8_history.folder_of_contract("CONT:NQ") is None and nt8_history.folder_of_contract("EQ:AAPL") is None


def test_minute_bars_keep_the_open_time_and_five_minute_bars_are_built_from_them(store):
    raw = nt8_history.fetcher("FUT:NQ:2026-12", "1m")
    assert len(raw.frame) == 60 and raw.frame.index[0] == pd.Timestamp(OPEN) and raw.frame.iloc[0]["open"] == 20000.0
    five = nt8_history.fetcher("FUT:NQ:2026-12", "5m").frame
    first = five.iloc[0]                                                              # the minutes 14:00 to 14:04 of the first session
    assert five.index[0] == pd.Timestamp(OPEN) and first["open"] == 20000.0 and first["high"] == 20006.0 and first["low"] == 19999.0
    assert first["close"] == 20005.0 and first["volume"] == sum(10 + i for i in range(5))


def test_a_day_is_one_cme_session_labelled_at_midnight_utc(store):
    day = nt8_history.fetcher("FUT:NQ:2026-12", "1D").frame
    assert list(day.index) == [pd.Timestamp("2026-12-07", tz="UTC"), pd.Timestamp("2026-12-08", tz="UTC")]
    assert day.iloc[0]["open"] == 20000.0 and day.iloc[0]["close"] == 20030.0 and day.iloc[0]["volume"] == sum(10 + i for i in range(30))


def test_a_contract_or_a_length_that_the_store_does_not_have_answers_no_data(store):
    from hokma.data.providers import NoDataError

    for symbol, interval in (("FUT:NQ:2027-03", "5m"), ("CONT:NQ", "5m"), ("FUT:NQ:2026-12", "7m")):
        with pytest.raises(NoDataError):
            nt8_history.fetcher(symbol, interval)


def test_the_backtest_reads_the_saved_contract_first_and_names_its_source(store):
    loaded = data_feed.load("FUT:NQ:2026-12", "5m", start=OPEN - timedelta(hours=1), end=OPEN + timedelta(days=2), as_of=OPEN + timedelta(days=2))
    assert loaded.source == nt8_history.NT8_NAME and len(loaded.frame) == 12 and loaded.frame.iloc[0]["open"] == 20000.0


def test_a_run_told_to_use_nt8_reads_only_that_and_never_falls_to_another_source(store):
    fetch = data_feed.source_fetch("nt8")
    loaded = data_feed.load("FUT:NQ:2026-12", "1m", start=OPEN - timedelta(hours=1), end=OPEN + timedelta(days=2), as_of=OPEN + timedelta(days=2), fetch=fetch)
    assert loaded.source == nt8_history.NT8_NAME and len(loaded.frame) == 60
    with pytest.raises(data_feed.DataFeedError) as err:
        data_feed.load("FUT:NQ:2027-03", "5m", start=OPEN, end=OPEN + timedelta(days=2), as_of=OPEN + timedelta(days=2), fetch=fetch)
    assert err.value.code in ("no_data", "data_unavailable") and "nt8" in str(err.value).lower()
