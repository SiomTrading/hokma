"""What stops an order of an agent that operates alone (task 3783, Hokma 1.8.17).

The owner decided that Hokma operates alone: the agents of a desk send their entries and manage their positions straight to the broker, with no approval and
no button. Only the hard limits stop an order (the orders switch of the broker, the capital of the desk, the stop, the loss of the day, the size, the assets):
an order that crosses one is refused with its reason, it never turns into something that waits for the owner. The one exception is a desk the owner put in
level 2 on purpose ("ask for my approval on every order"), which keeps asking.

`broker.service` applies the same idea to `order_place` (bug 1338); this module is the same idea for the door of the proposals (`hokma.exec.submit`).
"""
from __future__ import annotations

from typing import Any

HARD_FLAGS_PASS = frozenset({"review", "unpriced"})      # the broker reviews and validates the buying power itself; a price that cannot be found does not stop an order
APPROVER = "alone"                                       # the word `send_approved` receives for an order that no one has to approve


def blocking(result: Any) -> str | None:
    """None when the soft conditions of a prefilter result do not stop an order that goes alone; otherwise the reason of the limit that does.

    A guard that answers `needs_owner` carries flags. A broker review or a missing price (`HARD_FLAGS_PASS`) pass; any other flag (a limit of the desk, a rule of
    the owner in notice mode) refuses the order with its own text."""
    why: list[str] = []
    for guard in getattr(result, "results", ()):
        if getattr(guard, "code", None) != "needs_owner":
            continue
        flags = set(getattr(guard, "flags", ()) or ())
        if flags - HARD_FLAGS_PASS:
            why.append(str(getattr(guard, "why", "") or "a limit of the desk"))
    return "; ".join(why) if why else None
