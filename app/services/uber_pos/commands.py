"""Registrar la intención antes de enviar. Un resultado ambiguo siempre bloquea el reenvío."""

import time

from sqlalchemy.exc import IntegrityError

from app.models.uber_operacion import UberCommand
from app.services.uber_pos import gateway
from app.services.uber_pos.access import Blocked, check_revocation, digest, lock, require


UNRESOLVED = {"enviando", "incierta", "esperando_aviso"}


def history(db, account, target):
    return db.query(UberCommand).filter_by(**account.key, target=target).order_by(
        UberCommand.created.desc(), UberCommand.request_id.desc()
    ).populate_existing().all()


def result(row, duplicate=False):
    return {"accion": row.action, "estado": row.estado, "repetida": duplicate}


def replay(db, account, user, target, form):
    row = db.get(UberCommand, str(form.solicitud), populate_existing=True)
    if not row:
        return None
    if (row.client_id != account.client or row.store_id != account.store or user != row.usuario_id
            or row.target != target or row.fingerprint != digest(form.model_dump(mode="json"))):
        raise Blocked("Esta solicitud ya se utilizó en otra operación.")
    return result(row, True)


def claim(db, account, user, target, form, desired=None):
    """El llamante debe volver a validar su lectura bajo el mismo bloqueo."""
    lock(db, account, target)
    check_revocation(db, account)
    if replay(db, account, user, target, form):
        raise Blocked("La solicitud ya está registrada. Actualiza el estado.")
    if any(row.estado in UNRESOLVED for row in history(db, account, target)):
        raise Blocked("Hay una acción sin confirmar. Revisa el resultado antes de continuar.")
    command = UberCommand(
        request_id=str(form.solicitud), **account.key, usuario_id=user, target=target,
        action=form.accion, fingerprint=digest(form.model_dump(mode="json")),
        estado="enviando", created=time.time_ns() // 1000, desired=desired,
    )
    key = command.request_id
    db.add(command)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise Blocked("Solicitud ya registrada. Actualiza antes de continuar.") from None
    return key


def dispatch(db, account, target, operation, request_id, send, *, wait_notice=False):
    # Ninguna llamada al proveedor se repite tras perder la conexión o reiniciar.
    try:
        require(operation, account)
        check_revocation(db, account)
        db.commit()
        send()
    except gateway.ProviderError as exc:
        status = "incierta" if exc.uncertain else "rechazada"
    except Blocked:
        status = "rechazada"
    else:
        status = "esperando_aviso" if wait_notice else "confirmada"
    lock(db, account, target)
    command = db.get(UberCommand, request_id, populate_existing=True)
    if command.estado == "enviando":
        command.estado = status
    output = result(command)
    db.commit()
    return output
