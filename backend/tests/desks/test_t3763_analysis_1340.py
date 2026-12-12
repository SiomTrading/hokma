"""Bug 1340 (task 3763): "analyze MSFT" on a desk reached the judge and stayed in REVIEW.

(a) Ezra did not pass the check of the thesis and his report was lost; (b) Simon was rejected for a ref to an analyst by its key; (c) the indicator values
came out [unverified] although they come from the bars; (d) Caleb was thrown out for the word he chose and ran without being asked; (e) the date of the
results, in a form the calendar tools write, counted as an unverified number."""
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
from b7_support import AS_OF, ScriptedChat, answer, call, load_registry
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db, make_desk  # noqa: F401  (fixtures)
from tribunal_support import SNAPSHOT, bear_json, evidence

from hokma.desks.agents import analyst_kit as kit
from hokma.desks.agents import debate_output as dbo
from hokma.desks.agents import fundamentals as fund
from hokma.desks.core import numbers
from hokma.desks.swo.indicator_facts import indicator_facts
from b12_support import Engines
from desks.test_cycle_analysts_cause import cycle, record, swo  # noqa: F401  (swo is a fixture)
from exec_support import db as _exec_db, desks_db as _exec_desks_db, env as _exec_env, ready  # noqa: F401  (fixtures the swo fixture needs)
from tribunal_support import Scripted


@pytest.fixture(autouse=True)
def registry_ready():
    load_registry()


def thesis_report(**thesis):
    base = {"statement": "Recurring revenue keeps the margin stable.", "pillars": [{"name": "revenue", "expected": "grows", "status": "on_track", "trend": "flat"}],
            "risks": ["A late filing."], "catalysts": [{"name": "release", "date": "2027-01-26", "source": "calendar"}], "counter_evidence": ["Costs grew faster."]}
    return {"summary": "One pillar read.", "thesis": {**base, **thesis}, "quarter": {"fiscal_quarter": None, "notes": ["Read."]},
            "congress": {"criterion": "NO_DATA", "note": "No provider; trades arrive up to 45 days late."}, "data_gaps": []}


def run_ezra(*bodies):
    model = ScriptedChat(*(answer(b) for b in bodies))
    return model, fund.run(model, desk_id=1, symbol="MSFT", as_of=AS_OF, line="LP")


# ---- (a) Ezra -----------------------------------------------------------------------------------------------------------------

def test_the_prompt_of_ezra_shows_the_shape_of_the_thesis_with_pillars_risks_and_counter_evidence():
    model, _ = run_ezra(thesis_report())
    system = model.calls[0]["system"]
    assert "Example of the shape" in system and '"counter_evidence": ["A fact from the filings' in system and '"pillars": [{"expected"' in system


def test_the_retry_names_each_missing_part_in_words_and_what_is_still_missing_becomes_a_data_gap():
    empty = thesis_report(pillars=[], risks=[], counter_evidence=[])
    model, result = run_ezra(empty, empty)
    retry = model.calls[1]["messages"][-1].content
    assert "thesis.pillars is empty: write 2 to 5 pillars, each with name, expected, status and trend" in retry
    assert "thesis.risks is empty" in retry and "thesis.counter_evidence is empty: write 1 to 3 facts" in retry
    assert result.valid and not result.degraded                                          # delivered, the judge decides with the gaps
    assert [g for g in result.report.data_gaps if g.startswith("fundamentals: thesis.")] and len(result.report.data_gaps) == 3
    assert "Data gaps:" in result.text


def test_a_thesis_that_the_retry_completes_has_no_gap():
    model, result = run_ezra(thesis_report(counter_evidence=[]), thesis_report())
    assert result.valid and result.report.data_gaps == ()


# ---- (b) refs of the debate ---------------------------------------------------------------------------------------------------

def test_a_ref_to_an_analyst_by_its_key_is_read_as_the_report_of_that_analyst():
    space = {**SNAPSHOT, "reports": {"fundamentals": "Revenue grew.", "market": "Trend up."}}
    assert dbo.resolve_ref_or_report(space, "fundamentals") == "reports.fundamentals"
    assert dbo.resolve_ref_or_report(space, "Market") == "reports.market"
    assert dbo.resolve_ref_or_report(space, "options.iv_rank") == "options.iv_rank"
    assert dbo.resolve_ref_or_report(space, "news") is None
    body = json.loads(bear_json(1))
    body["concerns"][1]["evidence"] = evidence("fundamentals")
    out = dbo.BearOutput.from_dict(body, snapshot=space, opening_turn=False)
    assert out.concerns[1].evidence[0].ref == "reports.fundamentals"


def test_a_ref_with_no_data_marks_its_point_and_does_not_bring_down_the_argument():
    body = json.loads(bear_json(1))
    body["concerns"][1]["evidence"] = [{"ref": "fundamentals", "note": "what the statements show"}, {"ref": "options.iv_rank", "note": "rich"}]
    body["concerns"][2]["evidence"] = evidence("fundamentals")
    out = dbo.BearOutput.from_dict(body, snapshot=SNAPSHOT, opening_turn=False)          # no reports.fundamentals: Ezra delivered nothing
    assert out.concerns[1].evidence[0].ref == "fundamentals [missing data]" and out.concerns[2].evidence[0].ref.endswith("[missing data]")
    assert "[missing data]" in out.render()
    every = json.loads(bear_json(1))
    for concern in every["concerns"]:
        concern["evidence"] = evidence("fundamentals")
    with pytest.raises(dbo.OutputError, match="not in the snapshot"):                    # an argument with no data at all is still rejected
        dbo.BearOutput.from_dict(every, snapshot=SNAPSHOT, opening_turn=False)


