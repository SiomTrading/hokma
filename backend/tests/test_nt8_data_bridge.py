"""The data messages of the NinjaTrader 8 bridge and GET /api/nt8/data (SPEC-041 adenda C, C6, C11 points 9, 10 and 12).

A real server of the AddOn port, an AddOn simulated in Python that speaks nt8-addon/PROTOCOL.md (adenda C) and the shared vectors of the data messages. The store
(Parquet) is in a temporary folder; its own checks are in test_nt8_data_store.py."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixtures)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nt8_support import NAME, Addon, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import accounts_msg, connect_addon, nt  # noqa: F401  (fixtures)

from hokma.broker import nt8_api, nt8_bridge
from hokma.market import nt8_store
from hokma.market.nt8_store import Nt8Store
from hokma.rpc.ws import SESSION_TOKEN

DATA = json.loads((Path(__file__).resolve().parents[2] / "nt8-addon" / "vectors" / "nt8_data_vectors_v1.json").read_text(encoding="utf-8"))
BY_NAME = {v["name"]: v for v in DATA["vectors"]}
FOLDER = DATA["folder"]
AUTH = {"X-Hokma-Token": SESSION_TOKEN}


@pytest.fixture
def data(nt, tmp_path) -> Nt8Store:
    """The store of the bridge under test, in a folder of the test (the real one is the data folder of Hokma)."""
    store = Nt8Store(tmp_path / "market", autoflush=False)
    nt.bridge._data_store = store
    yield store
    store.close()


def block_message(name: str, req: int) -> dict:
    vector = BY_NAME[name]
    return {"req": req, "headers": vector["headers"], "gz": vector["gz_b64"]}


def answer(addon: Addon, t: str, n: int = 1) -> dict:
    assert wait_for(lambda: len(addon.got(t)) >= n, 5), f"no {t}"
    return addon.got(t)[n - 1]["body"]


def parquet_files(store: Nt8Store) -> list[str]:
    return sorted(p.relative_to(store.base).as_posix() for p in store.base.rglob("*.parquet"))


def test_auth_ok_says_data1_and_the_proof_does_not_change(nt):
    addon = Addon(nt.port, nt.token, now=nt.clock, version="2.1.0").open()
    nt.addons.append(addon)
    frames: list[dict] = []
    receive = addon.plain_recv
    addon.plain_recv = lambda timeout=5.0: frames.append(receive(timeout)) or frames[-1]
    assert addon.handshake()
    auth_ok = next(f for f in frames if f["t"] == "auth_ok")["body"]
    assert auth_ok["features"] == ["data1"] and set(auth_ok) == {"proof", "session_id", "features"}      # the proof is checked by handshake(): features are not in it


def test_a_block_goes_in_and_data_block_ack_has_the_shape_of_the_api(nt, data):
    addon = connect_addon(nt, "2.1.0")
    addon.send("data_block", block_message("tick_last", 11))
    reply = answer(addon, "data_block_ack")
    assert reply == {"req": 11, "http": 200, "retry_after": None, "body": BY_NAME["tick_last"]["expected"]["data_block_ack"]["body"]}
    assert parquet_files(data) == [f"{FOLDER}/session=2027-01-14/tick.parquet", f"{FOLDER}/session=2027-01-15/tick.parquet"]
    addon.send("data_block", block_message("tick_last", 12))                                  # the same block again
    again = answer(addon, "data_block_ack", 2)
    assert again["req"] == 12 and again["http"] == 200 and again["body"]["duplicate"] is True and again["body"]["status"] == "STORED"


def test_a_block_with_an_altered_sum_is_refused_over_the_wire_and_writes_nothing(nt, data):
    addon = connect_addon(nt, "2.1.0")
    message = block_message("minute", 5)
    message["headers"] = {**message["headers"], "sum_size": str(int(message["headers"]["sum_size"]) + 1)}
    addon.send("data_block", message)
    reply = answer(addon, "data_block_ack")
    assert reply["req"] == 5 and reply["http"] == 422 and reply["body"]["error"] == "checksum_mismatch" and "sum_size" in reply["body"]["detail"]["fields"]
    assert data.base.exists() is False or list(data.base.rglob("*")) == []


def test_what_is_already_stored_is_asked_and_answered_with_the_keys_of_the_ranges(nt, data):
    addon = connect_addon(nt, "2.1.0")
    for n, name in enumerate(("tick_last", "tick_bid", "minute"), start=1):
        addon.send("data_block", block_message(name, n))
        answer(addon, "data_block_ack", n)
    addon.send("data_stored_req", {"req": 9, "provider": "Tradovate", "contract": "ES 03-27"})
    stored = answer(addon, "data_stored")
    expect = []
    for name in ("tick_last", "tick_bid", "minute"):
        h = BY_NAME[name]["headers"]
        head = h["dataset"] if h["dataset"] != "tick" or h["side"] == "last" else "tick|" + h["side"]
        expect.append(f"{head}|{h['from']}|{h['to']}")
    assert stored == {"req": 9, "keys": expect}
    addon.send("data_stored_req", {"req": 10, "provider": "Tradovate", "contract": "../etc"})
    assert "error" in answer(addon, "data_stored", 2) and answer(addon, "data_stored", 2)["req"] == 10          # "could not ask": the AddOn assumes nothing


def test_rollovers_live_batches_and_notices_are_answered(nt, data):
    addon = connect_addon(nt, "2.1.0")
    body = {"req": 3, "proveedor": "Tradovate", "raiz": "ES", "regla": "NINJATRADER", "leido_utc": "2027-01-14T12:00:00Z", "version_cliente": "2.1.0",
            "contratos": [{"contrato": "ES 03-27", "mes_contrato": "2027-03", "fecha_cambio": "2027-03-12", "contrato_saliente": None}]}
    addon.send("data_rollovers", body)
    roll = answer(addon, "data_rollovers_ack")
    assert roll["req"] == 3 and roll["http"] == 200 and roll["body"]["nuevos"] == 1 and roll["body"]["vigentes"][0]["contrato"] == "ES 03-27"
    addon.send("data_live_hello", {"client_version": "2.1.0", "instruments": ["ES 03-27", "NQ 03-27"], "last_confirmed": {}})
    addon.send("data_batch", BY_NAME["live_minute"]["message"])
    addon.send("data_batch", BY_NAME["live_tick"]["message"])
    addon.send("data_event", {"type": "event", "stream": "events", "batch_id": 1, "kind": "CLOCK_NOT_SYNCED", "at": "2027-01-14T15:00:00Z", "detail": "3 s off",
                              "needs_decision": False, "warnings_24h": 1})
    assert wait_for(lambda: len(addon.got("data_batch_ack")) == 3, 5)
    acks = [m["body"] for m in addon.got("data_batch_ack")]
    assert BY_NAME["live_minute"]["expected"]["data_batch_ack"] in acks and BY_NAME["live_tick"]["expected"]["data_batch_ack"] in acks
    assert {"type": "ack", "stream": "events", "batch_id": 1, "status": "ok", "rows": 1} in acks
    assert not addon.got("data_live_hello")                                                    # Hokma does not answer the hello
    summary = data.summary()
    assert summary["live"] == {"assets": ["ES", "NQ"], "last_tick": "2027-01-14T15:00:00Z"} and summary["last_event"]["kind"] == "CLOCK_NOT_SYNCED"


def test_an_addon_that_sends_garbage_in_a_data_message_gets_no_crash_and_the_session_goes_on(nt, data):
    addon = connect_addon(nt, "2.1.0")
    addon.send("data_block", {"req": 1, "headers": "x", "gz": 5})
    assert answer(addon, "data_block_ack")["http"] == 400
    addon.send("data_batch", {"nothing": True})                                                 # cannot be identified: no ack
    addon.send("data_block", {"req": 2})
    assert answer(addon, "data_block_ack", 2)["req"] == 2
    assert addon.alive and nt.bridge.connected() and not addon.got("data_batch_ack")


class SlowStore(Nt8Store):
    """A store that takes its time on a block, like a big Tick download: the thread of the block sleeps and releases the interpreter."""

    delay = 1.5

    def ingest_block(self, headers, gz):
        time.sleep(self.delay)
        return super().ingest_block(headers, gz)


def test_a_big_block_never_holds_an_order_or_the_live_acks(nt, tmp_path):
    slow = SlowStore(tmp_path / "market", autoflush=False)
    nt.bridge._data_store = slow
    addon = connect_addon(nt, "2.1.0")
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt.bridge.cache.account_names()) == 1)
    addon.send("data_block", block_message("tick_last", 1))
    started = time.monotonic()
    placed = nt.bridge.command("place", {"account": "NinjaTrader 1 / Sim101", "instrument": "ES 03-27", "side": "buy", "type": "market", "qty": 1, "tif": "day", "client_tag": "t"})
    elapsed = time.monotonic() - started
    assert placed["t"] == "ack" and elapsed < 1.0                                                # the order was acknowledged while the block was being processed
    assert not addon.got("data_block_ack")                                                       # ... and the block was still not answered
    addon.send("data_batch", BY_NAME["live_minute"]["message"])
    assert answer(addon, "data_batch_ack")["status"] == "ok" and not addon.got("data_block_ack")   # the live lane is another worker: its ack does not wait for the block
    assert answer(addon, "data_block_ack")["http"] == 200
    slow.close()


def big_block_message(req: int, rows: int) -> dict:
    """A tick block as the AddOn builds it after BlockSplitter (bug 1306): the largest one that fits (about 500 KB of gzip), built from the headers of a vector."""
    import base64
    import gzip
    import hashlib
    import random

    base = BY_NAME["tick_last"]["headers"]
    rnd = random.Random(5)
    start = int(base["min_ts"])
    lines = [f"{start + i * 200_000_000};{20000 + rnd.randrange(200000)};{1 + rnd.randrange(900)};0;;;;;\n" for i in range(rows)]
    text = "".join(lines).encode("ascii")
    sha = hashlib.sha256(text).hexdigest()
    prices = [int(line.split(";")[1]) for line in lines]
    sizes = [int(line.split(";")[2]) for line in lines]
    headers = {**base, "row_count": str(rows), "content_sha256": sha, "sum_price_ticks": str(sum(prices)), "sum_size": str(sum(sizes)),
               "min_ts": str(start), "max_ts": str(start + (rows - 1) * 200_000_000)}
    headers["block_id"] = hashlib.sha256("|".join([headers["provider"], headers["contract"], "tick", headers["from"], headers["to"], sha]).encode()).hexdigest()
    gz = gzip.compress(text, 6)
    return {"req": req, "headers": headers, "gz": base64.b64encode(gz).decode("ascii"), "gz_len": len(gz)}


def test_the_largest_block_the_addon_sends_fits_in_one_message_and_the_session_survives(nt, data):
    """Bug 1306: a data_block of about 700 KB is under the 1 MiB of the wire; it is stored and the connection is not closed (no 1009)."""
    addon = connect_addon(nt, "2.1.0")
    message = big_block_message(21, 55_000)
    gz_len = message.pop("gz_len")
    assert 400_000 < gz_len <= 500_000                                                          # the cap of BlockSplitter.WireMaxCompressedBytes
    assert len(json.dumps(message)) <= 700 * 1024                                                # the cap of IngestOverHokma.MaxMessageChars
    addon.send("data_block", message)
    reply = answer(addon, "data_block_ack")
    assert reply["req"] == 21 and reply["http"] == 200 and reply["body"]["status"] == "STORED"
    addon.send("data_block", block_message("minute", 22))                                      # the same session goes on: it was not closed
    assert answer(addon, "data_block_ack", 2)["http"] == 200


def test_the_data_traffic_does_not_leave_account_names_or_the_token_in_the_log(nt, data, caplog):
    caplog.set_level(logging.DEBUG)
    addon = connect_addon(nt, "2.1.0")
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt.bridge.cache.account_names()) == 1)
    for n, name in enumerate(("tick_last", "minute", "daily"), start=1):
        addon.send("data_block", block_message(name, n))
        answer(addon, "data_block_ack", n)
    altered = block_message("minute", 8)
    altered["headers"] = {**altered["headers"], "sum_size": "1"}
    addon.send("data_block", altered)
    addon.send("data_batch", BY_NAME["live_tick"]["message"])
    answer(addon, "data_batch_ack")
    text = caplog.text
    assert NAME not in text and nt.token not in text and nt.token[4:] not in text
    assert all(NAME not in json.dumps(v) for v in (data.summary(), data.stored_keys("Tradovate", "ES 03-27")))


def test_stopping_the_bridge_writes_what_is_pending(nt, data):
    addon = connect_addon(nt, "2.1.0")
    addon.send("data_batch", BY_NAME["live_tick"]["message"])
    assert answer(addon, "data_batch_ack")["status"] == "ok"
    assert (data.base / FOLDER / nt8_store.JOURNAL_NAME).is_file()
    nt.loop.run(nt.bridge.stop())
    assert not (data.base / FOLDER / nt8_store.JOURNAL_NAME).exists() and any("tick.part-" in p for p in parquet_files(data))


# ---------------------------------------------------------------------------------------------------- GET /api/nt8/data


@pytest.fixture
def card(tmp_path):
    store = Nt8Store(tmp_path / "market", autoflush=False)
    nt8_bridge.set_bridge(nt8_bridge.Nt8Bridge(data=store))
    app = FastAPI()
    app.include_router(nt8_api.router)
    yield TestClient(app), store
    nt8_bridge.set_bridge(None)


def test_the_data_route_needs_the_session_token(card):
    client, _store = card
    assert client.get("/api/nt8/data").status_code == 401
    assert client.get("/api/nt8/data", headers={"X-Hokma-Token": "wrong"}).status_code == 401
    assert client.get("/api/nt8/data", params={"token": SESSION_TOKEN}).status_code == 200


def test_the_data_route_with_nothing_saved_says_so(card):
    client, store = card
    assert client.get("/api/nt8/data", headers=AUTH).json() == {"has_data": False, "dir": str(store.base), "total_bytes": 0, "contracts": [],
                                                                "live": {"assets": [], "last_tick": None}, "last_event": None}


def test_the_data_route_has_the_exact_shape_the_card_reads(card):
    client, store = card
    for name in ("tick_last", "minute", "daily"):
        assert store.ingest_block(BY_NAME[name]["headers"], BY_NAME[name]["gz_b64"]).http == 200
    store.set_live_assets(["ES 03-27", "NQ 03-27"])
    assert store.ingest_batch(BY_NAME["live_tick"]["message"])["status"] == "ok"
    store.record_event({"type": "event", "stream": "events", "batch_id": 1, "kind": "LIVE_STOPPED", "at": "2027-01-14T16:00:00Z", "detail": "no ticks", "needs_decision": True,
                        "warnings_24h": 2})
    body = client.get("/api/nt8/data", headers=AUTH).json()
    assert list(body) == ["has_data", "dir", "total_bytes", "contracts", "live", "last_event"]
    sizes = sum(p.stat().st_size for p in store.base.rglob("*.parquet"))
    assert body["has_data"] is True and body["dir"] == str(store.base) and body["total_bytes"] == sizes
    assert body["contracts"] == [{"contract": "ES_03-27", "root": "ES", "daily": {"from": "2027-01-13", "to": "2027-01-14"}, "minute": {"from": "2027-01-14", "to": "2027-01-14"},
                                  "tick": {"from": "2027-01-14", "to": "2027-01-15"}, "last_ts": "2027-01-14T23:00:00Z", "bytes": sizes}]
    assert list(body["contracts"][0]) == ["contract", "root", "daily", "minute", "tick", "last_ts", "bytes"]
    assert body["live"] == {"assets": ["ES", "NQ"], "last_tick": "2027-01-14T15:00:00Z"}
    assert body["last_event"] == {"kind": "LIVE_STOPPED", "detail": "no ticks", "at": "2027-01-14T16:00:00Z"}


def test_the_data_route_answers_503_with_the_code_of_the_card_when_the_folder_cannot_be_read(card, monkeypatch):
    client, store = card

    def broken():
        raise PermissionError("no")

    monkeypatch.setattr(store, "summary", broken)
    response = client.get("/api/nt8/data", headers=AUTH)
    assert response.status_code == 503 and response.json()["detail"]["code"] == "data_unavailable"
