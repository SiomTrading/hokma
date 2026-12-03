-- 1.5.0 (task 3466, SPEC-033, decision of the owner 2-dec): the real link between a desk and the strategies it uses. The owner picks, in the desk, one or many strategies by
-- the exact version of the Strategies module (the registry id of the version, never free text) and turns them on or off there. The tree shows "Encendida" and refuses to delete
-- a version from this table. desk_strategy_accounts.strategy_key stays what it was: the slot of an account of the desk ('principal'), not a strategy.
-- The old links in free text are carried over as well as they can be: a strategy_key that is the registry id of a version becomes a link; any other key stays as it was and breaks nothing.
-- Additive: one table. The way back is dropping it (nothing else reads it). The agents have no write on it: only the owner, through the screen.

-- @engine: all

CREATE TABLE desk_strategy_versions (
  desk_id     INTEGER NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
  registry_id TEXT NOT NULL REFERENCES user_rule_versions(registry_id) ON DELETE RESTRICT,
  added_at    {TS} NOT NULL DEFAULT CURRENT_TIMESTAMP,
  added_by    TEXT NOT NULL DEFAULT 'owner' CHECK (added_by IN ('owner','migration')),
  PRIMARY KEY (desk_id, registry_id)
);
CREATE INDEX idx_desk_strategy_versions_registry ON desk_strategy_versions (registry_id, desk_id);

INSERT INTO desk_strategy_versions (desk_id, registry_id, added_by)
  SELECT DISTINCT a.desk_id, a.strategy_key, 'migration' FROM desk_strategy_accounts a WHERE a.strategy_key IN (SELECT registry_id FROM user_rule_versions);
