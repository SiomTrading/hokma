-- 1.8.23 (task 3799, SPEC-044): the switch of the owner, per strategy version and account of a desk: "this strategy runs live on this account". One row per triple (desk, registry id, account):
-- the key is the idempotence (turning it on twice is one row). state is what the owner asked and what the server could keep: running, stopped, or error (a restart could not hook it up again;
-- error_detail says why and nothing is sent). The engine that decides at each closed bar and sends through the one door of the orders is the one of 1.8.19 (live_strategy_runs, its cursor
-- of bars): this table does not decide anything and does not copy orders. The agents have no write on it: only the owner, through the screen.
-- Additive: one table. The way back is dropping it (nothing else reads it).

-- @engine: all

CREATE TABLE desk_strategy_runs (
  desk_id        INTEGER NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
  registry_id    TEXT    NOT NULL REFERENCES user_rule_versions(registry_id) ON DELETE RESTRICT,
  account_id     INTEGER NOT NULL REFERENCES broker_accounts(id) ON DELETE RESTRICT,
  state          TEXT    NOT NULL DEFAULT 'stopped' CHECK (state IN ('running','stopped','error')),
  started_at     {TS},
  started_by     TEXT    NOT NULL DEFAULT 'owner' CHECK (started_by IN ('owner','resume')),
  stopped_at     {TS},
  stopped_reason TEXT,
  error_detail   TEXT,
  PRIMARY KEY (desk_id, registry_id, account_id)
);
CREATE INDEX idx_desk_strategy_runs_state ON desk_strategy_runs (state);
