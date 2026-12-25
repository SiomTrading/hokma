"""The rules of an order of a desk (SPEC-015 18.3 and 18.5): a pure function that says whether an order leaves on its own, needs
the owner or is refused. It reads no database and calls no broker: the service gathers the facts (the switch of the broker, the
state and the capital of the desk, the preview of Schwab, the positions, the open orders, the optional limits) and this module
only decides. The same facts give the same answer.

Result of `evaluate`: {"result": "auto" | "needs_owner" | "refused", "why": text in the language of the student,
"code": a stable short id, "flags": [ids of every soft condition found], "numbers": {...}}.

- refused: the switch of the broker is off, the desk is paused or archived, the desk has no account of a broker that trades,
  or Schwab says no (`rejects` or a negative `projectedBuyingPower`). Closing orders and cancellations are refused for these too.
- needs_owner: Schwab asks for a review (`reviews`, `warns`, `alerts`), the order would take what the desk has committed past
  `desks.capital`, an optional limit of 18.5 is on and exceeded, or the order opens a position whose value cannot be worked
  out (a leg without price: `unpriced`, SPEC-015 bug 1223).
- auto: nothing above. A closing order (SELL of a long, BUY of a short, BUY_TO_COVER, `*_TO_CLOSE`, positionEffect CLOSING) and a
  cancellation go out on their own even when the desk is over its capital, so risk can always be reduced.

Design decision (reported): the soft conditions give `needs_owner` in BOTH permission modes. In the "Ask" mode the owner has
already approved the call in the chat, but this extra confirmation is never less safe, and it shows the owner the reason that
Schwab or the desk raised. A closing order is also exempt from every optional limit of 18.5 (a limit must never stop a position
from being reduced); only what Schwab itself raises (reviews, warns, alerts) still asks for the owner.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from hokma.exec import thresholds
from hokma.i18n import t
from hokma.schwab.accounts import OPEN_ORDER_STATUSES

ACTIONS = ("preview", "place", "replace", "cancel")
LIMIT_KEYS = ("max_order_pct", "max_daily_loss_pct", "assets_only", "options_allowed", "short_allowed",
              "extended_hours_allowed", "max_orders_per_day",
              # SPEC-018 (H2): the limits that the filter of hokma.exec applies by code
              "max_position_pct", "cooldown_seconds", "max_drawdown_pct", "capital_floor_usd", "funding", "max_premium_usd",
              "max_margin_pct", "max_weight_pct", "event_windows", "guards",
              # SPEC-051 (B): the days of the week with no new entries (New York time, see hokma.exec.trading_days)
              "no_trade_days",
              # SPEC-020 (H4): exposure caps per symbol and per sector, and the sector of each root
              "max_symbol_pct", "max_sector_pct", "sectors",
              # SPEC-037-A1: the least distance (percent of the price) between a protective stop an agent places alone and the price
              "min_protective_stop_pct",
              # SPEC-026 (A8): a loss or a drawdown in USD that scales with the equity (see hokma.exec.thresholds)
              "daily_loss_steps", "drawdown_steps",
              # SPEC-025: what the rules tab keeps next to the limits; no guard reads them (see hokma.broker.desk_rules)
              "instructions", "proposed", "dismissed", "rule_sources",
              # SPEC-026: restriction or notice of each control (see hokma.broker.rule_modes); read by the pipeline of the guards
              "rule_modes")
META_KEYS = ("instructions", "proposed", "dismissed", "rule_sources", "rule_modes")
RULE_TEXT_MAX = 500
RULE_SOURCES = ("chat", "hand", "suggested")
FUNDING_KEYS = ("daily_loss_usd", "trailing_drawdown_usd", "max_contracts", "consistency_pct")
MAX_EVENT_WINDOWS = 20
MAX_ORDER_PCT = 1000.0
MAX_ORDERS_PER_DAY = 10000
MESSAGE_LIMIT = 300                                                           # text that comes from Schwab, cut


# ---------------------------------------------------------------------------------------------------------- limits

def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf")


def validate_limits(changes: Any, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The limits of a desk after `changes` (18.5). Only the given keys change; a `None` removes a limit (off). Everything is
    checked before anything is saved: raises `ValueError(detail)` for an unknown key or a value out of range.
    Off is the absence of the key. For the three `*_allowed` keys the limit is ON when the value is `False`; `True` is the
    same as off."""
    if not isinstance(changes, Mapping):
        raise ValueError("limits must be an object")
    merged = dict(current or {})
    for key, value in changes.items():
        if key not in LIMIT_KEYS:
            raise ValueError(f"unknown limit: {str(key)[:40]}")
        if value is None:
            merged.pop(key, None)
        elif key == "max_order_pct":
            if not _is_number(value) or not 0 < value <= MAX_ORDER_PCT:
                raise ValueError(f"max_order_pct must be a number above 0 and up to {MAX_ORDER_PCT:g}")
            merged[key] = float(value)
        elif key == "max_daily_loss_pct":
            if not _is_number(value) or not 0 < value <= 100:
                raise ValueError("max_daily_loss_pct must be a number above 0 and up to 100")
            merged[key] = float(value)
        elif key == "max_orders_per_day":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_ORDERS_PER_DAY:
                raise ValueError(f"max_orders_per_day must be a whole number from 1 to {MAX_ORDERS_PER_DAY}")
            merged[key] = value
        elif key in ("max_symbol_pct", "max_sector_pct"):
            if not _is_number(value) or not 0 < value <= 100:
                raise ValueError(f"{key} must be a number above 0 and up to 100")
            merged[key] = float(value)
        elif key == "min_protective_stop_pct":
            if not _is_number(value) or not 0 <= value <= 50:
                raise ValueError("min_protective_stop_pct must be a number from 0 to 50")
            merged[key] = float(value)
        elif key == "sectors":
            merged[key] = _validate_sectors(value)
        elif key in ("max_position_pct", "max_margin_pct", "max_weight_pct", "max_premium_usd"):
            top = MAX_ORDER_PCT if key == "max_position_pct" else (100 if key in ("max_weight_pct", "max_margin_pct") else 1e12)
            if not _is_number(value) or not 0 < value <= top:
                raise ValueError(f"{key} must be a number above 0 and up to {top:g}")
            merged[key] = float(value)
        elif key == "max_drawdown_pct":
            if not _is_number(value) or not 0 < value <= 100:
                raise ValueError("max_drawdown_pct must be a number above 0 and up to 100")
            merged[key] = float(value)
        elif key == "capital_floor_usd":
            if not _is_number(value) or value < 0:
                raise ValueError("capital_floor_usd must be a number of 0 or more")
            merged[key] = float(value)
        elif key == "cooldown_seconds":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 86400:
                raise ValueError("cooldown_seconds must be a whole number from 0 to 86400")
            merged[key] = value
        elif key == "funding":
            merged[key] = _validate_funding(value)
        elif key in ("daily_loss_steps", "drawdown_steps"):
            merged[key] = thresholds.clean_steps(value)
        elif key == "event_windows":
            merged[key] = _validate_windows(value)
        elif key == "no_trade_days":
            from hokma.exec import trading_days

            merged[key] = trading_days.clean_days(value)
        elif key == "guards":
            from hokma.exec.guards import registry

            merged[key] = registry.validate_types(value)
        elif key in META_KEYS:
            merged[key] = _validate_meta(key, value)
        else:                                                  # assets_only and the three *_allowed
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
            merged[key] = value
    return merged


