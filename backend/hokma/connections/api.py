"""Connections: the only place where data providers are configured. Every route needs the per-boot session token
(`X-Hokma-Token` or `?token=`) and the same Host and Origin guard as the rest of the API, so no agent can reach it.

    GET    /api/connections                  {connections[], groups{asset_class: [id]}, uses{use: [id]}, store_available}
    PUT    /api/connections/{id}/key         {key} or {key_id, secret}  ->  {id, key_state}   (never echoes the key)
    DELETE /api/connections/{id}/key         ->  {id, key_state}
    PUT    /api/connections/{id}/enabled     {enabled}  ->  the card
    PUT    /api/connections/priority         {asset_class (any use: equity, bars, options, future, crypto, forex, news), order[]}
                                             ->  {groups, uses}
    POST   /api/connections/{id}/test        ->  {ok, state, data_state, latency_ms, symbol, first_data, error_code, message}
    POST   /api/connections/{id}/add         key fields or {}  ->  {added, card, test}   (a failed test undoes the key)
    POST   /api/connections/{id}/remove      {}  ->  the card
    POST   /api/connections/schwab/login/start    {}  ->  {auth_url}
    POST   /api/connections/schwab/login/open     {url}  ->  {opened}
    POST   /api/connections/schwab/login/finish   {redirect_url}  ->  {card, test}   (10 per minute)
    GET    /api/connections/schwab/account         ->  the "View account" panel, plus `orders_enabled`
    GET    /api/connections/ibkr/gateway           ->  {status, mode, account_mask, install{state, error_code}}
    POST   /api/connections/ibkr/gateway/install   {}  ->  {install{state, error_code}}   (the download goes on in the background)
    POST   /api/connections/ibkr/gateway/open      {}  ->  {opened}
    PUT    /api/connections/ibkr/login             {username, account}  ->  {account_mask}   (the only thing that comes back)
    PUT    /api/connections/ibkr/mode              {mode: paper|live, confirm}  ->  {mode, orders_enabled}
    GET    /api/connections/ibkr/account           ->  the "View account" panel of IBKR, plus `orders_enabled`
    (add, test and remove of IBKR are the generic routes above; its test also answers `price` and `at`, the first quote)

Errors are `{"detail": {"code", "message"}}` with a `connections.*` catalog code. The body of a key request is read by
hand, so no validation message can ever repeat the key.
"""
import asyncio
import json
import logging

from fastapi import APIRouter, Header, HTTPException, Query, Request

from hokma.connections import runtime
from hokma.connections.service import IBKR_ID, ServiceError
from hokma.core.origin import token_matches
from hokma.i18n import t
from hokma.market.cache import RateLimiter
from hokma.market.messages import CONNECTION_CODES, connection_message
from hokma.schwab.http import NOT_CONNECTED, SchwabError
from hokma.status import mcp_auth
from hokma.status.extensions_service import ServiceError as ExtensionsError
from hokma.rpc.ws import SESSION_TOKEN

log = logging.getLogger("hokma.connections")
router = APIRouter(prefix="/api/connections")

MAX_BODY_BYTES = 2048
_tests = RateLimiter(limit=20, window=60.0)
_finishes = RateLimiter(limit=10, window=60.0)
_installs = RateLimiter(limit=6, window=60.0)
MAX_URL_CHARS = 1500


