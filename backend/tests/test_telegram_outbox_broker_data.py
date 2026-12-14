"""Hokma 1.7.2 (tarea 3711): the notices about the data of the broker leave the outbox. The ones left unsent by 1.7.0 and 1.7.1 are deleted by the migration
0046; a new one expires after 10 minutes instead of being retried for ever; the notices of the orders are never touched."""
import shutil
from datetime import UTC, datetime, timedelta

from dbsupport import db, env  # noqa: F401  (fixtures)
from test_db_migrate import raw
from test_telegram_glue import FakeApp, aio, env as glue_env, linked  # noqa: F401  (fixtures and helpers)

from hokma.broker import pnl
from hokma.db import migrate
from hokma.db.migrate import MIGRATIONS_DIR

LOST_ES = "Sin dato del bróker en la cuenta SiomTrading Futures / Sim101 desde las 10:00:00 UTC (3 lecturas seguidas sin respuesta). Hokma no cierra nada."
BACK_ES = "Volvió el dato del bróker en la cuenta SiomTrading Futures / Sim101: la pérdida y ganancia del día está al día otra vez."
LOST_EN = "No data from the broker for account Sim101 since 10:00:00 UTC (3 reads in a row with no answer)."
BACK_EN = "The broker's data is back for account Sim101: the profit and loss of the day is up to date again."
YIELD_ES = "Las lecturas del bróker de la cuenta Sim101 llevan más de 30 s cediendo ante las órdenes, ya sin pausa: el dato puede quedar viejo."
ORDERS = ["Orden ejecutada: NQ 1 contrato a 21000.", "Order rejected: NQ has no price to check the stop."]


def _stamp(minutes_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")


def test_0046_deletes_the_unsent_notices_of_the_data_of_the_broker_and_keeps_the_orders(env):
    folder = env / "upto45"
    folder.mkdir()
    for f in MIGRATIONS_DIR.glob("00*.sql"):
        if int(f.name[:4]) <= 45:
            shutil.copy(f, folder / f.name)
    assert migrate(migrations_dir=folder).version == 45
    con = raw()
    old = [LOST_ES, BACK_ES, LOST_EN, BACK_EN, YIELD_ES]
    for i in range(500):
        con.execute("INSERT INTO telegram_outbox (text) VALUES (?)", (old[i % len(old)].replace("Sim101", f"ACC-{i}"),))
    for text in ORDERS:
        con.execute("INSERT INTO telegram_outbox (text) VALUES (?)", (text,))
    con.execute("INSERT INTO telegram_outbox (text, sent_at) VALUES (?, '2026-12-01 10:00:00')", (LOST_ES,))      # one that already went out stays as history
    con.commit()
    con.close()
    assert migrate().applied[0] == 46                                                   # and the ones that came after it (47: orders default on), applied in order
    con = raw()
    pending = [r[0] for r in con.execute("SELECT text FROM telegram_outbox WHERE sent_at IS NULL ORDER BY id")]
    assert pending == ORDERS                                                            # 500 old notices of data out, the 2 of orders stay
    assert con.execute("SELECT count(*) FROM telegram_outbox").fetchone()[0] == 3
    assert [r[1] for r in con.execute("PRAGMA table_info(telegram_outbox)")][-1] == "kind"
    con.close()
    assert migrate().applied == []


@aio
async def test_a_notice_of_broker_data_expires_after_10_minutes_and_an_order_never_does(glue_env):
    await linked(glue_env)
    with glue_env.db.write() as u:
        u.session.insert("telegram_outbox", {"text": "old data", "kind": "broker_data", "created_at": _stamp(11)})
        u.session.insert("telegram_outbox", {"text": "old order", "kind": "order", "created_at": _stamp(600)})
        u.session.insert("telegram_outbox", {"text": "old without kind", "created_at": _stamp(600)})
        u.session.insert("telegram_outbox", {"text": "fresh data", "kind": "broker_data", "created_at": _stamp(2)})
    assert await glue_env.glue.flush() == 3
    assert [m["text"] for m in glue_env.app.bot.sent] == ["old order", "old without kind", "fresh data"]
    with glue_env.db.read() as u:
        assert [r["text"] for r in u.session.query("SELECT text FROM telegram_outbox ORDER BY id")] == ["old order", "old without kind", "fresh data"]


@aio
async def test_the_notices_of_pnl_are_queued_as_broker_data_and_the_orders_are_not(glue_env):
    await linked(glue_env)
    pnl._tell(glue_env.db, "Sin dato del bróker")
    from hokma.exec import telegram_approval

    with glue_env.db.write() as u:
        telegram_approval.notice(u, "Order filled")
    with glue_env.db.read() as u:
        assert [(r["text"], r["kind"]) for r in u.session.query("SELECT text, kind FROM telegram_outbox ORDER BY id")] == [("Sin dato del bróker", "broker_data"), ("Order filled", "order")]
