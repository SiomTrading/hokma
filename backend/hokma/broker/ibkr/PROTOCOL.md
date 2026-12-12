# IBKR connection protocol notes

What Hokma sends to IB Gateway, what it reads back, which codes it handles, and which values were checked against the official
documentation. A value marked **unverified** was not found in the official documentation (or could not be fetched); it is used as stated
and must be measured against a real paper account before it is trusted.

Official documentation (TWS API, base `https://interactivebrokers.github.io/tws-api/`). Pages used for the values below:

| Topic | Page |
|---|---|
| Error and notice codes | https://interactivebrokers.github.io/tws-api/message_codes.html |
| Market data requests and generic ticks | https://interactivebrokers.github.io/tws-api/market_data.html |
| Market data types (live, frozen, delayed) | https://interactivebrokers.github.io/tws-api/market_data_type.html |
| OCA groups | https://interactivebrokers.github.io/tws-api/oca.html |
| P&L (`reqPnL`, `reqPnLSingle`) | https://interactivebrokers.github.io/tws-api/pnl.html |
| Account and portfolio updates | https://interactivebrokers.github.io/tws-api/account_updates.html |
| IB Gateway auto restart | ibkrguides.com, page "auto-restart-considerations" (address not recorded) |
| IB Gateway installers | https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ (answers HTTP 200 for the four files below) |

## 1. Connection

* One socket from Hokma to IB Gateway on this same machine: host `127.0.0.1` only, checked by `check_address` before the socket is opened.
* Ports (verified): IB Gateway live **4001**, paper **4002**. TWS (not offered by Hokma): live 7496, paper 7497.
* Library: `ib_async` 3.1.0 (PyPI, 2026-12-07), BSD-2-Clause, Python >= 3.11. It speaks the binary protocol (protobuf frames, server versions 226 to 228)
  over asyncio. It is imported only by `_lib.py`.
* One `clientId`, fixed, in `providers.json` (`stream.client_id`). A second connection with the same id is refused by Gateway (error 326).
* Handshake: `API\0` plus the supported version range, answer with the server version, `startApi`, then `nextValidId` and `managedAccounts`.
  The session is ready when both arrived. Hokma does not use the library's startup sync; it asks for what it needs (section 3).

## 2. Limits

| Limit | Value | Status |
|---|---|---|
| Market data lines per connection | 100 by default (`max_symbols` in `providers.json`); beyond it IBKR answers error 101 | verified (100 lines) |
| Messages per second to Gateway | 50 | verified |
| Hokma's own queue | 45 per second, orders first (`stream.messages_per_second`); the library's limiter (`Client.MaxRequests`, default 45 per 1 s) stays as a backstop 5 above it | Hokma decision |
| `reqPnLSingle` update rate | about 1 per second | verified |
| `reqPnL` update rate | not documented | **unverified** (Hokma uses the age of the last update, see section 6) |
| `reqAccountUpdates` | every 3 minutes unless a position changes; one account at a time | verified |
| Historical data request pacing (60 per 10 minutes and the identical-request rule) | not checked | **unverified** |

## 3. Calls Hokma makes

| Call | When | Fields read |
|---|---|---|
| `reqMarketDataType(n)` | at connection and after every reconnection (default 3, bug 1314) | 1 live, 2 frozen, 3 delayed, 4 delayed frozen (verified). With 3 an instrument the account has a subscription for is expected to stream live and the others to stream the free delayed prices, each tick says which in its market data type; **unverified** against a real Gateway |
| `reqMktData` | one per instrument, streaming (never a snapshot) | bid, ask, last and their sizes, volume, open, high, low, close, mark, market data type; for options also the model computation (IV, delta, gamma, theta, vega, option price, underlying price), call or put open interest and option volume |
| `reqHistoricalData` (`keepUpToDate=True`, `formatDate=2`) | candle in progress, 1 minute | open, high, low, close, volume per bar, epoch seconds |
| `reqHistoricalData` (one answer) | history fetcher | same |
| `reqContractDetails` | futures root to contract, hours, conId lookup | conId, local symbol, expiry, multiplier, minimum tick, time zone, `tradingHours`, `liquidHours`, real expiration date |
| `reqSecDefOptParams` | option expirations and strikes | exchange, trading class, multiplier, expirations, strikes |
| `reqAccountUpdates(account)` | after connection | `NetLiquidation`, `TotalCashValue`, `BuyingPower` per currency; portfolio lines (position, market price and value, average cost, unrealized and realized P&L) |
| `reqPnL(account)` | after connection, streaming | daily, unrealized, realized |
| `reqPnLSingle(account, conId)` | per open position, streaming | position, daily, unrealized, realized, value |
| `reqAllOpenOrders` | after connection | every open order, including the ones the owner put by hand |
| `reqExecutions` | after connection (after the open orders are in) | the executions of the day with their commission |
| `placeOrder` | orders | see section 5 |
| `cancelOrder` | cancel | status events |
| `whatIfOrder` | preview | margin change, commission, warning text |
| `reqCurrentTime` | every `stream.heartbeat_seconds` (15), the only periodic request | the answer is the proof of life; no answer in `stream.idle_timeout_seconds` (30) closes and reconnects |

