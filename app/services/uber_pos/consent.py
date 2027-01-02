"""Permiso temporal de un administrador. Verifica la cuenta sin activar la integración."""

import hashlib
import re
import secrets
import time
from urllib.parse import urlencode

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.dependencies import disabled_modules
from app.models.uber_operacion import UberConsent
from app.models.usuario import Usuario, RolUsuario
from app.services.uber_pos import gateway
from app.services.uber_pos.access import Blocked, check_revocation, configured, lock, require


COOKIE = "__Host-jacaranda-uber"
START = "/uber-eats/oauth/inicio"


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _valid(value):
    return bool(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", value))


def is_admin(db, user_id):
    admin = db.get(Usuario, user_id, populate_existing=True)
    return (admin and admin.activo and admin.rol == RolUsuario.ADMINISTRADOR
            and admin.permisos_modulos.get("pos") == "editar" and "pos" not in disabled_modules())


def issue(db: Session, user_id: int):
    account = require("autorizar")
    check_revocation(db, account)
    if not is_admin(db, user_id):
        raise Blocked("Se requiere una cuenta administradora de caja.", 403)
    lock(db, account, "consent")
    record = db.get(UberConsent, (account.client, account.store), populate_existing=True)
    if not record:
        record = UberConsent(**account.key)
        db.add(record)
    ticket = secrets.token_urlsafe(32)
    record.usuario_id = user_id
    record.challenge = _hash(ticket)
    record.expires = int(time.time()) + 90
    record.browser = record.verified = None
    db.commit()
    return {"url": gateway.SITE + START + "?solicitud=" + ticket}


def begin(db, params):
    account = require("autorizar")
    check_revocation(db, account)
    ticket = params.get("solicitud")
    if len(params.multi_items()) != 1 or not _valid(ticket):
        raise Blocked("Solicitud inválida.")
    state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = int(time.time())
    changed = db.execute(update(UberConsent).filter_by(
        **account.key, challenge=_hash(ticket), browser=None,
    ).where(UberConsent.expires > now).values(
        challenge=_hash(state), browser=_hash(browser), expires=now + 600,
    ))
    if changed.rowcount != 1:
        db.rollback()
        raise Blocked("Solicitud vencida o ya utilizada.")
    db.commit()
    return gateway.AUTH + "/authorize?" + urlencode({
        "client_id": account.client, "response_type": "code", "redirect_uri": gateway.SITE + gateway.CALLBACK,
        "scope": gateway.MERCHANT, "state": state,
    }), browser


def finish(db, params, browser):
    account = configured()
    if not account or not account.allows("autorizar") or not _valid(browser):
        return
    check_revocation(db, account)
    states = params.getlist("state")
    if len(states) != 1 or not _valid(states[0]):
        return
    record = db.query(UberConsent).filter_by(**account.key).first()
    if not record:
        return
    uid = record.usuario_id
    marker = _hash(secrets.token_urlsafe(32))
    changed = db.execute(update(UberConsent).filter_by(
        **account.key, usuario_id=uid, challenge=_hash(states[0]), browser=_hash(browser),
    ).where(UberConsent.expires > int(time.time())).values(challenge=marker, browser=None, expires=0))
    # Consumir antes de llamar al proveedor. Los reintentos no vuelven a canjear el código.
    db.commit()
    codes = params.getlist("code")
    if (changed.rowcount != 1 or len(codes) != 1 or "error" in params
            or not re.fullmatch(r"[!-~]{1,4096}", codes[0]) or not is_admin(db, uid)):
        return
    db.commit()
    gateway.verify_merchant(account, codes[0])
    check_revocation(db, account)
    if is_admin(db, uid):
        db.execute(update(UberConsent).filter_by(**account.key, usuario_id=uid, challenge=marker)
                   .values(challenge=None, verified=int(time.time())))
        db.commit()
