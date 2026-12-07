"""NinjaTrader 8 card of the Connections screen (SPEC-038 point 5). Only the routes the card needs; the handshake with
the AddOn lives in `nt8_bridge` and the portal pass in `nt8_pass`. Every route needs the per-boot session token
(`X-Hokma-Token` or `?token=`), like the rest of the API.

    POST /api/nt8/portal/login   {email, password}  ->  {status: "ok"}
         Errors: {"detail": {"code", "message"}} with code `invalid_credentials` (403, never 401: the dashboard treats 401 as an expired Hokma session), `portal_unreachable` (502),
         `rate_limited` (429), `bad_request` (400/413). The password is never logged, echoed or stored.
    POST /api/nt8/portal/logout                      ->  {status: "ok"}
    POST /api/nt8/portal/retry                       ->  {status: "active" | "no_membership" | "no_session" | "portal_unreachable" | ...}
         The owner asks for a new activation now: the only way, besides signing in, to skip the wait that follows a failed ask (5 min, 15 min, 1 h, 6 h).
    GET  /api/nt8/status
         ->  {membership: "active" | "expired" | "no_membership" | "no_session" | "blocked",
              activation_expires_at: ISO-8601 UTC str | null,   (end of the saved activation, no call to the portal)
              next_attempt_at: ISO-8601 UTC str | null,   (when the portal may be asked again after a failed ask; only with `no_membership` or `expired`)
              addon: {connected: bool, version: str | null, outdated: bool},
              paired: bool,
              accounts: int,
              last_data_age_s: int | null,
              platform: "via NinjaTrader 8",     (the subtitle of the card, same text as the lists of brokers and accounts)
              os: "windows" | "macos" | "linux"}   (the operating system of this machine)
         `expired`: there is a portal session but no activation in force. `blocked`: the portal switched the AddOn off
         (version_blocked or revoked) or the AddOn version is below the minimum. The pairing has its own routes (nt8_pair_api).
    GET  /api/nt8/addon.zip   the packaged AddOn (404 {"code": "addon_missing"} when the asset is not built)

The two collaborators are reached through the narrow `PassService` and `BridgeService` protocols below, so this file
does not depend on their internals.
"""
import inspect
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from hokma.broker.external import PLATFORMS as CONNECTOR_PLATFORMS
from hokma.core.origin import token_matches
from hokma.market.cache import RateLimiter
from hokma.rpc.ws import SESSION_TOKEN

log = logging.getLogger("hokma.nt8")
router = APIRouter(prefix="/api/nt8")

ASSET_PATH = Path(__file__).resolve().parent / "nt8_assets" / "Hokma-NT8-AddOn.zip"
DOWNLOAD_NAME = "Hokma-NT8-AddOn.zip"
MAX_BODY_BYTES = 4096
MEMBERSHIP_STATES = ("active", "no_membership", "no_session")
OS_NAMES = {"win32": "windows", "darwin": "macos"}

_logins = RateLimiter(limit=10, window=60.0)


class PassService(Protocol):
    """What the card needs from `hokma.broker.nt8_pass`. Either sync or async functions are accepted."""

    def login(self, email: str, password: str) -> Any: ...

    def logout(self) -> Any: ...

    def membership(self) -> str: ...  # "active" | "no_membership" | "no_session"

    # Optional, read through `getattr` so a collaborator without them still works:
    #   has_session() -> bool                       a portal session is saved
    #   current_activation() -> object with `exp` (epoch seconds) | None   the activation in force; makes no call


class BridgeService(Protocol):
    """What the card needs from `hokma.broker.nt8_bridge`."""

    def addon_status(self) -> dict: ...  # {connected, version, accounts, last_data_age_s, pairing, outdated, blocked}


def _pass() -> PassService:
    from hokma.broker import nt8_pass

    return nt8_pass  # type: ignore[return-value]


def _bridge() -> BridgeService:
    from hokma.broker import nt8_bridge

    return nt8_bridge  # type: ignore[return-value]


def _fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _guard(header_token: str, query_token: str) -> None:
    if not token_matches(header_token or query_token, SESSION_TOKEN):
        raise _fail(401, "unauthorized", "unauthorized")


async def _call(function, *args):
    """Async functions run on the loop; plain ones in a worker thread, because the portal calls block on the network."""
    if inspect.iscoroutinefunction(function):
        return await function(*args)
    result = await run_in_threadpool(function, *args)
    if inspect.isawaitable(result):
        result = await result
    return result


