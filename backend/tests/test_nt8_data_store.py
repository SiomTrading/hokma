"""The store of the NinjaTrader data (SPEC-041 adenda C, C7 and C11 points 8 and 13): blocks and live batches against the shared vectors of the AddOn
(nt8-addon/vectors/nt8_data_vectors_v1.json, made by make_data_vectors.py with the code of the ingest API of the Trading Core).

The sums, the canonical text and the block id of every vector come from the API; the rows that must be left in the Parquet were computed on their own. What is
checked here: the class of every answer, that a block with an altered sum is refused and writes nothing, the duplicate, HISTORICO over VIVO, the index and its
rebuild, the rollovers, the notices, the live tandas and the close of a session."""
from __future__ import annotations

import base64
import copy
import gzip
import json
from pathlib import Path

import pytest

from hokma.market import _lib
from hokma.market import nt8_store as ns
from hokma.market.nt8_store import Nt8Store

VECTOR_FILE = Path(__file__).resolve().parents[2] / "nt8-addon" / "vectors" / "nt8_data_vectors_v1.json"
DATA = json.loads(VECTOR_FILE.read_text(encoding="utf-8"))
BY_NAME = {v["name"]: v for v in DATA["vectors"]}
BLOCKS = [v["name"] for v in DATA["vectors"] if v["kind"] == "block"]
FOLDER = DATA["folder"]
CLOSED = ns.session_close_epoch("2027-01-15") + 10 * 3600          # a clock after the close of the sessions of the vectors


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(ns.session_close_epoch("2027-01-14") - 3600)      # one hour before the close of the session of 2027-01-14


@pytest.fixture
def store(tmp_path, clock) -> Nt8Store:
    made = Nt8Store(tmp_path / "market", clock=clock, autoflush=False)
    yield made
    made.close()


def send(store: Nt8Store, vector: dict):
    return store.ingest_block(vector["headers"], vector["gz_b64"])


def rows_of(store: Nt8Store, path: str) -> list[dict]:
    file = store.base / path
    kind = _lib.TICK if file.name.startswith("tick") else _lib.VELAS
    return [dict(zip(_lib.COLUMNS[kind], row)) for row in _lib.read_rows(file, kind)]


def files_of(store: Nt8Store) -> list[str]:
    return sorted(p.relative_to(store.base).as_posix() for p in store.base.rglob("*") if p.is_file())


def make_block(dataset: str, records: list[tuple], *, side: str = "last", origin: str = "HISTORICO", contract: str = "ES 03-27", from_ns: int | None = None,
               to_ns: int | None = None, **extra) -> tuple[dict, str]:
    """A block built with the copied code of the API: (headers, gz in base64). The records are in the order of the canonical fields."""
    spec = ns.SPECS[dataset]
    sums = ns.compute_sums(spec, records)
    text = "".join(ns.canonical_line(r, spec.optional_last) for r in ns.sorted_records(spec, records))
    frm = from_ns if from_ns is not None else sums.min_ts
    to = to_ns if to_ns is not None else sums.max_ts + 1_000_000
    headers = {"block_id": ns.compute_block_id("Tradovate", contract, dataset, frm, to, sums.content_sha256), "provider": "Tradovate", "contract": contract,
               "dataset": dataset, "origin": origin, "from": str(frm), "to": str(to), "row_count": str(sums.row_count), "content_sha256": sums.content_sha256,
               "sum_price_ticks": str(sums.sum_price_ticks), "sum_size": str(sums.sum_size), "min_ts": str(sums.min_ts or 0), "max_ts": str(sums.max_ts or 0), **extra}      # the AddOn sends 0 for an empty block
    if dataset == "tick":
        headers["side"] = side
    return headers, base64.b64encode(gzip.compress(text.encode("utf-8"), mtime=0)).decode("ascii")


T0 = 1799937000000000000          # 2027-01-14T14:30:00Z


# ---------------------------------------------------------------------------------------------------- the vectors: one block of each kind


@pytest.mark.parametrize("name", BLOCKS)
def test_a_block_of_each_kind_is_answered_as_the_api_does_and_leaves_the_exact_rows(store, name):
    vector = BY_NAME[name]
    reply = send(store, vector)
    assert reply.http == 200 and reply.retry_after is None
    assert reply.body == vector["expected"]["data_block_ack"]["body"]              # STORED, rows, sums, min and max: the body the AddOn reads
    expected = vector["expected"]["files"]
    for item in expected:
        assert rows_of(store, item["path"]) == item["rows"]
    assert sorted(f for f in files_of(store) if f.endswith(".parquet")) == sorted(item["path"] for item in expected)


