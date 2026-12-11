"""Hokma 1.8.5 (task 3435): the list of the parameters of a strategy in pandas never hits the cap of combinations; only a grid that is asked to run does."""
import pytest

from hokma.backtest.optimize import BadSpace, SearchError
from hokma.factory.pandas_strategy import contract, loader
from hokma.quant.errors import BadInput

PARAMS = {"fast": {"default": 9, "min": 5, "max": 20, "step": 1, "type": "int"}, "slow": {"default": 34, "min": 21, "max": 60, "step": 1, "type": "int"},
          "stop_ticks": {"default": 100, "min": 40, "max": 160, "step": 20, "type": "int"}, "target_ticks": {"default": 200, "min": 80, "max": 320, "step": 40, "type": "int"}}


def defs():
    return loader.read(f"PARAMS = {PARAMS!r}\n\n\ndef generate_signals(df, params):\n    return df\n")[1]


def test_four_parameters_with_16_40_7_and_7_values_list_their_axes_even_though_the_grid_is_over_the_cap():
    found = defs()
    axes = contract.axes_of(found)
    assert [a.name for a in axes] == ["fast", "slow", "stop_ticks", "target_ticks"] and [len(a.values) for a in axes] == [16, 40, 7, 7]
    with pytest.raises((BadInput, BadSpace, SearchError, ValueError)) as err:
        contract.space_of(found)                                                          # 31,360 points: the grid that would run is refused, with its number
    assert "31360" in str(err.value)
    assert contract.space_of(found, ("stop_ticks", "target_ticks")).size == 49            # two axes of the table: a grid that runs
