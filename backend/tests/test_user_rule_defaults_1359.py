"""SPEC-050 T2 (bug 1359): the symbol and the contracts each version is turned on with, the migration that fills them, the save that asks for them (R9, R10, R22, R24, R25)."""
import json
from pathlib import Path

import pytest
from code_support import CODER, STRATEGY, TEST, brief, db, env, make_bank, pg_admin_url, pg_template, pg_url_migrated, put_files, rows  # noqa: F401  (fixtures)
from code_support import RESEARCHER
from e2e_h4.support import caller, failed, ok

from hokma.backtest.optimize import Axis, BadSpace, ParamSpace
from hokma.db.datasteps import STEPS, user_rule_defaults
from hokma.factory import user_rules
from hokma.factory.usercode import static_check

SLUG = "inside_bar"
NAMED = '"""u_str002 v3: a strategy that wrote its size in its code."""\nCONTRACTS = 4\nMULTIPLIER = 2\n'


def saved(db, **kw):
    bank_id = make_bank(db)
    made = user_rules.write_brief(bank_id=bank_id, slug=SLUG, title="Inside bar breakout", brief=brief(), caller=RESEARCHER, db=db)
    put_files(SLUG)
    out = user_rules.save_code(rule_id=made["rule_id"], caller=CODER, db=db, **kw)
    return made, out


# ----------------------------------------------------------------------------------------------------------------------------- what the code declares (R24)
def test_what_a_version_declares_in_its_code_is_read_from_the_module_level():
    assert static_check.declared_size(NAMED) == {"names": ["CONTRACTS", "MULTIPLIER"], "contracts": 4, "symbol": "MNQ"}
    assert static_check.declared_size('CONTRACTS = 2\nMULTIPLIER = 20.0\n') == {"names": ["CONTRACTS", "MULTIPLIER"], "contracts": 2, "symbol": "NQ"}
    assert static_check.declared_size('SYMBOL = "es"\nQTY = 3\n')["symbol"] == "ES"
    assert static_check.declared_size("MULTIPLIER = 7\n") == {"names": ["MULTIPLIER"], "contracts": None, "symbol": None}
    assert static_check.declared_size("class A:\n    CONTRACTS = 4\n") == {"names": [], "contracts": None, "symbol": None} and static_check.declared_size("def (") == {"names": [], "contracts": None, "symbol": None}


# ----------------------------------------------------------------------------------------------------------------------------- the save (R9, R10)
def test_the_defaults_are_checked_and_saved_with_the_version_and_the_code_hash_does_not_depend_on_them(db):
    assert user_rules.check_defaults(None, None) == (None, None) and user_rules.check_defaults(" mnq ", 4) == ("MNQ", 4)
    for symbol, contracts in (("MNQ", None), (None, 2), ("ZZZZ", 1), ("MNQ", 0), ("MNQ", True), ("MNQ", "4"), ("MNQ", 20000)):
        with pytest.raises(user_rules.UserRuleError):
            user_rules.check_defaults(symbol, contracts)
    made, out = saved(db, default_symbol="mnq", default_contracts=4)
    [row] = rows(db, "SELECT default_symbol, default_contracts, fixed_size_in_code, code_sha256 FROM user_rule_versions")
    assert (row["default_symbol"], row["default_contracts"], row["fixed_size_in_code"]) == ("MNQ", 4, 0) and row["code_sha256"] == out["code_sha256"]
    assert user_rules.version_defaults(out["registry_id"], db=db) == {"default_symbol": "MNQ", "default_contracts": 4, "fixed_size_in_code": False}
    assert user_rules.version_defaults("ema_vwap_cross", db=db) == {"default_symbol": None, "default_contracts": None, "fixed_size_in_code": False}


def test_the_save_tool_asks_for_the_symbol_and_the_contracts_but_a_dry_run_does_not(db):
    bank_id = make_bank(db)
    made = ok("strategy_brief_write", {"bank_id": bank_id, "slug": SLUG, "title": "Inside bar", "brief": __import__("code_support").BRIEF}, caller(RESEARCHER))
    put_files(SLUG)
    assert ok("strategy_code_save", {"rule_id": made["rule_id"], "dry_run": True}, caller(CODER))["ok"] is True
    missing = failed("strategy_code_save", {"rule_id": made["rule_id"]}, caller(CODER))
    assert missing["error_code"] == "bad_input" and "default_symbol and default_contracts" in missing["message"] and rows(db, "SELECT * FROM user_rule_versions") == []
    half = failed("strategy_code_save", {"rule_id": made["rule_id"], "default_symbol": "MNQ"}, caller(CODER))
    assert half["error_code"] == "bad_input"
    kept = ok("strategy_code_save", {"rule_id": made["rule_id"], "default_symbol": "MNQ", "default_contracts": 2}, caller(CODER))
    assert kept["saved"] and rows(db, "SELECT default_symbol, default_contracts FROM user_rule_versions")[0]["default_contracts"] == 2


