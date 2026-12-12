"""Bug 1335 (task 3759): the debate of the analysis of a company stopped on numbers the debaters took from the analyst reports.

Jonah and Simon wrote figures that a report had verified but that were not in the snapshot of the tribunal, the check rejected them twice and the whole
turn was lost; with no side the judge ended in REVIEW with `debate_incomplete`. The same criterion as the analysts (bugs 1316, 1319, 1322): years, dates
and windows are not checked; the verified figures of the reports are evidence of the debate; a figure with no source is asked again with the list and, if it
comes back, it is kept marked `[unverified]`; the judge rules with what there is or says in plain words why not."""
import json

import pytest
from b12_support import AS_OF as CYCLE_AS_OF
from b12_support import Engines
from desks.test_cycle_analysts_cause import cycle, record, swo  # noqa: F401  (swo is a fixture)
from exec_support import db, desks_db, env, ready  # noqa: F401  (fixtures the swo fixture needs)
from tribunal_support import AS_OF, SNAPSHOT, Scripted, bear_json, bull_json, judge_json, moderator_json

from hokma.desks.agents import debate
from hokma.desks.agents import judge as jg

REPORTS = {"market": "Trend is up and price sits below the next resistance.",
           "fundamentals": "Revenue grew 14.2% year over year and free cash flow was 88,100 in the last 4 quarters.\nData gaps: operating margin 31.7",
           "news": "Guidance was raised to 9.9% [unverified] after the 2026-12-03 call."}


def run(bull, bear, mod, **kw):
    kw.setdefault("line", "LP")
    return debate.run_debate(bull, bear, mod, desk_id=7, as_of=AS_OF, snapshot=SNAPSHOT, reports=REPORTS, **kw)


def bull_with(claim, note="what the value shows"):
    body = json.loads(bull_json(1))
    body["points"][0]["claim"] = claim
    body["points"][0]["evidence"][0]["note"] = note
    return json.dumps(body)


def bear_with(mitigation):
    body = json.loads(bear_json(1))
    body["rebuttal"] = "A dated catalyst does not make the premium cheaper, the volatility read stays rich"
    body["concerns"][0]["mitigation"] = mitigation
    return json.dumps(body)


# ---- the numbers of the reports are evidence of the debate ------------------------------------------------------------------

def test_a_figure_a_report_verified_is_evidence_for_the_debaters_1335():
    bull = Scripted(bull_with("Revenue grew 14.2% year over year and the cash flow of 88,100 backs the dated catalyst"))
    out = run(bull, Scripted(bear_json(1)), Scripted(moderator_json(more=False)))
    assert out.stop_reason != "invalid_output" and out.bull is not None and out.bear is not None
    assert "14.2%" in out.bull.points[0].claim and "[unverified]" not in out.bull.render()
    assert len(bull.calls) == 1                                                    # accepted at once: no retry was needed


def test_a_figure_a_report_marked_unverified_or_listed_as_a_gap_is_not_evidence_1335():
    for bad in ("9.9%", "31.7"):
        bull = Scripted(bull_with(f"Guidance of {bad} backs the dated catalyst"), bull_with("The dated catalyst backs the name"))
        out = run(bull, Scripted(bear_json(1)), Scripted(moderator_json(more=False)))
        assert len(bull.calls) == 2 and bad in bull.users[1]                       # asked again with the list of problems
        assert out.bull is not None and bad not in out.bull.render()


def test_dates_years_and_windows_are_not_checked_1335():
    bull = Scripted(bull_with("Earnings on 2026-12-03 and the 200 day average, a 4 quarters read and the year 2027 all point the same way"))
    out = run(bull, Scripted(bear_json(1)), Scripted(moderator_json(more=False)))
    assert out.bull is not None and len(bull.calls) == 1 and "[unverified]" not in out.bull.render()


# ---- a figure with no source: asked again with the list, then kept marked ------------------------------------------------------

