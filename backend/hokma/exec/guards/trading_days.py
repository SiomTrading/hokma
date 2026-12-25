"""No openings on the days the owner chose (SPEC-051 R23 to R26). One function decides the day for the guard, the live engine and the fast sweep: the
calendar day in New York (the exchange's), never the CME session date and never a fixed offset (daylight saving moves). The functions live here, under
`exec.guards`, because the backtest may import this package and no other of `exec`; `hokma.exec.trading_days` re-exports them. Only the entries are
blocked: what reduces or closes a position passes (closing_exempt), and the stop and target orders that already sit at the broker are not sent through here."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from hokma.exec.guards import GuardContext, GuardResult, blocked, passed

TRADING_DAYS_TZ = "America/New_York"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
KEY = "no_trade_days"


def clean_days(value: Any) -> list[str]:
    """The list the owner saved, checked and in week order. Raises ValueError: 1 to 6 different days of mon..sun."""
    if not isinstance(value, (list, tuple)) or not all(isinstance(x, str) for x in value):
        raise ValueError("no_trade_days must be a list of days: mon, tue, wed, thu, fri, sat, sun")
    if not 1 <= len(value) <= 6:
        raise ValueError("no_trade_days must have from 1 to 6 days")
    if len(set(value)) != len(value):
        raise ValueError("no_trade_days must not repeat a day")
    unknown = [x for x in value if x not in DAYS]
    if unknown:
        raise ValueError(f"unknown day in no_trade_days: {unknown[0][:20]}")
    return [d for d in DAYS if d in value]


def day_of(at: datetime) -> str:
    """The day of the week of `at` in New York (a naive datetime is UTC)."""
    moment = at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at
    return DAYS[moment.astimezone(ZoneInfo(TRADING_DAYS_TZ)).weekday()]


def blocked_day(limits: Mapping[str, Any] | None, at: datetime) -> str | None:
    """The day (mon..sun) when `at` falls on a day without openings, or None. The only place that decides it."""
    days = (limits or {}).get(KEY)
    if not days:
        return None
    today = day_of(at)
    return today if today in days else None


class TradingDaysGuard:
    name = "trading_days"
    applies_to_closing = False

    def check(self, ctx: GuardContext) -> GuardResult:
        today = blocked_day(ctx.limits, ctx.now)
        if today is None:
            return passed(self.name, "clear")
        listed = ", ".join(ctx.limits.get(KEY) or ())
        return blocked(self.name, "no_trade_day", f"today is {today} in New York and the desk does not open positions on {listed}")