def test_the_vectors_canonical_text_is_what_the_api_hashes():
    for vector in DATA["vectors"]:
        text = vector["canonical_text"]
        if vector["kind"] == "block":
            assert ns.hashlib.sha256(text.encode()).hexdigest() == vector["headers"]["content_sha256"]
            assert gzip.decompress(base64.b64decode(vector["gz_b64"])).decode() == text
        else:
            assert ns.hashlib.sha256(text.encode()).hexdigest() == vector["message"]["content_sha256"]


def test_last_bid_and_ask_live_in_one_tick_file_in_time_order(store):
    for name in ("tick_ask", "tick_last", "tick_bid"):
        assert send(store, BY_NAME[name]).http == 200
    rows = rows_of(store, f"{FOLDER}/session=2027-01-14/tick.parquet")
    assert [(r["ts"], r["seq"], r["lado"]) for r in rows] == sorted((r["ts"], r["seq"], r["lado"]) for r in rows)
    assert {r["lado"] for r in rows} == {"last", "bid", "ask"} and len(rows) == 4 + 2 + 2
    bids = [r for r in rows if r["lado"] == "bid"]
    assert [r["precio"] for r in bids] == [4999.75, 4999.5] and all(r["agresor"] is None and r["bid"] is None for r in bids)


# ---------------------------------------------------------------------------------------------------- the sums: nothing is written when they do not match


@pytest.mark.parametrize("field,delta", [("sum_price_ticks", 1), ("sum_size", -1), ("row_count", 1)])
def test_a_block_with_an_altered_sum_is_refused_and_writes_nothing(store, field, delta):
    vector = copy.deepcopy(BY_NAME["tick_last"])
    vector["headers"][field] = str(int(vector["headers"][field]) + delta)
    vector["headers"]["block_id"] = vector["headers"]["block_id"]                  # the block id covers the content hash, not the sums
    reply = send(store, vector)
    assert reply.http == 422
    assert reply.body["error"] == "checksum_mismatch" and reply.body["code"] == "checksum_mismatch"      # "error" is a plain string: the AddOn reads it that way
    assert field in reply.body["detail"]["fields"] and reply.body["detail"]["scope"] == "block"
    assert files_of(store) == []                                                    # not a file, not an index, not a folder


def test_a_block_whose_body_changed_but_whose_headers_did_not_is_refused_and_writes_nothing(store):
    vector = BY_NAME["minute"]
    text = vector["canonical_text"].replace(";120\n", ";121\n", 1)
    assert text != vector["canonical_text"]
    altered = {**vector, "gz_b64": base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode()}
    reply = send(store, altered)
    assert reply.http == 422 and reply.body["error"] == "checksum_mismatch"
    assert {"sum_size", "content_sha256"} <= set(reply.body["detail"]["fields"])
    assert files_of(store) == []


def test_a_block_id_that_does_not_match_the_content_is_a_400(store):
    vector = copy.deepcopy(BY_NAME["minute"])
    vector["headers"]["content_sha256"] = "0" * 64
    reply = send(store, vector)
    assert reply.http == 400 and reply.body["error"] == "invalid_request"
    assert reply.body["detail"] == {"field": "X-block-id", "reason": "does_not_match_content"}
    assert files_of(store) == []


def test_a_body_that_is_not_gzip_and_rows_that_break_the_rules_are_422_invalid_rows(store):
    vector = copy.deepcopy(BY_NAME["minute"])
    vector["gz_b64"] = base64.b64encode(b"not a gzip").decode()
    reply = send(store, vector)
    assert reply.http == 422 and reply.body["error"] == "invalid_rows" and "GZIP_INVALID" in reply.body["detail"]["by_reason"]
    # a quote photo in a HISTORICO tick: the history has none (the live feed does)
    headers, gz = make_block("tick", [(T0, 20000, 1, 0, 19999, 20000, 5, 5, "C")])
    reply = store.ingest_block(headers, gz)
    assert reply.http == 422 and reply.body["detail"]["by_reason"] == {"QUOTE_IN_HISTORICAL": 1} and reply.body["detail"]["rows_rejected"] == 1
    # a bar whose high is under its close
    headers, gz = make_block("velas_minuto", [(T0, 20000, 20001, 19999, 20005, 10)])
    reply = store.ingest_block(headers, gz)
    assert reply.http == 422 and reply.body["detail"]["by_reason"] == {"BAR_INCONSISTENT": 1}
    assert files_of(store) == []


