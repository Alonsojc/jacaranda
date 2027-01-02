"""El panel y los avisos no conceden permiso para operar una tienda."""

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import bloquear_transaccion
from app.models.uber_webhook import UberWebhookReceipt


class Blocked(HTTPException):
    def __init__(self, message: str, status: int = 409):
        super().__init__(status, message)


@dataclass(frozen=True)
class Identity:
    client: str
    store: str
    mode: str
    since: int

    @property
    def key(self):
        return {"client_id": self.client, "store_id": self.store}

    def allows(self, operation: str) -> bool:
        if operation == "autorizar":
            return self.mode == "authorize"
        if self.mode not in {"review", "operate"}:
            return False
        if operation == "leer":
            return True
        if self.mode != "operate" or not 0 < self.since <= time.time():
            return False
        return {
            "pedidos": settings.UBER_EATS_PRODUCTION_ORDERS,
            "menu": settings.UBER_EATS_PRODUCTION_MENU,
            "ventas": settings.UBER_EATS_PRODUCTION_ORDERS and settings.UBER_EATS_PRODUCTION_SALES,
        }.get(operation, False)


def configured() -> Identity | None:
    client = settings.UBER_EATS_PRODUCTION_CLIENT_ID
    store = settings.UBER_EATS_PRODUCTION_STORE_ID
    mode = settings.UBER_EATS_PRODUCTION_MODE
    signing = settings.UBER_EATS_PRODUCTION_WEBHOOK_SECRET.get_secret_value()
    secret = settings.UBER_EATS_PRODUCTION_CLIENT_SECRET.get_secret_value()
    if (
        not settings.is_production or not settings.UBER_EATS_PRODUCTION_APPROVED
        or mode not in {"authorize", "review", "operate"} or settings.UBER_EATS_SANDBOX_ENABLED
        or not re.fullmatch(r"[a-zA-Z0-9_-]{8,160}", client)
        or client == settings.UBER_EATS_SANDBOX_CLIENT_ID.strip()
        or store.lower() == settings.UBER_EATS_SANDBOX_STORE_ID.strip().lower()
        or not re.fullmatch(r"[!-~]{16,512}", secret)
        or not re.fullmatch(r"[!-~]{32,512}", signing)
        or len({secret, signing, settings.SECRET_KEY, settings.UBER_EATS_SANDBOX_CLIENT_SECRET.get_secret_value()}) != 4
    ):
        return None
    try:
        if not UUID(store).int or str(UUID(store)) != store:
            return None
    except ValueError:
        return None
    return Identity(client, store, mode, settings.UBER_EATS_PRODUCTION_SINCE)


def require(operation: str, expected: Identity | None = None) -> Identity:
    account = configured()
    if not account or (expected and expected != account) or not account.allows(operation):
        raise Blocked("Esta operación de Uber Eats está deshabilitada en el servidor.", 403)
    return account


def revoked(db: Session, account: Identity) -> bool:
    # Una desvinculación exige una revisión y una nueva fecha de inicio en el servidor.
    return db.query(UberWebhookReceipt.event_id).filter_by(**account.key, event_type="store.deprovisioned").filter(
        UberWebhookReceipt.event_time >= account.since
    ).first() is not None


def check_revocation(db: Session, account: Identity):
    if revoked(db, account):
        raise Blocked("Uber informó una desvinculación. Revisa la cuenta antes de continuar.")


def lock(db: Session, account: Identity, target: str) -> None:
    key = hashlib.sha256(f"{account.client}|{account.store}|{target}".encode()).digest()
    bloquear_transaccion(db, 110702, int.from_bytes(key[:4], signed=True))


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def preview(account: Identity, user_id: int, target: str, data, stamp: int | None = None) -> str:
    issued = int(time.time()) if stamp is None else stamp
    message = digest([account.key, account.mode, account.since, user_id, target, issued, data])
    mac = hmac.digest(settings.SECRET_KEY.encode(), ("uber-pos:" + message).encode(), "sha256")
    return f"{issued}.{mac.hex()}"


def verify_preview(account: Identity, user_id: int, target: str, data, token: str) -> None:
    if re.fullmatch(r"[0-9]{10}\.[0-9a-f]{64}", token):
        issued = int(token[:10])
        if 0 <= time.time() - issued <= 120 and hmac.compare_digest(token, preview(account, user_id, target, data, issued)):
            return
    raise Blocked("Cambió la información o venció la revisión. Vuelve a abrirla antes de confirmar.")
