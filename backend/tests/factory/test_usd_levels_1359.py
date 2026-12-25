"""SPEC-050 T1 (bug 1359): stop and target in USD of the whole position, turned into a price with the symbol and the contracts of the run (R3 to R8)."""
from datetime import datetime, timezone
from decimal import Decimal as D
from types import SimpleNamespace

import numpy as np
import pytest

from hokma.factory import user_api
from hokma.factory.orders import BadUnit, Usd, protective_price, stop_units
from hokma.factory.pandas_strategy import adapter, contract
from hokma.factory.params import ParamSchema
from hokma.factory.strategy import USD_NEEDS_SIZER, BadStrategy, Series
from hokma.factory.usercode import static_check
from hokma.factory.user_rules import build_adapter

ENTRY = D("20000")
MNQ = SimpleNamespace(contract_id="FUT:MNQ:2025-03", multiplier=D(2), tick_size=D("0.25"))
NQ = SimpleNamespace(contract_id="FUT:NQ:2025-03", multiplier=D(20), tick_size=D("0.25"))
ES = SimpleNamespace(contract_id="FUT:ES:2025-03", multiplier=D(50), tick_size=D("0.25"))


def price(usd, sheet, qty, *, kind="sl", side="buy", entry=ENTRY):
    return protective_price(Usd(D(str(usd))), side=side, kind=kind, entry=entry, sheet=sheet, qty=qty)       # type: ignore[arg-type]


# ----------------------------------------------------------------------------------------------------------------------------- the conversion (R4), cases C1 to C3
def test_usd_of_the_position_becomes_points_with_the_multiplier_and_the_contracts_of_the_run():
    assert stop_units(Usd(D(250)), entry=ENTRY, sheet=MNQ, qty=4) == D("31.25")                       # C1: 250 / (2 x 4)
    assert price(250, MNQ, 4) == D("19968.75") and price(300, MNQ, 4, kind="tp") == D("20037.5")
    assert price(250, NQ, 1) == D("19987.5") and price(300, NQ, 1, kind="tp") == D("20015")               # C2: 250 / 20 = 12.5 and 300 / 20 = 15
    assert price(250, ES, 2) == D("19997.5")                                                            # C3: 250 / 100 = 2.5


def test_a_short_flips_the_side_and_the_grid_rounds_the_stop_away_and_the_target_toward_the_entry():
    assert price(250, MNQ, 4, side="sell") == D("20031.25") and price(300, MNQ, 4, kind="tp", side="sell") == D("19962.5")
    # 250 / (50 x 3) = 1.6666: the stop of a long goes to 19998.25 (further away), the target of a long to 20001.75 (closer)
    assert price(250, ES, 3) == D("19998.25") and price(250, ES, 3, kind="tp") == D("20001.5")


def test_the_risk_in_usd_does_not_change_with_the_contracts_and_a_usd_without_contracts_is_refused():
    for qty in (1, 2, 4, 10):
        distance = stop_units(Usd(D(250)), entry=ENTRY, sheet=MNQ, qty=qty)
        assert distance * MNQ.multiplier * qty == D(250)
    for bad in (None, 0):
        with pytest.raises(BadUnit, match="contracts"):
            stop_units(Usd(D(250)), entry=ENTRY, sheet=MNQ, qty=bad)
    with pytest.raises(BadUnit):
        Usd(D(0))


# ----------------------------------------------------------------------------------------------------------------------------- the table of signals (R3)
def cols(n=6, **over):
    base = {c: np.zeros(n, dtype=bool) for c in contract.FLAGS}
    base.update(over)
    return base


CLOSE = np.full(6, 100.0)
ENTER = np.array([0, 1, 0, 0, 0, 0], dtype=bool)
AT_1 = np.array([np.nan, 250.0, np.nan, np.nan, np.nan, np.nan])


def rules(columns):
    return [p.rule for p in contract.build_signals(columns, CLOSE)[1]]


