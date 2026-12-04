"""Claude Code detection and sign-in, always against Hokma's own config folder (never the owner's personal one).

State comes from `claude auth status`, which reads the local credentials only: "connected" there does not prove the service
accepts the session. `verify_session()` proves it with one minimal turn (bug 1281). The plan is reported only when the CLI says it
(`subscriptionType`).
Sign-in runs `claude auth login` as one managed child: the CLI opens the browser by itself; when it cannot, it
prints a link and waits for a code, so the panel can show the link and pass the code to the child's input. The
whole pasted text (`code#state`) goes to that same child: the code is bound to its PKCE verifier and state.

The sign-in child gets the environment of 0.0.21 on purpose (task 3171): Hokma's process environment plus
CLAUDE_CONFIG_DIR, with Hokma's own tool folders (`<data>/bin`, `<data>/tools/...`, `<data>/python`) taken off the PATH
and none of the variables Hokma sets for the engine. Each attempt leaves in `<data>/logs/engine.log` the command, the
environment (names, and values only for what is not secret), the exit code, the full output with secrets hidden, and
the errors of Claude Code's own debug log (`--debug-file`), so a refused sign-in can be explained after the class.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from hokma.core.proc import spawn_kwargs
from hokma.core.config import claude_config_dir, hokma_data_dir
from hokma.i18n import language
from hokma.setup.messages import Msg, SetupError, t

STATUS_TIMEOUT = 15
VERIFY_TIMEOUT = 30
VERIFY_CACHE_SECONDS = 120
LOGOUT_TIMEOUT = 15
LOGIN_LIFETIME = 600
OUTPUT_LIMIT = 8000
_URL = re.compile(r"https://[^\s\"'<>]+")
_ALLOWED_HOSTS = ("claude.com", "claude.ai", "anthropic.com")
_CODE = re.compile(r"^[A-Za-z0-9._~#%+/=\-]{1,600}$")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SECRET_URL = re.compile(r"(https?://[^\s\"'<>?#]+)[?#][^\s\"'<>]*")
_SECRET_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{8,}|[A-Za-z0-9_\-~.+/=]{32,})\b")
_SHOWN_CHARS = 600
_PLANS = {"pro": "Pro", "max": "Max", "team": "Team", "enterprise": "Enterprise", "free": "Free"}


@dataclass
class ClaudeState:
    state: str                      # connected | no_session | no_cli | unknown (the CLI could not be read: not a sign-out)
    installed: bool
    plan: str | None = None
    version: str | None = None

    def to_dict(self, lang: str | None = None) -> dict:
        return {"state": self.state, "installed": self.installed, "plan": self.plan, "version": self.version,
                "login": login_info(lang)}


def claude_path() -> str | None:
    return shutil.which("claude")


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["CLAUDE_CONFIG_DIR"] = str(claude_config_dir())
    return env


# Variables Hokma sets for its engine (kit/launch.py, engines/modes.py): never part of a sign-in.
_ENGINE_ONLY = ("ENABLE_CLAUDEAI_MCP_SERVERS", "HOKMA_CONVERSATION_ID", "HOKMA_TASK_ID", "HOKMA_AGENT", "CLAUDECODE",
                "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT")


def _hokma_tool_dirs() -> set[str]:
    try:
        from hokma.core import tools

        dirs = [*tools.tool_dirs(), tools.uv_tools_bin_dir(), tools.tools_dir()]
    except Exception:          # noqa: BLE001  (a broken tools module must not stop the sign-in)
        dirs = [hokma_data_dir() / "bin", hokma_data_dir() / "tools"]
    return {os.path.normcase(os.path.normpath(str(d))) for d in dirs}


def _under(path: str, roots: set[str]) -> bool:
    p = os.path.normcase(os.path.normpath(path))
    return any(p == r or p.startswith(r.rstrip("\\/") + os.sep) for r in roots)


def login_env() -> dict[str, str]:
    """The environment of `claude auth login`: the one of 0.0.21 (Hokma's process environment and CLAUDE_CONFIG_DIR),
    without Hokma's tool folders on the PATH (Claude Code keeps running with its own Node or binary) and without the
    engine-only variables."""
    env = {k: v for k, v in _env().items() if k.upper() not in _ENGINE_ONLY}
    ours = _hokma_tool_dirs() | {os.path.normcase(os.path.normpath(str(hokma_data_dir() / "python")))}
    for key in [k for k in env if k.upper() == "PATH"]:
        env[key] = os.pathsep.join(p for p in env[key].split(os.pathsep) if p and not _under(p, ours))
    return env


_SHOWN_VALUES = ("PATH", "CLAUDE_CONFIG_DIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "COMSPEC", "SHELL",
                 "LANG", "TEMP", "TMP", "TMPDIR", "SYSTEMROOT", "PROCESSOR_ARCHITECTURE", "ANTHROPIC_BASE_URL",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_GIT_BASH_PATH", "NO_PROXY",
                 "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE")
_PROXY = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")
_USERINFO = re.compile(r"//[^/@\s]+@")


def _env_for_log(env: dict[str, str]) -> str:
    """Every variable name; the value only for the ones that are not secret (proxies without their user:password)."""
    shown, hidden = [], []
    for key in sorted(env, key=str.upper):
        if key.upper() in _SHOWN_VALUES or key.upper() in _PROXY:
            # even a shown value loses any user:password, link parameters and token-like strings
            value = _SECRET_URL.sub(r"\1", _USERINFO.sub("//***@", env[key]))
            shown.append(f"  {key}=" + (value if key.upper() == "PATH" else _SECRET_TOKEN.sub("[hidden]", value)))
        else:
            hidden.append(key)
    return "\n".join(shown + ["  (value not shown) " + " ".join(hidden)] if hidden else shown)


def _plan_name(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    key = value.strip().lower()
    return _PLANS.get(key, value.strip()[:24])


def _version(path: str) -> str | None:
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=STATUS_TIMEOUT,
                             stdin=subprocess.DEVNULL, env=_env(), **spawn_kwargs()).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out.split()[0] if out else None


def _detect_local() -> ClaudeState:
    """What `claude auth status` says: the local credentials, never the service."""
    path = claude_path()
    if path is None:
        return ClaudeState("no_cli", False)
    claude_config_dir().mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run([path, "auth", "status"], capture_output=True, text=True, timeout=STATUS_TIMEOUT,
                              stdin=subprocess.DEVNULL, env=_env(), cwd=str(hokma_data_dir()), **spawn_kwargs())
        data = json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        # Timeout, the program could not run, or output that is not JSON: we do not KNOW. It is not a sign-out (bug 1128).
        return ClaudeState("unknown", True)
    if not isinstance(data, dict) or data.get("loggedIn") is not True:
        return ClaudeState("no_session", True, version=_version(path))
    return ClaudeState("connected", True, plan=_plan_name(data.get("subscriptionType")), version=_version(path))


def _stored_status() -> str | None:
    """The state Hokma saved in the profile (what the last turn or check found), or None when it cannot be read."""
    try:
        from hokma.db import get_database

        with get_database().read() as u:
            profile = u.profile.get()
            return profile.claude_status if profile is not None else None
    except Exception:          # noqa: BLE001  (no database yet: nothing was saved)
        return None


def detect(verify: bool = False) -> ClaudeState:
    """The Claude state. Without `verify` it is the local read, with two guards that keep a known sign-out from being erased
    by it: a login that just ended well is verified once (R6), and a saved `no_session` stays `no_session` until a check that
    reaches the service (Check again, Test, the end of a login) says otherwise (bug 1281). With `verify` a local
    "connected" is proved with one minimal turn."""
    local = _detect_local()
    if local.state != "connected":
        return local
    if _take_login_done():
        verify = True
    if verify:
        return verify_session(force=True, local=local)
    if _stored_status() == "no_session":
        return ClaudeState("no_session", True, version=local.version)
    return local


# ---------------------------------------------------------------- verification against the service (bug 1281)

_verified: tuple[float, ClaudeState] | None = None
_login_done = False                # a login child ended with code 0 and nobody verified the session yet


def invalidate_verification() -> None:
    global _verified
    with _lock:
        _verified = None


def _take_login_done() -> bool:
    global _login_done
    with _lock:
        done, _login_done = _login_done, False
    return done


def _query_failure_text(proc: subprocess.CompletedProcess) -> tuple[bool, str]:
    """(answered_ok, text of the failure) from the one-turn query."""
    out = (proc.stdout or "").strip()
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("type") == "result":
        if data.get("is_error"):
            return False, str(data.get("result") or data.get("subtype") or "")
        return proc.returncode == 0, ""
    return False, (out + "\n" + (proc.stderr or "")).strip()


def verify_session(force: bool = False, local: ClaudeState | None = None) -> ClaudeState:
    """Does Claude really answer with this session? `claude auth status` (the only auth command Claude Code has) reads the
    local credentials and never calls the service, so a revoked or expired token still reads "loggedIn". One minimal turn
    (the fast model, no tools, no MCP, no saved session) proves it: an answer is "connected", an authentication error is
    "no_session"; any other failure (network, time, quota, region) is not a sign-out and returns the local state (bug 1128).
    The result is kept for VERIFY_CACHE_SECONDS; only a conclusive result is kept."""
    global _verified
    with _lock:
        cached = _verified
    if not force and cached is not None and time.monotonic() - cached[0] < VERIFY_CACHE_SECONDS:
        return cached[1]
    local = local or _detect_local()
    path = claude_path()
    if path is None or local.state != "connected":
        return local
    from hokma.engines import diagnose

    argv = [path, "-p", "reply OK", "--output-format", "json", "--model", "haiku", "--tools", "", "--strict-mcp-config",
            "--disable-slash-commands", "--no-session-persistence"]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=VERIFY_TIMEOUT, stdin=subprocess.DEVNULL,
                              env=_env(), cwd=str(hokma_data_dir()), encoding="utf-8", errors="replace", **spawn_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        _log(f"verify: the check turn did not run ({type(exc).__name__}); keeping the local state")
        return local
    ok, text = _query_failure_text(proc)
    if ok:
        state = local
    elif diagnose.classify_text(None, text) == "auth":
        _log("verify: the service refused the session: " + (_scrub(text)[:300] or "-"))
        state = ClaudeState("no_session", True, version=local.version)
    else:
        _log("verify: the check turn failed for another reason, not a sign-out: " + (_scrub(text)[:300] or "-"))
        return local
    with _lock:
        _verified = (time.monotonic(), state)
    return state


def mark_signed_out(source: str) -> None:
    """A real turn failed because the session is gone: save it now (profile and the Claude connection row) so the chat, the
    card and the next turns know, without waiting for a check. `source` says where it was seen (chat, scheduler, test, task).
    Never raises."""
    invalidate_verification()
    try:
        from hokma.db import get_database

        with get_database().write() as u:
            if u.profile.get() is not None:
                u.profile.set_claude_status("no_session", None)
            for conn in u.engine_connections.list():
                if conn.engine == "claude_code" and conn.auth_kind == "subscription" and conn.status != "removed":
                    u.engine_connections.set_status(conn.id, "no_session", "auth")
    except Exception as exc:          # noqa: BLE001  (a database problem must not hide the real error from the student)
        _log(f"could not save the signed-out state ({source}): {type(exc).__name__}")
        return
    _log(f"session marked as expired by a failed turn ({source})")


def logout() -> dict:
    """`claude auth logout` on Hokma's own configuration folder, never the student's personal one. Nothing runs unless the
    folder in the environment is exactly `<data>/claude-config` and is not (nor inside) `~/.claude`."""
    path = claude_path()
    if path is None:
        return {"ok": False, "error": "claude_missing"}
    env = login_env()
    target = claude_config_dir()
    personal = (Path.home() / ".claude").resolve()
    resolved = Path(target).resolve()
    if env.get("CLAUDE_CONFIG_DIR") != str(target) or resolved == personal or personal in resolved.parents:
        _log(f"logout refused: the configuration folder {target} is not Hokma's own")
        return {"ok": False, "error": "unsafe_config_dir"}
    invalidate_verification()
    argv = [path, "auth", "logout"]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=LOGOUT_TIMEOUT, stdin=subprocess.DEVNULL,
                              env=env, cwd=str(hokma_data_dir()), encoding="utf-8", errors="replace", **spawn_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        _log(f"logout: could not run ({type(exc).__name__})")
        return {"ok": False, "error": "logout_failed"}
    shown = _scrub((proc.stdout or "") + (proc.stderr or "")).strip() or "-"
    _log(f"logout: {' '.join(argv)} in {target} ended with code {proc.returncode}\n{shown}")
    if proc.returncode != 0 and "unknown command" in shown.lower():
        # An older Claude Code without `auth logout`: remove only the credentials file of Hokma's own folder.
        creds = resolved / ".credentials.json"
        try:
            creds.unlink(missing_ok=True)
            _log("logout: this Claude Code has no logout command; its own credentials file was removed")
            return {"ok": True}
        except OSError as exc:
            _log(f"logout: could not remove the credentials file ({type(exc).__name__})")
            return {"ok": False, "error": "logout_failed"}
    return {"ok": proc.returncode == 0}


# ---------------------------------------------------------------- sign-in

@dataclass
class _Login:
    proc: subprocess.Popen
    started: float = field(default_factory=time.monotonic)
    output: str = ""
    url: str | None = None
    reader: threading.Thread | None = None
    full: str = ""                      # everything it printed (bounded), for engine.log
    debug_file: str | None = None


_login: _Login | None = None
_lock = threading.Lock()


def _safe_url(text: str) -> str | None:
    for found in _URL.findall(text):
        host = found.split("/")[2].lower() if found.count("/") >= 2 else ""
        if any(host == h or host.endswith("." + h) for h in _ALLOWED_HOSTS):
            return found.rstrip(".,)")
    return None


FULL_LIMIT = 64000
DEBUG_LINES = 60


def _log(message: str) -> None:
    """One block in `<data>/logs/engine.log`. Never raises."""
    try:
        from hokma.core import config
        from hokma.core.supervisor import EngineLog

        EngineLog(config.engine_log_path()).write("claude login: " + message)
    except Exception:          # noqa: BLE001
        pass


def _scrub(text: str) -> str:
    """Like `_clean_output` but keeping the lines: no terminal codes, no link parameters, no token-like strings."""
    text = _ANSI.sub("", text)
    text = _SECRET_URL.sub(r"\1", text)
    return _SECRET_TOKEN.sub("[hidden]", text)


def _debug_errors(path: str | None) -> str:
    """The [ERROR] and [WARN] lines of Claude Code's debug log for this attempt (the request that failed), scrubbed."""
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip() for ln in f if "[ERROR]" in ln or "[WARN]" in ln]
    except OSError:
        return ""
    finally:
        try:
            os.remove(path)     # what matters went to engine.log; the full debug log is not kept on disk
        except OSError:
            pass
    return _scrub("\n".join(lines[-DEBUG_LINES:]))


