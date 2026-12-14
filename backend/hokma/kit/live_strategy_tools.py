"""Tools to put a strategy live in a desk and to stop it (task 3784, Hokma 1.8.19).

The owner says in the chat "put the strategy X live in the desk Y with the account Sim101" and the main chat calls `live_strategy_start`; "stop it" is `live_strategy_stop`. The tools only
write the wish (a row of live_strategy_runs); the server runs it (hokma.exec.live_strategy): at each closed bar it decides and sends the entry through the same door and the same hard limits
as the agents of a desk. The agents of a desk and any helper cannot call these tools.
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


def _main_chat_only(c: Any) -> None:
    if getattr(c, "main_chat", False) is not True:                       # a POSITIVE identity from the hook, as the orders of the owner (1.8.17): no agent is not the owner
        raise ToolError("blocked", "this tool is for the main chat, where the owner asks. A desk agent cannot put a strategy live.")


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
          "Say to the owner that it runs while Hokma and NinjaTrader are open, that it trades only the bar that just closed, and that stopping it leaves the position and its stop and target at the broker.")


@TOOLSET.tool("live_strategy_start", _START, {
    "desk_id": _i("The desk (see desk_list)."), "strategy_id": _s("The strategy: an id of factory_list or the registry id of a version of the bank."),
    "account_id": _i("The account of SiomTrading Futures, one of the desk (see broker_list and desk_show)."),
    "symbol": _s("The future: a root (NQ, MNQ, ES; the front month) or a contract (NQ 12-26). Default NQ."),
    "bar": _s("The bars the strategy runs on: 1m, 5m, 15m or 1h. Default 5m."),
    "params": {"type": "object", "description": "Parameters of the strategy that change its defaults, for example {\"ema_length\": 9, \"atr_stop\": 2, \"r_multiple\": 2, \"qty\": 1}."}},
    ["desk_id", "strategy_id", "account_id"], writes=True)
def live_strategy_start(u, c, a: dict) -> str:
    from hokma.exec import live_strategy

    _main_chat_only(c)
    return _call(live_strategy.start, a["desk_id"], a["strategy_id"], a["account_id"], a.get("symbol") or "NQ", a.get("bar") or "5m", a.get("params"), who="owner")


@TOOLSET.tool("live_strategy_stop", "Stop a strategy that runs live: it decides nothing more. The position it holds and its stop and target stay at the broker (close it with account_position_close if the owner asks). "
              "Say the run_id, or the desk_id and the strategy_id.", {
    "run_id": _i("The run (see live_strategy_list)."), "desk_id": _i("The desk."), "strategy_id": _s("The strategy running in that desk.")}, [], writes=True)
def live_strategy_stop(u, c, a: dict) -> str:
    from hokma.exec import live_strategy

    _main_chat_only(c)
    return _call(live_strategy.stop, a.get("run_id"), a.get("desk_id"), a.get("strategy_id"))


@TOOLSET.tool("live_strategy_list", "The strategies that run live (or ran): desk, account, contract, bars, the last bar it handled, what happened on it (signal, orders sent or refused with the reason), and how many orders it sent. "
              "Without desk_id, every desk.", {"desk_id": _i("Only this desk."), "running_only": {"type": "boolean", "description": "Only the ones that are running."}}, [])
def live_strategy_list(u, c, a: dict) -> str:
    from hokma.exec import live_strategy

    return _call(live_strategy.list_runs, a.get("desk_id"), running_only=bool(a.get("running_only")))


TOOLS = TOOLSET.tools
