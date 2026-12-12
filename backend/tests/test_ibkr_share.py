"""Task 3732, Hokma 1.8.4: IBKR in the chat. The broker row and the account of IBKR exist as soon as the session reaches Gateway (not only after `add`), and the MCP
server of the chat, which is another process with no Gateway of its own, reads the account, positions, day P&L and orders from the file the server writes.
Against the fake IB Gateway. Synthetic data only: accounts DU0000001 and DU0000002, user synthuser."""
from __future__ import annotations

import json

import pytest
from broker import harnesses_connectors as hc
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db, make_desk  # noqa: F401  (fixtures)
from ibkr_fake_gateway import ACCOUNT1, USER
from live_support import wait_until
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)

from hokma.broker import desk_accounts
from hokma.broker.ibkr import session as sessions
from hokma.broker.ibkr import share
from hokma.core.config import hokma_data_dir
from hokma.kit import hokma_tools
from hokma.kit.hokma_tools import Caller

AGENT = Caller({"HOKMA_AGENT": "hokma"})


def ibkr_accounts(db) -> list:
    with db.read() as u:
        return [a for r in u.broker.list_brokers() if r.kind == "ibkr" for a in u.broker.list_accounts(r.id)]


@pytest.fixture
def server(desks_db, connections):
    """The server side: IBKR switched on and its login saved, with Gateway up. Nobody calls `add`: the card test or the switch is all that happened."""
    rig = hc.ibkr_install()
    connections.settings.set_enabled("ibkr", True)
    connections.put_ibkr_login(USER, ACCOUNT1)
    yield desks_db, connections, rig
    rig.close()


def test_the_broker_row_and_the_account_exist_when_gateway_comes_up_with_no_add(server):
    db, _, rig = server
    assert wait_until(lambda: len(ibkr_accounts(db)) == 1), "the broker row of IBKR was not made when the session came up"
    (account,) = ibkr_accounts(db)
    assert account.status == "active"
    with db.read() as u:
        assert next(r for r in u.broker.list_brokers() if r.kind == "ibkr").config.get("orders_enabled") is True       # 1.8.9: on when the broker is connected
        assert u.broker.external_of(account.id).mask == "\u2022\u2022\u2022\u20220001"


def test_a_session_that_is_off_makes_no_rows(desks_db, connections):
    rig = hc.ibkr_install()
    try:
        connections.put_ibkr_login(USER, ACCOUNT1)                       # saved but the switch is off: nothing is opened
        assert not wait_until(lambda: ibkr_accounts(desks_db), timeout=1.0)
    finally:
        rig.close()


def test_the_file_the_chat_reads_carries_no_account_number_and_stops_being_believed(server):
    db, _, rig = server
    folder = hokma_data_dir()
    assert wait_until(lambda: (data := share.read(folder)) is not None and data["accounts"] and data["accounts"][0].get("pnl") is not None and data["accounts"][0]["positions"])
    text = (folder / share.FILE_NAME).read_text(encoding="utf-8")
    assert ACCOUNT1 not in text and USER not in text and "DU0000002" not in text
    assert json.loads(text)["accounts"][0]["fingerprint"]
    stale = json.loads(text) | {"at": 1.0}
    share.write(folder, stale)
    assert share.read(folder) is None                                  # the server stopped writing: nothing in the file is believed