# ----------------------------------------------------------------------------------------------------------------------------- the migration (R24)
def add_version(db, like, number, code, **extra):
    """A version as the old flow stored it: its code is whatever it was then, so the row is made by hand with the columns of the one that exists."""
    import hashlib

    with db.write() as u:
        base = {k: v for k, v in like.items() if k not in ("id", "default_symbol", "default_contracts", "fixed_size_in_code")}
        sha = hashlib.sha256(code.encode()).hexdigest()
        base.update(version=number, registry_id=f"u_str001_v{number}", code_text=code, code_sha256=sha, code_bytes=len(code.encode()), reviewed_sha256=None if base.get("reviewed_sha256") is None else sha, **extra)
        return u.session.insert("user_rule_versions", base)


def test_the_migration_gives_every_version_its_defaults_and_marks_the_ones_that_fix_their_size_in_code(db):
    assert STEPS[52] is user_rule_defaults
    made, out = saved(db)
    [first] = rows(db, "SELECT * FROM user_rule_versions")
    add_version(db, first, 2, NAMED)                                                                                # u_str002_v3 of the owner: 4 contracts of MNQ in the code
    add_version(db, first, 3, 'CONTRACTS = 2\nMULTIPLIER = 20\n')                                                 # 2 contracts of NQ in the code
    add_version(db, first, 4, "# a clean one that was backtested on CONT:MNQ with 3 contracts\n")
    add_version(db, first, 5, "# a clean one nobody ran\n")
    spec = {"instruments": ["CONT:MNQ"], "params": {"sizer": "fixed_contracts", "sizer_n": 3}}
    with db.write() as u:
        for registry_id, status, data in (("u_str001_v4", "done", spec), ("u_str001_v4", "failed", {"instruments": ["CONT:ES"], "params": {"sizer_n": 9}})):
            u.session.insert("backtest_runs", {"kind": "run", "strategy_id": registry_id, "strategy_version": 4, "spec_json": json.dumps(data), "spec_hash": "h" * 8 + status, "engine_version": "1", "seed": 0, "status": status})
        u.session.execute("UPDATE user_rule_versions SET default_symbol = NULL, default_contracts = NULL, fixed_size_in_code = 0")
    with db.write() as u:
        assert user_rule_defaults(u.session) == []
    got = {r["version"]: (r["default_symbol"], r["default_contracts"], r["fixed_size_in_code"]) for r in rows(db, "SELECT version, default_symbol, default_contracts, fixed_size_in_code FROM user_rule_versions")}
    assert got == {1: (None, 1, 0), 2: ("MNQ", 4, 1), 3: ("NQ", 2, 1), 4: ("MNQ", 3, 0), 5: (None, 1, 0)}
    with db.write() as u:                                                                                         # twice changes nothing, and a default chosen later is never overwritten
        u.session.execute("UPDATE user_rule_versions SET default_symbol = 'ES', default_contracts = 5 WHERE version = 5")
        user_rule_defaults(u.session)
    assert rows(db, "SELECT default_symbol, default_contracts FROM user_rule_versions WHERE version = 5")[0] == {"default_symbol": "ES", "default_contracts": 5}


def test_the_migration_fails_closed_on_a_size_name_it_cannot_read(db):
    made, out = saved(db)
    [first] = rows(db, "SELECT * FROM user_rule_versions")
    for number, code in ((2, "CONTRACTS, MULTIPLIER = 4, 2\n"), (3, "SIZE = 1\nSIZE += 1\n"), (4, "QTY, other = make()\n"), (5, "x = 1\n")):
        add_version(db, first, number, code)
    with db.write() as u:
        u.session.execute("UPDATE user_rule_versions SET default_symbol = NULL, default_contracts = NULL, fixed_size_in_code = 0")
    with db.write() as u:
        user_rule_defaults(u.session)
    got = {r["version"]: r["fixed_size_in_code"] for r in rows(db, "SELECT version, fixed_size_in_code FROM user_rule_versions")}
    assert got == {1: 0, 2: 1, 3: 1, 4: 1, 5: 0}                                                                   # a tuple, an augmented assignment and a call: all fixed


# ----------------------------------------------------------------------------------------------------------------------------- R25 and R22
def test_a_version_that_fixes_its_size_runs_only_with_it(db):
    made, out = saved(db, default_symbol="MNQ", default_contracts=4)
    user_rules.check_fixed_size(out["registry_id"], "NQ", 1, db=db)                                                 # not fixed: any symbol and size
    with db.write() as u:
        u.session.execute("UPDATE user_rule_versions SET fixed_size_in_code = 1")
    user_rules.check_fixed_size(out["registry_id"], "mnq", 4, db=db)
    for symbol, contracts in (("NQ", 1), ("MNQ", 1), ("NQ", 4), (None, None)):
        with pytest.raises(user_rules.UserRuleError, match="fixed_size_version: this version fixes 4 contracts of MNQ in its code; create the next version with the creator to choose the size"):
            user_rules.check_fixed_size(out["registry_id"], symbol, contracts, db=db)


def test_the_contracts_are_never_an_axis_of_an_optimization():
    ParamSpace((Axis("fast", "int", 3, 9, 1),))
    for name in ("sizer_n", "sizer"):
        with pytest.raises(BadSpace, match="bad_grid: the contracts are fixed for a whole optimization"):
            ParamSpace((Axis("fast", "int", 3, 9, 1), Axis(name, "int", 1, 4, 1)))
