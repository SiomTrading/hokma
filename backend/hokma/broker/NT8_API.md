# SiomTrading Futures (NinjaTrader 8): routes and data for the card

Internal kind: `ninjatrader`. What the owner reads: **SiomTrading Futures**, subtitle **via NinjaTrader 8** (`external.PLATFORMS["ninjatrader"]`). Every route needs the per-boot token
(`X-Hokma-Token` or `?token=`). Errors are `{"detail": {"code", "message"}}`.

## Token and network routes (nt8_api.py)

| Route | Body | Answer |
|---|---|---|
| GET /api/nt8/tokens | | {tokens: [{id, name, last4, created_at}]}: never the token |
| POST /api/nt8/tokens | {name?} | {id, name, last4, created_at, token}: the FULL token is in this answer only. 400 bad_name, 409 name_taken or too_many, 503 store_unavailable |
| DELETE /api/nt8/tokens/{id} | | {status:"ok"}; that PC is disconnected at once (close 4001), the others go on; 404 not_found |
| GET /api/nt8/network | | {allow_others, ips, listening, listen_error, port, local_ips, rejected, last_ip, blocked_ips} |
| PUT /api/nt8/network | {allow_others: bool, ips: [str] or text} | the same as GET; 400 bad_ips when an item is not an IPv4 address |
| GET /api/nt8/data | | {has_data, dir, total_bytes, contracts: [{contract: "ES_03-27", root, daily: {from, to} or null, minute: {from, to} or null, tick: {from, to} or null, last_ts: ISO UTC or null, bytes}], live: {assets: ["ES"], last_tick: ISO UTC or null}, last_event: {kind, detail, at} or null}: the block "Datos de NinjaTrader" (SPEC-041 adenda C); from and to are session dates; 503 data_unavailable when the folder cannot be read |

The AddOns do NOT connect through the panel: the bridge listens on its own port (47651, `nt8_bridge.PORT`), only on 127.0.0.1 unless allow_others is on, and any IP that is not allowed (or is blocked) is closed before a byte is read (`nt8_ws`).
An account is named "<team> / <account>" everywhere in Hokma ("NinjaTrader 1 / Sim101"); its mask is still the last four characters.

## `GET /api/nt8/status` (`nt8_api.py`, the other owner; the data comes from `nt8_bridge.Nt8Bridge.status()` and `nt8_pass`)

```
{membership: "active" | "expired" | "no_session" | "blocked",
 activation_expires_at: ISO UTC | null,
 addon: {connected, version, outdated},   (connected: at least one PC)
 teams: [{id, name, last4, created_at, connected, ip, version, outdated, accounts, last_seen}],   (one per token; accounts = live accounts of that PC, a count)
 network: {allow_others, ips, listening, listen_error, port, local_ips, rejected, last_ip, blocked_ips},
 accounts: int,   (the live accounts of the connected PCs, summed; never a list, not even masked)
 last_data_age_s: int | null, platform, os}
```

What `Nt8Bridge.status()` gives (already consumed by `nt8_api.status`): `connected, version, accounts, last_data_age_s, license, outdated, blocked (version_blocked|revoked|None), snapshot_complete, platform ("via NinjaTrader 8"), name ("SiomTrading Futures"), teams, listening, listen_error, allow_others, ips, port, rejected, last_ip, blocked_ips`.
Membership comes from `nt8_pass`: `membership()` (active | no_membership | no_session), `current_activation().exp` (activation_expires_at), `blocked()`, `has_session()`.

Lists: `service.list_brokers` and `service.list_accounts` (the broker and account views of the Mesas screens) carry `platform: "via NinjaTrader 8"` for `ninjatrader` accounts and brokers only; other kinds have no such key. Names: broker `SiomTrading Futures`, accounts `SiomTrading Futures ••••m101`.

There is no `next_attempt_at` in the status and no `POST /api/nt8/portal/retry`: Hokma asks the portal for the activation when an AddOn completes its handshake (it never asks without the machine id the AddOn said), and again every time the owner presses Connect in the AddOn. Only a portal that does not answer or limits (`portal_unreachable`, `rate_limited`) makes the automatic asks wait (5 min, 15 min, 1 h, 6 h).

One token, one NinjaTrader: the entry of the token in `hokma.nt8.tokens` gets `mid` and `bound_at` from the first NinjaTrader that completes the handshake with it. Another machine id gets `token_end {"reason":"in_use"}` inside its encrypted session and close code 4002; the session in force is not touched. Revoking the token deletes the entry, and the machine id with it. Hokma 1.7.3 closes with 4412 "actualiza" any AddOn older than 2.0.2.

## `nt8_pass`: sync and async

Sync (blocking, for threads): `login, logout, membership, ensure_activation, fetch_activation`. Async (run in a worker thread, the loop never waits for the portal): module functions `login_async, logout_async, membership_async, ensure_activation_async` and the same names (`login_async`, ...) on `PassService`, plus `refresh_async`. `nt8_api._call` already awaits coroutine functions, so `_pass().login_async` can replace `login` without `run_in_threadpool`.

## The data and what blocks orders

* A reading older than `pnl.MAX_AGE` (20 s, measured with its `received` stamp) is not data: the account has "no data" at once, a loss rule in restriction refuses new orders with `broker_data_missing` and the reason "SiomTrading Futures (NinjaTrader 8): sin datos recientes". Closing and cancelling go on.
* After ANY connection (the first, a reconnection, an AddOn that closed with reason `overflow`) the cache starts empty. An account is "ready" only when its reading AND its positions have arrived since the connection (`cache.account_ready`). Until then: no P&L reading (rules fail closed), and `place_order` / `replace_order` refuse anything that is not a closing order (`unavailable`, "SiomTrading Futures has not sent the full state of the account yet"). `status.snapshot_complete` says when every account is ready.
* The protocol has NO end-of-snapshot marker: orders and executions of the snapshot follow the positions of each account without a flag. Readiness is therefore "reading + positions". A `snapshot_end` message in a future protocol revision would make the orders part exact too.

## Pending, explicit (not done)

1. **Fills of NinjaTrader in the book (`provenance.SOURCES`)**: NOT added. `book_entries.source` has a CHECK in `db/migrations/0022_execution.sql` (`sim, schwab, alpaca, ibkr, crypto, import, owner`); adding `ninjatrader` to the Python tuple alone would make every insert fail at the database. It needs a migration (schema change, not allowed in this delivery). Until then `sync.apply` reports "broker kind 'ninjatrader' is not a source of the book" in `unresolved` and writes nothing (safe). A test pins both lists so they change together.
2. **`levels.PROTECTIVE_STOP_KINDS`**: NOT added. The protective stop counts as lowering the risk only when the adapter places it atomically with the entry (Schwab bracket). The AddOn places `stop_loss`/`take_profit` as an OCO only AFTER the entry fills, so there is a window with no stop: that needs a design decision, not a flag.
3. **Windows only parts** are in the AddOn (machine id, DPAPI): they are tested in their pure parts and run for real in the test of SPEC-041 point 11 with the owner.