def test_a_figure_with_no_source_is_asked_again_with_the_list_1335():
    bull = Scripted(bull_with("Margins reached 47.3 and the dated catalyst backs the name"), bull_with("The dated catalyst backs the name"))
    out = run(bull, Scripted(bear_json(1)), Scripted(moderator_json(more=False)))
    assert len(bull.calls) == 2 and "numbers without a source" in bull.users[1] and "47.3" in bull.users[1]
    assert out.bull is not None and "47.3" not in out.bull.render()


def test_a_figure_that_comes_back_without_a_source_is_kept_marked_and_the_debate_goes_on_1335():
    bull = Scripted(bull_with("Margins reached 47.3 and the dated catalyst backs the name", note="The margin is 47.3 per the analyst"))
    bear = Scripted(bear_with("Use a debit spread; the cost would fall about 12.5 against the outright"))
    mod = Scripted(moderator_json(more=False, central="Does the 61.8 volatility read hold?"))
    out = run(bull, bear, mod)
    assert out.stop_reason == "settled" and out.bull is not None and out.bear is not None and out.note is not None
    assert "47.3 [unverified]" in out.bull.render() and "47.3 [unverified]" in out.bull.points[0].evidence[0].note
    assert "12.5 [unverified]" in out.bear.render()
    assert "61.8 [unverified]" in out.note.central_disagreement
    assert len(bull.calls) == 2                                                    # one retry, never a third try


def test_what_the_debate_marked_unverified_is_not_evidence_for_the_judge_1335():
    bull = Scripted(bull_with("Margins reached 47.3 and the dated catalyst backs the name"))
    out = run(bull, Scripted(bear_json(1)), Scripted(moderator_json(more=False)))
    case = jg.JudgeCase(line="LP", desk_id=7, symbol="ACME", as_of=AS_OF, bull=out.bull, bear=out.bear, snapshot=SNAPSHOT, reports=REPORTS)
    model = Scripted(judge_json(rationale="The margin of 47.3 and the dated catalyst carry the case", catalysts=["Earnings on 2026-12-03"]))
    result = jg.judge(model, case)
    assert len(model.calls) == 2 and "47.3" in model.users[1]                    # the judge was asked again with the list
    assert result.output is not None and "47.3 [unverified]" in result.output.rationale
    assert result.rating == jg.REVIEW and "unverified_numbers" in result.flags             # bug 1336: a lenient verdict never approves
    reject = jg.judge(Scripted(judge_json("REJECT", 20, "weak", rationale="The margin of 47.3 does not hold", catalysts=[])), case)
    assert reject.rating == "REJECT" and "47.3 [unverified]" in reject.output.rationale   # lenient is only for REJECT and REVIEW


def test_a_figure_only_a_debater_wrote_is_not_evidence_for_the_judge_1336():
    body = json.loads(bull_json(1))
    body["points"][0]["claim"] = "The cost basis of 55.5 backs the dated catalyst"
    bull = debate.parse_bull(json.dumps(body), snapshot=SNAPSHOT, opening_turn=True, evidence=[SNAPSHOT, {"x": "cost basis 55.5"}])
    case = jg.JudgeCase(line="LP", desk_id=7, symbol="ACME", as_of=AS_OF, bull=bull, bear=debate.parse_bear(bear_json(1), snapshot=SNAPSHOT, opening_turn=False),
                        snapshot=SNAPSHOT, reports=REPORTS)
    model = Scripted(judge_json(rationale="The cost basis of 55.5 and the dated catalyst carry the case", catalysts=["Earnings on 2026-12-03"]))
    result = jg.judge(model, case)
    assert len(model.calls) == 2 and "55.5" in model.users[1]
    assert result.rating == jg.REVIEW and "55.5 [unverified]" in result.output.rationale


def test_a_verdict_that_cites_only_reports_does_not_pass_the_confidence_scale_1336():
    model = Scripted(judge_json(evidence_refs=["reports.fundamentals"]))
    result = jg.judge(model, _case())
    assert result.rating == jg.REVIEW and result.degraded and "verdict_not_valid" in result.flags and "evidence_refs" in result.error


