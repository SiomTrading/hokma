"""Bugs 1316 to 1319 of Hokma (task 3751): the check of numbers in a report, fundamentals of a provider that serves statements, the analysts of a
desk (any analyst on any desk, options only on request) and the one retry of a report that the validator rejects."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from b7_support import AS_OF, ScriptedChat, answer, load_registry

from hokma.data import fundamentals_src
from hokma.data.providers import NotConfiguredError
from hokma.desks.agents import analyst_kit as kit
import dataclasses

from hokma.desks.agents import market, options, trader
from hokma.desks.agents.manager import ANALYSTS, AnalystPlanError, analyst_plan, parse_mandate
from hokma.desks.plantel import seats_for
from trader_support import answer_json, context
from hokma.desks.swo import graph


@pytest.fixture(autouse=True)
def registry_ready():
    load_registry()


CTX = kit.RunContext(1, "MSFT", AS_OF, "LP")
BASE = {"summary": "x", "trend": {"daily": "unknown", "weekly": "unknown"}, "levels": [], "scenarios": [], "screens": [], "data_gaps": ["scenarios"]}


def check(summary, evidence=None):
    return kit.check_value({**BASE, "summary": summary}, market.SPEC, CTX, kit.EvidenceLog(evidence or {"close": 410.5}, None))


# ---- bug 1316: years, dates and windows are not measurements; a free text number that is not in the evidence is marked, not rejected --------

@pytest.mark.parametrize("text", [
    "Price above the SMA 20 y SMA 50, close 410.5.",
    "Price above the media de 20 y 50 dias, close 410.5.",
    "Closing 410.5 on 12 de diciembre de 2026.",
    "Report of December 12, 2026 with close 410.5.",
    "Dated 2026-12-11, close 410.5.",
    "Results of Q3 2026, close 410.5.",
    "RSI 14 is neutral, close 410.5.",
    "A 52 semanas range and a 20 days window, close 410.5.",
    "Year 2026 and 12 days of data, close 410.5.",
])
def test_years_dates_and_window_lengths_are_not_checked_1316(text):
    result = check(text)
    assert result.valid and result.unverified == (), result


def test_an_invented_measurement_in_text_is_marked_unverified_and_does_not_reject_the_report_1316():
    result = check("Close 731.5 after a rise of 7% to $120, SMA 20 holds.")
    assert result.valid and set(result.unverified) == {"731.5", "7%", "$120"}


def test_a_word_that_ends_like_an_indicator_does_not_hide_a_figure_1316():
    assert [c.raw for c in kit.unverified_measurements("The order made 87 percent and the volume 300 units.", [1.0])] == ["87", "300"]


def test_the_marked_text_keeps_the_windows_clean_and_flags_the_invented_figures_1316():
    evidence = kit.EvidenceLog({"close": 410.5}, None)
    text = kit.mark_text("SMA 20 and SMA 50 on 12 de diciembre de 2026, close 731.5 and 410.5.", evidence)
    assert text == "SMA 20 and SMA 50 on 12 de diciembre de 2026, close 731.5 [unverified] and 410.5."


def test_a_structured_number_field_still_needs_evidence_1316():
    spec = kit.OutputSpec({"type": "object", "required": ["summary", "level"], "properties": {"summary": {"type": "string"}, "level": {"type": "number"}}})
    evidence = kit.EvidenceLog({"close": 410.5}, None)
    assert kit.check_value({"summary": "ok", "level": 410.5}, spec, CTX, evidence).valid
    bad = kit.check_value({"summary": "ok", "level": 999.9}, spec, CTX, evidence)
    assert not bad.valid and "999.9" in bad.problems[0]


def test_a_report_with_windows_dates_and_an_invented_price_is_delivered_with_the_price_marked_1316():
    body = {**BASE, "summary": "Price above SMA 20 y SMA 50 on 12 de diciembre de 2026; it closed at 731.5."}
    result = market.run(ScriptedChat(answer(body)), desk_id=1, symbol="MSFT", as_of=AS_OF, line="LP", snapshot={"close": 410.5})
    assert result.valid and "731.5 [unverified]" in result.report.summary and "SMA 20 y SMA 50" in result.report.summary


# ---- bug 1319: a rejected report gets one retry with the list of problems ---------------------------------------------------------------------

def test_a_rejected_report_is_asked_again_once_with_the_problems_1319():
    bad = {**BASE, "stop_loss": 10}
    good = {**BASE, "summary": "Close 410.5."}
    model = ScriptedChat(answer(bad), answer(good))
    result = market.run(model, desk_id=1, symbol="MSFT", as_of=AS_OF, line="LP", snapshot={"close": 410.5})
    assert result.valid and len(model.calls) == 2
    retry = model.calls[1]["messages"][-1].content
    assert "did not pass validation" in retry and "stop_loss" in retry


def test_a_report_rejected_twice_is_not_asked_a_third_time_1319():
    bad = {**BASE, "stop_loss": 10}
    model = ScriptedChat(answer(bad), answer(bad), answer(bad))
    result = market.run(model, desk_id=1, symbol="MSFT", as_of=AS_OF, line="LP", snapshot={"close": 410.5})
    assert not result.valid and len(model.calls) == 2


# ---- bug 1318: any analyst on any desk; options only on request or when the mandate turns them on ------------------------------------------

LP_SIGNAL = next(s.code for s in seats_for("LP", None) if s.desk_role == "signals")
MANDATE = {"name": "LP desk", "line": "LP", "strategies": [{"name": "core", "horizon": "weeks", "models": [{"name": LP_SIGNAL}]}]}


def plan_of(mandate, with_options=False):
    run = SimpleNamespace(mandate=mandate, with_options=with_options)
    return graph._plan(run, {})["selected"]


def test_an_lp_desk_with_no_list_runs_four_analysts_without_caleb_1318():
    assert plan_of(parse_mandate(MANDATE)) == ["market", "sentiment", "news", "fundamentals"]


def test_an_lp_desk_runs_the_five_when_the_owner_asks_for_options_1318():
    assert plan_of(parse_mandate(MANDATE), with_options=True) == ["market", "sentiment", "news", "fundamentals", "options"]


def test_a_mandate_with_options_on_runs_them_always_and_with_it_off_only_on_request_1318():
    on = parse_mandate({**MANDATE, "analysts": [{"key": "market"}, {"key": "options"}]})
    assert plan_of(on) == ["market", "options"]
    off = parse_mandate({**MANDATE, "analysts": [{"key": "market"}, {"key": "options", "enabled": False}]})
    assert plan_of(off) == ["market"] and plan_of(off, with_options=True) == ["market", "options"]


def test_every_analyst_of_the_table_is_valid_in_every_line_1318():
    for line in ("RF", "DT", "SWC", "LP"):
        assert [s.key for s in analyst_plan(list(ANALYSTS), line=line)] == list(ANALYSTS)
    mandate = parse_mandate({**MANDATE, "analysts": [{"key": k} for k in ANALYSTS]})
    assert [s.key for s in analyst_plan(mandate)] == list(ANALYSTS)
    with pytest.raises(AnalystPlanError):
        analyst_plan(["nobody"])


def blank_options_report():
    return {"summary": "There is no option chain of MSFT, so the options picture is not available.",
            "volatility": {"matched_expiration": None, "implied_over_realized": [], "classification": "unavailable", "earnings_in_window": None},
            "skew": {"risk_reversal_25d": None, "butterfly_25d": None},
            "earnings_preview": {"implied_move": None, "historical_reaction": None, "scenarios": [], "factors": []},
            "greeks": [], "structure": None, "data_gaps": ["option chain of MSFT"]}


def test_caleb_on_an_lp_desk_delivers_a_report_with_its_gaps_1318():
    model = ScriptedChat(answer(blank_options_report()))
    result = options.run(model, desk_id=1, symbol="MSFT", as_of=AS_OF, line="LP", switch_reader=lambda d, u: "closed")
    assert result.valid and result.report.data_gaps == ("option chain of MSFT",)


def test_caleb_with_no_chain_in_the_run_gets_the_gap_forced_into_his_report_1318():
    body = {**blank_options_report(), "data_gaps": ["something else"]}
    result = options.run(ScriptedChat(answer(body)), desk_id=1, symbol="MSFT", as_of=AS_OF, line="LP", switch_reader=lambda d, u: "closed",
                         facts={"known_gaps": ["no option chain of MSFT was provided in this run"]})
    assert result.valid and "no option chain of MSFT was provided in this run" in result.report.data_gaps


@pytest.mark.parametrize("code", ["A01", "A02", "A04", "A06", "A07"])
def test_any_analyst_builds_its_prompt_for_any_line_1318(code):
    from hokma.desks.plantel import SEATS

    for line in ("RF", "DT", "SWC", "LP"):
        text = kit.system_prompt(code, {"type": "object"}, line=line, desk_id=1, as_of=AS_OF)
        assert f"Line {line}" in text and SEATS[code].name


# ---- bug 1317: fundamentals for a provider that serves statements, not ratios ---------------------------------------------------------------

def _quarters(field, values):
    return {"quarterlyReports": [{"fiscalDateEnding": f"{2025 - (i // 4)}-{('12-31', '09-30', '06-30', '03-31')[i % 4]}", "reportedCurrency": "USD", field: str(v)} for i, v in enumerate(values)]}


def _statement_bodies():
    income = _quarters("totalRevenue", [140, 130, 125, 120, 100])
    for row in income["quarterlyReports"]:
        row.update(grossProfit=str(float(row["totalRevenue"]) * 0.5), operatingIncome=str(float(row["totalRevenue"]) * 0.4), netIncome=str(float(row["totalRevenue"]) * 0.3))
    balance = _quarters("totalShareholderEquity", [300] * 5)
    for row in balance["quarterlyReports"]:
        row.update(totalCurrentAssets="200", totalCurrentLiabilities="100", shortLongTermDebtTotal="150")
    return {"INCOME_STATEMENT": income, "BALANCE_SHEET": balance, "CASH_FLOW": {"quarterlyReports": []}}


def _transport(url, params, headers):
    return 200, json.dumps(_statement_bodies().get(params["function"], {})).encode()


def test_alpha_vantage_derives_metrics_from_its_statements_1317():
    av = fundamentals_src.AlphaVantageSource(key=lambda name: "k", transport=_transport)
    rows = av.get_metrics("MSFT", "quarterly")
    newest = max(rows, key=lambda r: r["report_period"])
    assert newest["net_margin"] == pytest.approx(0.3) and newest["current_ratio"] == pytest.approx(2.0) and newest["debt_to_equity"] == pytest.approx(0.5)
    assert newest["revenue_growth"] == pytest.approx(0.4) and newest["filing_date_estimated"] and newest["filing_date"] > newest["report_period"]


def test_a_provider_that_serves_only_metrics_does_not_hide_the_provider_that_serves_statements_1317(monkeypatch):
    class Silent:
        def get_financial_metrics(self, *a, **k):
            raise NotConfiguredError("financial_datasets")

    monkeypatch.setattr(fundamentals_src, "FilingDateSource", Silent)
    real = fundamentals_src.AlphaVantageSource
    monkeypatch.setattr(fundamentals_src, "AlphaVantageSource", lambda: real(key=lambda name: "k", transport=_transport))
    as_of = datetime(2026, 12, 11, tzinfo=timezone.utc)
    metrics = fundamentals_src.fundamentals("MSFT", as_of=as_of, statement="metrics", period="quarterly")
    assert metrics.ok and metrics.source == "alpha_vantage" and len(metrics.value) == 5
    income = fundamentals_src.fundamentals("MSFT", as_of=as_of, statement="income", period="quarterly")
    assert income.ok and income.source == "alpha_vantage"
    unknown = fundamentals_src.fundamentals("MSFT", as_of=as_of, statement="nonsense", period="quarterly")
    assert unknown.status == "NO_DATA" and unknown.reason == "no_provider_serves_nonsense"


# ---- vera review: narrow indicator exemptions, 4Q lag, retry offers tools, marked figures never become evidence ---------------------------------------

@pytest.mark.parametrize("text, flagged", [
    ("The average 150 is above the close.", ["150"]),
    ("A promedio 45 y 90 shows up.", ["45", "90"]),
    ("A period of 12 earnings beats.", ["12"]),
    ("Close above the media movil de 50 and the EMA 21.", []),
    ("The Bollinger 20 and MACD 12 are flat, RSI(14) too.", []),
    ("A 20 days window and 52 weeks high.", []),
])
def test_only_indicator_names_with_their_period_are_exempt_1324(text, flagged):
    assert [c.raw for c in kit.unverified_measurements(text, [1.0])] == flagged


def test_the_source_of_the_kit_has_no_handwritten_spanish_1324():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("repo_rules_1324", root / "scripts" / "check_repo_rules.py")
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    files = ["backend/hokma/desks/agents/analyst_kit.py", "backend/hokma/data/fundamentals_src.py", "backend/hokma/desks/core/numbers.py"]
    assert rules.check(root, files) == []


def test_the_last_quarter_of_the_fiscal_year_is_filed_with_the_annual_report_1323():
    def transport(url, params, headers):
        if params["function"] == "OVERVIEW":
            return 200, json.dumps({"FiscalYearEnd": "December"}).encode()
        body = _statement_bodies()[params["function"]]
        return 200, json.dumps(body).encode()

    av = fundamentals_src.AlphaVantageSource(key=lambda name: "k", transport=transport)
    rows = {r["report_period"]: r for r in av.get_metrics("MSFT", "quarterly")}
    from datetime import date, timedelta

    q4, q3 = rows["2025-12-31"], rows["2025-09-30"]
    assert date.fromisoformat(q4["filing_date"]) - date(2025, 12, 31) == timedelta(days=90)
    assert date.fromisoformat(q3["filing_date"]) - date(2025, 9, 30) == timedelta(days=45)


def test_the_retry_of_a_rejected_report_keeps_the_tools_available_1319():
    model = ScriptedChat(answer({**BASE, "stop_loss": 10}), answer({**BASE, "summary": "Close 410.5."}))
    market.run(model, desk_id=1, symbol="MSFT", as_of=AS_OF, line="LP", snapshot={"close": 410.5})
    assert model.calls[0]["tools"] and model.calls[1]["tools"]


def test_a_figure_marked_unverified_by_an_analyst_is_not_evidence_for_the_trader_1322():
    report = market.run(ScriptedChat(answer({**BASE, "summary": "EPS was 3.47 and the close is 410.5."})), desk_id=1, symbol="MSFT",
                        as_of=AS_OF, line="LP", snapshot={"close": 410.5})
    assert report.valid and "3.47 [unverified]" in report.text and "410.5 [unverified]" not in report.text
    ctx = dataclasses.replace(context(), reports={"market": report.text})
    snapshot = trader.snapshot_of(ctx)
    assert "3.47" not in snapshot["reports"]["market"] and "410.5" in snapshot["reports"]["market"]
    refused = trader.plan_trade(trader.parse_answer(answer_json(thesis="EPS was 3.47 and the 200 and 210 calls trade tight.")), ctx)
    assert (refused.status, refused.code) == ("invalid_output", "unverified_numbers") and "3.47" in refused.unverified and refused.proposal is None


def test_the_data_gaps_of_a_report_are_not_evidence_either_1322():
    from hokma.desks.core import numbers

    text = "Summary 410.5\n- finding 12.5\nData gaps: revenue 777 missing; EPS 3.47 [unverified]"
    assert numbers.evidence_text(text) == "Summary 410.5\n- finding 12.5"
    cut = numbers.evidence_text("EPS was 3.47 [unverified] and 5 % [unverified].")
    assert "3.47" not in cut and "5" not in cut and cut.count("[unverified]") == 2
