"""NinjaTrader 8 card of the Connections screen (SPEC-041). Only the routes the card needs; the server of the AddOns (their own port, 47651)
lives in `nt8_bridge` and the portal pass in `nt8_pass`. Every route needs the per-boot session token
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
              addon: {connected: bool, version: str | null, outdated: bool},   (connected: at least one NinjaTrader PC is connected now)
              teams: [{id, name, last4, created_at, connected, ip, version, outdated, accounts, account_masks, last_seen}],   one per token
              network: {allow_others, ips, listening, listen_error, port, local_ips, rejected, last_ip, blocked_ips},
              accounts: int,
              last_data_age_s: int | null,
              platform: "via NinjaTrader 8",     (the subtitle of the card, same text as the lists of brokers and accounts)
              os: "windows" | "macos" | "linux"}   (the operating system of this machine)
         `expired`: there is a portal session but no activation in force. `blocked`: the portal switched the AddOn off
         (version_blocked or revoked) or the AddOn version is below the minimum.
    GET  /api/nt8/tokens     ->  {tokens: [{id, name, last4, created_at}]}   the tokens made, never the token itself
    POST /api/nt8/tokens     {name?}  ->  {id, name, last4, created_at, token}   a new token for a NinjaTrader PC. The full token is in THIS answer and nowhere else:
         Hokma keeps only tk and the last four characters. Errors: 400 bad_name, 409 name_taken or too_many, 503 store_unavailable.
    DELETE /api/nt8/tokens/{id}  ->  {status: "ok"}   revokes it: that PC is disconnected at once (close code 4001) and the others go on. 404 when there is none.
    GET  /api/nt8/network    ->  {allow_others, ips, listening, listen_error, port, local_ips, rejected, last_ip, blocked_ips}
    PUT  /api/nt8/network    {allow_others: bool, ips: [str] | str}  ->  the same as GET   Turns "Permitir otros PCs" on or off and sets the IPs; the port listens again at once.
         400 bad_ips when an item is not an IPv4 address.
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

from hokma.broker import nt8_bridge
from hokma.broker.external import PLATFORMS as CONNECTOR_PLATFORMS, mask as mask_account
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

    def addon_status(self) -> dict: ...  # {connected, version, accounts, account_masks, last_data_age_s, teams, outdated, blocked}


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


def _masks(listed: Any) -> list[str]:
    """The accounts the AddOn sent, as the dashboard may see them: four dots and the last four characters. The mask is applied again here, so a full id never leaves the engine."""
    if not isinstance(listed, (list, tuple)):
        return []
    return [mask_account(item) for item in listed if isinstance(item, str) and item]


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
        "teams": raw.get("teams") or [],
        "network": _network(raw),
        "accounts": int(raw.get("accounts") or 0),
        "account_masks": _masks(raw.get("account_masks")),
        "last_data_age_s": int(age) if isinstance(age, (int, float)) and not isinstance(age, bool) else None,
        "platform": CONNECTOR_PLATFORMS["ninjatrader"],
        "os": OS_NAMES.get(sys.platform, "linux"),
    }


def _local_ips() -> list[str]:
    """The IPv4 addresses of this computer that another PC could use (no loopback, no link-local), for the card: "IP de este equipo"."""
    import socket

    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))                       # no packet leaves: it only asks the system which address it would use
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        found.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    unique: list[str] = []
    for ip in found:
        if ip and not ip.startswith(("127.", "169.254.", "0.")) and ip not in unique:
            unique.append(ip)
    return unique


def _network(raw: dict) -> dict:
    return {"allow_others": bool(raw.get("allow_others")), "ips": list(raw.get("ips") or []), "listening": bool(raw.get("listening")), "listen_error": raw.get("listen_error"),
            "port": raw.get("port"), "local_ips": _local_ips(), "rejected": int(raw.get("rejected") or 0), "last_ip": raw.get("last_ip"),
            "blocked_ips": list(raw.get("blocked_ips") or [])}


def _store_error(error: Exception) -> HTTPException:
    log.info("nt8 tokens: the credential store is not available (%s)", type(error).__name__)
    return _fail(503, "store_unavailable", "The system credential store is not available.")


@router.get("/tokens")
async def tokens_list(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    try:
        return {"tokens": await run_in_threadpool(nt8_bridge.get_bridge().tokens.list)}
    except Exception as error:  # noqa: BLE001
        raise _store_error(error) from None


@router.post("/tokens")
async def tokens_create(request: Request, x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    name = body.get("name")
    if name is not None and not isinstance(name, str):
        raise _fail(400, "bad_name", "The name of the computer must be text.")
    try:
        entry, full = await run_in_threadpool(nt8_bridge.get_bridge().tokens.create, name)
    except ValueError as error:
        code = str(error)
        if code == "bad_name":
            raise _fail(400, code, "The name must have 1 to 40 characters.") from None
        raise _fail(409, code, "That name is already used." if code == "name_taken" else "There are too many NinjaTrader computers: revoke one first.") from None
    except Exception as error:  # noqa: BLE001
        raise _store_error(error) from None
    return {**entry, "token": full}


@router.delete("/tokens/{kid}")
async def tokens_revoke(kid: str, x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    try:
        found = await nt8_bridge.get_bridge().revoke(kid)
    except Exception as error:  # noqa: BLE001
        raise _store_error(error) from None
    if not found:
        raise _fail(404, "not_found", "There is no such token.")
    return {"status": "ok"}


@router.get("/network")
async def network_get(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    return _network(nt8_bridge.get_bridge().status())


@router.put("/network")
async def network_put(request: Request, x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    body = await _json(request)
    allow, ips = body.get("allow_others"), body.get("ips", [])
    if not isinstance(allow, bool):
        raise _fail(400, "bad_request", "allow_others must be true or false.")
    bridge = nt8_bridge.get_bridge()
    try:
        await bridge.apply_network(allow, ips)
    except ValueError:
        raise _fail(400, "bad_ips", "Write IPv4 addresses like 192.168.1.20, separated by commas.") from None
    except Exception as error:  # noqa: BLE001
        raise _store_error(error) from None
    return _network(bridge.status())


@router.get("/addon.zip")
def addon_zip(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> FileResponse:
    _guard(x_hokma_token, token)
    if not ASSET_PATH.is_file():
        raise _fail(404, "addon_missing", "The AddOn package is not built in this installation.")
    return FileResponse(ASSET_PATH, media_type="application/zip", filename=DOWNLOAD_NAME)
