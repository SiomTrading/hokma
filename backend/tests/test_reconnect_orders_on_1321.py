"""Bug 1321 (1.8.16): removing a broker (the removal marks `removed`) and connecting it again leaves the orders ON, IBKR Live included. Anything else (a switch the owner
turned off, accounts archived by a sync) is never turned on again."""
import pytest
from dbsupport import db, env  # noqa: F401  (fixtures)

from hokma.broker import external, schwab, service


def _cfg(db, bid):
    with db.read() as u:
        return u.broker.get_broker(bid).config


def test_ibkr_removed_through_the_connection_service_and_connected_again_has_the_orders_on(db):
    from hokma.connections.service import ConnectionService

    with db.write() as u:
        row = external.ensure_broker(u.broker, "ibkr")
        u.broker.create_account(row.id, "A1", 1000)
    ConnectionService._archive_ibkr_accounts(object.__new__(ConnectionService))
    assert _cfg(db, row.id)["orders_enabled"] is False and _cfg(db, row.id)["removed"] is True
    with db.write() as u:
        again = external.ensure_broker(u.broker, "ibkr")
    assert service.orders_enabled(again) and "removed" not in again.config


def test_schwab_removed_and_connected_again_has_the_orders_on(db):
    with db.write() as u:
        row = schwab.ensure_broker(u.broker)
        u.broker.create_account(row.id, "A1", 1000)
    assert schwab.archive_accounts(db) == 1
    assert _cfg(db, row.id)["removed"] is True
    with db.write() as u:
        again = schwab.ensure_broker(u.broker)
    assert service.orders_enabled(again) and "removed" not in again.config


@pytest.mark.parametrize("how", ["owner_off", "archived_by_sync"])
def test_a_switch_off_that_was_not_a_removal_is_never_turned_on(db, how):
    with db.write() as u:
        row = external.ensure_broker(u.broker, "ibkr")
        account = u.broker.create_account(row.id, "A1", 1000)
        if how == "owner_off":
            u.broker.set_broker_config(row.id, {**row.config, "orders_enabled": False})
        else:
            u.broker.archive_account(account.id)
            u.broker.set_broker_config(row.id, {**row.config, "orders_enabled": False})
    with db.write() as u:
        assert not service.orders_enabled(external.ensure_broker(u.broker, "ibkr"))