def test_bad_headers_are_a_400_with_the_field_and_the_reason(store):
    headers, gz = make_block("velas_minuto", [(T0, 20000, 20001, 19999, 20000, 10)])
    for change, field, reason in [({"dataset": "minute"}, "X-dataset", "legacy_contract"), ({"origin": "NOPE"}, "X-origin", "unknown_value"),
                                  ({"side": "mid"}, "X-side", "unknown_value"), ({"contract": "ES ../../x"}, "X-contract", "invalid_root"),
                                  ({"provider": ""}, "X-provider", "missing"), ({"min_ts": "x"}, "X-min-ts", "not_an_integer")]:
        reply = store.ingest_block({**headers, **change}, gz)
        assert reply.http == 400 and reply.body["detail"]["field"] == field and reply.body["detail"]["reason"] == reason, change
    assert store.ingest_block("nope", gz).http == 400
    assert files_of(store) == []


def test_a_contract_that_would_leave_its_folder_is_refused_even_if_the_root_is_valid(store):
    headers, gz = make_block("velas_minuto", [(T0, 20000, 20001, 19999, 20000, 10)], contract="ES 03-27/../../x")
    reply = store.ingest_block(headers, gz)
    assert reply.http == 400 and reply.body["detail"]["field"] == "X-contract"
    assert files_of(store) == []


def test_a_root_without_a_known_tick_size_is_refused_and_not_invented(store):
    headers, gz = make_block("velas_minuto", [(T0, 20000, 20001, 19999, 20000, 10)], contract="ZZZ 03-27")
    reply = store.ingest_block(headers, gz)
    assert reply.http == 422 and reply.body["detail"]["by_reason"] == {"UNKNOWN_TICK_SIZE": 1}
    assert files_of(store) == []


# ---------------------------------------------------------------------------------------------------- duplicate, HISTORICO over VIVO


def test_a_block_that_is_sent_again_is_stored_with_duplicate_and_changes_nothing(store):
    vector = BY_NAME["tick_last"]
    first = send(store, vector)
    before = {f: (store.base / f).read_bytes() for f in files_of(store) if f.endswith(".parquet")}
    again = send(store, vector)
    assert first.http == again.http == 200 and "duplicate" not in first.body
    assert again.body == {**first.body, "duplicate": True}
    assert {f: (store.base / f).read_bytes() for f in files_of(store) if f.endswith(".parquet")} == before
    other = send(store, BY_NAME["tick_bid"])                                           # the side is part of what a block is
    assert "duplicate" not in other.body


def test_an_empty_block_is_stored_and_recorded_but_has_no_file(store):
    headers, gz = make_block("velas_minuto", [], from_ns=T0, to_ns=T0 + 60_000_000_000)
    reply = store.ingest_block(headers, gz)
    assert reply.http == 200 and reply.body["rows"] == 0 and "min_ts" not in reply.body
    assert not any(f.endswith(".parquet") for f in files_of(store))
    assert store.stored_keys("Tradovate", "ES 03-27") == [f"velas_minuto|{T0}|{T0 + 60_000_000_000}"]
    assert store.ingest_block(headers, gz).body["duplicate"] is True


@pytest.mark.parametrize("live_first", [True, False])
def test_a_historico_bar_replaces_the_vivo_bar_of_the_same_ts_in_either_order(store, live_first):
    path = f"{FOLDER}/session=2027-01-14/velas_minuto.parquet"
    steps = [lambda: store.ingest_batch(BY_NAME["live_minute"]["message"]), lambda: send(store, BY_NAME["minute"])]
    for step in (steps if live_first else steps[::-1]):
        step()
    rows = rows_of(store, path)
    historic = BY_NAME["minute"]["expected"]["files"][0]["rows"]
    live = BY_NAME["live_minute"]["expected"]["files"][0]["rows"]
    assert [(r["ts"], r["origen"]) for r in rows] == [(historic[0]["ts"], "HISTORICO"), (historic[1]["ts"], "HISTORICO"), (historic[2]["ts"], "HISTORICO"), (live[1]["ts"], "VIVO")]
    assert rows[1] == historic[1] and rows[1]["close"] != live[0]["close"]           # the live bar of that minute did not win


