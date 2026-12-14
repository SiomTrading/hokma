"""Bug 1326 (1.8.16): Hokma never asks IBKR for a futures contract that ended (Error 200) and never asks NQ as a share. Fixed date: 2026-12-12."""
import asyncio
from datetime import date

import pytest

from hokma.market import symbols
from hokma.market.adapters import ibkr as feed

TODAY = date(2026, 12, 12)


def test_the_march_june_and_september_contracts_of_2026_are_expired_in_december_2026():
    for code in ("/NQH26", "/NQM26", "/NQU26"):
        assert feed.is_expired(feed.future_target(code, TODAY), TODAY), code


def test_the_live_contracts_are_not_expired():
    assert not feed.is_expired(feed.future_target("/NQZ26", TODAY), TODAY)        # the third Friday of December 2026 is the 18th
    assert not feed.is_expired(feed.future_target("/NQH27", TODAY), TODAY)
    assert not feed.is_expired(feed.future_target("/NQ", TODAY), TODAY)           # a root asks for the front contract
    assert feed.is_expired(feed.future_target("/NQZ26", date(2026, 12, 19)), date(2026, 12, 19))


def test_a_one_digit_year_is_the_next_one_that_is_not_over():
    assert feed.future_target("/NQH6", TODAY).spec.expiry == "203603"             # March 2026 ended
    assert feed.future_target("/NQZ6", TODAY).spec.expiry == "202612"
    assert feed.future_target("/NQH7", TODAY).spec.expiry == "202703"
    assert feed.future_target("/NQH26", TODAY).spec.expiry == "202603"            # two digits: that year, and it is expired


def test_nq_is_a_future_never_a_share():
    assert symbols.classify("NQ") == "future" and symbols.to_provider("ibkr", "NQ", "future") == "/NQ"
    assert symbols.classify("AAPL") == "equity"


def test_the_adapter_never_asks_for_an_ended_contract_nor_for_nq_as_a_share():
    from test_ibkr_source import Rig
    from hokma.market.stream import SymbolError

    async def go():
        async with Rig() as rig:                                                    # the fake clock of the rig is 2026-12-10
            await rig.source.subscribe(["/NQH26", "/NQM26", "/NQU26"])
            await rig.until(lambda: len([e for e in rig.events if isinstance(e, SymbolError)]) == 3)
            assert rig.fake.requests("ContractDataRequest") == []                    # nothing was asked of IBKR
            await rig.source.subscribe(["NQ"])
            await asyncio.sleep(0.5)
            asked = [str(m) for m in rig.fake.requests("ContractDataRequest")]
            assert not [a for a in asked if "STK" in a]                              # never NQ as a share
            assert "/NQ" in rig.source._symbols and "NQ" not in rig.source._symbols
    asyncio.run(go())
