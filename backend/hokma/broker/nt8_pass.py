"""The portal side of the NinjaTrader 8 AddOn (SPEC-038, wire contract v2 in nt8-addon/PROTOCOL.md): who this computer is, the session of the SiomTrading
portal, the activation that proves a Hokma membership, and the pair that ties this Hokma to its AddOn.

* `machine_id`: hex SHA-256 of the MachineGuid of Windows followed by the SID of the current user. `machine_id_from` is the pure part.
* The portal session: `POST /api/auth/login` with the email and password of the portal (the password is never saved). The portal answers with an access
  token (JSON) and a refresh token (cookie `refreshToken`). The refresh token is kept in the credential store (entry `hokma.nt8.portal_refresh`) and is
  replaced at every `POST /api/auth/refresh`, which rotates it.
* The activation: `POST /api/hokma/nt8/activation` with the access token and `{machineId, addonVersion}`. A member gets a JWT (RS256, signed by the portal,
  valid up to 7 days) that the AddOn checks with the public key it carries. Hokma asks for it at most ONCE A DAY and keeps the current one in the
  credential store (entry `hokma.nt8.activation`): if the portal does not answer, the one in force keeps serving. The portal can refuse with
  `version_blocked` or `revoked`: then the saved activation is deleted and the AddOn is told to stop (`revoke`).
* The pair: the secret that only this Hokma and its AddOn share, made once by `pair` in the bridge and kept in the credential store (entry
  `hokma.nt8.pair.<machine id>`, JSON).

Nothing here logs a token, an activation, a pair key, a password or an email. Blocking: call it from a thread, or use the `*_async` versions from the event loop (they run the
same code in a worker thread). The HTTP client is injectable (`transport`)."""
from __future__ import annotations

import asyncio
import base64
import email.utils
import hashlib
import json
import logging
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any

from hokma.core import config

log = logging.getLogger("hokma.nt8")

REFRESH_ENTRY = "hokma.nt8.portal_refresh"
ACTIVATION_ENTRY = "hokma.nt8.activation"
PAIR_ENTRY = "hokma.nt8.pair."
REFRESH_COOKIE = "refreshToken"
ACCESS_LIFETIME = 50 * 60.0          # the portal gives an access token of one hour; it is renewed before that
ACTIVATION_EVERY = 24 * 3600.0       # a new activation is asked for at most once a day
RETRY_STEPS = (300.0, 900.0, 3600.0, 21600.0)   # the wait after the 1st, 2nd, 3rd and later failed asks: 5 min, 15 min, 1 h, and 6 h as the ceiling
RETRY_MAX = RETRY_STEPS[-1]
HTTP_TIMEOUT = 10.0
MAX_BODY = 1 << 20
DEFAULT_ADDON_VERSION = "1.0.0"      # asked with this until an AddOn has said its own

ACTIVE = "active"
NO_MEMBERSHIP = "no_membership"
NO_SESSION = "no_session"
_SEMVER = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")


class PortalError(Exception):
    """The portal could not be used. `code` is a stable word: invalid_credentials, rate_limited, portal_unreachable, no_session, no_membership,
    version_blocked, revoked, activation_unavailable, bad_answer, store_unavailable, machine_id_unavailable. The text of an answer of the portal is never
    kept. `min_version` is the lowest AddOn version the portal accepts, when it said so."""

    def __init__(self, code: str, detail: str | None = None, min_version: str | None = None) -> None:
        super().__init__(code)
        self.code, self.detail, self.min_version = code, detail or code.replace("_", " "), min_version


# --------------------------------------------------------------------------------------------------------------- machine id


def machine_id_from(machine_guid: str, sid: str) -> str:
    """hex(SHA-256(MachineGuid + SID)), lower case, the two strings joined with nothing between them (the AddOn computes the same)."""
    return hashlib.sha256((machine_guid + sid).encode("utf-8")).hexdigest()


def _windows_machine_guid() -> str:
    import winreg

    flags = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, flags) as key:
        value, _kind = winreg.QueryValueEx(key, "MachineGuid")
    return str(value)


def _windows_user_sid() -> str:
    """The SID of the user this process runs as ("S-1-5-21-..."), read from the process token with ctypes (the same code that reads the SID of the AddOn's process)."""
    from hokma.broker import nt8_peer

    return nt8_peer.current_user_sid()


