"""Days without openings (SPEC-051 Part B, tasks 3872 to 3875): the control, its guard, its validation and the chat."""
from datetime import datetime, timezone
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from desks_support import db, desks_db, env, make_desk  # noqa: F401  (fixtures)

from hokma.backoffice.snapshot import AccountSnapshot
from hokma.broker import desk_rules, rule_modes, rules, service
from hokma.contracts import identity
from hokma.db import seeds
from hokma.exec import trading_days
from hokma.exec.guards import GuardContext, pipeline, registry
from hokma.exec.guards.trading_days import TradingDaysGuard
from hokma.exec.proposal import Leg, OrderProposal
from hokma.kit import hokma_tools

OWNER = service.owner_who()
NQ = "FUT:NQ:2026-12"
FRI = datetime(2026, 11, 20, 15, 5, tzinfo=timezone.utc)        # friday 10:05 in New York
THU_NIGHT = datetime(2026, 11, 20, 2, 30, tzinfo=timezone.utc)  # thursday 21:30 in New York
MON = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)


def prop(effect="open", side="buy"):
    return OrderProposal(1, "DT", "desk", (Leg(NQ, side, effect, Decimal(1)),), "market", created_by="x")


def ctx(at, limits, p=None, positions=()):
    book = AccountSnapshot(account_id=1, as_of="2026-11-20 15:00:00", cash=Decimal(1_000_000), positions_value=Decimal(0), equity=Decimal(1_000_000),
                           day_pnl=Decimal(0), peak_equity=Decimal(1_000_000), total_profit=Decimal(0), open_contracts=Decimal(0))
    return GuardContext(proposal=p or prop(), contracts={NQ: identity.resolve(NQ)}, positions=positions, book=book, limits=limits, level=2, windows=(),
                        now=at, desk_id=1, capital=Decimal(1_000_000), marks={NQ: Decimal(21000)})


def config(db, desk_id):
    with db.read() as u:
        return u.broker.get_limits(desk_id)


def test_the_day_is_the_calendar_day_in_new_york_in_summer_and_in_winter():
    limits = {"no_trade_days": ["fri"]}
    assert trading_days.blocked_day(limits, FRI) == "fri"
    assert trading_days.blocked_day(limits, datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc)) == "fri"               # 18:00 ET: still friday
    assert trading_days.blocked_day(limits, datetime(2026, 11, 21, 4, 59, tzinfo=timezone.utc)) == "fri"               # 23:59 ET
    assert trading_days.blocked_day(limits, datetime(2026, 11, 21, 5, 0, tzinfo=timezone.utc)) is None                 # 00:00 ET saturday
    assert trading_days.blocked_day(limits, THU_NIGHT) is None                                                          # thursday in New York though friday in UTC? no: still thursday
    assert trading_days.blocked_day(limits, datetime(2026, 11, 20, 5, 30, tzinfo=timezone.utc)) == "fri"               # friday 00:30 ET (standard time)
    assert trading_days.blocked_day(limits, datetime(2026, 3, 13, 4, 30, tzinfo=timezone.utc)) == "fri"                # friday 00:30 ET (EST, before the change)
    assert trading_days.blocked_day(limits, datetime(2026, 3, 20, 4, 30, tzinfo=timezone.utc)) == "fri"                # friday 00:30 ET (EDT, after the change)
    assert trading_days.blocked_day(limits, datetime(2026, 3, 20, 3, 30, tzinfo=timezone.utc)) is None                  # thursday 23:30 EDT
    assert trading_days.blocked_day({}, FRI) is None and trading_days.blocked_day(None, FRI) is None
    assert trading_days.blocked_day(limits, datetime(2026, 11, 20, 15, 5)) == "fri"                                     # naive is UTC


def test_the_guard_blocks_an_opening_on_the_day_and_lets_a_closing_and_another_day_through():
    limits = {"no_trade_days": ["fri", "mon"]}
    out = pipeline.run([TradingDaysGuard()], ctx(FRI, limits))
    assert out.verdict == "BLOCK" and out.blocked_by.code == "no_trade_day" and "friday" not in out.blocked_by.why.lower() and "fri" in out.blocked_by.why
    assert pipeline.run([TradingDaysGuard()], ctx(FRI, limits, prop("close", "sell"), (SimpleNamespace(contract_id=NQ, qty=1, symbol=NQ, market_value=None, multiplier=None, day_pl=None),))).results[0].code == "closing_exempt"
    assert pipeline.run([TradingDaysGuard()], ctx(datetime(2026, 11, 24, 15, tzinfo=timezone.utc), limits)).verdict == "PASS"
    assert pipeline.run([TradingDaysGuard()], ctx(FRI, {})).verdict == "PASS"


