"""The checks of the audit that need a fact about the data or about how the strategy was made, read by the system and never asked of the owner (bug 1353).

Nine checks need a fact that no backtest holds. The system reads what it already has for four of them and gives the audit that fact:

  point_in_time      True when the alpha reads prices and volume only (no fundamental, rank or options fact)
  corporate_actions  True when every contract is a continuous series (the rolls are applied by the series)
  gaps_checked       True when the bars of the run were inspected and no row had to be excluded
  in_sample_tuning   True when the parameters of the strategy are the ones the last walk forward chose

The other five (survivorship_free, holdout_untouched, impact_modeled, borrow_costs_modeled, capacity_checked) have no source in the system. Their field stays None,
the audit reads it as unknown, and the verdict takes the check out as an exclusion made by `system` (`verdict._system_exclusions`) so that it never blocks the
verdict. Nothing here ever says False: what the system cannot read it does not decide. Nothing here calculates a statistic or writes anything: it reads the saved
spec of the strategy (`factory.spec`, read only) and the saved run of H4.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from hokma.db import Database, get_database
from hokma.factory import spec as factory_spec

# The AuditEvidence field of each check that needs a fact (the number of the check in audit.CHECKLIST). A check with a field here leaves the verdict when it is unknown.
FIELD_OF_CHECK: Mapping[int, str] = {
    1: "point_in_time", 2: "survivorship_free", 3: "corporate_actions", 5: "gaps_checked", 7: "in_sample_tuning", 8: "holdout_untouched",
    11: "impact_modeled", 12: "borrow_costs_modeled", 14: "capacity_checked",
}
FIELDS = tuple(FIELD_OF_CHECK.values())
# Facts that an alpha reads and that are not made of the bars (fundamentals, ranks, options): a strategy that reads one is not "prices and volume only".
OTHER_SOURCE_FACTS = ("iv_rv_ratio", "shares_held")


class AutoEvidenceError(ValueError):
    """The strategy cannot be read. `code` is stable: bad_input, no_spec (no saved spec of that version) or no_run (it has no finished run)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class Automatic:
    fields: Mapping[str, bool | None]     # every field of FIELDS: True or None, never False
    single_instrument: bool               # survivorship does not apply to one contract


def _check_ids(strategy_id: Any, version: Any) -> None:
    if not isinstance(strategy_id, str) or not 1 <= len(strategy_id) <= 80:
        raise AutoEvidenceError("bad_input", "strategy_id is text of 1 to 80 characters")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise AutoEvidenceError("bad_input", "version is a whole number of 1 or more")


def read(strategy_id: str, version: int, *, services: Any = None, db: Database | None = None) -> Automatic:
    """What the system can say about the nine checks for a version of a strategy, from its saved spec, its latest finished run and its latest walk forward.

    `services` is the `Services` of the backtest: it gives the database and, for the data gaps, the bars of the run. `no_spec` and `no_run` when the strategy has
    no saved spec or no finished run."""
    from hokma.backtest import runner
    from hokma.factory.researcher import ResearchError

    _check_ids(strategy_id, version)
    database = db if db is not None else services.database() if services is not None else get_database()
    try:
        row = factory_spec.load(strategy_id, version, db=database)
        parsed = factory_spec.parse_spec(row.spec_yaml)
    except ResearchError as exc:
        raise AutoEvidenceError("no_spec", str(exc)[:300]) from exc
    with database.read() as u:
        run = u.session.one("SELECT id, spec_json FROM backtest_runs WHERE kind = 'run' AND status IN ('done', 'account_blown') AND strategy_id = :s "
                            "AND strategy_version = :v AND parent_id IS NULL ORDER BY id DESC LIMIT 1", {"s": strategy_id, "v": version})
        walk = u.session.one("SELECT summary_json FROM backtest_runs WHERE kind = 'walkforward' AND status IN ('done', 'account_blown') AND strategy_id = :s "
                             "AND strategy_version = :v ORDER BY id DESC LIMIT 1", {"s": strategy_id, "v": version})
    if run is None:
        raise AutoEvidenceError("no_run", f"{strategy_id} version {version} has no finished run: run it first")
    backtest = runner.spec_from_canonical(json.loads(run["spec_json"]))
    facts = getattr(factory_spec.default_registry().get(parsed.alpha).cls, "FACTS", None)
    chosen = None
    if walk is not None and walk["summary_json"]:
        windows = (json.loads(walk["summary_json"]).get("result") or {}).get("windows") or []
        chosen = windows[-1].get("chosen") if windows else None
    fields: dict[str, bool | None] = dict.fromkeys(FIELDS)
    fields["point_in_time"] = _prices_only(facts)
    fields["corporate_actions"] = True if all(str(i).startswith("CONT:") for i in backtest.instruments) else None
    fields["gaps_checked"] = _gaps_checked(backtest, services)
    fields["in_sample_tuning"] = True if chosen and all(backtest.params.get(name) == value for name, value in chosen.items()) else None
    return Automatic(fields, len(backtest.instruments) == 1)


def _prices_only(facts: Any) -> bool | None:
    from hokma.factory.fundamental_facts import RANK_FACTS, VALUE_FACTS

    if isinstance(facts, tuple) and not set(facts) & {*VALUE_FACTS, *RANK_FACTS, *OTHER_SOURCE_FACTS}:
        return True
    return None


def _gaps_checked(backtest: Any, services: Any) -> bool | None:
    if services is None or len(backtest.instruments) != 1:
        return None
    from hokma.backtest.runner import StageError
    from hokma.data.quality import inspect_bar_quality

    try:
        data = services.load(backtest)
    except (StageError, ValueError, LookupError, OSError):               # the bars cannot be read now (no connection, no data): the check leaves the verdict
        return None
    quality = inspect_bar_quality([{"date": b.ts.isoformat(), "open": b.open, "high": b.high, "low": b.low, "close": b.close} for b in data.bars])
    return True if quality.excluded_rows == 0 else None
