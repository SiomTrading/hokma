"""Bug 1315 (task 3752, 1.8.9): the orders switch of every real broker is born ON, the brokers already connected with it off are turned on ONCE
(version 47, marked with orders_default_v189), the chat can turn the orders OFF (never on), and every refusal says where the owner turns them on."""
import json
import shutil

import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)
from test_db_migrate import raw

from hokma.broker import external, schwab, service
from hokma.broker.types import ORDERS_DEFAULT_MARK
from hokma.db import migrate
from hokma.db.datasteps import orders_default_on
from hokma.db.migrate import MIGRATIONS_DIR, discover
from hokma.kit import hokma_tools
from hokma.kit.hokma_tools import Caller
from hokma.kit.trash_mcp import handle

KINDS = ("alpaca", "ibkr", "crypto", "ninjatrader")
ON = {"orders_enabled": True, ORDERS_DEFAULT_MARK: True}


def call(name, args, agent="hokma"):
    text, is_error = hokma_tools.call(name, args, Caller({"HOKMA_AGENT": agent}))
    return (json.loads(text) if not is_error else text), is_error


def config_of(db, kind):
    with db.read() as u:
        return next(r.config for r in u.broker.list_brokers() if r.kind == kind)


# ------------------------------------------------------------------------------------------------ on when connected


@pytest.mark.parametrize("kind", KINDS)
def test_a_connector_broker_is_created_with_the_orders_on(db, kind):
    with db.write() as u:
        row = external.ensure_broker(u.broker, kind)
        assert row.config == ON
        assert external.ensure_broker(u.broker, kind).id == row.id                       # idempotent
    assert config_of(db, kind) == ON


def test_schwab_is_created_with_the_orders_on(db):
    with db.write() as u:
        assert schwab.ensure_broker(u.broker).config == ON
        assert schwab.ensure_broker(u.broker).config == ON


def test_the_internal_broker_is_not_a_real_broker_and_keeps_its_switch_off(db):
    with db.read() as u:
        sim = next(r for r in u.broker.list_brokers() if r.kind == "sim")
    assert sim.config.get("orders_enabled") is not True and ORDERS_DEFAULT_MARK not in sim.config


def test_a_row_without_the_switch_gets_it_on_and_a_row_the_owner_turned_off_is_left_alone(db):
    with db.write() as u:
        row = u.broker.create_broker("alpaca", "Alpaca", {})
        assert external.ensure_broker(u.broker, "alpaca").config == ON
        u.broker.set_broker_config(row.id, {"orders_enabled": False, ORDERS_DEFAULT_MARK: True})
        assert external.ensure_broker(u.broker, "alpaca").config == {"orders_enabled": False, ORDERS_DEFAULT_MARK: True}      # the owner's choice stays


# ------------------------------------------------------------------------------------------------ the migration, once


def test_version_47_turns_the_orders_on_once_for_the_real_brokers_already_connected(env):
    old = env / "old46"
    old.mkdir()
    for f in MIGRATIONS_DIR.glob("00*.sql"):
        if int(f.name[:4]) <= 46:
            shutil.copy(f, old / f.name)
    assert migrate(migrations_dir=old, seed=False).version == 46
    con = raw()
    rows = [("schwab", "Schwab", {"orders_enabled": False}), ("alpaca", "Alpaca", {}), ("crypto", "Crypto", {"orders_enabled": True}),
            ("ibkr", "IBKR", {"orders_enabled": False, "paper": False}), ("ninjatrader", "SiomTrading Futures", {"orders_enabled": False, "paper": True}),
            ("sim", "Hokma", {"orders_enabled": False})]
    for kind, name, config in rows:
        con.execute("INSERT INTO brokers (kind, name, config) VALUES (?, ?, ?)", (kind, name, json.dumps(config)))
    con.commit()
    con.close()
    assert 47 in migrate().applied
    con = raw()
    got = {k: json.loads(c) for k, c in con.execute("SELECT kind, config FROM brokers")}
    assert got["schwab"] == ON and got["alpaca"] == ON and got["crypto"] == ON and got["ninjatrader"] == {**ON, "paper": True}
    assert got["ibkr"] == {**ON, "paper": False}                                                      # Live too: on
    assert got["sim"] == {"orders_enabled": False}                                                    # the internal broker is not touched
    # the owner turns one off; the step runs again (a restart, a base that goes back and forward): nothing is turned on again
    con.execute("UPDATE brokers SET config = ? WHERE kind = 'schwab'", (json.dumps({"orders_enabled": False, ORDERS_DEFAULT_MARK: True}),))
    con.commit()
    con.close()
    assert migrate().applied == []
    from hokma.db import get_database

    with get_database().write() as u:
        assert orders_default_on(u.broker.s) == []
    assert config_of(get_database(), "schwab") == {"orders_enabled": False, ORDERS_DEFAULT_MARK: True}
    assert config_of(get_database(), "alpaca") == ON