def test_in_tick_the_two_origins_live_side_by_side_without_repeating_inside_each(store):
    send(store, BY_NAME["tick_last"])
    assert store.ingest_batch(BY_NAME["live_tick"]["message"])["status"] == "ok"
    store.flush(force=True, compact="all")
    path = f"{FOLDER}/session=2027-01-14/tick.parquet"
    rows = rows_of(store, path)
    assert sorted({r["origen"] for r in rows}) == ["HISTORICO", "VIVO"] and len(rows) == 4 + 3
    # an overlapping historic block (another range, so another block id) with the same ts and seq: the origin HISTORICO keeps one row of each key
    again = [(T0, 20000, 3, 0, None, None, None, None, "C"), (T0 + 250_000_000, 19999, 5, 0, None, None, None, None, "V")]
    headers, gz = make_block("tick", again, from_ns=T0 - 1, to_ns=T0 + 500_000_000)
    assert store.ingest_block(headers, gz).http == 200
    assert len(rows_of(store, path)) == 7 and sum(1 for r in rows_of(store, path) if r["origen"] == "HISTORICO") == 4
    # and the same live batch under another batch id: one row of each key in VIVO as well
    again_live = {**BY_NAME["live_tick"]["message"], "batch_id": 99}
    assert store.ingest_batch(again_live)["status"] == "ok"
    store.flush(force=True, compact="all")
    assert len(rows_of(store, path)) == 7


# ---------------------------------------------------------------------------------------------------- the index


def test_stored_keys_are_the_ranges_of_the_blocks_saved_in_the_form_the_addon_compares(store):
    for name in ("tick_last", "tick_bid", "tick_ask", "minute", "daily"):
        send(store, BY_NAME[name])
    keys = store.stored_keys("Tradovate", "ES 03-27")
    expect = []
    for name in ("tick_last", "tick_bid", "tick_ask", "minute", "daily"):
        h = BY_NAME[name]["headers"]
        head = h["dataset"] if h["dataset"] != "tick" or h["side"] == "last" else "tick|" + h["side"]
        expect.append(f"{head}|{h['from']}|{h['to']}")
    assert keys == expect
    assert store.stored_keys("OtherProvider", "ES 03-27") == [] and store.stored_keys("Tradovate", "NQ 03-27") == []


def test_the_summary_is_the_shape_the_card_reads(store):
    assert store.summary() == {"has_data": False, "dir": str(store.base), "total_bytes": 0, "contracts": [], "live": {"assets": [], "last_tick": None}, "last_event": None}
    for name in ("tick_last", "minute", "daily"):
        send(store, BY_NAME[name])
    summary = store.summary()
    assert set(summary) == {"has_data", "dir", "total_bytes", "contracts", "live", "last_event"} and summary["has_data"] is True
    (contract,) = summary["contracts"]
    assert set(contract) == {"contract", "root", "daily", "minute", "tick", "last_ts", "bytes"}
    assert contract["contract"] == FOLDER and contract["root"] == "ES"
    assert contract["daily"] == {"from": "2027-01-13", "to": "2027-01-14"}
    assert contract["minute"] == {"from": "2027-01-14", "to": "2027-01-14"} and contract["tick"] == {"from": "2027-01-14", "to": "2027-01-15"}
    assert contract["last_ts"] == "2027-01-14T23:00:00Z"                              # the last tick of the vector, 18:00 New York
    sizes = sum(p.stat().st_size for p in store.base.rglob("*.parquet"))
    assert contract["bytes"] == sizes == summary["total_bytes"] > 0


