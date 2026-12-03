"""0042 (1.5.0, SPEC-033): the folders of the Strategies module. Additive; the base itself refuses a bad type, two folders of one type, a type folder that is not in the root and an empty name."""
import pytest
from code_support import db, env, pg_admin_url, pg_template, pg_url_migrated  # noqa: F401  (fixtures)

from hokma.db.errors import IntegrityViolation


def folder(db, name="Futuros", parent=None, asset_type=None):
    with db.write() as u:
        return u.session.insert("strategy_folders", {"name": name, "parent_id": parent, "asset_type": asset_type, "created_by": "owner"})


def test_the_base_refuses_what_the_tree_must_never_hold(db):
    root = folder(db, "Mis pruebas")
    assert folder(db, "Futuros", asset_type="futures") > 0
    with pytest.raises(IntegrityViolation):
        folder(db, "Otro futuros", asset_type="futures")              # one folder for each type
    with pytest.raises(IntegrityViolation):
        folder(db, "Bonos", asset_type="bonds")                       # a type from the list
    with pytest.raises(IntegrityViolation):
        folder(db, "Opciones", parent=root, asset_type="options")     # the folder of a type lives in the root
    with pytest.raises(IntegrityViolation):
        folder(db, "   ")
    with pytest.raises(IntegrityViolation):
        folder(db, "x" * 81)
    with db.read() as u:
        assert u.session.scalar("SELECT COUNT(*) FROM strategy_bank WHERE folder_id IS NULL AND asset_type IS NULL AND deleted_at IS NULL") == 0     # the columns are there


def test_a_folder_with_a_strategy_in_it_cannot_be_removed_by_the_base(db):
    from code_support import make_bank

    bank_id = make_bank(db)
    f = folder(db, "Inside")
    with db.write() as u:
        u.session.execute("UPDATE strategy_bank SET folder_id = :f WHERE id = :b", {"f": f, "b": bank_id})
    with pytest.raises(IntegrityViolation):
        with db.write() as u:
            u.session.execute("DELETE FROM strategy_folders WHERE id = :f", {"f": f})
