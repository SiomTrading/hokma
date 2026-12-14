-- 1.8.19 (task 3784): the strategies a desk runs live. The owner says in the chat "put strategy X live in desk Y with account Sim101" and the row says it is on until he says
-- "stop it". The chat tools live in another process than the server, so the wish is a row: the server reads it every few seconds, and at each closed bar it decides and sends
-- the entry through the one door of the orders (hokma.exec.submit). last_bar_at is the bar already handled: a restart never repeats it. Nothing else is kept: no copy of the orders.
-- Additive: one table. The way back is dropping it (nothing else reads it).

-- @engine: all

CREATE TABLE live_strategy_runs (
  id            {PK},
  desk_id       INTEGER NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
  account_id    INTEGER NOT NULL REFERENCES broker_accounts(id) ON DELETE RESTRICT,
  strategy_id   TEXT NOT NULL CHECK (length(strategy_id) BETWEEN 1 AND 80),
  contract_id   TEXT NOT NULL CHECK (length(contract_id) BETWEEN 3 AND 80),
  bar           TEXT NOT NULL CHECK (length(bar) BETWEEN 2 AND 8),
  params_json   TEXT NOT NULL DEFAULT '{}',
  status        TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','stopped')),
  last_bar_at   TEXT,
  last_event    TEXT,
  last_event_at TEXT,
  orders_sent   INTEGER NOT NULL DEFAULT 0 CHECK (orders_sent >= 0),
  started_by    TEXT,
  started_at    {TS} NOT NULL DEFAULT CURRENT_TIMESTAMP,
  stopped_at    {TS}
);
CREATE INDEX idx_live_strategy_runs_status ON live_strategy_runs (status, desk_id);
CREATE UNIQUE INDEX idx_live_strategy_runs_one ON live_strategy_runs (desk_id, strategy_id) WHERE status = 'running';   -- one run of a strategy per desk, even if two chats ask at once
