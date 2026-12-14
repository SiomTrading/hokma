"""A peer that resets its socket while Windows asyncio closes the transport leaves a traceback in the log (task 3779: 96 of them in the supervisor log of the owner,
`_ProactorBasePipeTransport._call_connection_lost` with WinError 10054) that says nothing is wrong: the connection was already gone. This handler drops only
that one; every other error of the loop goes to the default handler."""
from __future__ import annotations

import asyncio
from typing import Any

_CALLBACK = "_call_connection_lost"
_TRANSPORT = "_ProactorBasePipeTransport"                            # the class of the transport, by name: the same callback of another transport is a real error


def is_reset_noise(context: dict[str, Any]) -> bool:
    """True for a ConnectionResetError or ConnectionAbortedError raised in the callback that closes a Proactor transport."""
    error = context.get("exception")
    if not isinstance(error, (ConnectionResetError, ConnectionAbortedError)):
        return False
    where = f"{context.get('message') or ''} {context.get('handle') or ''}"
    return _CALLBACK in where and _TRANSPORT in where


def handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    if is_reset_noise(context):
        return
    loop.default_exception_handler(context)


def install(loop: asyncio.AbstractEventLoop | None = None) -> None:
    (loop or asyncio.get_running_loop()).set_exception_handler(handler)
