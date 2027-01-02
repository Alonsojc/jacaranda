"""Exercise the additive migration and delivery race on an empty local database."""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.models.inventario import MovimientoInventario
from app.models.pedido import Pedido
from app.models.uber_operacion import UberCommand, UberConsent, UberMapping
from app.models.uber_webhook import UberWebhookReceipt
from app.models.venta import Venta
from app.services.uber_webhook import persist_receipt
from app.api.routes.uber_operacion import OrderAction
from app.services.uber_pos import access, commands


@pytest.mark.skipif(not os.getenv("JACARANDA_TEST_POSTGRES_URL"), reason="Requires disposable local PostgreSQL")
def test_migration_and_concurrent_delivery_without_pos_writes():
    raw_url = os.environ["JACARANDA_TEST_POSTGRES_URL"]
    url = make_url(raw_url)
    assert url.drivername.startswith("postgresql")
    assert url.host in {"localhost", "127.0.0.1"} and url.database == "jacaranda_synthetic"
    assert not url.query
    engine = create_engine(raw_url)

    def migrate(*args):
        subprocess.run([sys.executable, "-m", "alembic", *args], check=True,
                       env={**os.environ, "DATABASE_URL": raw_url})

    try:
        assert not inspect(engine).get_table_names(), "Start with an empty disposable database"
        migrate("upgrade", "e13457a8c962")
        # The baseline calls create_all() on today's models. Restore the actual
        # predecessor shape inside this newly created, disposable database.
        receipts = UberWebhookReceipt.__table__
        controls = [model.__table__ for model in (UberCommand, UberConsent, UberMapping)]
        for table in controls:
            if inspect(engine).has_table(table.name):
                with Session(engine) as db:
                    assert db.query(table).count() == 0
                table.drop(engine)
        if inspect(engine).has_table(receipts.name):
            with Session(engine) as db:
                assert db.query(UberWebhookReceipt).count() == 0
            receipts.drop(engine)
        before = set(inspect(engine).get_table_names())
        assert receipts.name not in before
        migrate("upgrade", "468ce4bf713a")
        schema = inspect(engine)
        assert set(schema.get_table_names()) == before | {receipts.name}
        assert schema.get_pk_constraint(receipts.name)["constrained_columns"] == ["client_id", "event_id"]
        assert {c["name"]: c["nullable"] for c in schema.get_columns(receipts.name)} == {
            column.name: column.nullable for column in receipts.columns
        }
        gate = Barrier(6)
        event = dict(client_id="synthetic-app", event_id=str(uuid4()), event_type="orders.notification",
                     event_time=int(time.time()), store_id=str(uuid4()), resource_id=str(uuid4()))

        def deliver(_):
            with Session(engine) as db:
                gate.wait(timeout=15)
                persist_receipt(db, UberWebhookReceipt(**event))

        with ThreadPoolExecutor(max_workers=6) as workers:
            list(workers.map(deliver, range(6)))
        migrate("downgrade", "e13457a8c962")
        migrate("upgrade", "468ce4bf713a")
        migrate("upgrade", "ac51de34971b")
        schema = inspect(engine)
        assert set(schema.get_table_names()) == before | {receipts.name} | {t.name for t in controls}
        for table in controls:
            assert {c["name"]: c["nullable"] for c in schema.get_columns(table.name)} == {
                column.name: column.nullable for column in table.columns
            }
        account = access.Identity(event["client_id"], event["store_id"], "operate", event["event_time"] - 60)
        target = event["resource_id"]
        gate = Barrier(6)

        def submit(index):
            with Session(engine) as db:
                form = OrderAction(accion="aceptar", revision="1" * 10 + "." + "a" * 64,
                                   confirmado=True, solicitud=uuid4())
                gate.wait(timeout=15)
                try:
                    return commands.claim(db, account, index + 1, target, form)
                except access.Blocked:
                    return None

        with ThreadPoolExecutor(max_workers=6) as workers:
            winners = [result for result in workers.map(submit, range(6)) if result]
        assert len(winners) == 1
        migrate("downgrade", "468ce4bf713a")
        migrate("upgrade", "ac51de34971b")
        with Session(engine) as db:
            command = db.query(UberCommand).one()
            assert command.request_id == winners[0] and command.estado == "enviando"
            receipt = db.query(UberWebhookReceipt).one()
            assert receipt.event_id == event["event_id"]
            for model in (Pedido, Venta, MovimientoInventario):
                assert db.query(model).count() == 0
    finally:
        engine.dispose()