Generic tick lists (from the `reqMktData` table, same ids as the official table; the table was read in the library documentation, not re-fetched
from the official page: **unverified** for this build): options `100,101,106` (option volume, open interest, implied volatility); everything
else `221` (mark price).

Volume units of stocks (shares or lots of 100) in tick type 8: **unverified**, the value is passed on as IBKR sends it.

## 4. Codes Hokma handles

Verified against the official table: 1100, 1101, 1102, 2104, 2106, 2158, 502, 10197 and 354. Every other code below is marked **unverified**: it is used as stated.

| Code | Meaning | Session reaction |
|---|---|---|
| 1100 | Connectivity between IB and TWS or Gateway lost | `reconnecting` / `lost` |
| 1101 | Connectivity restored, data lost | `live`; every stream is asked for again |
| 1102 | Connectivity restored, data maintained | `live` |
| 2104, 2106, 2158 | Data farm connection is OK (market, historical, secure) | no change; after a competing session (10197) back to `live` and streams asked again |
| 502 | Could not connect to TWS (nothing listens on the port) | `down` / `connections.ibkr_gateway_closed`, keeps retrying |
| 10197 | No market data during competing live session | `down` / `connections.ibkr_competing_session`; resumes at the next farm notice |
| 354 | Requested market data is not subscribed | that key only: `market.not_entitled`, not asked again |
| 10089 | Requested market data requires additional subscription | **unverified** (not in the official table): treated exactly like 354 |
| 10186 | Not subscribed, and delayed data not enabled | **unverified** (listed by the library as ending a stream): treated exactly like 354 |
| 162 with "permissions" in its text | Historical data refused for lack of a market data subscription | **unverified** text: a history answer with no bars and this refusal is `not_entitled` (the chart and the agent tool say the account has no subscription); the log line `ibkr error code=162` is what tells it apart from a contract that does not exist (200) |
| 101 | Max number of tickers reached | **unverified**; that key only: line limit, not asked again |
| 200 | No security definition found | **unverified**; that key only: unknown symbol |
| 326 | Client id already in use | **unverified**; `reconnecting` / `client_id_busy` |
| 321 | Server error when validating an API client request | **unverified** as a read-only signal: it is not used alone; on an order it is reported as `read_only` |
| 109, 163, 399, 404 | Price out of range, order held or refused by the order precautions | reported to the connector as `precaution` (code `ibkr_precaution`); there is no single official code for "held by precaution": **unverified** mapping |
| 161, 10147, 10148 | Cancel refused (order not in a cancellable state) | **unverified**; reported as `cancel_refused` |

Notices in the 2100 to 2199 range are warnings and never end an order or a stream.

## 5. Orders

* Types: `MKT`, `LMT`, `STP`, `STP LMT`. `tif` `DAY` or `GTC`. `outsideRth = False`. Nothing else is built: no algorithm, no condition, no adjustment.
* Bracket: the entry is sent with `transmit=False`, each child carries `parentId` of the entry, and the last child is the only other order with
  `transmit=True`. One delivery; the children live in IBKR's servers.
* OCO: the same `ocaGroup` and `ocaType = 1` (cancel all other orders in the group with block; verified in the OCA page).
* Connector (`IbkrBroker`): a bracket is the entry (`transmit=False`, its own `tif`) plus a stop (`STP`, `auxPrice`) and a target (`LMT`), both `GTC` and on the
  opposite side, with `parentId` of the entry. When both exits exist they also share an `ocaGroup` (`<orderRef>:oca`) with `ocaType = 1`, so one cancels the other
  whatever IBKR does with the exits of a parent order by itself (that default is **unverified**: check on the paper account that a filled target cancels the stop).
  With one exit there is no group. A stop-limit or stop entry is allowed as the parent.
