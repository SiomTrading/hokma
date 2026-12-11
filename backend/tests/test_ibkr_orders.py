"""The IBKR connector sends, changes and cancels orders through the one session of Hokma (SPEC-042, P6 and P7), against a fake IB Gateway that speaks the real
protocol: what reaches the Gateway, what the connector answers with stable codes, and that nothing is ever queued for later. Synthetic data only: accounts
DU0000001 and DU0000002, user synthuser, made-up prices. Nothing touches the network."""
from __future__ import annotations

import json
import time
import logging
from contextlib import contextmanager
from decimal import Decimal

import pytest
from broker import harnesses_connectors as hc
from broker_orders_support import connections, desks_db, env, db, keys  # noqa: F401  (fixtures)
from ibkr_fake_gateway import ACCOUNT1, ACCOUNT2, USER, IbkrFakeGateway
from live_support import wait_until

from hokma.backoffice import sync
from hokma.broker import ibkr as ibkr_module
from hokma.broker.contract import NotSupported
from hokma.broker.external import ConnectorError
from hokma.broker.ibkr import IbkrBroker

ACCEPTED = ("Submitted", "PreSubmitted")


class Rig:
    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)

    def sent(self) -> list:
        return self.fake.requests("PlaceOrderRequest")

    def fp(self, n: int) -> str:
        return ("%02x" % n) * 32

    def place(self, n: int = 1, **more) -> dict:
        return self.broker.place_order(self.id, hc.neutral("EQ:SPY", limit="490", fingerprint=self.fp(n), **more))

    def alive(self, oid) -> bool:
        return wait_until(lambda: (self.fake.order_state(int(oid)) or {}).get("status") in ACCEPTED)


@contextmanager
def opened(desks_db, fake: IbkrFakeGateway | None = None):
    """The fake Gateway, the session on it and a connector over the account it listed; everything is closed on the way out."""
    rig = hc.ibkr_install(fake)
    try:
        account_ids = ibkr_module.sync_accounts(db=desks_db)
        with desks_db.read() as u:
            broker = IbkrBroker(u.broker, hc._row(u, "ibkr"))
            yield Rig(broker=broker, id=account_ids[0], ids=account_ids, rig=rig, fake=rig.fake, session=rig.session, db=desks_db)
    finally:
        rig.close()


@pytest.fixture
def ibkr(desks_db, connections):
    with opened(desks_db) as held:
        yield held


def future_order(**leg) -> dict:
    order = hc.neutral("FUT:NQ:2026-12", asset_type="future", limit="21000", kind="limit", fingerprint="f1" * 32)
    order["legs"][0].update({"multiplier": "20", "tick_size": "0.25", **leg})
    return order


# ---------------------------------------------------------------------------------------------------------- the four types


@pytest.mark.parametrize("kind, limit, stop, tif, wire", [
    ("market", None, None, "day", "MKT"), ("limit", "490.5", None, "gtc", "LMT"), ("stop", None, "480", "day", "STP"),
    ("stop_limit", "479.5", "480", "gtc", "STP LMT")])
def test_each_type_arrives_with_its_type_prices_time_in_force_and_account(ibkr, kind, limit, stop, tif, wire):
    answer = ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", kind=kind, limit=limit, stop=stop, tif=tif, qty="3", side="sell", effect="close",
                                                         fingerprint="c" * 64))
    assert answer["order_id"].isdigit() and answer["status"] in ("WORKING", "FILLED")
    (got,) = ibkr.sent()
    order = got.order
    assert (order.orderType, order.tif, order.account, order.action, order.totalQuantity) == (wire, tif.upper(), ACCOUNT1, "SELL", "3")
    assert order.outsideRth is False and order.transmit is True and order.parentId == 0 and order.ocaGroup == ""
    if limit is not None:
        assert order.lmtPrice == float(limit)
    if stop is not None:
        assert order.auxPrice == float(stop)
    assert order.orderRef == "hk-" + "c" * 41 and got.contract.conId == 756733 and got.contract.symbol == "SPY"


