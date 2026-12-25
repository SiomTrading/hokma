"""What the system reads by itself for the nine checks that need a fact (bug 1353): the catalog, the four facts it can read and the five it cannot. The strategies
are saved specs of the factory and the runs are real runs of H4 over the bars of the NQ fixtures."""
import dataclasses
from dataclasses import replace

import pytest
from backtest import api_support as api
from backtest.runner_support import NQ
from backtest.support import requires_engine
from dbsupport import db, env  # noqa: F401  (fixtures)
from factory.test_spec import text

from hokma import backtest
from hokma.backtest.optimize import Axis, Constraint, ParamSpace
from hokma.factory import audit as au
from hokma.factory import auto_evidence as ae
from hokma.factory import spec as factory_spec
from hokma.factory.auto_evidence import AutoEvidenceError

pytestmark = requires_engine
EXPECTED = {1: "point_in_time", 2: "survivorship_free", 3: "corporate_actions", 5: "gaps_checked", 7: "in_sample_tuning", 8: "holdout_untouched",
            11: "impact_modeled", 12: "borrow_costs_modeled", 14: "capacity_checked"}


def prepare(db, tmp_path, strategy_id="cross", bars=None, **spec_over):
    """Save the factory spec of `strategy_id` and run it over `bars` (real NQ moves). Returns the services of the run."""
    bars = bars if bars is not None else api.series(300)
    factory_spec.save_draft(text(strategy_id=strategy_id), db=db)
    services = api.services(bars, db, tmp_path)
    assert services.run(api.spec_of(bars, strategy_id=strategy_id, **spec_over)).status == "done"
    return services


# ---- the catalog -------------------------------------------------------------------------------------------------------------------------

def test_the_nine_checks_that_need_a_fact_name_a_field_of_the_evidence_and_a_check_of_the_audit():
    assert dict(ae.FIELD_OF_CHECK) == EXPECTED and ae.FIELDS == tuple(EXPECTED.values())
    assert {f.name for f in dataclasses.fields(au.AuditEvidence)} >= set(ae.FIELDS)
    assert {c.number for c in au.CHECKLIST} >= set(EXPECTED)


# ---- what the system reads ---------------------------------------------------------------------------------------------------------------

def test_a_future_of_one_instrument_gets_the_four_facts_the_system_reads_and_leaves_the_rest_unknown(db, tmp_path):
    services = prepare(db, tmp_path)
    got = ae.read("cross", 1, services=services)
    assert set(got.fields) == set(ae.FIELDS) and got.single_instrument is True
    assert got.fields["point_in_time"] is True                    # the alpha reads prices and volume only
    assert got.fields["corporate_actions"] is True                # the instrument is a continuous series
    assert got.fields["gaps_checked"] is True                     # the bars were inspected and none was excluded
    assert all(got.fields[key] is None for key in ("survivorship_free", "in_sample_tuning", "holdout_untouched", "impact_modeled", "borrow_costs_modeled", "capacity_checked"))


def test_the_system_never_says_no(db, tmp_path):
    services = prepare(db, tmp_path)
    assert all(value in (True, None) for value in ae.read("cross", 1, services=services).fields.values())


def test_without_the_services_there_are_no_bars_to_inspect_and_the_gaps_stay_unknown(db, tmp_path):
    prepare(db, tmp_path)
    assert ae.read("cross", 1, db=db).fields["gaps_checked"] is None


def test_bars_that_cannot_be_read_leave_the_gaps_unknown_and_the_rest_is_still_read(db, tmp_path):
    from hokma.backtest.runner import StageError

    services = prepare(db, tmp_path)

    def no_bars(spec):
        raise StageError("data", "no_data", "no contract of NQ has bars in this period")

    class NoBars:
        database = staticmethod(services.database)
        load = staticmethod(no_bars)

    got = ae.read("cross", 1, services=NoBars())
    assert got.fields["gaps_checked"] is None and got.fields["point_in_time"] is True


def test_the_walk_forward_choice_counts_as_tuned_in_sample_only_when_the_version_uses_it(db, tmp_path):
    bars = api.series(600)
    factory_spec.save_draft(text(strategy_id="cross"), db=db)
    services = api.services(bars, db, tmp_path)
    space = ParamSpace((Axis("fast", "int", 3, 5), Axis("slow", "int", 10, 30, 10)), (Constraint("fast", "lt", "slow"),))
    walked = backtest.walk_forward(api.spec_of(bars), space, scheme="rolling", train=100, test=100, purge=2, embargo=1, services=services)
    chosen = dict(walked.windows[-1].chosen)
    services.run(replace(api.spec_of(bars), params={"fast": 4, "slow": 15}))                      # a version that is not the choice of the last window
    assert ae.read("cross", 1, services=services).fields["in_sample_tuning"] is None
    services.run(replace(api.spec_of(bars), params=chosen))                                       # the latest run uses the choice
    assert ae.read("cross", 1, services=services).fields["in_sample_tuning"] is True


def test_no_saved_spec_or_no_finished_run_is_refused_with_its_code(db, tmp_path):
    with pytest.raises(AutoEvidenceError) as caught:
        ae.read("ghost", 1, services=api.services(api.series(60), db, tmp_path))
    assert caught.value.code == "no_spec"
    factory_spec.save_draft(text(strategy_id="unrun"), db=db)
    with pytest.raises(AutoEvidenceError) as caught:
        ae.read("unrun", 1, services=api.services(api.series(60), db, tmp_path))
    assert caught.value.code == "no_run"
    for bad in (("", 1), ("x" * 81, 1), ("cross", 0), ("cross", True), ("cross", "1")):
        with pytest.raises(AutoEvidenceError) as caught:
            ae.read(*bad, services=api.services(api.series(60), db, tmp_path))
        assert caught.value.code == "bad_input"