def _validate_funding(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError("funding must be an object with at least one rule")
    out: dict[str, Any] = {}
    for key, item in value.items():
        if key not in FUNDING_KEYS:
            raise ValueError(f"unknown funding rule: {str(key)[:40]}")
        if key == "max_contracts":
            if isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= 100000:
                raise ValueError("funding.max_contracts must be a whole number from 1 to 100000")
        elif key == "consistency_pct":
            if not _is_number(item) or not 0 < item <= 100:
                raise ValueError("funding.consistency_pct must be a number above 0 and up to 100")
        elif not _is_number(item) or not 0 < item <= 1e12:
            raise ValueError(f"funding.{key} must be a number above 0")
        out[key] = item if key == "max_contracts" else float(item)
    return out


MAX_SECTOR_ROOTS = 500


def _validate_sectors(value: Any) -> dict[str, str]:
    """The sector of each root (`{"AAPL": "technology"}`): names of 1 to 40 letters, digits, - and _, at most MAX_SECTOR_ROOTS roots."""
    if not isinstance(value, Mapping) or not 1 <= len(value) <= MAX_SECTOR_ROOTS:
        raise ValueError(f"sectors is an object with 1 to {MAX_SECTOR_ROOTS} roots")
    out: dict[str, str] = {}
    for root, sector in value.items():
        if not isinstance(root, str) or not 1 <= len(root.strip()) <= 40 or not isinstance(sector, str) \
                or not sector.replace("-", "").replace("_", "").isalnum() or not 1 <= len(sector) <= 40:
            raise ValueError("a sector entry is a root of 1 to 40 characters and a sector name of 1 to 40 letters, digits, - and _")
        out[root.strip().upper()] = sector.lower()
    return out


def _validate_windows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_EVENT_WINDOWS:
        raise ValueError(f"event_windows must be a list of at most {MAX_EVENT_WINDOWS} windows")
    out = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) - {"match", "minutes_before", "minutes_after"}:
            raise ValueError("an event window is {match, minutes_before, minutes_after}")
        word = item.get("match")
        if not isinstance(word, str) or not 1 <= len(word.strip()) <= 40:
            raise ValueError("an event window needs a match word of 1 to 40 characters")
        window = {"match": word.strip()}
        for key in ("minutes_before", "minutes_after"):
            minutes = item.get(key, 0)
            if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 1440:
                raise ValueError(f"{key} must be a whole number of minutes from 0 to 1440")
            window[key] = minutes
        out.append(window)
    return out


