"""1.5.0 (task 3466, SPEC-033, decision of the owner 2-dec): the real link between a desk and the exact versions of the Strategies module."""
import pytest
from code_support import db, env, pg_admin_url, pg_template, pg_url_migrated  # noqa: F401  (fixtures)
from code_support import rows
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_bank_tree_3466 import desk_with, make

from hokma.desks import api as desks_api
from hokma.desks import strategy_links
from hokma.desks.errors import DeskError
from hokma.factory import bank_tree
from hokma.i18n import t
from hokma.rpc.ws import SESSION_TOKEN


def test_the_owner_picks_one_or_many_exact_versions_and_the_tree_says_which_desk_has_them(db):
    first = make(db)
    v2 = make(db, version_of=first["bank_id"], tag="b")
    other = make(db, title="Rompimiento", tag="c")
    desk = desk_with(db, "Mesa NQ", [])
    assert strategy_links.of_desk(desk, db=db) == []
    for registry_id in (first["registry_id"], other["registry_id"]):
        strategy_links.set_enabled(desk, registry_id, True, db=db)
    strategy_links.set_enabled(desk, first["registry_id"], True, db=db)                                  # again: nothing doubles
    on = strategy_links.of_desk(desk, db=db)
    assert [s["display_name"] for s in on] == sorted(["Cruce VWAP v1", "Rompimiento v1"]) and all(s["usable"] and s["added_by"] == "owner" for s in on)
    versions = {v["strategy_id"]: v for s in bank_tree.tree(db=db)["strategies"] for v in s["versions"]}
    assert versions[first["registry_id"]]["on_desks"] == [{"desk_id": desk, "desk_name": "Mesa NQ"}]
    assert versions[v2["registry_id"]]["on_desks"] == []                                                   # the version that is not picked is not on
    strategy_links.set_enabled(desk, first["registry_id"], False, db=db)
    strategy_links.set_enabled(desk, first["registry_id"], False, db=db)                                 # off twice is fine
    assert [s["registry_id"] for s in strategy_links.of_desk(desk, db=db)] == [other["registry_id"]]


def test_only_a_version_that_runs_and_exists_can_be_turned_on(db):
    made = make(db)
    desk = desk_with(db, "Mesa NQ", [])
    for bad in ("u_nada_v9", "", None):
        with pytest.raises(DeskError) as err:
            strategy_links.set_enabled(desk, bad, True, db=db)
        assert err.value.code == "strategy_version_unavailable"
    with pytest.raises(DeskError) as err:
        strategy_links.set_enabled(desk, made["registry_id"], "yes", db=db)
    assert err.value.code == "bad_status"
    with pytest.raises(DeskError) as err:
        strategy_links.set_enabled(9999, made["registry_id"], True, db=db)
    assert err.value.status == 404
    bank_tree.delete_version(made["bank_id"], 1, db=db)                                                    # a deleted version cannot be turned on
    with pytest.raises(DeskError) as err:
        strategy_links.set_enabled(desk, made["registry_id"], True, db=db)
    assert err.value.code == "strategy_version_unavailable" and err.value.message == t("desks.err.strategy_version_unavailable")
    assert rows(db, "SELECT count(*) AS n FROM desk_strategy_versions")[0]["n"] == 0


def test_the_label_and_the_block_of_the_tree_come_from_the_real_link(db):
    made = make(db)
    nq, es = desk_with(db, "Mesa NQ", [made["registry_id"]]), desk_with(db, "Mesa ES", [made["registry_id"]])
    with pytest.raises(Exception) as err:
        bank_tree.delete_version(made["bank_id"], 1, db=db)
    assert "Mesa ES, Mesa NQ" in str(err.value)
    strategy_links.set_enabled(nq, made["registry_id"], False, db=db)
    with pytest.raises(Exception) as err:
        bank_tree.delete_strategy(made["bank_id"], db=db)
    assert "Mesa ES" in str(err.value) and "Mesa NQ" not in str(err.value)
    strategy_links.set_enabled(es, made["registry_id"], False, db=db)
    assert bank_tree.delete_strategy(made["bank_id"], db=db)["deleted"] is True


def test_the_old_free_text_slot_of_an_account_is_not_a_strategy_and_blocks_nothing(db):
    made = make(db)
    desk = desk_with(db, "Mesa NQ", [])
    with db.write() as u:
        account = u.session.scalar("SELECT account_id FROM desk_account_links WHERE desk_id = :d", {"d": desk})
        u.broker.bind_strategy(desk, "principal", account)
        u.broker.bind_strategy(desk, made["registry_id"], account)                                        # the key of a slot that happens to look like an id: still not the link
    assert bank_tree.tree(db=db)["strategies"][0]["versions"][0]["on_desks"] == []
    assert bank_tree.delete_version(made["bank_id"], 1, db=db)["strategy_deleted"] is True


def test_the_migration_ties_the_old_keys_that_are_registry_ids_and_leaves_the_rest(db):
    from pathlib import Path

    import hokma.db as hokma_db

    made = make(db)
    desk = desk_with(db, "Mesa NQ", [])
    with db.write() as u:
        account = u.session.scalar("SELECT account_id FROM desk_account_links WHERE desk_id = :d", {"d": desk})
        u.broker.bind_strategy(desk, made["registry_id"], account)
        u.broker.bind_strategy(desk, "mi_estrategia_libre", account)
    sql = (Path(hokma_db.__file__).parent / "migrations" / "0043_desk_strategy_versions.sql").read_text(encoding="utf-8")
    insert = sql[sql.index("INSERT INTO desk_strategy_versions"):].strip().rstrip(";")
    with db.write() as u:
        u.session.execute(insert, {})
    assert rows(db, "SELECT registry_id, added_by FROM desk_strategy_versions") == [{"registry_id": made["registry_id"], "added_by": "migration"}]
    assert {r["strategy_key"] for r in rows(db, "SELECT strategy_key FROM desk_strategy_accounts")} == {made["registry_id"], "mi_estrategia_libre"}      # nothing of the old rows is lost


def test_a_desk_that_is_deleted_takes_its_links_and_the_routes_are_the_owners(db):
    made = make(db)
    desk = desk_with(db, "Mesa NQ", [made["registry_id"]])
    app = FastAPI()
    app.include_router(desks_api.router)
    client = TestClient(app)
    headers = {"X-Hokma-Token": SESSION_TOKEN}
    assert client.get(f"/api/desks/{desk}/strategy-versions").status_code == 401                          # the token of the screen
    got = client.get(f"/api/desks/{desk}/strategy-versions", headers=headers).json()["strategies"]
    assert [s["registry_id"] for s in got] == [made["registry_id"]]
    assert client.put(f"/api/desks/{desk}/strategy-versions/{made['registry_id']}", json={"enabled": False}, headers=headers).json() == {"registry_id": made["registry_id"], "enabled": False}
    assert client.put(f"/api/desks/{desk}/strategy-versions/u_nada_v1", json={"enabled": True}, headers=headers).status_code == 409
    assert client.put(f"/api/desks/{desk}/strategy-versions/{made['registry_id']}", json={"enabled": True}, headers=headers).status_code == 200
    with db.write() as u:
        u.session.execute("DELETE FROM desks WHERE id = :d", {"d": desk})
    assert rows(db, "SELECT count(*) AS n FROM desk_strategy_versions")[0]["n"] == 0
