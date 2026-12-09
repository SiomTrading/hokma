"""Hokma 1.7.1 (AddOn 2.0.1): the AddOn lists only the accounts whose connection is connected. What Hokma keeps when the list shrinks or is long."""

from __future__ import annotations

from hokma.broker.nt8_bridge import MAX_ACCOUNTS, Cache


def _listed(*names: str) -> list[dict]:
    return [{"name": n, "connection": "Simulated data feed", "status": "Connected", "currency": "USD"} for n in names]


def _full(cache: Cache, name: str) -> None:
    cache.set_reading(name, {"net_liq": 97_000.0, "cash": 97_000.0}, 1)
    cache.set_positions(name, [])


def test_an_account_that_leaves_the_list_leaves_no_old_data_behind():
    cache = Cache()
    cache.set_accounts(_listed("Sim101", "APEX-1"))
    _full(cache, "Sim101")
    _full(cache, "APEX-1")
    cache.set_accounts(_listed("Sim101"))                                    # the connection of APEX-1 went down: the AddOn lists only Sim101
    assert cache.account_names() == ["Sim101"] and cache.reading("APEX-1") is None
    assert cache.account_ready("Sim101") and not cache.account_ready("APEX-1")
    assert cache.snapshot_complete()                                          # the account that left does not hold the snapshot back


def test_an_account_that_comes_back_starts_without_a_reading_until_its_own_snapshot():
    cache = Cache()
    cache.set_accounts(_listed("Sim101", "APEX-1"))
    _full(cache, "APEX-1")
    cache.set_accounts(_listed("Sim101"))
    cache.set_accounts(_listed("Sim101", "APEX-1"))
    assert cache.reading("APEX-1") is None and not cache.account_ready("APEX-1")


def test_a_list_of_200_accounts_is_taken_whole():
    cache = Cache()
    names = [f"ACC-{i:03d}" for i in range(200)]
    assert MAX_ACCOUNTS >= 200
    assert cache.set_accounts(_listed(*names)) == names
    for n in names:
        _full(cache, n)
    assert cache.snapshot_complete()
