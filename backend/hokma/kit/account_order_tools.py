"""Tools for the orders of the owner on an account, with no desk (task 3783, Hokma 1.8.17).

The owner says in the chat "buy 1 MNQ on Sim101 with a stop at X and a target at Y" and the main chat sends it with these tools, as his order, on any account of a broker
he connected (SiomTrading Futures, Alpaca, IBKR, crypto), whether or not a desk uses it. Hokma works out the contract (the front month of a future); the stop and the target go
in the same order. Only the orders switch of the broker and the state of the account stop it: the limits of a desk are about its agents. The agents of a desk and any helper
cannot call these tools: they have the desk tools (`order_place`, `exec_propose`).
"""
from __future__ import annotations

import json
from typing import Any

from hokma.kit.tool_registry import ToolError, ToolSet

TOOLSET = ToolSet()


def _s(desc: str = "", **extra: Any) -> dict[str, Any]:
    return {"type": "string", "description": desc, **extra}


def _i(desc: str = "") -> dict[str, Any]:
    return {"type": "integer", "description": desc}


def _num(desc: str = "") -> dict[str, Any]:
    return {"type": ["number", "string"], "description": desc}


def _b(desc: str = "") -> dict[str, Any]:
    return {"type": "boolean", "description": desc}


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _who(c: Any):
    from hokma.kit import hokma_tools

    return hokma_tools._who(c)


def _may_use(c: Any, account_id: Any) -> None:
    """The main chat orders on any account. The seat that answers the owner in the chat of a desk (`Caller.desk_chat`, task 3785) orders on the accounts of ITS desk only."""
    if getattr(c, "main_chat", False) is True:
        return
    if getattr(c, "desk_chat", False) is True:
        from hokma.db import get_database
        from hokma.kit import hokma_tools

        desk_id = hokma_tools._own_desk_id(c)
        if desk_id is not None and isinstance(account_id, int) and not isinstance(account_id, bool):
            with get_database().read() as unit:
                if account_id in {x.id for x in unit.broker.accounts_of_desk(desk_id)}:
                    return
        raise ToolError("blocked", "in the chat of a desk the orders of the owner go only on the accounts of that desk")
    _main_chat_only(c)


def _main_chat_only(c: Any) -> None:
    """Only the main chat, where the owner talks, places an order of the owner, and only with a POSITIVE identity: the hook of Claude Code said, for this very call, that it
    comes from the main agent (`Caller.main_chat`). No identity (no hook, no file, an unknown helper, a desk agent) is refused: the absence of an agent is not the owner."""
    if getattr(c, "main_chat", False) is not True:
        raise ToolError("blocked", "this tool is for the main chat, where the owner asks. A desk agent places its orders with the tools of its desk.")


def _failure(exc: Exception) -> ToolError:
    from hokma.broker.service import BrokerError

    if isinstance(exc, BrokerError):
        code = "blocked" if exc.code in ("orders_off", "no_trading_account", "account_not_found", "broker_not_found") else "refused"
        return ToolError(code, f"{exc.code}: {exc.message}")
    return ToolError("bad_input", str(exc)[:300])


def _call(fn, *args: Any, **kwargs: Any) -> str:
    from hokma.broker.service import BrokerError

    try:
        return _dump(fn(*args, **kwargs))
    except (BrokerError, ValueError, LookupError) as exc:
        raise _failure(exc) from None


ACCOUNT = _i("The id of the account, from broker_list (accounts of every broker the owner connected, SiomTrading Futures included).")
REASON = _s("Why, in a few words. It goes to the order log.")

_PLACE = ("Place an order of the owner on an account, with no desk. Use it when the owner asks in the chat to buy or sell, for example: buy 1 MNQ on Sim101 with a stop at 21000 and a target at 21100. "
          "It goes straight to the broker as the owner's order: do not answer that you cannot, do not leave a proposal, do not ask for an approval. Hokma works out the contract of a future "
          "(the front month, or the one the account already holds): do not ask the owner for it unless the instrument is really ambiguous. Put the stop_loss and the take_profit in the same call: "
          "the broker places them as an OCO when the entry fills (Market, Limit and StopMarket orders, never an ATM). The answer says sent and gives the order id; "
          "if the orders switch of the broker is off or the broker refuses, the answer says why: tell the owner that reason.")


