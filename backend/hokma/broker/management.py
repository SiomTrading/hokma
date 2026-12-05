"""SPEC-037 (D2 of the owner): an agent manages what is open (moves a stop, reduces, closes, cancels) without a new approval ONLY when
the action follows the rules of that entry and the rules of the desk. The rules of an entry are its plan: the order that opened it, as the
broker took it and the record of the desk kept it (`broker_orders.request_json`): the entry legs and the STOP and LIMIT exits it carried.

What follows the plan (nothing else goes alone, it waits for the owner):
- the order only reduces positions the broker reports (see `rules.order_facts`: same symbol or contract, opposite side, quantity within what is held);
- the entry has a plan that carries a stop: no plan, or a plan with no stop, asks the owner. ONE exception (SPEC-037-A1, task 3573): a PLACE of a
  purely protective stop on a position with no plan, or with a plan with no stop, goes alone when ALL of this holds: a single STOP order (no
  OCO, no trigger, one leg) with an explicit price, on the opposite side of a position that belongs to THE DESK THAT ASKS (its account is linked
  to that desk and to no other, or the desk has entries of its own on that symbol and side), whose quantity plus EVERY live exit order of that
  symbol and side (stop, limit, market, and the children of an OCO or a bracket) does not pass what the desk opened (never more than is held),
  on the protective side of the mark and at least `min_protective_stop_pct` (0.25% by default) away from it, and never looser than a stop
  already open (positions, open orders and quote readable and fresh: else it waits). Moving, replacing, cancelling, reducing, closing, a limit or a market order
  on such a position still waits for the owner;
- a stop is never moved away from the price of the plan (a long stop never goes below it, a short stop never above it); a limit exit stays on
  the profit side of that stop; a market exit is only a reduction;
- cancelling an exit that protects the position needs another STOP, inside the plan, that still covers what is held; replacing one needs a STOP inside the plan that covers what is held; cancelling an entry that has not filled
  only removes exposure;
- the rules of the desk that still apply to something that only reduces: the list of assets and the regular session;
- the positions have to be readable: when they are not, it waits for the owner (fail closed).
The owner in the app is never held by this check: it is the approval itself."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from hokma.broker import rules
from hokma.i18n import t
from hokma.schwab.accounts import OPEN_ORDER_STATUSES

STOP_TYPES = ("STOP", "STOP_LIMIT", "TRAILING_STOP", "TRAILING_STOP_LIMIT")
LIMIT_TYPES = ("LIMIT", "NET_DEBIT", "NET_CREDIT", "NET_ZERO", "LIMIT_ON_CLOSE")
MIN_PROTECTIVE_STOP_PCT = rules.EFFECTIVE_DEFAULTS["min_protective_stop_pct"]  # SPEC-037-A1: a stop closer than this to the price is a market exit in disguise (rule `min_protective_stop_pct`)
MARK_MAX_AGE_S = 60.0                 # the mark of a position older than this is not a quote


@dataclass(frozen=True)
class Scope:
    """What proves that a position is the desk's own (SPEC-037-A1). `sole`: the account is linked to this desk and to no other. `opened`:
    (symbol, 'long' or 'short') -> what the entries of THIS desk opened (see `desk_opened`)."""
    sole: bool = False
    opened: Mapping[tuple[str, str], float] = field(default_factory=dict)


def desk_opened(records: Iterable[Any]) -> dict[tuple[str, str], float]:
    """What the entries of one desk opened, by (symbol, side), from its accepted place/replace records (newest first, each with `request_json`,
    `broker_order_id` and `replaces_order_id`). An order that a later record replaced is not counted twice; a market exit takes its quantity out.
    A record is an order as it was sent: it is an upper bound of what filled, and the caller never trusts more than the broker holds."""
    rows = list(records)
    replaced = {str(r.replaces_order_id) for r in rows if getattr(r, "replaces_order_id", None) is not None}
    out: dict[tuple[str, str], float] = {}
    for row in rows:
        request = getattr(row, "request_json", None)
        if not isinstance(request, Mapping):
            continue
        ref = getattr(row, "broker_order_id", None)
        if ref is not None and str(ref) in replaced:
            continue
        market = str(request.get("orderType") or "").upper() == "MARKET"
        for leg in rules._legs(request):
            symbol, qty = rules._sym(leg["symbol"]), leg["qty"]
            if not symbol or qty is None or qty <= 0:
                continue
            if leg["instruction"] in rules.CREDIT_LONG:
                out[(symbol, "long")] = out.get((symbol, "long"), 0.0) + qty
            elif leg["instruction"] in rules.CREDIT_SHORT:
                out[(symbol, "short")] = out.get((symbol, "short"), 0.0) + qty
            elif market and leg["instruction"] in rules.REDUCE_LONG:
                out[(symbol, "long")] = out.get((symbol, "long"), 0.0) - qty
            elif market and leg["instruction"] in rules.REDUCE_SHORT:
                out[(symbol, "short")] = out.get((symbol, "short"), 0.0) - qty
    return {key: max(value, 0.0) for key, value in out.items()}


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
          limits: Mapping[str, Any], assets: Iterable[str], scope: Scope | None = None, preview: Any = None,
          mark_age_s: float = 0.0) -> dict[str, Any] | None:
    """None when this management action of an agent follows the plan of its entry and the rules of the desk; else the `needs_owner` result.
    `action`: place or replace (`order` is the new order, a closing one) or cancel (`current` is the order that goes away). `entries`: the
    requests the desk sent that the broker took, newest first. `scope`, `preview` (a fresh quote of the broker) and `mark_age_s` (how old the
    positions are) only matter to a stop with no plan; no `scope` proves nothing, so that stop waits."""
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
    return _follows_plan(order, held, entries, action=action, positions=positions, open_orders=open_orders, limits=limits, scope=scope,
                         preview=preview, mark_age_s=mark_age_s)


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


def _follows_plan(order: Any, held: Mapping[str, tuple[float, float]], entries: Sequence[Any], *, action: str = "replace",
                  positions: Sequence[Any] | None = None, open_orders: Sequence[Any] | None = None, limits: Mapping[str, Any] | None = None,
                  scope: Scope | None = None, preview: Any = None, mark_age_s: float = 0.0) -> dict[str, Any] | None:
    for node, legs, flags in rules._classify(order, held):
        kind = str(node.get("orderType") or "").upper()
        stop, price = rules._num(node.get("stopPrice")), rules._num(node.get("price"))
        for leg in legs:
            side = _side_of(leg)
            plan = plan_of(entries, leg["symbol"], side)
            symbol = leg["symbol"].strip()
            if plan is None or plan["stop"] is None:
                if action == "place":                         # SPEC-037-A1: a purely protective stop needs no plan, it only reduces risk
                    blocked = _protective_without_plan(order, positions, held, open_orders, limits or {}, scope, preview, mark_age_s)
                    if blocked is None:
                        continue
                    return blocked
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


def _open_stop_levels(open_orders: Sequence[Any] | None, symbol: str, long_side: bool) -> list[tuple[float, float]] | None:
    """(stopPrice, quantity) of every live stop of any type that exits `symbol` on this side, whatever its plan. None when the open orders cannot
    be read (none given, an order with no readable data, or a live stop with no price): the caller fails closed."""
    if open_orders is None:
        return None
    exits = rules.REDUCE_LONG if long_side else rules.REDUCE_SHORT
    levels: list[tuple[float, float]] = []
    for order in open_orders:
        data = rules._get(order, "data")
        if not isinstance(data, Mapping):
            return None
        for node in _live_nodes(data, str(rules._get(order, "status") or ""), "", [False]):
            if str(node.get("orderType") or "").upper() not in STOP_TYPES:
                continue
            for leg in rules._legs(node):
                if rules._sym(leg["symbol"]) != rules._sym(symbol) or leg["instruction"] not in exits:
                    continue
                price = rules._num(node.get("stopPrice"))
                if price is None or leg["qty"] is None:
                    return None
                levels.append((price, leg["qty"]))
    return levels


def _live_exit_total(open_orders: Sequence[Any] | None, symbol: str, long_side: bool) -> float | None:
    """The quantity of EVERY live order that exits `symbol` on this side, whatever its type (stop, limit, market, trailing) and wherever it sits
    (the children of an OCO, a trigger or a bracket included). None when something live cannot be read: the open orders, an order with no data,
    a live node with no legs and no children, a leg with no symbol, instruction or a readable quantity on this symbol and side."""
    if open_orders is None:
        return None
    exits = rules.REDUCE_LONG if long_side else rules.REDUCE_SHORT
    target = rules._sym(symbol)
    total = 0.0

    def walk(node: Any, status: str) -> bool:
        nonlocal total
        if not isinstance(node, Mapping):
            return False
        own = str(node.get("status") or status)
        children = node.get("childOrderStrategies")
        if children is None:
            children = []
        legs = node.get("orderLegCollection")
        if legs is None:
            legs = []
        if not isinstance(children, list) or not isinstance(legs, list):
            return False
        if own in OPEN_ORDER_STATUSES:
            if not legs and not children:
                return False
            for leg in legs:
                instrument = leg.get("instrument") if isinstance(leg, Mapping) else None
                if not isinstance(instrument, Mapping) or not rules._sym(instrument.get("symbol")) or not isinstance(leg.get("instruction"), str):
                    return False
                if rules._sym(instrument.get("symbol")) == target and leg["instruction"] in exits:
                    qty = rules._num(leg.get("quantity"))
                    if qty is None or qty <= 0:
                        return False
                    total += qty
        return all(walk(child, own) for child in children)

    for order in open_orders:
        if not walk(rules._get(order, "data"), str(rules._get(order, "status") or "")):
            return None
    return total


def _protective_without_plan(order: Any, positions: Sequence[Any] | None, held: Mapping[str, tuple[float, float]],
                             open_orders: Sequence[Any] | None, limits: Mapping[str, Any], scope: Scope | None, preview: Any,
                             mark_age_s: float) -> dict[str, Any] | None:
    """SPEC-037-A1 (task 3573): None when `order` is a purely protective stop on a position of THIS desk that has no plan (or a plan with no stop);
    else the `needs_owner` result. Every rule (S1 to S7) has to hold."""
    legs = rules._legs(order) if isinstance(order, Mapping) else []
    if (not isinstance(order, Mapping) or str(order.get("orderStrategyType") or "SINGLE").upper() != "SINGLE"       # S2
            or order.get("childOrderStrategies") or len(legs) != 1):
        return _needs_owner("mgmt_no_plan", t("broker.why.mgmt_no_plan", symbol=legs[0]["symbol"].strip() if legs else "?"))
    leg = legs[0]
    symbol = leg["symbol"].strip()
    no_plan = _needs_owner("mgmt_no_plan", t("broker.why.mgmt_no_plan", symbol=symbol))
    stop = rules._num(order.get("stopPrice"))
    if str(order.get("orderType") or "") != "STOP" or stop is None or stop <= 0:                                  # S3
        return no_plan
    long_side = leg["instruction"] in rules.REDUCE_LONG                                                           # S4
    if not long_side and leg["instruction"] not in rules.REDUCE_SHORT:
        return no_plan
    key = rules._sym(leg["symbol"])
    have = held.get(key, (0.0, 0.0))[0 if long_side else 1]
    if have <= 0:
        return no_plan
    side = "long" if long_side else "short"
    opened = 0.0 if scope is None else float(scope.opened.get((key, side), 0.0))
    if scope is None or not (scope.sole or opened > 0):                                                           # S1: the position is the desk's
        return _needs_owner("mgmt_scope", t("broker.why.mgmt_scope", symbol=symbol))
    cap = min(have, opened) if opened > 0 else have                         # what the desk opened, never what the whole account holds
    qty = leg["qty"]
    levels = _open_stop_levels(open_orders, leg["symbol"], long_side)
    if levels is None:
        return _needs_owner("mgmt_stop_looser", t("broker.why.mgmt_stop_looser", symbol=symbol))
    exits = _live_exit_total(open_orders, leg["symbol"], long_side)                                               # S5: every live exit counts
    if exits is None:
        return _needs_owner("mgmt_exits_unreadable", t("broker.why.mgmt_exits_unreadable", symbol=symbol))
    if qty is None or qty <= 0 or qty + exits > cap + _EPS:
        return _needs_owner("mgmt_stop_qty", t("broker.why.mgmt_stop_qty", symbol=symbol, held=f"{cap:g}"))
    mark = rules.derive_marks([], preview).get(key) if preview else None                                         # S6: a fresh quote of the broker,
    if mark is None or mark <= 0:                                                                                 # else the mark of the position
        mark = rules.derive_marks(positions or []).get(key)
        if mark is not None and mark > 0 and not 0 <= mark_age_s <= MARK_MAX_AGE_S:
            return _needs_owner("mgmt_mark_stale", t("broker.why.mgmt_mark_stale", symbol=symbol))
    if mark is None or mark <= 0:
        return _needs_owner("mgmt_mark_unreadable", t("broker.why.mgmt_mark_unreadable", symbol=symbol))
    if stop >= mark if long_side else stop <= mark:
        return _needs_owner("mgmt_stop_wrong_side", t("broker.why.mgmt_stop_wrong_side", symbol=symbol, stop=f"{stop:g}", mark=f"{mark:g}"))
    wanted = limits.get("min_protective_stop_pct")
    wanted = float(wanted) if isinstance(wanted, (int, float)) and not isinstance(wanted, bool) and wanted >= 0 else MIN_PROTECTIVE_STOP_PCT
    if abs(mark - stop) / mark * 100 + 1e-9 < wanted:
        return _needs_owner("mgmt_stop_too_close", t("broker.why.mgmt_stop_too_close", symbol=symbol, stop=f"{stop:g}", mark=f"{mark:g}",
                                                      pct=f"{wanted:g}"))
    if levels and (stop < max(p for p, _ in levels) if long_side else stop > min(p for p, _ in levels)):         # S7
        return _needs_owner("mgmt_stop_looser", t("broker.why.mgmt_stop_looser", symbol=symbol))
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