def test_the_index_is_written_and_rebuilt_from_the_folder_when_it_is_missing_or_does_not_match(tmp_path):
    first = Nt8Store(tmp_path / "market", autoflush=False)
    for name in ("tick_last", "tick_bid", "minute", "daily"):
        send(first, BY_NAME[name])
    wanted = first.summary()
    keys = first.stored_keys("Tradovate", "ES 03-27")
    index = tmp_path / "market" / ns.INDEX_NAME
    saved = json.loads(index.read_text(encoding="utf-8"))
    assert saved["contracts"][FOLDER]["sessions"]["tick"] == ["2027-01-14", "2027-01-15"] and saved["contracts"][FOLDER]["root"] == "ES"
    index.unlink()                                                                     # missing
    assert Nt8Store(tmp_path / "market", autoflush=False).summary() == wanted
    assert json.loads(index.read_text(encoding="utf-8"))["contracts"][FOLDER]["last_ts"] == saved["contracts"][FOLDER]["last_ts"]
    saved["contracts"][FOLDER]["bytes"] += 7                                         # it does not match the folder
    saved["contracts"][FOLDER]["sessions"]["velas_minuto"] = []
    index.write_text(json.dumps(saved), encoding="utf-8")
    again = Nt8Store(tmp_path / "market", autoflush=False)
    assert again.summary() == wanted and again.stored_keys("Tradovate", "ES 03-27") == keys
    index.write_text("{not json", encoding="utf-8")                                    # unreadable
    assert Nt8Store(tmp_path / "market", autoflush=False).summary() == wanted


def test_a_missing_sidecar_only_means_the_blocks_are_asked_again(tmp_path):
    first = Nt8Store(tmp_path / "market", autoflush=False)
    send(first, BY_NAME["minute"])
    (tmp_path / "market" / FOLDER / ns.SIDECAR_NAME).unlink()
    (tmp_path / "market" / ns.INDEX_NAME).unlink()
    again = Nt8Store(tmp_path / "market", autoflush=False)
    assert again.stored_keys("Tradovate", "ES 03-27") == [] and again.summary()["contracts"][0]["minute"] == {"from": "2027-01-14", "to": "2027-01-14"}
    assert send(again, BY_NAME["minute"]).body == BY_NAME["minute"]["expected"]["data_block_ack"]["body"]       # sent again: saved again, same rows
    assert len(rows_of(again, f"{FOLDER}/session=2027-01-14/velas_minuto.parquet")) == 3


# ---------------------------------------------------------------------------------------------------- rollovers


def rollover_body(**change) -> dict:
    body = {"proveedor": "Tradovate", "raiz": "ES", "regla": "NINJATRADER", "leido_utc": "2027-01-14T12:00:00Z", "version_cliente": "2.1.0",
            "contratos": [{"contrato": "ES 12-26", "mes_contrato": "2026-12", "fecha_cambio": "2026-12-10", "contrato_saliente": None},
                          {"contrato": "ES 03-27", "mes_contrato": "2027-03", "fecha_cambio": "2027-03-12", "contrato_saliente": "ES 12-26"}]}
    body.update(change)
    return body


def test_rollovers_are_checked_as_the_api_checks_them_and_answered_as_it_answers(store):
    reply = store.ingest_rollovers(rollover_body())
    assert reply.http == 200 and reply.body == {"raiz": "ES", "recibidos": 2, "nuevos": 2, "sin_cambio": 0, "vigentes": [
        {"contrato": "ES 12-26", "fecha_cambio": "2026-12-10", "contrato_saliente": None}, {"contrato": "ES 03-27", "fecha_cambio": "2027-03-12", "contrato_saliente": "ES 12-26"}]}
    again = store.ingest_rollovers(rollover_body())
    assert again.body["nuevos"] == 0 and again.body["sin_cambio"] == 2 and again.body["vigentes"] == reply.body["vigentes"]
    changed = rollover_body()
    changed["contratos"][1]["fecha_cambio"] = "2027-03-13"
    assert store.ingest_rollovers(changed).body["nuevos"] == 1
    for bad_body, field, reason in [(rollover_body(regla="X"), "regla", "invalid_rule"), (rollover_body(raiz="es"), "raiz", "invalid_root"),
                                    (rollover_body(contratos=[]), "contratos", "invalid_count"), (rollover_body(leido_utc="ayer"), "leido_utc", "invalid_format")]:
        denied = store.ingest_rollovers(bad_body)
        assert denied.http == 400 and denied.body["error"] == "invalid_request" and denied.body["detail"] == {"field": field, "reason": reason}
    swapped = rollover_body()
    swapped["contratos"].reverse()
    swapped["contratos"][0]["contrato_saliente"], swapped["contratos"][1]["contrato_saliente"] = "ES 12-26", None
    assert store.ingest_rollovers(swapped).body["detail"]["reason"] in ("invalid_previous", "out_of_order")