def test_no_order_of_the_connector_carries_an_algorithm_a_condition_or_an_adjustment(ibkr):
    ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", limit="500", stop_loss="490", take_profit="520", fingerprint="d" * 64))
    ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", kind="stop_limit", limit="479", stop="480", fingerprint="e" * 64))
    assert len(ibkr.sent()) == 4
    for got in ibkr.sent():
        order = got.order
        assert order.algoStrategy == "" and not order.algoParams and not order.conditions and order.adjustedOrderType == ""
        assert not order.conditionsCancelOrder and not order.smartComboRoutingParams and not order.HasField("triggerPrice")


# ----------------------------------------------------------------------------------------------------------- bracket and OCO


def test_a_bracket_is_one_delivery_the_entry_held_and_only_the_last_exit_transmits(ibkr):
    answer = ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", limit="500", stop_loss="490", take_profit="520", tif="day", fingerprint="a" * 64))
    parent, stop, target = ibkr.sent()
    assert answer["order_id"] == str(parent.orderId) and answer["status"] == "WORKING"
    assert (parent.order.transmit, stop.order.transmit, target.order.transmit) == (False, False, True)
    assert parent.order.parentId == 0 and stop.order.parentId == parent.orderId == target.order.parentId
    assert (parent.order.action, parent.order.orderType, parent.order.lmtPrice, parent.order.tif) == ("BUY", "LMT", 500.0, "DAY")
    assert (stop.order.action, stop.order.orderType, stop.order.auxPrice) == ("SELL", "STP", 490.0)
    assert (target.order.action, target.order.orderType, target.order.lmtPrice) == ("SELL", "LMT", 520.0)
    assert stop.order.tif == target.order.tif == "GTC"                  # the exits outlive the day of the entry: the position is never left without its stop
    assert parent.order.ocaGroup == "" and stop.order.ocaGroup == target.order.ocaGroup != ""      # the two exits are an OCO: one cancels the other
    assert stop.order.ocaType == target.order.ocaType == 1
    assert wait_until(lambda: all(ibkr.fake.order_state(i)["status"] == "Submitted" for i in (parent.orderId, stop.orderId, target.orderId)))
    assert ibkr.broker.cancel_order(ibkr.id, answer["order_id"])["status"] == "CANCELED"          # cancelling the entry cancels the exits, in IBKR
    assert wait_until(lambda: all(ibkr.fake.order_state(i)["status"] == "Cancelled" for i in (parent.orderId, stop.orderId, target.orderId)))


def test_a_bracket_with_one_exit_has_no_group_and_the_exit_transmits(ibkr):
    ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", kind="market", limit=None, stop_loss="490", fingerprint="1" * 64))
    ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", side="sell", effect="open", kind="market", limit=None, take_profit="480", fingerprint="2" * 64))
    parent, stop, parent2, target = ibkr.sent()
    assert (parent.order.transmit, stop.order.transmit, stop.order.parentId, stop.order.ocaGroup) == (False, True, parent.orderId, "")
    assert (parent2.order.action, target.order.action, target.order.transmit, target.order.lmtPrice) == ("SELL", "BUY", True, 480.0)


def test_the_orders_of_a_bracket_keep_the_references_of_their_entry(ibkr):
    ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", limit="500", stop_loss="490", take_profit="520", fingerprint="a" * 64))
    refs = [got.order.orderRef for got in ibkr.sent()]
    assert refs == ["hk-" + "a" * 41, "hk-" + "a" * 41 + ":sl", "hk-" + "a" * 41 + ":tp"]


# --------------------------------------------------------------------------------------------------------------- idempotency


def test_a_second_order_with_the_same_fingerprint_the_same_day_is_refused_before_it_leaves(ibkr):
    first = ibkr.place(1)
    assert first["order_id"] is not None
    assert ibkr.place(1) == {"order_id": None, "status": "REJECTED", "reason": "ibkr_duplicate_order"}
    assert len(ibkr.sent()) == 1
    assert ibkr.place(2)["order_id"] is not None and len(ibkr.sent()) == 2          # another fingerprint is another order
    assert ibkr.broker.cancel_order(ibkr.id, first["order_id"])["status"] == "CANCELED"
    assert ibkr.place(1)["reason"] == "ibkr_duplicate_order" and len(ibkr.sent()) == 2          # cancelled or not, it was sent today