def machine_id() -> str:
    """The id of this computer and user. Windows only: the AddOn exists only there. Raises PortalError(machine_id_unavailable) anywhere else."""
    if sys.platform != "win32":
        raise PortalError("machine_id_unavailable", "the machine id is computed on Windows")
    try:
        return machine_id_from(_windows_machine_guid(), _windows_user_sid())
    except (OSError, ImportError, ValueError):
        raise PortalError("machine_id_unavailable", "the machine id could not be read") from None


# -------------------------------------------------------------------------------------------------------- tokens and versions


def _unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def claims_of(token: str) -> dict[str, Any] | None:
    """The claims of a JWT, read WITHOUT checking its signature (the AddOn checks it; Hokma only needs the dates and the versions). None when it is
    not a JWT."""
    try:
        head, body, _sig = token.split(".")
        claims = json.loads(_unb64u(body))
    except (ValueError, TypeError):
        return None
    return claims if isinstance(claims, dict) else None


def version_tuple(text: Any) -> tuple[int, int, int] | None:
    match = _SEMVER.match(text) if isinstance(text, str) else None
    return None if match is None else (int(match.group(1)), int(match.group(2)), int(match.group(3)))


@dataclass(frozen=True, slots=True)
class Activation:
    token: str
    iat: float
    exp: float
    min_addon_version: str | None
    blocked_versions: tuple[str, ...]

    def refuses(self, addon_version: Any) -> bool:
        """True when this activation says that AddOn version may not operate: below `min_addon_version` or in `blocked_versions`. A version that is not
        a semver is refused when the activation names a minimum."""
        seen = version_tuple(addon_version)
        if str(addon_version) in self.blocked_versions:
            return True
        minimum = version_tuple(self.min_addon_version)
        return minimum is not None and (seen is None or seen < minimum)


def activation_of(token: str) -> Activation | None:
    claims = claims_of(token)
    if claims is None or isinstance(claims.get("exp"), bool) or isinstance(claims.get("iat"), bool):
        return None
    exp, iat = claims.get("exp"), claims.get("iat")
    if not isinstance(exp, (int, float)) or not isinstance(iat, (int, float)):
        return None
    blocked = claims.get("blocked_versions")
    return Activation(token, float(iat), float(exp), claims.get("min_addon_version") if isinstance(claims.get("min_addon_version"), str) else None,
                      tuple(v for v in blocked if isinstance(v, str)) if isinstance(blocked, list) else ())


# ------------------------------------------------------------------------------------------------------------------- http

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, list[tuple[str, str]], bytes]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, list[tuple[str, str]], bytes]:
    """(status, headers, body) of one request. A network failure is OSError; an HTTP error status is an answer, not an error."""
    import ssl

    from hokma.core import tls

    handlers: list[Any] = [_NoRedirect]
    if url.startswith("https://"):
        handlers.append(urllib.request.HTTPSHandler(context=tls.outbound_context()))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT) as answer:
            return answer.status, list(answer.headers.items()), answer.read(MAX_BODY)
    except urllib.error.HTTPError as error:
        try:
            return error.code, list(error.headers.items()), error.read(MAX_BODY)
        finally:
            error.close()
    except (urllib.error.URLError, ssl.SSLError, TimeoutError) as error:
        raise OSError(type(error).__name__) from None


def _retry_after(headers: list[tuple[str, str]]) -> float | None:
    """The seconds the portal asked to wait (header Retry-After, in seconds or as a date), at most RETRY_MAX; None when it said nothing usable."""
    for name, value in headers:
        if name.lower() != "retry-after":
            continue
        text = value.strip()
        try:
            seconds = float(text)
        except ValueError:
            try:
                moment = email.utils.parsedate_to_datetime(text)
            except (TypeError, ValueError):
                return None
            seconds = moment.timestamp() - time.time()
        return min(max(seconds, 0.0), RETRY_MAX) if seconds == seconds else None
    return None


def _json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise PortalError("bad_answer", "the portal answered something that is not JSON") from None
    if not isinstance(value, dict):
        raise PortalError("bad_answer", "the portal answered an unexpected shape")
    return value


def _refresh_cookie(headers: list[tuple[str, str]]) -> str | None:
    for name, value in headers:
        if name.lower() == "set-cookie":
            jar: SimpleCookie = SimpleCookie()
            try:
                jar.load(value)
            except Exception:                                               # noqa: BLE001  (a cookie we do not understand is not ours)
                continue
            morsel = jar.get(REFRESH_COOKIE)
            if morsel is not None and morsel.value:
                return morsel.value
    return None


# ----------------------------------------------------------------------------------------------------------------- service