# ---- the judge rules with what there is or says why not -------------------------------------------------------------------------

def _case(bull=True, bear=True, error=""):
    return jg.JudgeCase(line="LP", desk_id=7, symbol="ACME", as_of=AS_OF,
                        bull=debate.parse_bull(bull_json(1), snapshot=SNAPSHOT, opening_turn=True) if bull else None,
                        bear=debate.parse_bear(bear_json(1), snapshot=SNAPSHOT, opening_turn=False) if bear else None,
                        snapshot=SNAPSHOT, reports=REPORTS, debate_error=error)


def test_with_no_side_the_judge_says_in_plain_words_why_it_cannot_rule_and_does_not_call_the_model_1335():
    model = Scripted(judge_json())
    result = jg.judge(model, _case(bull=False, bear=False, error="numbers without a source (unverified): 47.3"))
    assert result.rating == jg.REVIEW and model.calls == [] and "debate_incomplete" in result.flags
    assert "neither the argument in favor (Jonah) nor the one against (Simon)" in result.error and "47.3" in result.error
    assert "47.3" in result.to_plantel().rationale


def test_with_one_side_the_judge_rules_on_what_there_is_and_never_approves_1335():
    model = Scripted(judge_json("APPROVE", 78, "solid"))
    result = jg.judge(model, _case(bear=False, error="the bear did not validate"))
    assert len(model.calls) == 1 and "missing: this side did not deliver (the bear did not validate)" in model.users[0]
    assert result.rating == jg.REVIEW and "one_sided_debate" in result.flags and result.output is not None
    rejected = jg.judge(Scripted(judge_json("REJECT", 20, "weak", catalysts=[])), _case(bear=False))
    assert rejected.rating == "REJECT" and rejected.output is not None


def test_the_judge_may_cite_a_report_and_use_its_figures_1335():
    model = Scripted(judge_json(rationale="Revenue grew 14.2% and the dated catalyst carries the case", evidence_refs=["reports.fundamentals", "events.days_to_earnings"]))
    result = jg.judge(model, _case())
    assert result.rating == "APPROVE" and len(model.calls) == 1 and not result.degraded


# ---- the whole cycle: analysts, debate, judge ---------------------------------------------------------------------------------

def test_the_cycle_with_reports_that_hold_verified_and_marked_figures_reaches_the_judge_with_both_sides_1335(swo):
    engines = Engines()
    sam = json.dumps({"summary": "Mood is positive: the score is 0.45 on 40 posts, so the sources agree.", "score": {"value": 0.45, "sample_size": 40, "window_days": 7},
                      "sources": [{"name": "news", "score": 0.35, "sample_size": 12}, {"name": "social", "score": 0.45, "sample_size": 40}],
                      "divergence": {"state": "agree", "note": "News and social posts lean the same way."},
                      "event_cross": {"event_date": "2026-12-03", "relation": "before_event", "note": "The reading was taken before the event."}, "data_gaps": ["cot"]})
    engines.models["A02"] = Scripted(sam)
    claim = "The mood score of 0.45 and the dated catalyst on 2026-12-03 back the name, and the invented 73.9 target is only a rumor"
    engines.models["A08"] = Scripted(bull_with(claim))
    result, _ = cycle(swo, engines)
    outputs = record(swo, result)
    agents = {a["seat"]: a for a in outputs["agents"] if a["step"] == "debate"}
    assert agents["A08"]["status"] == "ok" and agents["A09"]["status"] == "ok", agents
    bull_text = agents["A08"]["report"]
    assert "0.45" in bull_text and "0.45 [unverified]" not in bull_text and "73.9 [unverified]" in bull_text
    assert outputs["reason"] != "judge:REVIEW" or "debate_incomplete" not in json.dumps(outputs["judge"])