def _fail(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": connection_message(code)})


def _guard(header_token: str, query_token: str) -> None:
    if not token_matches(header_token or query_token, SESSION_TOKEN):
        raise HTTPException(status_code=401, detail={"code": "unauthorized", "message": "unauthorized"})


async def _json(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise _fail(413, "connections.bad_request")
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise _fail(400, "connections.bad_request") from None
    if not isinstance(body, dict):
        raise _fail(400, "connections.bad_request")
    return body


def _service_error(error: ServiceError) -> HTTPException:
    return _fail(error.status, error.code)


def _schwab_error(error: SchwabError) -> HTTPException:
    """A `SchwabError` as `{"detail": {"code", "message"}}`. `connections.*` codes keep their text; a Schwab call that
    found no session says `connections.no_login`; any other `schwab.err.*` keeps its own catalog text."""
    code = "connections.no_login" if error.code == NOT_CONNECTED else error.code
    status = 409 if error.code == NOT_CONNECTED else error.status
    if code in CONNECTION_CODES:
        return _fail(status, code)
    try:
        message = t(code)
    except Exception:                                    # noqa: BLE001  (a code with placeholders or without text)
        message = connection_message("connections.unreachable")
    return HTTPException(status_code=status, detail={"code": code, "message": message})


async def _listing() -> dict:
    hub = await runtime.prepare()
    service = runtime.get_service()
    # In a thread: the Schwab card asks the sign-in module, which may read the system store.
    return {"connections": await asyncio.to_thread(hub.cards), "groups": hub.groups(), "uses": hub.uses(),
            "data_source": service.data_source(),
            "store_available": await asyncio.to_thread(service.store_available)}


@router.get("", summary="The provider cards")
async def list_connections(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    return await _listing()


@router.put("/data-source", summary="The broker that gives the live data (SPEC-016 3.6)")
async def set_data_source(request: Request, x_hokma_token: str = Header(default=""),
                          token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    provider = body.get("provider")
    if not isinstance(provider, str):
        raise _fail(422, "connections.bad_data_source")
    try:
        runtime.get_service().set_data_source(provider)
    except ServiceError as error:
        raise _service_error(error) from None
    hub = await runtime.prepare()
    for other in hub.catalog.providers:                  # the open charts and chains get the snapshot of the new source
        if hub.catalog.providers[other].role is not None:
            await hub.refresh(other, cascade=False)
    return {"data_source": provider}


@router.put("/priority", summary="Order of the providers of one asset class")
async def set_priority(request: Request, x_hokma_token: str = Header(default=""),
                       token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    order = body.get("order")
    if not isinstance(order, list) or not all(isinstance(x, str) for x in order) or not isinstance(
            body.get("asset_class"), str):
        raise _fail(422, "connections.bad_priority")
    try:
        runtime.get_service().set_priority(body["asset_class"], order)
    except ServiceError as error:
        raise _service_error(error) from None
    hub = await runtime.prepare()
    return {"groups": hub.groups(), "uses": hub.uses()}


@router.put("/mcp-servers/{name}/key",
            summary="Save the personal key of a remote MCP server (checked first, kept only in the credential store)")
async def put_mcp_server_key(name: str, request: Request, x_hokma_token: str = Header(default=""),
                             token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    key = (await _json(request)).get("key")
    if not isinstance(key, str) or not 1 <= len(key) <= 600:
        raise _fail(400, "connections.bad_request")
    try:
        return await asyncio.to_thread(mcp_auth.set_key, name, key)
    except ExtensionsError as error:
        raise HTTPException(status_code=error.status, detail=error.message) from None


@router.put("/{provider_id}/key", summary="Save the key in the system credential store")
async def put_key(provider_id: str, request: Request, x_hokma_token: str = Header(default=""),
                  token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    hub = await runtime.prepare()
    service = runtime.get_service()
    try:
        await asyncio.to_thread(service.put_key, provider_id, body)
    except ServiceError as error:
        raise _service_error(error) from None
    hub.forget_error(provider_id)
    await hub.refresh(provider_id, restart=True)
    return {"id": provider_id, "key_state": "saved"}


@router.delete("/{provider_id}/key", summary="Remove the key from the system credential store")
async def delete_key(provider_id: str, x_hokma_token: str = Header(default=""),
                     token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    hub = await runtime.prepare()
    try:
        await asyncio.to_thread(runtime.get_service().delete_key, provider_id)
    except ServiceError as error:
        raise _service_error(error) from None
    hub.forget_error(provider_id)
    await hub.refresh(provider_id, restart=True)
    return {"id": provider_id, "key_state": "missing"}


@router.put("/{provider_id}/enabled", summary="Switch a provider on or off")
async def put_enabled(provider_id: str, request: Request, x_hokma_token: str = Header(default=""),
                      token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    if not isinstance(body.get("enabled"), bool):
        raise _fail(422, "connections.bad_request")
    hub = await runtime.prepare()
    try:
        runtime.get_service().set_enabled(provider_id, body["enabled"])
    except ServiceError as error:
        raise _service_error(error) from None
    hub.forget_error(provider_id)
    await hub.refresh(provider_id)
    if provider_id == IBKR_ID and not body["enabled"]:
        await _stop_ibkr()
    return await asyncio.to_thread(hub.card, provider_id)


@router.post("/{provider_id}/test", summary="Open the stream and wait for the first message")
async def test_connection(provider_id: str, x_hokma_token: str = Header(default=""),
                          token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    if runtime.get_service().catalog.get(provider_id) is None:
        raise _fail(404, "connections.unknown_provider")
    if not _tests.allow():
        raise _fail(429, "connections.rate_limited")
    hub = await runtime.prepare()
    if provider_id == IBKR_ID:
        _apply_ibkr_mode()
    log.info("connection test for %s", provider_id)
    return await hub.test_provider(provider_id)


@router.post("/{provider_id}/add", summary="Save the key, switch the provider on and test it, all or nothing")
async def add_connection(provider_id: str, request: Request, x_hokma_token: str = Header(default=""),
                         token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    service = runtime.get_service()
    try:
        service.spec(provider_id)
    except ServiceError as error:
        raise _service_error(error) from None
    if not _tests.allow():
        raise _fail(429, "connections.rate_limited")
    hub = await runtime.prepare()
    if provider_id == IBKR_ID:
        _apply_ibkr_mode()
    loop = asyncio.get_running_loop()

    async def probe() -> dict:
        hub.forget_error(provider_id)
        await hub.refresh(provider_id, restart=True)          # the new key, not the connection the old one opened
        return await hub.test_provider(provider_id)

    def tester() -> dict:
        return asyncio.run_coroutine_threadsafe(probe(), loop).result()

    log.info("add %s", provider_id)
    try:
        result = await asyncio.to_thread(service.add, provider_id, body, tester)
    except ServiceError as error:
        raise _service_error(error) from None
    if not result["added"]:
        hub.forget_error(provider_id)
    await hub.refresh(provider_id, restart=not result["added"])  # a failed add reconnects with the key that stays
    card = await asyncio.to_thread(hub.card, provider_id)
    return {"added": result["added"], "card": card, "test": result["test"]}


@router.post("/{provider_id}/remove", summary="Forget the provider: its key, and for Schwab its session")
async def remove_connection(provider_id: str, request: Request, x_hokma_token: str = Header(default=""),
                            token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    await _json(request)
    hub = await runtime.prepare()
    try:
        await asyncio.to_thread(runtime.get_service().remove, provider_id)
    except ServiceError as error:
        raise _service_error(error) from None
    hub.forget_error(provider_id)
    await hub.refresh(provider_id, restart=True)
    if provider_id == IBKR_ID:
        await _stop_ibkr()
    return await asyncio.to_thread(hub.card, provider_id)


# ------------------------------------------------------------------ Schwab sign-in (5.3) and account (5.7)


def _text(body: dict, name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_URL_CHARS:
        raise _fail(422, "connections.schwab_url")
    return value.strip()


@router.post("/schwab/login/start", summary="The Schwab sign-in address")
async def schwab_login_start(request: Request, x_hokma_token: str = Header(default=""),
                             token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    await _json(request)
    await runtime.prepare()
    if not runtime.get_service().has_key("schwab"):
        raise _fail(409, "connections.no_key")
    from hokma.schwab import auth

    try:
        started = await asyncio.to_thread(auth.start_login)
    except SchwabError as error:
        raise _schwab_error(error) from None
    return {"auth_url": started["auth_url"]}


@router.post("/schwab/login/open", summary="Open the sign-in address in the browser of this computer")
async def schwab_login_open(request: Request, x_hokma_token: str = Header(default=""),
                            token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    url = _text(await _json(request), "url")
    from hokma.schwab import auth

    try:
        opened = await asyncio.to_thread(auth.open_login_in_browser, url)
    except SchwabError as error:
        raise _schwab_error(error) from None
    return {"opened": bool(opened)}


@router.post("/schwab/login/finish", summary="Finish the sign-in with the address Schwab sent the browser to")
async def schwab_login_finish(request: Request, x_hokma_token: str = Header(default=""),
                              token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    if not _finishes.allow():
        raise _fail(429, "connections.rate_limited")
    redirect_url = _text(await _json(request), "redirect_url")
    hub = await runtime.prepare()
    from hokma.schwab import auth

    try:
        finished = await asyncio.to_thread(auth.finish_login, redirect_url)
    except SchwabError as error:
        raise _schwab_error(error) from None
    test = finished.get("test", {})
    if test.get("ok"):
        await asyncio.to_thread(runtime.get_service().mark_added, "schwab")   # idempotent: `finish_login` did it already
    hub.forget_error("schwab")
    await hub.refresh("schwab")
    return {"card": await asyncio.to_thread(hub.card, "schwab"), "test": test}


@router.get("/schwab/account", summary="The View account panel: accounts, balances, positions and open orders")
async def schwab_account(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    from hokma.broker import service as broker_service
    from hokma.schwab import accounts

    try:
        data = await asyncio.to_thread(accounts.panel_data)
    except SchwabError as error:
        raise _schwab_error(error) from None
    try:
        data["orders_enabled"] = await asyncio.to_thread(broker_service.schwab_orders_enabled)
    except Exception as exc:                              # noqa: BLE001  (the switch is read only: off when it cannot be read)
        log.warning("the orders switch of Schwab could not be read: %s", type(exc).__name__)
        data["orders_enabled"] = False
    return data


# ------------------------------------------------------------------ Interactive Brokers: IB Gateway, login, mode and account (SPEC-042 P8)


def _apply_ibkr_mode() -> None:
    """The one IBKR session follows the mode saved in `connections.json`. Called in the event loop (the session is not thread safe)."""
    try:
        from hokma.broker.ibkr import session as ibkr_session

        ibkr_session.get_session().set_mode(runtime.get_service().ibkr_mode())
    except Exception as exc:                              # noqa: BLE001  (a session that cannot be built has nothing to apply)
        log.warning("the IBKR session did not take the saved mode: %s", type(exc).__name__)


async def _stop_ibkr() -> None:
    """IBKR was switched off or removed: the one session closes its link to IB Gateway (nothing reconnects it until someone adds IBKR again)."""
    try:
        from hokma.broker.ibkr import session as ibkr_session

        await ibkr_session.get_session().stop()
    except Exception as exc:                              # noqa: BLE001  (a session that cannot be built has nothing to stop)
        log.warning("the IBKR session did not stop: %s", type(exc).__name__)


def _gateway_error(error) -> HTTPException:
    return _fail({"connections.ibkr_not_installed": 409, "connections.ibkr_download_failed": 502}.get(error.code, 500), error.code)


def _install_card(gateway) -> dict:
    return {"state": gateway.install_state, "error_code": gateway.install_code}


def _ibkr_orders_enabled() -> bool:
    from hokma.broker import service as broker_service
    from hokma.db import get_database

    with get_database().read() as u:
        return any(broker_service.orders_enabled(r) for r in u.broker.list_brokers() if r.kind == IBKR_ID)


async def _orders_switch() -> bool:
    try:
        return await asyncio.to_thread(_ibkr_orders_enabled)
    except Exception as exc:                              # noqa: BLE001  (the switch is read only: off when it cannot be read)
        log.warning("the orders switch of IBKR could not be read: %s", type(exc).__name__)
        return False


@router.get("/ibkr/gateway", summary="IB Gateway on this computer: its state, the mode and the mask of the saved account")
async def ibkr_gateway(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    await runtime.prepare()
    from hokma.broker.ibkr import session as ibkr_session
    from hokma.broker.ibkr.gateway import get_gateway

    service, gateway, session = runtime.get_service(), get_gateway(), ibkr_session.get_session()
    gateway.watch(session)
    mode = service.ibkr_mode()
    status = await asyncio.to_thread(gateway.status, mode, session)
    return {"status": status, "mode": mode, "account_mask": await asyncio.to_thread(service.ibkr_mask),
            "install": _install_card(gateway)}


@router.post("/ibkr/gateway/install", summary="Download the official IB Gateway installer and open it")
async def ibkr_gateway_install(request: Request, x_hokma_token: str = Header(default=""),
                               token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    await _json(request)
    if not _installs.allow():
        raise _fail(429, "connections.rate_limited")
    from hokma.broker.ibkr.gateway import get_gateway

    gateway = get_gateway()
    gateway.start_install()
    return {"install": _install_card(gateway)}


@router.post("/ibkr/gateway/open", summary="Open IB Gateway (the password and the phone approval are typed in its own window)")
async def ibkr_gateway_open(request: Request, x_hokma_token: str = Header(default=""),
                            token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    await _json(request)
    from hokma.broker.ibkr.gateway import GatewayError, get_gateway

    try:
        return {"opened": await asyncio.to_thread(get_gateway().open)}
    except GatewayError as error:
        raise _gateway_error(error) from None


@router.put("/ibkr/login", summary="Save the IBKR username and account number in the credential store (only the mask comes back)")
async def ibkr_login(request: Request, x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    await runtime.prepare()
    try:
        mask = await asyncio.to_thread(runtime.get_service().put_ibkr_login, body.get("username"), body.get("account"))
    except ServiceError as error:
        raise _service_error(error) from None
    return {"account_mask": mask}


@router.put("/ibkr/mode", summary="Paper (port 4002) or Live (port 4001); Live needs confirm and does not touch the orders switch")
async def ibkr_mode(request: Request, x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    await runtime.prepare()
    service = runtime.get_service()
    try:
        done = await asyncio.to_thread(service.set_ibkr_mode, body.get("mode"), body.get("confirm"))
    except ServiceError as error:
        raise _service_error(error) from None
    _apply_ibkr_mode()
    return {"mode": done["mode"], "orders_enabled": await _orders_switch()}


def _number(value) -> float | None:
    return None if value is None else float(value)


def _ibkr_position(item) -> dict:
    spec = item.spec
    return {"symbol": spec.symbol, "kind": spec.kind, "expiry": spec.expiry, "strike": spec.strike, "right": spec.right,
            "quantity": _number(item.position), "average_cost": _number(item.average_cost), "market_price": _number(item.market_price),
            "market_value": _number(item.market_value), "unrealized_pnl": _number(item.unrealized_pnl),
            "realized_pnl": _number(item.realized_pnl)}


IBKR_CLOSED_STATUSES = frozenset({"Filled", "Cancelled", "ApiCancelled", "Inactive"})


def _ibkr_order(item) -> dict:
    return {"order_id": item.order_id, "symbol": item.spec.symbol, "kind": item.spec.kind, "action": item.action,
            "quantity": _number(item.quantity), "order_type": item.order_type, "limit_price": _number(item.limit_price),
            "stop_price": _number(item.stop_price), "tif": item.tif, "status": item.status, "filled": _number(item.filled),
            "remaining": _number(item.remaining)}


@router.get("/ibkr/account", summary="The View account panel of IBKR: accounts, balances, positions and open orders")
async def ibkr_account(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    await runtime.prepare()
    from datetime import datetime, timezone

    from hokma.broker import external
    from hokma.broker.ibkr import session as ibkr_session

    service, session = runtime.get_service(), ibkr_session.get_session()
    if not session.is_live:
        code = session.status.code
        raise _fail(409, code if code in CONNECTION_CODES and code.startswith("connections.ibkr_") else "connections.ibkr_gateway_closed")
    managed = session.managed_accounts()                  # identifiers: they stay in this function, the panel gets the mask and A1, A2...
    saved = await asyncio.to_thread(service.ibkr_account)
    chosen = saved if saved in managed else (managed[0] if managed else None)
    if chosen is not None and not session.account_values(chosen):
        session.watch_account(chosen)                     # the stream fills the cache; this only waits for its first snapshot
        for _ in range(30):
            if session.account_values(chosen):
                break
            await asyncio.sleep(0.1)
    accounts_out = []
    for n, identifier in enumerate(managed):
        item = {"account_ref": f"A{n + 1}", "mask": external.mask(identifier), "balances": None, "positions": None, "orders": None}
        if identifier == chosen:
            item["balances"] = {"net_liquidation": _number(session.account_value(identifier, "NetLiquidation")),
                                "total_cash": _number(session.account_value(identifier, "TotalCashValue")),
                                "buying_power": _number(session.account_value(identifier, "BuyingPower")),
                                "available_funds": _number(session.account_value(identifier, "AvailableFunds"))}
            item["positions"] = [_ibkr_position(p) for p in session.positions(identifier)]
            item["orders"] = [_ibkr_order(o) for o in session.orders()
                              if o.account in (None, identifier) and o.status not in IBKR_CLOSED_STATUSES]
        accounts_out.append(item)
    return {"as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": service.ibkr_mode(),
            "accounts": accounts_out, "orders_enabled": await _orders_switch()}
