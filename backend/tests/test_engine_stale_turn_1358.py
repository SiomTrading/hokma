"""Bug 1358: Hokma answered the message before the current one.

The CLI answers in order and its `result` has no id of the message it answers. When something was left on the pipe by an
earlier turn (a second `result`, a turn the CLI opened by itself after the chat stopped waiting), the next message read
that as its answer and every later answer stayed one turn behind. Now the pipe is emptied before each message is written."""
import asyncio

import pytest

from engine_support import connect, env, make_client, posix_only, text_of, turn  # noqa: F401

pytestmark = posix_only


@pytest.mark.parametrize("tag", ["[dup]", "[dupresult]"])
def test_a_line_left_by_an_earlier_turn_is_not_the_answer_to_the_next_message(env, tag):
    with make_client(env.engine()) as client, connect(client) as ws:
        first = turn(ws, f"{tag} uno")
        conv_id = first[0]["conversation_id"]
        second = turn(ws, "dos", conversation_id=conv_id)
        third = turn(ws, "tres", conversation_id=conv_id)
    assert text_of(first) == "pong"
    assert text_of(second) == "pong" and "late" not in text_of(second)
    assert "STALE-DUP-RESULT" not in text_of(first) + text_of(second) + text_of(third)     # the leftover result never reaches the chat
    if tag == "[dupresult]":
        log = (env.data / "logs" / "engine.log").read_text(encoding="utf-8")
        assert "left on the pipe by an earlier turn were dropped" in log                    # and the drop is on record
    assert text_of(third) == "pong"
    rows = [(m.role, m.text) for m in env.store.list_messages(conv_id)]
    assert rows == [("user", f"{tag} uno"), ("assistant", "pong"), ("user", "dos"), ("assistant", "pong"),
                    ("user", "tres"), ("assistant", "pong")]


def test_a_stop_the_cli_honoured_does_not_mark_the_next_answers_as_stopped(env):
    from hokma.engines.claude_code import ClaudeCodeSession

    class Proc:
        alive = True

        async def write(self, message):
            pass

        async def read(self):
            await asyncio.sleep(3600)

    session = ClaudeCodeSession(Proc(), "ref")                    # type: ignore[arg-type]
    session._interrupted = True

    async def run():
        gen = session.send([{"type": "text", "text": "x"}])
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0.3)
        flag = session._interrupted
        task.cancel()
        return flag

    assert asyncio.run(run()) is False


class _Proc:
    """A pipe that hands out the given lines, then stays silent."""
    alive = True
    returncode = None

    def __init__(self, lines):
        self.lines = list(lines)
        self.written = []

    async def write(self, message):
        self.written.append(message)

    async def read(self):
        if self.lines:
            return self.lines.pop(0)
        await asyncio.sleep(3600)

    def stderr_tail(self):
        return ""

    async def terminate(self):
        self.alive = False


async def _collect(session, limit=5.0):
    events = []

    async def run():
        async for ev in session.send([{"type": "text", "text": "x"}]):
            events.append(ev)

    try:
        await asyncio.wait_for(run(), limit)
    except asyncio.TimeoutError:
        pass
    return events


def _session(lines, monkeypatch, open_wait=0.3, owed_wait=0.3):
    from hokma.engines import claude_code

    monkeypatch.setattr(claude_code, "STALE_OPEN_WAIT", open_wait)
    monkeypatch.setattr(claude_code, "STALE_OWED_WAIT", owed_wait)
    proc = _Proc(lines)
    return claude_code.ClaudeCodeSession(proc, "ref"), proc      # type: ignore[arg-type]


def test_an_open_turn_that_goes_silent_replaces_the_process_and_says_it_waited(monkeypatch):
    session, proc = _session([{"type": "system", "subtype": "init"}], monkeypatch)
    events = asyncio.run(_collect(session))
    assert events[0]["type"] == "engine_notice"                  # the chat is told before the wait
    assert events[-1]["type"] == "error" and events[-1]["code"] == "engine_exited"
    assert proc.written == []                                    # the message was never written


def test_the_open_turn_limit_is_silence_not_a_fixed_time_from_the_first_line(monkeypatch):
    from hokma.engines import claude_code

    class Slow(_Proc):
        """A line every 0.2 s for 1 s (longer than the limit of 0.45 s), then the result."""
        async def read(self):
            if not self.lines:
                await asyncio.sleep(3600)
            await asyncio.sleep(0.2)
            return self.lines.pop(0)

    monkeypatch.setattr(claude_code, "STALE_OPEN_WAIT", 0.45)
    lines = [{"type": "system", "subtype": "init"}] + [{"type": "stream_event", "event": {}}] * 4 + [{"type": "result", "result": "old"}]
    proc = Slow(lines)
    session = claude_code.ClaudeCodeSession(proc, "ref")         # type: ignore[arg-type]
    events = asyncio.run(_collect(session, 3.0))
    assert not [e for e in events if e["type"] == "error"]
    assert len(proc.written) == 1                                # it drained all of it and then wrote


def test_an_owed_turn_that_never_begins_does_not_kill_the_process(monkeypatch):
    notice = {"type": "system", "subtype": "task_notification", "status": "completed", "task_id": "t1", "tool_use_id": "u1"}
    session, proc = _session([], monkeypatch)
    session._bg = {"t1"}
    session._track = lambda msg: True if msg.get("subtype") == "task_notification" else False     # type: ignore[method-assign]
    proc.lines = [notice]
    events = asyncio.run(_collect(session))
    assert not [e for e in events if e.get("type") == "error"]    # no engine_exited
    assert len(proc.written) == 1                                # the message went on
    assert proc.alive


def test_a_stop_asked_while_the_drain_waits_is_a_stop_and_the_message_is_not_written(monkeypatch):
    session, proc = _session([{"type": "system", "subtype": "init"}], monkeypatch, open_wait=2.0)

    async def run():
        events = []

        async def go():
            async for ev in session.send([{"type": "text", "text": "x"}]):
                events.append(ev)

        task = asyncio.ensure_future(go())
        await asyncio.sleep(0.3)
        await session.interrupt()
        # the CLI honours the stop: it closes the open turn
        proc.lines.append({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": ""})
        await asyncio.wait_for(task, 5.0)
        return events

    events = asyncio.run(run())
    assert events[-1] == {"type": "done", "status": "stopped"}
    assert not [m for m in proc.written if m.get("type") == "user"]
