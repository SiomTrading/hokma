"""Tools in plain text, for a model that has no function calling (bug 1342).

A desk model call runs on an engine (Claude Code, ACP, Codex) that has no way to hand Hokma structured tool calls: the engine
keeps its own tools, and Hokma refuses them. So the tools of a seat go in the system text, with the exact answer that asks for
them, and the answer is read back into tool calls:

    {"tool_calls": [{"name": "data_bars", "arguments": {"symbol": "MSFT"}}]}

`render` writes the system text, `parse` reads an answer. An answer that is not that object (the final report, for one) is not a
tool request, so `parse` returns an empty tuple and the text stays the answer.
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from hokma.llm.jsonx import LLMParseError, extract_json

MAX_CALLS = 6


def render(tools: Sequence[Mapping[str, Any]]) -> str:
    """The text that describes the offered tools and the format of a request for them."""
    lines = ["You have these tools. Hokma runs them for you; you have no other tool and you never run a command, read a file or browse.",
             "To use tools, answer with ONE JSON object and nothing else, exactly in this shape:",
             '{"tool_calls": [{"name": "<tool name>", "arguments": {<arguments of the tool>}}]}',
             f"You may ask for up to {MAX_CALLS} calls in one answer. Hokma answers with the result of each call, and then you go on.",
             "When you have what you need, answer with what the task asks for (not a tool_calls object).", "", "Tools:"]
    for tool in tools:
        schema = tool.get("input_schema") or tool.get("parameters") or {}
        lines.append(f"- {tool.get('name')}: {str(tool.get('description') or '').strip()}")
        lines.append("  arguments (JSON schema): " + json.dumps(schema, sort_keys=True, separators=(",", ":")))
    return "\n".join(lines)


def parse(text: str, tools: Sequence[Mapping[str, Any]], *, first_id: int = 1) -> tuple[tuple[str, dict[str, Any]], ...]:
    """The (name, arguments) pairs an answer asks for; empty when it is not a tool request."""
    try:
        obj = extract_json(text)
    except LLMParseError:
        return ()
    calls = obj.get("tool_calls")
    if not isinstance(calls, list):
        return ()
    names = {str(t.get("name")) for t in tools}
    out: list[tuple[str, dict[str, Any]]] = []
    for item in calls[:MAX_CALLS]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("tool") or "")
        args = item.get("arguments", item.get("input", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        if name in names:
            out.append((name, args if isinstance(args, dict) else {}))
    return tuple(out)


def call_text(calls: Sequence[Any]) -> str:
    """An earlier request of the model, written back in the format it used."""
    return json.dumps({"tool_calls": [{"name": c.name, "arguments": dict(c.arguments)} for c in calls]}, sort_keys=True)
