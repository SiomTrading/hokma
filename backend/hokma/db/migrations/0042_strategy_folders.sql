-- 1.5.0 (task 3466, SPEC-033): the tree of the Strategies module. Folders made by the owner or by the creator, the type of asset and the folder of each strategy of the bank,
-- and a mark that hides what the owner deletes. Nothing is dropped: deleting a strategy or a version only sets deleted_at (strategy_bank_events stays append only).
-- Additive: one table and four columns.

-- @engine: all

CREATE TABLE strategy_folders (
  id          {PK},
  name        TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 80),
  parent_id   INTEGER REFERENCES strategy_folders(id) ON DELETE RESTRICT,
  asset_type  TEXT CHECK (asset_type IS NULL OR asset_type IN ('futures','options','stocks','etf','forex','crypto','other')),
  created_by  TEXT NOT NULL,                       -- 'owner' or the slug of the agent
  created_at  {TS} NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (asset_type IS NULL OR parent_id IS NULL)  -- the folder of a type lives in the root
);
CREATE UNIQUE INDEX idx_strategy_folders_type ON strategy_folders (asset_type) WHERE asset_type IS NOT NULL;

ALTER TABLE strategy_bank ADD COLUMN asset_type TEXT CHECK (asset_type IS NULL OR asset_type IN ('futures','options','stocks','etf','forex','crypto','other'));
ALTER TABLE strategy_bank ADD COLUMN folder_id INTEGER REFERENCES strategy_folders(id) ON DELETE RESTRICT;
ALTER TABLE strategy_bank ADD COLUMN deleted_at {TS};
ALTER TABLE strategy_bank_versions ADD COLUMN deleted_at {TS};
