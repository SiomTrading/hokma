"""Pairing routes of the SiomTrading Futures card (SPEC-038, wire contract A4 and A5). The owner presses Pair, Hokma shows a code; when the AddOn asks to pair,
the card shows its fingerprint and the owner compares it with the one in the NinjaTrader window and confirms; then the owner types the code in NinjaTrader. Every
route needs the per-boot session token (`X-Hokma-Token` or `?token=`), like the rest of the API. Errors are {"detail": {"code", "message"}}.

    POST /api/nt8/pair/start    -> {state: "waiting_addon", code, expires_in}   a new code of 8 characters, valid 5 minutes, ONE attempt (a pairing under way is cancelled)
    GET  /api/nt8/pair/state    -> {state, code, fingerprint, expires_in, reason, detail, hint}
            state: idle | waiting_addon | confirm | waiting_proof | paired | failed
              idle           nothing under way
              waiting_addon  the code is shown (`code`, `expires_in` seconds left); no AddOn asked yet
              confirm        an AddOn asked to pair: `fingerprint` ("XXXX-XXXX-XXXX") is to be compared with the NinjaTrader window, then confirm or reject
              waiting_proof  confirmed: the owner types the code in NinjaTrader and the AddOn proves it
              paired         the last pairing ended well (until the owner starts another)
              failed         the last one ended badly: `reason` is bad_code | rejected | expired | cancelled | peer_refused | store_failed. For peer_refused, `detail` is a
                             code and `hint` a short English sentence that says why Hokma did not accept the client (not NinjaTrader of this user, NinjaTrader
                             as administrator, ...); it carries no name, path or key. A refused client leaves the code waiting (state stays waiting_addon with a reason).
            code / fingerprint / expires_in are null when they do not apply.
    POST /api/nt8/pair/confirm  {fingerprint}  -> {status: "ok"}
            The fingerprint is REQUIRED and must be the one shown: the answer is tied to the AddOn that waits. 400 bad_request without it; 409 fingerprint_mismatch when it
            is not the one shown; 409 no_request when no AddOn is waiting for the answer (or it was already answered).
    POST /api/nt8/pair/reject   {fingerprint?} -> {status: "ok"}   409 as above
    POST /api/nt8/pair/cancel   -> {status: "ok"}
    GET  /api/nt8/pair          -> the raw state of the bridge: {state: idle | waiting_addon | confirm | offered, code, fingerprint, expires_in, result, detail}
"""
from __future__ import annotations

from fastapi import APIRouter, Header, Query, Request

from hokma.broker.nt8_api import _fail, _guard, _json

router = APIRouter(prefix="/api/nt8/pair")


def _bridge():
    from hokma.broker import nt8_bridge

    return nt8_bridge.get_bridge()


@router.post("/start")
def start(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    return {"state": "waiting_addon", **_bridge().pair_start()}


@router.get("/state")
def card_state(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    return _bridge().pair_card()


@router.get("")
def state(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    return _bridge().pair_state()


def _decide(accept: bool, fingerprint: str | None) -> dict:
    bridge = _bridge()
    if not bridge.pair_decide(accept, fingerprint):
        if fingerprint is not None and bridge.pair_state()["state"] == "confirm":
            raise _fail(409, "fingerprint_mismatch", "That is not the fingerprint of the AddOn that is waiting.")
        raise _fail(409, "no_request", "No AddOn is waiting for an answer.")
    return {"status": "ok"}


def _fingerprint(body: dict, required: bool) -> str | None:
    value = body.get("fingerprint")
    if value is None and not required:
        return None
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 32:
        raise _fail(400, "bad_request", "The fingerprint of the AddOn is required.")
    return value.strip()


@router.post("/confirm")
async def confirm(request: Request, x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    return _decide(True, _fingerprint(await _json(request), True))


@router.post("/reject")
async def reject(request: Request, x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    return _decide(False, _fingerprint(await _json(request), False))


@router.post("/cancel")
def cancel(x_hokma_token: str = Header(default=""), token: str = Query(default="")) -> dict:
    _guard(x_hokma_token, token)
    _bridge().pair_cancel()
    return {"status": "ok"}
