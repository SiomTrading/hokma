"""Bug 1350 (task 3831): the NT8 store is read whatever the folder of the contract is called (`NQ_12-26`, `NQ 12-26`, `NQ Sept26`, `NQZ26`...)."""
from datetime import datetime, timedelta, timezone

import pytest

from hokma.data import nt8_history
from hokma.market import _lib

UTC = timezone.utc
OPEN = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)


def rows(first, count):
    return [(int((first + timedelta(minutes=i)).timestamp()) * 10**9, 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i, 5, None, None, "HISTORICO") for i in range(count)]


def make(base, name, first=OPEN):
    day = first.date().isoformat()
    _lib.write_rows(base / name / f"session={day}" / "velas_minuto.parquet", _lib.VELAS, rows(first, 10))


@pytest.mark.parametrize("name", ["NQ_12-26", "NQ 12-26", "nq_12-26", "NQ Dec26", "NQ DEC26", "NQ Dec 2026", "NQ_Dec-26", "NQ dic26", "NQZ26", "NQ Z26", "nq z26", "NQZ6"])
def test_the_contract_is_found_in_any_folder_form(tmp_path, name):
    make(tmp_path, name)
    assert nt8_history.resolve_folder("FUT:NQ:2026-12", tmp_path) == name
    assert nt8_history.folder_of_contract("FUT:NQ:2026-12", tmp_path) == name
    assert len(nt8_history.fetcher("FUT:NQ:2026-12", "1m", base=tmp_path).frame) == 10
    assert nt8_history.range_of("FUT:NQ:2026-12", tmp_path)["first"] == "2026-12-07"


@pytest.mark.parametrize("name,symbol", [("NQ Sept26", "FUT:NQ:2026-09"), ("NQ Sep26", "FUT:NQ:2026-09"), ("NQ Mar27", "FUT:NQ:2027-03"), ("NQ ene27", "FUT:NQ:2027-01"),
                                         ("NQ abr27", "FUT:NQ:2027-04"), ("NQ ago27", "FUT:NQ:2027-08"), ("NQ Jan27", "FUT:NQ:2027-01"), ("NQH27", "FUT:NQ:2027-03"), ("NQ U26", "FUT:NQ:2026-09")])
def test_month_names_in_english_and_spanish_and_nt_codes(tmp_path, name, symbol):
    make(tmp_path, name)
    assert nt8_history.resolve_folder(symbol, tmp_path) == name


def test_the_wrong_month_year_or_root_is_not_found(tmp_path):
    make(tmp_path, "NQ Dec26")
    make(tmp_path, "MNQ Dec26")
    assert nt8_history.resolve_folder("FUT:NQ:2026-09", tmp_path) is None
    assert nt8_history.resolve_folder("FUT:NQ:2027-12", tmp_path) is None
    assert nt8_history.resolve_folder("FUT:ES:2026-12", tmp_path) is None
    assert nt8_history.resolve_folder("FUT:MNQ:2026-12", tmp_path) == "MNQ Dec26"
    assert nt8_history.resolve_folder("CONT:NQ", tmp_path) is None and nt8_history.resolve_folder("FUT:NQ:2026-12", tmp_path / "nope") is None


def test_the_canonical_folder_wins_and_without_base_the_name_is_the_old_one(tmp_path):
    make(tmp_path, "NQ Dec26")
    make(tmp_path, "NQ_12-26")
    assert nt8_history.resolve_folder("FUT:NQ:2026-12", tmp_path) == "NQ_12-26"
    assert nt8_history.folder_of_contract("FUT:NQ:2026-12") == "NQ_12-26"
    assert nt8_history.folder_of_contract("FUT:NQ:2026-12", tmp_path / "empty") == "NQ_12-26"


def test_the_continuous_future_joins_folders_of_different_forms(tmp_path):
    make(tmp_path, "NQ Sept26", datetime(2026, 9, 8, 14, 0, tzinfo=UTC))
    make(tmp_path, "NQZ26")
    spans = nt8_history.contract_spans("NQ", tmp_path)
    assert [(s.folder, s.contract, s.canonical) for s in spans] == [("NQ Sept26", "NQ 09-26", "NQ_09-26"), ("NQZ26", "NQ 12-26", "NQ_12-26")]
    joined = nt8_history.join("NQ", datetime(2026, 9, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC), base=tmp_path)
    assert [s.span.contract for s in joined.segments] == ["NQ 09-26", "NQ 12-26"]
