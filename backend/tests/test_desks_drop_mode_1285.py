"""0045_desks_drop_mode.sql (SPEC-037, bug 1285): `desks.mode` (fixed at 'simulation') leaves. These tests run the migration on a base at
version 44 (what 1.5.3 holds) with data in every table that references desks and check that nothing else changes."""
import shutil

from dbsupport import db, env  # noqa: F401  (fixtures)
from test_db_migrate import _desk, _desk_project, raw

from hokma.db import migrate
from hokma.db.migrate import MIGRATIONS_DIR, current_version

FP = "f" * 64


def _up_to(env, version):
    folder = env / f"upto{version}"
    if not folder.exists():
        folder.mkdir()
        for f in MIGRATIONS_DIR.glob("00*.sql"):
            if int(f.name[:4]) <= version:
                shutil.copy(f, folder / f.name)
    return migrate(migrations_dir=folder)


def _snapshot(con):
    tables = ("desk_agents", "desk_account_links", "desk_strategy_accounts", "broker_orders", "exec_proposals", "desk_assets", "desk_connections")
    snap = {t: con.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in tables}
    columns = [r[1] for r in con.execute("PRAGMA table_info(desks)") if r[1] != "mode"]
    snap["desks"] = con.execute(f"SELECT {', '.join(columns)} FROM desks ORDER BY id").fetchall()
    return snap


def test_0045_drops_mode_and_keeps_every_row_of_desks_and_of_what_references_it(env):
    assert _up_to(env, 44).version == 44
    con = raw()
    con.execute("PRAGMA foreign_keys = ON")
    d1, d2 = (_desk(con, _desk_project(con, s)) for s in ("a", "b"))
    assert "mode" in [r[1] for r in con.execute("PRAGMA table_info(desks)")]                  # the 1.5.0 shape
    con.execute("INSERT INTO broker_accounts (broker_id, name, initial_capital) VALUES (1, 'A', 1000)")
    a1 = con.execute("SELECT id FROM broker_accounts WHERE name = 'A'").fetchone()[0]
    con.execute("INSERT INTO desk_account_links (desk_id, account_id) VALUES (?, ?)", (d1, a1))
    con.execute("INSERT INTO desk_strategy_accounts VALUES (?, 'principal', ?)", (d1, a1))
    con.execute("INSERT INTO broker_orders (desk_id, account_id, broker_kind, action) VALUES (?, ?, 'sim', 'place')", (d1, a1))
    con.execute("INSERT INTO exec_proposals (desk_id, line, origin, level, proposal_json, fingerprint, status, created_by) "
                "VALUES (?, 'DT', 'desk', 1, '{}', ?, 'analysis_only', 'test')", (d1, FP))
    con.execute("INSERT INTO desk_assets (desk_id, symbol) VALUES (?, 'NQ')", (d2,))
    con.commit()
    before = _snapshot(con)
    con.close()
    assert _up_to(env, 45).applied == [45]
    con = raw()
    con.execute("PRAGMA foreign_keys = ON")
    assert "mode" not in [r[1] for r in con.execute("PRAGMA table_info(desks)")]
    assert _snapshot(con) == before and len(before["desks"]) == 2                             # nothing lost, nothing moved
    assert con.execute("PRAGMA foreign_key_check").fetchall() == [] and con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    d3 = _desk(con, _desk_project(con, "c"))                                                  # a new desk is created without the column
    assert con.execute("SELECT name FROM desks WHERE id = ?", (d3,)).fetchone() == ("NQ",)
    con.close()
    assert current_version() >= 45 and (migrate(), migrate().applied == [])[1]                          # the later ones apply once, then the next run is a no-op