def test_version_47_is_in_the_discovered_list():
    assert 47 in [v for v, _n, _p in discover()]


# ------------------------------------------------------------------------------------------------ the chat turns them off, never on


def test_orders_disable_turns_off_one_broker_or_all_the_real_ones_and_reports_them(db):
    with db.write() as u:
        a = external.ensure_broker(u.broker, "alpaca")
        s = schwab.ensure_broker(u.broker)
    one, err = call("orders_disable", {"broker_id": a.id})
    assert not err and [b["id"] for b in one] == [a.id] and one[0]["orders_enabled"] is False
    assert config_of(db, "alpaca")["orders_enabled"] is False and config_of(db, "schwab")["orders_enabled"] is True
    every, err = call("orders_disable", {})
    assert not err and {b["kind"] for b in every} == {"alpaca", "schwab"} and all(b["orders_enabled"] is False for b in every)
    assert config_of(db, "schwab")["orders_enabled"] is False
    again, err = call("orders_disable", {"broker_id": s.id})                                             # already off: the same answer, no error
    assert not err and again[0]["orders_enabled"] is False


def test_orders_disable_with_an_unknown_broker_or_a_bad_id_is_a_clear_error(db):
    for args in ({"broker_id": 9999}, {"broker_id": "1"}, {"broker_id": True}, {"enabled": True}):
        text, err = call("orders_disable", args)
        assert err and text, args


def test_there_is_no_tool_to_turn_the_orders_on(db):
    names = {d["name"] for d in hokma_tools.definitions()}
    assert "orders_disable" in names and not {n for n in names if "orders_enable" in n or n == "order_enable"}
    unknown = handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "orders_enable", "arguments": {"broker_id": 1}}}, "d", ["w"], ["d"])
    assert unknown["error"]["code"] == -32602                                                           # an agent that asks for it gets a protocol error, nothing runs
    schema = next(d for d in hokma_tools.definitions() if d["name"] == "orders_disable")["inputSchema"]
    assert schema["additionalProperties"] is False and set(schema["properties"]) == {"broker_id"}
    assert "Connections" in hokma_tools.TOOLS["orders_disable"][0] and "Agents can trade in this account" in hokma_tools.TOOLS["orders_disable"][0]


def test_broker_list_says_where_the_owner_turns_the_orders_on(db):
    with db.write() as u:
        external.ensure_broker(u.broker, "alpaca")
    listed, err = call("broker_list", {})
    assert not err
    by_kind = {b["kind"]: b for b in listed}
    assert "orders_hint" not in by_kind["alpaca"] and by_kind["alpaca"]["orders_enabled"] is True
    call("orders_disable", {})
    listed, _ = call("broker_list", {})
    hint = {b["kind"]: b for b in listed}["alpaca"]["orders_hint"]
    assert "Conexiones" in hint and "Los agentes pueden operar en esta cuenta" in hint or "Connections" in hint and "Agents can trade in this account" in hint
    assert "orders_hint" not in {b["kind"]: b for b in listed}["sim"]


def test_the_refusal_for_orders_off_names_the_exact_route_in_es_and_en():
    root = MIGRATIONS_DIR.parent.parent / "catalog"
    for lang, where, switch in (("es", "Conexiones, tarjeta de la cuenta", "Los agentes pueden operar en esta cuenta"),
                                ("en", "Connections, on the account card", "Agents can trade in this account")):
        catalog = json.loads((root / f"{lang}.json").read_text(encoding="utf-8"))
        for key in ("broker.err.orders_off", "broker.orders_where"):
            assert where in catalog[key] and switch in catalog[key], (lang, key)
            assert "\u2014" not in catalog[key]


def test_the_gate_refuses_with_that_text_when_the_orders_are_off():
    from hokma.broker import rules

    refusal = rules.gate(False, "active", True)
    assert refusal is not None and "orders_off" in json.dumps(refusal)
    assert ("Conexiones" in json.dumps(refusal, ensure_ascii=False)) or ("Connections" in json.dumps(refusal))