def test_an_order_that_gateway_refused_may_be_sent_again(ibkr):
    ibkr.fake.refuse_orders["SPY"] = 163
    assert ibkr.place(7)["reason"] == "ibkr_precaution"
    del ibkr.fake.refuse_orders["SPY"]
    assert ibkr.place(7)["order_id"] is not None


# ------------------------------------------------------------------------------------------------------------- the refusals


@pytest.mark.parametrize("code", [109, 163, 399, 404])
def test_an_order_held_or_refused_by_the_precautions_of_gateway_is_ibkr_precaution(ibkr, code):
    ibkr.fake.refuse_orders["SPY"] = code
    assert ibkr.place(code) == {"order_id": None, "status": "REJECTED", "reason": "ibkr_precaution"}
    assert [o for o in ibkr.fake.orders.values() if o["status"] in ACCEPTED] == []


def test_the_other_refusals_carry_their_code_and_never_the_text_of_ibkr(ibkr):
    ibkr.fake.refuse_orders["SPY"] = 201
    assert ibkr.place(1) == {"order_id": None, "status": "REJECTED", "reason": "ibkr_201"}
    ibkr.fake.refuse_orders["SPY"] = 321
    assert ibkr.place(2)["reason"] == "ibkr_read_only"
    assert "synthetic refusal" not in json.dumps(ibkr.place(3))


def test_a_refused_bracket_leaves_nothing_working(ibkr):
    ibkr.fake.refuse_orders["SPY"] = 201
    answer = ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", limit="500", stop_loss="490", take_profit="520", fingerprint="9" * 64))
    assert answer["status"] == "REJECTED" and answer["reason"] == "ibkr_201"
    assert not [o for o in ibkr.fake.orders.values() if o["status"] in ACCEPTED]


def test_reduce_only_with_nothing_to_reduce_is_refused_and_a_long_position_is_never_grown(ibkr):
    answer = ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:MSFT", side="sell", effect="close", reduce_only=True, fingerprint="3" * 64))
    assert answer["reason"] in ("reduce_only_nothing", "no_instrument") and ibkr.sent() == []
    grown = ibkr.broker.place_order(ibkr.id, hc.neutral("EQ:SPY", side="buy", effect="close", reduce_only=True, fingerprint="4" * 64))
    assert grown["reason"] == "reduce_only_nothing" and ibkr.sent() == []                    # buying to reduce a long is nothing to reduce


# ------------------------------------------------------------------------------------------------------- the session is down


def test_with_the_session_down_every_order_call_is_unavailable_at_once_and_nothing_goes_out_when_it_returns(ibkr):
    oid = ibkr.place(1)["order_id"]
    ibkr.fake.stop()
    assert wait_until(lambda: not ibkr.session.is_live)
    import time

    started = time.monotonic()
    for call in (lambda: ibkr.place(2), lambda: ibkr.broker.cancel_order(ibkr.id, oid), lambda: ibkr.broker.replace_order(ibkr.id, oid, hc.neutral("EQ:SPY")),
                 lambda: ibkr.broker.preview_order(ibkr.id, hc.neutral("EQ:SPY"))):
        with pytest.raises(ConnectorError) as error:
            call()
        assert error.value.code == "unavailable"
    assert time.monotonic() - started < 1.0
    ibkr.fake.restart()
    assert wait_until(lambda: ibkr.session.is_live)
    assert len(ibkr.sent()) == 1 and ibkr.fake.requests("CancelOrderRequest") == []


def test_gateway_signed_in_to_another_account_takes_no_order_and_says_so(desks_db, connections):
    from hokma.broker.ibkr import session as sessions

    with opened(desks_db) as held:
        held.session.set_account_check(lambda accounts: False)
        held.fake.drop_clients()
        assert wait_until(lambda: held.session.status.code == sessions.WRONG_ACCOUNT)
        assert held.broker.status() == {"status": "wrong_account"}
        with pytest.raises(ConnectorError) as error:
            held.place(1)
        assert error.value.code == "unavailable" and held.sent() == []


