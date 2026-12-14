"""Bug 1333 (1.8.16): the spool of the server answered requests one after the other, so a market read that was slow held back an order or a cancellation, and the memory of
ids (512, 60 s) was shared, so a burst of reads could push the id of an order out of it. Reads now run apart, with a time limit and a memory of their own."""
import json
import threading
import time

import pytest

from hokma.broker.ibkr import share

KEY = b"k" * 32


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(share, "_key", lambda: KEY)
    share._executed.clear()
    share._executed_reads.clear()


def _queue(folder, ident, method, args):
    body = json.dumps({"id": ident, "at": time.time(), "method": method, "args": args}, separators=(",", ":"))
    share._put(folder / share.COMMAND_FOLDER / f"{ident}.req", share._signed(body, KEY))


def _answer(folder, ident, wait=3.0):
    path = folder / share.COMMAND_FOLDER / f"{ident}.res"
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if path.exists():
            return share._opened(path.read_text(encoding="utf-8"), KEY)
        time.sleep(0.01)
    return None


def test_a_slow_market_read_does_not_hold_back_an_order(tmp_path):
    release = threading.Event()

    def run(method, args):
        if method == "market_quote":
            release.wait(10)                                       # a read that hangs
            return {"last": 1}
        return {"order_id": "7", "status": "WORKING"}

    _queue(tmp_path, "read-1", "market_quote", ["SPY", None])
    _queue(tmp_path, "zorder-1", "place_order", [1, {}])
    started = time.monotonic()
    assert share.serve_commands(tmp_path, run) == 2
    assert time.monotonic() - started < 1.0                        # the pass did not wait for the read
    assert _answer(tmp_path, "zorder-1", 1.0)["ok"] is True and _answer(tmp_path, "read-1", 0.2) is None
    release.set()
    assert _answer(tmp_path, "read-1")["ok"] is True


def test_a_read_that_takes_too_long_is_answered_as_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(share, "READ_TIMEOUT", 0.2)
    release = threading.Event()
    _queue(tmp_path, "read-slow", "market_candles", ["SPY", "5m", 10, None])
    share.serve_commands(tmp_path, lambda m, a: release.wait(5))
    answer = _answer(tmp_path, "read-slow")
    release.set()
    assert answer["ok"] is False and answer["code"] == "unavailable" and "too long" in answer["detail"]


def test_with_every_slot_taken_a_read_is_answered_busy_at_once_and_an_order_still_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(share, "READ_SLOTS", threading.BoundedSemaphore(1))
    release = threading.Event()
    _queue(tmp_path, "r1", "market_quote", ["A", None])
    share.serve_commands(tmp_path, lambda m, a: release.wait(5) or {"last": 1})
    _queue(tmp_path, "r2", "market_quote", ["B", None])
    _queue(tmp_path, "o1", "cancel_order", [1, "9"])
    share.serve_commands(tmp_path, lambda m, a: {"order_id": "9", "status": "CANCELED"})
    busy = _answer(tmp_path, "r2", 1.0)
    assert busy["ok"] is False and "busy" in busy["detail"] and _answer(tmp_path, "o1", 1.0)["ok"] is True
    release.set()


def test_a_burst_of_reads_never_pushes_the_id_of_an_order_out_of_the_memory(tmp_path):
    _queue(tmp_path, "order-once", "place_order", [1, {}])
    ran = []
    run = lambda m, a: ran.append(m) or {"order_id": "1", "status": "WORKING"}  # noqa: E731
    assert share.serve_commands(tmp_path, run) == 1
    for n in range(share.REPLAY_MAX + 50):                          # more reads than the memory holds
        assert share._first_time(f"read-{n}", time.time(), share._executed_reads, share._executed_reads_lock)
    assert "order-once" in share._executed and len(share._executed_reads) <= share.REPLAY_MAX
    _queue(tmp_path, "order-once", "place_order", [1, {}])           # the copy of the order is still refused
    assert share.serve_commands(tmp_path, run) == 0 and ran == ["place_order"]


def test_eight_reads_that_hang_do_not_leave_the_server_busy_for_ever(tmp_path, monkeypatch):
    monkeypatch.setattr(share, "READ_TIMEOUT", 0.2)
    monkeypatch.setattr(share, "READ_SLOTS", threading.BoundedSemaphore(8))
    release = threading.Event()
    hang = lambda m, a: release.wait(10)  # noqa: E731
    for n in range(8):
        _queue(tmp_path, f"hang-{n}", "market_quote", ["SPY", None])
    share.serve_commands(tmp_path, hang)
    for n in range(8):
        assert _answer(tmp_path, f"hang-{n}")["detail"] == "the market read took too long"        # every one timed out and gave its slot back
    _queue(tmp_path, "after", "market_quote", ["SPY", None])
    share.serve_commands(tmp_path, lambda m, a: {"last": 1})
    assert _answer(tmp_path, "after")["ok"] is True                                                # not "busy": the hung threads no longer hold the slots
    release.set()
