"""Hokma 1.7.3 (tarea 3711): NinjaTrader accounts with their real names, balances for the chat and an honest count. Example names only (Sim101, FUND-A)."""
from __future__ import annotations

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from exec_support import ready  # noqa: F401  (fixture)
from nt8_support import NAME, TEAM, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import accounts_msg, connect_addon, new_team, nt, nt_rows, update  # noqa: F401  (fixtures and helpers of the bridge tests)

import json
import time

from hokma.broker import nt8_bridge, nt8_share, service
from hokma.broker.external import ConnectorError
from hokma.broker.ninjatrader import NinjaTraderBroker


def _broker_id(nt) -> int:
    with nt.db.read() as u:
        return [b for b in u.broker.list_brokers() if b.kind == "ninjatrader"][0].id


def test_the_chat_lists_the_real_name_of_each_account_and_its_balance(nt):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME, "FUND-A"))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 2)
    addon.send("account_update", update(NAME, net_liq=101_250.0, cash=100_000.0))
    addon.send("account_update", update("FUND-A", net_liq=48_000.0, cash=47_500.0))
    for name in (NAME, "FUND-A"):
        addon.send("positions", {"account": name, "items": []})
    assert wait_for(lambda: nt.bridge.cache.snapshot_complete())
    rows = {r["name"]: r for r in service.list_accounts(_broker_id(nt), db=nt.db)}
    assert sorted(rows) == ["FUND-A", NAME]                                    # the name of NinjaTrader, not "SiomTrading Futures ••••m101"
    assert (rows[NAME]["equity"], rows[NAME]["cash"]) == (101_250.0, 100_000.0)
    assert (rows["FUND-A"]["equity"], rows["FUND-A"]["cash"]) == (48_000.0, 47_500.0)


def test_an_account_saved_by_an_older_version_with_a_mask_name_gets_its_real_name_back(nt):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    local = nt_rows(nt.db)[0][0]
    with nt.db.write() as u:                                                   # what 1.7.2 left: the name made from the mask
        u.session.execute("UPDATE broker_accounts SET name = :n WHERE id = :i", {"n": "SiomTrading Futures ••••m101", "i": local})
    addon.send("accounts", accounts_msg(NAME, "FUND-A"))
    assert wait_for(lambda: sorted(r[1] for r in nt_rows(nt.db)) == ["FUND-A", NAME])
    assert [r[0] for r in nt_rows(nt.db) if r[1] == NAME] == [local]           # the same local account, renamed: its history stays


def test_two_pcs_with_the_same_account_name_both_show_it_and_stay_apart(nt):
    first = connect_addon(nt)
    first.send("accounts", accounts_msg(NAME))
    kid, token = new_team(nt, "Oficina")
    second = connect_addon(nt, token=token, mid="e" * 64)
    second.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 2)
    names = sorted(r[1] for r in nt_rows(nt.db))
    assert len(set(names)) == 2 and all(NAME in n for n in names)              # the name is real in both; the team tells them apart


def test_the_bridge_counts_what_the_addon_listed_and_what_it_kept(nt):
    addon = connect_addon(nt)
    listed = accounts_msg(NAME, "FUND-A") + [{"name": "  ", "status": "Connected"}, {"status": "Connected"}]      # two without a usable name
    addon.send("accounts", listed)
    assert wait_for(lambda: nt.bridge.cache.account_names() == [f"{TEAM} / {NAME}", f"{TEAM} / FUND-A"])
    status = nt.bridge.status()
    assert status["accounts"] == 2 and status["accounts_received"] == 4


def _other_process(monkeypatch, folder):
    """What the MCP server of the chat sees: its own bridge, with no AddOn, and the data folder where the server writes."""
    monkeypatch.setenv("HOKMA_DATA_DIR", str(folder))
    monkeypatch.setattr(nt8_bridge, "_shared", (0.0, None))
    nt8_bridge.set_bridge(nt8_bridge.Nt8Bridge())