@TOOLSET.tool("account_order_place", _PLACE, {
    "account_id": ACCOUNT, "symbol": _s("A future ROOT (MNQ, NQ, ES): Hokma works out the contract and you never write its month. A contract name only if the owner wrote it (MNQ 03-27). A share or ETF (SPY)."),
    "side": _s("buy or sell.", enum=["buy", "sell"]), "qty": _num("Contracts or shares, above 0."),
    "order_type": _s("market (default), limit, stop or stop_limit.", enum=["market", "limit", "stop", "stop_limit"]),
    "limit_price": _num("For a limit or stop_limit order."), "stop_price": _num("For a stop or stop_limit order: the price that triggers it."),
    "stop_loss": _num("Protective stop price. Placed by the broker when the entry fills."), "take_profit": _num("Target price. Placed by the broker when the entry fills."),
    "tif": _s("day or gtc. A market order is day, the others gtc by default.", enum=["day", "gtc"]),
    "reduce_only": _b("True when the order only closes what the account holds."), "reason": REASON}, ["account_id", "symbol", "side", "qty"], writes=True)
def account_order_place(u, c, a: dict) -> str:
    from hokma.broker import owner_orders

    _may_use(c, a["account_id"])
    return _call(owner_orders.place, a["account_id"], a["symbol"], a["side"], a["qty"], order_type=a.get("order_type", "market"), limit_price=a.get("limit_price"),
                 stop_price=a.get("stop_price"), stop_loss=a.get("stop_loss"), take_profit=a.get("take_profit"), tif=a.get("tif"),
                 reduce_only=bool(a.get("reduce_only", False)), reason=a.get("reason"), who=_who(c))


@TOOLSET.tool("account_order_replace", "Change an order of the owner that is still working on an account: move its stop (stop_price), its limit (limit_price) or its quantity (qty). "
              "The rest of the order stays. Read the working orders with account_position_list first to get the order_id. It goes straight to the broker.", {
    "account_id": ACCOUNT, "order_id": _s("The order to change."), "qty": _num("New quantity."), "limit_price": _num("New limit price."),
    "stop_price": _num("New stop price."), "reason": REASON}, ["account_id", "order_id"], writes=True)
def account_order_replace(u, c, a: dict) -> str:
    from hokma.broker import owner_orders

    _may_use(c, a["account_id"])
    return _call(owner_orders.replace, a["account_id"], a["order_id"], qty=a.get("qty"), limit_price=a.get("limit_price"), stop_price=a.get("stop_price"),
                 reason=a.get("reason"), who=_who(c))


@TOOLSET.tool("account_order_cancel", "Cancel an order of the owner that is working on an account. Read the working orders with account_position_list first to get the order_id.", {
    "account_id": ACCOUNT, "order_id": _s("The order to cancel."), "reason": REASON}, ["account_id", "order_id"], writes=True)
def account_order_cancel(u, c, a: dict) -> str:
    from hokma.broker import owner_orders

    _may_use(c, a["account_id"])
    return _call(owner_orders.cancel, a["account_id"], a["order_id"], reason=a.get("reason"), who=_who(c))


@TOOLSET.tool("account_position_close", "Close what an account holds in an instrument at market (flatten): all of it, or only qty. The working orders of that instrument (its stop and target) are "
              "canceled first. The owner asks for it as: close the MNQ, flatten Sim101, get out. It goes straight to the broker.", {
    "account_id": ACCOUNT, "symbol": _s("The instrument: a root (MNQ), a contract (MNQ 03-27) or a share (SPY)."), "qty": _num("Only this much. Empty: the whole position."),
    "reason": REASON}, ["account_id", "symbol"], writes=True)
def account_position_close(u, c, a: dict) -> str:
    from hokma.broker import owner_orders

    _may_use(c, a["account_id"])
    return _call(owner_orders.close_position, a["account_id"], a["symbol"], qty=a.get("qty"), reason=a.get("reason"), who=_who(c))


@TOOLSET.tool("account_position_list", "What an account holds and its working orders (with their order_id, stop and limit prices), read only. Works for any account of broker_list, "
              "SiomTrading Futures included (NinjaTrader 8 must be open with the Hokma AddOn connected).", {"account_id": ACCOUNT}, ["account_id"])
def account_position_list(u, c, a: dict) -> str:
    """The main chat reads every account. An agent of a desk reads only the accounts of its own desk."""
    from hokma.broker import owner_orders

    if getattr(c, "main_chat", False) is not True:
        from hokma.db import get_database
        from hokma.kit import hokma_tools

        desk_id = hokma_tools._own_desk_id(c)
        if desk_id is None:
            raise ToolError("blocked", "only the main chat reads any account; an agent reads the accounts of its own desk")
        with get_database().read() as unit:
            if a["account_id"] not in {x.id for x in unit.broker.accounts_of_desk(desk_id)}:
                raise ToolError("blocked", "that account is not one of the accounts of your desk")
    return _call(owner_orders.positions, a["account_id"])


TOOLS = TOOLSET.tools
