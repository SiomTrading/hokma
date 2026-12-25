"""Claude Code as an engine: `claude -p` over stream-json. This is what `engine/session.py` did on its own before
0.0.9, moved behind the contract without a change in behaviour. Hooks stay active (guard and hardblock)."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, AsyncIterator

from hokma.engine import stream
from hokma.engine.process import ClaudeProcess, find_claude
from hokma.engines import diagnose
from hokma.engines.envfilter import filtered_env
from hokma.engines.base import EngineCaps, EngineContext, EngineError, EngineEvent
from hokma.permissions import modes

STALE_QUIET = 0.05        # seconds of silence on the pipe that mean "nothing is left from before" (bug 1358)
STALE_OPEN_WAIT = 20.0    # an open turn of the CLI that nobody read gets this long to close before the process is dropped
STALE_OWED_WAIT = 5.0     # the turn the CLI owes after the end of a background task gets this long to begin

BASE_FLAGS = ["-p", "--output-format", "stream-json", "--input-format", "stream-json",
              "--include-partial-messages", "--verbose", "--permission-prompt-tool", "stdio"]


def _without_mcp(args: list[str]) -> list[str]:
    """`args` without the `--mcp-config <file>` pair, so a session that must not use tools has no MCP server either."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--mcp-config":
            skip = True
        elif not arg.startswith("--mcp-config="):
            out.append(arg)
    return out


SECRET_ENV = ("HOKMA_SESSION_TOKEN", "HOKMA_TOKEN")
TIER_ALIAS = {"fast": "haiku", "balanced": "sonnet", "deep": "opus"}


def _with_key_helper(args: list[str], helper: str) -> list[str]:
    """Copy the generated settings file next to itself with `apiKeyHelper` added and point `--settings` at the copy.
    The copy is rebuilt on every launch, like the original, inside the protected configuration folder."""
    import json
    from pathlib import Path

    out = list(args)
    if "--settings" in out:
        i = out.index("--settings") + 1
        src = Path(out[i])
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data["apiKeyHelper"] = helper
        dst = src.with_name("settings.engine.json")
        dst.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        out[i] = str(dst)
    return out


