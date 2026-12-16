"""Bug 1347 (task 3833): optimizing a year of minutes must not saturate the memory: lean reads of the bars and a warning before wide ranges."""
from datetime import datetime, timedelta, timezone

import pytest

from hokma.backtest import optimize
from hokma.data import nt8_history
from hokma.market import _lib

UTC = timezone.utc


def test_minute_bars_read_only_the_columns_a_backtest_uses_and_keep_the_values(tmp_path):
    first = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    rows = [(int((first + timedelta(minutes=i)).timestamp()) * 10**9, 20000.25 + i, 20002.25 + i, 19999.25 + i, 20001.25 + i, 10 + i, 1.0, 2.0, "HISTORICO") for i in range(5)]
    folder = tmp_path / "NQ_12-26"
    _lib.write_rows(folder / "session=2026-12-07" / "velas_minuto.parquet", _lib.VELAS, rows)
    frame = nt8_history.minute_bars(folder)
    assert list(frame.columns) == ["open", "high", "low", "close", "volume", "session"]
    assert frame["volume"].dtype == "int32" and frame["volume"].tolist() == [10, 11, 12, 13, 14]
    assert frame["open"].dtype == "float64" and frame["open"].iloc[1] == 20001.25      # prices keep their exact float64 value
    assert frame.index.is_monotonic_increasing and str(frame.index.tz) == "UTC"


def test_read_frame_with_columns_reads_only_those(tmp_path):
    path = tmp_path / "f.parquet"
    _lib.write_rows(path, _lib.VELAS, [(10**18, 1.0, 2.0, 0.5, 1.5, 3, 1.0, 1.0, "HISTORICO")])
    assert list(_lib.read_frame(path, _lib.VELAS, ("ts", "close")).columns) == ["ts", "close"]
    assert len(_lib.read_frame(path, _lib.VELAS).columns) == 9


def test_the_memory_estimate_counts_one_copy_of_the_bars_per_process():
    one_year = 350_000
    assert optimize.memory_estimate_mb(one_year, 1) == int(one_year * optimize.BYTES_PER_BAR_LOADING / 1e6)
    assert abs(optimize.memory_estimate_mb(one_year, 4) - 5 * optimize.memory_estimate_mb(one_year, 1)) <= 5


def test_the_memory_warning_only_shows_above_the_limit_and_never_raises(monkeypatch):
    monkeypatch.setattr(optimize, "_memory_limit_mb", lambda: 1000)
    assert optimize.memory_warning(1000, 4) == ()
    warning = optimize.memory_warning(10_000_000, 4)
    assert len(warning) == 1 and warning[0].startswith("memory_estimate:")
