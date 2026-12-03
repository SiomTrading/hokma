"""1.5.0 (task 3466, SPEC-033): the tree of the Strategies module. Folders, names, moves, deletes that only hide, and a strategy that is on in a desk is never deleted."""
import pytest
from code_support import db, env, pg_admin_url, pg_template, pg_url_migrated  # noqa: F401  (fixtures)
from code_support import rows
from e2e_h4.support import caller, ok
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_pandas_checks_1300 import REFERENCE
from test_strategy_create_1300 import ARGS, SPEC

from hokma.desks import strategy_links
from hokma.factory import bank_tree, user_rules
from hokma.i18n import t
from hokma.factory.bank import BankError
from hokma.factory.spec import default_registry
from hokma.permissions.api import create_router
from hokma.rpc.ws import SESSION_TOKEN
from permissions_support import HEADERS, owner  # noqa: F401  (fixture)

CREATOR = "strategy-creator"


def make(db, title="Cruce VWAP", asset_type="futures", version_of=None, tag=""):
    args = {**ARGS, "title": title, "asset_type": asset_type, "code": REFERENCE + (f"\n# {tag}\n" if tag else "")}
    if version_of is not None:
        args = {k: v for k, v in args.items() if k != "asset_type"} | {"bank_id": version_of}
    return ok("strategy_create", args, caller(CREATOR, conversation=21))


def desk_with(db, name, registry_ids):
    """A desk where the owner turned each registry id on: the real link of 1.5.0 (desk_strategy_versions), made by the same function the screen calls."""
    from desks_support import SLUGS, make_desk

    with db.write() as u:
        u.profile.save(owner_name="Ana", fund_name="Fondo Prueba")
        for slug in SLUGS:
            u.agents.upsert_kit(slug, slug.title(), f"{slug} agent", "balanced", f"agents/{slug}.md")
            u.agents.set_status(slug, "active")
    desk = make_desk(db, name=name)
    with db.write() as u:
        s = u.session
        account = s.insert("broker_accounts", {"broker_id": 1, "name": f"Cuenta {name}", "initial_capital": 1000})
        s.insert_row("desk_account_links", {"desk_id": desk["id"], "account_id": account, "added_by": "owner"})
    for key in registry_ids:
        strategy_links.set_enabled(desk["id"], key, True, db=db)
    return desk["id"]


def test_the_tree_has_the_types_the_strategies_and_their_versions_with_the_names_the_owner_sees(db):
    first = make(db)
    second = make(db, title="Rompimiento", asset_type="options", tag="b")
    v2 = make(db, version_of=first["bank_id"], tag="c")
    tree = bank_tree.tree(db=db)
    assert [f["asset_type"] for f in tree["folders"]] == ["futures", "options"] and [f["name"] for f in tree["folders"]] == [t("strategies.type.futures"), t("strategies.type.options")]
    by = {s["bank_id"]: s for s in tree["strategies"]}
    assert [v["display_name"] for v in by[first["bank_id"]]["versions"]] == ["Cruce VWAP v1", "Cruce VWAP v2"]
    assert [v["strategy_id"] for v in by[first["bank_id"]]["versions"]] == [first["registry_id"], v2["registry_id"]]
    assert by[second["bank_id"]]["versions"][0]["display_name"] == "Rompimiento v1"
    futures = next(f for f in tree["folders"] if f["asset_type"] == "futures")
    assert by[first["bank_id"]]["folder_id"] == futures["id"] and all(not v["on_desks"] for v in by[first["bank_id"]]["versions"])


def test_folders_are_created_renamed_moved_and_only_an_empty_one_is_deleted(db):
    made = make(db)
    futures = next(f for f in bank_tree.tree(db=db)["folders"] if f["asset_type"] == "futures")
    mine = bank_tree.create_folder("Mis pruebas", futures["id"], db=db)
    deep = bank_tree.create_folder("Media 20", mine["id"], db=db)
    with pytest.raises(BankError) as taken:
        bank_tree.create_folder("mis pruebas", futures["id"], db=db)
    assert taken.value.code == "blocked"
    with pytest.raises(BankError):
        bank_tree.create_folder("   ", None, db=db)
    with pytest.raises(BankError):
        bank_tree.create_folder("x" * 81, None, db=db)
    with pytest.raises(BankError) as inside:                                         # a folder never goes inside itself or inside one of its own
        bank_tree.update_folder(mine["id"], parent_id=deep["id"], db=db)
    assert inside.value.code == "blocked"
    with pytest.raises(BankError):
        bank_tree.update_folder(mine["id"], parent_id=mine["id"], db=db)
    with pytest.raises(BankError):                                                    # the folder of a type lives in the root
        bank_tree.update_folder(futures["id"], parent_id=mine["id"], db=db)
    assert bank_tree.update_folder(deep["id"], name="Media 50", parent_id=bank_tree.ROOT, db=db)["parent_id"] is None
    with pytest.raises(BankError) as full:
        bank_tree.delete_folder(futures["id"], db=db)                                 # it has a strategy and a folder
    assert full.value.message == t("strategies.err.folder_not_empty")
    bank_tree.update_strategy(made["bank_id"], folder_id=mine["id"], db=db)
    assert bank_tree.delete_folder(deep["id"], db=db) == {"deleted": deep["id"]}
    bank_tree.update_strategy(made["bank_id"], folder_id=bank_tree.ROOT, title="Cruce VWAP largo", db=db)
    assert bank_tree.delete_folder(mine["id"], db=db)["deleted"] == mine["id"]
    [leaf] = bank_tree.tree(db=db)["strategies"]
    assert leaf["title"] == "Cruce VWAP largo" and leaf["folder_id"] is None and leaf["versions"][0]["display_name"] == "Cruce VWAP largo v1"
    assert rows(db, "SELECT title FROM user_rules")[0]["title"] == "Cruce VWAP largo"


