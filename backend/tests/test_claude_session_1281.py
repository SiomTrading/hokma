"""Bug 1281 (SPEC-034, 1.5.1): "connected" means Claude answers; a sign-out seen in a turn is saved at once; Sign in again,
Disconnect and Connect close and reopen Hokma's own Claude session, never the personal one."""
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import keyring
import pytest
from dbsupport import env  # noqa: F401  (fixture)
from fastapi.testclient import TestClient

from hokma.core.app import create_app
from hokma.core.config import hokma_data_dir
from hokma.db import get_database, migrate
from hokma.engines import effective, service
from hokma.engines.claude_code import ClaudeCodeAdapter, ClaudeCodeSession
from hokma.engines.base import EngineContext
from hokma.rpc.ws import SESSION_TOKEN
from hokma.setup import claude

FIXTURE = Path(__file__).resolve().parent / "setup_fixtures" / "fake_claude_auth.py"
HEADERS = {"X-Hokma-Token": SESSION_TOKEN}


@pytest.fixture
def fake_cli(env, monkeypatch):  # noqa: F811
    bin_dir = env / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(FIXTURE)!r}, run_name='__main__')\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_AUTH_LOG", str(env / "auth.log"))
    claude.invalidate_verification()
    claude._take_login_done()
    yield env / "auth.log"
    claude.stop_login()
    claude.invalidate_verification()


def signed_in(plan="max"):
    cfg = hokma_data_dir() / "claude-config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "logged_in").write_text(plan)


def calls(log):
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def queries(log):
    return [c for c in calls(log) if c["args"][:1] == ["-p"]]


@pytest.fixture
def ready(env, monkeypatch):  # noqa: F811
    previous = keyring.get_keyring()
    migrate()
    with get_database().write() as u:
        u.profile.save(owner_name="Ana", workdir=str(env / "work"))
        u.profile.set_claude_status("connected", None)
    monkeypatch.setattr(effective, "installed", lambda kind, path=None: kind == "claude_code")
    yield
    keyring.set_keyring(previous)


def profile_status():
    with get_database().read() as u:
        return u.profile.get().claude_status


# ------------------------------------------------------------------ R1-R4: verification (T1, T2, T3, T11)

def test_t1_local_login_but_the_service_rejects_is_no_session(fake_cli, monkeypatch):
    signed_in()
    monkeypatch.setenv("FAKE_QUERY", "auth")
    assert claude.detect().state == "connected"                  # the local read alone cannot know
    state = claude.detect(verify=True)
    assert state.state == "no_session" and state.installed is True
    monkeypatch.setenv("FAKE_QUERY", "ok")
    assert claude.detect(verify=True).state == "connected"
    assert claude.detect(verify=True).plan == "Max"


@pytest.mark.parametrize("mode", ["network", "quota", "hang"])
def test_t2_a_failure_that_is_not_auth_is_never_a_sign_out(fake_cli, monkeypatch, mode):
    signed_in()
    monkeypatch.setenv("FAKE_QUERY", mode)
    monkeypatch.setattr(claude, "VERIFY_TIMEOUT", 2)
    assert claude.verify_session(force=True).state == "connected"       # the local state comes back


def test_t3_a_saved_no_session_is_not_erased_by_the_local_read(ready, fake_cli, monkeypatch):
    signed_in()
    with get_database().write() as u:
        u.profile.set_claude_status("no_session", None)
    assert claude.detect().state == "no_session"                        # opening the card does not spend a turn (decision 1281)
    assert queries(fake_cli) == []
    assert claude.detect(verify=True).state == "connected"              # Check again / Test / end of a login do verify
    assert len(queries(fake_cli)) == 1


def test_t11_the_check_is_cached_for_120_seconds_and_a_relogin_drops_it(fake_cli, monkeypatch):
    signed_in()
    assert claude.verify_session().state == "connected"
    assert claude.verify_session().state == "connected"
    assert len(queries(fake_cli)) == 1
    claude.invalidate_verification()
    claude.verify_session()
    assert len(queries(fake_cli)) == 2
    monkeypatch.setattr(claude, "VERIFY_CACHE_SECONDS", 0)
    claude.verify_session()
    assert len(queries(fake_cli)) == 3