def test_it_is_registered_right_after_the_event_window():
    names = registry.known_types()
    assert names.index("trading_days") == names.index("event_window") + 1


@pytest.mark.parametrize("bad", [["fri", "fri"], ["vie"], [], ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "fri", [5]])
def test_bad_days_are_refused(bad):
    with pytest.raises(ValueError):
        rules.validate_limits({"no_trade_days": bad})


def test_days_are_saved_in_week_order_and_taking_one_out_is_loosening():
    assert rules.validate_limits({"no_trade_days": ["fri", "mon"]})["no_trade_days"] == ["mon", "fri"]
    assert rules.loosened_limits({"no_trade_days": ["mon", "fri"]}, {"no_trade_days": ["mon"]}) == ["no_trade_days"]
    assert rules.loosened_limits({"no_trade_days": ["fri"]}, {}) == ["no_trade_days"]
    assert rules.loosened_limits({"no_trade_days": ["fri"]}, {"no_trade_days": ["fri", "mon"]}) == []
    assert rules.loosened_limits({}, {"no_trade_days": ["fri"]}) == []


def test_it_is_always_a_restriction():
    for mode in ("restriction", None):
        assert rule_modes.entry_for("no_trade_days", mode, None, None) == {"mode": "restriction"}
    with pytest.raises(ValueError, match="bad_mode"):
        rule_modes.entry_for("no_trade_days", "notice", None, 30)
    assert rule_modes.CODE_RULE["no_trade_day"] == "no_trade_days"


@pytest.mark.parametrize("text, days", [
    ("que las estrategias no operen los viernes", ["fri"]),
    ("sin operar lunes y mi\u00e9rcoles", ["mon", "wed"]),
    ("do not trade on Fridays", ["fri"]),
    ("no trade monday, friday", ["mon", "fri"]),
    ("no abrir posiciones el sabado ni el domingo", ["sat", "sun"]),
])
def test_the_sentence_names_the_days(text, days):
    assert desk_rules.classify(text, None) == {"control_id": "no_trade_days", "value": days, "match": None}


def test_a_sentence_without_the_intention_or_a_day_is_not_this_control():
    assert desk_rules.classify("los viernes revisa el resumen", None) is None
    assert desk_rules.classify("no operar sin stop", None) is None


def test_the_chat_proposes_the_days_the_owner_approves_and_a_notice_is_refused(desks_db):
    desk = make_desk(desks_db)
    d = desk["id"]
    text = "que las estrategias no operen los viernes"
    with pytest.raises(service.BrokerError) as err:
        desk_rules.propose(d, text, control_id="no_trade_days", value=["fri"], mode="notice", db=desks_db)
    assert err.value.code == "bad_limits" and "bad_mode" in err.value.text
    with pytest.raises(service.BrokerError):
        desk_rules.propose(d, text, control_id="no_trade_days", value=["mon"], mode="restriction", db=desks_db)           # does not agree with the sentence
    item = desk_rules.propose(d, text, control_id="no_trade_days", value=["fri"], mode="restriction", db=desks_db)
    assert (item["kind"], item["control_id"], item["value"]) == ("control", "no_trade_days", ["fri"])
    assert "no_trade_days" not in config(desks_db, d)
    desk_rules.approve(d, item["id"], OWNER, desks_db)
    cfg = config(desks_db, d)
    assert cfg["no_trade_days"] == ["fri"] and "trading_days" in cfg["guards"] and cfg["rule_modes"]["no_trade_days"] == {"mode": "restriction"}
    assert "trading_days" in [g.name for g in registry.build(cfg)]
    active = next(r for r in desk_rules.view(d, desks_db)["active"] if r["id"] == "no_trade_days")
    assert active["value"] == ["fri"] and active["unit"] == "days"
    assert pipeline.run(registry.build(cfg), ctx(FRI, cfg)).blocked_by.code == "no_trade_day"