def test_stop_usd_stands_for_the_stop_and_target_usd_is_optional():
    signals, problems = contract.build_signals(cols(entry_long=ENTER, stop_usd=AT_1, target_usd=AT_1 + 50), CLOSE)
    assert problems == [] and signals.stop_usd[1] == 250.0 and signals.target_usd[1] == 300.0 and np.isnan(signals.stop[1])
    assert contract.build_signals(cols(entry_long=ENTER, stop=np.where(ENTER, 99.0, np.nan), stop_usd=np.full(6, np.nan)), CLOSE)[1] == []
    assert rules(cols(entry_long=ENTER)) == ["signals_columns"]                                         # no stop, no stop_usd: the column is missing
    assert rules(cols(entry_long=ENTER, stop=np.full(6, np.nan), stop_usd=np.full(6, np.nan))) == ["signals_stop_missing"]


def test_a_row_with_the_price_and_the_usd_of_the_same_level_or_a_usd_that_is_not_above_zero_is_refused():
    both = cols(entry_long=ENTER, stop=np.where(ENTER, 99.0, np.nan), stop_usd=AT_1)
    assert rules(both) == ["signals_stop_usd_both"]
    assert rules(cols(entry_long=ENTER, stop_usd=np.array([np.nan, 0.0, np.nan, np.nan, np.nan, np.nan]))) == ["signals_stop_usd_value"]
    assert rules(cols(entry_long=ENTER, stop_usd=AT_1, target_usd=np.array([np.nan, -3.0, np.nan, np.nan, np.nan, np.nan]))) == ["signals_target_usd_value"]
    both_target = cols(entry_long=ENTER, stop_usd=AT_1, target=np.where(ENTER, 101.0, np.nan), target_usd=AT_1)
    assert rules(both_target) == ["signals_target_usd_both"]
    for problem in contract.build_signals(both, CLOSE)[1]:
        assert problem.field and problem.fix


def test_the_new_columns_are_part_of_the_comparison_of_signals():
    a, _ = contract.build_signals(cols(entry_long=ENTER, stop_usd=AT_1), CLOSE)
    b, _ = contract.build_signals(cols(entry_long=ENTER, stop_usd=AT_1 + 1), CLOSE)
    assert a.same_as(a) and not a.same_as(b)


# ----------------------------------------------------------------------------------------------------------------------------- the pandas adapter
PARAMS = {"fast": {"default": 9, "min": 3, "max": 30, "step": 1, "type": "int"}}
START = datetime(2025, 3, 3, 14, 0, tzinfo=timezone.utc)


def bars(n=6):
    return [SimpleNamespace(ts=START.replace(minute=i), open=20000, high=20001, low=19999, close=20000, volume=10) for i in range(n)]


def run_pandas(monkeypatch, sheet, *, stop_usd=250.0, target_usd=300.0, side="entry_long", **values):
    def provider(source, params, open_ns, columns, bar_seconds):
        n = len(open_ns)
        out = {c: np.zeros(n, dtype=bool) for c in contract.FLAGS}
        out[side][3] = True
        out["stop_usd"] = np.where(np.arange(n) == 3, stop_usd, np.nan)
        if target_usd:
            out["target_usd"] = np.where(np.arange(n) == 3, target_usd, np.nan)
        return out
    cls = adapter.build_class("u_str001_v1", contract.parse_params(PARAMS), "source", provider)
    strategy = cls(**{**cls.SCHEMA.defaults(), **values})
    monkeypatch.setattr("hokma.backtest.runner.sheet_of", lambda contract_id, on: sheet)
    strategy.init(SimpleNamespace(set_warmup=lambda n: None))
    strategy.prepare(bars(), 300 * 10**9)
    ctx = SimpleNamespace(index=4, position=None, contract_id=sheet.contract_id, as_of=START, series=lambda name: Series(np.full(6, 20000.0), 5))
    return strategy.on_bar(ctx)


def test_the_pandas_adapter_gives_the_sizer_first_and_then_converts_stop_and_target_with_the_symbol(monkeypatch):
    (mnq,) = run_pandas(monkeypatch, MNQ, sizer="fixed_contracts", sizer_n=4)
    assert mnq.size.value == 4 and mnq.sl.value == D("19968.75") and mnq.tp.value == D("20037.5")            # C1
    (nq,) = run_pandas(monkeypatch, NQ, sizer="fixed_contracts", sizer_n=1)
    assert nq.size.value == 1 and nq.sl.value == D("19987.5") and nq.tp.value == D("20015")                  # C2
    (es,) = run_pandas(monkeypatch, ES, sizer="fixed_contracts", sizer_n=2)
    assert es.size.value == 2 and es.sl.value == D("19997.5")                                                  # C3
    (short,) = run_pandas(monkeypatch, MNQ, side="entry_short", sizer_n=4)
    assert short.sl.value == D("20031.25") and short.tp.value == D("19962.5")


