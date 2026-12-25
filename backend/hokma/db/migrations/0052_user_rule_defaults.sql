-- 1.8.28 (bug 1359, SPEC-050 part A): the symbol and the contracts that each version of a strategy is turned on with. They are data of the version, never code of the strategy, so they
-- do not change its sha256. fixed_size_in_code marks the versions that were written before the rule, with their contracts or the value of a point in the code: they only run with their own
-- symbol and contracts. The data step of this version fills the three columns of the versions that exist. Additive: three columns; the way back is leaving them unused.

-- @engine: all

ALTER TABLE user_rule_versions ADD COLUMN default_symbol TEXT CHECK (default_symbol IS NULL OR length(default_symbol) BETWEEN 1 AND 12);
ALTER TABLE user_rule_versions ADD COLUMN default_contracts INTEGER CHECK (default_contracts IS NULL OR default_contracts >= 1);
ALTER TABLE user_rule_versions ADD COLUMN fixed_size_in_code INTEGER NOT NULL DEFAULT 0 CHECK (fixed_size_in_code IN (0, 1));
