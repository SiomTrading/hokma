# SiomTrading Futures (NinjaTrader 8): routes and data for the card

Internal kind: `ninjatrader`. What the owner reads: **SiomTrading Futures**, subtitle **via NinjaTrader 8** (`external.PLATFORMS["ninjatrader"]`). Every route needs the per-boot token
(`X-Hokma-Token` or `?token=`). Errors are `{"detail": {"code", "message"}}`.

## Pairing routes (`nt8_pair_api.py`, mine)

| Route | Body | Answer |
|---|---|---|
| POST `/api/nt8/pair/start` | none | `{state:"waiting_addon", code, expires_in}`: code of 8 characters, 5 minutes, ONE attempt |
| GET `/api/nt8/pair/state` | | `{state, code, fingerprint, expires_in, reason, detail, hint}` |
| POST `/api/nt8/pair/confirm` | **`{fingerprint}` required** | `{status:"ok"}`; 400 `bad_request` without it; 409 `fingerprint_mismatch`; 409 `no_request` |
| POST `/api/nt8/pair/reject` | `{fingerprint}` optional | `{status:"ok"}`; 409 `no_request` |
| POST `/api/nt8/pair/cancel` | none | `{status:"ok"}` |
| GET `/api/nt8/pair` | | raw state of the bridge (kept for the tests): `{state: idle\|waiting_addon\|confirm\|offered, code, fingerprint, expires_in, result, detail}` |

`state` of `/pair/state`: `idle | waiting_addon | confirm | waiting_proof | paired | failed`.

* `waiting_addon`: show `code` big and `expires_in` seconds. The owner types it in the NinjaTrader window after confirming the fingerprint.
* `confirm`: an AddOn asked to pair. Show `fingerprint` ("XXXX-XXXX-XXXX") to compare with the NinjaTrader window. **Confirm must send that same fingerprint** (the answer is tied to the AddOn that waits). The card currently posts `{}` to `/pair/confirm`: it must send `{fingerprint}` or it gets 400.
* `waiting_proof`: confirmed; waiting for the owner to type the code in NinjaTrader.
* `paired` / `failed`: how the last try ended, until the owner presses Pair again. `failed.reason`: `bad_code | rejected | expired | cancelled | peer_refused | store_failed`.
* A client that Hokma could not accept (not NinjaTrader of this user, NinjaTrader as administrator, ...) leaves the code waiting: `state:"waiting_addon"` with `reason:"peer_refused"`, `detail` (a code of `nt8_peer.REASONS`) and `hint` (one English sentence, no names, paths or keys). Show `hint` under the code.

## `GET /api/nt8/status` (`nt8_api.py`, the other owner; the data comes from `nt8_bridge.Nt8Bridge.status()` and `nt8_pass`)

```
{membership: "active" | "expired" | "no_session" | "blocked",
 activation_expires_at: ISO UTC | null,
 addon: {connected, version, outdated},
 paired: bool, accounts: int, last_data_age_s: int | null, platform}
```

What `Nt8Bridge.status()` gives (already consumed by `nt8_api.status`): `connected, version, accounts, last_data_age_s, pairing (waiting_addon|confirm|offered|pair_again|paired|unpaired), license, outdated, blocked (version_blocked|revoked|None), snapshot_complete, platform ("via NinjaTrader 8"), name ("SiomTrading Futures"), pair_again`.
Membership comes from `nt8_pass`: `membership()` (active | no_membership | no_session), `current_activation().exp` (activation_expires_at), `blocked()`, `has_session()`.

**Name clash to settle in `nt8_api.py`**: its `platform` is the OS of the machine ("windows" | "macos" | "linux"), while the subtitle for the card is `platform: "via NinjaTrader 8"` in the bridge status and in the lists of brokers and accounts. Pick one key for each (suggestion: keep `platform` = "via NinjaTrader 8" for the subtitle and send the OS as `os`). Not changed here: `nt8_api.py` is not mine.

Lists: `service.list_brokers` and `service.list_accounts` (the broker and account views of the Mesas screens) carry `platform: "via NinjaTrader 8"` for `ninjatrader` accounts and brokers only; other kinds have no such key. Names: broker `SiomTrading Futures`, accounts `SiomTrading Futures ••••m101`.

## `nt8_pass`: sync and async

Sync (blocking, for threads): `login, logout, membership, ensure_activation, fetch_activation`. Async (run in a worker thread, the loop never waits for the portal): module functions `login_async, logout_async, membership_async, ensure_activation_async` and the same names (`login_async`, ...) on `PassService`, plus `refresh_async`. `nt8_api._call` already awaits coroutine functions, so `_pass().login_async` can replace `login` without `run_in_threadpool`.

## The data and what blocks orders

* A reading older than `pnl.MAX_AGE` (20 s, measured with its `received` stamp) is not data: the account has "no data" at once, a loss rule in restriction refuses new orders with `broker_data_missing` and the reason "SiomTrading Futures (NinjaTrader 8): sin datos recientes". Closing and cancelling go on.
* After ANY connection (the first, a reconnection, an AddOn that closed with reason `overflow`) the cache starts empty. An account is "ready" only when its reading AND its positions have arrived since the connection (`cache.account_ready`). Until then: no P&L reading (rules fail closed), and `place_order` / `replace_order` refuse anything that is not a closing order (`unavailable`, "SiomTrading Futures has not sent the full state of the account yet"). `status.snapshot_complete` says when every account is ready.
* The protocol has NO end-of-snapshot marker: orders and executions of the snapshot follow the positions of each account without a flag. Readiness is therefore "reading + positions". A `snapshot_end` message in a future protocol revision would make the orders part exact too.

## Pending, explicit (not done)

1. **Fills of NinjaTrader in the book (`provenance.SOURCES`)**: NOT added. `book_entries.source` has a CHECK in `db/migrations/0022_execution.sql` (`sim, schwab, alpaca, ibkr, crypto, import, owner`); adding `ninjatrader` to the Python tuple alone would make every insert fail at the database. It needs a migration (schema change, not allowed in this delivery). Until then `sync.apply` reports "broker kind 'ninjatrader' is not a source of the book" in `unresolved` and writes nothing (safe). A test pins both lists so they change together.
2. **`levels.PROTECTIVE_STOP_KINDS`**: NOT added. The protective stop counts as lowering the risk only when the adapter places it atomically with the entry (Schwab bracket). The AddOn places `stop_loss`/`take_profit` as an OCO only AFTER the entry fills, so there is a window with no stop: that needs a design decision, not a flag.
3. **Windows only parts** (`nt8_pass.machine_id`, `nt8_peer` table, image path and SID) were reviewed line by line and tested in their pure parts, but have not run on Windows. If pairing fails on the demo machine, the card shows `hint` with the reason code.