def test_a_folder_of_a_type_that_the_owner_deleted_comes_back_with_the_next_strategy(db):
    made = make(db)
    futures = next(f for f in bank_tree.tree(db=db)["folders"] if f["asset_type"] == "futures")
    bank_tree.update_strategy(made["bank_id"], folder_id=bank_tree.ROOT, db=db)
    bank_tree.delete_folder(futures["id"], db=db)
    assert [f for f in bank_tree.tree(db=db)["folders"] if f["asset_type"] == "futures"] == []
    make(db, title="Otra", tag="z")
    assert len([f for f in bank_tree.tree(db=db)["folders"] if f["asset_type"] == "futures"]) == 1


def test_delete_hides_never_removes_and_a_number_of_version_is_never_used_again(db):
    made = make(db)
    v2 = make(db, version_of=made["bank_id"], tag="2")
    v3 = make(db, version_of=made["bank_id"], tag="3")
    assert bank_tree.delete_version(made["bank_id"], 2, db=db) == {"bank_id": made["bank_id"], "version": 2, "strategy_deleted": False}
    [leaf] = bank_tree.tree(db=db)["strategies"]
    assert [v["display_name"] for v in leaf["versions"]] == ["Cruce VWAP v1", "Cruce VWAP v3"]
    assert rows(db, "SELECT status FROM user_rule_versions WHERE registry_id = :r", r=v2["registry_id"])[0]["status"] == "retired"
    assert v2["registry_id"] not in default_registry().entries and v3["registry_id"] in default_registry().entries
    assert len(rows(db, "SELECT 1 FROM strategy_bank_versions WHERE deleted_at IS NOT NULL")) == 1                    # the row stays
    assert (rows(db, "SELECT count(*) AS n FROM user_rule_versions")[0]["n"]) == 3
    v4 = make(db, version_of=made["bank_id"], tag="4")
    assert v4["display_name"] == "Cruce VWAP v4" and v4["version"] == 4
    assert [r["registry_id"] for r in user_rules.list_code(db=db)["rows"] if r["stage"] == "generated"].count(v2["registry_id"]) == 0
    with pytest.raises(BankError):
        bank_tree.delete_version(made["bank_id"], 2, db=db)
    for n in (1, 3):
        bank_tree.delete_version(made["bank_id"], n, db=db)
    assert bank_tree.delete_version(made["bank_id"], 4, db=db)["strategy_deleted"] is True                         # the last one takes the strategy
    assert bank_tree.tree(db=db)["strategies"] == []
    assert rows(db, "SELECT status FROM strategy_bank WHERE id = :i", i=made["bank_id"])[0]["status"]               # the card is still there
    assert len(rows(db, "SELECT 1 FROM strategy_bank_events WHERE actor = 'owner'")) >= 4
    with pytest.raises(BankError):
        bank_tree.update_strategy(made["bank_id"], title="x", db=db)


def test_a_version_that_is_on_in_a_desk_is_never_deleted_and_the_message_names_the_desks(db):
    made = make(db)
    v2 = make(db, version_of=made["bank_id"], tag="2")
    nq = desk_with(db, "Mesa NQ", [v2["registry_id"]])
    es = desk_with(db, "Mesa ES", [v2["registry_id"]])
    on = bank_tree.tree(db=db)["strategies"][0]["versions"]
    assert on[0]["on_desks"] == [] and on[1]["on_desks"] == [{"desk_id": es, "desk_name": "Mesa ES"}, {"desk_id": nq, "desk_name": "Mesa NQ"}]
    with pytest.raises(BankError) as err:
        bank_tree.delete_version(made["bank_id"], 2, db=db)
    assert err.value.code == "blocked" and err.value.message == t("strategies.err.on_desks", desks="Mesa ES, Mesa NQ")
    with pytest.raises(BankError) as whole:
        bank_tree.delete_strategy(made["bank_id"], db=db)
    assert "Mesa NQ" in whole.value.message and "Mesa ES" in whole.value.message
    assert rows(db, "SELECT status FROM user_rule_versions WHERE registry_id = :r", r=v2["registry_id"])[0]["status"] == "generated"
    assert bank_tree.delete_version(made["bank_id"], 1, db=db)["strategy_deleted"] is False                         # v1 is not on
    strategy_links.set_enabled(nq, v2["registry_id"], False, db=db)                                                  # the owner turns it off in the desks that had it: now it can go
    strategy_links.set_enabled(es, v2["registry_id"], False, db=db)
    assert bank_tree.delete_strategy(made["bank_id"], db=db) == {"bank_id": made["bank_id"], "deleted": True}


