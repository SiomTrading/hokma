# Changelog

## 1.8.30

- Fixed: The NinjaTrader 8 AddOn is now version 2.2.2: the stop and the target are always placed, even when NinjaTrader is slow to update the position; if the position never shows up, the leftover exits are cancelled; if the broker rejects the stop, the AddOn reacts; no orders are sent to accounts the AddOn is not watching yet; and the "no market data handler to unsubscribe" warning no longer appears when NinjaTrader compiles or closes. Download the new zip from Connections, NinjaTrader 8 and import it again in NinjaTrader (Tools, Import, NinjaScript Add-On).

## 1.8.29

- Fixed: The NinjaTrader 8 AddOn is now version 2.2.0: the error no longer appears when NinjaTrader is closed, also while the AddOn is syncing data, and the stop is protected after a partial fill. Download the new zip from Connections, NinjaTrader 8 and import it again in NinjaTrader (Tools, Import, NinjaScript Add-On).

## 1.8.28

- New: New tab Registro in the Backtest screen and a log file of its own (<working folder>/logs/optimizer.log, rotated by size, UTF-8, no secrets): the request with its parameters, the source, the contracts joined and the rollovers used, the range asked and the one used, the bars loaded, every combination of a grid with its result, the final summary and every error with its cause and traceback, one line each with the time and the id of the run. The tab has buttons to copy the path and the whole log.
- New: The Backtest screen works like the Strategy Analyzer of NinjaTrader: set up the strategy, instrument, dates and parameters on the left, press Run, read Summary, Trades, Chart, Optimization and Reviews in tabs, and talk to Hokma in the chat fixed on the right.
- New: The Strategies module has two tabs: Strategies, with a tree of folders (a folder for each type of asset, then each strategy with its versions, plus your own folders) and one chat of Hokma, and Optimizer, which is the former Backtest screen opened on the version you picked in the tree. You can create, rename, move and delete folders and strategies from the tree, and a strategy that is on in a desk cannot be deleted. In the Settings of a desk, the new Strategies section lets you pick one or many strategies by their exact version, from the same tree; the desk is tied to those versions (not to a name), the tree marks them as On, and the block on deleting uses that link. Turning one on or off there is only your decision. The old keys that were already the id of a version are tied automatically; the others stay as they were.
- New: A remote MCP server that signs in with a personal key (Gamma's MCP) can be added with its key, or the key can be saved later with the Key button in Settings > Extensions. Hokma checks the key with the server, keeps it only in the secure store of the computer and never shows it whole again.
- New: The chief of a desk now works on its own: ask it in the chat to launch any agent of the desk and it starts at once with the model the desk gave it, then it reads the result and tells you; if the executor of scheduled tasks is off it starts it, and the "Run now" button no longer asks you to restart Hokma. Ask it for routines for any agent of the desk: create, list, change, pause, resume, run now or delete. A routine you ask for in the chat is on at once; one the chief creates on its own stays off until you turn it on. The tasks the chief creates for the agents of its desk run by themselves, and the chief can bring agents and whole teams into the desk or take them out, with the same seats the panel shows. A launch stops when the weekly budget of the desk is spent.
- New: Creating a desk is now a conversation in the chat. Press "+ Create desk": a chat with Hokma opens and Hokma asks what you want to trade, the style (intraday, swing of stocks, options swing, premium selling, long term, fixed income or bots), the agents and the rules, skipping what you already said. It shows the templates, the teams of agents (Analysts, Debate, Risk committee, Investor filter, Earnings drift, Execution) and the loose agents, plans the desk with `desk_dry_run`, shows the summary and creates it only after your yes, which the chat asks for in every mode, "Do everything without asking" included. The desk is made from that summary, with its own DESK.md, and the form of four steps is gone. Every desk now has the Analysis tab: a desk that is not an options desk runs the analysts and, when it carries them, the debate and the judge, with no order; a desk of bots only reads the chart. Desks made before get a line (intraday) and the Analysis tab when you update.
- New: NinjaTrader 8 connects to Hokma like a broker: in Connections, SiomTrading Futures, press Add NinjaTrader to make a token for each NinjaTrader computer, paste it in the Hokma window of NinjaTrader and press Connect, and the computer reconnects by itself when either side restarts. Hokma listens on its own port (47651) for as many computers as you add, only on this computer unless you turn on Allow other PCs and list their IPs, each token can be revoked alone, five wrong tokens from one IP block that IP for 15 minutes, and everything after the handshake is encrypted.
- New: NinjaTrader 8 data now lands in Hokma: the Hokma AddOn downloads daily, minute, tick and Bid/Ask history and records live ticks, minute bars and daily bars into Parquet files on this PC, and Connections > NinjaTrader 8 shows what each contract holds.
- New: Interactive Brokers connects to Hokma through IB Gateway: in Connections, Interactive Brokers, install Gateway, save your username and account number (they stay in your computer's credential store), choose Paper or Live, sign in to Gateway and press Add. Prices, candles and options of shares and futures arrive by streaming, your balance, positions and profit and loss are read from IBKR, and the chat can place, change and cancel orders (brackets with stop and target included) once you turn the orders switch on.
- New: New: you can ask in the chat for an order on any account you connected, even one that no desk uses ("buy 1 MNQ on Sim101 with a stop at 21000 and a target at 21100"). It goes out as your order, with the stop and the target in the same order (the broker places them as an OCO when the entry fills), and Hokma works out the contract of a future (the front month, or the one the account already holds). Also move a stop, cancel an order, close a position (NinjaTrader's own Flatten) and read what an account holds with the new tools account_order_place, account_order_replace, account_order_cancel, account_position_close and account_position_list (task 3783)
- New: New: a strategy of a desk can take its entries by itself on NinjaTrader. Tell the chat "put the strategy ema_vwap_cross live in the desk NQ with the account Sim101" and from then on, at each closed bar, Hokma decides and sends the entry as a normal order (market, limit or stop) with its stop and its target in the same order: NinjaTrader places them as an OCO when the entry fills, never an ATM. It goes through the same hard limits as the agents of a desk (the orders switch of the broker, the capital of the desk, the stop, the loss of the day, the size) and asks nothing of you unless you put the desk in ask mode. "Stop it" makes it decide nothing more; the position it holds and its stop and target stay at the broker. It runs while Hokma and NinjaTrader are open, trades only the bar that just closed (a bar that reaches Hokma late is not traded), reads what the account holds from the broker at each bar (it never enters over a position or an order that is working) and uses the bars the AddOn pushed, or the source available for the chart when there are none. The chat can also list what each live strategy did on its last bar.
- New: New: the strategy ema_vwap_cross, ready to run in a desk: long when the EMA of the close crosses above the VWAP of the regular session (09:30 to 16:00 New York) and short when it crosses below, stop at 2 ATR, target at 2R, 1 contract, no adding. It appears in the list of strategies of the factory and can be backtested like any other (its parameters: ema_length, atr_length, atr_stop, r_multiple, qty).
- New: The NinjaTrader card has a Download AddOn button: it saves Hokma-NT8-AddOn.zip in your Downloads folder, shows where it went, and on Windows copies Newtonsoft.Json.dll to Documents\NinjaTrader 8\bin\Custom when it is missing (the AddOn needs it to import). The install steps are updated.
- New: Learn opens on a new first topic, "What is Hokma", the README of the fund: AI-managed fund, the Strategy Creator and the Optimizer, the Fund and the Capital, the desks, and what Hokma connects to. The reader now shows tables, task lists and the guide images (relative paths like assets/x.png, served by the local api with the session token; http images and raw HTML are still never rendered). Images that are not in the guide yet stay hidden (task 3795).
- New: The owner turns a strategy version on and off live, per account of the desk, from the strategies of the desk: a switch with its state, Linked apart from Live, and the kind of account (Sim or NinjaTrader). Turning off leaves the position and the orders where they are; a box closes them. It runs first in the Sim: a real NinjaTrader account stays behind its orders switch, which is off by default (task 3799).
- New: The chat of a desk has a "new session" button: it saves the current session (archived, it stays in the chat list) and opens a clean one with the same chief, model and connection. The token cap belongs to the desk and does not reset, and the live strategy is not touched (task 3800).
- New: The Strategies module has a Live tab: the approved versions with their state, a desk and account selector and the on/off. Turning on links the version to the desk, ties the account and runs it in one step, all or nothing, with the same switch and the same engine as the desk; turning off is the desk's call and does not unlink. In the desk the section says 'Estrategias que usa esta mesa' (task 3802).
- New: The desk can now have a rule of days without opening positions (for example Fridays), counted as the calendar day in New York. A new guard blocks every opening of the desk on those days and always lets closes through; the rule is always a restriction, taking a day out of the list asks for the loosening confirmation, and the chat recognises sentences such as "the strategies must not trade on Fridays" (task 3872).
- New: The chat tool desk_rule_propose accepts the new control no_trade_days with a list of days as its value, and the desk chief and Risk agents no longer ask restriction or notice for it, since it is always a restriction (task 3874).
- New: A strategy running live no longer opens positions on the days the desk does not trade (New York calendar day): the entry is left out and the event of the bar says "entry_blocked: no_trade_day", the run stays running, and a close, a stop or the strategy's own exit always leaves; in a reversal only the close leaves. A desk that already had the instruction "do not trade on Fridays" gets it converted into the rule when Hokma starts, and the owner is told in Avisos (task 3873).
- New: The Rules tab of a desk can add and edit the rule of days without entries: seven boxes (Mon to Sun) replace the number field, there is no restriction or notice question because the rule is always a restriction, and the row reads "No entries: Monday, Friday (New York time)" (task 3875).
- Changed: The optimizer no longer asks the owner anything. The notice "Suggestion: N unanswered questions", the pinned message with the questions in the chat of the Backtest screen, the routes to read and save the answers and the recalculation by answers are gone. The checks that needed a fact the backtest does not hold are read by the system when it can (prices only data, continuous series, bars inspected, parameters chosen by the walk forward) and, when it cannot, they leave the verdict as "Not evaluated" so that none of them holds it. Old verdicts keep their rows; run the evaluation again to see the new texts.
- Changed: The optimizer uses every core that the memory allows, runs the TPE in fixed batches of 8 points, and refines and confirms the best points in parallel, with the same points and the same best result on any number of processes (bug 1356).
- Changed: The optimizer has a repeatable speed bench (scripts/bench_optimize_1356.py) that times the same 200 point search before and after the speed changes (bug 1356).
- Changed: Measured speed of the optimizer on the reference case of SPEC-051 (synthetic ema_vwap_cross, MNQ 5m, 12 months, 200 points, 5 shared cores, 4 processes): 396.4 s before, 111.5 s now (28%), with the same best point and engine objective as the exhaustive search with the engine (301.2 s today). The work is 316 s of one core, so 8 cores would take about 48 s and 16 cores about 24 s. The bench script has a `--workdir` option and the numbers in its docstring (SPEC-051 R18, R20, R21, task 3871).
- Changed: The fast sweep of the optimizer no longer recomputes the same indicator for every point: the arrays of an indicator are kept per series of bars and shared (read only) by the points that use the same arguments, the factory indicators no longer render every bar to JSON to hash their inputs, and the bar context of the strategy driver is built with fewer checks per bar. The numbers are the same (SPEC-051 R20, bug 1356).
- Changed: The optimizer builds every driver of a desk's search, fast sweep and engine confirmation alike, with the desk's no_trade_days, so both skip the same days by the same guard and the order of the fast sweep does not differ from the engine's because of that rule (SPEC-051 R35, task 3876).
- Changed: A strategy with a stop and a target now has the fast sweep before the engine, which runs only the best points: the result is always the one of the engine with the fill model of NinjaTrader 8, and the warning says why a strategy has no fast sweep (bug 1356).
- Changed: A grid of more than 400 valid points is now searched in two stages (a coarse sample of every numeric axis, then the points around the best 5), the optimizer tells how many points were tried of how many possible, and a warning appears when the fast sweep and the engine disagree on the order of the best points (rank correlation under 0.5). The Optimizer screen shows these warnings, and why a strategy has no fast sweep, in a sentence in Spanish and English. The result is always the one of the engine (SPEC-051 R7, R8, R14 to R17, R22, task 3870).
- Changed: The boss of a desk can now put strategies live and stop them from the chat of its desk (live_strategy_start and live_strategy_stop answered "blocked: only in the main chat"). It acts only on its own desk and with the accounts of that desk: another desk or an account that is not in its desk is refused with the reason. The main chat still acts on every desk. Same hard limits and same checks as before; no approval or button is added.
- Changed: A version of a strategy now carries the symbol and the contracts it is turned on with (default_symbol and default_contracts, asked when it is saved), the versions that already exist get theirs from their code or their last backtest, a version that wrote its contracts or the value of a point in its code only runs with those, and the contracts are never an axis of an optimization (bug 1359).
- Changed: The switch of a strategy in live (the screen of the desk and the global zone) now has the fields Symbol and Contracts, filled with the defaults of the version, and under them the text "Risk per trade: X USD" for the account. When the risk is over the cap, the text turns red with the cap and its base and the switch does not turn on. A version that fixes its size in the code shows the fields locked with the reason (bug 1359).
- Changed: The exponential moving average is the one of NinjaTrader 8 everywhere in Hokma (the first value is the first close, there is no empty start), and a futures backtest reads the NinjaTrader 8 data that Hokma saved: the source "NinjaTrader 8 (saved data)" is in the list of data sources and is the default of a future.
- Changed: Changed: The Backtest panel widens by dragging its edge, uses the asset and time frame selectors of the chart, lists every commission table and the connected data sources (a run uses only the source picked), and sends the contracts as a fixed size. The strategy creator asks for the stop, the target and the contracts before it creates a strategy.
- Changed: Changed: The Backtest setup panel is redrawn like the properties of the Strategy Analyzer: its width stays between 280 and 520 px, and its content flows inside it (long names get an ellipsis and a tooltip). It has folding sections (Strategy, Data, Parameters, Advanced), every field has the same height, the asset is a full-width field with its symbol and name, the time frames wrap into rows, the parameter table adjusts its columns and keeps its numbers on the right, the asset and time frame popups stay inside the window, and Run is always visible at the bottom.
- Changed: A strategy is always shown with the name you gave it ("Cruce VWAP v2"), never with a code, and the Creator asks for that name together with stop, target and contracts and keeps it when it saves a new version. A new strategy goes straight to the Optimizer without anybody approving it: Ben reviews its logic only when you ask him to and only reports findings: nothing he says changes a version, hides it or takes it out of the Optimizer or the tree. Turning a strategy on in a desk is your decision alone.
- Changed: Changed: When you have a position open with no saved plan, or with a plan that has no stop, an agent can now place a protective stop on it without waiting for your approval, but only a plain stop on the opposite side, only on a position that belongs to its own desk (its account is linked to that desk alone, or the desk has entries of its own on it), never for more than that desk opened, counting every exit order already open on that symbol and side (stops, limit targets and the legs of OCO and bracket orders), on the protective side of the current price and at least 0.25% away from it (the rule min_protective_stop_pct, which you can change in the chat), and never looser than a stop already open. If the price or any open order cannot be read, it waits for you. Moving, replacing, cancelling, reducing or closing that position still waits for you.
- Changed: NinjaTrader 8 connects the way you expect. One token belongs to one NinjaTrader: the first one that connects with it keeps it, and a second NinjaTrader that uses the same token is told to create its own, while the first one stays connected. Hokma now activates your membership the moment you press Connect in the AddOn, with nothing to retry. The NinjaTrader 8 card shows one line with how many accounts are connected ("NinjaTrader connected · 3 accounts") and one line with your activation, with no list of accounts and no "next attempt". Import the new AddOn (version 2.0.1) in NinjaTrader: the previous AddOn asks you to update.
- Changed: Changed: Hokma operates alone. The proposal of an agent of a desk (exec_propose, the road of futures and CFDs) now goes straight to the broker with its stop and its target, with no approval and no button, whatever the level of the desk used to say: level 1 no longer means "never sends" and level 3 no longer needs a rule of yours to send. Only the hard limits stop it (the orders switch of the broker, the capital of the desk, the stop, the loss of the day, the size) and a refused order says why. The one exception is a desk you put in level 2 ("Ask for my approval on every order") on purpose, which keeps asking. The desk chief now has exec_propose, exec_status and contract_get for the futures of its desk (task 3783)
- Changed: Changed: the CLAUDE.md of the desks you already had says now that the orders of its agents go straight to the broker and are refused only by a hard limit. At the start of the app the two old paragraphs are replaced only where they are intact; what you wrote there stays (task 3783)
- Changed: Changed: the agents of a desk place entries and manage open positions straight to the broker with Hokma's order tools (order_place, order_replace, order_cancel), with no approval from you; only the hard limits stop an order (the orders switch of the broker, the desk capital, the stop, the loss of the day, the size) and a refused order says why. The kit (HOKMA.md, the main agent, the desk chief, Signals, CLAUDE.md and the desk file) no longer says that no agent fires an entry or that entries come only from bots or from proposals you approve, and the main agent now sends an order you ask for in the chat on any connected account, even one that belongs to no desk.
- Changed: Changed: the desks that waited for your approval now operate alone; your rules are kept. At the start of the app, a sentence of the mandate that says the desk sends no orders or only analyzes is replaced by one that says it operates alone (in the base and in the CLAUDE.md of the desk), and the rest of the mandate stays. A desk in level 2 ("Ask for my approval") goes to level 1 once, in a migration, and its rules stay; you can choose level 2 again afterwards (task 3785)
- Changed: Learn is a guide with a menu: seven sections on the left (Getting started, Your work, Trading and desks, Connect, Tools, Security and backup, Help), the topic you open on the right, and the search on top. On a narrow window the menu takes the whole width and a topic opens with a Back button. Two new topics, Connect NinjaTrader and Connect Interactive Brokers, explain each connection step by step (task 3791).
- Fixed: Orders from the chat on Interactive Brokers (preview, place, replace, cancel) now work: the chat process hands them to the Hokma server, which owns the Gateway connection, instead of answering "Interactive Brokers is not connected".
- Fixed: The price, last close and bars that the chat tools read for an Interactive Brokers asset now come from the Hokma server, the same data the screen shows, instead of failing with "the market connection has no bars for this interval". With the server stopped the tools say so.
- Fixed: A live strategy order on NinjaTrader is no longer rejected when Hokma has no fresh quote of its own. The entry carries its stop and its target as a distance (the strategy's own, in price points), so NinjaTrader places the protective OCO from the real fill with its own feed; Hokma reads no live quote to check which side the stop is on. Before, a market entry whose quote came stale or unavailable was refused with "stop_unpriced" and the signal was lost. The NinjaTrader AddOn must be updated to place the exits from the distance; until then it keeps using the price Hokma sends and the rejection is gone all the same.
- Fixed: In a money desk, "Add account" in the top bar opened its dialog inside the bar, which clips what it holds, so the form showed squashed and unreadable. The dialog now opens over the whole screen and shows complete, and the bar keeps wrapping to the width.
- Fixed: Hokma no longer answers the previous message: before writing each message to the Claude Code engine, whatever a previous turn left unread is drained (a second result, a turn the engine opened by itself, a plugin notice), and a stop the engine already handled no longer marks the following answers as stopped.
- Fixed: A run with a cap on the risk of one trade no longer sends an entry that has no stop_loss: the run keeps going and its last event says entry_without_stop (bug 1359).
- Fixed: A strategy now runs with the symbol and the contracts the owner chose when turning it on, from the screen, the chat and the boss of a desk, and no longer with NQ and one contract by default. Without them it takes the default symbol and contracts of its version, and a version without a symbol is refused. A trade whose stop loses more than half of the smallest daily loss of the account or the desk, or more than the max_risk_usd of the desk, is refused when turning on (risk_over_cap), and an entry over that cap is not sent while the strategy keeps running (entry_over_cap). The chat tool live_strategy_start takes contracts and answers the symbol, the contracts and the risk of one trade, and a new read only route gives that risk before turning on.
- Fixed: A version that fixes its size in the code now also needs the sizer fixed_contracts to be turned on, a run that already exists is stopped (or sent to error after a restart) with the event fixed_size_version when its version fixes another size, and the mark of fixed size reads the same names as the check of the save, unpacks tuples and, when the value of a size name cannot be read, marks the version as fixed (bug 1359).
- Fixed: When the broker gives no equity, a daily loss rule by percentage or by steps no longer blocks the run: its last event says cap_unmeasured with the rule (bug 1359).
- Fixed: The way back of the Telegram questions topic migration now removes its two columns, so the migrations go back and forward again without a duplicate column error (bug 1360).
- Fixed: Closing NinjaTrader 8 no longer shows the big Hokma AddOn error about a missing market data handler: on application exit the AddOn drops its references without unsubscribing market data, account and connection events, and otherwise it unsubscribes once per handler on the NinjaTrader thread.
- Fixed: The backtest no longer imports the live trading-days module: the day rules moved under the guards package, and a missing desk limits table no longer breaks the search.
- Fixed: Backtest and optimizer of futures now run like NinjaTrader 8: a reversal keeps the stop and the target of the new position, inside a bar the price walks first to the extreme nearest to the open, a target (a limit order) fills only when the price crosses it, the stop and the target are measured from the fill, and the slippage is a field you set (zero is allowed).
- Fixed: The Backtest and the Optimizer now work with the NinjaTrader 8 data of the owner. "NQ (cont.)" on the source NinjaTrader 8 is joined like NinjaTrader 8 does it: the contracts are stitched on the rollover dates that the AddOn sent (the Monday of the expiry week when none came) and the older bars are back adjusted by the price difference of each roll, with no hole and no duplicate. Before, every contract that had already expired was refused as "stale" and the run failed. A date outside the data is brought inside them and the log says so (the panel shows the dates that the source holds), a very short range runs, and a run that fails shows its cause in words instead of going on to evaluate an older run. The results on screen are the ones of the run just made: an optimization of other dates or another source no longer travels with a run, and a run whose account went to zero shows its results and is not sent to an evaluation that cannot audit it (it was the "input error").
- Fixed: On Windows the optimizer grid runs in one process instead of failing with "cannot find context for 'fork'".
- Fixed: The Backtest screen no longer loses a grid that is running: when it is opened, reloaded or comes back from another screen it asks the engine, shows "Optimizando k de n" with its progress and its log, keeps the Cancel button (which stops that grid, not another one of the same strategy), and shows the optimization when it ends. The progress of each grid is kept by its own run id. The grid also runs in several processes on Windows now (they start with spawn: each one loads the bars and the strategy once and receives only the point), `HOKMA_GRID_WORKERS` still decides how many, and if the processes cannot start the grid goes on in one process and the log says so. Cancel stops the processes. A parameter of cost or slippage (stop_slip_pts, rt_cost_usd) is no longer offered as an axis to optimize, a new strategy that declares one is refused by the dry run, and the log names any axis of a grid that did not change the result in any combination. The log of the optimizer hides "Bearer ..." tokens.
- Fixed: Previewing and placing an order from the agents on an Interactive Brokers account now works with the same order they already write, and a refused order says which field or rule failed. A share or ETF with no market data subscription now answers with the free delayed price marked as delayed, or says plainly that the account has no subscription.
- Fixed: The notice of a new strategy waits for the reviewer (Ben) before it offers Approve, shows the real reason when an answer is refused, and counts the checks the pandas flow passed.
- Fixed: Fixed: The dashboard shipped in 1.3.4 and 1.4.0 is rebuilt, so the new Backtest screen and the strategy notice now appear.
- Fixed: Fixed: A run or an optimization of a continuous future that ends today no longer fails with data_gap on the days after the last bar the provider has; a real hole before that bar still fails with its date.
- Fixed: Fixed: A backtest measures the stop and the target of an entry from the price where it fills, even when the strategy fixed them as prices on the bar of its signal, so a gap no longer widens the stop; a stop touched inside the entry bar fills at its own price; the slippage of a run is the ticks against of each fill; the total return and the Sharpe start from the opening equity, with the result of the first day in them; and a continuous future whose front contract has every bar of the window runs on that contract instead of on the provider series with its roll jumps; a target fills exactly at its price the moment the market touches it, never better and never a tick later, and a gap through it fills at the target too.
- Fixed: Claude shows "Connected" only when it really answers: Hokma now proves the session with one minimal turn when you press Check again, Test or finish a sign-in, and a message that fails because the session expired marks it as expired at once, with a Sign in again button in the chat. The Claude card in Settings > Engines has a Sign in again button in every state (it closes Hokma's own Claude session and opens a new sign-in, never your personal Claude), Disconnect now really closes that session and Connect opens the sign-in again.
- Fixed: A Schwab-style card with a signed-in session shows Connected instead of Not connected while the stream has not opened; error and reconnecting still show as they are.
- Fixed: Small screens (bug 1284): the screens with a scroll (scheduled tasks, Learn, Home, settings) now scroll instead of cutting their content; the search and the list of chats stay visible at low heights (the menu no longer hides them) and, in a narrow window, the search button opens the whole menu over the screen; the Terminal never takes more than a quarter of the height; the Settings menu and Strategies scroll.
- Fixed: Fixed: Hokma no longer presents itself as a demo or a simulation. It operates real capital with controls: a desk's agents analyze, propose, monitor and manage open positions (protective stop, reduce, close, cancel) within the desk rules, and a new entry comes only from the desk's bots or from an entry you approve, or one that a rule you wrote covers in advance; an agent that places an entry on its own now waits for your approval. Creating a desk or asking it to operate offers first the accounts of your connected brokers and then, as an option, a test account on real prices ("test account" replaces every mention of demo, simulation, practice and paper in the app, the kit and the agents). Alpaca now uses the real endpoint with a live key (starts with AK) and the test one with a test key (starts with PK). The desk no longer carries a `mode` field: the update drops it from the database without touching any other data. The old tool name desk_add_demo_account and the old `demo` field of the add-account route still work for one version and are retired in 1.6. Bug 1288: a closing order is now only one that reduces a position the broker reports (same symbol or contract, opposite side, quantity within what is held); the name of an instruction or a CLOSING effect is never believed, and when the positions cannot be read the order waits for you. An agent moves a stop, reduces, closes or cancels without a new approval only inside the saved plan of its entry (its stop) and the desk rules; otherwise it waits for you.
- Fixed: NinjaTrader sends one Telegram notice when it drops out of Hokma without saying goodbye, after 30 seconds, and none when you press Disconnect, when NinjaTrader closes, when it returns or when its data is late while it stays connected. Old notices about the data of the broker that were never sent are deleted when you update, and a new one that does not go out in 10 minutes is dropped instead of retried. The NinjaTrader 8 card in Connections is ordered from top to bottom: status, sign in with its button, NinjaTrader computers, AddOn and network.
- Fixed: NinjaTrader 8 shows in Hokma exactly the accounts of the Accounts tab of its Control Center (the AddOn used to count 182 when you have 3), each with its real NinjaTrader name (Sim101, the name of your funded account) instead of a masked one, and the chat now sees the balances of those accounts instead of null. Import the new AddOn (version 2.0.2) in NinjaTrader: the previous AddOn asks you to update.
- Fixed: Fixed: Connections accepts the new IBKR paper account numbers (up to three letters of prefix, like DUA, and five to nine digits), so the IBKR account saves instead of failing with "Check the IBKR username and the account number"; the log scrubber masks the same shape.
- Fixed: Fixed: Interactive Brokers shows up in the chat of Hokma. The broker row and the account of IBKR are made as soon as IB Gateway connects (not only when you press Add), and the chat now reads its cash, equity, positions, day P&L and orders from the running app, so the agents no longer say IBKR is not connected or offer to build a connector.
- Fixed: The analysis of a company no longer stops at the analysts: years, dates and window lengths (SMA 20, RSI 14, 52 weeks) are not checked as figures, a figure in free text that is not in the evidence is marked [unverified] instead of rejecting the report, and a rejected report gets one retry with the list of problems. The fundamentals analyst reports what the provider does serve and says what is missing, any analyst can sit on any desk, and options only join an analysis when the mandate turns them on or the owner asks for them.
- Fixed: The orders of a real broker are on when the broker is connected, the brokers already connected with them off are turned on once, the switch "Agents can trade in this account" is also on the account card in Connections, and the chat can turn the orders off (never on) with orders_disable (bug 1315).
- Fixed: The debate of the analysis of a company no longer loses a debater on a figure the analyst reports verified: the figures of the reports (not those a report marked [unverified] or listed as a gap) count as evidence of the debate and of the judge, years, dates and window lengths are not checked, a point may cite a report (reports.<analyst>), a figure with no source gets one retry with the list and, if it comes back, stays in the text marked [unverified] instead of ending the debate. The judge rules with one side and never approves it, and with no side it says in plain words what is missing and why.
- Fixed: The analysis of a company reaches the proposal when the data allow it: Ezra hands in his report with the gaps named instead of losing it, a ref to an analyst by its key reads as its report, the indicators come from the indicators module and stay in the evidence, the dates of the calendar do not count as figures without support, and Caleb neither brings down the report because of the word chosen nor runs unless options are asked for (bug 1340, task 3763)
- Fixed: The tools of the analysts work with Claude Code and with any engine that has no function calls: the desk describes to the model the tools its seat has and the exact format to ask for them, reads its answer as calls, runs each one and gives back the result; the session of the engine opens without tools or MCP servers of its own, so the model neither tries to use them nor is refused. Before, the analysts of the debate, the judge and the manager said "Tools: none" and only saw the candles (bug 1342, task 3778)
- Fixed: A broker you remove and connect again comes back with its orders on, IBKR Live included; before it stayed off and the agents were refused (bug 1321, task 3779)
- Fixed: Hokma no longer asks Interactive Brokers for futures contracts that already ended (the NQ of March, June and September in December) nor for NQ as a share; a one digit year such as H6 means the next one that is not over (bug 1326, task 3779)
- Fixed: An order of the chat for Interactive Brokers is checked again by the server against the rules of the desk right before it is sent: the account still belongs to the desk and to its strategy, the desk is active and the limits hold (bug 1330, task 3779)
- Fixed: Market reads of the chat for Interactive Brokers run apart from orders and cancellations, with a time limit and their own memory of ids, so a slow quote never delays an order (bug 1333, task 3779)
- Fixed: A desk with no capital holds the entries of its agents to the value of the account that the broker reports, and refuses the order with its reason when it has neither one (bug 1334, task 3779). The ceiling by the value of the account only measures shares, ETFs, crypto and the premium of a bought option: the notional of a future, a CFD or a sold option is left to the margin check of the broker
- Fixed: The skills manifest of the desk kit matches the skills on disk again (bug 1337, task 3779)
- Fixed: The check of the native parts at start finds Hokma in its own folder instead of failing with "No module named hokma" in the engine log, and a socket reset while Windows closes a connection no longer fills the log with tracebacks (task 3779)
- Fixed: Fixed: an order that the chat or an agent sent to SiomTrading Futures (NinjaTrader 8) always came back as "not connected", because the chat runs in another process than the AddOn socket. The server now takes the order from the chat through a signed spool, the same way it already did for Interactive Brokers, and repeats the orders switch of the broker before it reaches NinjaTrader (task 3783)
- Fixed: Fixed: when you ask for an order in the chat of a desk ("buy 1 MNQ on Sim101"), it goes out as your order on the accounts of that desk, with no approval and with only the hard limits. The seat that answers there now has the account order tools (account_order_place, account_order_replace, account_order_cancel, account_position_close, account_position_list); before, it answered that it had no tool to send orders (task 3785)
- Fixed: Fixed: a futures contract whose month the root does not list (for example MNQ 01-27: the indices list only March, June, September and December) is refused with its reason before it reaches NinjaTrader. A bare root such as MNQ is worked out as the front contract (on 14 December 2026, MNQ 03-27) or the contract the account already holds (task 3785)
- Fixed: Fixed: the stop and the target of an entry are always one pair. When one fills, or is cancelled, Hokma cancels the other one if it is still working, even if NinjaTrader did not link them as an OCO (normal orders, never an ATM). AddOn 2.1.1 also does it by itself inside NinjaTrader; reimport the AddOn folder to get it (task 3785)
- Fixed: The optimizer grid starts its processes the way the platform allows (fork where it exists, spawn on Windows, `HOKMA_GRID_START` to force one) instead of assuming a fork that Windows does not have.
- Fixed: The NinjaTrader 8 data of a futures contract is now found whatever its folder is called in the store: `NQ_12-26`, `NQ 12-26`, `NQ Dec26` or `NQ Sept26` (English and Spanish month names), and the NinjaTrader month code (`NQZ26`, `NQ Z26`, `NQZ6`), without regard to case. Before, only `NQ_12-26` was read and a backtest with the other folders said the store had no bars. The continuous future joins folders of mixed forms too. Read only, nothing in the store is renamed.
- Removed: The Backtest entry of the side menu (it is now the Optimizer tab of Strategies), the Approve and Reject notice of the chat with its Approved and Rejected labels, the table of strategies with its sheet of rules and code, and the approve and reject routes of the server.
- Removed: Pairing the NinjaTrader 8 AddOn with a code and a fingerprint is gone, and the AddOn no longer looks for Hokma by itself: update the AddOn (version 2.0.0) and connect it again with a token from Hokma.
- Removed: The NinjaTrader data block from the NinjaTrader 8 card.
- Removed: The Interactive Brokers Client Portal web API connector is gone; Interactive Brokers now connects only through IB Gateway.

## 1.6.0

- New: Connections has a SiomTrading Futures card (via NinjaTrader 8): download the Hokma AddOn, sign in with your SiomTrading portal account, press Pair to get an 8 character code (valid 5 minutes, one attempt) and type it in the AddOn window after confirming the fingerprint. The card shows the activation (until which day), the pairing, the AddOn version, the accounts seen and the age of the last data, and tells you when the AddOn must be updated.
- New: NinjaTrader 8 accounts appear in Hokma through the Hokma AddOn: after you pair the AddOn once with the 8 character code from the SiomTrading Futures card, your NinjaTrader accounts, balances, positions and orders arrive as they change, the chat can place, change and cancel orders on any of them, and a daily loss rule in restriction mode works on NinjaTrader with the net liquidation the broker reports. Hokma asks the SiomTrading portal for your membership at most once a day, and with the AddOn disconnected the accounts show no data from the broker and openings are blocked.
- Changed: The files, folders and classes of the NinjaTrader 8 AddOn all carry the HK prefix (folder `HKHokma`, namespace `HKHokma`) so they do not clash with other AddOns and indicators in the same NinjaTrader. What you see in NinjaTrader (the New menu, the Hokma window, the messages) does not change, and neither does the protocol with Hokma. If you imported an earlier AddOn, delete the old `AddOns\Hokma` folder before importing this one.

## 1.3.3

- Changed: An agent can delete the files and folders it created itself in the same chat session; deleting anything else (what already existed, what another session created, patterns and folders that reach more than that) stays refused.

## 1.3.2

- Fixed: On Windows, `/dev/null`, `NUL`, `$null` and the other null devices are free destinations of a redirection, and a path written the Git Bash way (`/c/Users/...`, `/tmp/x`) is no longer refused as hokma_internal or as secrets: the comparator no longer fails closed on a path with no drive, and `/c/...` is read as the drive C:. The real stores of keys and the protected files stay blocked.

## 1.3.1

- Fixed: The lock refused by doubt and now keeps three rules: `secrets` is only the real stores of keys, `real_money` is only calling a broker outside the order tools of Hokma, `delete` does not change; `outside_workdir` and `hokma_internal` left the hook.

## 1.3.0

- New: A strategy is now text in pandas: PARAMS (default, min, max, step, type) and generate_signals(df, params). The signal is made at the close of the bar and the order goes at the open of the next one; the stop is a price fixed on the bar of the signal and it stays where the strategy put it (target and limit_price are optional). Hokma gives the table the columns session_id (the Globex session that starts at 18:00 New York) and is_rth (9:30 to 16:00 New York); each strategy chooses where it anchors what is daily. The timeframe is chosen in each run.
- New: strategy_dry_run and strategy_create. The Creator gives the spec and the code as text, never a path. The dry run checks that the code has the format, loads, runs (default parameters and every parameter at its min and at its max), decides, is deterministic and does not look at the future (30 to 50 random cuts plus every change of session and of regular hours); each problem says its rule, its line or field and the exact change. strategy_create does all the paperwork itself: the card of the bank and its number STR-NNN, the folder with spec.md, checklist.md, plan.md, tasks.md and versions, the requirement, the link with its spec, the tasks and the journal entry. A strategy of the happy path takes two calls.
- New: What a creation costs is measured and shown at the end of each one: seconds, calls to tools, dry runs and tokens, against the baseline of 1.2.8 (Sam: 15 min 03 s, 75 calls, 254,880 tokens). It is kept in creation_metrics and creation_report reads it again.
- Changed: One Creator replaces Ian and Sam and his three helpers, which are retired (their files stay on disk, the base turns them off). Ben (44 lines) judges the logic against the spec and does not repeat the checks. Joel, Diego, Vera, Axel and their helpers are not touched. Any chat or desk that receives a request to create a strategy hands it to the Creator.
- Changed: A strategy that passes the checks is available at once to the backtest and the optimizer, which walks its PARAMS when no space is given. It only reaches paper or real money after Ben approves its logic, and real money after the owner approves too; the code and the base (migration 0041) refuse any other way.
- Changed: The backtest keeps an absolute stop or target at the price the strategy fixed, even when the next bar opens with a gap. Strategies in the old format load and run as before.

## 1.2.10

- Fixed: A backtest or an optimization of an exact future (`FUT:NQ:2026-12`) asks the market source for that contract (`/NQZ26`) and no longer answers unknown_symbol. A continuous root (`CONT:NQ`) rolls the contracts the provider gives; when the provider has no expired contracts and only the front one is left, the run uses the continuous series of the provider (`NQ=F`) as one single stretch and says so in its warnings ("serie continua del proveedor, sin ajuste de roll"). It never fails silently: a no_data error names the symbol asked, the symbol sent to the source, the bar, the source and the contracts tried.
- Fixed: An ETF (`ETF:QQQ`) with the fee table schwab no longer fails every trial with "no rule for 'etf'": schwab.json carries the etf rule, and in any table an ETF without a rule of its own pays the equity rule of the same table.
- Fixed: When trials of an optimization fail, the reason is kept and reported (`failed_reason` in the warnings). If every trial fails, backtest_optimize answers with an error that carries the exact cause instead of "done" with an empty result.

## 1.2.9

- Changed: The agents are free with the base, as in ARIA. A task or a bug can be moved to any state, given to another agent and closed by any agent: the base no longer keeps a table of allowed moves, the open parents, the review path, the reviewer different from the implementer, the counters that only fall when a task closes, a bug verified by someone else, or the fixing task of a bug. A claim works from any state and the task becomes the claimer's; it only fails when someone is working on it right now. A task can be born in any state, a bug goes from open to fixed with no task, and a strategy of the bank moves between idea, draft and not_working with no reason asked (a closed one is reopened). Nobody checks who creates, assigns or closes. New tools: task_update (any state, any agent, reword) and project_update.
- Changed: What stays locked is real money and integrity: a task that needs the approval of the owner (real money) is closed only with it and no agent takes that approval or the real-money lock off; the append-only tables; orders, accounts, keys and the guard; the order of the creator (no code without spec.md, nobody gives the verdict on his own code).
- Fixed: The lock of real money no longer refuses the whole package hokma. A strategy can run its tests, rule_check and a backtest, and import hokma.factory, hokma.backtest or hokma.quant, with the interpreter of the runtime too. The modules that touch real money, keys, the guard or the server (broker, schwab, connections, exec, db, desks, kit, core...), pip in the runtime and the database keep being refused, with a text of their own that names the module.

## 1.2.8

- Fixed: the agent that makes each call to Hokma can no longer be forged. In 1.2.7 the identity travelled inside the arguments of the call; if that stamp was ever lost the server would have believed what the model wrote. Now the hook leaves a file per call that only it can write and the server finds it with the id that Claude Code gives to the call; a call without that file acts as the agent of the session, never as the name in the arguments.
- Fixed: only an active agent of the kit can act under its own name (not one created in the chat, not one that is off).
- Changed: the services of the strategy creator and the seats of the desks take their instructions from the kit of the app; the file of the working folder only tells that the agent is on and its model.

## 1.2.7

- Fixed: Ian, Sam and Ben launched from the main chat now act under their own name in every Hokma tool. Before, all of them shared the identity of the chat, so Sam could not claim his task ("only the assigned agent can claim it") and the author and the reviewer of a version were the same name. A hook stamps which agent makes each call to Hokma (tasks, journal, strategy creator, guards) and the model cannot write or change that stamp.
- Fixed: The journal no longer fails with "FOREIGN KEY constraint failed" when the main chat writes in it: the entry is saved with no agent and the name of the caller stays in its references.

## 1.2.6

- Changed: The temporality is chosen in each run and any interval works (2m, 7m, 45m, 4h, 1d, 1w): the strategy has none and the line only decides the session. A length the provider does not serve is built from the finest base that divides it, like the charts. If the data does not reach, the run says "not enough data in {temporality}" with the base, the provider and the bars; it never refuses to build it. The tools list no fixed set of bars.
- Changed: One agent per seat of a desk, in agents/ with the others (21 files). A desk no longer copies them: its model, its switch, its conversations, tasks, routines and budget are its own rows. The desks of 1.2.5 move to the shared agents at the next start, and an agent file the owner changed is left as it was.
- New: Sam has his three sub-agents (sam-dev-python, sam-dev-frontend, sam-mcp-builder), like Joel. Sam, Ian and the skills use the folder service/strategies/STR-{NNN}-{slug}/, and the skills Sam cites are the ones the kit carries.
- Fixed: strategy_brief_write no longer fails with a slug error on a card whose title is long or starts with a number: the rule slug is derived from the card. The error names the slug it refused.
- Fixed: bank_get shows why an approved version does not load, and the optimization says when it could not write its summary.
- Changed: Ian, Sam, Ben and Anna (the back office clerk) live in the agents folder of the kit and in the folder Hokma\agents of the owner, like every other agent: one source, no copy to keep in step. The special copy from the service folder is gone.
- Fixed: An update leaves the copy of Ian, Sam, Ben and Anna in agents with the text of the kit (Read, Write, Edit and Agent included) even when the owner has an older version. The model the owner chose in the panel stays. The old service agents folder of the owner is no longer read; Hokma does not touch what is in it.

## 1.2.5

- New: Asking for a strategy from any chat (the main chat or the chat of a desk, with any agent) hands the request to Ian first, whether it comes with a video, a PDF, a link or only an idea. Any agent of a desk that has no way to launch an agent creates a task assigned to Ian; the main chat launches him. Ian writes the requirement and then launches Sam and Ben.
- New: An idea with no source is enough: bank_create takes the idea in text, saves it as a source of the owner and makes the card (an idea with nothing specified) and its folder STR-{NNN}-{slug}.
- Changed: The spec.md of a strategy lives in service/strategies/STR-{NNN}-{slug}/spec.md in the tool text, the messages, the skill of the requirement and the decisions, plans and retrospectives of Ian. Ian writes it himself and launches Sam and Ben with the Agent tool, one road only.
- New: The skills that Ian and Sam cite now exist: spec-four-phases, spec-method, spec-templates, idea-gate, plan-writing, done-check and doc-writing for Ian, and backend-quality and tdd-coach for Sam.
- Fixed: The registered copy of Ian, Sam and Ben (the one Claude Code loads, in the main chat and in every desk) always carries Read, Write, Edit and Agent next to their bank tools. An older copy that kept only the bank tools is renewed from the kit at the next start, and a source file that was edited or narrowed is repaired when the copy is registered. The model the owner chose stays.

## 1.2.4

- New: The backtest of the engine fills limit entries: a long fills when the low reaches the limit, a short when the high does, at the limit price (at the open when the bar gaps through it, with no tick against). The order lives one bar and cancels itself when it does not fill.
- New: A reduce-only order smaller than the position is a partial exit: it closes that quantity with its costs and the rest keeps its stop and target.
- New: A reduce-only stop order on the protective side moves the live stop (breakeven) from the next bar. A move against the position is refused with loosen_stop.
- Known: stop limit and trailing orders still answer order_type_unsupported, and two entries of one bar with different stops or targets answer multiple_targets_unsupported.

## 1.2.3

- Changed: Ian, Sam and Ben work like Diego, Joel and Vera and have the normal tools of the engine (Read, Write, Edit, Glob, Grep, Bash, Agent) plus their task, project, journal and decision tools. Only the hard locks stay: nothing reaches real money or a broker, the integrity and hard-block hooks, the author of a version never gives its verdict, and the owner approves for real money.
- New: Each strategy has a code STR-{NNN} (the bank id with three digits) and a folder service/strategies/STR-{NNN}-{slug}/ that is born with its card. Ian writes spec.md, checklist.md, plan.md and tasks.md there; Sam writes versions/v{N}/strategy.py and test_strategy.py; the optimizer leaves results/OPT-{n}-{date}.md. A saved version is never written over: a change is the next version, with its own row in the Versions table of the spec.
- New: Without the spec.md of the folder no code is written or saved. strategy_code_save takes bank_id and version and registers the strategy as u_str{NNN}_v{N}.
- Changed: Sam writes against the full contract of the engine (hokma.factory.strategy and orders: market, limit and stop orders, sl and tp, partial close) and not against the trimmed API. The static check allows those modules, math and numpy, and still refuses a broker, exec, the network and files. The checks of this kind of strategy run in their own process.
- New: bank_get, bank_list and strategy_code_get return the code, the folder, the spec, the files, the versions with sha256 and verdicts and the draft, also when there is no code yet, so nothing needs the locked database. strategy_code_get no longer answers no_data for a strategy with a spec and no code.
- New: backtest_run, backtest_optimize and backtest_walkforward accept code STR-{NNN}. At start the registry loads every approved version from its saved file and checks its sha256; a file that changed is not loaded and the reason is shown.
- Known: the backtest of the engine fills market orders and closes a position whole. A limit entry, a partial exit or a move of the stop to breakeven are programmed and checked, and the backtest answers order_type_unsupported or partial_close_unsupported until the engine learns them.

## 1.2.2

- Changed: Ian, Sam and Ben can read files with Read, Grep and Glob (Ian), work on their tasks (show, list, claim, heartbeat, complete, block, comment; Sam asks for review, Ben approves or asks for changes), write to the journal, read the policy and, Ben, report and list bugs. They still cannot place orders, use a desk, edit limits or run commands.
- Changed: Any agent or chat can start and carry the strategy creator flow. The order stays: no code without a saved requirement, no version without an approved verdict, the author of the code never gives its verdict, the folder only holds strategy.py and test_strategy.py, and the owner approves for real money.
- New: The main agent and the desk chief hold the creator tools and launch Ian on their own when the request is about creating, building or optimizing a strategy; Ian launches Sam and Ben.
- Fixed: The request that Optimize copies carries only the bank id and the version, no strategy title.
- Fixed: The source check finds again an order to the assistant ("send an order") and skips it only in a sentence with a conditional mark (if, when, within 3 bars).

## 1.2.1

- New: A new Strategies screen in the left menu shows the bank: name, origin, state, version and source with a search, and each strategy opens with its rules and their citation, its versions, the code of the version (read only) and the buttons Optimize and Approve.
- Fixed: Ian, Sam and Ben (the strategy creator) are registered as agents of the fund on a new installation and on an update, start on, and work for every desk, so the main agent can launch them and the strategy can be created.
- Fixed: The text of a rule of a strategy that describes an order ("cancel the limit order if it is not filled in 3 bars") no longer raises the trade instruction warning of the source check: only an order aimed at the assistant, to do now or with a size, does.
- Fixed: The working folder of the fund and its scratch folder are no longer refused as "stored keys": a folder that the system cannot number no longer looks like Hokma's data folder, and the real credentials stay protected.

## 1.2.0

- New: Backtest and strategy factory tools for agents: backtest_run, backtest_status, backtest_result (with an HTML report whose text is escaped), backtest_optimize, backtest_walkforward, backtest_montecarlo and backtest_evidence, plus factory_list, factory_describe, factory_draft, factory_propose and data_papers. They take ids and values only, check every size against the quant limits, answer with classified errors (including forbidden_fill, bar_not_allowed_for_line, missing_tests, attempt_budget_spent and evaluator_changed) and send no order: a backtest has no road to a broker. The strategy researcher passes through his guard, so a run needs a spec whose tests pass, three failed attempts close a strategy until its root cause is written, and nothing is declared done without a fresh run id. The deflated Sharpe ratio counts every try of the ledger, failed ones included, once.
- New: The ideal result of the optimizer is computed from the broadest plateau of the surface, and the notices of a run and of an optimization are written in plain words.
- New: The verdict of the optimizer is available to agents and to the Backtest screen: five tools (optimizer_verdict, optimizer_verdict_get, audit_thresholds_get, library_list, library_request) and the routes that serve the screen, with the owner confirmation on everything that writes and a queue with progress for the evaluation.
- New: The strategy creator turns a source into a strategy of the bank: the researcher writes a sheet with five components, each rule with the passage it comes from, and what the source does not say is marked as not specified or as proposed. A rule that no piece of the factory does is marked as needing a new rule and is never approximated. The bank keeps every strategy with its versions, its source and its state (idea, draft or not working, with the reason), and five new tools read sources and manage the bank.
- New: The strategy creator can read an idea, a question, a PDF or a document of the Library, a link and a video into passages that can be cited, with a check for orders hidden in the text, and a strategy spec can carry entry filters and controls: a session window, a maximum of entries a day, an ADX or volatility regime and a time to be flat. Specs saved before keep their hash.
- New: Code the strategy coder writes for a rule the factory does not have runs only in an isolated process of its own: it has no network, no files, no second process and no road to a broker or to the database, and every rule version is stored with the hash of its code.
- New: A strategy that the owner asks Hokma to build is now written as Python code: a requirement, tests first, a code reviewer and the owner's approval, and the optimizer runs it from the bank like any other strategy.
- Fixed: The strategy creator checks its roles in the server and not only in the hook (only the researcher writes a requirement, only the coder saves code, only the reviewer gives a verdict, and never the one that saved it), its hook refuses a call to the bank that does not say who makes it, a strategy folder with anything besides strategy.py and test_strategy.py is not checked or saved, the coder and the reviewer have no Bash, and a generated strategy is in the registry of real money only after the owner approved its code. Ian can run a backtest and an optimization on a strategy of the bank by bank_id, and reads the verdict of the optimizer, the limits of the audit and the library with his own tools.

## 1.1.1

- Fixed: The "+ Add" menu of the desk bar is now drawn above everything and can be clicked: the bar clipped it, so no panel could be added. It opens under its button at any window size, closes with Escape or when the focus leaves it, and adding Company works again.
- Fixed: The Project section of the side panel now takes only its own room and scrolls inside it, so with several projects its list, tree and drop zone no longer cover Agents in this session, In the background and Results. On a short window the desk terminal keeps its list of assets clear of the quote: the list is taller and the account line of the desk bar takes less height.

## 1.1.0

- New: The chat engine tells which agent did each step: subagents and their steps travel as their own events, and the saved answer keeps them, so the right panel can show them.
- New: Alpaca now has the P&L of the day read from the broker too: every 5 seconds Hokma asks Alpaca for the account (equity against the equity of the previous close) and the positions (day and open P&L of each), two calls a read, inside a budget of calls of its own that leaves the rest of the quota of the account to the orders, and it rests after a 429. Alpaca has no stream that Hokma follows, so the only trigger is the clock of 5 seconds. A loss rule in restriction is accepted on an Alpaca account (IBKR still refuses it). The column of the day P&L now names the broker that gave the number, and Connections > Alpaca Trading can save an anonymous sample of the account (a paper account works) with the number and id of the account as XXXX.
- New: Hokma reads the profit and loss of the day from the broker itself instead of working it out: Schwab every 5 seconds with one call for all the accounts, plus one more read when the account stream reports something (at most one per second), and the simulated broker from its own equity. The account shows the day P&L with the hour of the last read, and says "no data from the broker" after 3 failed reads; an account of a broker with no reader refuses a loss rule in restriction.
- New: The reads of the broker's profit and loss now give way to the orders: they have their own cap per minute, leave a reserve of the Schwab door for the orders, and a 429 answered to a read pauses only the reads, never a close. The day P&L column names the broker that gave the number, an extra read never counts toward "no data", and a cash account with positions and no held value shows no equity instead of a made up one.
- New: The reader of the broker tells the owner once when its reads keep giving way to the orders for more than 60 seconds after the pause of a 429 ended, because the data is going stale and nothing else said so.
- New: When a rule you set to notice reaches its cap with no order in the way, Hokma now asks you what to do, in the chat and in Telegram: the notice says the account, the rule, the broker's number, the cap and the time of the reading, and gives three buttons: Keep trading today (it does not warn again that session unless a higher cap is reached), Block entries today (the session blocks entries only, closes are never blocked) and Close positions (it shows the list first and closes only after you confirm; shares and ETFs held long stay unless a rule of yours says to close everything). If you do not answer before the wait of the rule ends, nothing is closed or blocked and the notice only stays recorded. The right panel strip turns amber while a notice waits (migration 33).
- New: The desk can analyze a share with the whole team from the app's door or from the chat: the steps of the cycle (plan, analysts, filter, debate, judge, trader, committee, manager) are pushed live, the report of each agent is saved with its cause when one did not deliver, and the chief can start, read and list analyses. A desk that is not for stock options says why it has no analysis. The analysis asked from the chat never runs in the tool server: the app runs it and pushes its steps, at most two analyses per desk and four in all (a busy answer says so), a desk over its weekly budget starts none, and a run left open by a process that died is closed at the start. The chat tool that runs a cycle (`desk_cycle_run`) is the same door: it only queues the run, with the same limits and budget check, and `desk_cycle_status` reads its state.
- New: The Analysis panel of a stock options desk lets you pick an asset, press Analyze and watch the eight steps advance live, then read the chief's note, the reasons, the trader's proposal and what each agent did, ask about the report in the chat, and take or skip the trade; analyses the chief starts from the chat open the panel by themselves.
- New: A desk screen has a new Calendar panel, one more in "+ Add". It shows the week from Monday to Friday with, for each day, who reports, whether before the open or after the close, the estimated EPS and, once published, the real EPS and the surprise in green or red. You move to the previous or next week, and filter by all companies, only your list, or only companies with liquid options (it reads the options of the biggest ones first and says how many it could not read). Market holidays are marked when your broker connection can tell them, and the panel says so when it cannot. A click on a ticker opens the Company panel with that asset. Without your company data connected, the panel asks you to connect it in Connections. The calendar is read when you open the panel or change the week, never on a timer. The chief puts the panel on the screen when you ask for the earnings calendar in the chat.
- New: The option detail of a strategy now has its data: a table of profit and loss by date and price (Black-Scholes before expiration, the payoff of the library at expiration), the curves at expiration and at half of the time left, one or two exact breakevens, net premium, maximum profit and loss, probability of profit, and the events that fall before expiration (next earnings report and ex-dividend date, or "No data" with its source). The panel asks again when you release a slider or the live price moves more than 0.1 percent, never on a timer.
- New: The Option detail panel of a desk: one option strategy on the real chain with its table of profit and loss by date and price (the row of the current price marked, green above zero and red below), the chart at expiration and at half of the term, one or two breakevens (the ones at half of the term say they are approximate), the next earnings report and ex-dividend date against the expiration, and two sliders for the price range and the volatility that ask again only when you release them or when the live price moves more than 0.1 percent. Save keeps the strategy under its own name inside the desk, and Propose sends it through the door of execution with the account of its strategy and your rules: it never sends by itself, and selling premium stays closed with its reason. "Open detail" and "Propose" of the Strategies panel now work, and a desk or a strategy without an account opens Add account or asks which account of the desk. The chief can open it by chat (desk_option_detail) and propose by chat (desk_strategy_propose). Iron butterfly and protective put can now be proposed.
- New: A desk screen is now built from panels. Each desk saves the panels it shows and their order: you drag a tab to move it, or press Ctrl+Shift and the left or right arrow on it, and the order is kept for that desk only (Rules, Agents and Config can move but not leave). "+ Add" lists the panels that are missing, with what each one does, and the x takes one off. The chief adds or takes off panels when you ask in the chat, without asking you first, because a panel moves no money and no rule. The new Company panel shows, for an asset of the desk, its quote as it arrives from the stream, its ratios, the next report and near expirations, the last eight quarterly results and the latest news, each in its own table; a block the provider cannot fill says "No data from" that provider and never shows a zero.
- New: The Rules tab of a desk lists its rules: controls the code applies before every order (size, daily loss in USD, drop from the peak, pause between orders, macro events) and instructions the desk chief reads. You add them from a suggested list, by hand, or by asking the chief, who only proposes and waits for you to approve. A new desk starts with no rules, and desks that already existed keep running every control.
- New: The cycles that desks run on the server are listed with their desk, running now or finished in the last 24 hours, for the "In the background" section of the right panel.
- New: The desk can now suggest option strategies for a view (very bearish to very bullish) on the real chain: it picks real strikes that fit your budget, shows cost or credit, maximum profit and loss, breakevens and probability of profit, closes the strategies that sell premium with their reason, and the options seat gives one verdict per card in a single call.
- New: The Strategies panel of a desk: you pick the stock, what you expect of it, a target, a budget, an expiration and a priority, and it shows the option strategies that serve it on the real chain, each with its profit and loss chart, its cost or credit, its maximum loss and profit, its breakevens, its probability of profit and the verdict of the options analyst of the desk. Selling premium shows closed with its reason, and what does not fit your budget says so with its cost. The chief can open it by chat ("suggest bullish strategies on NVDA with 2000").
- New: When a rule in notice mode trips, the order waits for you as a card in the chat and a message in Telegram with Follow, No and Close. Follow asks every time if it is only this order or the rest of the day (a temporary permission that ends with the session and never changes the rule), the wait is the one of the rule (30 minutes by default) and an order nobody answers is not executed. Close does not close anything in one tap: it first shows which positions of which desks would be closed, and only after you confirm it closes them; by default it keeps long shares and ETFs and what other desks hold, unless the rule of the account you chose closes everything.
- New: Connections > Schwab has "Save an anonymous sample of the account": one read-only call saves what Schwab answers for the accounts, with every account number and id replaced by XXXX and the amounts intact, plus the last account activity message, in the downloads folder.
- New: The side panel is one column for the whole app that follows the chat in front, the general one or a desk's: Project, Agents in this session, In the background and Results, and it minimizes to a thin strip with a dot and two counters. The chat shows only the conversation and one live line ("Iris is working, see it in the panel"); the tools and steps of each agent live in the panel.
- Changed: The P&L reader of Alpaca uses the generic read budget of the kit (a 429 of a read pauses only the reads) instead of a counter of its own.
- Changed: An order now goes out by the account of its strategy: a desk with no accounts keeps its proposals as analysis only and sends nothing, a strategy with no account waits for the owner to say which one, every order records its desk, strategy and account, accounts are locked one at a time while an order goes out, and the emergency switch stops every desk that uses the account that tripped.
- Changed: A desk can now hold several broker accounts and an account can serve several desks; each desk keeps its account and a `principal` strategy tied to it, and the database change has a tested way back that refuses when an account is shared.
- Changed: The screens of the desks speak the accounts of a desk: the creation assistant has no account or capital step, "Add account" creates a demo account (name and starting capital) or adds one that already exists and ties the main strategy to the first one, each desk shows every account with its balance and the mark "Shared with N desks", a desk without accounts says "Analysis only", the Fund counts each account once and the Broker tab lists the desks of each account. The old one-account routes of a desk are gone.
- Changed: Creating a desk now creates its demo account in the Hokma broker in the same step, or assigns a free account you pick. The capital of the desk is the capital of that account, and the capital field and its default value are gone from the new desk and the new account forms.
- Changed: The result of a desk is now only what that desk generated: when two desks share an account, each one reads its own fills, its own open lots and its own risk context, while the account keeps its balance and its capital checked once. A desk with several accounts shows its result in each one.
- Changed: A new desk is created with an empty list of guards, so only the fixed guards run until you add a rule. A control saved by an agent or by chat now also turns its guard on in that list.
- Changed: A new desk is born with its agents and no account, and its capital is optional. When it needs one, the chief offers a demo account or an account the owner already has in a connected broker, and creates or adds it only after the owner says yes in the chat; the first account also ties the principal strategy, an account may serve several desks, and taking one out is refused while a strategy uses it or the desk has orders alive in it.
- Changed: An entry in futures, micros or CFD needs a stop (long or short), and so does a short sale of shares or a naked option; a long share needs none. An order with no stop where one is mandatory, with the stop on the wrong side of the entry, or whose STOP exit does not cover the quantity of its entry, is refused with a clear message in Spanish and English. Hokma does not invent a stop, reserve risk or value what an order risks: the protection of each operation is its stop at the broker.
- Changed: A loss or drawdown rule in notice mode tells the owner once, in the reading of the broker that reaches the cap (chat and Telegram), and closes nothing; a close is counted as done only when the broker itself no longer reports the position, retries are bounded and the last notice carries the quantity the broker still holds.
- Changed: The highest equity the broker reported in the session is kept in the database (migration 32, `account_live_session.peak_equity`), so a restart of Hokma in the middle of the session no longer starts the drawdown again from the next reading; it is cleared when the session rolls.
- Changed: A loss or drawdown rule of ONE desk is refused when it is created in an account that more than one desk uses, with the sentence that says to put the rule on the account (in the rules of the desk, in the proposals of the risk agent and in the rules of an account made for one desk); a desk rule that already exists there keeps blocking and the owner is told once to move it.
- Changed: The close of the live freeze no longer stops at the first contract that fails: it closes the rest, says exactly what closed and what did not, retries what is left open on each pass of the monitor (up to five, then tells the owner), never inverts a position, and a rule of a desk closes the desk in every account it uses. An account closed for the day stays evaluated. The emergency switch runs as a second line.
- Changed: The loss of the day and the drawdown of an account are what the broker reports (its equity at the start of the account's session minus its equity now); Hokma no longer values positions with prices of its own. The freeze acts right at the cap of the rule (no earlier lines): a monitor closes the day in the event of the reading that reaches it, stopping every desk of a shared account, while a rule of one desk stops only that desk and only where the account is that desk's alone. With no data from the broker the entries are blocked, and the day restarts with the session of the account (futures 17:00 Chicago, shares at the open), not at midnight UTC.
- Changed: A message of the account stream of the broker that has one wakes the pull of the fills at once (the sync stays as the backup). When the broker does not give the equity at the start of the session, the owner can declare it, and the notices of the freeze follow the language of the system.
- Changed: A protection block now shows as a card in the chat, where it can be seen and acted on, and the side panel only reflects it with a line; the minimized panel strip turns amber while a permission waits or a protection blocked something. The live output of a command sits folded inside View steps, a routine whose last run was archived says Archived, and the text before and after a tool call in an answer reads as separate paragraphs.
- Changed: Every rule of a desk is now a restriction (it blocks) or a notice (it only asks you), and Hokma asks you which one, what happens at a loss limit (block entries, close positions, or also sell shares and ETFs held long) and how long a notice waits; rules can be for the desk, for a whole account, or for one desk in one account, the list of assets no longer blocks by default, and you can open an account that a loss rule closed for the day with a confirmation and a record. A daily loss or a drawdown can also scale with the equity of the account, by a percentage or by steps, and a size or event rule that is only a notice never lets through what cannot be measured.
- Fixed: The answer of an agent started in the background now comes back to the chat: when it ends, the assistant writes a new message with its summary (marked as the agents summary) without the owner asking, several agents that end together give one message, the detail stays in the right panel, the owner can keep writing meanwhile, Stop ends every agent, and an agent that never ends is stopped after the wait set in HOKMA_AGENT_WAIT_SECONDS (one hour by default). When such an agent ends, the saved message that launched it is updated, so a reopened conversation no longer shows it working for ever.
- Fixed: A message you write while the lead still writes the summary of its background agents now shows at once in the chat, saved, with the state "Waiting for the lead, it goes as soon as the summary ends", instead of looking lost for up to a minute. The state ends when its turn starts, without a second copy. If Hokma closes while it waits, the message stays saved marked "Not sent" and the chat says "Your message was not sent: Hokma was closed. Send it again."
- Fixed: The expected value shown for an option structure is now the exact mean of its payoff at expiration under a lognormal price, not an average of the best and the worst case, which was wrong for spreads, condors and cash secured puts. It needs the spot, rate, volatility and time; without them it is not shown.
- Fixed: A rule the chief proposes now shows the control and the exact value saved, and a proposal that raises or removes a limit the desk already has needs a second confirmation from the owner. A new desk with assets keeps applying its list of symbols.
- Fixed: Proposing an options strategy by its legs now uses the quantity of each leg, so the order is the one the detail shows: legs by 3 make an order of 3 contracts with their loss, and legs in a ratio such as 1:2 are refused with a clear reason. The Propose button stays off while that same strategy already waits for you, so a second press cannot make a duplicate.
- Fixed: The name of the broker shown next to the day result of an account comes from the Connections catalog instead of a list of its own, so only Connections names providers.
- Fixed: Order messages that had no text (a cancel that could not be confirmed, a stale answer, a button of another step, a notice already closed) now answer 409 in the language of the owner instead of failing, and the notice when closing positions fails says why in words. A restart re-arms the timers of the pending notices even when one row is bad, and a double POST of the same option proposal waits once. The Analysis panel reads again after the connection comes back, the chat about a report no longer shows the line that names it when it reloads, and the Company panel opens again on a ticker pressed twice from the Calendar. The calendar does not ask a down broker for holidays again for 15 minutes, and a bad request to the Strategies tool adds no panel.
- Fixed: The token ledger of the Strategies panel no longer shows in the archived conversations and cannot be restored, renamed or deleted; it does not count as your first conversation, and a failure to record it is logged.

## 1.0.17

- New: Write "create my IPS" in the chat and Hokma interviews you block by block, calculates your net worth, investable capital, risk level and loss capacity with its own method, and saves your IPS as a versioned project; "update my IPS" changes one block and shows the numbers before and after. Funded accounts stay out of your net worth, and the limits of the fund are measured in the house's money.

## 1.0.16

- Fixed: When you confirm a sale, the warning also counts your orders that were already sent to the broker and are not filled yet, only for the part still waiting, and the ticket names the contract in words.

## 1.0.15

- Fixed: The top bar of a desk keeps the desk selector, tabs and figures on one row instead of stretching the selector across the whole width.

## 1.0.14

- New: Adding an agent to a desk opens a search box over your agents, with an "Add agent" button; an agent that is off is switched on and added in one step.
- New: A desk has a "Turn on my connections" button that switches on every provider you have connected without touching your own choices, and a new desk (in the app or created by Hokma in the chat) says when it only has the Yahoo fallback, with a link to Connections.
- Changed: Futures candles (NQ=F, ES=F, MNQ=F...) are asked from Schwab first and Yahoo answers when Schwab has no bars; the price list of a desk names the provider that served each price.
- Changed: Headlines for a desk come from Finnhub when it is connected with its key; Yahoo answers only as a fallback and is named as such.
- Fixed: The Terminal view of a desk keeps its layout when the chat grows: the chat scrolls inside its own column instead of stretching the page.
- Fixed: A desk cycle that cannot read its data now says which source is missing and where to connect it, keeps the analysts that did have data, and records each analyst's status and cause.
- Fixed: A new desk is born with every provider you already have connected turned on (Schwab, Finnhub and the rest), so its charts, prices and option chains use them and Yahoo stays the last fallback; if nothing is connected the new desk says it only has the fallback, and the options answer from Yahoo says so by name.

## 1.0.13

- Fixed: The Prob. ITM of each option in the chain now matches thinkorswim: Hokma deduces the implied volatility of every contract from its own mark, separately for the call and the put, and uses a 4 % rate. It still shows "calculated by Hokma".
- Fixed: The expected move (the plus or minus on each expiration of the option chain) is measured against the last price of the regular session, as thinkorswim does, not against the bid: with the market closed on 23-nov it was 608.45 and not 654.68. With the IV of the expiration that thinkorswim shows, the formula gives its figure within 1 % on the 20 expirations checked.
- Fixed: An out of the money contract shows an intrinsic value of 0, as thinkorswim does. Schwab sends it as a negative distance to the strike (for example -9.66) and Hokma was showing that number.
- Checked: Last, theta, bid, ask and volume of each contract are the ones Schwab sends, in the chain and in the stream, with no calculation in between. "Check Schwab data" now also saves the close, the trade time and the theoretical value of each contract, to find out where thinkorswim takes its pre-market Last from.
- Fixed: The intrinsic value of each option in the chain is the one Schwab sends in its chain, as thinkorswim shows it. Hokma calculates it only when Schwab does not send it.
- Fixed: When you confirm an order that would leave you short, the warning counts the other orders waiting for your answer and warns again if the account is more exposed than it said; selling shares you do not hold and credit spreads are warned too, and the Telegram buttons carry the warning with the contract in words. Confirmations of one desk are counted one at a time, an order that never carried a warning is warned too, and a sale whose risk cannot be measured is not approved. Known limit: confirmed orders that are not yet filled do not add to the count.
- Fixed: The residual edge check no longer reports an infinite variance inflation factor when a baseline is exactly explained by the others.

## 1.0.12

- New: Desk core: the signal contract (a conviction from -1 to +1 with an abstention that is never neutral), the graph and state of a desk run, common prompt rules, skills with a versioned format, safe handling of tickers and provider responses, and a hash of the content of a snapshot that ignores generation dates.
- New: Integrity checklist for this release: the lock resolves on the five supported platforms, no file outside a module imports a quantitative or data library, every blocked function raises and names its replacement, every quant call has size and time limits, and the repository rules check passes.
- New: Lessons: a lesson is saved only from a decision whose order executed, measured from the real entry fill, per desk and general after approval.
- New: Multi model layer: Hokma starts with any engine you already use and extracts structured answers from any of them.
- New: `hokma quant list` and `hokma quant run` print any registered function over a file of returns.
- New: Hokma has its own metrics, risk, validation and data modules. Agents ask for a Sharpe, a VaR, a probabilistic Sharpe or a point in time snapshot through registered functions and get the number with its method, parameters and source. The functions of the underlying libraries that give wrong numbers are blocked and name the function that replaces them.
- New: Full SWO desk (H1 to H3): core, execution with a simulated broker and the options desk; the chat tells the owner the impact when an order of theirs leaves the fund short.

## 1.0.11

- Fixed: with the market closed, the chart header shows the regular session as thinkorswim does (the close and its own change, for example 608,45 -5,67%), never the bid. The after-hours trade appears next to it as a second figure.
- Fixed: on a closed market the badge says "Market closed" while the connection stays alive; it goes back to live by itself when Schwab opens a session.
- Fixed: market hours of options and futures. When Schwab refuses the single-market route, Hokma asks the same market in the list route. "Check Schwab data" now saves both routes to compare them.
- Fixed: the chart shades pre-market and post-market with the pieces of the day that Schwab names, also for the days before today that are on screen. If Schwab gives no hours for a day, that day is not shaded.
- Fixed: Last, Bid and Ask of the option chain were N/A on every contract. Schwab sends them as bid, ask and last; Hokma looked for other names. Out of hours the chain shows the last values Schwab holds, and a stream message that lacks a field no longer erases it.
- Fixed: with the market closed, intrinsic value, in the money and Prob. ITM are measured against the bid of the underlying, as thinkorswim does (call 611: 6,50; put 618: 0,50). With the market open they use the last price.
- Checked: the expirations list has every date Schwab gives, 23 NOV included. "Check Schwab data" now also saves volatility, theta, delta and intrinsic value of each contract to compare Prob. ITM and theta with thinkorswim.
## 1.0.10

- Live data by streaming in every source. Schwab now uses its Streamer: price, candles and the option chain update by themselves, with the values Schwab sends. Nothing polls.
- One source of data per user. With Schwab connected, Hokma shows only Schwab; without a broker, Alpaca (now "Alpaca Trading"). If the broker stops, Hokma says so on screen and by Telegram, and never shows data from another source. Crypto is always Coinbase; Finnhub is for forex and news.
- The day candle, the sessions (pre, regular, post) and the market hours are the ones Schwab sends. Hokma keeps no schedule of its own.
- The option chain asks Schwab for every strike of an expiration once, shows the strikes around the price of the stream and moves each cell with every message.
- Connections: "Check Schwab data" in the Schwab menu saves what Schwab sends, with no key or account in it, so the chart and the chain can be compared with thinkorswim.
- Futures by Schwab when it is connected (SiomTrading Futures when it is not). Interactive Brokers is ready to be added. Alpaca option quotes arrive by stream. The chart is shaded by the pieces of the day the provider names.
- Alpaca: when you connect it, Hokma tells you once that its free plan has limited data and is not optimal for options.

## 1.0.9

- Connections: one Add button. Pick a provider, enter its details, Hokma tests it and adds it. Below, the connected sources and the order of use for each kind of data. Everything you had connected stays as it was.
- Schwab: sign in with your own Schwab app. Live stock and ETF prices, candles, option chain with Schwab greeks, and a read-only view of balances, positions and open orders. Hokma never sends, changes or cancels orders. The session lasts 7 days and Hokma tells you one day before.
- Agents: every read endpoint of the Schwab API as read-only tools (quotes, option chains, expirations, price history, movers, market hours, instruments and fundamentals, accounts, orders, transactions, user preferences), plus historical volatility, portfolio greeks, day exposure and result, and account activity (fees and average fill price). `options_chain` uses Schwab when it is connected.
- Connections: each provider has a short guide with what it gives, its cost, where to get the key and what to do if the test fails.
- Changed: Hokma's built-in broker is called "Hokma". If you had it as "Hokma Simulated", it is renamed and keeps its costs and accounts.

## 1.0.8

- Changed: Databento and Massive are no longer offered. Futures use SiomTrading Futures, with Yahoo as backup. A key saved for them is removed from your system credential store when Hokma starts.
- New: Option chain of US stocks and ETFs from the Alpaca IEX key you already saved, with strike, expiration, bid, ask, last, volume, open interest, greeks and IV. On the free Alpaca plan prices are indicative and greeks are estimated, and the screen says so.
- New: Agents get a read-only tool `options_chain` that filters contracts by days, delta, open interest and spread.

## 1.0.7

- New: Learn has 14 new step-by-step guides: engines, basic plugins, Telegram, Gmail, routines and premarket briefing, Fund and desks, broker and capital, troubleshooting, voice, library and documents, backup and trash, data connections, permissions and security, and GitHub.
- Fixed: The Desks guide describes desks as they work today.

## 1.0.6

- Fixed: On Mac, closing a Hokma terminal ends only its own processes; it no longer closes your browser or other apps.
- Fixed: Codex works with Codex 0.170 and newer, the first sign-in works, and Codex errors show their reason and go to the log.
- Fixed: Deleting a desk shows the name in quotes, accepts extra spaces and says what to close when something blocks it.
- New: Skills that come with a Python package (like graphify) install with Hokma's own tools.
- Fixed: The Windows installer closes a Hokma that is still open before replacing it, and installs where every program runs as administrator.

## 1.0.5

- New: Fund is your home: total Capital across your desks, the Today card (watchlist of all desks, economic calendar, market news, premarket briefing) and every desk with its account and broker. Ask Hokma in the chat to change what Today shows.
- New: Premarket briefing routine ready to turn on from Tasks, delivered by Telegram, and "Run now" for any approved routine.
- New: A routine missed while your computer was off runs once when Hokma opens; later than its window, Hokma asks you on Telegram.
- New: Broker tab: Hokma's broker on real prices with editable commission and slippage; create accounts, reset them and assign one per desk.
- New: Gmail with an app password: search and read mail as quoted data, send only with your permission, and routine notices by email.

## 1.0.4

- New: Desk agents read company data from your connections: profile, news, earnings calendar, EPS surprises and key financials.
- Changed: Charts and agents use your connected data providers for candles, in the order you set in Connections; Yahoo is only the last fallback, and the chart shows the real source.
- Fixed: Deleting a project or a desk keeps its journal archived instead of failing.
- New: Reorder the desk watchlist by dragging (or Alt+arrows); the order is saved.

## 1.0.3

- Fixed: Hokma checks updates and connects to GitHub, Telegram and web pages with your computer's certificate store, so antivirus or company networks that inspect secure connections no longer break updates.
- Fixed: If an optional part of Hokma crashes on your computer at start, Hokma starts without it, tells you which one, and never stops at a black screen.
- Fixed: Click an asset of the desk watchlist to see its chart (also with the keyboard).
- New: Delete a project: its folder goes to the Trash and can be restored; its conversations stay.

## 1.0.2

- Fixed: The desk Terminal always shows the desk chief chat; add assets from the Terminal and see their chart; desk agent names in Spanish.
- Fixed: Resize the desk chief chat, fold Positions, and add or remove assets from the watchlist.
- Fixed: Desk agents read live prices and candles of the desk assets, desk agents can always take the desk tasks, and the desk chief answers in your language.
- Fixed: The left menu has a chevron to compress it to icons and expand it again (it remembers your choice), and the dot next to Money desks is gone.

## 1.0.1

- New: Delete a money desk: its folder goes to the Trash and can be restored; your agents and conversations stay.
- New: Ask Hokma in the chat to create or change a desk; it asks for your permission first.

## 1.0.0 Money desks

- New: Money desks. The side menu has a "Money desks" entry with one row per desk (name, capital, today's result). The Fund view shows the simulated capital, the tokens of the week and one card per desk (focus, status, capital, today, drawdown, agents working). Everything is simulation: real money stays blocked.
- New: create a desk from a template (Minimal, Standard or With debate) in four steps: focus, agent team with the model of each one, rules (the weekly token cap) and assets. "Create it with Hokma" opens the chat with a first message that asks for the desk; Hokma proposes the values in text and the desk itself is created from the template.
- New: each desk has its own agents: a desk chief, signals, risk, bull case, bear case and judge. The Agents tab groups the team as Working, Waiting and Off, and shows what each agent can and cannot do, its tokens of the week and its latest activity. You can bring an existing agent, create a new one or remove one from the desk.
- New: the model of an agent is chosen per desk (Haiku, Sonnet or Opus, with a confirmation for Opus). Changing it in one desk changes nothing in another desk or in Settings.
- New: the desk Terminal shows your assets with last price and change, the chart of the asset in focus, a Positions panel and the chat with the desk chief. Tokens of every turn count on that desk only.
- New: weekly token budget per desk. At 80% a notice appears; at 100% the desk chat and the desk tasks stop and the screen says why. Raising the budget or a new week resumes the desk. Other desks and the general chat keep working.
- New: the Settings tab of a desk edits its name, focus, simulated capital, monthly objective and mandate, its assets and the connections it uses. Operations and Rules show what arrives next. The rules of a desk are written by talking with the desk chief and arrive in the next version.
- New: the learn guides have a new class, "Money desks" (English and Spanish), and the kit installs the six desk agents turned off until you bring them to a desk.
- Check: a database from 0.0.39 with projects, agents and conversations upgrades without losing or changing a row.

## 0.0.39

- New: Hokma keeps no model name of its own. When you connect a key (Google, OpenAI, Anthropic, DeepSeek, Kimi or any other provider), Hokma reads the models that key can use from the provider itself, keeps the list, and reads it again in the background at every start (without network it uses the last list). Fast, Balanced and Powerful are picked from that list: stable chat models only, the newest of each size. The connection test uses the same model the chat will use (bug 1173).
- New: when a model disappears or the provider refuses it, Hokma picks the replacement from the list and tells you in the chat: "The model X no longer exists; you now use Y". A model you chose yourself is never replaced: the chat says so and Settings > Engines > Models shows the list to pick another. Codex and the Gemini CLI use their own default model (bug 1173).
- New: Settings > Engines > Models lets you leave each level on Automatic or choose a model from your provider's list (bug 1173).
- Fix: connecting an engine with an API key says why it failed instead of "The engine answered with an error": invalid key, a model your key cannot use (with its name), quota used up, service not available in your country, or the provider is down. Google answers a bad key with 400 and Hokma now reads it as a rejected key (bug 1173).
- Fix: the provider's real answer is written to `logs/engine.log`, without the key (bug 1173).
- Fix: with a ChatGPT account managed by an admin, Codex says why it cannot connect: Codex is not enabled for the account (your ChatGPT admin must enable it), or signing in with a device code is not allowed. After signing in with ChatGPT, Hokma tests the connection before calling it connected, and Codex's real error goes to `logs/engine.log` (bug 1175).
- Fix: an engine error in the chat shows only its text in your language, wrapped to the width of the chat. The provider's raw answer no longer appears as one long line of English JSON, and the Claude disconnected notice no longer carries an English line under it (bug 1174).
- Fix: on Windows, the projects Hokma creates keep Git on. `git init` writes `symlinks = false` there, and Hokma's own check refused it (bug 1174).

## 0.0.38

- Security: the GitHub backup no longer reaches your whole GitHub. Hokma connects as a GitHub App that you install on ONE repository ("Only select repositories"), and it only sees that repository (bug 1169). Pick it in Settings > Backup; "Change repo" picks another one. Hokma no longer creates repositories: you choose an existing private one or create it from a button.
- Fix: a student who had GitHub connected the old way gets a notice to connect again and choose a repo; the old token is deleted from this computer, and a button opens GitHub to remove the old authorization.

## 0.0.37

- Fix: Telegram says why the Avisos topic could not be created. Before, any refusal from Telegram (no right to manage topics, group not found) was shown as "could not reach Telegram", even with the bot answering. Now the screen shows Telegram's code and a message in your language, Hokma writes the real error in `logs/engine.log` and, if the group became a supergroup after it was linked, Hokma keeps its new id and creates the topic (bug 1170).
- New: `/new Name` (or `/reset Name`) in a topic opens a conversation titled "Topic · Name" and the bot answers "New conversation started: Topic · Name." Without a name it works as before (task 3250).

## 0.0.36

- Fix: the window never shows white. It opens only after the panel painted its first dark frame, it does not open early on a slow start, and Quit hides the window at the first click while Hokma shuts down in the background (bug 1122). This changes Hokma.exe: run the latest Hokma-Setup once.
- Fix: Settings > Engines reads the real state of Claude: a working session shows Connected, and the saved connection that was missing is restored by itself (bug 1124).
- Check: no process launched by Hokma opens a console window on Windows. A test now fails when any launch (including launchers passed as parameters, the command line and the Mac keep-awake) lacks `spawn_kwargs()` (bug 1107; the backup's git calls already had it).
- Check: Telegram topic sessions are dropped when the group changes, and a permission left pending by `/new` can still be answered from Telegram (bugs 1109 and 1110, already in 0.0.35, kept under test).
- Fix: Settings > Engines: Connect Gemini is disabled when Gemini is not installed, and connecting the same engine again reuses its row instead of adding another (bug 1158).
- Fix: disconnecting and connecting Claude again no longer leaves old conversations broken; a conversation keeps working with Claude, and a disabled Claude says so in your language (bugs 1159 and 1160).
- Fix: a permission card says "in your working folder" when the conversation has no project, and Engines no longer says "Connect an engine" while Claude answers (bugs 1161 and 1162).
- Fix: Settings > Engines shows each state in your language, Test shows its result, and a failed attachment says why and can be removed (bugs 1162 and 1164).
- Fix: after the first-run wizard the Projects panel and the terminal use the folder you chose, without reloading (bug 1165).
- Fix: first run keeps what you typed when you go back, a path that cannot be created says why in your language, an empty file in the Library says it is empty, and Library names keep their brackets (bug 1166).
- Fix: forms and API calls show validation errors in your language instead of raw English, the agent names keep acronyms such as MCP, and Learn lists the commands of your language (bug 1167).
- Fix: updating, shutting down or restoring while an agent works asks you first, instead of cutting it (task 3248).
- Check: the start also verifies the loose files at the top of backend/ and cli/, and two unstable connection tests no longer depend on a SQLite file or on a leftover credential store.

## 0.0.35

- Fix: Hokma opens faster and the window no longer shows a white screen. The window stays hidden, with Hokma's dark background, until Hokma has loaded; the icon in the tray shows that it is opening. If something goes wrong the window opens and says what (bug 1122).
- Fix: opening Hokma no longer reads every file of the app twice to check it; it checks the code that runs, once, which is faster where an antivirus scans each file (bug 1122).
- Fix: shutting Hokma down from the app shows "Hokma was shut down" with an "Open again" button instead of a blank window (task 3165).
- Fix: Settings > Engines always lists Claude with its state (Connected, Session expired, Not installed or Disconnected) and a button to sign in or connect it again (bug 1123).

## 0.0.34

- Fix: the chat no longer stops when an antivirus blocks an installer file; the runtime no longer carries `Instalar-Hokma.cmd`, which no longer uses `Invoke-Expression` or a hidden window (bug 1113).
- Fix: a signed-out Claude shows the sign-in text and button in the chat, and Settings > Engines shows the Claude sign-in step and refreshes the session on Test (bug 1112).
- Fix: Telegram connect logs the real error, tells a rejected token apart from a blocked network and says so in Settings (bug 1114).
- Fix: Telegram requests use TLS 1.2, because some networks cut the TLS 1.3 handshake towards Telegram (bug 1114).

## 0.0.33

- Fix: the detached updater no longer imports keyring, so updating from 0.0.31 and later works (bug 1111).

## 0.0.32

- Telegram group with topics, one session per topic, auto close.

## 0.0.31

Hokma keeps the computer awake while it works, talks to the student through Telegram, and backs up everything to the
student's own GitHub (SPEC-011).

- Awake while there is work: the computer is not suspended while a turn or a routine runs; no wake-up is scheduled on macOS.
  After a sleep, the routines that were missed run once.
- Telegram: pair a bot from Settings, approve or reject permissions with buttons, get notices there, with an email as the
  fallback when Telegram fails. Oversized permission prompts are denied with an explanation.
- GitHub without git or gh: "Connect GitHub" uses the device flow (a code on screen, approved in the browser). Each project
  gets its own private repository and stays connected by itself.
- Cloud backup of everything: projects, Library originals, folders added to a project, the database and the memory. The
  encrypted `.hkb` goes to a private release of the student's repository, only when something changed; the 7 most recent are
  kept. The recovery key is shown once, can be generated again until it is confirmed, and is final after that.
- Restore on another computer from Settings: pick the backup, type the key. The engine restarts by itself and the screen lists
  what has to be reconnected. The previous database is kept in `backups/before-restore-*`.
- System tray icon on the desktop app.
- A third-party notice travels inside the app, in `.notices/THIRD_PARTY.txt`.

## 0.0.30

The chat answers with the engine that is really there, and the model button lists every connected engine (bugs 1095, 1104 and 1105).

- A student with Claude connected had every message sent to Gemini ("the gemini command is not installed"). A new connection
  became the default only by being the first row saved, so a failed "Connect Gemini" click took the chat from a signed-in
  Claude, and the model button had the word Claude and its three models written in the frontend.
- One rule for the chat and for the screen: the saved engine answers only when it is installed and connected (proved to
  work). If not, the connected engine the student chose last answers (Claude Code counts as one more, and goes first only
  when the student never chose another connected engine), and an engine that was never tested is tried only when nothing
  better exists. The last choice is saved apart (`chosen_at`, a new column), written only when the student picks an engine or
  a model, never by a connection test. It is resolved at start and before every message. The choice is never rewritten:
  when the saved engine works again it answers again. The chat says so once per conversation while the replacement lasts.
- A new connection becomes the default only if it is Claude Code or Claude Code cannot be used.
- With no engine installed and connected the chat says so in plain words and has a button that opens Settings > Engines; the
  model button says "No engine".
- The model button lists one group per connected engine with the models of the catalog Hokma already has, and shows
  "Engine · Model", always the engine that answers. Picking a model picks its engine for the conversation and the next ones.
  The list is read again every time the menu opens. The last line connects another engine.
- The checks of which engines are installed and the adapters look for programs in the same places (one function).

## 0.0.29

Three reports from students on Windows, and the tests that were red on main (bugs 1093 to 1097).

- WinError 448 (bug 1093): uv makes a junction `cpython-3.12-...` to the real Python folder, and Windows Redirection Guard
  can refuse to cross it ("untrusted mount point"). `python_dirs()` skips links and tolerates any OSError. The installer and
  the updater build the venv from the real `cpython-3.12.x-...` folder, remove the junction (only the link, never the folder)
  and ask uv to install Python only when no real one is there, because uv has no option to skip the link. If uv failed only
  on the link and the real Python exists, the update goes on. A job of `desktop-check` runs the whole installer on Windows
  Server and checks that the junction is gone and the real Python is intact.
- Voice model download (bug 1094): databento pulled `pip-system-certs` on Windows, which stacked a second truststore patch on
  `ssl` and looped until RecursionError. The lock leaves the package out (`override-dependencies`), the download undoes a
  stacked patch before it connects, and a RecursionError is reported as a certificate conflict, in plain words.
- Chat failed with "Algo fallo" while the connection said Connected (bug 1095): the chat shows the engine's message for every
  error code, not only four, with a text for each of the codes that had none. A failure while preparing the environment has its
  own code, an engine that does not open goes to `engine.log` with its traceback and marks the connection as an error, an
  engine error without a message shows its code and where to look, and the connection test writes the same instructions file
  as the chat.
- The changelog header `unreleased` made `test_every_version_place_says_the_new_version` fail (bug 1096): the header only
  appears with the version bump.
- Eight tests were red on main (bug 1097). The repository rules read the real folder `.claude/skills` as a forbidden phrase;
  a plugin notice was written in Spanish inside the backend and now comes from the catalog; two processes were launched
  without `spawn_kwargs()`; a catalog text named `hokma start`; three tests were stale (five locks since 0.0.22, the key of
  an AI engine is not the key of a data provider). One more test depended on the hash seed: the rule reported for a link to
  the data folder could be `secrets` or `hokma_internal`; the order is now fixed and the secrets come first.

## 0.0.28

Library fixes (SPEC-010).

- Uploads and links respect the 50,000 passage cap: a document that would go over it is kept as failed with the cap message.
- At the cap, a disk file that changed is reindexed (its passages are replaced); only new files wait.
- A hidden folder (name starting with a dot, such as `.git`) cannot be added as a read folder.

## 0.0.27

The Library (SPEC-010). One place for the student's reference files, searched by meaning and by words, on any engine.

- A Library screen with folders: create, rename, remove and drag files between them. Files are no longer tied to one
  project; a project can also index folders of the student's disk, which are scanned in the background.
- The agent tools `docs_search` and `docs_list` search the Library by meaning (a question in one language finds the
  passage in another) and by exact words, and say "nothing found" instead of returning weak matches.
- A small multilingual embedding model is downloaded once in the background and runs on the student's computer.
  Vectors live in `sqlite-vec` (SQLite) or `pgvector` (Postgres), with a plain fallback on Postgres.
- Hokma 0.0.26 that is still open while the update runs keeps working: its per-project document routes answer as
  aliases of the Library.
- CI: a `library-tests` job runs the Library tests on Windows, macOS (arm64 and x64) and Linux, with paths that carry
  spaces and accents, and a `vec-load-smoke` step that loads `sqlite-vec` with the Python Hokma installs. A manual
  `model-smoke` workflow downloads the real model on three platforms and measures the time.

## 0.0.26

Documents per project with local search (SPEC-009). A project keeps its reference files and the agent finds the
passages by words, on any engine, without embeddings.

- Add PDF, Word, Excel, PowerPoint, text, CSV, HTML and image files to a project, by dragging them or from a link.
  Each file is split into passages with its section (page, sheet, heading) so the agent cites file and section.
- New tools `docs_search` and `docs_list` in Hokma's MCP for every engine.
- The search ignores accents and case, and tries all the words first, then any of them.
- CI: the document tests (`test_docs_*`) also run on Windows and macOS, with paths that carry spaces and accents and
  with the removal of a file that was just read.

## 0.0.25

Two real cases on Windows (task 3175): pressing Stop left Hokma hung, and a `git clone` waited for credentials nobody could type.

- Stop never hangs: the engine's whole process tree and any child command are killed (job object or `taskkill /T /F` on
  Windows, process group on POSIX), and the turn, the conversation lock and the session are released in a `finally`.
  Other chats and deleting conversations keep working.
- Every command Hokma launches (`run_command` of the direct engines and what Claude Code's Bash runs) has a configurable
  time limit (default 10 minutes, `HOKMA_COMMAND_TIMEOUT`) and live output; when it expires it is cut and the chat says so.
- Git and downloads never ask for input: `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, `PIP_NO_INPUT=1`,
  `GH_PROMPT_DISABLED=1`, stdin closed. Without credentials they fail at once with a clear message.
- New tool `skill_install(url)` in Hokma's MCP (every engine): a GitHub repository or folder, downloaded as a zip into a
  temporary folder, one or several `SKILL.md`, plugins and marketplaces are handed to the plugin install; the skill shows
  up at once. Settings > Extensions has a button to add a skill by link. The kit no longer says "only request".

### Added to 0.0.25 (task 3177): Codex starts on Windows

- `config.toml` of Codex wrote the environment variables of the MCP servers as bare keys; Windows has variables such as
  `ProgramFiles(x86)` and the parenthesis made the TOML invalid, so Codex did not start. Every key that is not
  `[A-Za-z0-9_-]+` (variables and `[mcp_servers.<name>]` tables) is now written quoted. Test parses the file with `tomllib`.

## 0.0.24

0.0.23 did not install on a Mac with an Intel processor (macOS 15, `macosx_15_0_x86_64`): `uv` found no wheel of
onnxruntime 1.31.1 for darwin x86_64. The voice (faster-whisper) pulls onnxruntime, and from 1.24 on it is only published
for Apple silicon, Linux and Windows.

- onnxruntime is pinned to 1.23.2 (the last release with a macOS Intel wheel) on that platform only; every other platform
  keeps 1.31.1, so the lock has two entries chosen by environment markers.
- `[tool.uv] required-environments` lists the five real platforms (Linux x86_64 and aarch64, macOS arm64 and x86_64,
  Windows AMD64). `uv lock` now fails if a dependency has no wheel for one of them, instead of failing on a student's machine.
- The voice reports itself as unavailable when faster-whisper or onnxruntime is not importable, and the app says
  the voice-unavailable notice, without affecting anything else.
- CI: new job `install-macos-intel` in `desktop-check.yml` installs Hokma with `installer/install.sh` in a temporary folder
  on an Intel runner (`macos-15-intel`, since `macos-13` no longer exists) and runs `hokma doctor`. It also runs when
  `pyproject.toml` or `uv.lock` change.

### Added to 0.0.24 (task 3172): the installer on Windows Server

The real log of Hokma-Setup 0.0.23 on a VPS with Windows Server (user Administrator) ended with
`uv.exe : Using CPython 3.12.13 ... NativeCommandError` and `install.ps1 failed (exit code 1)`. Cause: Windows PowerShell
5.1 with `$ErrorActionPreference = "Stop"` turns every line a native program writes to stderr into a terminating error,
even when the program succeeds, and uv writes its progress to stderr.

- New `installer/native.ps1` with `Invoke-Native`: lowers `ErrorActionPreference` to Continue only during the call,
  merges stderr into stdout, forwards each line to the log as plain text, keeps the output in `$script:NativeOutput` and
  decides by the exit code alone. `install.ps1` runs every native program through it: `uv python install`, `uv sync`,
  robocopy, `hokma write-manifest / verify-install / install-tools / kit-sync / init-config / shortcuts`, `doctor`, and
  git (`Invoke-Git` now calls it). `setup-helper.ps1` has the same function (it runs before the package is unpacked) and
  uses it for winget, `powershell.exe` and `cmd.exe`; `Invoke-Logged` is gone. `uninstall.ps1` and `download.ps1` make
  no native call. The updater has no `.ps1` scripts: it runs in Python.
- Windows Server: the install goes on. The Windows edition (product, edition, installation type, build) is written to the
  log (`Windows edition: ...` in install.ps1 and the setup log). On a Server edition an administrator is no longer
  refused (the usual user there is one); on Windows 10/11 the refusal stays.
- Tests: `backend/tests/test_installer_native_3172.py` fails if any `.ps1` calls a native program with `&` or by bare name
  outside the function, reads `$LASTEXITCODE` outside it, or if the Server handling or its messages disappear.
- CI: new job `install-windows-server` in `desktop-check.yml` on `windows-2022` (a Server edition): proves with a fake
  program that writes to stderr that `Invoke-Native` survives `Stop`, then runs `installer/install.ps1` for real in
  temporary folders and `hokma doctor`.

### Added to 0.0.24 (task 3174): the terminal and the voice on Windows

On a real Windows 0.0.23 the Terminal panel said it could not start the terminal and the voice said the model download failed,
both with no reason. The cause could not be reproduced without that machine, so the work covers the
likely ones and makes the real reason visible so a repeat names itself:

- Terminal: the socket caught only `OSError`, but pywinpty raises its own error types; they now reach the panel as
  `spawn_failed` with the real text. Every attempt (shell, environment, folder, PATH length, error) goes to engine.log
  under `terminal:` and is shown under the message.
- Terminal: if the first shell does not start (the Store alias of `pwsh.exe` is a reparse point a pseudo-terminal cannot
  start), the next is tried: PowerShell 7, Windows PowerShell, `%COMSPEC%`, `System32\cmd.exe`. If all fail with the full
  environment, a plain one (the app's own plus TERM) is tried. SYSTEMROOT, WINDIR and COMSPEC are always set.
- Terminal: since 0.0.22 the PATH of the shell got Hokma's tool folders and the installers' folders even when they did
  not exist; only existing folders are added now.
- Voice: the download keeps the chain of real causes ("RuntimeError <- SSLError: certificate verify failed"), shows it
  under the message and writes it to engine.log under `voice:` with the names (never the values) of the proxy and
  certificate variables that were set. The Hugging Face Xet transport is turned off for this single-file download.

## 0.0.23

0.0.22 broke the chat on real Windows for many students: every message, even a "hola", answered "Something failed
while answering", claude-mem did not work and calling an agent said "the MCP failed". 0.0.22 had been checked on
Linux only. What was found by reading the code and simulating Windows in the tests:

- Hooks and Hokma's MCP server run with `python -I`, which ignores `PYTHONUTF8`, so on Windows their pipes were cp1252.
  A payload from Claude Code with an accented name in a path arrived garbled (the working folder no longer matched, writes
  inside it looked "outside"), some accented capitals did not decode at all (the hook failed closed and refused every
  tool), and a reply of the MCP server with a character outside cp1252 crashed it ("the MCP failed"). Now the hooks read
  their input as UTF-8 bytes, write stderr as UTF-8, and the MCP server reads UTF-8 and answers in plain ASCII JSON;
  a bad message gets an error answer with its reason instead of ending the server.
- The copy of the student's skills and agents into the user source never copied anything on Windows:
  `DirEntry.stat()` there always reports `st_nlink == 0`, and the check asked for exactly one link. The link count now
  comes from `os.lstat`; a hard link is still refused.
- A failure while starting the engine (a Python error in Hokma) left an empty answer and then a bare "Something
  failed" from the socket handler. The turn now ends with `engine_error` and the real text (`ValueError: ...`), and the
  traceback goes to `<data>/logs/engine.log`. Every failed turn writes its code and message there. An error result of
  Claude Code (a hook that blocked the prompt, an API error) carries its text and the tail of the CLI's stderr.
- The chat shows the engine's own words under the short text for `engine_error`, `engine_exited`, `claude_not_found`
  and `integrity`. `claude_not_found` says which PATH was searched.
- Finding `claude` fails open where it is not a lock: a PATH entry the path comparison cannot judge (a disconnected
  network drive, a cloud folder) is kept and logged instead of stopping the conversation; quoted entries and entries
  written with a variable are read like the shell reads them; a `Path` key in any letter case is read. The writable
  part of the data folder is still left out.
- A hook that fails closed now also prints the exception text, and printing can never turn a block into an allow.
- "Sign in with Claude" (first run and Engines) ended on Windows with "Login failed: Request failed with status code
  403", by the browser and by pasting the code. Reading `git diff` of 0.0.21..0.0.23: the sign-in code
  (`backend/hokma/setup/claude.py`) did not change; the child still runs `claude auth login --claudeai` once, with
  Hokma's process environment plus `CLAUDE_CONFIG_DIR`, without `<data>/tools` on its PATH, and the pasted text goes
  whole (`code#state`) to that same child. Checked against the real Claude Code 2.1.322 (without finishing the OAuth):
  the 403 is the answer of Anthropic's server after the code is exchanged, not a wrong code (a code from another
  attempt says "That code wasn't accepted"). So the sign-in is pinned to the 0.0.21 environment on purpose (Hokma's
  tool folders `<data>/bin`, `<data>/tools`, `<data>/python` are taken off its PATH if present, the engine-only
  variables such as `ENABLE_CLAUDEAI_MCP_SERVERS` are dropped) and every attempt now leaves in
  `<data>/logs/engine.log`: the command, the Claude Code version, the environment (all names; values only for PATH,
  config, home, proxies without user and password, and similar), the pid, the length of the pasted code and whether it
  has its `#state` part (never the code), the exit code, the full output with secrets hidden, and the `[ERROR]` and
  `[WARN]` lines of Claude Code's own debug log (`--debug-file`, deleted afterwards; a Claude Code without the option
  signs in without it). The next refused sign-in says which request was refused.
- Tests: `backend/tests/test_windows_3171.py` (cp1252 pipes for hardblock, guard and the MCP server, a Windows
  `DirEntry`, PATH entries that fail the comparison, a broken engine start and an error result reaching the chat and
  engine.log); `backend/tests/test_setup_api.py` (the sign-in environment, one child for the code, what
  engine.log keeps and what it hides).

## 0.0.22

The agent is no longer fenced in. Cristian's decision: four locks stay, in every mode; everything else is allowed. A
real case: claude-mem could not be installed from the chat (the guard blocked changing plugins and there was no
Node), and on Windows it was installed but its worker never answered on port 37777 because the computer had neither
Bun nor Node.

- The four locks: (1) orders with real money to a broker, (2) reading or taking keys, tokens and credentials, by any
  route, (3) deleting files (the trash tool is the way), (4) writing outside the working folder, with two open places:
  Hokma's data folder with its claude-config (plugins, settings, tools) and what the software installers (npm, pip,
  winget, brew) write on their own. Plus the minimum protection that keeps the locks on: the files of the hooks and their
  registration in the settings. `settings.json` can still be edited while both hooks stay registered.
- Now allowed: installing dependencies (pip, npm, uv, bun) wherever they are needed, installing and removing plugins,
  skills and MCP servers from the chat (also with files outside the working folder), changing Hokma's base
  configuration and the permission settings, installing software (Node, npm, npx, pip, winget, brew), and Git without
  limits inside the working folder (force push, `reset --hard`, `clean`, `config`, `-c`, `GIT_*` variables). Emptying a
  file, moving or linking `.git`, `.claude` and `.hokma`, the `hokma` launcher and Hokma's owner endpoints are no
  longer special.
- Removed: the `truncate` and `force_push` rules (the app lists five protections now), the reading ban on most of
  Hokma's data folder (only its secrets stay hidden: database, `identity.key`, sign-ins, backups, `.claude.json`), the Bash
  sandbox, the `permissions.deny` list, the protection of the whole data folder and of `.hokma`, the check of odd
  characters in a path, the git argument white list, and about 600 lines of the command analyzer.
- Software installers work: `curl url | sh`, `bash -c "$(curl url)"`, `iex (irm url)` and `irm url | iex` are no longer
  refused as "a shell fed with built text" (the idiom Homebrew, Bun and Node managers use).
- Node (LTS 24) and Bun (1.4) come with Hokma, portable, in `<data>/tools/node` and `<data>/tools/bun`. Versions and
  sha256 are in `installer/lock.json`; the archive is hashed before anything is unpacked, and a wrong hash installs
  nothing. One implementation (`hokma install-tools`) serves the Windows installer, `install.sh` and `hokma update`
  (an update brings them to a computer that has 0.0.21). `uvx` is installed next to `uv`: claude-mem needs it for its
  vector search, and the installers had copied only `uv`. `hokma doctor` reports what is missing.
- The engine, scheduled runs and the terminal start with a PATH that holds Hokma's tools first (uv, Node, Bun, the Python
  uv installed), then `~/.bun/bin` and `~/.local/bin`, so the hooks of plugins find `node`, `npm`, `npx`, `bun`, `uv` and
  `uvx`, and what a plugin downloads on its first start is on the PATH too. The environment filter keeps `BUN_INSTALL`,
  the npm prefix and cache, `CARGO_HOME`, `GOPATH` and similar variables.
- Checked with the real command of Hokma (temporary data folder and config, haiku, a PATH without Node, Bun or uv): the
  plugin is installed from the chat (`claude plugin marketplace add thedotmack/claude-mem`, `claude plugin install`)
  through the hooks without a block, a short conversation starts the worker, and `/api/health` answers `ok` with the Bun
  of `<data>/tools/bun` (port 37790 on the test machine, where the owner's own worker uses 37777) and no degraded
  dependency.
- HOKMA.md, CLAUDE.md and the learn guides: the agent helps with everything (install, configure, repair Hokma) and stops
  only at the four locks; to delete it uses the trash.

## 0.0.21

Hokma answers as Hokma. In 0.0.20 the engine answered "I am Claude, Sonnet 5.5, in Claude Code" and listed the
owner's claude.ai connectors (Gmail, Drive, Slack), as if the fund's instructions did not exist.

- Cause, proven with a real run (a temporary folder whose instruction file imports another file with an invented
  identity): Hokma starts Claude Code with `--setting-sources user`, and that flag also decides which memory files
  Claude Code loads. With `user` the folder's instruction file never entered and the engine said it was Claude; with
  `user,project` it took the invented identity.
- Fix for every engine: Hokma now hands over its instructions itself instead of waiting for the engine to find a
  file. The text is built on every turn: an identity block, HOKMA.md with the owner and fund names filled in, your own
  instruction file (CLAUDE.md, with its `@file` lines included if the file is inside the folder) and the persona of the
  active agent. Claude Code receives it with `--append-system-prompt-file` (a file in Hokma's protected config
  folder, named after its content); Codex, ACP engines and API connections receive the same text through their own
  channel (AGENTS.md, first prompt block, system prompt). Scheduled runs get it too.
- `project` is not added to `--setting-sources`: it would load the settings of the working folder, which the agent can
  edit, and they could weaken the locks.
- Identity: asked who it is, the agent says it is Hokma, the agent team of the owner's fund. Asked which engine or
  model it runs on, it says so (Claude, ChatGPT, Gemini) without presenting itself as Claude Code or Codex.
- Hokma starts Claude Code with `ENABLE_CLAUDEAI_MCP_SERVERS=false`: the connectors of your claude.ai account no
  longer mix into Hokma. MCP servers you approved in Hokma or added yourself with `claude mcp add` keep working.
- Skills and agents of the working folder work again. The same `--setting-sources user` flag hid `.claude/skills` and
  `.claude/agents`: a skill with a SKILL.md was not seen, `--agent <name>` answered "not found" and an agent could not
  dispatch to another one (proven with the real command: "Agent type 'helper' not found"). On every launch Hokma now
  copies your active skills and agents into the user source inside its protected config folder (`skills/`,
  `agents/`), and removes what you deleted or turned off. Only the safe frontmatter keys cross (name, description,
  tools, model, color; for skills also when_to_use and the invocation switches): a file the agent wrote cannot bring
  hooks, a permission mode or MCP servers with it. Links and hard links are never read. A skill or agent you put in
  the user source by hand is not touched. `project` is still not in `--setting-sources`.
- The text handed to the engine has a cap: the `@file` imports together (60,000 characters) and the whole text
  (150,000), so a CLAUDE.md with many large imports cannot produce a multi-megabyte prompt. A named pipe called
  CLAUDE.md or HOKMA.md no longer hangs the start (files open without blocking). The instructions file is now private
  (0600, folder 0700).

## 0.0.20

Hokma can be used in the browser as an alternative to the app.

- The browser screen that sent you to the app now also has "Use Hokma here in the browser". It opens the panel in your
  default browser with a valid session, with the same safety as shutting down from that screen (a single-use code,
  nobody inside, one call every 30 seconds).
- In the app, Settings > General has "Open in the browser" and the preference "Always open Hokma in the browser". With
  it on, the Hokma icon opens the browser instead of the app window; `hokma start` always opens the browser. The
  session is never put in a file: the supervisor makes a new one-time code and the browser enters with it.

Plugins are really installed now. In 0.0.19 caveman, claude-mem and cmem-pro showed Error "The plugin files are not on
the disk": Hokma only wrote them to its list and nothing ever downloaded them.

- Installing a plugin runs Claude Code itself with Hokma's own config folder and the same filtered environment the
  engines get: `claude plugin marketplace add` (only when that marketplace is not known yet) and
  `claude plugin install <plugin>@<marketplace>`. No shell, arguments checked first, a 5 minute limit, and what
  Claude Code printed goes to Hokma's log (logs/engine.log). Uninstall runs `claude plugin uninstall`; removing a
  marketplace uninstalls its plugins and forgets it in Claude Code too.
- The result is confirmed in plugins/installed_plugins.json. If it fails (no network, plugin not found, timeout) the
  card shows Error with the real reason and a Retry button that installs again. A plugin that is on but not installed
  yet shows "To install" with the same button; an install in progress shows "Installing".
- On the first start of 0.0.20 every plugin you approved that is on in your list without files is installed for real,
  in the background and only once, with a line per plugin in the log. Entries that only appeared in Claude's own
  settings without your approval are not downloaded.
- Plugins work with Claude Code only. If your default engine is Codex, Gemini or an API connection, the card says
  "Claude Code only" and never reads Active.
- claude-mem needs its worker and its hooks: when the files are there but the worker does not answer (default port
  37777) or hooks/hooks.json is missing, the card says "Check" with the reason instead of Active.

The agent can read Hokma's own files.

- Reading is allowed in Hokma's data folder and its claude-config (plugins, installed_plugins.json, settings, logs):
  `ls`, `cat`, `grep`, `find`, `tail` and the Read, Grep and Glob tools. This lets the chat check things like whether
  claude-mem is installed.
- Still hidden (deny by default): only a list of known folders and files can be read inside the data folder (claude-config,
  logs, runtime, kit reports and similar). Credentials and tokens (`.credentials.json`, `.claude.json` and
  its backups, `extensions.json` (it can hold server environment values), `database.json`, `identity.key`, keys, the Codex and ACP sign-in folders), the database, its backups, the
  trash, the control channel and the lock file, and anything new that is not on the list, are refused. A search that
  would walk into them (`grep -r` over the data folder or claude-config, `cat claude-config/.*`, brace or variable
  tricks, `Get-ChildItem | Get-Content`) is refused too; name a subfolder such as plugins.
- Writing, deleting and moving there is still blocked, and the message now says the agent can read but that the owner
  changes Hokma's settings, plugins and data from Settings. The permission rule that denied any `Bash` command naming
  the data folder is gone; the hook decides.
- Hardened after QA: the database and the credentials can no longer be reached with a relative path after `cd`, with a
  recursive search over a folder that holds the data folder (`grep -r`, `rg`, `find`, `ls -R`, `tar`, `cp -r`, `zip` on
  `~`, `~/.local/share` or `%LOCALAPPDATA%`, unless it excludes the data folder), or through a link in the working
  folder. Every path is judged by its real location from the folder the line is in at that point. The conversation
  transcripts (`claude-config/projects`) and the guard log are no longer readable. The browser routes
  (`/api/system/browser`, `browser-pref`) are as untouchable for the agent as the shutdown, and opening the browser
  waits for running turns even with a session. The supervisor no longer restarts the engine twice when there was none.

Agents and skills made from the chat show up at once.

- New tools in Hokma's MCP: `agent_save` creates an agent (name, role, model, tools) with the same logic as the Create
  agent button, or edits one you created, and `skill_save` writes a skill to `.claude/skills/<name>/SKILL.md` in the
  working folder. The agent is on unless the chat is told to leave it off, and appears in Settings > Agents without
  restarting Hokma. The kit's own agents are not rewritten by the tool.
- An agent file written straight into `agents/` (by the chat, an editor or by hand) is picked up when the panel asks
  for the list: it is added, loaded and turned on like the ones made with the button. The Agents screen refreshes
  by itself every few seconds.
- Tests prove that no lock (guard.py, hardblock.py) stops writing agents, skills or the project instructions file
  (CLAUDE.md, HOKMA.md) in the working folder, with POSIX and Windows paths; the settings and the data folder stay
  locked.

## 0.0.19

Plugins by link: you see what got installed, whether it is on, and each repository appears once.

- Adding a repository by its address now looks at what it is. A marketplace with one plugin installs that plugin
  right away; one with several shows its plugins with an Install button; a repository that is a plugin on its own
  is installed. If the repository is neither, Hokma says so and saves nothing.
- Settings > Extensions > Plugins starts with "Installed": every plugin shows Active, Off or Error (with the
  reason), and a switch. The state comes from what the engine really has on disk, not only from your saved list.
  A plugin that is on but not unpacked yet says "To install" and is unpacked the next time you open a conversation.
- One repository is one marketplace, however it was written (owner/repo or a GitHub link) and whatever name it
  came with. The duplicates already saved, like claude-mem twice, are merged when you open the panel. Every
  marketplace has a Remove button (it also removes the plugins installed from it) and a button to see its plugins.
- In the plugin list of every marketplace each plugin has Install or Uninstall in that same menu (Uninstall asks
  first), and in "Installed" each plugin has Uninstall next to its switch. A plugin added by link ends installed
  and on.
- New quick command /mcp in the chat: it opens Hokma's own panel (not the interactive /mcp of Claude Code) with every
  remote and local MCP server and its state (Connected, Needs sign-in, Error with the reason). Connect or Reconnect
  starts Hokma's own sign-in, Revoke removes the access, and a link goes to Settings > Extensions > MCP. The text
  is never sent to the engine, so it works the same with Claude Code, Codex, Gemini and the API. The panel and
  Settings share one sign-in code and one extensions API.
- Windows installer, from Nathaly's real logs: a second Hokma-Setup now says an installation is already in progress and
  does not start. Downloads of uv, Git and Claude Code force TLS 1.2, give up only when no data arrives for 45 seconds
  (a slow but alive download is never cut), retry 3 times with a wait, and say clearly when the retries run out. The
  setup window shows the last real line, such as the MB downloaded or the package uv is fetching, instead of staying
  on "Downloading uv".
- It does not depend on the engine you use: the screen reads Hokma's own files, the same for Claude Code, Codex,
  Gemini and the API. Only Claude Code unpacks plugins today.

## 0.0.18

The Windows installer works when it is started from PowerShell 7.

- The installer could stop with "Get-FileHash is not recognized" when the computer had PowerShell 7 open. The
  installer now starts Windows PowerShell with its own modules, and it calculates SHA256 without that cmdlet.

## 0.0.17

The Windows installer builds again.

- The 0.0.16 Windows installer could not be built because of a wrong type name in the installer script. It is
  fixed, and every push now compiles the installer script on Windows before anything is published.

## 0.0.16

Updating from the panel on Windows brings Hokma back by itself again, with no window left behind, the Hokma
window only opens web and email links, and remote MCP servers only show Connected when they really answer.

- After an update, Hokma starts again with no window at all. Until now an empty black window could appear on
  Windows and the panel did not come back; the only way out was to restart the computer.
- The updater starts Hokma on its own, so nothing that ends with the update takes it down, and it checks that the
  panel answers. If it does not, it tries again (three times in all); when it still cannot, the panel says that
  Hokma was updated but did not open by itself, and the reason is kept for support.
- Every step of that start is written to the update log (`logs/updater.log`): what was started, its process
  number, how it ended and whether the panel answered.
- The update from 0.0.15 to 0.0.16 still runs the 0.0.15 updater: if the empty window shows up one last time, it
  closes by itself in a few seconds and Hokma keeps running.
- The Hokma window only sends links to web pages (http, https) and email addresses (mailto) to your browser or
  mail app. Any other kind of link, such as one to a file on your computer, is ignored, so a link in an answer can
  never open a file or start a program.
- The Hokma window for Windows and Mac builds again. The 0.0.15 installers could not be built because of an error
  in how the window reads its own state; it is fixed, and every change to the window is now compiled and tested
  on Windows and Mac before a release is published.
- Settings > Extensions > MCP: every remote server has Remove, Revoke and Edit URL. Remove asks first, revokes
  the access and stops offering the server to every engine; Edit URL checks the new address and starts without
  the old sign-in.
- Before an address is saved, Hokma asks it to start an MCP session. Only a real MCP answer, or a request to sign
  in, is accepted; a web page (for example https://lauz.io/app/mcp instead of https://mcp.lauz.io/mcp), a redirect
  or an error is refused with the reason, and nothing is saved.
- A server shows Connected only when it answered as an MCP server at its current address: open, or with a valid
  sign-in. A server that 0.0.15 marked Connected by mistake now shows the error with its reason, and is not handed
  to any engine until its address is fixed.
- Adding a server with a name already in the list says the name is taken, instead of asking for a name.
- Servers that Hokma 0.0.10 to 0.0.12 also registered in Claude Code's own settings are removed from there when
  Hokma starts, so Claude Code always uses the address and sign-in you see in the panel.

## 0.0.15

Connect an MCP server from the panel and sign in with the browser, whatever engine you use. Hokma also gets a
one-click installer and its own window on Windows and Mac.

- Settings > Extensions > MCP: add a server with a name and its address. If it asks for a sign-in, Connect opens your
  browser on the provider's page; when you accept, the tab says "Connected, you can close this tab" and the panel
  turns to Connected by itself. No terminal, no pasted address, and no Claude window opens when you use ChatGPT
  (Codex) or Gemini. Revoke forgets the access.
- Hokma signs in by itself (OAuth 2.1): it finds the authorization server from the MCP address, registers itself,
  uses PKCE and comes back to its own server on this computer with a one-use code that expires in ten minutes.
  Tested against Lauz (https://mcp.lauz.io/mcp).
- The access and refresh tokens live only in the system credential store (Windows Credential Manager, macOS
  Keychain, Secret Service on Linux), never in the database, the logs or a settings file, and are renewed before
  they end.
- Every engine gets the connected servers: Claude Code through a header helper that reads the store (the MCP file
  holds no token), Codex through its own process environment (hidden from the commands the agent runs), Gemini
  through a header when the session starts, and API key engines through Hokma's own MCP client. A server that still
  needs a sign-in is not passed to any engine, so none of them starts its own sign-in.
- Replaces the `claude mcp login` flow and the "paste the final address" window of 0.0.10 to 0.0.14. Servers added
  back then show Needs to connect once: press Connect.
- Windows: `Hokma-Setup.exe`, an Inno Setup installer. Double click, no terminal and no administrator rights; it
  installs Hokma for the current user and opens the Hokma window when it ends.
- Mac: `Hokma.dmg` with the `Hokma.app` window; on its first start it installs the engine from the package it
  carries.
- The Hokma window is a Tauri app that starts the engine, waits for it and shows the panel. It cleans its cache
  whenever the engine version changes, without losing the panel's saved settings, and updates Hokma with the same
  detached updater as the panel's Update button.
- The installers are built by the `release-installers.yml` workflow when a release tag is pushed; it reads the
  version from `backend/hokma/__init__.py` and refuses a tag that does not match it.

## 0.0.14

Updating from the panel works on Windows.

- The Update button no longer updates inside the running server. Hokma starts a separate updater that lives outside
  its own folders (the shared Python of the data folder and a temporary copy of the update code), shuts itself down
  the same way Shut down Hokma does, and the updater closes whatever was left running from Hokma's folders, updates
  and opens Hokma again. Before, the server kept its own files open and Windows refused to replace them
  (`PermissionError [WinError 5]` on a `.pyd` of the old version).
- While it updates, the panel says "Updating Hokma, it will restart by itself" and reconnects on its own when Hokma
  is back, with the same session. If the update fails, Hokma comes back on the previous version and the panel shows
  the reason in plain words with a Retry button; the technical detail goes to `logs/updater.log` in the data folder.
- `hokma update` from PowerShell uses the same updater when it is run by Hokma's own command, and says where the
  result will be written.

## 0.0.13

Pictures reach every engine, plugins you install stay, and the panel menu fits small screens.

- Pictures in chat with engines other than Claude Code. With an API key engine (Anthropic or OpenAI compatible) the
  picture now travels to the model with the message. Before, only Claude Code got it: the other engines kept the
  text and dropped the picture, so the model answered that it had no way to read images. Engines that cannot take a
  picture in the message (Codex, Gemini) get it as a file in the project folder, named in the message, so they can
  open it with their own tools.
- Plugins and marketplaces installed from inside Claude Code (`/plugin install`, `/plugin marketplace add`) are no
  longer lost when Hokma starts Claude or updates: they are merged with the student's extensions instead of being
  replaced. Permissions, sandbox and hooks are still always imposed by Hokma.
- The panel page is served with `Cache-Control: no-store` (hashed assets stay cached), and a tab that sees the
  engine come back on another version reloads, so an update no longer leaves a blank page.
- The left menu fits any window height (it compacts instead of cutting items) and the New conversation entry shows
  the real shortcut instead of a fixed label.

## 0.0.12

Updating on Windows no longer fails when a file is in use or the working folder is synced.

- `hokma update` refuses, with a plain message, to rebuild the slot that its own process is running from, and waits
  and retries when a file of the old slot is locked, instead of ending in `PermissionError [WinError 32]`.
- Writing a kit file retries with a new temporary name when OneDrive, an antivirus or the indexer touches the file
  or the folder at the same instant.

## 0.0.11

Settings > Extensions is tidy again, and installing a plugin takes one click.

- Two tabs, Plugins and MCP, in the same glass style as the rest of the panel. Hokma remembers the tab you chose in
  this browser. Plugins holds the marketplace, installed plugins and "Add by link"; MCP holds remote servers
  (Authorize and Revoke), local servers and agent requests for MCP servers.
- The Anthropic marketplace with its search box is always visible in Plugins; no button to open it first.
- Not installed: one Install button. It adds the marketplace to your list when needed, asks for your confirmation
  once, and the plugin ends up installed and on. Installed: On/Off switch and Uninstall (also asks first).
- New `POST /api/extensions/uninstall`, with the same confirmation and the same recorded approval as every change.

## 0.0.10

Add and authorize a remote MCP server (for example Lauz) without leaving Hokma.

- Settings > Extensions > Remote MCP servers: type a name and an https address and press Add. The server appears as
  "Needs authorization".
- Authorize opens a window with a sign-in link. Sign in, accept, copy the full address of the final tab (it does not
  load, that is expected), paste it and press Connect. Claude Code keeps and refreshes the token in Hokma's own
  folder; Hokma never reads it, stores it or writes it to logs.
- States: Needs authorization, Connected, Error (with Retry). Revoke clears the access and keeps the server listed.
- The left menu now has a collapse button next to the logo (Ctrl+B also works); the choice is remembered.

## 0.0.9

Hokma works with any model, keeps its protections with every engine, and the tools it promised now exist.

- Connect the AI you already have. Engines: Claude Code (still the recommended one), Codex with a ChatGPT account or
  an OpenAI key, Gemini with a Google account (free quota) or a key, and a direct API key for OpenAI, Anthropic,
  Google, OpenRouter, DeepSeek, Ollama, LM Studio or any OpenAI compatible address. Nothing is required: you can
  choose "later" and the panel opens complete. Connections are listed, tested with a real short turn, renamed,
  made default and removed (API under `/api/engines`). Keys live only in the secure store of your computer.
- Levels: Fast, Balanced and Deep for every connection, each mapped to a model you can change. A conversation can
  change engine; the new engine receives the last 20 messages.
- Your Claude outside Hokma: Hokma can reuse the access you already have (variables of your Claude settings,
  gateways, keys). It shows names and the host, never a secret value. Secrets stay in the secure store and reach
  Claude Code through `apiKeyHelper`, not through the environment of the agent's commands.
- Region blocks are explained, not worked around. When a provider refuses the location Hokma sees, the panel says so
  and offers to connect another engine.
- The protections are the same with every engine. A broker inside Hokma checks every command, file change, fetch and
  MCP call of Codex, Gemini and the direct engine with the same rules as the Claude Code hooks (delete, truncate,
  Hokma's own folders, force push, outside the work folder, secrets, real money). It denies unknown tools. In
  "automatic" mode the engine's own approvals stay on and Hokma answers after the broker.
- Engine processes receive an allow listed environment: no provider keys of other connections, no market keys, no
  Hokma token.
- The Hokma tools are real. `task_*`, `project_*`, `journal_*`, `ips_read`, `decision_propose`, `decision_list`,
  `schedule_create`, `schedule_list`, `extension_request`, `agents_list` and `bug_*` run on the same rules the
  panel shows, with Claude Code, Codex, Gemini and the direct engine. Decisions, routines and extensions wait for
  you. `agents/hokma.md`, `HOKMA.md`, Hugo and Axel stop naming robot and data tools that have no module yet.
- Database: migration 0006 adds `engine_connections` and `conversations.connection_id`. Nothing is removed. If you
  had Claude connected, it becomes your default connection and your conversations keep their history and resume.

## 0.0.8

Fixes reported by the community.

- A work folder on another drive (for example `D:`) is no longer blocked by the protection of Hokma's own folders on
  `C:`. The guard compares drive letters when the path comparison cannot decide: two different drives never nest, so
  Read and Edit work in `D:`. Anything ambiguous (mixed absolute and relative paths, a path with no drive) stays
  protected, and aliases and `subst` drives are still caught by the realpath and identity checks.
- The Hokma agent no longer promises tools that do not exist (`agents_list`, the task, journal, decision, schedule and
  IPS tools). `agents/hokma.md` and `HOKMA.md` tell it to read `agents/*.md` and the agents table, and to keep tasks,
  journal and decisions as Markdown notes in the fund folder until the real tools arrive. Only `trash_move` exists.
  The update brings the new text to an existing fund when you never edited those two files; if you did, your file
  stays and the new text is written beside it as `<name>.hokma-new`.
- When the Claude sign-in fails, the panel shows what `claude auth login` actually printed (the last lines, without
  terminal codes, link parameters or token-like strings) in Spanish or English, instead of staying silent.
- `Instalar-Hokma.cmd` no longer stops when Claude Code is missing. It installs Hokma, opens it, and then recommends
  Claude Code for chatting, which you can install later, like `install.ps1` and `install.sh` already did.

## 0.0.7

New conversation means a new conversation, one per browser tab, and a new conversation starts in General.

- New conversation opens a clean conversation in its own tab of the panel. The one you had stays where it was, with
  its history. The Chat entry of the menu goes back to the chat tab you used last.
- Every conversation has an address, `#/chat/<number>`, and New conversation is `#/chat/new`. New conversation and the
  rows of the list are real links: the wheel, Ctrl+click or Cmd+click open them in another browser tab. In Firefox and
  in private mode Hokma does not remember the session, so the new tab asks you to enter with the Hokma icon.
- Each browser tab keeps its own panel tabs and survives F5 without touching the others. The menu, the right panel
  and the terminal stay shared.
- The shortcut for a new conversation is Ctrl+Shift+O (Cmd+Shift+O on macOS). Ctrl+N belongs to the browser.
- A new conversation is General (no project, your working folder) and never inherits the last project you used. A
  picker above the first message lets you choose General or a project. Conversations you already had keep following
  the active project, as before.
- The projects panel has a General entry. Choosing it leaves no active project: the terminal and the conversations that
  follow the active project work in your working folder.
- Database: migration 0005 adds `conversations.project_mode` and `profile.no_active_project`. It changes no row.

## 0.0.6

Hokma works without asking, keeps a way back for everything it touches, updates from a button, and the chart gets its
prices over a live connection.

- One shortcut: Hokma. The Shut down Hokma and Restart Hokma shortcuts are removed on install, reinstall and update, and
  a Shut down Hokma button sits below Settings in the panel (it asks first and leaves a "Hokma is shut down" screen in
  every open tab). The entry screen has the same button for a browser without a session.
- Permissions: a "Do everything without asking" mode. Seven protections stay on in both modes with no switch:
  deleting, emptying files, Hokma's own data, force push, writing outside the working folder, stored secrets and real
  money orders. A refusal is logged and shown in the app.
- Trash and restore points: agents move files to a trash instead of deleting them, and the owner restores, deletes
  for good or empties it from Settings. Before each turn in the no-questions mode Hokma takes a restore point, so what
  the protections cannot see can still be brought back.
- Updates: Check for updates is always visible in News. Updating shows the real stage, then Hokma restarts itself and
  the open tabs reload on the new version. If it is not running under its supervisor, the app says to restart it.
  The supervisor restarts a crashed engine with growing waits and stops after repeated crashes, writing the reason to
  a log.
- Connections: one screen, `#/connections`, holds every data connection, with one card per provider, its state, its
  data type (live or delayed), the symbols in use, an on/off switch, "Test connection" and "Remove key". Keys live in
  the system credential store, never in a file, a log or the panel. Providers of the same asset class are ordered by
  priority. Nothing about providers or keys is left in Settings, first run, chat or the command line.
- Live prices: the chart receives bars and the last price over `WS /ws/market` instead of polling. Providers:
  Coinbase (crypto, no key), Alpaca (US stocks and ETFs), Finnhub (US stocks, forex, crypto), Databento and Massive
  (CME futures), each with the data state it declares. A symbol with no connected provider is served by a delayed
  fallback, labelled "Delayed", with a link to Connections.
- SiomTrading Futures: a futures provider with its own stream. The student pastes an access token on its card; the
  token travels only in the first message of the connection. It reconnects after a drop, stops with a clear message
  when the token is invalid, revoked or used from another device, follows contract rollovers, and shows the data type
  the server announces. It is tested against a fake server; the public address of the stream is set in
  `backend/hokma/market/providers.json`.
- Database: a migration adds the permission mode, the trash and the restore points; databases from 0.0.5 migrate on
  the first start.
- Session: the page no longer keeps the session token in the browser profile (only in the tab). The calls only the
  owner makes (permission mode, Trash, restore points) also need a confirmation the open tab registers once, held in
  memory by the page and the engine; a token read from disk is not enough. The protections also refuse reading the
  browser profiles and other processes' memory, environment and command line, renaming or linking `.git`, `.claude`
  and `.hokma`, and Git commands that delete refs or set a program to run.

## 0.0.5

The dashboard is now the full Hokma app, in a glass design with dark and light themes, in Spanish and English.

- Database: the app keeps its state in SQLite (`hokma.db` in the protected data folder) with versioned migrations, and
  can move to PostgreSQL and back with row counts verified. `owner.json` from 0.0.4 is imported on the first start.
- First run in five steps: owner and fund names, working folder, Claude connection, database and a final review.
- Chat: streaming conversations with the student's own `claude`, permission prompts, image and file attachments,
  voice notes transcribed locally, slash commands, projects, archive and unarchive, and a history that restores
  attachments and tool lines. A running turn keeps its text when the connection drops and comes back.
- Projects: create, switch and drop files into the active project. The active project lives in the database.
- Agents: list, create, edit, switch model and turn on or off. Choosing Opus asks for confirmation, and nothing
  uses Opus by default. A bar shows the weekly usage limit and turns orange above 80 percent.
- Routines: scheduled runs of an agent, created from the panel with human confirmation recorded in approvals.
- Chart: market charts from a public data source, fetched by the backend, with a question box that opens a chat
  with the chart image attached.
- Integrated terminal: a real pseudo-terminal per tab, protected by the session token.
- Learn, extensions, status and settings screens.
- Onboarding progress (first conversation, first project, first image) is stored in the database.
- One command runs every end-to-end suite: `npm run e2e` in `dashboard/`.
- Message catalogs for the dashboard live in `dashboard/src/i18n/messages/`.

## 0.0.4

- Updates work without a GitHub account; the repository is public. A GitHub login found on the PC is optional and a rejected one is ignored.

## 0.0.3

- Removed: license step from first run. The first start asks the owner name and the fund name, nothing else.

## 0.0.2

- The owner and the fund have names. The first start in a terminal asks for the owner name and the fund name
  (a license line says coming soon); the new command owner asks again. Answers are stored in owner.json in the
  protected data folder, never in the working folder. Without answers the agents say the owner and the fund.
- Kit sync fills the name markers before it compares files: untouched files are replaced with the filled
  version (including the first HOKMA.md with raw markers), files the owner edited stay and the new version
  is written beside them with the hokma-new suffix.
- Kit text calls the user the owner; the three messages that used the old word now speak to you.
- The kit brings docs/learn/README.md and HOKMA.md has no leftover notes.

## 0.0.1

- English-only code, comments and docs, checked in CI.
- Student-facing text moved to message catalogs (`backend/hokma/catalog`, `installer/messages`), Spanish by
  default and English available (`HOKMA_LANG`, `--lang`); docs folders renamed to English.

- Repository skeleton: FastAPI backend with `/health` and echo `/rpc`, empty Hokma dashboard,
  `hokma` CLI (start, doctor, version).
- Installer for macOS, Linux and Windows with sha256-pinned uv (`installer/lock.json`) and
  uninstallers; extended `hokma doctor`; installer tests; CI checks that `dashboard/dist` matches a fresh build.
- Security: runtime and Claude config live outside the working folder; generated `settings.json`
  denies Edit/Write/Bash on them; `hokma doctor` fails if they are inside the working folder.
- Security hardening: Claude sandbox (denyWrite), fail-closed PreToolUse path guard, settings.json
  regenerated at every Claude launch, sha256 manifest of app/ checked at start and by doctor.
- hokma update (blue-green runtime, sha256 + manifest checks, atomic switch, rollback), student extensions file that cannot disable the locks, kit updates that never overwrite student edits.
- Windows installer: `hokma.cmd` written as UTF-8 (supports accents and enye in user names); git calls
  no longer abort under PowerShell 5.1 on CRLF warnings.