def test_a_signed_out_local_state_never_spends_a_turn(fake_cli):
    assert claude.detect(verify=True).state == "no_session"
    assert queries(fake_cli) == []


def test_the_query_is_one_cheap_turn_with_no_tools_and_hokmas_folder(fake_cli):
    signed_in()
    claude.verify_session(force=True)
    (call,) = queries(fake_cli)
    assert call["config"] == str(hokma_data_dir() / "claude-config")
    assert "--output-format" in call["args"] and "haiku" in call["args"] and "--strict-mcp-config" in call["args"]
    assert call["args"][call["args"].index("--tools") + 1] == ""


# ------------------------------------------------------------------ R8-R9: a failed turn marks the sign-out (T4, T5, T6)

def make_session(subscription=True, source="chat"):
    proc = SimpleNamespace(stderr_tail=lambda: "")
    return ClaudeCodeSession(proc, "ref", subscription=subscription, source=source)


def failing_turn(session, text):
    return asyncio.run(session._translate({"type": "result", "is_error": True, "subtype": "error", "result": text},
                                          {"text": False}))


def test_t4_a_turn_that_fails_by_auth_marks_profile_and_row(ready, fake_cli):
    row = service.ensure_claude_connection()
    events, ended = failing_turn(make_session(), "OAuth token has expired \u00b7 401 Unauthorized")
    assert ended and events[-1]["code"] == "auth"
    assert profile_status() == "no_session"
    with get_database().read() as u:
        saved = u.engine_connections.get(row["id"])
    assert (saved.status, saved.status_detail) == ("no_session", "auth")


def test_t5_a_claude_with_its_own_key_does_not_touch_the_subscription_state(ready, fake_cli):
    service.ensure_claude_connection()
    events, _ = failing_turn(make_session(subscription=False), "401 Unauthorized, invalid x-api-key")
    assert events[-1]["code"] == "auth"
    assert profile_status() == "connected"
    with get_database().read() as u:
        assert [c.status for c in u.engine_connections.list()] == ["connected"]


def test_a_failure_that_is_not_auth_does_not_mark_anything(ready, fake_cli):
    events, _ = failing_turn(make_session(), "Claude usage limit reached")
    assert events[-1]["code"] == "quota" and profile_status() == "connected"


def test_t6_a_scheduled_run_goes_through_the_same_point(ready, fake_cli, monkeypatch):
    """The scheduler opens its session with the task id in the context: the adapter tags it, and the turn marks the sign-out."""
    session = None

    class Owner:
        claude_bin = "/bin/true"

        def launch(self):
            return SimpleNamespace(env={}, args=[], cwd=str(hokma_data_dir()))

    async def spawn(argv, env_, cwd):
        return SimpleNamespace(stderr_tail=lambda: "")

    monkeypatch.setattr("hokma.engines.claude_code.ClaudeProcess.spawn", spawn)
    ctx = EngineContext(conversation_id="", model="haiku", cwd=str(hokma_data_dir()), task_id="42",
                        extra={"base_flags": ["-p"], "no_session_flags": True})
    session = asyncio.run(ClaudeCodeAdapter(Owner()).open(ctx))
    assert session._source == "scheduler" and session._subscription is True
    failing_turn(session, "Not logged in \u00b7 Please run /login")
    assert profile_status() == "no_session"