def _validate_meta(key: str, value: Any) -> Any:
    """The notes of the rules tab: instructions, proposals of the chief, dismissed suggestions and where each rule came from."""
    if key == "dismissed":
        if not isinstance(value, list) or len(value) > 60 or not all(isinstance(x, str) and 0 < len(x) <= 40 for x in value):
            raise ValueError("dismissed must be a list of up to 60 ids")
        return list(dict.fromkeys(value))
    if key == "rule_modes":
        from hokma.broker import rule_modes

        return rule_modes.clean_modes(value)
    if key == "rule_sources":
        if not isinstance(value, Mapping) or len(value) > 80 or not all(
                isinstance(k, str) and 0 < len(k) <= 60 and v in RULE_SOURCES for k, v in value.items()):
            raise ValueError("rule_sources must map a rule id to chat, hand or suggested")
        return dict(value)
    top = 40 if key == "instructions" else 20
    if not isinstance(value, list) or len(value) > top:
        raise ValueError(f"{key} must be a list of at most {top} items")
    out = []
    for item in value:
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or not isinstance(item.get("text"), str) \
                or len(item["text"]) > RULE_TEXT_MAX:
            raise ValueError(f"every item of {key} needs an id and a text of up to {RULE_TEXT_MAX} characters")
        out.append(dict(item))
    return out


NUMERIC_LIMITS = ("max_order_pct", "max_daily_loss_pct", "max_orders_per_day")      # smaller is stricter; absent is off
SMALLER_IS_STRICTER = ("max_position_pct", "max_drawdown_pct", "max_premium_usd", "max_margin_pct", "max_weight_pct", "max_symbol_pct", "max_sector_pct")
LARGER_IS_STRICTER = ("cooldown_seconds", "capital_floor_usd", "min_protective_stop_pct")      # a longer pause and a higher floor are stricter; absent is off
# A limit that rules with a value while it is absent: for the comparison an absent (or null) limit is worth this value, not "off".
# The only source of these defaults; hokma.broker.management reads it too.
EFFECTIVE_DEFAULTS = {"min_protective_stop_pct": 0.25}
FLAG_LIMITS = {"assets_only": True, "options_allowed": False, "short_allowed": False, "extended_hours_allowed": False}
# for a flag limit the value that turns it ON (assets_only is on when True; the three *_allowed are on when False)


def _loss_loosened(old: Mapping[str, Any], new: Mapping[str, Any], fixed: str, steps_key: str) -> bool:
    """A USD loss or drawdown (fixed, or a scale of steps, or both) is loosened when, at any point of the equity (the breaks of both scales,
    and the equity now), the cap of `new` is above the cap of `old`, or when it was set and now it is not. The cap at a point is the smaller of
    the fixed USD and the step, as the account guard applies it."""
    was_fixed, now_fixed = (old.get("funding") or {}).get(fixed), (new.get("funding") or {}).get(fixed)
    was_steps, now_steps = old.get(steps_key), new.get(steps_key)
    if was_fixed is None and not was_steps:
        return False
    if now_fixed is None and not now_steps:
        return True
    points = {Decimal(str(s["up_to_equity"])) for s in (was_steps or []) + (now_steps or [])}
    points |= {p + Decimal("0.01") for p in points}                     # the first value past each break, where the next step starts
    points.add(Decimal(1))
    for base in points:
        was = thresholds.effective_usd(was_fixed, was_steps, base)
        now = thresholds.effective_usd(now_fixed, now_steps, base)
        if was is not None and (now is None or now > was):
            return True
    return False


