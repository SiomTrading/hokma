"""Hokma 1.8.17 (task 3783): the CLAUDE.md of a desk born with the old rule ("the order waits for the owner's approval") gets the new rule at the start of the app,
and a file the owner or an agent changed is not touched."""
from desks_support import desks_db, make_desk  # noqa: F401  (fixture and helper)
from dbsupport import db, env  # noqa: F401  (fixtures)

from hokma.desks import service as desks


def _folder_of(database, desk_id):
    with database.read() as u:
        desk = u.desks.find(desk_id)
        return u.projects.find(desk.project_id).path


def test_a_desk_file_with_the_old_rule_gets_the_new_one_and_what_was_written_there_stays(desks_db, tmp_path):
    from pathlib import Path

    made = make_desk(desks_db, name="Old desk")
    desk_id = made["id"] if isinstance(made, dict) else made.id
    folder = Path(_folder_of(desks_db, desk_id))
    folder.mkdir(parents=True, exist_ok=True)
    old = ("# Old desk\n\n## Fixed rule\n\n" + desks._OLD_RULE + "\n\n## Mandate\n\nTrade NQ with the EMA. The owner wrote this.\n\n## Capital\n\n"
           "1,000 USD\n\n" + desks._OLD_CAPITAL + "\n\n## Strategies\n\nmine\n")
    (folder / "CLAUDE.md").write_text(old, encoding="utf-8")
    assert "Old desk" in desks.refresh_claude_files(desks_db)
    text = (folder / "CLAUDE.md").read_text(encoding="utf-8")
    assert "waits for the owner" not in text and "straight to the broker" in text and "refused with the reason" in text
    assert "Trade NQ with the EMA. The owner wrote this." in text and "## Strategies\n\nmine" in text
    assert desks.refresh_claude_files(desks_db) == []                       # a second start changes nothing


def test_a_desk_file_the_owner_edited_is_left_alone(desks_db):
    from pathlib import Path

    made = make_desk(desks_db, name="Edited desk")
    desk_id = made["id"] if isinstance(made, dict) else made.id
    folder = Path(_folder_of(desks_db, desk_id))
    folder.mkdir(parents=True, exist_ok=True)
    mine = "# Edited desk\n\nMy own rules: the order waits for the owner's approval, my words.\n"
    (folder / "CLAUDE.md").write_text(mine, encoding="utf-8")
    assert desks.refresh_claude_files(desks_db) == []
    assert (folder / "CLAUDE.md").read_text(encoding="utf-8") == mine
