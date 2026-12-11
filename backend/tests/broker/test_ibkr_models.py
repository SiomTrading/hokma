"""The typed readers of what the IBKR session gives the connector (SPEC-042): the records of the session become the positions and orders of the connector.
Synthetic records only (accounts DU0000001 and DU0000002), no network: an account identifier never comes out of a model, a value IBKR did not give is None."""
from __future__ import annotations

import json
from decimal import Decimal

from hokma.broker.ibkr import models
from hokma.broker.ibkr import records as rec

ACCOUNT, OTHER = "DU0000001", "DU0000002"
MASKER = models.Masker([ACCOUNT, OTHER])
DOTS = "\u2022\u2022\u2022\u2022"
SPY = rec.ContractSpec(rec.EQUITY, "SPY", con_id=756733, exchange="SMART")
OPTION = rec.ContractSpec(rec.OPTION, "SPY", con_id=900001, expiry="20261218", strike=500.0, right="C", multiplier="100", local_symbol="SPY   261218C00500000")
NQ = rec.ContractSpec(rec.FUTURE, "NQ", con_id=700001, expiry="20261218", multiplier="20", local_symbol="NQZ6")


def line(spec=SPY, position="10", average="480.0", value="5001.1", unrealized="201.1", account=ACCOUNT):
    return rec.PositionRecord(account, spec, Decimal(position), Decimal("500.11"), Decimal(value), Decimal(average), Decimal(unrealized), Decimal("0"))


def order(status="Submitted", kind="LMT", filled="0", action="BUY", account=ACCOUNT, **more):
    fields = dict(order_id=1001, perm_id=5001, parent_id=None, account=account, spec=SPY, action=action, quantity=Decimal(2), order_type=kind,
                  limit_price=Decimal("490.5"), stop_price=None, tif="DAY", status=status, filled=Decimal(filled), remaining=Decimal(2) - Decimal(filled),
                  avg_fill_price=None, oca_group=None, order_ref="hk-ref " + ACCOUNT, why_held=None)
    fields.update(more)
    return rec.OrderRecord(**fields)


def test_a_share_a_future_and_an_option_are_written_as_hokma_knows_them():
    assert [models.provider_symbol(s) for s in (SPY, OPTION, NQ)] == ["SPY", "SPY261218C00500000", "NQZ6"]
    assert [models.contract_id_of(s) for s in (SPY, OPTION, NQ)] == ["EQ:SPY", "OPT:SPY:2026-12-18:C:500", "FUT:NQ:2026-12"]
    assert models.provider_symbol(rec.ContractSpec(rec.FUTURE, "ES", expiry="202703")) == "ESH7"        # no local symbol: root, month code, digit of the year
    assert models.provider_symbol(rec.ContractSpec("unknown", "X")) is None and models.contract_id_of(rec.ContractSpec(rec.OPTION, "SPY")) is None


def test_positions_are_signed_masked_and_in_units_of_price():
    stock = models.parse_position(line(), MASKER)
    assert (stock.symbol, stock.qty, stock.avg_price, stock.market_value, stock.unrealized_pnl, stock.contract_id) == \
        ("SPY", Decimal(10), Decimal("480.0"), Decimal("5001.1"), Decimal("201.1"), "EQ:SPY")
    assert (stock.account_ref, stock.mask, stock.multiplier, stock.day_pnl) == ("A1", DOTS + "0001", None, None)
    option = models.parse_position(line(OPTION, "-2", "420.0", "-800", "-20", OTHER), MASKER)
    assert (option.qty, option.multiplier, option.put_call, option.avg_price, option.extra["average_cost"]) == (Decimal(-2), Decimal(100), "C", Decimal("4.2"), "420.0")
    assert (option.account_ref, option.mask) == ("A2", DOTS + "0002")
    future = models.parse_position(line(NQ, "1", "420000", "21000", "100"), MASKER, rec.PnlSingleRecord(700001, Decimal(1), Decimal("55.5"), Decimal(100), Decimal(0),
                                                                                                       Decimal("21000"), 0.0))
    assert (future.avg_price, future.day_pnl, future.multiplier) == (Decimal("21000"), Decimal("55.5"), Decimal(20))
    assert ACCOUNT not in json.dumps([str(stock), str(option), str(future)], default=str)
    assert models.parse_position("junk", MASKER) is None
    assert models.parse_position(rec.PositionRecord(ACCOUNT, SPY, None, None, None, None, None, None), MASKER) is None        # no quantity: no line