# --------------------------------------------------------------------------------------------------- change and cancel


def test_a_change_moves_the_order_in_place_and_a_working_order_is_cancelled(ibkr):
    oid = ibkr.place(1)["order_id"]
    assert ibkr.alive(oid)
    changed = ibkr.broker.replace_order(ibkr.id, oid, hc.neutral("EQ:SPY", qty="4", limit="489.25", tif="day"))
    assert changed["order_id"] == oid and changed["status"] == "WORKING"
    order = ibkr.fake.order_state(int(oid))["order"]
    assert (order.lmtPrice, order.totalQuantity, order.tif) == (489.25, "4", "DAY") and len(ibkr.sent()) == 2 and ibkr.sent()[1].orderId == int(oid)
    assert ibkr.broker.cancel_order(ibkr.id, oid) == {"order_id": oid, "status": "CANCELED"}
    assert ibkr.fake.order_state(int(oid))["status"] == "Cancelled"


def test_a_change_never_changes_the_instrument_the_side_or_the_type_and_takes_no_exits(ibkr):
    oid = ibkr.place(1)["order_id"]
    for order in (hc.neutral("EQ:SPY", side="sell", effect="close"), hc.neutral("EQ:SPY", kind="stop", stop="480", limit=None),
                  hc.neutral("OPT:SPY:2026-12-18:C:500", asset_type="option"), hc.neutral("EQ:SPY", stop_loss="480")):
        assert ibkr.broker.replace_order(ibkr.id, oid, order)["status"] == "REJECTED"
    assert len(ibkr.sent()) == 1


def test_cancel_and_change_of_an_order_that_does_not_work_any_more_say_so(ibkr):
    oid = ibkr.place(1)["order_id"]
    assert ibkr.alive(oid)
    ibkr.fake.fill_order(int(oid), 1, 489.9)
    assert wait_until(lambda: ibkr.fake.order_state(int(oid))["status"] == "Filled" and ibkr.session.order(int(oid)).status == "Filled")
    with pytest.raises(NotSupported, match="the order is not working"):
        ibkr.broker.cancel_order(ibkr.id, oid)
    with pytest.raises(NotSupported, match="the order is not working"):
        ibkr.broker.replace_order(ibkr.id, oid, hc.neutral("EQ:SPY", limit="489"))
    for unknown in ("5", "123456"):
        with pytest.raises(NotSupported, match="the order is not working"):
            ibkr.broker.cancel_order(ibkr.id, unknown)


def test_the_orders_say_what_ibkr_says_partly_filled_then_filled_and_the_executions_are_listed_once(ibkr):
    oid = ibkr.place(1, qty="2")["order_id"]
    assert ibkr.alive(oid)
    ibkr.fake.fill_order(int(oid), 1, 489.9, commission=1.25)
    assert wait_until(lambda: ibkr.broker.get_order(ibkr.id, oid).status == "PARTIALLY_FILLED")
    partial = ibkr.broker.get_order(ibkr.id, oid)
    assert (partial.filled_qty, partial.remaining_qty, partial.cancelable) == (1.0, 1.0, True)
    ibkr.fake.fill_order(int(oid), 1, 490.0, commission=1.0)
    assert wait_until(lambda: ibkr.broker.get_order(ibkr.id, oid).status == "FILLED"
                      and [e["commission"] for e in ibkr.broker.get_order(ibkr.id, oid).data["executions"]] == ["1.25", "1.0"])   # the reports arrive after the status
    done = ibkr.broker.get_order(ibkr.id, oid)
    assert done.cancelable is False and [(e["qty"], e["price"], e["commission"], e["side"]) for e in done.data["executions"]] == \
        [("1", "489.9", "1.25", "buy"), ("1", "490.0", "1.0", "buy")]
    ibkr.fake.drop_clients()                                            # the day's executions come again after a reconnection: still two, not four
    assert wait_until(lambda: ibkr.session.is_live and ibkr.fake.connections >= 2)
    assert wait_until(lambda: len(ibkr.broker.get_order(ibkr.id, oid).data["executions"]) == 2)
    assert len(ibkr.broker.get_order(ibkr.id, oid).data["executions"]) == 2