* Idempotency: `orderRef` is `hk-` plus the fingerprint of the order, cut to 44 characters (the exits add `:sl` and `:tp`). A second order with the same reference the
  same day is refused by Hokma before it leaves (`ibkr_duplicate_order`), also after the first one was cancelled; an order that IBKR refused may be sent again. The maximum
  length IBKR accepts in `orderRef` is **unverified**.
* Refusals reach the caller as `ibkr_<code>` (the number IBKR sent, never its text); 109, 163, 399 and 404 are `ibkr_precaution`, and 321 on an order is `ibkr_read_only`
  (**unverified**, see section 4). An error about an order only refuses the group when some order of it is not taken by IBKR afterwards (status other than PreSubmitted,
  Submitted or Filled): a warning on an order that is working does not refuse it. A refused group is cancelled whole.
* A change (`replace_order`) is `placeOrder` with the same order id: quantity, prices and `tif` only; the instrument, side and type must be the same, exits are not part of it.
* A cancel waits up to 5 seconds for `Cancelled`; an order that is already done answers "the order is not working".
* Futures: `reqContractDetails` with the root and the contract month must give exactly ONE contract (never a continuous one). Its multiplier and its minimum tick must equal
  the ones of the contract sheet (`hokma.contracts`), else `ibkr_contract_mismatch`. A minimum tick that differs from the tick of the sheet for futures that trade with
  several tick sizes would be refused too: **unverified** for such products (the cases of the sheet are NQ, ES and their micros).