def loosened_limits(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> list[str]:
    """The keys of the limits of a desk that `after` loosens against `before` (SPEC-015 bug 1220): a limit turned off, or a
    number raised, or a flag that stops being on. Adding a limit or making a number smaller is stricter and is not listed.
    Compared value against value, so splitting a change into steps or giving it through another field cannot hide a loosening."""
    old, new = before or {}, after or {}
    out = []
    for key in NUMERIC_LIMITS:
        was, now = old.get(key), new.get(key)
        if was is not None and (now is None or now > was):
            out.append(key)
    for key, on in FLAG_LIMITS.items():
        if old.get(key) is on and new.get(key) is not on:
            out.append(key)
    for key in SMALLER_IS_STRICTER:
        was, now = old.get(key), new.get(key)
        if was is not None and (now is None or now > was):
            out.append(key)
    for key in LARGER_IS_STRICTER:
        was, now = old.get(key), new.get(key)
        if key in EFFECTIVE_DEFAULTS:           # absent rules with its default, so lowering it from absent is a loosening
            was = EFFECTIVE_DEFAULTS[key] if was is None else was
            now = EFFECTIVE_DEFAULTS[key] if now is None else now
        if was is not None and (now is None or now < was):
            out.append(key)
    old_sectors, new_sectors = old.get("sectors") or {}, new.get("sectors") or {}
    cap_active = old.get("max_sector_pct") is not None or new.get("max_sector_pct") is not None
    # moving a root to another sector, or out of the map, hides its weight from the cap; with a sector cap active a root that was not in
    # the map is a loosening too (it enters a sector the owner did not choose): only the owner adds roots
    if any(new_sectors.get(root) != sector for root, sector in old_sectors.items()) or \
            (cap_active and any(root not in old_sectors for root in new_sectors)):
        out.append("sectors")
    for fixed, steps_key, key in (("daily_loss_usd", "daily_loss_steps", "daily_loss"), ("trailing_drawdown_usd", "drawdown_steps", "drawdown")):
        if _loss_loosened(old, new, fixed, steps_key):
            out.append(steps_key if old.get(steps_key) or new.get(steps_key) else f"funding.{fixed}")
    was_f, now_f = old.get("funding") or {}, new.get("funding") or {}
    for key in FUNDING_KEYS:
        if key in ("daily_loss_usd", "trailing_drawdown_usd"):
            continue            # a USD loss or drawdown is compared with its steps above
        if was_f.get(key) is not None and (now_f.get(key) is None or now_f[key] > was_f[key]):
            out.append(f"funding.{key}")
    for window in old.get("event_windows") or []:
        match = [w for w in (new.get("event_windows") or []) if w.get("match") == window.get("match")]
        if not match or all(w.get("minutes_before", 0) < window.get("minutes_before", 0)
                            or w.get("minutes_after", 0) < window.get("minutes_after", 0) for w in match):
            out.append("event_windows")
            break
    if set(old.get("no_trade_days") or ()) - set(new.get("no_trade_days") or ()):
        out.append("no_trade_days")          # a day taken out of the list, or the rule removed, lets the desk open again
    from hokma.exec.guards import registry

    def effective(limits: Mapping[str, Any]) -> set[str]:
        listed = limits.get("guards")
        return set(registry.known_types()) if listed is None else set(listed) | set(registry.ALWAYS)

    from hokma.broker import rule_modes

    out.extend(rule_modes.loosened_modes(old, new))
    if not effective(old) <= effective(new):          # absent means every known type: dropping any of them loosens
        out.append("guards")
    return out


# ------------------------------------------------------------------------------------------------------------ facts

def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value else None
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _sym(symbol: Any) -> str:
    return str(symbol or "").replace(" ", "").upper()


def _nodes(order: Any) -> Iterable[Mapping]:
    """The order and every nested `childOrderStrategies`, parents first."""
    if isinstance(order, Mapping):
        yield order
        for child in order.get("childOrderStrategies") or []:
            yield from _nodes(child)


def _legs(node: Mapping) -> list[dict[str, Any]]:
    out = []
    for leg in node.get("orderLegCollection") or []:
        if not isinstance(leg, Mapping):
            continue
        instrument = leg.get("instrument") if isinstance(leg.get("instrument"), Mapping) else {}
        asset = instrument.get("assetType")
        symbol = str(instrument.get("symbol") or "")
        underlying = instrument.get("underlyingSymbol") or (symbol[:6].strip() if asset == "OPTION" else symbol)
        out.append({"symbol": symbol, "asset": asset, "underlying": str(underlying), "instruction": leg.get("instruction"),
                    "effect": leg.get("positionEffect"), "qty": _num(leg.get("quantity")),
                    "all_shares": leg.get("quantityType") == "ALL_SHARES",
                    "mult": _num(instrument.get("optionMultiplier")) or (100.0 if asset == "OPTION" else 1.0)})
    return out


def _position_map(positions: Iterable[Any] | None) -> dict[str, tuple[float, float]] | None:
    """symbol -> (long quantity, short quantity). None when the positions could not be read: nothing then counts as a reduction."""
    if positions is None:
        return None
    out: dict[str, tuple[float, float]] = {}
    for p in positions:
        long_q, short_q = _num(_get(p, "long_qty")), _num(_get(p, "short_qty"))
        if long_q is None and short_q is None:
            net = _num(_get(p, "qty")) or 0.0
            long_q, short_q = max(net, 0.0), max(-net, 0.0)
        key = _sym(_get(p, "symbol"))
        old = out.get(key, (0.0, 0.0))
        out[key] = (old[0] + (long_q or 0.0), old[1] + (short_q or 0.0))
    return out


# What a leg may reduce. The name of an instruction (a TO_CLOSE, a CLOSING effect) is never believed: a leg reduces only a position the broker
# reports, on the same symbol (the same contract for an option), on the opposite side, and for no more than what is held.
REDUCE_LONG = ("SELL", "SELL_TO_CLOSE")
REDUCE_SHORT = ("BUY", "BUY_TO_COVER", "BUY_TO_CLOSE")
CREDIT_LONG = ("BUY", "BUY_TO_OPEN")                 # what a root leg gives its exits (a TRIGGER) once it fills
CREDIT_SHORT = ("SELL_SHORT", "SELL_SHORT_EXEMPT", "SELL_TO_OPEN")
SELL_SIDE = ("SELL", "SELL_TO_CLOSE", "SELL_SHORT", "SELL_SHORT_EXEMPT", "SELL_TO_OPEN")
_EPS = 1e-9


def _reduces(leg: Mapping, left: dict[str, tuple[float, float]] | None) -> bool:
    """Whether the leg reduces a position that is really held, and takes what it reduces out of `left` (so two legs cannot reduce the same
    shares twice). False when the positions are unknown, the symbol is not held, the side is the same, or the quantity is above what is left."""
    if left is None:
        return False
    instruction = leg["instruction"]
    if instruction in REDUCE_LONG:
        side = 0
    elif instruction in REDUCE_SHORT:
        side = 1
    else:
        return False
    key = _sym(leg["symbol"])
    pair = left.get(key, (0.0, 0.0))
    have = pair[side]
    if have <= 0:
        return False
    if leg["all_shares"]:
        if leg["asset"] != "EQUITY":
            return False
        qty = have
    else:
        qty = leg["qty"]
    if qty is None or qty <= 0 or qty > have + _EPS:
        return False
    left[key] = (have - qty, pair[1]) if side == 0 else (pair[0], have - qty)
    return True


def _merge_min(into: dict[str, tuple[float, float]], branches: list[dict[str, tuple[float, float]]]) -> None:
    """The branches of an OCO are alternatives: the account keeps the least that is left after any of them."""
    for key in {k for b in branches for k in b}:
        into[key] = (min(b.get(key, into.get(key, (0.0, 0.0)))[0] for b in branches),
                     min(b.get(key, into.get(key, (0.0, 0.0)))[1] for b in branches))


def _classify(order: Any, held: Mapping[str, tuple[float, float]] | None) -> list[tuple[Mapping, list[dict[str, Any]], list[bool]]]:
    """Every node of the order, parents first, with its legs and, for each leg, whether it reduces a real position. A leg of an exit under
    an entry (TRIGGER) reduces what that entry opens. `held` None (positions unreadable): nothing reduces."""
    out: list[tuple[Mapping, list[dict[str, Any]], list[bool]]] = []

    def walk(node: Mapping, left: dict[str, tuple[float, float]] | None) -> None:
        legs = _legs(node)
        flags = [_reduces(leg, left) for leg in legs]
        out.append((node, legs, flags))
        children = [c for c in node.get("childOrderStrategies") or [] if isinstance(c, Mapping)]
        if not children:
            return
        scope = None if left is None else dict(left)
        credited = False
        if scope is not None:
            for leg, closes in zip(legs, flags):
                if closes or leg["qty"] is None:
                    continue
                key = _sym(leg["symbol"])
                pair = scope.get(key, (0.0, 0.0))
                if leg["instruction"] in CREDIT_LONG:
                    scope[key], credited = (pair[0] + leg["qty"], pair[1]), True
                elif leg["instruction"] in CREDIT_SHORT:
                    scope[key], credited = (pair[0], pair[1] + leg["qty"]), True
        if str(node.get("orderStrategyType") or "").upper() == "OCO" and scope is not None:
            branches = []
            for child in children:
                copy = dict(scope)
                walk(child, copy)
                branches.append(copy)
            _merge_min(scope, branches)
        else:
            for child in children:
                walk(child, scope)
        if left is not None and scope is not None and not credited:
            left.clear()
            left.update(scope)

    if isinstance(order, Mapping):
        walk(order, None if held is None else dict(held))
    return out


def _opens_short(leg: Mapping, closes: bool) -> bool:
    """A sale that reduces nothing the account holds is a short leg (an instruction that says to close changes nothing)."""
    return leg["instruction"] in SELL_SIDE and not closes


def order_facts(order: Any, positions: Iterable[Any] | None = ()) -> dict[str, Any]:
    """What a request does: every leg of every node, split in closing and opening, and its symbols, underlyings, sessions,
    options and short legs. `closing` is true only when it has legs and EVERY one reduces a position the broker reports (same symbol,
    opposite side, quantity within what is held). `positions` None means they could not be read: nothing is closing."""
    held = _position_map(positions)
    opening: list[dict] = []
    closing: list[dict] = []
    shorts = False
    sessions: set[str] = set()
    for node, legs, flags in _classify(order, held):
        if node.get("session"):
            sessions.add(str(node["session"]))
        for leg, closes in zip(legs, flags):
            (closing if closes else opening).append(leg)
            shorts = shorts or _opens_short(leg, closes)
    legs = opening + closing
    return {"opening": opening, "closing_legs": closing, "closing": bool(legs) and not opening,
            "symbols": sorted({leg["symbol"] for leg in legs if leg["symbol"]}),
            "underlyings": sorted({leg["underlying"].upper() for leg in legs if leg["underlying"]}),
            "has_option": any(leg["asset"] == "OPTION" for leg in legs),
            "has_short": shorts,
            "sessions": sorted(sessions)}


def derive_marks(positions: Iterable[Any], preview: Any = None) -> dict[str, float]:
    """Prices for the orders that have none: the mark of each position (market value over quantity and multiplier) and the
    mark, last or ask of each leg of the preview."""
    marks: dict[str, float] = {}
    for p in positions:
        held = abs(_num(_get(p, "qty")) or 0.0) * (_num(_get(p, "multiplier")) or 1.0)
        value = _num(_get(p, "market_value"))
        if value is not None and held:
            marks[_sym(_get(p, "symbol"))] = abs(value) / held
    for leg in (_get(_get(preview, "orderStrategy") or {}, "orderLegs") or []):
        price = next((_num(_get(leg, k)) for k in ("markPrice", "lastPrice", "askPrice") if _num(_get(leg, k)) is not None), None)
        symbol = _get(leg, "finalSymbol")
        if price is not None and isinstance(symbol, str):
            marks.setdefault(_sym(symbol), price)
    return marks


def _nodes_value(order: Any, held: Mapping[str, tuple[float, float]] | None, marks: Mapping[str, float]) -> tuple[float, list[str]]:
    """The value of what an order OPENS (limit price, else stop, else mark, times quantity and multiplier), and the symbols
    that had no price. A net price of a multi leg order (vertical, condor...) is per spread, so it counts once."""
    total, unpriced = 0.0, []
    for node, every, flags in _classify(order, held):
        legs = [leg for leg, closes in zip(every, flags) if not closes]
        if not legs:
            continue
        price = _num(node.get("price"))
        if price is None:
            price = _num(node.get("stopPrice"))
        if len(every) > 1 and price is not None:
            spreads = min((leg["qty"] for leg in every if leg["qty"]), default=1.0)
            total += abs(price) * spreads * (100.0 if any(leg["asset"] == "OPTION" for leg in every) else 1.0)
            continue
        for leg in legs:
            each = price if price is not None else _num(marks.get(_sym(leg["symbol"])))
            if each is None or leg["qty"] is None:
                unpriced.append(leg["symbol"])
                continue
            total += abs(each) * leg["qty"] * leg["mult"]
    return total, unpriced


# ----------------------------------------------------------------------------------------------------------- results

def _result(result: str, code: str, why: str, flags: Sequence[str] = (), **numbers: Any) -> dict[str, Any]:
    return {"result": result, "why": why, "code": code, "flags": list(flags), "numbers": numbers}


def _messages(details: Any) -> str:
    out = []
    for item in details or []:
        if isinstance(item, Mapping):
            text = item.get("message") or item.get("activityMessage") or item.get("validationRuleName")
            if text:
                out.append(str(text)[:MESSAGE_LIMIT])
    return "; ".join(out)


def _money(value: float) -> str:
    return f"{value:,.2f}"

# --------------------------------------------------------------------------------------------------------- evaluate

def gate(orders_enabled: bool, desk_status: str, account_ok: bool, account_state: str = "ok") -> dict[str, Any] | None:
    """The first three rows of 18.3: no account of a broker that trades, the switch of the broker off, the desk paused or
    archived. They need no preview, so the service can refuse before it calls the broker. None when none of them applies.
    `account_ok` is about the account the order resolved to (SPEC-027 section 5), not about the desk; `account_state` is
    `needs_account` when the desk has accounts and the strategy of the order has none."""
    if account_state == "needs_account":
        return _result("refused", "needs_account", t("broker.err.needs_account"))
    if not account_ok:
        return _result("refused", "no_trading_account", t("broker.err.no_trading_account"))
    if not orders_enabled:
        return _result("refused", "orders_off", t("broker.err.orders_off"))
    if desk_status in ("paused", "archived"):
        return _result("refused", "desk_inactive", t("broker.err.desk_inactive"))
    return None


def evaluate(*, action: str, orders_enabled: bool, desk_status: str, account_ok: bool, order: Any = None,
             preview: Mapping[str, Any] | None = None, capital: float | None = 0.0, equity: float | None = None, positions: Sequence[Any] | None = (),
             open_orders: Sequence[Any] = (), limits: Mapping[str, Any] | None = None, assets: Iterable[str] = (),
             orders_today: int = 0, marks: Mapping[str, float] | None = None,
             replaces_order_id: Any = None) -> dict[str, Any]:
    """The table of 18.3 and the limits of 18.5.

    action: "preview", "place", "replace" or "cancel". orders_enabled: the switch of the broker of the account. desk_status:
    "active", "paused" or "archived". account_ok: the desk has an active account of a broker that takes orders. order: the
    request (REF B.1). preview: the `PreviewOrder` as JSON (REF B.2). capital: `desks.capital` (None: the desk has none). equity: the equity of the account that runs the order, the base of the
    percent limits when the desk has no capital. positions: `Position` objects
    of the account. open_orders: `Order` objects of the account (those that are not open are ignored). limits: the desk's
    optional limits (empty means none). assets: the symbols of `desk_assets`. orders_today: orders sent today by the desk.
    marks: symbol -> price for orders without a price, over the ones derived from the positions and the preview.
    replaces_order_id: that open order is not counted (it is being replaced).
    """
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    refusal = gate(orders_enabled, desk_status, account_ok)
    if refusal is not None:
        return refusal
    if action == "cancel":
        return _result("auto", "ok", "")

    validation = _get(preview, "orderValidationResult") or {}
    balance = _get(_get(preview, "orderStrategy") or {}, "orderBalance") or {}
    if _get(validation, "rejects"):
        reason = _messages(_get(validation, "rejects")) or t("broker.reason.no_detail")
        return _result("refused", "rejected", t("broker.err.rejected", reason=reason))
    power = _num(_get(balance, "projectedBuyingPower"))
    if power is not None and power < 0:
        return _result("refused", "rejected", t("broker.err.rejected", reason=t("broker.reason.buying_power", value=_money(power))))

    numbers: dict[str, Any] = {}
    held = _position_map(positions)
    facts = order_facts(order, positions)
    limits = limits or {}
    marks = {**derive_marks(positions or (), preview), **{_sym(k): v for k, v in (marks or {}).items()}}
    flags: list[tuple[str, str]] = []
    if positions is None:                                      # what the account holds could not be read: nothing can be called a reduction
        flags.append(("positions_unreadable", t("broker.why.positions_unreadable")))

    if any(_get(validation, key) for key in ("reviews", "warns", "alerts")):
        review = "; ".join(m for m in (_messages(_get(validation, key)) for key in ("reviews", "warns", "alerts")) if m)
        flags.append(("review", t("broker.why.review", detail=review or t("broker.reason.no_detail"))))

    if not facts["closing"]:                                   # a closing order is exempt from capital and from the limits
        order_value = abs(_num(_get(balance, "orderValue")) or 0.0)
        if order_value == 0.0:
            order_value, unpriced = _nodes_value(order, held, marks)
            numbers["unpriced"] = unpriced
        numbers["order_value"] = order_value
        flags += _soft_flags(facts, limits, assets, capital, equity, positions or (), open_orders, held, marks, order_value,
                             orders_today, replaces_order_id, numbers)
        if numbers.get("unpriced"):                            # a value that cannot be worked out cannot be held to the capital
            symbols = ", ".join(sorted({_sym(s) for s in numbers["unpriced"] if s}) or ["?"])
            flags.append(("unpriced", t("broker.why.unpriced", symbols=symbols)))

    if flags:
        return {**_result("needs_owner", flags[0][0], "; ".join(text for _code, text in flags),
                          [code for code, _text in flags], **numbers), "texts": dict(flags)}
    return _result("auto", "ok", "", **numbers)


MARGIN_ASSETS = frozenset({"FUTURE", "CFD"})


def _on_margin_leg(leg: Mapping[str, Any]) -> bool:
    """A leg that is paid with margin and not with its value (bug 1334): a future, a CFD or a sold option. The premium of a bought option is its value and counts."""
    return leg["asset"] in MARGIN_ASSETS or (leg["asset"] == "OPTION" and str(leg.get("instruction") or "").upper().startswith("SELL"))


def _on_margin_position(p: Any) -> bool:
    asset = str(_get(p, "asset_type") or "").upper()
    return asset in MARGIN_ASSETS or (asset == "OPTION" and (_num(_get(p, "qty")) or 0.0) < 0)


def _soft_flags(facts: Mapping[str, Any], limits: Mapping[str, Any], assets: Iterable[str], capital: float | None,
                equity: float | None, positions: Sequence[Any], open_orders: Sequence[Any], held: Mapping[str, tuple[float, float]],
                marks: Mapping[str, float], order_value: float, orders_today: int, replaces_order_id: Any,
                numbers: dict[str, Any]) -> list[tuple[str, str]]:
    flags: list[tuple[str, str]] = []
    in_positions = sum(abs(_num(_get(p, "market_value")) or 0.0) for p in positions)
    in_orders = 0.0
    for open_order in open_orders:
        if str(_get(open_order, "status") or "") not in OPEN_ORDER_STATUSES:
            continue
        if replaces_order_id is not None and str(_get(open_order, "order_id")) == str(replaces_order_id):
            continue
        value, _missing = _nodes_value(_get(open_order, "data") or {}, held, marks)
        in_orders += value
    committed = in_positions + in_orders + order_value
    # bug 1334 (futures): the notional of a future, a CFD or a sold option is not what the account has to hold (the margin is), so with no capital in the desk the ceiling by
    # the value of the account measures shares, ETFs, crypto and the premium of a bought option, and the broker validates the margin of the rest, as with an order with no price.
    derivative = any(_on_margin_leg(leg) for leg in facts["opening"])
    cash_committed = committed
    if capital is None:
        cash_committed = (sum(abs(_num(_get(p, "market_value")) or 0.0) for p in positions if not _on_margin_position(p))
                          + sum(_nodes_value(_get(o, "data") or {}, held, marks)[0] for o in open_orders
                                if str(_get(o, "status") or "") in OPEN_ORDER_STATUSES
                                and not (replaces_order_id is not None and str(_get(o, "order_id")) == str(replaces_order_id))
                                and not any(_on_margin_leg(leg) for n in _nodes(_get(o, "data") or {}) for leg in _legs(n)))
                          + (0.0 if derivative else order_value))
    numbers.update(committed=committed, capital=capital, in_positions=in_positions, in_open_orders=in_orders)
    # bug 1334: a desk without capital (SPEC-027) takes as its ceiling the value of the account that the broker reports (Hokma does not compute it: it reads it).
    # With neither one there is no ceiling to hold the order to, and an order of an agent is refused (a hard flag, see HARD_FLAGS_PASS in the service).
    ceiling = capital if capital is not None else (equity if equity is not None and equity > 0 else None)
    numbers["ceiling"] = ceiling
    if capital is None and derivative:
        pass                                                           # futures and options: no ceiling by notional, the broker validates the margin
    elif ceiling is None:
        flags.append(("no_capital_base", t("broker.why.no_capital_base")))
    elif committed > ceiling if capital is not None else cash_committed > ceiling:
        flags.append(("capital", t("broker.why.capital", committed=_money(committed if capital is not None else cash_committed), capital=_money(ceiling))))
    # what a percent limit is a percent of: the capital of the desk, else the equity of the account. With neither it cannot be
    # measured, and a limit that cannot be measured is not skipped: the order waits for the owner.
    base = capital if capital is not None and capital > 0 else (equity if equity is not None and equity > 0 else None)
    numbers["pct_base"] = base
    if base is None and (limits.get("max_order_pct") is not None or limits.get("max_daily_loss_pct") is not None):
        flags.append(("pct_base", t("broker.why.pct_base")))
    capital = base or 0.0

    pct = limits.get("max_order_pct")
    if pct is not None and capital > 0 and order_value > capital * pct / 100.0:
        flags.append(("max_order_pct", t("broker.why.max_order_pct", value=_money(order_value), pct=f"{pct:g}")))

    loss_pct = limits.get("max_daily_loss_pct")
    if loss_pct is not None:
        day = sum(_num(_get(p, "day_pl")) or 0.0 for p in positions)
        numbers["day_pl"] = day
        if capital > 0 and day < -capital * loss_pct / 100.0:
            flags.append(("max_daily_loss_pct", t("broker.why.max_daily_loss", loss=_money(-day), pct=f"{loss_pct:g}")))

    if limits.get("assets_only") is True:
        allowed = {_sym(a) for a in assets}
        outside = [s for s in facts["underlyings"] if _sym(s) not in allowed]
        if outside:
            flags.append(("assets_only", t("broker.why.assets_only", symbol=", ".join(outside))))
    if limits.get("options_allowed") is False and facts["has_option"]:
        flags.append(("options_allowed", t("broker.why.options_off")))
    if limits.get("short_allowed") is False and facts["has_short"]:
        flags.append(("short_allowed", t("broker.why.short_off")))
    if limits.get("extended_hours_allowed") is False and any(s != "NORMAL" for s in facts["sessions"]):
        flags.append(("extended_hours_allowed", t("broker.why.extended_off")))
    per_day = limits.get("max_orders_per_day")
    if per_day is not None and orders_today >= per_day:
        flags.append(("max_orders_per_day", t("broker.why.max_orders", count=str(orders_today), limit=str(per_day))))
    return flags


def summary(order: Any) -> str:
    """One line for a journal title and a decision: 'BUY 10 AAPL LIMIT 210.50', plus '+N legs' for a multi leg order and
    '+N nested' for the orders of a TRIGGER or an OCO. An order carries no account number, so neither does this."""
    if not isinstance(order, Mapping):
        return "order"
    legs = _legs(order)
    first = legs[0] if legs else {}
    parts = [str(first.get("instruction") or order.get("orderStrategyType") or ""),
             "" if first.get("qty") is None else f"{first['qty']:g}", str(first.get("symbol") or "").strip(),
             str(order.get("orderType") or ""), "" if order.get("price") is None else str(order["price"])]
    text = " ".join(p for p in parts if p)
    if len(legs) > 1:
        text += f" +{len(legs) - 1} legs"
    kids = len(order.get("childOrderStrategies") or [])
    if kids:
        text += f" +{kids} nested"
    return text[:120]