def test_the_executions_reach_the_book_once_with_source_ibkr_and_the_commission_once(ibkr):
    from hokma.backoffice import book

    oid = ibkr.place(1, qty="2")["order_id"]
    assert ibkr.alive(oid)
    with ibkr.db.write() as u:
        u.broker.record_order(broker_kind="ibkr", action="place", account_id=ibkr.id, request={"order": 1}, rule_result="auto", approved_by="owner",
                              broker_order_id=oid)
    ibkr.fake.fill_order(int(oid), 2, 489.5, commission=1.5)
    assert wait_until(lambda: ibkr.broker.get_order(ibkr.id, oid).status == "FILLED" and ibkr.broker.get_order(ibkr.id, oid).data["executions"][0]["commission"] == "1.5")
    first = sync.sync(ibkr.id, broker=ibkr.broker, db=ibkr.db)
    assert first.booked == 1 and first.unresolved == []
    ibkr.fake.drop_clients()
    assert wait_until(lambda: ibkr.session.is_live and ibkr.fake.connections >= 2)
    again = sync.sync(ibkr.id, broker=ibkr.broker, db=ibkr.db)
    assert again.booked == 0
    with ibkr.db.read() as u:
        rows = book.entries_in(u.session, ibkr.id, since_reset=False)
    assert sorted((e.kind, e.source, e.amount) for e in rows) == [("commission", "ibkr", Decimal("-1.5")), ("fill", "ibkr", Decimal("-979"))]
    assert {e.contract_id for e in rows} == {"EQ:SPY"} and ACCOUNT1 not in json.dumps([e.source_ref for e in rows])


# ------------------------------------------------------------------------------------------------ what the exec door hands over


def test_the_door_hands_the_stop_and_the_target_to_the_connector_and_ibkr_places_the_stop_with_the_entry(ibkr):
    from hokma.contracts import identity
    from hokma.exec import levels, submit
    from hokma.exec.proposal import Leg, OrderProposal

    assert "ibkr" in levels.PROTECTIVE_STOP_KINDS                          # the stop travels in the same delivery as the entry
    proposal = OrderProposal(desk_id=1, line="DT", origin="desk", legs=(Leg("EQ:SPY", "buy", "open", Decimal("2")),), order_type="limit",
                             limit_price=Decimal("500"), thesis="t", created_by="desk-chief", stop_loss=Decimal("490"), take_profit=Decimal("520"))
    native = submit.to_native(proposal, {"EQ:SPY": identity.resolve("EQ:SPY")}, "ibkr")
    assert (native["stop_loss"], native["take_profit"], native["type"], native["limit_price"]) == ("490", "520", "limit", "500")
    answer, status, outcome = submit.dispatch(ibkr.broker, ibkr.id, "place", native)
    assert (status, outcome, answer["status"]) == (201, "sent", "WORKING")
    parent, stop, target = ibkr.sent()
    assert (parent.order.totalQuantity, stop.order.totalQuantity, target.order.totalQuantity) == ("2", "2", "2")
    assert (stop.order.auxPrice, target.order.lmtPrice, target.order.transmit) == (490.0, 520.0, True)


# -------------------------------------------------------------------------------------------------------------------- preview


def test_the_preview_is_what_if_and_sends_no_order(ibkr):
    preview = ibkr.broker.preview_order(ibkr.id, hc.neutral("EQ:SPY", limit="490"))
    assert preview["orderStrategy"]["orderBalance"]["projectedCommission"] == 1.0 and preview["initMarginChange"] == 1250.5
    assert preview["maintMarginChange"] == 1000.25 and preview["warning"] is None
    assert ibkr.fake.orders == {} and ibkr.session.orders() == []


# --------------------------------------------------------------------------------------------------------------------- futures


