-- 1.8.28 (bug 1360, SPEC-050 part B): the topic "Quick questions" of the linked Telegram group. The questions of the agents go there, where the owner can answer;
-- Avisos stays for notices nobody answers. Same shape as the Avisos topic: the thread and the group it was created in (a topic belongs to one group).
-- Additive: two nullable columns. The way back is leaving them unused.

-- @engine: all

ALTER TABLE telegram_link ADD COLUMN questions_thread_id INTEGER;
ALTER TABLE telegram_link ADD COLUMN questions_group_id TEXT;