# ---- (c) indicators and (e) dates ---------------------------------------------------------------------------------------------

def bars(n=300):
    rng = np.random.default_rng(7)
    close = 400 + np.cumsum(rng.normal(0, 3, n))
    index = pd.date_range("2025-09-01", periods=n, freq="B", tz="UTC")
    return pd.DataFrame({"open": close - 1, "high": close + 2, "low": close - 2, "close": close, "volume": 1_000_000.0}, index=index)


def test_the_indicator_values_come_from_the_indicators_module_and_are_evidence():
    frame = bars()
    facts = indicator_facts(frame)
    from hokma.quant import registry
    expected = registry.call("indicators.rsi", bars=frame, window=14, line="SWO", last_n=1).value["latest"]["rsi"]
    assert facts["indicators"]["rsi_14"]["value"] == pytest.approx(expected) and facts["indicators"]["rsi_14"]["function"] == "indicators.rsi"
    assert facts["indicators"]["sma_200"]["value"] == pytest.approx(frame["close"].iloc[-200:].mean())
    assert {"bollinger_20_upper", "bollinger_20_lower", "ema_21", "atr_14"} <= set(facts["indicators"])
    assert facts["ranges"]["high_252"] == pytest.approx(frame["high"].iloc[-252:].max()) and facts["missing"] == []
    evidence_log = kit.EvidenceLog(None, {"indicators": facts})
    rsi, sma = round(expected, 2), round(facts["indicators"]["sma_200"]["value"], 3)
    text = f"RSI14 is {rsi} and the SMA200 is {sma}; the 52 week high is {round(facts['ranges']['high_252'], 2)}."
    assert kit.mark_text(text, evidence_log) == text                                    # nothing is marked [unverified]
    assert "[unverified]" in kit.mark_text("RSI14 is 12.34.", evidence_log)


def test_too_few_bars_are_a_gap_and_never_an_estimate():
    facts = indicator_facts(bars(60))
    assert "sma_200" not in facts["indicators"] and any(g.startswith("sma_200") for g in facts["missing"])
    assert "range_252: fewer than 252 closed bars" in facts["missing"] and indicator_facts(None)["missing"]


@pytest.mark.parametrize("text", ["Next earnings 2027-01-26T21:00:00Z.", "Results on 26-Jan-2027.", "Results 2027/01/26.", "Results on 2027-01-26 12:30."])
def test_a_date_of_the_calendar_is_not_a_number_to_verify(text):
    assert numbers.unverified_measurements(text, []) == []


def test_an_indicator_name_glued_to_its_window_does_not_make_the_window_a_measurement():
    assert [c.raw for c in numbers.unverified_measurements("RSI14 31.91, EMA21 and SMA200 448.661", [])] == ["31.91", "448.661"]


# ---- (d) Caleb ----------------------------------------------------------------------------------------------------------------

def test_the_options_analyst_is_off_in_the_example_mandates_until_the_owner_asks_for_options():
    from hokma.desks.agents.manager import analyst_plan, parse_mandate
    from hokma.desks.swo import create as swo_create

    for variant in ("traditional", "pead"):
        mandate = swo_create._mandate(variant, None, swo_create.default_kit_root())
        steps = {s.key: s.enabled for s in analyst_plan(mandate)}
        assert steps["options"] is False and steps["fundamentals"] is True


# ---- the whole cycle ----------------------------------------------------------------------------------------------------------

def test_the_cycle_reaches_the_judge_with_a_thesis_that_lacks_parts_and_a_ref_to_an_analyst_by_its_key_1340(swo):
    engines = Engines()
    empty = thesis_report(pillars=[], risks=[], counter_evidence=[])
    engines.models["A06"] = Scripted(json.dumps(empty))
    bear = json.loads(bear_json(1))
    bear["concerns"][0]["evidence"] = evidence("fundamentals")
    engines.models["A09"] = Scripted(json.dumps(bear))
    result, _ = cycle(swo, engines)
    outputs = record(swo, result)
    analysts = {a["seat"]: a for a in outputs["agents"] if a["step"] == "analysts"}
    debate = {a["seat"]: a for a in outputs["agents"] if a["step"] == "debate"}
    assert analysts["A06"]["status"] == "ok" and "thesis.pillars is empty" in analysts["A06"]["report"]      # delivered with the gaps named
    assert "A07" not in analysts or analysts["A07"]["status"] == "absent"                                    # options were not asked for
    assert debate["A09"]["status"] == "ok" and "reports.fundamentals" in debate["A09"]["report"], debate["A09"]
    assert outputs["reason"] != "debate_incomplete"
    judge = json.dumps(outputs["judge"])                                                                  # bug 1341: no approval on a thesis with gaps
    assert '"APPROVE"' not in judge.replace('"REJECT"', "") or "thesis_with_gaps" not in judge
    assert outputs["judge"].get("rating") != "APPROVE"