def test_a_future_goes_with_the_exact_contract_of_ibkr_and_never_a_continuous_one(ibkr):
    answer = ibkr.broker.place_order(ibkr.id, future_order())
    assert answer["status"] == "WORKING"
    (got,) = ibkr.sent()
    assert (got.contract.secType, got.contract.conId, got.contract.symbol) == ("FUT", 700001, "NQ")
    assert got.contract.lastTradeDateOrContractMonth.startswith("202612")


@pytest.mark.parametrize("change", [{"multiplier": "2"}, {"multiplier": "50"}, {"tick_size": "0.5"}, {"tick_size": "0.01"}])
def test_a_future_whose_multiplier_or_tick_is_not_the_one_of_the_sheet_is_refused(ibkr, change):
    assert ibkr.broker.place_order(ibkr.id, future_order(**change)) == {"order_id": None, "status": "REJECTED", "reason": "ibkr_contract_mismatch"}
    assert ibkr.sent() == []


def test_a_future_month_ibkr_does_not_list_or_lists_twice_is_no_instrument(ibkr):
    unlisted = hc.neutral("FUT:NQ:2027-06", asset_type="future", limit="21000", fingerprint="f2" * 32)
    unlisted["legs"][0].update({"multiplier": "20", "tick_size": "0.25"})
    assert ibkr.broker.place_order(ibkr.id, unlisted)["reason"] == "no_instrument"
    ibkr.fake.add_contract("NQ", "FUT", 700009, exchange="CME", expiry="202612", multiplier="20", min_tick=0.25, trading_class="NQ", real_expiry="20261218")
    assert ibkr.broker.place_order(ibkr.id, future_order())["reason"] == "no_instrument"          # two contracts for one month: never a guess
    assert ibkr.sent() == []


# ------------------------------------------------------------------------------------------------------ streaming and secrets


def test_the_reads_ask_for_the_streams_once_and_never_repeat_a_request(ibkr):
    for _ in range(5):
        ibkr.broker.balance(ibkr.id)
        ibkr.broker.positions(ibkr.id)
        ibkr.broker.orders(ibkr.id)
    deadline = time.monotonic() + 5.0                                      # the streams are asked for from the session loop: wait for them
    while time.monotonic() < deadline and not all(n in ibkr.fake.request_names() for n in ("AccountDataRequest", "PnLRequest", "PnLSingleRequest")):
        time.sleep(0.02)
    time.sleep(0.2)                                                         # and long enough for a repeated request to show
    names = ibkr.fake.request_names()
    assert names.count("AccountDataRequest") == 1 and names.count("PnLRequest") == 1 and names.count("PnLSingleRequest") == 1
    assert names.count("MarketDataRequest") == 0


def test_the_order_calls_leave_no_account_user_or_text_of_ibkr_in_logs_or_answers(ibkr, caplog):
    caplog.set_level(logging.DEBUG)
    ibkr.fake.refuse_orders["SPY"] = 201
    answers = [ibkr.place(1), ibkr.place(2)]
    del ibkr.fake.refuse_orders["SPY"]
    oid = ibkr.place(3)["order_id"]
    answers += [ibkr.broker.preview_order(ibkr.id, hc.neutral("EQ:SPY")), ibkr.broker.get_order(ibkr.id, oid).data, [o.data for o in ibkr.broker.orders(ibkr.id)]]
    shown = json.dumps(answers, default=str)
    assert "synthetic refusal" not in shown                              # the text of IBKR never reaches an answer, only its code
    for text in (caplog.text, shown):
        assert ACCOUNT1 not in text and ACCOUNT2 not in text and USER not in text


def test_gateway_streams_one_account_at_a_time_and_the_other_one_is_said(desks_db, connections):
    with opened(desks_db, IbkrFakeGateway((ACCOUNT1, ACCOUNT2))) as held:
        first, second = held.ids
        assert held.broker.balance(first).equity == 100000.5
        assert held.broker.balance(second).equity is None
        with pytest.raises(ConnectorError) as error:
            held.broker.positions(second)
        assert error.value.code == "ibkr_account_not_streamed"
        assert held.broker.account_ref(second) == "A2" and held.broker.mask_of(second) == "\u2022\u2022\u2022\u20220002"
