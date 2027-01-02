"""Recepción pasiva de Uber Eats en producción, independiente del POS y de TEST."""

import hashlib
import hmac
import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.uber_webhook import UberWebhookReceipt
from app.services import uber_webhook as inbox


router = APIRouter()
MAX_BYTES = 64 * 1024


async def _signed_receipt(request: Request) -> UberWebhookReceipt:
    client_id = settings.UBER_EATS_PRODUCTION_CLIENT_ID.strip()
    secret = settings.UBER_EATS_PRODUCTION_WEBHOOK_SECRET.get_secret_value()
    if (
        not settings.is_production or not client_id or len(client_id) > 160
        or client_id == settings.UBER_EATS_SANDBOX_CLIENT_ID.strip()
        or not secret.isascii() or len(secret.strip()) < 32 or secret != secret.strip()
        or secret in (settings.UBER_EATS_SANDBOX_CLIENT_SECRET.get_secret_value(), settings.SECRET_KEY)
    ):
        raise HTTPException(503, "Recepción de Uber no configurada.")
    if request.headers.getlist("content-encoding") not in ([], ["identity"]):
        raise HTTPException(415, "Codificación no permitida.")
    signatures = request.headers.getlist("x-uber-signature")
    if len(signatures) != 1 or not re.fullmatch("[0-9a-f]{64}", signatures[0]):
        raise HTTPException(401, "Firma de Uber no válida.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Aviso demasiado grande.")
        body.extend(chunk)
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signatures[0]):
        raise HTTPException(401, "Firma de Uber no válida.")
    try:
        return inbox.parse_receipt(bytes(body), client_id)
    except inbox.WrongApplication:
        raise HTTPException(403, "Aviso de otra aplicación.") from None
    except (ValueError, RecursionError):
        raise HTTPException(400, "Aviso de Uber no válido.") from None


@router.post("/webhook", response_class=Response, status_code=200)
def receive_webhook(
    event: UberWebhookReceipt = Depends(_signed_receipt),
    db: Session = Depends(get_db),
) -> Response:
    """An empty 200 confirms durable receipt only, never order acceptance."""
    try:
        inbox.persist_receipt(db, event)
    except inbox.EventConflict:
        raise HTTPException(409, "El identificador ya corresponde a otro aviso.") from None
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(503, "No se pudo registrar el aviso. Uber puede reintentar.") from None
    return Response(status_code=200)