def test_a_stop_in_usd_with_the_sizer_fixed_risk_is_refused_with_the_reason(monkeypatch):               # C13
    with pytest.raises(BadStrategy, match="stop_usd needs a sizer that does not read the stop: fixed_contracts or vol_target"):
        run_pandas(monkeypatch, MNQ, sizer="fixed_risk")
    assert USD_NEEDS_SIZER.startswith("stop_usd needs a sizer")


# ----------------------------------------------------------------------------------------------------------------------------- the strategy as code (Usd)
class Plain:
    SCHEMA = ParamSchema(())

    def __init__(self, **values):
        pass

    def init(self, ctx):
        pass

    def on_bar(self, ctx):
        return user_api.long(stop=user_api.Usd(250), target=user_api.Usd(300))


def run_code(monkeypatch, sheet, **values):
    cls = build_adapter("u_str002_v9", Plain, {})
    strategy = cls(**{**cls.SCHEMA.defaults(), **values})
    monkeypatch.setattr("hokma.backtest.runner.sheet_of", lambda contract_id, on: sheet)
    strategy._names = ("open", "high", "low", "close", "volume")
    close = Series(np.full(6, 20000.0), 5)
    ctx = SimpleNamespace(index=5, position=None, contract_id=sheet.contract_id, as_of=START, equity=100000.0, series=lambda name: close)
    return strategy.on_bar(ctx)


def test_the_unit_usd_of_a_strategy_in_code_is_converted_after_the_sizer(monkeypatch):
    (mnq,) = run_code(monkeypatch, MNQ, sizer_n=4)
    assert mnq.size.value == 4 and mnq.sl.value == D("19968.75") and mnq.tp.value == D("20037.5")
    (nq,) = run_code(monkeypatch, NQ, sizer_n=1)
    assert nq.sl.value == D("19987.5") and nq.tp.value == D("20015")
    with pytest.raises(BadStrategy, match="stop_usd needs a sizer"):
        run_code(monkeypatch, MNQ, sizer="fixed_risk")


def test_the_unit_usd_is_in_the_api_of_a_strategy_and_a_decision_accepts_it():
    assert "Usd" in user_api.__all__ and "Usd" in static_check.UNITS and user_api.Usd(250).to_data() == {"type": "usd", "value": 250.0}
    assert user_api.long(stop=user_api.Usd(250)).stop.TYPE == "usd"
    with pytest.raises(ValueError):
        user_api.Usd(0)
    with pytest.raises(ValueError, match="explicit unit"):
        user_api.long(stop=250)


# ----------------------------------------------------------------------------------------------------------------------------- the static check of the size (R8), case C12
@pytest.mark.parametrize("line, rule", [("CONTRACTS = 4", "size_constant"), ("qty = 2", "size_constant"), ("N_CONTRACTS: int = 3", "size_constant"), ("LOTS = 1", "size_constant"),
                                        ("MULTIPLIER = 2", "point_value_literal"), ("point_value = 2.0", "point_value_literal"), ("TICK_VALUE = 0.5", "point_value_literal"),
                                        ("BIG_POINT = 20", "point_value_literal")])
def test_a_size_or_a_point_value_at_module_level_is_a_finding(line, rule):
    (finding,) = static_check.size_findings(f'"""x"""\n{line}\n')
    assert finding.rule == rule and finding.line == 2 and "stop_usd" in finding.message


def test_only_module_level_names_count_and_the_load_check_does_not_include_them():
    inside = 'class A:\n    def f(self):\n        contracts = 4\n        return contracts\n\nOTHER = 1\n'
    assert static_check.size_findings(inside) == [] and static_check.size_findings("def (") == []
    old = '"""x"""\nCONTRACTS = 4\n'
    assert all(f.rule not in ("size_constant", "point_value_literal") for f in static_check.check(old, kind="strategy").findings)       # an approved version keeps loading
