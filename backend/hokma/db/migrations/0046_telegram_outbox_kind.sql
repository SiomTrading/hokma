-- 1.7.2 (task 3711): telegram_outbox.kind says what a message is about. The notices about the data of the broker ("broker_data") expire: one that was not sent
-- in 10 minutes is dropped by the sender instead of retried for ever. Orders keep the kind "order" (or none, the rows of before) and are retried as always.
-- The data of before this column carries no kind, so the notices of 1.7.0 and 1.7.1 about the data of the broker (one per account, hundreds when NinjaTrader
-- had a long list) that were never sent are deleted here once, by the start of their text (the only time a text is compared). Nothing about an order is touched.

-- @engine: all

ALTER TABLE telegram_outbox ADD COLUMN kind TEXT;

DELETE FROM telegram_outbox
 WHERE sent_at IS NULL
   AND (text LIKE 'Sin dato del bróker en la cuenta %'
     OR text LIKE 'Volvió el dato del bróker en la cuenta %'
     OR text LIKE 'Las lecturas del bróker de la cuenta %'
     OR text LIKE 'No data from the broker for account %'
     OR text LIKE 'The broker''s data is back for account %'
     OR text LIKE 'The broker reads of account %');
