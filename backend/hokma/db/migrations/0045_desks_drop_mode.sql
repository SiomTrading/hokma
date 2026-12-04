-- desks.mode leaves (SPEC-037, bug 1285): the column was fixed at 'simulation' by a CHECK and told the agents that a desk is a simulation.
-- Hokma operates real capital with controls; the kind of account a desk uses lives in its accounts, not in the desk.
-- Postgres drops the column here, with its CHECK. SQLite does it in the data step of version 44 (hokma.db.datasteps): it drops the column only
-- when it is still there, so applying the version again on a base that already lost it (the tests that go back and forward) is a no-op.
-- The data of every other column is untouched. No way back is needed: every row held the same constant.

-- @engine: postgres

ALTER TABLE desks DROP COLUMN IF EXISTS mode;