def test_the_english_names_of_protocol_md_mean_the_same_and_the_rollover_goes_to_the_index(store):
    body = {"req": 4, "provider": "Tradovate", "root": "ES", "read_utc": "2027-01-14T12:00:00Z", "client_version": "2.1.0",
            "rows": [{"contract": "ES 12-26", "date": "2026-12-10", "previous": None}, {"contract": "ES 03-27", "date": "2027-03-12", "previous": "ES 12-26"}]}
    reply = store.ingest_rollovers(body)
    assert reply.http == 200 and reply.body["nuevos"] == 2
    send(store, BY_NAME["minute"])
    entry = json.loads((store.base / ns.INDEX_NAME).read_text(encoding="utf-8"))["contracts"][FOLDER]
    assert entry["rollover"] == {"date": "2027-03-12", "previous": "ES 12-26"} and entry["root"] == "ES"


# ---------------------------------------------------------------------------------------------------- the notices of the AddOn


def event(batch_id: int, kind: str = "CLOCK_NOT_SYNCED", **change) -> dict:
    return {"type": "event", "stream": "events", "batch_id": batch_id, "kind": kind, "at": "2027-01-14T15:00:00Z", "detail": "the clock is 3 s off", "needs_decision": False,
            "warnings_24h": 1, **change}


def test_the_last_notice_and_the_last_ones_are_kept(tmp_path):
    store = Nt8Store(tmp_path / "market", autoflush=False, events_kept=3)
    for n in range(1, 6):
        ack = store.record_event(event(n, "LIVE_STOPPED" if n == 5 else "CLOCK_NOT_SYNCED", at=f"2027-01-14T15:0{n}:00Z"))
        assert ack == {"type": "ack", "stream": "events", "batch_id": n, "status": "ok", "rows": 1}
    saved = json.loads((tmp_path / "market" / ns.INDEX_NAME).read_text(encoding="utf-8"))["events"]
    assert saved["last"]["kind"] == "LIVE_STOPPED" and [e["at"][11:19] for e in saved["recent"]] == ["15:03:00", "15:04:00", "15:05:00"]
    assert store.summary()["last_event"] == {"kind": "LIVE_STOPPED", "detail": "the clock is 3 s off", "at": "2027-01-14T15:05:00Z"}
    assert store.record_event(event(9, kind="lower"))["status"] == "rejected"
    assert store.record_event({"type": "event", "stream": "events"}) is None            # cannot be told apart: no ack


# ---------------------------------------------------------------------------------------------------- live


def test_live_batches_are_acknowledged_as_the_api_does_and_the_tandas_are_written_apart(store, clock):
    tick = BY_NAME["live_tick"]
    assert store.ingest_batch(tick["message"]) == tick["expected"]["data_batch_ack"]
    journal = store.base / FOLDER / ns.JOURNAL_NAME
    assert journal.is_file() and not any(f.endswith(".parquet") for f in files_of(store))          # acknowledged and on disk, the tanda not written yet
    store.flush()                                                                      # not 30 s old
    assert journal.is_file()
    clock.now += 31
    store.flush()
    assert not journal.is_file()
    parts = [f for f in files_of(store) if "tick.part-" in f]
    assert len(parts) == 1 and not (store.base / FOLDER / "session=2027-01-14" / "tick.parquet").exists()
    assert store.summary()["live"]["last_tick"] == "2027-01-14T15:00:00Z"                  # the card has the live tick before the session is folded
    clock.now = CLOSED
    store.flush()                                                                      # the session closed: folded into its single file
    assert [f for f in files_of(store) if f.endswith(".parquet")] == [f"{FOLDER}/session=2027-01-14/tick.parquet"]
    assert rows_of(store, f"{FOLDER}/session=2027-01-14/tick.parquet") == tick["expected"]["files"][0]["rows"]