def test_the_chat_process_sees_the_broker_the_balance_the_positions_and_the_day_pnl(server):
    db, _, rig = server
    assert wait_until(lambda: len(ibkr_accounts(db)) == 1)
    (account,) = ibkr_accounts(db)
    desk = make_desk(db)
    desk_accounts.add_account(desk["id"], account.id, db=db)
    folder = hokma_data_dir()
    assert wait_until(lambda: (data := share.read(folder)) is not None and data["accounts"] and data["accounts"][0].get("pnl") is not None and data["accounts"][0]["positions"] and data["accounts"][0]["pnl_single"])
    chat = share.SharedSession(candidates=lambda: [ACCOUNT1])           # what trash_mcp installs in its own process
    sessions.set_session(chat)
    try:
        text, is_error = hokma_tools.call("broker_list", {}, AGENT)
        assert not is_error, text
        ibkr = next(b for b in json.loads(text) if b["kind"] == "ibkr" or "IBKR" in b["name"] or "Interactive" in b["name"])
        (row,) = ibkr["accounts"]
        assert row["equity"] == 100000.5 and row["cash"] is not None and row["mask"].endswith("0001")
        text, is_error = hokma_tools.call("position_list", {"desk_id": desk["id"]}, AGENT)
        assert not is_error, text
        got = json.loads(text)
        (position,) = got["positions"]
        assert position["symbol"] == "SPY" and position["quantity"] == 10 and position["day_pnl"] == 50.5 and got["total"]["day_pnl"] == 50.5
        text, is_error = hokma_tools.call("order_log", {"desk_id": desk["id"]}, AGENT)
        assert not is_error and json.loads(text)["orders"] == []
        text, is_error = hokma_tools.call("order_list", {"desk_id": desk["id"]}, AGENT)
        assert not is_error and isinstance(json.loads(text)["orders"], list)
        for out in (text,):
            assert ACCOUNT1 not in out and USER not in out
    finally:
        sessions.set_session(rig.session)


def test_without_the_file_the_chat_reads_ibkr_as_not_connected_and_an_order_is_refused(server):
    db, _, rig = server
    assert wait_until(lambda: len(ibkr_accounts(db)) == 1)
    chat = share.SharedSession(folder=hokma_data_dir() / "nowhere", candidates=lambda: [ACCOUNT1])
    sessions.set_session(chat)
    try:
        assert not chat.is_live and chat.managed_accounts() == []
        with pytest.raises(sessions.Unavailable):
            chat.run_blocking(_nothing())
    finally:
        sessions.set_session(rig.session)


async def _nothing():
    return None


class _Stub(sessions.IbkrSession):
    """A live session whose Gateway sends the account number as a value and inside the text of an order (what IBKR does with AccountCode)."""

    def __init__(self) -> None:
        super().__init__()
        from hokma.broker.ibkr import records as rec

        self.rec = rec
        spec = rec.ContractSpec("equity", "SPY", con_id=756733)
        self._values = [rec.AccountValueRecord(ACCOUNT1, "AccountCode", ACCOUNT1, ""), rec.AccountValueRecord(ACCOUNT1, "NetLiquidation", "100.5", "USD"),
                        rec.AccountValueRecord(ACCOUNT1, "Note", ACCOUNT1, "USD")]
        self._order = rec.OrderRecord(7, 1, None, ACCOUNT1, spec, "BUY", None, "LMT", None, None, "DAY", "Submitted", None, None, None, None,
                                      f"ref {ACCOUNT1}", f"held for {ACCOUNT1}")

    @property
    def is_live(self) -> bool:
        return True

    def managed_accounts(self) -> list[str]:
        return [ACCOUNT1]

    def watching_account(self) -> str | None:
        return ACCOUNT1

    def account_values(self, account: str):
        return self._values

    def positions(self, account: str):
        return []

    def pnl(self, account: str, max_age=None):
        return None

    def orders(self):
        return [self._order]


def test_the_account_number_never_reaches_the_file_not_as_account_code_nor_inside_an_order_text(desks_db, connections):
    from hokma.broker import external

    connections.put_ibkr_login(USER, ACCOUNT1)
    key = external.load_key("ibkr.fingerprint_key", create=True)
    text = json.dumps(share.dump(_Stub(), 1.0, key))
    assert ACCOUNT1 not in text and USER not in text
    assert "NetLiquidation" in text and "AccountCode" not in text and "ref" in text


def test_a_writer_that_sees_the_session_down_ends_and_a_new_live_status_starts_another(tmp_path):
    class Flip(_Stub):
        up = True

        @property
        def is_live(self) -> bool:
            return self.up

    session = Flip()
    assert share.start_writer(session, tmp_path, every=0.05) is True
    assert share.start_writer(session, tmp_path, every=0.05) is False               # one writer per session
    session.up = False
    assert wait_until(lambda: id(session) not in share._writing)
    assert json.loads((tmp_path / share.FILE_NAME).read_text(encoding="utf-8"))["live"] is False
    session.up = True
    assert share.start_writer(session, tmp_path, every=0.05) is True
    session.up = False
    assert wait_until(lambda: id(session) not in share._writing)
