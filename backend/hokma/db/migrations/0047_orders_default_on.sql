-- 1.8.9 (bug 1315, task 3752): the orders switch of every real broker (brokers.config.orders_enabled) is turned ON once. Until 1.8.8 it was born off and
-- only the Broker tab turned it on; the owner did not find it and the agents were refused. The change is the data step of this version
-- (hokma.db.datasteps.orders_default_on): it edits the JSON of the config, which is the same text on SQLite and Postgres, and marks each broker with
-- `orders_default_v189` so a switch the owner turns off afterwards is never turned on again. No schema change. No way back is needed.

-- @engine: all