class ClaudeCodeSession:
    def __init__(self, proc: ClaudeProcess, ref: str, partial: bool = True, *, subscription: bool = True,
                 source: str = "chat") -> None:
        self._proc = proc
        self._subscription = subscription    # signed in with the Claude subscription (not a key or variables of its own)
        self._source = source                # where a sign-out is seen, for engine.log: chat | scheduler | test
        self._partial = partial          # false for scheduled runs: whole assistant messages, no deltas
        self.session_ref: str | None = ref
        self._interrupted = False
        self._interrupt_seq = 0          # counts stops asked, to tell one asked while send() drained from an old flag
        # Bug 1257: the CLI goes on after its first `result` while an agent started in the background works. When the
        # agent ends it opens a turn of its own to tell the model, and that turn only exists on this pipe.
        self._bg: set[str] = set()       # background tasks of the main thread that have not ended
        self._bg_since = 0.0             # when the first of them started (monotonic), for the wait limit

    @property
    def alive(self) -> bool:
        return self._proc.alive

    @property
    def pid(self) -> int:
        return self._proc._proc.pid

    @property
    def background_pending(self) -> bool:
        """True while something started in the background of the main thread still works."""
        return bool(self._bg)

    def _track(self, msg: dict[str, Any]) -> bool:
        """Keeps the list of background tasks; True for the end of one, which the CLI answers with a turn of its own."""
        tracked = stream.task_track(msg)
        if tracked is None:
            return False
        op, key = tracked
        if op == "add":
            if not self._bg:
                self._bg_since = time.monotonic()
            self._bg.add(key)
            return False
        self._bg.discard(key)
        return op == "done"

    async def _translate(self, msg: dict[str, Any], seen: dict[str, bool]) -> tuple[list[EngineEvent], bool]:
        """One line of the CLI as engine events; the flag is True when the line closes a turn (`result`)."""
        proc = self._proc
        out: list[EngineEvent] = []
        kind = msg["type"]
        if kind == "system" and msg.get("subtype") == "init":
            out.append({"type": "session", "ref": self.session_ref or ""})
        elif kind == "stream_event":
            if stream.is_message_start(msg) and seen["text"]:
                out.append({"type": "message_break"})
            text = stream.text_delta(msg)
            if text:
                seen["text"] = True
                out.append({"type": "text", "text": text})
        elif kind == "assistant":
            if not self._partial:
                whole = stream.assistant_text(msg)
                if whole:
                    if seen["text"]:
                        out.append({"type": "message_break"})
                    seen["text"] = True
                    out.append({"type": "text", "text": whole})
            parent = msg.get("parent_tool_use_id") or ""
            for block in stream.tool_uses(msg):
                out.append({"type": "tool_use", "id": block.get("id", ""), "name": block.get("name", ""),
                            "input": block.get("input") or {}, "parent": parent})
        elif kind == "user":
            parent = msg.get("parent_tool_use_id") or ""
            launched = stream.launch_receipt(msg)
            for res in stream.tool_results(msg):
                out.append({"type": "tool_result", "id": res.get("tool_use_id", ""),
                            "is_error": bool(res.get("is_error")), "text": str(res.get("text") or ""),
                            "parent": parent, "launched": launched})
        elif kind == "system":
            task = stream.task_event(msg)
            if task:
                out.append(task)
        elif kind == "control_request":
            request = msg.get("request") or {}
            request_id = str(msg.get("request_id", ""))
            if request.get("subtype") != "can_use_tool":
                await proc.write(stream.control_error(request_id, "unsupported request"))
            else:
                out.append({"type": "permission_request", "request_id": request_id,
                            "id": str(request.get("tool_use_id", "")), "tool": str(request.get("tool_name", "")),
                            "input": request.get("input") or {}})
        elif kind == "control_cancel_request":
            out.append({"type": "permission_request", "request_id": str(msg.get("request_id", "")), "tool": "",
                        "input": {"cancelled": True}})
        elif kind == "result":
            if stream.is_aborted(msg) or self._interrupted:
                out.append({"type": "done", "status": "stopped"})
            elif msg.get("is_error"):
                # The real text of the failure (a hook that blocked the prompt, an API error) and what the
                # CLI wrote on stderr: shown in the chat and kept in engine.log, never a bare "it failed".
                detail = str(msg.get("result") or msg.get("subtype") or "")
                tail = proc.stderr_tail()
                text = (detail + ("\n" + tail if tail else "")).strip()[:2000]
                code = diagnose.classify_text(None, text)
                signed_out = code == "auth" and self._subscription
                if signed_out:
                    # The session is gone: say it now, so the card and the next turn know (bug 1281, not only the Test button).
                    from hokma.setup import claude as claude_setup

                    await asyncio.to_thread(claude_setup.mark_signed_out, self._source)
                out.append({"type": "error", "code": code, "message": text, **({"claude_session": True} if signed_out else {})})
            else:
                out.append({"type": "done", "status": "complete", "usage": stream.usage_of(msg),
                            "result": "" if seen["text"] else str(msg.get("result") or "")})
            return out, True
        return out, False

    async def _drain_stale(self) -> AsyncIterator[EngineEvent]:
        """Bug 1358: reads and drops whatever the CLI wrote that no turn asked for (a second `result`, a turn it opened by
        itself after the chat stopped waiting for it, a hook that made it answer twice). The CLI answers in order and a
        `result` carries no id of the message it answers, so a line left on the pipe would be taken as the answer to the
        next message: the chat would always be one turn behind. Called before every message is written.

        Two different waits. A turn the CLI left OPEN is read to its `result`; the limit is silence (every line renews
        it) and, when it runs out, OSError: the process is replaced. The turn the CLI OWES after the end of a background
        task is only waited for `STALE_OWED_WAIT`; if it never begins, that is not a failure: it is logged and the
        message goes on. Before the first wait it yields an `engine_notice` so the chat is not mute meanwhile."""
        proc = self._proc
        dropped = 0
        open_turn = False
        deadline = 0.0
        told = False
        while True:
            waiting = open_turn or deadline > 0
            if waiting and not told:
                told = True
                from hokma.i18n import t

                yield {"type": "engine_notice", "message": t("chat.notice.engine_busy")}
            wait = max(deadline - time.monotonic(), 0.001) if waiting else STALE_QUIET
            try:
                msg = await asyncio.wait_for(proc.read(), wait)
            except asyncio.TimeoutError:
                if open_turn:
                    raise OSError("a turn of the CLI from before did not end; the process is replaced") from None
                if waiting:
                    from hokma.engine import errlog

                    errlog.log("claude_code: the turn the CLI owed after a background task did not begin; the message goes on (bug 1358)")
                break
            if msg is None:
                break                                          # closed: the write that follows reports it
            dropped += 1
            owed = self._track(msg)
            kind = msg["type"]
            if kind == "result":
                open_turn, deadline = False, 0.0
            elif kind == "system" and msg.get("subtype") == "init":
                open_turn = True
            elif kind in ("stream_event", "assistant", "user") and not open_turn:
                open_turn = True
            elif kind == "control_request":
                await proc.write(stream.control_error(str(msg.get("request_id", "")), "stale"))
            if open_turn:
                deadline = time.monotonic() + STALE_OPEN_WAIT        # silence is the limit, not the first line
            elif owed:
                deadline = max(deadline, time.monotonic() + STALE_OWED_WAIT)   # the CLI owes a turn for that ending
        if dropped:
            from hokma.engine import errlog

            errlog.log(f"claude_code: {dropped} line(s) left on the pipe by an earlier turn were dropped before the next message (bug 1358)")

    async def send(self, blocks: list[dict[str, Any]]) -> AsyncIterator[EngineEvent]:
        proc = self._proc
        seen = {"text": False}
        seq = self._interrupt_seq
        drained = False
        try:
            async for event in self._drain_stale():
                yield event
            drained = True
            stopped_while_draining = self._interrupt_seq != seq
            # A stop the CLI honoured must not turn every later answer into "stopped" (bug 1358): cleared here, after the
            # drain and right before the write, so a stop asked while the drain waited is still seen.
            self._interrupted = False
            if stopped_while_draining:
                yield {"type": "done", "status": "stopped"}      # the message was never written
                return
            await proc.write(stream.user_message(blocks))
            while True:
                msg = await proc.read()
                if msg is None:
                    break
                self._track(msg)                    # an ending inside a turn is read by that turn: no automatic turn follows
                events, end = await self._translate(msg, seen)
                for event in events:
                    yield event
                if end:
                    if events and events[-1]["type"] != "done":
                        self._bg.clear()                         # a failed turn ends what was waited for
                    return
            if self._interrupted:
                yield {"type": "done", "status": "stopped"}
            else:
                await proc.terminate()
                yield {"type": "error", "code": "engine_exited",
                       "message": f"claude exited with code {proc.returncode}: {proc.stderr_tail()}".strip()}
        except OSError as exc:
            if (self._interrupted if drained else self._interrupt_seq != seq):
                yield {"type": "done", "status": "stopped"}
            else:
                yield {"type": "error", "code": "engine_exited",
                       "message": f"{type(exc).__name__}: {exc} {proc.stderr_tail()}".strip()}

    async def follow(self, grace: float, max_wait: float, init_wait: float = 60.0) -> AsyncIterator[EngineEvent]:
        """What the CLI says after a turn ended while agents started in the background still work (bug 1257). Recorded with CLI
        2.1.332: when such an agent ends, the CLI opens a turn of its own to tell the model (system/init, the model's text,
        result), one per ending; an ending that falls inside a turn is read by that turn and opens none.

        Nothing is written. The lines are the same ones `send()` reads, plus these markers: `bg_notice` (a background
        task ended, the CLI owes a turn), `continuation` (that turn began), `quiet` (`grace` seconds went by after a
        notice or a turn with no new turn: whatever was open is complete), `init_timeout` (the owed turn did not begin
        within `init_wait` seconds of its notice, or within `grace` after a turn that left one owed: two notices merged
        into one turn; nothing is killed, the chat stops waiting for it), `timeout` (a task has worked `max_wait`
        seconds since it started) and `closed` (the process closed its output). `bg_notice`, `continuation` and
        `init_timeout` carry `owed`, how many turns the CLI still owes. It returns when nothing is owed and nothing is open."""
        proc = self._proc
        seen = {"text": False}
        in_turn = False
        group = False
        pending = 0                    # notices whose turn has not begun: the CLI owes one turn per notice
        await_until = 0.0
        quiet_at = time.monotonic() + grace
        try:
            while True:
                now = time.monotonic()
                deadline = (self._bg_since or now) + max_wait if self._bg else float("inf")
                if self._bg and now >= deadline and not in_turn:
                    yield {"type": "timeout"}
                    return
                if in_turn:
                    limit, due = deadline, "timeout"
                else:
                    options = []
                    if group:
                        options.append((quiet_at, "quiet"))
                    if pending:
                        options.append((await_until, "init"))
                    if self._bg:
                        options.append((deadline, "timeout"))
                    if not options:
                        return
                    limit, due = min(options)
                try:
                    msg = await asyncio.wait_for(proc.read(), None if limit == float("inf") else max(limit - now, 0.001))
                except asyncio.TimeoutError:
                    if due == "quiet":
                        group = False
                        yield {"type": "quiet"}
                        continue
                    if due == "init":
                        pending = 0
                        yield {"type": "init_timeout", "owed": 0}
                        continue
                    yield {"type": "timeout"}
                    return
                if msg is None:
                    yield {"type": "closed"}
                    return
                notice = self._track(msg)
                if msg["type"] == "system" and msg.get("subtype") == "init":
                    pending = max(pending - 1, 0)
                    in_turn, group, seen["text"] = True, True, False
                    yield {"type": "continuation", "owed": pending}
                elif notice and not in_turn:
                    pending += 1
                    group, quiet_at = True, time.monotonic() + grace
                    await_until = time.monotonic() + init_wait
                    yield {"type": "bg_notice", "owed": pending}
                events, end = await self._translate(msg, seen)
                for event in events:
                    yield event
                if end:
                    in_turn, group, quiet_at = False, True, time.monotonic() + grace
                    if pending:                                  # a turn owed after one that ended: it follows at once or the notices merged
                        await_until = time.monotonic() + grace
        except OSError as exc:
            if not self._interrupted:
                yield {"type": "error", "code": "engine_exited",
                       "message": f"{type(exc).__name__}: {exc} {proc.stderr_tail()}".strip()}

    async def answer_permission(self, request_id: str, allow: bool, reason: str, tool_input: Any = None) -> None:
        await self._proc.write(stream.permission_reply(request_id, allow, tool_input, reason))

    async def interrupt(self) -> None:
        self._interrupted = True
        self._interrupt_seq += 1
        if self._proc.alive:
            try:
                await self._proc.write(stream.interrupt_request(f"stop-{uuid.uuid4().hex[:8]}"))
            except OSError:
                pass

    async def close(self) -> None:
        await self._proc.terminate()

    def stderr_tail(self) -> str:
        return self._proc.stderr_tail()


