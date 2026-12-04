"""SPEC-037 (D2 of the owner): an agent manages what is open (moves a stop, reduces, closes, cancels) without a new approval ONLY when
the action follows the rules of that entry and the rules of the desk. The rules of an entry are its plan: the order that opened it, as the
broker took it and the record of the desk kept it (`broker_orders.request_json`): the entry legs and the STOP and LIMIT exits it carried.

What follows the plan (nothing else goes alone, it waits for the owner):
- the order only reduces positions the broker reports (see `rules.order_facts`: same symbol or contract, opposite side, quantity within what is held);
- the entry has a plan that carries a stop: no plan, or a plan with no stop, asks the owner;
- a stop is never moved away from the price of the plan (a long stop never goes below it, a short stop never above it); a limit exit stays on
  the profit side of that stop; a market exit is only a reduction;
- cancelling an exit that protects the position needs another STOP, inside the plan, that still covers what is held; replacing one needs a STOP inside the plan that covers what is held; cancelling an entry that has not filled
  only removes exposure;
- the rules of the desk that still apply to something that only reduces: the list of assets and the regular session;
- the positions have to be readable: when they are not, it waits for the owner (fail closed).
The owner in the app is never held by this check: it is the approval itself."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from hokma.broker import rules
from hokma.i18n import t
from hokma.schwab.accounts import OPEN_ORDER_STATUSES

STOP_TYPES = ("STOP", "STOP_LIMIT", "TRAILING_STOP", "TRAILING_STOP_LIMIT")
LIMIT_TYPES = ("LIMIT", "NET_DEBIT", "NET_CREDIT", "NET_ZERO", "LIMIT_ON_CLOSE")


def _held(positions: Iterable[Any] | None) -> dict[str, tuple[float, float]] | None:
    return rules._position_map(positions)


def _needs_owner(code: str, why: str) -> dict[str, Any]:
    return {"result": "needs_owner", "code": code, "flags": [code], "numbers": {}, "why": why}


def plan_of(entries: Iterable[Any], symbol: str, side: str) -> dict[str, Any] | None:
    """The plan of the newest entry of this desk on `symbol` for a `side` position ('long' or 'short'): {'stop': farthest stop, 'targets': [...],
    'qty': what the entry opened}. None when no record of the desk opened that. A record is the order as it was sent."""
    want_long = side == "long"
    for request in entries:
        if not isinstance(request, Mapping):
            continue
        root_legs = [leg for leg in rules._legs(request) if rules._sym(leg["symbol"]) == rules._sym(symbol)]
        opens_long = any(leg["instruction"] in rules.CREDIT_LONG for leg in root_legs)
        opens_short = any(leg["instruction"] in rules.CREDIT_SHORT for leg in root_legs)
        if not (opens_long if want_long else opens_short):
            continue
        stops: list[float] = []
        targets: list[float] = []
        for node in rules._nodes(request):
            if node is request:
                continue
            for leg in rules._legs(node):
                if rules._sym(leg["symbol"]) != rules._sym(symbol):
                    continue
                exit_side = leg["instruction"] in (rules.REDUCE_LONG if want_long else rules.REDUCE_SHORT)
                if not exit_side:
                    continue
                kind = str(node.get("orderType") or "").upper()
                stop, price = rules._num(node.get("stopPrice")), rules._num(node.get("price"))
                if kind in STOP_TYPES and stop is not None:
                    stops.append(stop)
                elif kind in LIMIT_TYPES and price is not None:
                    targets.append(price)
        far = None if not stops else (min(stops) if want_long else max(stops))
        return {"stop": far, "targets": targets, "qty": sum(leg["qty"] or 0.0 for leg in root_legs)}
    return None


def _within_plan(stop: float | None, plan_stop: float | None, long_side: bool) -> bool:
    return stop is not None and plan_stop is not None and (stop >= plan_stop if long_side else stop <= plan_stop)


def _live_nodes(node: Any, status: str, skip: str, found: list[bool]) -> Iterable[Mapping]:
    """The nodes of an order that are still live: each one is judged by its OWN status (the one it carries, else the one of its parent), and the
    node whose orderId is `skip` goes out with everything under it. `found[0]` is set when that node was seen."""
    if not isinstance(node, Mapping):
        return
    if skip and str(node.get("orderId")) == skip:
        found[0] = True
        return
    own = str(node.get("status") or status)
    if own in OPEN_ORDER_STATUSES:
        yield node
    for child in node.get("childOrderStrategies") or []:
        yield from _live_nodes(child, own, skip, found)


def _covering_stops(open_orders: Sequence[Any], symbol: str, long_side: bool, skip_id: Any, plan_stop: float | None) -> float | None:
    """The quantity that the open protective stops would take out of `symbol`, leaving out the order `skip_id` (the one that is replaced or
    cancelled) wherever it sits: any node with that orderId, at any depth, goes out with its subtree. None when `skip_id` is not among the open
    orders (or there is none): what cannot be located is not discounted, the caller fails closed. Only a STOP with an explicit price inside the
    plan counts: a STOP_LIMIT, a trailing stop or a stop that loosens the plan does not cover."""
    skip = "" if skip_id is None else str(skip_id)
    found = [False]
    total = 0.0
    for order in open_orders:
        if skip and str(rules._get(order, "order_id")) == skip:
            found[0] = True
            continue
        data = rules._get(order, "data")
        for node in _live_nodes(data if isinstance(data, Mapping) else {}, str(rules._get(order, "status") or ""), skip, found):
            if str(node.get("orderType") or "").upper() != "STOP" or not _within_plan(rules._num(node.get("stopPrice")), plan_stop, long_side):
                continue
            for leg in rules._legs(node):
                if rules._sym(leg["symbol"]) == rules._sym(symbol) and leg["instruction"] in (rules.REDUCE_LONG if long_side else rules.REDUCE_SHORT):
                    total += leg["qty"] or 0.0
    return total if found[0] else None


def _uncovered(open_orders: Sequence[Any], symbol: str, long_side: bool, skip_id: Any, plan_stop: float | None, have: float, extra: float = 0.0) -> bool:
    covering = _covering_stops(open_orders, symbol, long_side, skip_id, plan_stop)
    return covering is None or extra + covering + _EPS < have


def _mesa(facts: Mapping[str, Any], limits: Mapping[str, Any], assets: Iterable[str]) -> dict[str, Any] | None:
    """The rules of the desk that still bind something that only reduces."""
    if limits.get("assets_only") is True:
        allowed = {rules._sym(a) for a in assets}
        outside = [s for s in facts["underlyings"] if rules._sym(s) not in allowed]
        if outside:
            return _needs_owner("assets_only", t("broker.why.assets_only", symbol=", ".join(outside)))
    if limits.get("extended_hours_allowed") is False and any(s != "NORMAL" for s in facts["sessions"]):
        return _needs_owner("extended_hours_allowed", t("broker.why.extended_off"))
    return None


def _side_of(leg: Mapping[str, Any]) -> str:
    return "long" if leg["instruction"] in rules.REDUCE_LONG else "short"


def check(*, action: str, order: Any, current: Any, positions: Sequence[Any] | None, open_orders: Sequence[Any], entries: Sequence[Any],
          limits: Mapping[str, Any], assets: Iterable[str]) -> dict[str, Any] | None:
    """None when this management action of an agent follows the plan of its entry and the rules of the desk; else the `needs_owner` result.
    `action`: place or replace (`order` is the new order, a closing one) or cancel (`current` is the order that goes away). `entries`: the
    requests the desk sent that the broker took, newest first."""
    held = _held(positions)
    if held is None:
        return _needs_owner("positions_unreadable", t("broker.why.positions_unreadable"))
    if action == "cancel":
        return _cancel(current, positions, held, open_orders, entries, limits, assets)
    facts = rules.order_facts(order, positions)
    if not facts["closing"]:
        return _needs_owner("mgmt_not_reduce", t("broker.why.mgmt_not_reduce"))
    mesa = _mesa(facts, limits, assets)
    if mesa is not None:
        return mesa
    if action == "replace":
        blocked = _replace_protective(order, current, held, open_orders, entries)
        if blocked is not None:
            return blocked
    return _follows_plan(order, held, entries)


def protects_stops(*, order: Any, current: Any, positions: Sequence[Any] | None, open_orders: Sequence[Any],
                   entries: Sequence[Any]) -> dict[str, Any] | None:
    """SPEC-037: an agent that replaces an order may not leave the position with no stop, whatever the new order is (a closing one, an entry
    that a rule of the owner covers, a compound). None when the replaced order is no protective stop of something held, or its stop is still covered."""
    held = _held(positions)
    if held is None:
        return _needs_owner("positions_unreadable", t("broker.why.positions_unreadable"))
    return _replace_protective(order, current, held, open_orders, entries)


def _replace_protective(order: Any, current: Any, held: Mapping[str, tuple[float, float]], open_orders: Sequence[Any],
                        entries: Sequence[Any]) -> dict[str, Any] | None:
    """Replacing a protective stop: the new order has to be a STOP with an explicit price that still covers what is held (with the other
    stops inside the plan). A limit, a STOP_LIMIT, a trailing stop, a market order or a smaller stop leaves the position unprotected."""
    data = rules._get(current, "data") if current is not None else None
    if not isinstance(data, Mapping):
        return _needs_owner("mgmt_not_reduce", t("broker.why.mgmt_not_reduce"))     # the order that goes away cannot be read: fail closed
    skip = rules._get(current, "order_id")
    seen: set[tuple[str, bool]] = set()
    for node in rules._nodes(data):
        if str(node.get("orderType") or "").upper() not in STOP_TYPES:
            continue
        for leg in rules._legs(node):
            long_side = leg["instruction"] in rules.REDUCE_LONG
            if not long_side and leg["instruction"] not in rules.REDUCE_SHORT:
                continue
            key = (rules._sym(leg["symbol"]), long_side)
            if key in seen:
                continue
            seen.add(key)
            have = held.get(key[0], (0.0, 0.0))[0 if long_side else 1]
            if have <= 0:
                continue
            symbol = leg["symbol"].strip()
            plan = plan_of(entries, leg["symbol"], "long" if long_side else "short")
            plan_stop = None if plan is None else plan["stop"]
            if plan_stop is None:
                return _needs_owner("mgmt_no_plan", t("broker.why.mgmt_no_plan", symbol=symbol))
            new_qty = 0.0
            for new in rules._nodes(order):
                for new_leg in rules._legs(new):
                    if rules._sym(new_leg["symbol"]) != key[0]:
                        continue
                    if (str(new.get("orderType") or "").upper() != "STOP" or rules._num(new.get("stopPrice")) is None
                            or not _within_plan(rules._num(new.get("stopPrice")), plan_stop, long_side)
                            or new_leg["instruction"] not in (rules.REDUCE_LONG if long_side else rules.REDUCE_SHORT)):
                        return _needs_owner("mgmt_unprotected", t("broker.why.mgmt_unprotected", symbol=symbol))
                    new_qty += new_leg["qty"] or 0.0
            if _uncovered(open_orders, leg["symbol"], long_side, skip, plan_stop, have, new_qty):
                return _needs_owner("mgmt_unprotected", t("broker.why.mgmt_unprotected", symbol=symbol))
    return None


def _follows_plan(order: Any, held: Mapping[str, tuple[float, float]], entries: Sequence[Any]) -> dict[str, Any] | None:
    for node, legs, flags in rules._classify(order, held):
        kind = str(node.get("orderType") or "").upper()
        stop, price = rules._num(node.get("stopPrice")), rules._num(node.get("price"))
        for leg in legs:
            side = _side_of(leg)
            plan = plan_of(entries, leg["symbol"], side)
            symbol = leg["symbol"].strip()
            if plan is None or plan["stop"] is None:
                return _needs_owner("mgmt_no_plan", t("broker.why.mgmt_no_plan", symbol=symbol))
            long_side = side == "long"
            if kind in STOP_TYPES:
                if stop is None or (stop < plan["stop"] if long_side else stop > plan["stop"]):
                    return _needs_owner("mgmt_off_plan", t("broker.why.mgmt_stop_loosens", symbol=symbol, new="?" if stop is None else f"{stop:g}",
                                                           plan=f"{plan['stop']:g}"))
            elif kind in LIMIT_TYPES:
                if price is None or (price < plan["stop"] if long_side else price > plan["stop"]):
                    return _needs_owner("mgmt_off_plan", t("broker.why.mgmt_limit_off", symbol=symbol, price="?" if price is None else f"{price:g}",
                                                           plan=f"{plan['stop']:g}"))
            elif kind != "MARKET":
                return _needs_owner("mgmt_off_plan", t("broker.why.mgmt_type", symbol=symbol, kind=kind or "?"))
    return None


def _cancel(current: Any, positions: Sequence[Any] | None, held: Mapping[str, tuple[float, float]], open_orders: Sequence[Any],
            entries: Sequence[Any], limits: Mapping[str, Any], assets: Iterable[str]) -> dict[str, Any] | None:
    data = rules._get(current, "data") if current is not None else None
    if not isinstance(data, Mapping):
        return _needs_owner("mgmt_not_reduce", t("broker.why.mgmt_not_reduce"))     # an order that cannot be read is not cancelled alone
    facts = rules.order_facts(data, positions)
    mesa = _mesa(facts, limits, assets)
    if mesa is not None:
        return mesa
    if not facts["closing_legs"]:
        return None                                       # an entry that has not filled: cancelling it only removes exposure
    skip = rules._get(current, "order_id")
    for leg in facts["closing_legs"]:
        side = _side_of(leg)
        plan = plan_of(entries, leg["symbol"], side)
        if plan is None or plan["stop"] is None:
            return _needs_owner("mgmt_no_plan", t("broker.why.mgmt_no_plan", symbol=leg["symbol"].strip()))
    for node in rules._nodes(data):                       # a protective stop leaves only when another one still covers the position
        if str(node.get("orderType") or "").upper() not in STOP_TYPES:
            continue
        for leg in rules._legs(node):
            long_side = leg["instruction"] in rules.REDUCE_LONG
            have = held.get(rules._sym(leg["symbol"]), (0.0, 0.0))[0 if long_side else 1]
            plan = plan_of(entries, leg["symbol"], "long" if long_side else "short")
            plan_stop = None if plan is None else plan["stop"]
            if have > 0 and _uncovered(open_orders, leg["symbol"], long_side, skip, plan_stop, have):
                return _needs_owner("mgmt_unprotected", t("broker.why.mgmt_unprotected", symbol=leg["symbol"].strip()))
    return None


_EPS = 1e-9
