"""The portal side of the NinjaTrader 8 AddOn (hokma.broker.nt8_pass): the sign in, the rotation of the refresh token, the activation once a day, what the portal
can refuse, and that no secret is logged or kept where it should not be."""
from __future__ import annotations

import logging

import pytest
from dbsupport import env  # noqa: F401  (fixture)
from nt8_support import MID, VECTORS, Clock, Portal
from test_broker_schwab_accounts import keys  # noqa: F401  (fixture)

from hokma.broker import nt8_pass
from hokma.broker.nt8_pass import PassService, PortalError
from hokma.core import config

ACT = nt8_pass.ACTIVATION_ENTRY + "." + MID                  # the activation of a machine is kept under its machine id


@pytest.fixture
def setup(keys):
    clock, portal = Clock(), Portal()
    return clock, portal, keys, PassService(transport=portal, store=keys, machine=lambda: MID, clock=clock)


def test_signing_in_keeps_the_refresh_token_in_the_store_asks_for_the_activation_and_never_the_password(setup, caplog):
    caplog.set_level(logging.DEBUG)
    clock, portal, keys, passes = setup
    assert passes.membership() == "no_session"
    passes.login("member@example.com", "secret-pw")
    assert keys.get(nt8_pass.REFRESH_ENTRY) == "refresh-1" and keys.get(ACT) == VECTORS["activation"]["valid"]
    assert passes.membership() == "active"
    assert "secret-pw" not in "\n".join(str(v) for v in keys.items.values()) and "secret-pw" not in caplog.text and "member@example.com" not in caplog.text
    login, ask = portal.calls[0], portal.calls[1]
    assert login[1] == "/api/auth/login" and login[3] == {"email": "member@example.com", "password": "secret-pw"}
    assert ask[1] == "/api/hokma/nt8/activation" and ask[2]["Authorization"] == "Bearer access-1" and ask[3] == {"machineId": MID, "addonVersion": "1.0.0"}


def test_wrong_credentials_are_invalid_credentials_and_nothing_is_saved(setup):
    _clock, portal, keys, passes = setup
    with pytest.raises(PortalError) as raised:
        passes.login("member@example.com", "nope")
    assert raised.value.code == "invalid_credentials" and keys.get(nt8_pass.REFRESH_ENTRY) is None and passes.membership() == "no_session"
    portal.mode = "down"
    with pytest.raises(PortalError) as raised:
        passes.login("member@example.com", "secret-pw")
    assert raised.value.code == "portal_unreachable"


def test_the_refresh_token_is_replaced_at_every_refresh(setup):
    clock, portal, keys, passes = setup
    passes.login("member@example.com", "secret-pw")
    clock.now += 51 * 60                                                                     # the access token of an hour is renewed before it ends
    passes.fetch_activation()
    refresh = [c for c in portal.calls if c[1] == "/api/auth/refresh"]
    assert len(refresh) == 1 and refresh[0][2]["Cookie"] == "refreshToken=refresh-1"
    assert keys.get(nt8_pass.REFRESH_ENTRY) == "refresh-2"                                   # the new one is saved, the old one is dead
    clock.now += 51 * 60
    passes.fetch_activation()
    assert [c[2]["Cookie"] for c in portal.calls if c[1] == "/api/auth/refresh"] == ["refreshToken=refresh-1", "refreshToken=refresh-2"]
    assert keys.get(nt8_pass.REFRESH_ENTRY) == "refresh-3"


def test_a_refresh_the_portal_refuses_ends_the_session(setup):
    clock, portal, keys, passes = setup
    passes.login("member@example.com", "secret-pw")
    portal.cookie = "someone-rotated-it"
    clock.now += 51 * 60
    with pytest.raises(PortalError) as raised:
        passes.fetch_activation()
    assert raised.value.code == "no_session" and keys.get(nt8_pass.REFRESH_ENTRY) is None and passes.membership() == "no_session"


