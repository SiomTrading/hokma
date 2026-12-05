from hokma.broker import management, rules


def test_default_has_one_source():
    assert management.MIN_PROTECTIVE_STOP_PCT == rules.EFFECTIVE_DEFAULTS["min_protective_stop_pct"] == 0.25


def test_absent_to_zero_is_loosening():
    assert rules.loosened_limits({}, {"min_protective_stop_pct": 0}) == ["min_protective_stop_pct"]
    assert rules.loosened_limits(None, {"min_protective_stop_pct": 0.1}) == ["min_protective_stop_pct"]


def test_absent_to_stricter_is_allowed():
    assert rules.loosened_limits({}, {"min_protective_stop_pct": 0.5}) == []
    assert rules.loosened_limits({}, {"min_protective_stop_pct": 0.25}) == []


def test_set_to_null_falls_back_to_default():
    assert rules.loosened_limits({"min_protective_stop_pct": 1.0}, {"min_protective_stop_pct": None}) == ["min_protective_stop_pct"]
    assert rules.loosened_limits({"min_protective_stop_pct": 0.1}, {"min_protective_stop_pct": None}) == []


def test_owner_can_lower_through_confirmed_path():
    # the owner path is the one that confirms a loosening; the list names it so the confirmation is asked
    assert "min_protective_stop_pct" in rules.loosened_limits({"min_protective_stop_pct": 1}, {"min_protective_stop_pct": 0})


def test_other_keys_have_no_default_so_absent_is_off():
    for key in rules.LIMIT_KEYS:
        if key not in rules.EFFECTIVE_DEFAULTS and key in rules.LARGER_IS_STRICTER + rules.SMALLER_IS_STRICTER + rules.NUMERIC_LIMITS:
            assert rules.loosened_limits({}, {key: 1}) == []
