"""Bug 1313 (task 3435): `order_preview` of a desk whose account is Interactive Brokers answered a bare `bad_order`.

Cause: the tools (and the rules of the desk) speak the OrderRequest of REF B.1, and the service handed that same dict to the connector of the
broker, which reads only the neutral order of `external.parse_order`; the refusal of the connector (a ConnectorError) was not caught by the
service and its detail was lost. Now the service writes the neutral order at the point where it calls the broker (hokma.broker.order_shape), a
refusal names the field or the rule, and nothing carries an identifier of the account. Synthetic data only; nothing touches the network."""
from __future__ import annotations

import json

import pytest
from broker import harnesses_connectors as hc
from broker_orders_support import connections, desks_db, env, db, fake, keys, limit, ready, server  # noqa: F401  (fixtures)
from test_ibkr_orders import ibkr  # noqa: F401  (fixture)
from test_broker_order_tools import run

from hokma.broker import order_shape, service
from hokma.broker.external import ConnectorError, parse_order
from hokma.contracts import symbols


def voo(**more) -> dict:
    """What an agent writes to buy one share of VOO at a limit (the OrderRequest the tool schema asks for)."""
    return limit("BUY", 1, "520", "VOO", **more)


# ---------------------------------------------------------------------------------------------------------------- the translation

def test_the_order_of_the_agent_becomes_the_neutral_order_the_connector_reads():
    neutral = order_shape.schwab_to_neutral(voo(), "ibkr")
    assert neutral["type"] == "limit" and neutral["tif"] == "day" and neutral["limit_price"] == "520" and "stop_price" not in neutral
    (leg,) = neutral["legs"]
    assert leg["side"] == "buy" and leg["effect"] == "open" and leg["qty"] == "1" and leg["multiplier"] == "1"
    assert symbols.to_provider(leg["contract_id"], "ibkr") == "VOO"
    parsed = parse_order(neutral, "ibkr")
    assert parsed.type == "limit" and str(parsed.limit_price) == "520" and parsed.legs[0].symbol == "VOO"


