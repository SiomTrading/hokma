"""Bug 1334 (1.8.16): a desk with no capital takes the value of the account that the broker reports as the ceiling of an entry; with neither one the order of an
agent is refused with its reason. An order with no price still goes (the broker validates it). Also the routes of the autonomy over HTTP (approve-and-auto,
autonomy, autonomy/ask) that no test touched."""
import pytest
from broker_orders_support import (ACCOUNT, PREVIEW_PATH, account_body, calls, connections, desks_db, env, db, fake, keys, limit, ready, server)  # noqa: F401
from broker_orders_support import preview_body as pb
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hokma.broker import service
from hokma.broker.api import router as broker_router
from hokma.broker.service import BrokerError, Who
from hokma.desks import service as desks
from hokma.rpc.ws import SESSION_TOKEN

AGENT = Who(agent="desk-chief", conversation_id=7, task_id=None)


def _no_capital(ready):
    desks.update_desk(ready.desk_id, {"capital": None}, db=ready.db)
    ready.fake.calls.clear()


def _posts(ready):
    return [c for c in calls(ready.fake, "POST") if not c.path.endswith(PREVIEW_PATH.rsplit("/", 1)[-1])]


def test_a_desk_without_capital_holds_an_entry_to_the_value_of_the_account(ready):
    _no_capital(ready)                                                    # the account of the fixture reports an equity of 217.75
    ready.fake.on("POST", PREVIEW_PATH, pb(value=5000.0))
    with pytest.raises(BrokerError) as raised:
        service.place(ready.desk_id, limit("BUY", 500, "10.00"), "too big", AGENT, db=ready.db)
    assert raised.value.code == "capital" and "217.75" in raised.value.message and _posts(ready) == []
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    assert service.place(ready.desk_id, limit("BUY", 10, "10.00"), "fits", AGENT, db=ready.db)["status"] == "sent"


def test_a_desk_without_capital_and_an_account_that_reports_no_value_refuses_the_order_with_its_reason(ready):
    _no_capital(ready)
    body = account_body()
    body["securitiesAccount"]["currentBalances"].pop("equity", None)
    ready.fake.on("GET", ACCOUNT, body)
    ready.fake.on("POST", PREVIEW_PATH, pb(value=100.0))
    with pytest.raises(BrokerError) as raised:
        service.place(ready.desk_id, limit("BUY", 10, "10.00"), "blind", AGENT, db=ready.db)
    assert raised.value.code == "no_capital_base" and "no capital" in raised.value.message and _posts(ready) == []


def test_an_order_with_no_price_still_goes_on_a_desk_without_capital(ready):
    _no_capital(ready)
    market = {"orderType": "MARKET", "session": "NORMAL", "duration": "DAY", "orderStrategyType": "SINGLE",
              "orderLegCollection": [{"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}]}
    ready.fake.on("POST", PREVIEW_PATH, pb(value=0.0))
    assert service.place(ready.desk_id, market, "no price", AGENT, db=ready.db)["status"] == "sent"


@pytest.fixture
def client(ready):
    app = FastAPI()
    app.include_router(broker_router)
    with TestClient(app) as c:
        c.headers.update({"X-Hokma-Token": SESSION_TOKEN})
        yield c


def test_the_autonomy_routes_need_the_token(client, ready):
    d = ready.desk_id
    for method, url in (("get", f"/api/desks/{d}/autonomy"), ("post", f"/api/desks/{d}/autonomy/ask"), ("post", f"/api/desks/{d}/autonomy/auto"),
                        ("post", f"/api/desks/{d}/orders/pending/1/approve-and-auto")):
        res = getattr(client, method)(url, headers={"X-Hokma-Token": "no"})
        assert res.status_code == 401 and res.json()["detail"]["code"] == "bad_token", url
    assert calls(ready.fake) == [] and not service.asks_owner(ready.desk_id, ready.db)


def test_autonomy_ask_and_auto_switch_the_mode_over_http(client, ready):
    d = ready.desk_id
    assert client.get(f"/api/desks/{d}/autonomy").json()["mode"] == "auto"
    asked = client.post(f"/api/desks/{d}/autonomy/ask")
    assert asked.status_code == 200 and asked.json()["mode"] == "ask" and asked.json()["level"] == 2 and service.asks_owner(d, ready.db)
    back = client.post(f"/api/desks/{d}/autonomy/auto")
    assert back.status_code == 200 and back.json()["mode"] == "auto" and back.json()["level"] == 3 and not service.asks_owner(d, ready.db)


def test_approve_and_auto_approves_the_held_order_and_lets_the_desk_trade_alone(client, ready):
    d = ready.desk_id
    client.post(f"/api/desks/{d}/autonomy/ask")
    held = service.place(d, limit("BUY", 5, "10.00"), "entry", AGENT, db=ready.db)
    assert held["status"] == "needs_owner"
    done = client.post(f"/api/desks/{d}/orders/pending/{held['decision_id']}/approve-and-auto")
    assert done.status_code == 200 and done.json()["autonomy"]["mode"] == "auto" and not service.asks_owner(d, ready.db)
    assert len(_posts(ready)) == 1


def test_approve_and_auto_on_a_decision_that_does_not_exist_is_an_error_not_a_500(client, ready):
    res = client.post(f"/api/desks/{ready.desk_id}/orders/pending/99999/approve-and-auto")
    assert 400 <= res.status_code < 500 and res.json()["detail"]["code"]