def test_marking_never_raises_without_a_database(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr("hokma.db.get_database", lambda: (_ for _ in ()).throw(RuntimeError("no database")))
    claude.mark_signed_out("chat")


# ------------------------------------------------------------------ R12: logout (T7, T8)

def test_t7_logout_runs_only_on_hokmas_own_folder(fake_cli):
    signed_in()
    assert claude.logout() == {"ok": True}
    (call,) = [c for c in calls(fake_cli) if c["args"][:2] == ["auth", "logout"]]
    assert call["config"] == str(hokma_data_dir() / "claude-config")
    assert claude.detect().state == "no_session"


def test_an_older_claude_without_logout_loses_only_its_credentials_file(fake_cli, monkeypatch):
    monkeypatch.setenv("FAKE_NO_LOGOUT", "1")
    signed_in()
    cfg = hokma_data_dir() / "claude-config"
    (cfg / ".credentials.json").write_text("{}")
    (cfg / "keep.txt").write_text("x")
    assert claude.logout() == {"ok": True}
    assert not (cfg / ".credentials.json").exists() and (cfg / "keep.txt").exists()


@pytest.mark.parametrize("inside", [False, True])
def test_t8_logout_refuses_the_personal_folder(fake_cli, env, monkeypatch, inside):  # noqa: F811
    personal = env / "personal-home" / ".claude"
    target = personal / "sub" if inside else personal
    target.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: env / "personal-home")
    monkeypatch.setattr(claude, "claude_config_dir", lambda: target)
    assert claude.logout() == {"ok": False, "error": "unsafe_config_dir"}
    assert calls(fake_cli) == []                                       # nothing was executed


def test_no_other_code_runs_a_claude_logout():
    root = Path(__file__).resolve().parents[1] / "hokma"
    hits = [str(p.relative_to(root)) for p in root.rglob("*.py") if '"logout"' in p.read_text(encoding="utf-8")]
    assert hits == ["setup/claude.py"]


# ------------------------------------------------------------------ R13: Sign in again (T9)

def test_t9_relogin_closes_the_session_then_opens_a_new_login(fake_cli, ready):
    signed_in()
    client = TestClient(create_app())
    body = client.post("/api/claude/relogin", headers=HEADERS).json()
    assert body["running"] is True and body["url"].startswith("https://claude.com/")
    order = ["logout" if "logout" in c["args"] else "login" for c in calls(fake_cli) if "status" not in c["args"] and "--version" not in c["args"]]
    assert order == ["logout", "login"]
    assert profile_status() == "no_session"
    assert client.get("/api/claude", headers=HEADERS).json()["state"] == "no_session"      # the old session is gone


def test_the_login_that_ends_well_is_verified_once_and_then_connected(fake_cli, ready, monkeypatch):
    client = TestClient(create_app())
    monkeypatch.setenv("FAKE_QUERY", "ok")
    client.post("/api/claude/relogin", headers=HEADERS)
    client.post("/api/claude/login/code", headers=HEADERS, json={"code": "good-code"})
    state = {}
    for _ in range(60):
        state = client.get("/api/claude", headers=HEADERS).json()
        if state["state"] == "connected":
            break
        time.sleep(0.1)
    assert state["state"] == "connected" and len(queries(fake_cli)) == 1
    assert profile_status() == "connected"


def test_check_again_with_verify_says_expired_when_the_service_refuses(fake_cli, ready, monkeypatch):
    signed_in()
    monkeypatch.setenv("FAKE_QUERY", "auth")
    client = TestClient(create_app())
    assert client.get("/api/claude", headers=HEADERS).json()["state"] == "connected"      # opening the card spends nothing
    assert queries(fake_cli) == []
    assert client.get("/api/claude?verify=1", headers=HEADERS).json()["state"] == "no_session"
    assert profile_status() == "no_session"


# ------------------------------------------------------------------ R17-R18: Disconnect and Connect (T10)

def test_t10_disconnect_logs_out_and_connect_waits_for_a_sign_in(ready, fake_cli):
    signed_in()
    row = service.ensure_claude_connection()
    service.remove(row["id"])
    assert any(c["args"][:2] == ["auth", "logout"] for c in calls(fake_cli))
    assert effective.claude_disabled_by_user() is True and profile_status() == "no_session"
    again = service.ensure_claude_connection()
    assert again["id"] == row["id"] and again["status"] == "no_session" and again["status_detail"] == "auth"
    assert effective.claude_disabled_by_user() is False
    with get_database().read() as u:
        assert len(u.engine_connections.list(include_removed=True)) == 1


def test_a_failed_logout_does_not_undo_the_disconnect(ready, monkeypatch):
    monkeypatch.setattr(claude, "logout", lambda: {"ok": False, "error": "logout_failed"})
    row = service.ensure_claude_connection()
    service.remove(row["id"])
    assert effective.claude_disabled_by_user() is True