* Executions: each `execDetails` is kept once by `execId` with its commission (`commissionAndFeesReport`), also after a reconnection (the day's executions are asked for again).
  They travel in `Order.data["executions"]` and the sync of the book writes one `fill` and one `commission` entry per execution, source `ibkr`. Orders the connection saw
  and IBKR no longer lists as open (filled, cancelled) are kept in memory until Hokma restarts.
* Order ids come from `nextValidId` and the library's counter; a child's `parentId` is the id of the entry of the same group.
* The owner's own orders arrive with `reqAllOpenOrders` and the order events; their status is read, never changed unless the owner asks.

## 6. Freshness of the account numbers

* `PnlRecord.updated_at` is the monotonic clock reading of the last `reqPnL` update. The reader (`hokma.broker.pnl.read_ibkr`) treats data older than `pnl.MAX_AGE` (the
  value of the module, 20 seconds: 4 reads of 5 seconds) as "no data from the broker" at once. The rate of `reqPnL` is **unverified**: if IBKR only sends it when the number
  changes, a quiet account would look stale. MAX_AGE is to be measured on the paper account (is there an update every second with nothing open?) and changed there if needed.
* The day P&L of an account is the `dailyPnL` of `reqPnL`; `equity_now` is `NetLiquidation`; the start of the day is their difference of the same cache. Open P&L of a
  position is `unrealizedPNL` of the portfolio line and its day P&L the `dailyPnL` of `reqPnLSingle`; a number IBKR did not send is None.
* IBKR streams the values and portfolio of ONE account at a time (`reqAccountUpdates`): the first account the connector asks for is the one; another account of the same Gateway
  answers `ibkr_account_not_streamed` and has no balance. Multi-account Gateways are not covered (`reqAccountSummary` would be the way).
* `NetLiquidation` comes from `reqAccountUpdates` (every 3 minutes unless a position changes), so it can be older than the daily P&L.

## 7. IB Gateway

Installers (verified, HTTP 200), base `https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/`:

| System | File |
|---|---|
| Windows | `ibgateway-stable-standalone-windows-x64.exe` |
| Linux | `ibgateway-stable-standalone-linux-x64.sh` |
| macOS Apple Silicon | `ibgateway-stable-standalone-macos-arm.dmg` |
| macOS Intel | `ibgateway-stable-standalone-macosx-x64.dmg` |

* Silent install mode (install4j `-q`): **unverified**. The card opens the installer window and tells the user to follow it.
* Default install folders (usual, **unverified**): Windows `C:\Jts\ibgateway\<version>\ibgateway.exe`, Linux `~/Jts/ibgateway/<version>/ibgateway`,
  macOS `/Applications/IB Gateway <version>/`.
* How Hokma knows Gateway is running (`gateway.py`): a program Hokma started, else `pgrep -f -i "ibgateway|ib gateway"` (Linux, macOS) or `tasklist` for `ibgateway.exe` (Windows).
  The process names are **unverified**; a wrong guess only moves the card between `closed` and `api_off`, the port probe (4002 paper, 4001 live) decides `ready`.
* The card's `read_only` state is set only when an order is refused with a read-only code (see 321 above, **unverified**); it clears when the connection changes.
* Restart: Gateway can restart once a day (optional auto restart, verified); a manual login is needed again every Sunday about 01:00 ET (verified in the
  auto restart guide). A weekly second factor is **unverified**. Hokma treats each as an ordinary drop: `reconnecting`, then live again.
* Paper account: in the IBKR portal, Account Settings, Paper Trading Account, "Share real-time market data subscriptions with paper trading account".
  The name comes from the titles of the FAQ pages (the official page itself answered 403): **unverified**. Time to activate: **unverified**.
* Options to turn on in Gateway (Configure, Settings, API): "Enable ActiveX and Socket Clients", off "Read-Only API", socket port, trusted IP 127.0.0.1.
  Read-only API refusal code: **unverified** (see 321 above).

## 8. Account check

Gateway reports the accounts it is signed in to (`managedAccounts`). The session compares the HMAC fingerprint of each with the fingerprint of the account saved
in the credential store. When the saved one is not among them the state is `down` / `connections.ibkr_wrong_account`, no subscription is made and no order can
go out. Nothing here is logged: logs carry the kind of call, the code and milliseconds, and the logging filter masks every account number.

## 9. Still to measure on the paper account

Everything marked **unverified** above, plus: the real rate of `reqPnL`, the volume units of tick 8, the order precaution codes, the read-only refusal code, the
silent installer mode, and the activation delay of shared data in a paper account.

### Reported while integrating (all **unverified**, nothing here was confirmed against IBKR)

* Futures exchanges: `FUTURE_EXCHANGES` in `market/adapters/ibkr.py` (ES, NQ, MES, MNQ, RTY, M2K on CME; YM, MYM on CBOT; CL, MCL, NG on NYMEX; GC, MGC, SI on COMEX) is
  from memory of the usual listings. A root that is not in it is asked with no exchange and IBKR answers every listing.
* History durations: the span of each timeframe is asked as `N D` (up to 365 days) or `N Y`; whether IBKR accepts each duration with each bar size, and how far back each
  bar size goes, is not checked.
* History pacing: the figure of 60 requests per 10 minutes is from the library documentation; a practical rate of about 20 per minute was reported and is not confirmed.
  Hokma only waits for each answer (90 seconds at most) and skips the symbol for a while when it fails, it does not pace history by itself.
* Volume unit of tick 8 (shares or lots of 100) and the unit of the volume of a history bar: passed on as IBKR sends them.
* `pnl.MAX_AGE` (20 seconds) against the real update rate of `reqPnL`: to be measured on the paper account.
* Bracket: that IBKR cancels the other exit by itself when one fills is covered by the OCO group Hokma sends (`ocaType = 1`), but the behaviour of the parent's own
  children without the group was not observed.
* Code 321 as a read-only signal and code 10089 as "no market data permission": 321 is not used alone, 10089 is treated like 354.

## Trust in the installer and the installed program

- The installer download follows no redirect by itself: the first address and every redirect target must be https on download2.interactivebrokers.com, or nothing is written.
- Windows: Authenticode must be Valid and the signer must be exactly the certificate read from the real installer on 2026-12-10: CN and O "Interactive Brokers Group, Inc.", C US, serialNumber 4251887 (registration number, stable across renewals), issued by O "DigiCert, Inc." (DigiCert Trusted G4 Code Signing RSA4096 SHA384 2021 CA1). Fixed in providers.json `gateway.signers.windows`. Only the lines STATUS, SUBJECT and ISSUER of the PowerShell answer are read, each parsed as a distinguished name.
- macOS: codesign --verify --strict --deep, spctl for the installer, no ad hoc signature, and TeamIdentifier exactly `gateway.signers.macos.team_id`. UNVERIFIED: the Team ID could not be read without a Mac; it is null, so on macOS nothing passes (fail closed) until it is set from the real installer (codesign -dv).
- Linux: the .sh installer has no signature and IBKR publishes no hash (unverified); it relies on the pinned host. The installed program is accepted only when it and every folder above it up to the home folder belong to the user or root and are not writable by group or others.
- No link anywhere in the path (each part is looked at with lstat; the file is opened with O_NOFOLLOW on POSIX). The program is searched in the usual folders only until one passes the check; its exact path is then saved and used alone. Right before each start the check is repeated and the file must still be the same one (device, inode, size, time).