def test_the_chat_process_has_no_addon_and_without_the_shared_state_every_balance_is_null(nt, tmp_path, monkeypatch):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    addon.send("account_update", update(NAME, net_liq=101_250.0))
    addon.send("positions", {"account": NAME, "items": []})
    assert wait_for(lambda: nt.bridge.cache.account_ready(f"{TEAM} / {NAME}"))
    _other_process(monkeypatch, tmp_path)                                      # the server never wrote anything here
    row = service.list_accounts(_broker_id(nt), db=nt.db)[0]
    assert row["equity"] is None and row["cash"] is None                       # the failure of 1.7.2: a process with no AddOn reads null


def test_the_chat_process_reads_the_balances_the_server_wrote_and_still_cannot_send_orders(nt, tmp_path, monkeypatch):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME, "FUND-A"))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 2)
    addon.send("account_update", update(NAME, net_liq=101_250.0, cash=100_000.0))
    addon.send("account_update", update("FUND-A", net_liq=48_000.0, cash=47_500.0))
    addon.send("positions", {"account": NAME, "items": [{"instrument": "NQ 12-26", "qty_signed": 1, "avg_price": 21000.0, "open_pl": 25.0}]})
    addon.send("positions", {"account": "FUND-A", "items": []})
    assert wait_for(lambda: nt.bridge.cache.snapshot_complete())
    nt.bridge.share_dir = tmp_path
    nt.loop.run(nt.bridge.publish(force=True))
    server = nt.bridge
    _other_process(monkeypatch, tmp_path)
    try:
        rows = {r["name"]: r for r in service.list_accounts(_broker_id(nt), db=nt.db)}
        assert (rows[NAME]["equity"], rows[NAME]["cash"]) == (101_250.0, 100_000.0)
        assert (rows["FUND-A"]["equity"], rows["FUND-A"]["cash"]) == (48_000.0, 47_500.0)
        local = [r["id"] for r in rows.values() if r["name"] == NAME][0]
        with nt.db.read() as u:
            broker = service._broker(u, _broker_id(nt))
            positions = broker.positions(local)
        assert [(p.symbol, p.qty) for p in positions] == [("NQ 12-26", 1.0)]
        with pytest.raises(ConnectorError) as refused:
            NinjaTraderBroker.bridge().command("place", {"account": NAME})
        assert getattr(refused.value, "word", None) == nt8_bridge.DISCONNECTED     # a read can come from the file; an order needs the live socket
    finally:
        nt8_bridge.set_bridge(server)


def test_a_state_file_that_is_old_or_broken_is_not_believed(nt, tmp_path, monkeypatch):
    now = time.time()
    good = {"at": now, "teams": [{"name": TEAM, "accounts": {NAME: {}}, "readings": {}, "positions": {}, "orders": {}, "executions": {}}]}
    nt8_share.write(tmp_path, good)
    assert nt8_share.read(tmp_path, now) is not None
    nt8_share.write(tmp_path, {**good, "at": now - nt8_share.MAX_AGE - 5})        # the server stopped writing: the AddOn is gone
    assert nt8_share.read(tmp_path, now) is None
    (tmp_path / nt8_share.FILE_NAME).write_text("{not json", encoding="utf-8")
    assert nt8_share.read(tmp_path, now) is None


def test_the_state_file_has_no_token_key_or_activation(nt, tmp_path):
    addon = connect_addon(nt)
    addon.send("accounts", accounts_msg(NAME))
    assert wait_for(lambda: len(nt_rows(nt.db)) == 1)
    nt.bridge.share_dir = tmp_path
    nt.loop.run(nt.bridge.publish(force=True))
    text = (tmp_path / nt8_share.FILE_NAME).read_text(encoding="utf-8")
    assert nt.token not in text and json.loads(text)["teams"][0]["name"] == TEAM
    for word in ("tk", "activation", "session", "token", "mid"):
        assert f'"{word}"' not in text