@pytest.mark.parametrize("mode,code,state", [("no_membership", "no_membership", "no_membership"), ("version_blocked", "version_blocked", "active"),
                                             ("revoked", "revoked", "active")])
def test_a_refusal_of_the_portal_deletes_the_activation(setup, mode, code, state):
    clock, portal, keys, passes = setup
    passes.login("member@example.com", "secret-pw")
    assert keys.get(ACT)
    portal.mode = mode
    clock.now += 25 * 3600
    with pytest.raises(PortalError) as raised:
        passes.ensure_activation()
    assert raised.value.code == code and keys.get(ACT) is None and passes.current_activation() is None
    if code == "version_blocked":
        assert raised.value.min_version == "1.2.0" and passes.blocked() == "version_blocked"
    if code == "no_membership":
        assert passes.membership() == "no_membership"


def test_a_portal_that_cannot_give_an_activation_leaves_the_one_in_force_and_raises_when_there_is_none(setup):
    clock, portal, keys, passes = setup
    passes.login("member@example.com", "secret-pw")
    portal.mode = "unavailable"
    clock.now += 25 * 3600
    assert passes.ensure_activation().token == VECTORS["activation"]["valid"]
    passes.logout()
    assert keys.get(nt8_pass.REFRESH_ENTRY) is None and keys.get(ACT) is None and passes.membership() == "no_session"
    with pytest.raises(PortalError) as raised:
        passes.ensure_activation()
    assert raised.value.code == "no_session"


def signed_in_without_membership(setup):
    """A portal session whose account has no Hokma membership: the sign in already made the first ask."""
    clock, portal, keys, passes = setup
    portal.mode = "no_membership"
    passes.login("member@example.com", "secret-pw")
    assert portal.asks == 1 and passes.current_activation() is None
    return clock, portal, passes


@pytest.mark.parametrize("mode,code", [("no_membership", "no_membership"), ("limited", "rate_limited"), ("unavailable", "activation_unavailable"),
                                       ("down", "portal_unreachable")])
def test_without_an_activation_many_calls_make_one_post_per_window_and_the_wait_grows_to_six_hours(setup, mode, code):
    clock, portal, keys, passes = setup
    passes.login("member@example.com", "secret-pw")
    keys.delete(ACT)                                                   # a session and no activation in force
    portal.mode, portal.calls[:] = mode, []

    def posts() -> int:
        return len([c for c in portal.calls if c[1] == "/api/hokma/nt8/activation"]) if mode != "down" else len(portal.calls)

    seen = []
    for expected_wait in (300, 900, 3600, 21600, 21600):
        before = posts()
        for _ in range(25):                                                                  # reconnects, the hourly check, the start of Hokma
            with pytest.raises(PortalError) as raised:
                passes.ensure_activation()
            assert raised.value.code == code
        assert posts() - before == 1                                                         # one post for all of them
        assert passes.next_attempt_at() - clock.now == expected_wait
        seen.append(expected_wait)
        clock.now += expected_wait - 1
        with pytest.raises(PortalError):
            passes.ensure_activation()
        assert posts() - before == 1                                                         # one second before the end: still waiting
        clock.now += 1
    assert seen == [300, 900, 3600, 21600, 21600]


def test_a_success_starts_the_wait_again(setup):
    clock, portal, passes = signed_in_without_membership(setup)
    for _ in range(2):
        clock.now = passes.next_attempt_at()
        with pytest.raises(PortalError):
            passes.ensure_activation()
    assert passes.next_attempt_at() - clock.now == 3600
    portal.mode = "ok"
    clock.now = passes.next_attempt_at()
    assert passes.ensure_activation().token == VECTORS["activation"]["valid"]
    assert passes.next_attempt_at() is None
    portal.mode = "no_membership"
    clock.now += 25 * 3600
    with pytest.raises(PortalError):
        passes.ensure_activation()
    assert passes.next_attempt_at() - clock.now == 300                                       # not 6 hours: the counter was reset