def client() -> TestClient:
    app = FastAPI()
    app.include_router(create_router())
    return TestClient(app)


def test_the_routes_need_the_token_and_the_owner_and_answer_409_with_the_text(owner):
    c = owner.client
    assert c.get("/api/strategy-bank/tree").status_code == 401
    assert c.get("/api/strategy-bank/tree", headers=HEADERS).json() == {"folders": [], "strategies": []}
    only_token = {"X-Hokma-Token": SESSION_TOKEN}
    assert c.post("/api/strategy-folders", json={"name": "A"}, headers=only_token).status_code == 403
    made = c.post("/api/strategy-folders", json={"name": "Mis pruebas"}, headers=HEADERS)
    assert made.status_code == 200 and made.json()["name"] == "Mis pruebas"
    taken = c.post("/api/strategy-folders", json={"name": "mis pruebas"}, headers=HEADERS)
    assert taken.status_code == 409 and taken.json()["detail"]["code"] == "blocked"
    inner = c.post("/api/strategy-folders", json={"name": "Hija", "parent_id": made.json()["id"]}, headers=HEADERS).json()
    cycle = c.patch(f"/api/strategy-folders/{made.json()['id']}", json={"parent_id": inner["id"]}, headers=HEADERS)
    assert cycle.status_code == 409
    full = c.delete(f"/api/strategy-folders/{made.json()['id']}", headers=HEADERS)
    assert full.status_code == 409 and full.json()["detail"]["message"] == t("strategies.err.folder_not_empty")
    assert c.patch(f"/api/strategy-folders/{inner['id']}", json={"parent_id": None}, headers=HEADERS).json()["parent_id"] is None       # null is the root
    assert c.delete(f"/api/strategy-folders/{inner['id']}", headers=HEADERS).status_code == 200
    assert c.delete("/api/strategy-bank/9999", headers=HEADERS).status_code == 404
    assert c.patch("/api/strategy-bank/9999", json={"title": "x"}, headers=HEADERS).status_code == 404
    assert c.post("/api/strategy-bank/conversation", json={"bank_id": 9999}, headers=HEADERS).status_code == 404


def test_the_chat_of_the_module_is_one_for_new_strategies_and_one_for_each_strategy_and_the_owner_renames_and_moves_by_route(owner):
    c = owner.client
    made = make(None)
    new = c.post("/api/strategy-bank/conversation", json={}, headers=HEADERS).json()
    assert new["title"] == "Estrategias: nueva" and new["created"] is True and new["agent_slug"] == "hokma"
    assert c.post("/api/strategy-bank/conversation", json={}, headers=HEADERS).json()["conversation_id"] == new["conversation_id"]
    one = c.post("/api/strategy-bank/conversation", json={"bank_id": made["bank_id"]}, headers=HEADERS).json()
    assert one["title"] == f"Estrategia {made['bank_id']}" and one["conversation_id"] != new["conversation_id"]
    renamed = c.patch(f"/api/strategy-bank/{made['bank_id']}", json={"title": "Cruce nuevo"}, headers=HEADERS)
    assert renamed.status_code == 200 and renamed.json()["title"] == "Cruce nuevo"
    [leaf] = c.get("/api/strategy-bank/tree", headers=HEADERS).json()["strategies"]
    assert leaf["versions"][0]["display_name"] == "Cruce nuevo v1"
    assert c.patch(f"/api/strategy-bank/{made['bank_id']}", json={"folder_id": None}, headers=HEADERS).json()["folder_id"] is None
    gone = c.delete(f"/api/strategy-bank/{made['bank_id']}/versions/1", headers=HEADERS)
    assert gone.status_code == 200 and gone.json()["strategy_deleted"] is True
    assert c.get("/api/strategy-bank/tree", headers=HEADERS).json()["strategies"] == []
    assert c.get("/api/strategy-code?stage=generated", headers=HEADERS).json()["rows"] == []                 # a deleted one is not offered to the Optimizer
    assert c.post("/api/strategy-bank/conversation", json={"bank_id": made["bank_id"]}, headers=HEADERS).status_code == 404
