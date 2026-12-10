"""What the NinjaTrader 8 bridge knows, shared with the other processes of Hokma (tarea 3711, Hokma 1.7.3).

The AddOns talk to ONE process, the server. The MCP server of the chat tools (kit/trash_mcp.py) is another process, started by Claude: its get_bridge() is an
empty bridge with no AddOn, so every balance and every position the chat read came back null ("ninjatrader_desconectado"). The server writes here, once a second
while it runs, the accounts, readings, positions, orders and executions it holds (a name of an account is not a secret; no token, key or activation is in the
file), and a process that has no AddOn of its own reads it back: only while it is fresh (MAX_AGE seconds) and only to READ. A command (place, modify, cancel,
flatten) is never answered from here: it needs the live socket, so it raises ninjatrader_desconectado as before.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("hokma.nt8")

FILE_NAME = "nt8_live.json"
MAX_AGE = 20.0                      # seconds: older than this, the server is not writing any more and nothing in the file is believed


def dump(teams: list[tuple[str, str, Any, bool]], now: float) -> dict[str, Any]:
    """The file as a dict from (kid, team name, Cache, connected). Only the teams whose AddOn is connected: what an offline team says is not believed anywhere."""
    out = []
    for _kid, name, cache, connected in teams:
        if connected:
            out.append({"name": name, **cache.export()})
    return {"at": now, "teams": out}


def write(folder: Path, data: dict[str, Any]) -> None:
    """Atomic: write to a temporary file and replace, so a reader never sees half a file."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / FILE_NAME
    temp = folder / (FILE_NAME + ".tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)          # born 600: no moment in which it is readable by others
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        out.write(json.dumps(data, separators=(",", ":")))
    os.replace(temp, target)


def read(folder: Path, now: float | None = None) -> dict[str, Any] | None:
    """The file when it is there, well formed and fresh; None otherwise."""
    try:
        data = json.loads((folder / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    at = data.get("at") if isinstance(data, dict) else None
    if isinstance(at, bool) or not isinstance(at, (int, float)) or abs((time.time() if now is None else now) - at) > MAX_AGE:
        return None
    return data if isinstance(data.get("teams"), list) else None
