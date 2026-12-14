-- 1.8.18 (task 3785): Hokma operates alone. A desk the owner had put in level 2 ("Ask for my approval on every order") goes to level 1, so no order of an agent waits for a
-- button. Only the level changes: the rules the owner wrote (rules_json) and who approved them (approved_by, approved_at) stay as they are, because they are his. The migration runs
-- once, inside its own transaction, and the version table is its mark: nothing to repeat and nothing on disk. No way back is needed (the owner can choose level 2 again).

-- @engine: all

UPDATE desk_autonomy SET level = 1, updated_at = CURRENT_TIMESTAMP WHERE level = 2;