def test_only_the_owner_skips_the_wait_and_that_does_not_make_it_longer(setup):
    clock, portal, passes = signed_in_without_membership(setup)
    asks = portal.asks
    assert passes.retry_now() == "no_membership" and portal.asks == asks + 1                  # the retry button
    assert passes.retry_now() == "no_membership" and portal.asks == asks + 2
    assert passes.next_attempt_at() - clock.now == 300                                       # still the first step
    with pytest.raises(PortalError):
        passes.ensure_activation()
    assert portal.asks == asks + 2                                                           # the AddOn reconnecting does not skip it
    portal.mode = "ok"
    assert passes.retry_now() == "active" and passes.membership() == "active"
    passes.logout()
    portal.mode = "no_membership"
    passes.login("member@example.com", "secret-pw")                                          # signing in is an action of the owner too
    assert portal.asks == asks + 4


def test_retry_after_of_the_portal_is_respected_and_capped(setup):
    clock, portal, passes = signed_in_without_membership(setup)
    portal.mode, portal.retry_after = "limited", "1200"
    clock.now = passes.next_attempt_at()
    with pytest.raises(PortalError):
        passes.ensure_activation()
    assert passes.next_attempt_at() - clock.now == 1200                                       # more than the 15 minutes of the second step
    portal.retry_after = "60"
    clock.now = passes.next_attempt_at()
    with pytest.raises(PortalError):
        passes.ensure_activation()
    assert passes.next_attempt_at() - clock.now == 3600                                       # the step wins when Retry-After is shorter
    portal.retry_after = "999999"
    clock.now = passes.next_attempt_at()
    with pytest.raises(PortalError):
        passes.ensure_activation()
    assert passes.next_attempt_at() - clock.now == 21600


def test_the_wait_remembers_a_refusal_that_switched_the_addon_off(setup):
    clock, portal, passes = signed_in_without_membership(setup)
    portal.mode = "version_blocked"
    clock.now = passes.next_attempt_at()
    with pytest.raises(PortalError):
        passes.ensure_activation()
    asks = portal.asks
    with pytest.raises(PortalError) as raised:
        passes.ensure_activation()                                                           # served from memory, so the AddOn still gets its revoke
    assert raised.value.code == "version_blocked" and raised.value.min_version == "1.2.0" and portal.asks == asks


def test_the_portal_url_defaults_to_production_and_the_variable_changes_it(monkeypatch):
    monkeypatch.delenv("HOKMA_PORTAL_URL", raising=False)
    assert config.portal_url() == "https://portal.siomtrading.com"
    monkeypatch.setenv("HOKMA_PORTAL_URL", "http://127.0.0.1:3000/")
    assert config.portal_url() == "http://127.0.0.1:3000"
    monkeypatch.setenv("HOKMA_PORTAL_URL", "ftp://nope")
    assert config.portal_url() == "https://portal.siomtrading.com"


def test_the_machine_id_is_the_one_an_addon_said_and_each_machine_has_its_own_activation(setup):
    clock, portal, keys, passes = setup
    passes.login("member@example.com", "secret-pw")
    assert keys.get(ACT) == VECTORS["activation"]["valid"]
    other = "e" * 64
    passes.use_machine(other)
    assert passes.machine() == other and passes.machine("a" * 64) == "a" * 64
    assert passes.current_activation() is None and passes.current_activation(MID) is not None        # the activation of another PC is not this one's
    passes.ensure_activation(mid=other)
    assert keys.get(nt8_pass.ACTIVATION_ENTRY + "." + other) and keys.get(ACT)
    passes.logout()
    assert keys.get(ACT) is None and keys.get(nt8_pass.ACTIVATION_ENTRY + "." + other) is None


def test_without_a_machine_nothing_can_be_asked(setup):
    clock, portal, keys, _ = setup
    bare = PassService(transport=portal, store=keys, clock=clock)
    with pytest.raises(PortalError) as raised:
        bare.machine()
    assert raised.value.code == "machine_id_unavailable" and bare.current_activation() is None