def test_every_type_duration_and_instruction_of_a_single_order_is_translated():
    for order_type, extra, kind in (("MARKET", {}, "market"), ("STOP", {"stopPrice": "480"}, "stop"),
                                    ("STOP_LIMIT", {"price": 479.5, "stopPrice": 480}, "stop_limit")):
        order = {"orderStrategyType": "SINGLE", "session": "NORMAL", "duration": "GOOD_TILL_CANCEL", "orderType": order_type, **extra,
                 "orderLegCollection": [{"instruction": "SELL", "quantity": 3, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]}
        got = order_shape.schwab_to_neutral(order, "alpaca")
        assert got["type"] == kind and got["tif"] == "gtc" and got["legs"][0]["side"] == "sell" and got["legs"][0]["qty"] == "3"
    option = {"orderStrategyType": "SINGLE", "session": "NORMAL", "duration": "DAY", "orderType": "LIMIT", "price": "1.5",
              "orderLegCollection": [{"instruction": "BUY_TO_CLOSE", "quantity": 2,
                                      "instrument": {"symbol": "AAPL  261218C00210000", "assetType": "OPTION"}}]}
    leg = order_shape.schwab_to_neutral(option, "ibkr")["legs"][0]
    assert leg["effect"] == "close" and leg["multiplier"] == "100" and leg["contract_id"].startswith("OPT:AAPL:2026-12-18:C:")


@pytest.mark.parametrize("change, reason", [
    ({"orderStrategyType": "OCO"}, "orderStrategyType 'OCO' cannot go"),
    ({"childOrderStrategies": [{"orderStrategyType": "SINGLE"}]}, "childOrderStrategies"),
    ({"session": "SEAMLESS"}, "session must be NORMAL"),
    ({"orderType": "TRAILING_STOP"}, "orderType must be one of MARKET, LIMIT, STOP, STOP_LIMIT"),
    ({"duration": "FILL_OR_KILL"}, "duration must be one of DAY, GOOD_TILL_CANCEL"),
    ({"price": None}, "orderType LIMIT needs price"),
    ({"orderLegCollection": []}, "orderLegCollection must be a list with at least one leg"),
    ({"orderLegCollection": [{"instruction": "HOLD", "quantity": 1, "instrument": {"symbol": "VOO"}}]}, "orderLegCollection[0].instruction must be one of"),
    ({"orderLegCollection": [{"instruction": "BUY", "quantity": 1, "instrument": {}}]}, "orderLegCollection[0].instrument.symbol is required"),
    ({"orderLegCollection": [{"instruction": "BUY", "quantity": 0, "instrument": {"symbol": "VOO", "assetType": "EQUITY"}}]}, "leg 1 qty must be above zero"),
    ({"orderLegCollection": [{"instruction": "BUY", "instrument": {"symbol": "VOO", "assetType": "EQUITY"}}]}, "orderLegCollection[0].quantity is required"),
    ({"orderLegCollection": [{"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "/NQZ26", "assetType": "FUTURE"}}]}, "only shares, ETFs and options"),
])
def test_what_cannot_be_written_in_the_neutral_order_is_refused_with_the_field_or_the_rule(change, reason):
    order = {**voo(), **change}
    with pytest.raises(ConnectorError) as raised:
        order_shape.schwab_to_neutral(order, "ibkr")
    assert reason in raised.value.detail and raised.value.code in ("bad_order", "unsupported", "no_instrument")
    assert str(raised.value).startswith(raised.value.code + ": ")


def _leg_of(**change):
    leg = {"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "VOO", "assetType": "EQUITY"}}
    for key, value in change.items():
        (leg["instrument"] if key == "instrument" else leg).update(value) if key == "instrument" else leg.__setitem__(key, value)
    return {**voo(), "orderLegCollection": [leg]}


def test_the_asset_type_the_rules_read_must_be_what_the_symbol_is():
    option = {"symbol": "AAPL  261218C00210000", "assetType": "EQUITY"}
    with pytest.raises(ConnectorError) as raised:
        order_shape.schwab_to_neutral(_leg_of(instrument=option), "ibkr")
    assert raised.value.code == "bad_order" and "assetType 'EQUITY' does not match the symbol, which is a option" in raised.value.detail
    with pytest.raises(ConnectorError):
        order_shape.schwab_to_neutral(_leg_of(instrument={"assetType": "OPTION"}), "ibkr")
    assert order_shape.schwab_to_neutral(_leg_of(instrument={"assetType": "ETF"}), "ibkr")["legs"][0]["multiplier"] == "1"
    assert order_shape.schwab_to_neutral(_leg_of(instrument={"symbol": option["symbol"], "assetType": "OPTION"}), "ibkr")["legs"][0]["multiplier"] == "100"


def test_an_option_multiplier_that_differs_is_refused_and_the_right_one_passes():
    with pytest.raises(ConnectorError) as raised:
        order_shape.schwab_to_neutral(_leg_of(instrument={"optionMultiplier": 10}), "ibkr")
    assert "optionMultiplier '10' differs from the 1" in raised.value.detail
    assert order_shape.schwab_to_neutral(_leg_of(instrument={"optionMultiplier": 1}), "ibkr")["legs"][0]["multiplier"] == "1"
    assert order_shape.schwab_to_neutral(_leg_of(optionMultiplier=1), "ibkr")


def test_all_shares_is_refused():
    for change in ({"quantity": "ALL_SHARES"}, {"quantityType": "ALL_SHARES"}):
        with pytest.raises(ConnectorError) as raised:
            order_shape.schwab_to_neutral(_leg_of(**change), "ibkr")
        assert "ALL_SHARES" in raised.value.detail and raised.value.code == "bad_order"


def test_quantity_type_other_than_shares_is_refused():
    with pytest.raises(ConnectorError) as raised:
        order_shape.schwab_to_neutral(_leg_of(quantityType="DOLLARS"), "ibkr")
    assert "quantityType 'DOLLARS'" in raised.value.detail
    assert order_shape.schwab_to_neutral(_leg_of(quantityType="SHARES"), "ibkr")


def test_option_multiplier_other_than_100_is_refused_on_options():
    option = {"symbol": "AAPL  261218C00210000", "assetType": "OPTION"}
    with pytest.raises(ConnectorError) as raised:
        order_shape.schwab_to_neutral(_leg_of(instrument={**option, "optionMultiplier": 10}), "ibkr")
    assert "differs from the 100" in raised.value.detail
    assert order_shape.schwab_to_neutral(_leg_of(instrument={**option, "optionMultiplier": 100}), "ibkr")["legs"][0]["multiplier"] == "100"


def test_a_price_that_the_order_type_does_not_use_is_refused():
    with pytest.raises(ConnectorError) as raised:
        order_shape.schwab_to_neutral({**voo(), "orderType": "MARKET"}, "ibkr")
    assert "price is only valid with orderType LIMIT or STOP_LIMIT" in raised.value.detail
    with pytest.raises(ConnectorError) as raised:
        order_shape.schwab_to_neutral({**voo(), "stopPrice": "500"}, "ibkr")
    assert "stopPrice is only valid with orderType STOP or STOP_LIMIT" in raised.value.detail


def test_the_neutral_order_equals_what_the_rules_evaluated():
    got = order_shape.schwab_to_neutral({**voo(), "orderType": "STOP_LIMIT", "stopPrice": 519.5}, "ibkr")
    assert got["limit_price"] == "520" and got["stop_price"] == "519.5" and got["legs"][0]["qty"] == "1"
    with pytest.raises(ConnectorError) as raised:                       # a translation that drifted from the request is refused
        order_shape._same_as_evaluated(voo(), parse_order({**got, "limit_price": "521"}, "ibkr"))
    assert "does not match what the desk rules evaluated" in raised.value.detail


def test_a_schwab_broker_and_the_fakes_of_the_service_keep_the_order_as_it_is():
    order = voo()
    assert order_shape.for_broker("schwab", order) is order and order_shape.for_broker("fake", order) is order
    assert order_shape.for_broker("ibkr", order)["legs"][0]["qty"] == "1"


# ------------------------------------------------------------------------------------------ parse_order says which field failed

@pytest.mark.parametrize("order, reason", [
    ("BUY VOO", "the order must be an object"),
    ({**hc.neutral("ETF:VOO"), "orderStrategyType": "SINGLE"}, "does not know: orderStrategyType"),
    ({**hc.neutral("ETF:VOO"), "legs": []}, "legs must be a list with at least one leg"),
    ({**hc.neutral("ETF:VOO"), "type": "limit_order"}, "type must be one of market, limit, stop, stop_limit"),
    ({**hc.neutral("ETF:VOO"), "tif": "fok"}, "tif must be one of day, gtc"),
    (hc.neutral("ETF:VOO", limit=None), "a limit order needs limit_price"),
    (hc.neutral("ETF:VOO", kind="stop", limit=None, stop=None), "a stop order needs stop_price"),
    (hc.neutral("VOO"), "contract_id is a canonical id such as EQ:AAPL, ETF:VOO"),
    (hc.neutral("ETF:VOO", side="short"), "leg 1: side must be buy or sell"),
    (hc.neutral("ETF:VOO", qty="0"), "leg 1 qty must be above zero"),
    (hc.neutral("ETF:VOO", qty="many"), "leg 1 qty is not a valid number"),
    (hc.neutral("ETF:VOO", effect="flip"), "leg 1: effect must be open or close"),
])
def test_parse_order_names_the_field_or_the_rule(order, reason):
    with pytest.raises(ConnectorError) as raised:
        parse_order(order, "ibkr")
    assert reason in raised.value.detail and raised.value.code in ("bad_order", "no_instrument")
    assert reason in str(raised.value)


def test_a_leg_with_an_unknown_field_or_a_missing_one_is_named():
    order = hc.neutral("ETF:VOO")
    order["legs"][0]["price"] = "1"
    with pytest.raises(ConnectorError) as raised:
        parse_order(order, "ibkr")
    assert "leg 1 has fields the neutral shape does not know: price" in raised.value.detail
    order = hc.neutral("ETF:VOO")
    del order["legs"][0]["qty"]
    with pytest.raises(ConnectorError) as raised:
        parse_order(order, "ibkr")
    assert raised.value.detail == "leg 1 lacks: qty"


# ------------------------------------------------------------------------------------------ the connector, end to end on the fake Gateway

def test_the_order_of_the_agent_previews_on_ibkr_and_the_old_path_said_why_it_failed(ibkr):
    ibkr.fake.add_contract("VOO", "STK", 800001, exchange="SMART", min_tick=0.01, long_name="Synthetic ETF")
    with pytest.raises(ConnectorError) as raised:                                 # what the service used to hand over: the OrderRequest as it is
        ibkr.broker.preview_order(ibkr.id, voo())
    assert raised.value.code == "bad_order" and "orderStrategyType" in raised.value.detail
    got = ibkr.broker.preview_order(ibkr.id, order_shape.for_broker("ibkr", voo()))
    assert got["orderStrategy"]["orderBalance"]["projectedCommission"] == 1.0 and got["initMarginChange"] == 1250.5
    assert [s for s in ibkr.sent() if not s.order.whatIf] == []                    # a preview sends no order, only the what if
    neutral = order_shape.for_broker("ibkr", voo())
    assert ibkr.broker.place_order(ibkr.id, neutral)["status"] in ("WORKING", "FILLED")
    (sent,) = [s for s in ibkr.sent() if not s.order.whatIf]
    assert (sent.contract.symbol, sent.order.action, sent.order.orderType, sent.order.lmtPrice, sent.order.tif) == ("VOO", "BUY", "LMT", 520.0, "DAY")


# ------------------------------------------------------------------------------------- the tool answers with the reason

def test_a_refusal_of_the_connector_reaches_the_agent_with_its_reason_and_no_identifier(ready, monkeypatch):
    def refuse(kind, order):
        raise ConnectorError("bad_order", "leg 1: side must be buy or sell")

    monkeypatch.setattr(service, "for_broker", refuse)
    text, err = run("order_preview", {"desk_id": ready.desk_id, "order": voo()})
    assert err and "bad_order: leg 1: side must be buy or sell" in text
    text, err = run("order_place", {"desk_id": ready.desk_id, "order": voo(), "reason": "test"})
    assert err and "bad_order: leg 1: side must be buy or sell" in text
    for secret in ("DU0000001", "DU0000002"):
        assert secret not in json.dumps(text)


def test_an_unavailable_broker_is_told_as_such_not_as_a_crash(ready, monkeypatch):
    def down(kind, order):
        raise ConnectorError("unavailable", "Interactive Brokers is not connected")

    monkeypatch.setattr(service, "for_broker", down)
    text, err = run("order_preview", {"desk_id": ready.desk_id, "order": voo()})
    assert err and "unavailable: Interactive Brokers is not connected" in text
