-- 1.5.3 (task 3569, SPEC-036): the draft of a desk the owner saw in the chat. `desk_dry_run` writes one; `desk_create` and `desk_create_swo` take only its id
-- and make the desk from it, once. conversation_id is NULL when the tool runs outside a chat. Additive: one table, nothing else reads it.
-- The data of 1.5.3 (a line for the desks that had none and the Analysis panel on every desk) is the data step of this version, in hokma.db.datasteps.

-- @engine: all

CREATE TABLE desk_drafts (
  id              {PK},
  conversation_id INTEGER,
  payload_json    TEXT NOT NULL,
  desk_md         TEXT NOT NULL,
  hash            TEXT NOT NULL,
  created_at      {TS} NOT NULL DEFAULT CURRENT_TIMESTAMP,
  used_at         {TS}
);
CREATE INDEX idx_desk_drafts_conversation ON desk_drafts (conversation_id, id);