def _read(login: _Login) -> None:
    global _login_done, _verified
    assert login.proc.stdout is not None
    for line in login.proc.stdout:
        with _lock:
            login.output = (login.output + line)[-OUTPUT_LIMIT:]
            login.full = (login.full + line)[-FULL_LIMIT:]
            if login.url is None:
                login.url = _safe_url(login.output)
    try:
        code = login.proc.wait(timeout=10)
    except subprocess.SubprocessError:
        code = None
    with _lock:
        full = login.full
    if code == 0:
        with _lock:
            _login_done = True                 # the next read of the state is verified against the service (R6)
            _verified = None
    debug = _debug_errors(login.debug_file)
    _log(f"pid {login.proc.pid} ended with code {code} after {time.monotonic() - login.started:.0f}s\n"
         f"output:\n{_scrub(full).strip() or '-'}" + (f"\nClaude Code debug errors:\n{debug}" if debug else ""))


def _clean_output(text: str) -> str:
    """The tail of what `claude auth login` printed, safe to show: no terminal codes, no link parameters
    (they carry the OAuth state), no long token-like strings."""
    text = _ANSI.sub("", text)
    text = _SECRET_URL.sub(r"\1", text)
    text = _SECRET_TOKEN.sub("[hidden]", text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " | ".join(lines)[-_SHOWN_CHARS:]


def _failure(login: _Login) -> Msg | None:
    """The sign-in child ended without success: its real output as a translated message, else None."""
    code = login.proc.poll()
    if code is None or code == 0:
        return None
    if login.reader is not None:
        login.reader.join(timeout=1.0)
    with _lock:
        shown = _clean_output(login.output)
    return t("setup.err.login_exited", code=code, output=shown or "-")


def _alive(login: _Login | None) -> bool:
    return login is not None and login.proc.poll() is None and time.monotonic() - login.started < LOGIN_LIFETIME


def stop_login() -> None:
    global _login
    with _lock:
        login, _login = _login, None
    if login is not None and login.proc.poll() is None:
        login.proc.kill()
        try:
            login.proc.wait(timeout=5)
        except subprocess.SubprocessError:
            pass


def start_login(wait_for_link: float = 4.0, *, debug: bool = True) -> dict:
    global _login
    path = claude_path()
    if path is None:
        raise SetupError(409, t("setup.err.claude_missing"))
    with _lock:
        running = _login if _alive(_login) else None
    if running is None:
        stop_login()
        claude_config_dir().mkdir(parents=True, exist_ok=True)
        debug_file = _debug_file() if debug else None
        argv = [path, *(["--debug-file", debug_file] if debug_file else []), "auth", "login", "--claudeai"]
        env = login_env()
        _log(f"start: {subprocess.list2cmdline(argv) if os.name == 'nt' else ' '.join(argv)}\n"
             f"Claude Code {_version(path) or '?'}, cwd: {hokma_data_dir()}\nenvironment:\n{_env_for_log(env)}")
        try:
            proc = subprocess.Popen(argv, env=env, cwd=str(hokma_data_dir()),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1, **spawn_kwargs())
        except OSError as exc:
            _log(f"could not start: {exc}")
            raise SetupError(500, t("setup.err.login_failed", error=exc.strerror or str(exc))) from exc
        _log(f"pid {proc.pid} started")
        running = _Login(proc, debug_file=debug_file)
        with _lock:
            _login = running
        running.reader = threading.Thread(target=_read, args=(running,), daemon=True)
        running.reader.start()
    deadline = time.monotonic() + wait_for_link
    while running.url is None and running.proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    failure = _failure(running)
    if failure is not None and running.debug_file and "unknown option" in running.output.lower():
        _log("this Claude Code does not know --debug-file: starting again without it")
        stop_login()
        return start_login(wait_for_link, debug=False)
    if failure is not None:
        raise SetupError(502, failure)                  # the program answered with a failure: not our own error (bug 1162)
    return login_info()


def _debug_file() -> str | None:
    """A fresh `<data>/logs/claude-login-debug.txt` (0600) for Claude Code's own debug log, or None if it cannot be made."""
    try:
        logs = hokma_data_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        target = logs / "claude-login-debug.txt"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(fd)
        return str(target)
    except OSError:
        return None


def login_info(lang: str | None = None) -> dict:
    with _lock:
        login = _login
    if login is None:
        return {"running": False, "url": None}
    alive = _alive(login)
    info: dict = {"running": alive, "url": login.url if alive else None}      # a finished login's link is dead (bug 1162)
    failure = _failure(login)
    if failure is not None:
        info["error"] = failure.text(lang or language())
    return info


def submit_code(code: str) -> dict:
    code = (code or "").strip()
    if not _CODE.match(code):
        raise SetupError(400, t("setup.err.code_invalid"))
    with _lock:
        login = _login
    if not _alive(login):
        raise SetupError(409, t("setup.err.no_login"))
    assert login is not None and login.proc.stdin is not None
    # Never the code itself: its length and whether it carries the state after '#', which Claude Code needs.
    _log(f"code sent to pid {login.proc.pid}: {len(code)} characters, "
         f"{'with' if '#' in code else 'WITHOUT'} the '#state' part")
    try:
        login.proc.stdin.write(code + "\n")
        login.proc.stdin.flush()
    except (OSError, ValueError) as exc:
        _log(f"code could not reach pid {login.proc.pid}: {exc}")
        raise SetupError(409, t("setup.err.no_login")) from exc
    return {"sent": True}
