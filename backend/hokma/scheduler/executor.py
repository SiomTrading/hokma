"""The executor of scheduled tasks as the tools see it (SPEC-035, 3.4).

The executor is the `Scheduler` of `loop.py`: it lives in the process of the app, and the tools of the chat live in another process, so they cannot ask it
anything. Two small files in `<data>/run/` are the whole conversation:

- `scheduler.json`, the heartbeat: the scheduler writes it in every tick (pid, when it started, the last tick, the runs going, the tick length).
  It is "on" when the last tick is no older than three ticks.
- `scheduler.wake`: a tool writes it to say "start the executor if it is down, and look at the jobs now". The watcher of the app reads and removes it.

Nothing here touches the database or a secret.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hokma.core.config import hokma_data_dir

RUN_DIR = "run"
HEARTBEAT = "scheduler.json"
WAKE = "scheduler.wake"
STALE_TICKS = 3                 # a heartbeat older than this many ticks means the loop is not running
START_WAIT = 20.0               # how long `desk_executor_start` waits for a fresh heartbeat
WATCH_SECONDS = 5.0             # how often the app looks for the wake file and for a dead loop


def run_dir() -> Path:
    return hokma_data_dir() / RUN_DIR


def _now() -> datetime:
    return datetime.now(timezone.utc)


def write_heartbeat(started_at: str, running: list[int], tick: float, tasks: list[int] | None = None) -> None:
    """Write the heartbeat atomically. It never raises: a folder that cannot be written only makes the executor look off."""
    beat = {"pid": os.getpid(), "started_at": started_at, "last_tick_at": _now().strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "running": sorted(running), "tasks": sorted(tasks or []), "tick_seconds": tick}
    try:
        folder = run_dir()
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f"{HEARTBEAT}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(beat), encoding="utf-8")
        os.replace(tmp, folder / HEARTBEAT)
    except OSError:
        pass


def read_heartbeat() -> dict[str, Any] | None:
    try:
        beat = json.loads((run_dir() / HEARTBEAT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return beat if isinstance(beat, dict) else None


def age_seconds(beat: dict[str, Any] | None, now: datetime | None = None) -> float | None:
    if not beat or not isinstance(beat.get("last_tick_at"), str):
        return None
    try:
        last = datetime.strptime(beat["last_tick_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return max(0.0, ((now or _now()) - last).total_seconds())


def is_fresh(beat: dict[str, Any] | None, now: datetime | None = None) -> bool:
    age = age_seconds(beat, now)
    try:
        tick = float((beat or {}).get("tick_seconds") or 15.0)
    except (TypeError, ValueError):
        tick = 15.0
    return age is not None and age <= STALE_TICKS * max(tick, 0.05)


def status() -> dict[str, Any]:
    """`{"state": "on" | "off", "last_tick_at", "running", "tasks", "tick_seconds"}`."""
    beat = read_heartbeat()
    on = is_fresh(beat)
    return {"state": "on" if on else "off", "last_tick_at": (beat or {}).get("last_tick_at"), "running": (beat or {}).get("running", []) if on else [],
            "tasks": (beat or {}).get("tasks", []) if on else [], "tick_seconds": (beat or {}).get("tick_seconds")}


def request_wake() -> bool:
    """Ask the app to start the executor if it is down and to look at the jobs now. False when the file could not be written."""
    try:
        folder = run_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / WAKE).write_text(_now().isoformat(), encoding="utf-8")
        return True
    except OSError:
        return False


def take_wake() -> bool:
    """True (and the file is removed) when a tool asked to wake the executor."""
    path = run_dir() / WAKE
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def wait_until_on(timeout: float = START_WAIT, step: float = 0.5) -> bool:
    """Wait, up to `timeout` seconds, for a fresh heartbeat. Used by the tool in the process of the chat."""
    end = time.monotonic() + timeout
    while True:
        if is_fresh(read_heartbeat()):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(step)