def test_a_live_bar_batch_is_written_at_once_and_a_repeat_is_a_duplicate(store):
    bar = BY_NAME["live_minute"]
    assert store.ingest_batch(bar["message"]) == bar["expected"]["data_batch_ack"]
    assert rows_of(store, f"{FOLDER}/session=2027-01-14/velas_minuto.parquet") == bar["expected"]["files"][0]["rows"]
    assert store.ingest_batch(bar["message"])["status"] == "duplicate"
    other = {**bar["message"], "records": [list(bar["message"]["records"][0])], "row_count": 1, "content_sha256": "2" * 64}
    ack = store.ingest_batch(other)
    assert ack["status"] == "rejected" and ack["reason"] == "batch_id_conflict"      # the same batch id with other content
    store.set_live_assets(["ES 03-27", "NQ 03-27", "ES 06-27"])                       # a new session of the AddOn: its batch ids start again
    assert store.summary()["live"]["assets"] == ["ES", "NQ"]
    assert store.ingest_batch(bar["message"])["status"] == "ok"


def test_a_live_batch_with_a_bad_sum_or_a_wrong_aggressor_is_rejected_and_nothing_is_kept(store):
    tick = copy.deepcopy(BY_NAME["live_tick"]["message"])
    tick["content_sha256"] = "1" * 64
    ack = store.ingest_batch(tick)
    assert ack["status"] == "rejected" and ack["reason"] == "checksum_mismatch" and ack["batch_id"] == 17 and ack["stream"] == tick["stream"]
    wrong = copy.deepcopy(BY_NAME["live_tick"]["message"])
    wrong["records"][0][8] = "V"                                                       # the price is at the ask: the aggressor is C
    wrong["content_sha256"] = ns.compute_sums(ns.TICK, [tuple(r) for r in wrong["records"]]).content_sha256
    ack = store.ingest_batch(wrong)
    assert ack["status"] == "rejected" and ack["reason"] == "invalid_rows" and ack["detail"]["by_reason"] == {"AGGRESSOR_MISMATCH": 1}
    bar = copy.deepcopy(BY_NAME["live_minute"]["message"])
    bar["row_count"] = 5
    assert store.ingest_batch(bar)["reason"] == "row_count_mismatch"
    assert store.ingest_batch({"type": "batch", "records": []}) is None                # not identifiable: no ack
    assert files_of(store) == []


def test_ticks_that_were_acknowledged_survive_a_crash_before_their_tanda(tmp_path, clock):
    first = Nt8Store(tmp_path / "market", clock=clock, autoflush=False)
    assert first.ingest_batch(BY_NAME["live_tick"]["message"])["status"] == "ok"
    assert (tmp_path / "market" / FOLDER / ns.JOURNAL_NAME).is_file()
    with (tmp_path / "market" / FOLDER / ns.JOURNAL_NAME).open("ab") as handle:
        handle.write(b'{"s":"2027-01-14","r":[[1,2')                                  # the line a crash cut
    second = Nt8Store(tmp_path / "market", clock=clock, autoflush=False)               # Hokma starts again: the journal becomes a part
    summary = second.summary()
    assert not (tmp_path / "market" / FOLDER / ns.JOURNAL_NAME).exists()
    assert summary["contracts"][0]["tick"] == {"from": "2027-01-14", "to": "2027-01-14"}
    second.flush(compact="all")
    assert rows_of(second, f"{FOLDER}/session=2027-01-14/tick.parquet") == BY_NAME["live_tick"]["expected"]["files"][0]["rows"]


def test_a_historic_tick_block_over_an_open_session_folds_its_live_ticks_first(store):
    assert store.ingest_batch(BY_NAME["live_tick"]["message"])["status"] == "ok"
    assert send(store, BY_NAME["tick_last"]).http == 200                                # the live tick is still in the journal: it is not lost
    rows = rows_of(store, f"{FOLDER}/session=2027-01-14/tick.parquet")
    assert len(rows) == 4 + 3 and not [f for f in files_of(store) if "tick.part-" in f or f.endswith(ns.JOURNAL_NAME)]
    assert [r["origen"] for r in rows if r["ts"] >= BY_NAME["live_tick"]["message"]["records"][0][0]] == ["VIVO"] * 3 + ["HISTORICO"]


def test_prices_are_the_exact_decimal_of_the_grid(store):
    headers, gz = make_block("velas_minuto", [(T0, 7, 8, 6, 7, 1)], contract="RTY 03-27")          # RTY has a tick of 0.1: 7 ticks are 0.7, not 0.7000000000000001
    assert store.ingest_block(headers, gz).http == 200
    (row,) = rows_of(store, "RTY_03-27/session=2027-01-14/velas_minuto.parquet")
    assert (row["open"], row["high"], row["low"], row["close"]) == (0.7, 0.8, 0.6, 0.7)