def test_a_value_ibkr_did_not_give_is_none_in_a_position():
    bare = models.parse_position(rec.PositionRecord(ACCOUNT, SPY, Decimal(3), None, None, None, None, None), MASKER)
    assert (bare.avg_price, bare.market_value, bare.unrealized_pnl, bare.day_pnl) == (None, None, None, None)


def test_orders_have_the_status_words_of_the_sim_broker_and_the_identifier_masked_inside_texts():
    got = models.parse_order(order(), MASKER)
    assert (got.order_id, got.conid, got.symbol, got.side, got.order_type, got.status, got.tif) == ("1001", 756733, "SPY", "buy", "limit", "WORKING", "DAY")
    assert (got.qty, got.filled, got.remaining, got.price, got.stop_price, got.contract_id) == (Decimal(2), Decimal(0), Decimal(2), Decimal("490.5"), None, "EQ:SPY")
    assert got.extra["order_ref"] == "hk-ref " + DOTS + "0001" and ACCOUNT not in str(got) and got.entered_at is None
    for raw, word in (("Filled", "FILLED"), ("Cancelled", "CANCELED"), ("ApiCancelled", "CANCELED"), ("Inactive", "REJECTED"), ("PreSubmitted", "WORKING"),
                      ("PendingSubmit", "WORKING"), ("Something New", "WORKING")):
        assert models.parse_order(order(raw), MASKER).status == word
    stop = models.parse_order(order(kind="STP LMT", limit_price=Decimal(499), stop_price=Decimal("499.5")), MASKER)
    assert (stop.order_type, stop.price, stop.stop_price) == ("stop_limit", Decimal(499), Decimal("499.5"))
    assert models.parse_order(order(filled="1"), MASKER).partially_filled is True and models.parse_order(order(), MASKER).partially_filled is False
    assert models.parse_order(None, MASKER) is None


def test_a_price_that_does_not_belong_to_the_type_is_none():
    market = models.parse_order(order(kind="MKT", limit_price=Decimal(0)), MASKER)
    plain_stop = models.parse_order(order(kind="STP", limit_price=Decimal(0), stop_price=Decimal(490)), MASKER)
    assert (market.order_type, market.price, market.stop_price) == ("market", None, None)
    assert (plain_stop.order_type, plain_stop.price, plain_stop.stop_price) == ("stop", None, Decimal(490))


def test_an_execution_is_the_one_the_book_reads_and_a_missing_commission_is_zero_for_now():
    fill = rec.FillRecord("0001e0a1.00000001.01.01", 1001, 5001, None, ACCOUNT, SPY, "BOT", Decimal(2), Decimal("499.9"), 1_765_000_000_000)
    item = models.execution_item(fill, Decimal("1.25"))
    assert item == {"id": fill.exec_id, "qty": "2", "price": "499.9", "time": models.iso(1_765_000_000_000), "commission": "1.25", "side": "buy"}
    assert models.execution_item(fill, None)["commission"] == "0" and models.execution_item(rec.FillRecord("x", 1, 1, None, ACCOUNT, SPY, "SLD", None, None, None), None) is None
    assert models.execution_item(rec.FillRecord("y", 1, 1, None, ACCOUNT, SPY, "SLD", Decimal(1), Decimal(1), None), None)["side"] == "sell"
    got = models.parse_order(order("Filled", filled="2"), MASKER, [item])
    assert got.extra["executions"] == [item]


def test_the_account_list_gives_refs_and_masks_and_public_drops_account_keys():
    assert (MASKER.ref(ACCOUNT), MASKER.ref(OTHER), MASKER.ref("DU9"), MASKER.mask(ACCOUNT), MASKER.mask(None)) == ("A1", "A2", None, DOTS + "0001", None)
    out = models.public({"acct": ACCOUNT, "accountId": ACCOUNT, "title": f"Test {ACCOUNT}", "rows": [{"accountVan": ACCOUNT, "ok": 1}]}, MASKER)
    assert out == {"title": f"Test {DOTS}0001", "rows": [{"ok": 1}]}


def test_numbers_with_commas_and_currency_are_read_exactly_and_whole_quantities_have_no_decimals():
    assert models.number("1,001.00 USD") == Decimal("1001.00") and models.number(12) == Decimal(12) and models.number(0.1) == Decimal("0.1")
    assert models.number("n/a") is None and models.number(None) is None and models.number(True) is None
    assert str(models.plain(Decimal("10.0"))) == "10" and str(models.plain(Decimal("0.5"))) == "0.5" and str(models.plain(Decimal("100"))) == "100"
