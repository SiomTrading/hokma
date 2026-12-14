"""Hokma 1.7.2: one Telegram notice per NinjaTrader disconnection (tarea 3711). The accounts still fail closed on the board, but only the fall of the
AddOn from Hokma is told: after 30 seconds, once, with no notice of the return, nothing for missing or old data while the AddOn is connected."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hokma.broker import pnl
from hokma.broker.pnl import NT8_GRACE, BrokerPnl, PnlBoard, PnlReader
from hokma.i18n import t, use_language

ACCOUNTS = 182


class Rig:
    """A reader of NinjaTrader with a clock, a connection and a source of readings that the test moves by hand."""

    def __init__(self, monkeypatch, count: int = ACCOUNTS, *, connected: bool = True) -> None:
        self.ids = list(range(1, count + 1))
        self.connected = connected
        self.listed = set(self.ids)                                        # the accounts the AddOn lists now
        self.now = 1000.0
        self.notes: list[str] = []
        self.board = PnlBoard()
        db = SimpleNamespace()
        monkeypatch.setattr(pnl, "_board", self.board)
        monkeypatch.setattr(pnl, "ninjatrader_accounts_of", lambda _db: list(self.ids))
        monkeypatch.setattr(pnl, "_evaluate", lambda account_id: None)
        self.reader = PnlReader(db, self.board, clock=lambda: self.now, notify=self.notes.append, ninjatrader=self.source, nt8_connected=lambda: self.connected)
        monkeypatch.setattr(pnl, "_reader", self.reader)
        self.db = db

    def source(self, _db, declared=None):
        if not self.connected:
            return {}
        return {i: BrokerPnl(i, 990.0, 1000.0, -10.0, (), pnl.iso_now(), "ninjatrader") for i in self.ids if i in self.listed}

    def tick(self, seconds: float = 5.0, times: int = 1) -> None:
        """The reader of the app: every 5 seconds, the check of the notice and the read."""
        for _ in range(times):
            self.now += seconds
            self.reader._nt8_check()
            self.reader.read_kind("ninjatrader")

    def fall(self) -> None:
        """The AddOn went away with no close frame (or silent): the bridge says so with notify."""
        self.connected = False
        pnl.lose_kind("ninjatrader", self.db, notify=True)

    def close_cleanly(self) -> None:
        """Desconectar, NinjaTrader closing or a revoked token: a deliberate close."""
        self.connected = False
        pnl.lose_kind("ninjatrader", self.db, notify=False)

    def back(self) -> None:
        self.connected = True


@pytest.fixture
def rig(monkeypatch):
    with use_language("es"):
        yield Rig(monkeypatch)


def test_182_accounts_fall_and_come_back_is_exactly_one_notice(rig):
    rig.tick(times=3)
    assert rig.notes == []                                                  # the start with the AddOn connected tells nothing
    rig.fall()
    rig.tick(times=int(NT8_GRACE / 5) + 3)
    assert len(rig.notes) == 1
    assert rig.notes[0].startswith(t("pnl.nt8.lost", since="").rstrip(".")) and "UTC" not in rig.notes[0] and "\u2014" not in rig.notes[0]
    rig.tick(times=200)                                                     # hours disconnected: no second message
    assert len(rig.notes) == 1
    rig.back()
    rig.tick(times=5)
    assert len(rig.notes) == 1                                              # and no notice of the return
    assert all(rig.board.view(i)["state"] == "ok" for i in rig.ids)


def test_the_next_message_comes_only_if_it_reconnects_and_falls_again(rig):
    rig.tick()
    rig.fall()
    rig.tick(times=8)
    rig.back()
    rig.tick(times=3)
    rig.fall()
    rig.tick(times=8)
    assert len(rig.notes) == 2


def test_a_blink_shorter_than_30_seconds_tells_nothing(rig):
    rig.tick()
    rig.fall()
    rig.tick(times=4)                                                       # 20 seconds
    rig.back()
    rig.tick(times=10)
    assert rig.notes == []


def test_the_brakes_close_at_once_without_a_notice_per_account(rig):
    rig.tick()
    assert all(pnl.latest_pnl(i) is not None for i in rig.ids)
    rig.fall()
    assert all(pnl.latest_pnl(i) is None for i in rig.ids)                  # fail closed from the first second
    assert all(rig.board.view(i)["state"] == "no_data" for i in rig.ids)
    assert rig.notes == []                                                  # inside the grace nothing is said, and never one per account


def test_old_or_missing_data_with_the_addon_connected_tells_nothing(rig):
    rig.tick()
    rig.listed = set()                                                      # connected, but no account gives a fresh reading
    rig.tick(times=100)
    assert rig.notes == [] and all(pnl.latest_pnl(i) is None for i in rig.ids)


def test_an_account_that_leaves_the_list_tells_nothing(rig):
    rig.tick()
    rig.listed.discard(rig.ids[0])
    rig.tick(times=50)
    assert rig.notes == [] and pnl.latest_pnl(rig.ids[0]) is None and pnl.latest_pnl(rig.ids[1]) is not None


def test_an_archived_account_that_does_not_come_back_tells_nothing(rig):
    rig.tick()
    rig.fall()
    archived = rig.ids.pop()                                                # archived while NinjaTrader is down
    rig.tick(times=8)
    rig.back()
    rig.tick(times=20)
    assert len(rig.notes) == 1 and archived not in rig.ids                  # only the disconnection, nothing for the archived account


def test_a_deliberate_close_is_zero_notices_even_after_hours(rig):
    rig.tick()
    rig.close_cleanly()
    assert all(pnl.latest_pnl(i) is None for i in rig.ids)                  # the brakes close all the same
    rig.tick(times=100)
    assert rig.notes == []
    rig.back()
    rig.tick(times=3)
    rig.fall()                                                              # a later abrupt fall does tell, once
    rig.tick(times=8)
    assert len(rig.notes) == 1


def test_the_start_with_the_addon_connected_or_never_connected_has_no_notice(monkeypatch):
    with use_language("es"):
        on = Rig(monkeypatch, 5)
        on.tick(times=10)
        assert on.notes == []
        off = Rig(monkeypatch, 5, connected=False)
        off.tick(times=20)                                                  # no AddOn since the start: nothing fell
        assert off.notes == []
        off.back()
        off.tick(times=3)
        assert off.notes == []                                              # and the first connection is no "back"


def test_the_board_does_not_invent_a_loss_for_an_account_that_never_had_data():
    board = PnlBoard()
    assert board.lose(1, pnl.iso_now()) is False
    assert board.good(BrokerPnl(1, 990.0, 1000.0, -10.0, (), pnl.iso_now(), "ninjatrader")) is False       # nothing "came back"
    assert board.lose(1, pnl.iso_now()) is True and board.good(BrokerPnl(1, 990.0, 1000.0, -10.0, (), pnl.iso_now(), "ninjatrader")) is True


def test_the_hour_of_the_notice_is_the_local_hour_of_the_pc(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "America/Bogota")                              # UTC-5, no daylight saving
    time.tzset()
    try:
        assert pnl._local_hms("2026-12-09T15:32:15Z") == "10:32:15"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_catalog_has_the_notice_in_both_languages_and_no_notice_of_return():
    with use_language("en"):
        assert t("pnl.nt8.lost", since="10:32:15") == "NinjaTrader disconnected from Hokma at 10:32:15."
    with use_language("es"):
        shown = t("pnl.nt8.lost", since="10:32:15")
        assert "10:32:15" in shown and shown != "NinjaTrader disconnected from Hokma at 10:32:15." and shown.startswith("NinjaTrader")
    import json
    from pathlib import Path

    for lang in ("es", "en"):
        catalog = json.loads((Path(pnl.__file__).parents[1] / "catalog" / f"{lang}.json").read_text(encoding="utf-8"))
        assert "pnl.nt8.back" not in catalog
