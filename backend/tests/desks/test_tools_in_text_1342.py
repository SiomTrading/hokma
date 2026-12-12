"""Bug 1342: the analysts' tools reach the model as text and come back as tool calls, on an engine without function calling."""
import json

import pytest
from b7_support import AS_OF, frame_payload, load_registry, spy_bars

from hokma.desks.agents import market
from hokma.desks.core.state import Message, ToolCall
from hokma.desks.swo.graph import ClientChat
from hokma.engines.claude_code import _without_mcp
from hokma.llm import tooltext


@pytest.fixture(autouse=True)
def registry_ready():
    load_registry()


WEEKLY = "indicators.screens.weekly_structure"


def fake_bars(bars):
    rows = [{"date": d.strftime("%Y-%m-%d"), "close": float(r.close)} for d, r in bars.tail(5).iterrows()]
    return lambda **args: {"value": rows, "source": "recorded", "as_of": args["as_of"]}


def report(weekly):
    return {
        "summary": "Weekly structure read on closed bars.",
        "trend": {"daily": "range", "weekly": "range"},
        "levels": [{"kind": "support", "name": "weekly support", "value": weekly["supports"][0], "source": WEEKLY},
                   {"kind": "resistance", "name": "weekly resistance", "value": weekly["resistances"][0], "source": WEEKLY}],
        "scenarios": [{"name": s["name"], "reading": "Read from the weekly structure.", "invalidation_level": s["invalidation"],
                       "invalidation_text": "the weekly close goes through the level"} for s in weekly["scenarios"][:3]],
        "screens": [{"name": "weekly structure", "state": weekly["confirmation"]["verdict"]}],
        "data_gaps": [],
    }


class TextEngine:
    """A model that only speaks text: it answers each turn with the next scripted text and keeps what it was sent."""

    model = "fake"

    def __init__(self, *texts):
        self.texts, self.seen = list(texts), []

    def complete(self, messages, *, schema=None, max_tokens=4096):
        self.seen.append(messages)
        return type("R", (), {"text": self.texts.pop(0)})()


def asks(*calls):
    return json.dumps({"tool_calls": [{"name": n, "arguments": a} for n, a in calls]})


def test_the_offered_tools_are_described_in_the_system_text_and_the_answer_becomes_tool_calls():
    tools = [{"name": "data_bars", "description": "Daily bars.", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}}}]
    engine = TextEngine("Sure.\n```json\n" + asks(("data_bars", {"symbol": "MSFT"})) + "\n```")
    reply = ClientChat(engine).chat("be brief", [Message("user", "go")], tools)
    assert reply.tool_calls == (ToolCall("call_1", "data_bars", {"symbol": "MSFT"}),)
    system = engine.seen[0][0]["content"]
    assert system.startswith("be brief") and "data_bars: Daily bars." in system and '{"tool_calls"' in system


def test_a_final_report_or_an_unknown_tool_is_not_a_tool_request():
    tools = [{"name": "data_bars", "description": "d", "input_schema": {}}]
    assert tooltext.parse('{"summary": "x"}', tools) == ()
    assert tooltext.parse(asks(("bash", {"command": "ls"})), tools) == ()
    assert tooltext.parse("no json here", tools) == ()
    reply = ClientChat(TextEngine('{"summary": "x"}')).chat("s", [Message("user", "go")], tools)
    assert reply.tool_calls == () and reply.content == '{"summary": "x"}'


def test_earlier_calls_and_results_go_back_to_the_model_as_text_in_alternating_turns():
    tools = [{"name": "data_bars", "description": "d", "input_schema": {}}]
    call = ToolCall("call_1", "data_bars", {"symbol": "MSFT"})
    engine = TextEngine("done")
    ClientChat(engine).chat("s", [Message("user", "go"), Message("assistant", "", tool_calls=(call,)),
                                  Message("tool", "rows", tool_call_id="call_1", name="data_bars"),
                                  Message("tool", "more", tool_call_id="call_2", name="quant_call")], tools)
    roles = [m["role"] for m in engine.seen[0]]
    assert roles == ["system", "user", "assistant", "user"]
    assert "data_bars" in engine.seen[0][2]["content"] and "Tool result (data_bars): rows" in engine.seen[0][3]["content"]
    assert "Tool result (quant_call): more" in engine.seen[0][3]["content"]


def test_an_analyst_on_a_text_engine_gets_the_results_of_the_toolbox_and_delivers_with_evidence():
    bars = spy_bars().loc[:"2024-06-14"].tail(400)
    from hokma.desks.agents import analyst_kit as kit

    weekly = market.toolbox(kit.RunContext(1, "SPY", AS_OF, "SWO")).call(
        "quant_call", {"name": WEEKLY, "params": {"bars": frame_payload(bars), "as_of": "2024-06-14"}}).data["value"]
    engine = TextEngine(
        asks(("data_bars", {"symbol": "SPY", "interval": "1D", "start": "2023-11-01", "end": "2024-06-14", "as_of": "2024-06-14"})),
        asks(("quant_call", {"name": WEEKLY, "params": {"bars": frame_payload(bars), "as_of": "2024-06-14"}})),
        json.dumps(report(weekly)))
    result = market.run(ClientChat(engine), desk_id=1, symbol="spy", as_of=AS_OF, handlers={"data_bars": fake_bars(bars)})
    assert result.calls == ("data_bars", "quant_call"), "the tools the analyst called"
    assert result.valid, result.check.problems
    assert any("Tool result (data_bars)" in m["content"] for m in engine.seen[1]) and any("Tool result (quant_call)" in m["content"] for m in engine.seen[2])


def test_a_session_without_tools_has_no_mcp_config():
    assert _without_mcp(["--settings", "s.json", "--mcp-config", "m.json", "--setting-sources", "user"]) == ["--settings", "s.json", "--setting-sources", "user"]
    assert _without_mcp(["--mcp-config=m.json", "--x"]) == ["--x"]
