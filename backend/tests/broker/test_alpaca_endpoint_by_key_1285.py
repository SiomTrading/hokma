"""SPEC-037 (B2, bug 1285): the Alpaca endpoint comes from the saved key. `PK` is a test account (paper endpoint), `AK` is a live account (real
endpoint); a `paper` flag in the broker config wins. Keys here are fixtures, never real."""
import json
from types import SimpleNamespace

import pytest

from hokma.broker import alpaca
from hokma.broker.external import ConnectorError


def _wire(monkeypatch, key_id):
    seen = {}

    class Client:
        def __init__(self, api_key, secret_key, paper):
            seen.update(api_key=api_key, paper=paper)

    store = SimpleNamespace(get=lambda entry: json.dumps({"key_id": key_id, "secret": "s"}) if key_id else None)
    monkeypatch.setattr("hokma.connections.runtime.get_service", lambda: SimpleNamespace(store=store))
    monkeypatch.setattr(alpaca, "TradingClient", Client)
    return seen


def _broker(config):
    return SimpleNamespace(row=SimpleNamespace(config=config))


def test_a_pk_key_uses_the_paper_endpoint_and_an_ak_key_the_real_one(monkeypatch):
    seen = _wire(monkeypatch, "PKTESTFIXTURE0001")
    alpaca._default_client(_broker({}))
    assert seen["paper"] is True
    seen = _wire(monkeypatch, "AKTESTFIXTURE0001")
    alpaca._default_client(_broker({}))
    assert seen["paper"] is False


def test_an_explicit_paper_flag_in_the_config_wins_over_the_prefix(monkeypatch):
    seen = _wire(monkeypatch, "AKTESTFIXTURE0001")
    alpaca._default_client(_broker({"paper": True}))
    assert seen["paper"] is True
    seen = _wire(monkeypatch, "PKTESTFIXTURE0001")
    alpaca._default_client(_broker({"paper": False}))
    assert seen["paper"] is False


def test_a_key_with_no_known_prefix_never_reaches_a_live_account_by_guess():
    assert alpaca.is_paper_key("XX123") is True and alpaca.is_paper_key(None) is True
    assert alpaca.is_paper_key("ak123") is False


def test_no_saved_key_is_still_the_no_keys_error(monkeypatch):
    _wire(monkeypatch, None)
    with pytest.raises(ConnectorError):
        alpaca._default_client(_broker({}))
