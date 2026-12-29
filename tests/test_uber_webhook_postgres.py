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
from app.models.uber_webhook import UberWebhookReceipt
from app.models.venta import Venta
from app.services.uber_webhook import persist_receipt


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
        migrate("upgrade", "6f4dc29ed853")
        before = set(inspect(engine).get_table_names())
        migrate("upgrade", "468ce4bf713a")
        assert set(inspect(engine).get_table_names()) == before | {"uber_webhook_receipts"}
        gate = Barrier(6)
        event = dict(client_id="synthetic-app", event_id=str(uuid4()), event_type="orders.notification",
                     event_time=int(time.time()), store_id=str(uuid4()), resource_id=str(uuid4()))

        def deliver(_):
            with Session(engine) as db:
                gate.wait(timeout=15)
                persist_receipt(db, UberWebhookReceipt(**event))

        with ThreadPoolExecutor(max_workers=6) as workers:
            list(workers.map(deliver, range(6)))
        migrate("downgrade", "6f4dc29ed853")
        migrate("upgrade", "468ce4bf713a")
        with Session(engine) as db:
            receipt = db.query(UberWebhookReceipt).one()
            assert receipt.event_id == event["event_id"]
            for model in (Pedido, Venta, MovimientoInventario):
                assert db.query(model).count() == 0
    finally:
        engine.dispose()