class PassService:
    """The portal session, the activation and the pair. One per process (`service()`); tests build their own with a fake transport and store."""

    def __init__(self, *, transport: Transport | None = None, store: Any = None, machine: Callable[[], str] | None = None,
                 base_url: Callable[[], str] | None = None, clock: Callable[[], float] = time.time) -> None:
        self._transport = transport or urllib_transport
        self._store = store
        self._machine = machine or machine_id
        self._base = base_url or config.portal_url
        self._clock = clock
        self._lock = threading.RLock()
        self._access: str | None = None
        self._access_until = 0.0
        self._state: str | None = None                  # active | no_membership, as the last call to the portal said; None until one was made
        self._block: str | None = None                  # version_blocked | revoked: the portal switched this AddOn off
        self._failures = 0                              # asks that failed in a row; a success (or a sign in or out) starts again
        self._next_try: float | None = None             # when the next ask is allowed; nothing asks the portal before it unless the owner says so
        self._last_error: PortalError | None = None     # what the last failed ask said (no_membership included), served while the wait lasts
        self._retry_hint: float | None = None           # Retry-After of the last answer of the portal
        self.addon_version = DEFAULT_ADDON_VERSION

    # ---- the credential store ----

    def store(self) -> Any:
        if self._store is not None:
            return self._store
        from hokma.connections import runtime

        return runtime.get_service().store

    def _save(self, entry: str, value: str) -> None:
        from hokma.connections.store import StoreUnavailable

        try:
            self.store().set(entry, value)
        except StoreUnavailable:
            raise PortalError("store_unavailable", "the system credential store is not available") from None

    def _forget(self, entry: str) -> None:
        try:
            self.store().delete(entry)
        except Exception:                                                   # noqa: BLE001  (nothing saved or no store: it is gone either way)
            log.info("a saved NinjaTrader entry could not be deleted")

    def machine(self) -> str:
        return self._machine()

    # ---- the pair with the AddOn ----

    def pair_get(self, mid: str) -> tuple[str, bytes] | None:
        """(pair_id, pair_key) saved for this machine id, or None."""
        saved = self.store().get(PAIR_ENTRY + mid)
        try:
            data = json.loads(saved) if saved else None
            key = bytes.fromhex(data["key"])
            return (str(data["pair_id"]), key) if len(key) == 32 and data["pair_id"] else None
        except (ValueError, KeyError, TypeError):
            return None

    def pair_set(self, mid: str, pair_id: str, key: bytes) -> None:
        self._save(PAIR_ENTRY + mid, json.dumps({"pair_id": pair_id, "key": key.hex()}, separators=(",", ":")))

    def pair_forget(self, mid: str) -> None:
        self._forget(PAIR_ENTRY + mid)

    # ---- the session ----

    def has_session(self) -> bool:
        return bool(self.store().get(REFRESH_ENTRY))

    def current_activation(self) -> Activation | None:
        """The saved activation while it has not ended, else None. Makes no call."""
        saved = self.store().get(ACTIVATION_ENTRY)
        found = activation_of(saved) if saved else None
        return found if found is not None and found.exp > self._clock() else None

    def membership(self) -> str:
        """no_session without a portal session; otherwise what the last call to the portal said, or active while a saved activation is in force.
        Never makes a call."""
        if not self.has_session():
            return NO_SESSION
        if self._state:
            return self._state
        return ACTIVE if self.current_activation() is not None else NO_SESSION

    def blocked(self) -> str | None:
        """version_blocked or revoked when the portal switched the AddOn off; None otherwise."""
        return self._block

    def _post(self, path: str, body: dict[str, Any] | None, headers: dict[str, str]) -> tuple[int, list[tuple[str, str]], bytes]:
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        head = {"Accept": "application/json", "User-Agent": "Hokma-NT8", **headers}
        if data is not None:
            head["Content-Type"] = "application/json"
        try:
            answer = self._transport("POST", self._base() + path, head, data)
        except OSError:
            raise PortalError("portal_unreachable", "the portal did not answer") from None
        self._retry_hint = _retry_after(answer[1])
        return answer

    def _take_session(self, headers: list[tuple[str, str]], raw: bytes) -> None:
        """A good login or refresh answer: keep the new refresh token (the old one is dead) and the access token."""
        answer = _json(raw)
        access, refresh = answer.get("accessToken"), _refresh_cookie(headers)
        if not isinstance(access, str) or not access or not refresh:
            raise PortalError("bad_answer", "the portal answer has no session")
        self._save(REFRESH_ENTRY, refresh)
        self._access, self._access_until = access, self._clock() + ACCESS_LIFETIME

    def login(self, email: str, password: str) -> None:
        """Sign in with the email and password of the portal. The password is used for this call only. An activation is asked for at once, so the state of
        the membership is known when this returns (a failure of that second call is not a failure of the sign-in)."""
        with self._lock:
            status, headers, raw = self._post("/api/auth/login", {"email": email, "password": password}, {})
            if status in (400, 401, 403):
                raise PortalError("invalid_credentials", "the portal did not accept that email and password")
            if status == 429:
                raise PortalError("rate_limited", "the portal asks to wait before another try")
            if status != 200:
                raise PortalError("portal_unreachable", "the portal did not answer well")
            self._take_session(headers, raw)
            self._state = None
            self._reset_wait()
        try:
            self.ensure_activation(force=True)
        except PortalError as error:
            log.info("the first activation after sign-in was not given: %s", error.code)

    def logout(self) -> None:
        with self._lock:
            self._access, self._access_until, self._state = None, 0.0, None
            self._reset_wait()
            self._forget(REFRESH_ENTRY)
            self._forget(ACTIVATION_ENTRY)

    def _refresh(self) -> None:
        """Trade the saved refresh token for a new access token and a new refresh token (the portal rotates it)."""
        saved = self.store().get(REFRESH_ENTRY)
        if not saved:
            raise PortalError("no_session", "there is no portal session")
        status, headers, raw = self._post("/api/auth/refresh", None, {"Cookie": f"{REFRESH_COOKIE}={saved}"})
        if status in (400, 401, 403):
            self._forget(REFRESH_ENTRY)
            self._access, self._access_until, self._state = None, 0.0, None
            raise PortalError("no_session", "the portal session ended: sign in again")
        if status == 429:
            raise PortalError("rate_limited", "the portal asks to wait before another try")
        if status != 200:
            raise PortalError("portal_unreachable", "the portal did not answer well")
        self._take_session(headers, raw)

    def _bearer(self) -> str:
        if self._access is None or self._clock() >= self._access_until:
            self._refresh()
        assert self._access is not None
        return self._access

    # ---- the activation ----

    def activation_due(self) -> bool:
        """True when there is no activation in force or the one in force is a day old: time to ask for a new one."""
        current = self.current_activation()
        return current is None or self._clock() - current.iat >= ACTIVATION_EVERY

    def fetch_activation(self) -> Activation:
        """Ask the portal for an activation now. Raises PortalError: no_session, no_membership, version_blocked, revoked, activation_unavailable,
        portal_unreachable, rate_limited, bad_answer, machine_id_unavailable, store_unavailable. A refusal of the portal (no_membership, version_blocked,
        revoked) deletes the saved activation: it no longer holds."""
        with self._lock:
            self._retry_hint = None
            if not self.has_session():
                raise PortalError("no_session", "there is no portal session")
            body = {"machineId": self._machine(), "addonVersion": self.addon_version}
            for attempt in (1, 2):
                status, _headers, raw = self._post("/api/hokma/nt8/activation", body, {"Authorization": f"Bearer {self._bearer()}"})
                if status == 401 and attempt == 1:
                    self._access = None                                     # the access token ended early: one refresh and one more try
                    continue
                break
            if status == 200:
                token = _json(raw).get("activation")
                found = activation_of(token) if isinstance(token, str) else None
                if found is None:
                    raise PortalError("bad_answer", "the portal gave no activation")
                self._save(ACTIVATION_ENTRY, token)
                self._state, self._block = ACTIVE, None
                self._reset_wait()
                return found
            if status == 403:
                try:
                    answer = _json(raw)
                except PortalError:
                    answer = {}
                code = answer.get("error")
                self._forget(ACTIVATION_ENTRY)
                if code in ("version_blocked", "revoked"):
                    self._block = code
                    minimum = answer.get("minAddonVersion")
                    raise PortalError(code, f"the portal switched this AddOn off ({code})", minimum if isinstance(minimum, str) else None)
                self._state = NO_MEMBERSHIP
                raise PortalError("no_membership", "this portal account has no Hokma membership")
            if status == 401:
                self._state = None
                raise PortalError("no_session", "the portal session ended: sign in again")
            if status == 429:
                raise PortalError("rate_limited", "the portal asks to wait before another try")
            if status == 503:
                raise PortalError("activation_unavailable", "the portal cannot give an activation now")
            raise PortalError("portal_unreachable", "the portal did not answer well")

    def _reset_wait(self) -> None:
        self._failures, self._next_try, self._last_error, self._retry_hint = 0, None, None, None

    def _note_failure(self, error: PortalError, escalate: bool) -> None:
        """A failed ask: no new ask until 5 min, then 15 min, 1 h and at most 6 h have passed (more when the portal sent Retry-After). The ask the owner
        makes by hand does not make the wait longer: it only sets it again."""
        self._failures = self._failures + 1 if escalate else max(self._failures, 1)
        step = RETRY_STEPS[min(self._failures, len(RETRY_STEPS)) - 1]
        self._next_try = self._clock() + min(max(step, self._retry_hint or 0.0), RETRY_MAX)
        self._last_error = error

    def next_attempt_at(self) -> float | None:
        """Epoch seconds of the next ask the portal may get, while a wait after a failed ask lasts; None otherwise. Makes no call."""
        with self._lock:
            return self._next_try if self._next_try is not None and self._clock() < self._next_try else None

    def retry_now(self) -> str:
        """The owner asked to try again now (the button of the card): the only way, besides signing in, to skip the wait. Returns `active` or the code of
        the refusal (no_membership, no_session, portal_unreachable...)."""
        try:
            self.ensure_activation(force=True)
        except PortalError as error:
            return error.code
        return ACTIVE

    def ensure_activation(self, force: bool = False) -> Activation:
        """The activation to give the AddOn: the one in force when it is less than a day old, else a new one. When the portal cannot be reached (or has
        no session, or is resting), the one in force keeps serving. A refusal of the portal (no_membership, version_blocked, revoked) always raises.
        With no activation in force the error of the portal is raised.

        After a failed ask the portal is not asked again until the wait is over (5 min, 15 min, 1 h, 6 h at most; see `_note_failure`), with or without an
        activation in force: while it lasts the one in force is returned, or the last error is raised again without a call. Reconnecting the AddOn, the
        hourly check and the start of Hokma all come here and do not skip it. Only `force` does, and only the owner sets it (signing in, the retry button)."""
        with self._lock:
            current = self.current_activation()
            if current is not None and not force and self._clock() - current.iat < ACTIVATION_EVERY:
                return current
            if not force and self._next_try is not None and self._clock() < self._next_try:
                if current is not None:
                    return current
                last = self._last_error
                raise PortalError(last.code, last.detail, last.min_version) if last is not None else PortalError("portal_unreachable")
            try:
                return self.fetch_activation()
            except PortalError as error:
                self._note_failure(error, escalate=not force)
                if current is not None and error.code in ("no_session", "portal_unreachable", "rate_limited", "activation_unavailable", "bad_answer"):
                    log.info("the portal gave no new activation (%s): the one in force keeps serving", error.code)
                    return current
                raise

    # ---- the same calls for code that lives in the event loop: each one runs in a worker thread, so the loop never waits for the network ----

    async def login_async(self, email: str, password: str) -> None:
        await asyncio.to_thread(self.login, email, password)

    async def logout_async(self) -> None:
        await asyncio.to_thread(self.logout)

    async def membership_async(self) -> str:
        return await asyncio.to_thread(self.membership)

    async def ensure_activation_async(self, force: bool = False) -> Activation:
        return await asyncio.to_thread(self.ensure_activation, force)

    async def fetch_activation_async(self) -> Activation:
        return await asyncio.to_thread(self.fetch_activation)

    async def refresh_async(self) -> None:
        """A new access token from the saved refresh token (the portal rotates the refresh token)."""
        await asyncio.to_thread(self._refresh_locked)

    def _refresh_locked(self) -> None:
        with self._lock:
            self._refresh()


_service: PassService | None = None
_service_lock = threading.Lock()


def service() -> PassService:
    global _service
    with _service_lock:
        if _service is None:
            _service = PassService()
        return _service


def set_service(value: PassService | None) -> None:
    """Tests only: the service the module functions use. None puts the default back."""
    global _service
    with _service_lock:
        _service = value


def login(email: str, password: str) -> None:
    service().login(email, password)


def logout() -> None:
    service().logout()


def membership() -> str:
    return service().membership()


async def login_async(email: str, password: str) -> None:
    """`login` for the event loop: the call to the portal runs in a worker thread."""
    await service().login_async(email, password)


async def logout_async() -> None:
    await service().logout_async()


async def membership_async() -> str:
    return await service().membership_async()


async def ensure_activation_async(force: bool = False) -> Activation:
    return await service().ensure_activation_async(force)


def retry_now() -> str:
    """The owner pressed "try again now": skips the wait. Blocking."""
    return service().retry_now()


def next_attempt_at() -> float | None:
    return service().next_attempt_at()