class ClaudeCodeAdapter:
    kind = "claude_code"

    def __init__(self, owner: Any) -> None:
        """`owner` has `launch()`, `claude_bin` and `session_token` (the chat engine or the scheduler runner); they
        are read at open time, so a test or an update that swaps them is honoured."""
        self.owner = owner

    def caps(self) -> EngineCaps:
        return {"hooks": True, "os_sandbox": False, "native_subagents": True, "resume": True,
                "images": True, "mcp": True}

    def new_ref(self) -> str:
        return str(uuid.uuid4())

    async def open(self, ctx: EngineContext) -> ClaudeCodeSession:
        try:
            spec = self.owner.launch()
        except Exception as exc:                         # IntegrityError and any failure while preparing settings
            from hokma.kit.launch import IntegrityError

            code = "integrity_check" if isinstance(exc, IntegrityError) else "integrity"
            raise EngineError(code, f"{type(exc).__name__}: {exc}") from exc
        try:
            env = filtered_env()                     # allow list: no provider keys, no Hokma token, no market keys
        except Exception as exc:                     # the PATH or the environment could not be built (WinError 448, bug 1095)
            raise EngineError("env_failed", f"{type(exc).__name__}: {exc}") from exc
        env.update(spec.env)
        spec_args = list(spec.args)
        conn = ctx.connection
        if conn and conn.get("auth_kind") not in (None, "subscription"):
            from hokma.engines import service

            extra_env, helper = service.claude_env_for(conn)
            env.update(extra_env)
            if helper:
                spec_args = _with_key_helper(spec_args, helper)
        env.update(ctx.extra.get("env") or {})
        env.update(modes.work_env(ctx.cwd, ctx.conversation_id, ctx.task_id, ctx.agent or ""))
        claude = getattr(self.owner, "claude_bin", None) or find_claude(env)
        if not claude:
            raise EngineError("claude_not_found", "the `claude` command is not installed or not on PATH "
                              f"(PATH searched: {env.get('PATH', '')[:1500]})")
        ref = ctx.session_ref or self.new_ref()
        flags = ctx.extra.get("base_flags", BASE_FLAGS)
        if ctx.extra.get("no_tools"):                # a model call is a question: no built-in tool and no MCP server for the model to try (bug 1342)
            spec_args = _without_mcp(spec_args)
        argv = [claude, *spec_args, *flags, "--permission-mode",
                modes.flag_for(ctx.mode), "--model", TIER_ALIAS.get(ctx.model, ctx.model)]
        if ctx.extra.get("no_tools"):
            argv += ["--tools", "", "--strict-mcp-config"]
        if ctx.agent:
            argv += ["--agent", ctx.agent]
        if ctx.instructions:                         # Hokma's own text; `--setting-sources user` never loads the folder's
            from hokma.core.config import claude_config_dir
            from hokma.kit import instructions

            try:
                argv += ["--append-system-prompt-file",
                         instructions.write_file(ctx.instructions, claude_config_dir() / "instructions")]
            except OSError as exc:
                raise EngineError("instructions", f"cannot write the instructions file: {exc}") from exc
        if not ctx.extra.get("no_session_flags"):
            argv += ["--resume", ref] if ctx.resume else ["--session-id", ref]
        try:
            proc = await ClaudeProcess.spawn(argv, env, ctx.cwd)
        except OSError as exc:
            raise EngineError("claude_not_found", str(exc)) from exc
        subscription = not conn or conn.get("auth_kind") in (None, "subscription")
        source = str(ctx.extra.get("source") or ("test" if ctx.task_id == "ping" else "scheduler" if ctx.task_id else "chat"))
        return ClaudeCodeSession(proc, ref, partial="--include-partial-messages" in flags, subscription=subscription,
                                 source=source)
