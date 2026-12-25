"""Tools to put a strategy live in a desk and to stop it (task 3784, Hokma 1.8.19).

The owner says in the chat "put the strategy X live in the desk Y with the account Sim101" and the main chat calls `live_strategy_start`; "stop it" is `live_strategy_stop`. The tools only
write the wish (a row of live_strategy_runs); the server runs it (hokma.exec.live_strategy): at each closed bar it decides and sends the entry through the same door and the same hard limits
as the agents of a desk. The boss of a desk (the agent of the chat of a desk) can call them too, but only for its own desk (bug 1357): it puts live and stops strategies on the accounts of its desk and nothing else.
A helper outside a desk cannot call them.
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


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _scope(c: Any, desk_id: Any) -> Any:
    """The main chat (a POSITIVE identity from the hook, as the orders of the owner, 1.8.17) acts on any desk. An agent acts only on the desk of its own chat (bug 1357); the account must be
    one of that desk, which live_strategy.start checks as it does for the main chat. Returns the desk_id the call is about (the own desk when none was said)."""
    if getattr(c, "main_chat", False) is True:
        return desk_id
    if getattr(c, "desk_chat", False) is not True:                                            # only the seat that answers the owner in the chat of a desk; an agent with a task in the desk is not that seat
        raise ToolError("blocked", "this tool is for the main chat or for the boss of a desk, in the chat of its desk. Outside a desk it cannot put a strategy live.")
    from hokma.kit import hokma_tools

    own = hokma_tools._own_desk_id(c)
    if own is None:
        raise ToolError("blocked", "this tool is for the main chat or for the boss of a desk, in the chat of its desk. Outside a desk it cannot put a strategy live.")
    if desk_id is not None and desk_id != own:
        raise ToolError("blocked", f"desk {desk_id} is not the desk of this chat; you can put live and stop strategies only in desk {own}, with the accounts of that desk")
    return own


def _call(fn, *args: Any, **kwargs: Any) -> str:
    from hokma.exec.live_strategy import LiveStrategyError

    try:
        return _dump(fn(*args, **kwargs))
    except LiveStrategyError as exc:
        raise ToolError("blocked" if exc.code in ("orders_off", "desk_inactive", "account_not_in_desk") else "bad_input", f"{exc.code}: {exc.text}") from None


_START = ("Put a strategy live in a desk: it takes its entries by itself on an account of SiomTrading Futures (NinjaTrader 8) until the owner says to stop it. Use it when the owner asks, for example: "
          "put the strategy ema_vwap_cross live in the desk NQ with the account Sim101. The strategy is the id of factory_list (ema_vwap_cross is EMA crosses the VWAP of the regular session, stop 2 ATR, target 2R, 1 contract) "
          "or the registry id of an approved version of the bank. The account must already be an account of the desk (desk_add_account first if it is not) and its orders switch must be on. "
          "At each closed bar the server decides and the entry goes as a normal order with its stop and its target in the same order (NinjaTrader places them as an OCO when it fills), "
          "through the same hard limits as the agents of a desk (broker switch, capital, stop, loss of the day, size); no approval of the owner is asked except in a desk he put in level 2. "
          "Tell the owner the symbol, the contracts and the risk of one trade (risk_usd) that the answer carries. \"Turn it on with 3 contracts\" is contracts = 3. "
          "Say to the owner that it runs while Hokma and NinjaTrader are open, that it trades only the bar that just closed, and that stopping it leaves the position and its stop and target at the broker.")


@TOOLSET.tool("live_strategy_start", _START, {
    "desk_id": _i("The desk (see desk_list). The boss of a desk can use only its own desk."), "strategy_id": _s("The strategy: an id of factory_list or the registry id of a version of the bank."),
    "account_id": _i("The account of SiomTrading Futures, one of the desk (see broker_list and desk_show)."),
    "symbol": _s("The future: a root (NQ, MNQ, ES; the front month) or a contract (NQ 12-26). Without it, the default symbol of the version; a strategy without one needs it."),
    "contracts": _i("The contracts to trade, a whole number from 1: the size is chosen when the strategy is turned on. Without it, the default contracts of the version. Never put the size in params."),
    "bar": _s("The bars the strategy runs on: 1m, 5m, 15m or 1h. Default 5m."),
    "params": {"type": "object", "description": "Parameters of the strategy that change its defaults, for example {\"ema_length\": 9, \"atr_stop\": 2, \"r_multiple\": 2}. Not the size: use contracts."}},
    ["desk_id", "strategy_id", "account_id"], writes=True)
def live_strategy_start(u, c, a: dict) -> str:
    from hokma.exec import live_strategy

    desk_id = _scope(c, a["desk_id"])
    who = "owner" if getattr(c, "main_chat", False) is True else f"agent:{getattr(c, 'agent', None)}@desk{desk_id}"      # the owner only when the hook said it is the main chat
    params = a.get("params")
    if isinstance(params, dict) and any(key in params for key in live_strategy.SIZE_KEYS):
        raise ToolError("bad_input", "the contracts go in the parameter contracts")
    return _call(live_strategy.start, desk_id, a["strategy_id"], a["account_id"], a.get("symbol") or None, a.get("bar") or None, params, contracts=a.get("contracts"), who=who)


@TOOLSET.tool("live_strategy_stop", "Stop a strategy that runs live: it decides nothing more. The position it holds and its stop and target stay at the broker (close it with account_position_close if the owner asks). "
              "Say the run_id, or the desk_id and the strategy_id.", {
    "run_id": _i("The run (see live_strategy_list)."), "desk_id": _i("The desk."), "strategy_id": _s("The strategy running in that desk.")}, [], writes=True)
def live_strategy_stop(u, c, a: dict) -> str:
    from hokma.exec import live_strategy

    desk_id = _scope(c, a.get("desk_id"))
    only = None if getattr(c, "main_chat", False) is True else desk_id                           # a run of another desk is not stopped from this one: the engine checks it in the same write
    return _call(live_strategy.stop, a.get("run_id"), desk_id if a.get("run_id") is None else a.get("desk_id"), a.get("strategy_id"), only_desk=only)


@TOOLSET.tool("live_strategy_list", "The strategies that run live (or ran): desk, account, contract, bars, the last bar it handled, what happened on it (signal, orders sent or refused with the reason), and how many orders it sent. "
              "Without desk_id, every desk.", {"desk_id": _i("Only this desk."), "running_only": {"type": "boolean", "description": "Only the ones that are running."}}, [])
def live_strategy_list(u, c, a: dict) -> str:
    from hokma.exec import live_strategy

    return _call(live_strategy.list_runs, a.get("desk_id"), running_only=bool(a.get("running_only")))


TOOLS = TOOLSET.tools
