"""Production receipt only. Never fetch resource_href or act on a store or order."""

import json
from time import time
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.uber_webhook import UberWebhookReceipt


STORE_EVENTS = {"store.provisioned", "store.deprovisioned", "store.menu_refresh_request", "store.status.changed"}
ORDER_EVENTS = {
    "orders.notification", "orders.scheduled.notification", "orders.failure", "orders.cancel",
    "orders.release", "orders.fulfillment_issues.resolved", "order.fulfillment_issues.resolved",
    "orders.customer_order_edit", "delivery.state_changed",
}


class WrongApplication(ValueError):
    pass


class EventConflict(ValueError):
    pass


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError
        fields[key] = value
    return fields


def _invalid_constant(value):
    # Python's JSON decoder otherwise allows NaN and infinities.
    raise ValueError


def _uuid(value) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError
    parsed = UUID(value)
    if not parsed.int or str(parsed) != value.lower():
        raise ValueError
    return str(parsed)


def _unix_seconds(value) -> int:
    # Uber uses seconds for orders and can use ms, µs or ns for store events.
    if type(value) is not int:
        raise ValueError
    for divisor in (10**9, 10**6, 10**3, 1):
        if value >= divisor * 10**9:
            return value // divisor
    raise ValueError


def parse_receipt(raw: bytes, client_id: str) -> UberWebhookReceipt:
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    if not isinstance(data, dict):
        raise ValueError
    kind = data.get("event_type")
    meta = data.get("meta", {})
    delivery = data.get("webhook_meta", {})
    if not isinstance(kind, str) or not isinstance(meta, dict) or not isinstance(delivery, dict):
        raise ValueError
    for section in (data, meta, delivery):
        if "client_id" in section and section["client_id"] != client_id:
            raise WrongApplication

    # Order-style envelopes may lack a client ID. Their audience is bound by the
    # application-specific HMAC. Older store notifications carry it explicitly.
    resource_id = None
    if kind in ORDER_EVENTS or (kind == "store.status.changed" and "event_id" in data):
        event_id = _uuid(data.get("event_id"))
        timestamp = _unix_seconds(data.get("event_time"))
        if kind in ORDER_EVENTS:
            store_id = _uuid(meta.get("user_id"))
            resource_id = _uuid(meta.get("resource_id"))
        else:
            store_id = _uuid(meta.get("store_id"))
    elif kind in STORE_EVENTS:
        if not delivery.get("client_id"):
            raise ValueError
        store_id = _uuid(data.get("store_id"))
        event_id = _uuid(delivery.get("webhook_msg_uuid"))
        timestamp = _unix_seconds(delivery.get("webhook_msg_timestamp"))
    else:
        raise ValueError

    for section in (data, meta):
        if "store_id" in section and _uuid(section["store_id"]) != store_id:
            raise ValueError
    now = int(time())
    if not now - 86400 <= timestamp <= now + 300:
        raise ValueError
    return UberWebhookReceipt(
        client_id=client_id, event_id=event_id, event_type=kind, event_time=timestamp,
        store_id=store_id, resource_id=resource_id,
    )


def persist_receipt(db: Session, event: UberWebhookReceipt) -> None:
    # The primary key arbitrates concurrent deliveries, including across workers.
    try:
        db.add(event)
        db.commit()
    except IntegrityError:
        db.rollback()
        previous = db.get(UberWebhookReceipt, (event.client_id, event.event_id))
        if previous is None:
            raise
        if (previous.event_type, previous.store_id, previous.resource_id) != (
            event.event_type, event.store_id, event.resource_id
        ):
            raise EventConflict from None