def test_the_screen_adds_two_days_and_taking_one_out_asks_to_confirm(desks_db):
    desk = make_desk(desks_db)
    d = desk["id"]
    desk_rules.set_control(d, "no_trade_days", ["fri", "mon"], OWNER, db=desks_db)
    assert config(desks_db, d)["no_trade_days"] == ["mon", "fri"]
    wide = desk_rules.propose(d, "no operar los lunes", control_id="no_trade_days", value=["mon"], mode="restriction", db=desks_db)
    with pytest.raises(service.BrokerError) as err:
        desk_rules.approve(d, wide["id"], OWNER, desks_db)
    assert err.value.code == "loosens_limit"
    desk_rules.remove_rule(d, "no_trade_days", OWNER, desks_db)
    assert "no_trade_days" not in config(desks_db, d)


def _with_instruction(desks_db, desk_id, text="que las estrategias no operen los viernes"):
    desk_rules.add_instruction(desk_id, text, OWNER, source="chat", db=desks_db)
    desk_rules.add_instruction(desk_id, "mira el interes abierto", OWNER, db=desks_db)


def test_the_instruction_already_written_becomes_the_rule_with_a_notice_and_a_second_pass_changes_nothing(desks_db):      # D13
    desk = make_desk(desks_db, name="Mesa de prueba")
    d = desk["id"]
    _with_instruction(desks_db, d)
    with desks_db.write() as u:
        u.session.execute("INSERT INTO telegram_link (id, chat_id) VALUES (1, '1')")
    with desks_db.write() as u:
        assert seeds.seed_no_trade_days(u.session) == 1
    cfg = config(desks_db, d)
    assert cfg["no_trade_days"] == ["fri"] and cfg["rule_modes"]["no_trade_days"] == {"mode": "restriction"} and cfg["rule_sources"]["no_trade_days"] == "chat"
    assert [i["text"] for i in cfg["instructions"]] == ["mira el interes abierto"]                                          # only that instruction leaves
    with desks_db.read() as u:
        texts = [r["text"] for r in u.session.query("SELECT text FROM telegram_outbox ORDER BY id")]
    assert len(texts) == 1 and "Mesa de prueba" in texts[0] and "no operen los viernes" in texts[0]
    with desks_db.write() as u:
        assert seeds.seed_no_trade_days(u.session) == 0
    assert config(desks_db, d) == cfg
    with desks_db.read() as u:
        assert u.session.scalar("SELECT count(*) FROM telegram_outbox") == 1


def test_a_desk_that_already_has_the_rule_keeps_it_and_only_gains_the_days_of_the_instruction(desks_db):
    desk = make_desk(desks_db)
    d = desk["id"]
    desk_rules.set_control(d, "no_trade_days", ["mon"], OWNER, source="hand", db=desks_db)
    desk_rules.add_instruction(d, "no operar los viernes", OWNER, db=desks_db)
    converted, done = desk_rules.convert_instructions(config(desks_db, d))
    assert converted["no_trade_days"] == ["mon", "fri"] and "instructions" not in converted and converted["rule_sources"]["no_trade_days"] == "hand" and len(done) == 1
    again, none = desk_rules.convert_instructions(converted)
    assert again == converted and none == []


def test_the_tool_of_the_chief_proposes_the_days_and_declares_them(desks_db):                       # D9
    desk = make_desk(desks_db)
    spec = hokma_tools.TOOLS["desk_rule_propose"]
    schema = next(t for t in hokma_tools.definitions() if t["name"] == "desk_rule_propose")["inputSchema"]["properties"]
    assert "no_trade_days" in schema["control_id"]["enum"] and "array" in schema["value"]["type"]
    out = json.loads(hokma_tools.desk_rule_propose(None, hokma_tools.Caller({}), {"desk_id": desk["id"], "text": "que las estrategias no operen los viernes",
                                                                                   "control_id": "no_trade_days", "value": ["fri"], "mode": "restriction"}))
    assert out["proposed"]["control_id"] == "no_trade_days" and out["proposed"]["value"] == ["fri"] and "approve" in out["tell_the_owner"]
    assert "no_trade_days" not in config(desks_db, desk["id"]) and spec
