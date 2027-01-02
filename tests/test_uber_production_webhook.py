"""Passive receipt on the real API router with synthetic inputs only."""

import hashlib
import hmac
import json
import time
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from app.api.routes.uber_webhook import MAX_BYTES
from app.core.config import settings
from app.models.inventario import MovimientoInventario
from app.models.pedido import Pedido
from app.models.uber_webhook import UberWebhookReceipt
from app.models.venta import Venta
from app.services import uber_webhook as inbox


PATH = "/api/v1/uber-eats/webhook"
KEY = "synthetic-production-signing-key-only-for-tests"
CLIENT = "synthetic-production-app"


@pytest.fixture(autouse=True)
def configured(client, monkeypatch):
    # Run the ordinary isolated test lifespan before modelling the receiving app.
    monkeypatch.setattr(settings, "RAILWAY_ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "UBER_EATS_PRODUCTION_CLIENT_ID", CLIENT)
    monkeypatch.setattr(settings, "UBER_EATS_PRODUCTION_WEBHOOK_SECRET", SecretStr(KEY))
    monkeypatch.setattr(settings, "UBER_EATS_SANDBOX_CLIENT_ID", "synthetic-test-app")
    monkeypatch.setattr(settings, "UBER_EATS_SANDBOX_CLIENT_SECRET", SecretStr("test-only" * 6))


def order(kind="orders.notification"):
    return {
        "event_id": str(uuid4()), "event_time": int(time.time()), "event_type": kind,
        "meta": {"user_id": str(uuid4()), "resource_id": str(uuid4()), "status": "pos"},
        "resource_href": "https://never-fetch.invalid/private",
        "customer": {"phone": "do-not-save-contact"},
    }


def store(kind="store.provisioned"):
    return {
        "event_type": kind, "store_id": str(uuid4()),
        "webhook_meta": {"client_id": CLIENT, "webhook_msg_timestamp": int(time.time()),
                         "webhook_msg_uuid": str(uuid4())},
    }


def signed_post(client, data, *, key=KEY, headers=()):
    body = data if isinstance(data, bytes) else json.dumps(data, indent=2).encode()
    signature = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
    return client.post(PATH, content=body, headers=[
        ("content-type", "application/json"), ("x-uber-signature", signature), *headers,
    ])


@pytest.mark.parametrize("kind", sorted(inbox.ORDER_EVENTS))
def test_retry_is_empty_200_after_commit_only_without_commercial_writes(client, db, kind, caplog):
    data = order(kind)
    with patch("httpx.HTTPTransport.handle_request", side_effect=AssertionError("outbound traffic")):
        for _ in range(2):
            r = signed_post(client, data)
            assert r.status_code == 200 and r.content == b""
    db.expire_all()
    row = db.query(UberWebhookReceipt).one()
    assert row.client_id == CLIENT and row.event_id == data["event_id"]
    assert row.event_type == kind and row.store_id == data["meta"]["user_id"]
    assert row.resource_id == data["meta"]["resource_id"] and row.recibido_en
    for sensitive in ("never-fetch", "do-not-save-contact", KEY):
        assert sensitive not in str(vars(row)) + caplog.text
    for model in (Pedido, Venta, MovimientoInventario):
        assert db.query(model).count() == 0


@pytest.mark.parametrize("kind", sorted(inbox.STORE_EVENTS))
def test_legacy_store_event_is_only_a_receipt(client, db, kind):
    data = store(kind)
    assert signed_post(client, data).status_code == 200
    assert signed_post(client, data).status_code == 200
    row = db.query(UberWebhookReceipt).one()
    assert row.event_id == data["webhook_meta"]["webhook_msg_uuid"]
    assert row.store_id == data["store_id"] and row.resource_id is None


@pytest.mark.parametrize("scale", [1, 1000, 10**6, 10**9])
def test_status_changed_accepts_thin_store_envelope(client, db, scale):
    now = int(time.time())
    data = {"event_type": "store.status.changed", "event_id": str(uuid4()), "event_time": now * scale,
            "meta": {"store_id": str(uuid4()), "status": "pos"}}
    assert signed_post(client, data).status_code == 200
    item = db.query(UberWebhookReceipt).one()
    assert (item.event_time, item.store_id, item.resource_id) == (now, data["meta"]["store_id"], None)


@pytest.mark.parametrize("field,value", [
    ("DEBUG", True), ("RAILWAY_ENVIRONMENT", "uber-sandbox"),
    ("UBER_EATS_PRODUCTION_CLIENT_ID", ""), ("UBER_EATS_PRODUCTION_CLIENT_ID", "synthetic-test-app"),
    ("UBER_EATS_PRODUCTION_WEBHOOK_SECRET", SecretStr("")),
    ("UBER_EATS_PRODUCTION_WEBHOOK_SECRET", SecretStr("weak")),
    ("UBER_EATS_SANDBOX_CLIENT_SECRET", SecretStr(KEY)), ("SECRET_KEY", KEY),
])
def test_requires_distinct_production_configuration(client, db, monkeypatch, field, value):
    monkeypatch.setattr(settings, field, value)
    r = signed_post(client, order())
    assert r.status_code == 503 and KEY not in r.text
    assert db.query(UberWebhookReceipt).count() == 0


def test_signature_and_raw_body_are_mandatory(client, db):
    raw = json.dumps(order()).encode()
    sig = hmac.new(KEY.encode(), raw, hashlib.sha256).hexdigest()
    assert client.post(PATH, content=raw).status_code == 401
    assert client.post(PATH, content=raw + b" ", headers={"X-Uber-Signature": sig}).status_code == 401
    assert signed_post(client, raw, key="test-only" * 6).status_code == 401
    assert signed_post(client, raw, headers=[("X-Uber-Signature", sig)]).status_code == 401
    assert signed_post(client, raw, headers=[("Content-Encoding", "gzip")]).status_code == 415
    assert signed_post(client, b"x" * (MAX_BYTES + 1)).status_code == 413
    assert client.get(PATH).status_code == 405
    assert db.query(UberWebhookReceipt).count() == 0


def test_rejects_malformed_foreign_and_conflicting_notices(client, db):
    data = order()
    now = data["event_time"]
    for raw in (b"{", b"null", b"[]", b"\xff", b'{"event_id":"a","event_id":"b"}',
                b"[" * 1500 + b"]" * 1500):
        assert signed_post(client, raw).status_code == 400
    for patch_data in (
        {"event_time": True}, {"event_time": now + 700}, {"event_time": now - 86500},
        {"event_id": 1}, {"event_id": "abc"}, {"meta": []}, {"meta": {}}, {"webhook_meta": None},
        {"event_type": ["orders.notification"]}, {"event_type": "not-supported"}, {"store_id": str(uuid4())},
        {"extra": float("nan")}, {"extra": float("inf")},
    ):
        assert signed_post(client, {**data, **patch_data}).status_code == 400
    wrong = store()
    wrong["webhook_meta"]["client_id"] = "synthetic-test-app"
    assert signed_post(client, wrong).status_code == 403
    assert signed_post(client, {**data, "webhook_meta": {"client_id": "other"}}).status_code == 403
    assert db.query(UberWebhookReceipt).count() == 0
    assert signed_post(client, data).status_code == 200
    for conflicting in ({"event_type": "orders.cancel"}, {"meta": order()["meta"]}):
        assert signed_post(client, {**data, **conflicting}).status_code == 409
    assert db.query(UberWebhookReceipt).one().event_type == "orders.notification"


def test_storage_failure_allows_retry_and_does_not_echo_data(client, db, caplog):
    data = order()
    with patch.object(db, "commit", side_effect=OperationalError("private-sql", {}, RuntimeError("private-db"))):
        r = signed_post(client, data)
    assert r.status_code == 503 and "private-" not in r.text + caplog.text
    assert db.query(UberWebhookReceipt).count() == 0
    assert signed_post(client, data).status_code == 200
    assert db.query(UberWebhookReceipt).count() == 1
