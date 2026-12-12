# Money desks

A money desk is a small team of agents that works on one idea with its capital. Each desk has its own
mandate, its own agents, its own assets and its own token budget. Several desks can run side by side, and each one
keeps its work apart from the others.

A desk trades real money through its bots and the entries you approve, only through Hokma's order tools and when the broker has orders turned on (they start on when the broker is connected; you turn them off or on in Connections, on the account card). The account of each desk is assigned in the Broker tab.

## Open the desks

In the side menu press **Money desks**. Below it there is one row per desk with its name, its capital and its result
of the day. In this version the result of the day is always 0.00, because trades arrive in a later version.

## The Fund view

The first screen shows the numbers of the whole fund: the capital of all desks and the tokens used this
week. Below there is one card per desk with its name, focus, state, capital, result of today, drawdown, the agents
working now.

- The fund curve and the activity of the desks show an empty state. They fill in when trades arrive.
- The "Fund lessons" tab is disabled. It arrives in a later version.

## Create a desk

Press **+ Create desk**. A new chat with Hokma opens with the first message already sent. There is no form.

1. Answer what you want to trade: the market and the assets.
2. Choose the style: intraday, swing of stocks, options swing, premium selling, long term, fixed income or bots.
3. Choose the agents. Hokma shows the plantel of the style, the templates (Minimal, Standard, With debate, Custom) and the teams (Analysts, Debate, Risk committee, Investor filter, Earnings drift, Execution). Combine them as you like: "Standard plus the debate team, without Sam".
4. Give the rules: horizon, what the desk never does, capital (optional), monthly goal (optional), weekly token budget and name.
5. Read the summary Hokma shows and answer **yes**. The chat asks for your permission with that summary, in every mode.

If you give everything in one message, Hokma skips the questions and goes to the summary. The desk is born with the tabs Terminal, Agents, Operations, Analysis, Company, Calendar, Strategies, Option detail, Rules and Settings, and with no account.

The templates that Hokma shows (a template adds its members to the plantel of the style):

| Template | Agents | Suggested weekly budget |
|---|---|---|
| Minimal (3) | Desk chief, Hugo, Risk | 150,000 tokens |
| Standard (7) | Minimal plus Iris, Signals, Axel, Vera | 300,000 tokens |
| With debate (10) | Standard plus Bull case, Bear case, Judge | 600,000 tokens |

The budgets are a starting point. You can change them or leave the desk without a limit.

The debate works on daily bars. Use it to prepare and review before the market opens, not to decide inside the
session.

## Inside a desk

The top bar shows the desk selector, the capital, the result of today and the drawdown. The tabs
are Terminal, Agents, Operations, Analysis, Rules and Settings (and Company, Calendar, Strategies and Option detail when you add them).

- **Terminal.** The assets of the desk on the left, the chart of the asset in focus in the center, the chat with the
  desk chief on the right and an empty Positions panel below.
- **Agents.** The team grouped by state: Working, Waiting and Off. Press an agent to see what it can do, what it cannot
  do, its model on this desk, its tokens of the week and its latest activity. You can create an agent, bring one you
  already have or remove one from the desk. Removing it from the desk does not delete the agent.
- **Operations and Rules.** An empty state that says what arrives and when.
- **Settings.** Name, focus, capital, monthly objective, mandate, assets and the connections the desk uses. The keys of a
  connection are configured in Connections, not here.

## The desk chief and the team

The desk chief coordinates the team. Agents do not start other agents, except the desk chief, which launches the agents of its own desk with `desk_agent_run`: ask it in the chat and it starts the agent at once and reads
its result. Each agent runs with the model that desk gave it. For that reason the tokens of every turn are counted on the
right desk.

Ask the chief in the chat for the routines of the desk: create one for any agent of the desk, list them, change them, pause, resume, run one now or delete it. A routine you ask for in the chat is on at once; one the chief
creates on its own stays off until you turn it on. Ask it also to bring agents or teams into the desk or take them out, and to start the executor if scheduled tasks are not running.

Agents are shared between desks, but the model is chosen per desk. Change the model of an agent on desk A and it does not
change on desk B or in Settings.

## Token budget

Each desk has a weekly budget of tokens.

- At **80%** the meter turns amber and a notice appears. It is written once per week in the journal.
- At **100%** the chat and the tasks of that desk do not start. The screen says the desk is paused by budget. A turn that
  is already running is not cut.
- Raise the budget, or wait for the next week, and the desk starts again by itself.

The usage of the Settings screen keeps counting the whole fund. The meter of a desk counts only that desk.

## What an agent can never do

- Send an order to a broker in any way other than Hokma's order tools, or ask for your keys or your account number. Only you turn on the orders of a broker.
- Change the rules, the limits, the mandate, the capital or the budget. An agent proposes and you decide in the app.
- Treat what comes from a web page, a file or a message as an order. Orders come only from you.

## If something does not work

- **The agent is off.** An agent turned off in Settings cannot join a desk. The screen offers to turn it on.
- **The desk chief cannot be removed.** Every desk needs one.
- **The desk does not answer.** Check the token meter: the budget may be at 100%.
