"""The hard limit of the risk of one trade of a strategy that runs live (SPEC-050 R16 to R19, bug 1359).

A trade of a strategy risks, at most, the half of the smallest daily loss that applies to its account and its desk, and never more than the `max_risk_usd` of the rules of the desk (that one
is already per trade, so it is used whole). The half is `RISK_CAP_SHARE`, in this one place and only over the daily losses. With no cap set there is nothing to refuse."""
from __future__ import annotations

import dataclasses
from decimal import ROUND_DOWN, Decimal
from typing import Any

RISK_CAP_SHARE = Decimal("0.5")
CENT = Decimal("0.01")


@dataclasses.dataclass(frozen=True)
class Cap:
    cap_usd: Decimal
    base_usd: Decimal
    source: str                     # daily_account | daily_desk | max_risk_usd
    why: str                        # the tail of the refusal text: "50% of 400.00 USD of the daily loss of the account" or "max_risk_usd of rule R"

    def to_dict(self) -> dict[str, Any]:
        return {"cap_usd": float(self.cap_usd), "cap_base_usd": float(self.base_usd), "cap_source": self.source}


def money(value: Decimal) -> str:
    return f"{value.quantize(CENT):,.2f}"


def equity_of(database: Any, desk_id: int, account_id: int) -> Decimal | None:
    """The equity of the account now, or None when the broker does not say (the caps that need it are then left out, never guessed)."""
    from hokma.exec import submit

    try:
        with submit.open_broker(database, desk_id, account_id) as live:
            broker, account = live
            value = broker.balance(account.id).equity
        return None if value is None else Decimal(repr(float(value)))
    except Exception:                                                                         # noqa: BLE001
        return None


def daily_loss_cap(database: Any, desk_id: int, account_id: int, equity: Decimal | None) -> tuple[Decimal, str] | None:
    """The smallest daily loss in USD among the rules of the account and of this desk, and who it belongs to (account or desk)."""
    from hokma.exec import live

    found: list[tuple[Decimal, str]] = []
    with database.read() as u:
        rules = live.rules_of_account(u, account_id, with_modes=("restriction", "notice"))
    for rule in rules:
        if rule.metric != "daily_loss" or (rule.scope == "desk" and rule.desk_id != desk_id):
            continue
        try:
            cap = live.cap_of(rule, equity, equity, equity)
        except Exception:                                                                     # noqa: BLE001
            cap = None
        if cap is not None and cap > 0:
            found.append((cap, "daily_desk" if rule.scope == "desk" else "daily_account"))
    return min(found, key=lambda item: item[0]) if found else None


def unmeasured_daily(database: Any, desk_id: int, account_id: int, equity: Decimal | None) -> list[str]:
    """Bug 1359: the daily loss rules of this account and desk that need the equity of the account (a percentage or a scale of steps) when the broker does not say it. Nothing is blocked for
    them (the cap that needs the equity is left out, never guessed); the run says it in its last event as cap_unmeasured. Empty when the equity is known."""
    if equity is not None and equity > 0:
        return []
    from hokma.exec import live

    with database.read() as u:
        rules = live.rules_of_account(u, account_id, with_modes=("restriction", "notice"))
    out: list[str] = []
    for rule in rules:
        if rule.metric != "daily_loss" or (rule.scope == "desk" and rule.desk_id != desk_id):
            continue
        kinds = [name for name, present in (("percentage", rule.pct is not None), ("steps", bool(rule.steps))) if present]
        if kinds:
            out.append(f"{rule.rule_id} ({' and '.join(kinds)})")
    return out


def cap_for(database: Any, desk_id: int, account_id: int, *, equity: Decimal | None = None) -> Cap | None:
    """R17: min(RISK_CAP_SHARE x the smallest daily loss, max_risk_usd of the rules of the desk), whichever exist. None when neither exists."""
    from hokma.exec import levels

    daily = daily_loss_cap(database, desk_id, account_id, equity)
    _, rules = levels.get_level(desk_id, db=database)
    per_trade = None
    if rules and rules.get("max_risk_usd") is not None:
        per_trade = (Decimal(str(rules["max_risk_usd"])), str(rules.get("id") or "rule"))
    half = None if daily is None else (daily[0] * RISK_CAP_SHARE).quantize(CENT, rounding=ROUND_DOWN)
    if per_trade is not None and (half is None or per_trade[0].quantize(CENT, rounding=ROUND_DOWN) <= half):
        return Cap(per_trade[0].quantize(CENT, rounding=ROUND_DOWN), per_trade[0], "max_risk_usd", f"max_risk_usd of rule {per_trade[1]}")
    if daily is None or half is None:
        return None
    share = f"{(RISK_CAP_SHARE * 100):.0f}%"
    what = "the daily loss of the desk" if daily[1] == "daily_desk" else "the daily loss of the account"
    return Cap(half, daily[0], daily[1], f"{share} of {money(daily[0])} USD of {what}")


def entry_risk(sheet: Any, entry: Decimal, stop: Decimal, qty: Decimal) -> Decimal:
    return abs(entry - stop) * Decimal(str(sheet.multiplier)) * abs(qty)
