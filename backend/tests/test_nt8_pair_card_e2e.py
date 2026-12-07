"""The pairing of the SiomTrading Futures card from end to end, with no network: the real routes (nt8_pair_api and nt8_api behind a TestClient), the real
bridge on a real local socket and an AddOn simulated in Python. The calls are the ones the card makes, in its order: start, poll the state, read the fingerprint,
confirm WITH that fingerprint, the owner types the code in the AddOn, poll until paired."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from dbsupport import db, env  # noqa: F401  (fixtures)
from desks_support import desks_db  # noqa: F401  (fixture)
from nt8_support import Addon, wait_for
from test_broker_schwab_accounts import connections, keys  # noqa: F401  (fixtures)
from test_nt8_bridge import nt  # noqa: F401  (fixture)

from hokma.broker import nt8_api
from hokma.broker.nt8_bridge import fingerprint
from hokma.broker.nt8_pair_api import router as pair_router
from hokma.rpc.ws import SESSION_TOKEN

AUTH = {"X-Hokma-Token": SESSION_TOKEN}


def test_the_card_pairs_from_start_to_paired(nt):  # noqa: F811
    app = FastAPI()
    app.include_router(nt8_api.router)
    app.include_router(pair_router)
    client = TestClient(app)

    assert client.get("/api/nt8/pair/state", headers=AUTH).json()["state"] == "idle"
    started = client.post("/api/nt8/pair/start", headers=AUTH).json()
    assert started["state"] == "waiting_addon" and len(started["code"]) == 8 and started["expires_in"] > 0
    waiting = client.get("/api/nt8/pair/state", headers=AUTH).json()
    assert waiting["state"] == "waiting_addon" and waiting["code"] == started["code"] and waiting["fingerprint"] is None

    addon = Addon(nt.server.url, now=nt.clock).connect()
    nt.addons.append(addon)
    assert wait_for(lambda: client.get("/api/nt8/pair/state", headers=AUTH).json()["state"] == "confirm")
    shown = client.get("/api/nt8/pair/state", headers=AUTH).json()
    assert shown["fingerprint"] == fingerprint(addon.pub())                       # what the owner compares with the NinjaTrader window

    assert client.post("/api/nt8/pair/confirm", headers=AUTH, json={}).status_code == 400            # the old card posted {}: refused
    assert client.post("/api/nt8/pair/confirm", headers=AUTH, json={"fingerprint": "AAAA-BBBB-CCCC"}).status_code == 409
    assert client.post("/api/nt8/pair/confirm", headers=AUTH, json={"fingerprint": shown["fingerprint"]}).json() == {"status": "ok"}
    assert wait_for(lambda: client.get("/api/nt8/pair/state", headers=AUTH).json()["state"] in ("waiting_proof", "waiting_addon", "confirm"))

    addon.pair_a5(started["code"])                                                # the owner types the code in the NinjaTrader window
    addon.authenticate()
    assert wait_for(lambda: addon.got("ready"))
    assert wait_for(lambda: client.get("/api/nt8/pair/state", headers=AUTH).json()["state"] == "paired")
    final = client.get("/api/nt8/pair/state", headers=AUTH).json()
    assert final["reason"] is None

    status = client.get("/api/nt8/status", headers=AUTH).json()
    assert status["paired"] is True and status["addon"]["connected"] is True
    assert status["platform"] == "via NinjaTrader 8" and status["os"] in ("windows", "macos", "linux")