async def _json(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise _fail(413, "bad_request", "Request too large.")
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise _fail(400, "bad_request", "Invalid request.") from None
    if not isinstance(body, dict):
        raise _fail(400, "bad_request", "Invalid request.")
    return body


@router.post("/portal/login")
async def portal_login(
    request: Request, x_hokma_token: str = Header(default=""), token: str = Query(default="")
) -> dict:
    _guard(x_hokma_token, token)
    if not _logins.allow():
        raise _fail(429, "rate_limited", "Too many sign-in attempts. Try again in a minute.")
    body = await _json(request)
    email, password = body.get("email"), body.get("password")
    if not isinstance(email, str) or not isinstance(password, str) or not email.strip() or not password:
        raise _fail(400, "bad_request", "Email and password are required.")
    try:
        await _call(_pass().login, email.strip(), password)
    except HTTPException:
        raise
    except Exception as error:  # the message of the portal error is never logged: it can quote the request
        code = str(getattr(error, "code", "") or "")
        log.info("nt8 portal login failed: %s", code or type(error).__name__)
        if code == "invalid_credentials":
            raise _fail(403, code, "The portal did not accept that email and password.") from None
        if code == "rate_limited":
            raise _fail(429, code, "The portal asked to wait before trying again.") from None
        raise _fail(502, "portal_unreachable", "Could not reach the SiomTrading portal.") from None
    return {"status": "ok"}


@router.post("/portal/retry")
async def portal_retry(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    function = getattr(_pass(), "retry_now", None)
    if function is None:
        raise _fail(501, "unsupported", "Retry is not available.")
    try:
        result = await _call(function)
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001  (only the code of a portal error is kept)
        log.info("nt8 portal retry failed: %s", str(getattr(error, "code", "") or type(error).__name__)[:32])
        raise _fail(502, "portal_unreachable", "Could not reach the SiomTrading portal.") from None
    return {"status": result if isinstance(result, str) else "ok"}


@router.post("/portal/logout")
async def portal_logout(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    await _call(_pass().logout)
    return {"status": "ok"}


async def _optional(name: str, default: Any = None) -> Any:
    """A read the pass service may not offer: it is asked without making any call to the portal."""
    service = _pass()
    function = getattr(service, name, None)
    if function is None:
        function = getattr(getattr(service, "service", lambda: None)(), name, None)
    if function is None:
        return default
    try:
        return await _call(function)
    except Exception:  # noqa: BLE001  (a failed optional read never breaks the card)
        return default


def _iso(epoch: Any) -> str | None:
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool) or epoch <= 0:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@router.get("/status")
async def status(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    membership = await _call(_pass().membership)
    if membership not in MEMBERSHIP_STATES:
        membership = "no_session"
    raw = await _call(_bridge().addon_status) or {}
    activation = await _optional("current_activation")
    expires = getattr(activation, "exp", None)
    if membership == "no_session" and await _optional("has_session", False):
        membership = "expired"  # signed in to the portal, but no activation in force
    outdated = bool(raw.get("outdated"))
    if raw.get("blocked") or outdated:
        membership = "blocked"
    next_attempt = await _optional("next_attempt_at") if membership in ("no_membership", "expired") else None
    age = raw.get("last_data_age_s")
    version = raw.get("version")
    return {
        "membership": membership,
        "activation_expires_at": _iso(expires) if membership == "active" else None,
        "next_attempt_at": _iso(next_attempt),
        "addon": {"connected": bool(raw.get("connected")), "version": str(version) if version else None, "outdated": outdated},
        "paired": raw.get("pairing") == "paired",
        "accounts": int(raw.get("accounts") or 0),
        "last_data_age_s": int(age) if isinstance(age, (int, float)) and not isinstance(age, bool) else None,
        "platform": CONNECTOR_PLATFORMS["ninjatrader"],
        "os": OS_NAMES.get(sys.platform, "linux"),
    }


@router.get("/addon.zip")
def addon_zip(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> FileResponse:
    _guard(x_hokma_token, token)
    if not ASSET_PATH.is_file():
        raise _fail(404, "addon_missing", "The AddOn package is not built in this installation.")
    return FileResponse(ASSET_PATH, media_type="application/zip", filename=DOWNLOAD_NAME)
