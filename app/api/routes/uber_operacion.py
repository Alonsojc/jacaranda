"""Controles de caja protegidos. Ninguna ruta activa o vincula una tienda."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.models.uber_operacion import UberConsent
from app.models.usuario import RolUsuario, Usuario
from app.services.uber_pos import access, catalog, consent, gateway, orders


router = APIRouter()
operator = require_permission("pos", "editar")


def admin(user: Usuario = Depends(operator)):
    if user.rol != RolUsuario.ADMINISTRADOR:
        raise access.Blocked("Se requiere una cuenta administradora.", 403)
    return user


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmado: StrictBool

    @model_validator(mode="after")
    def check_confirmation(self):
        if not self.confirmado:
            raise ValueError("Se requiere confirmación.")
        return self


class Command(Confirm):
    solicitud: UUID
    revision: str = Field(pattern=r"^[0-9]{10}\.[a-f0-9]{64}$")


class OrderAction(Command):
    accion: Literal["aceptar", "rechazar", "listo", "cancelar", "verificar", "registrar"]
    motivo: str | None = Field(None, max_length=40)

    @model_validator(mode="after")
    def check_reason(self):
        if self.accion in {"rechazar", "cancelar"}:
            if self.motivo not in gateway.REASONS:
                raise ValueError("Elige un motivo específico.")
        elif self.motivo is not None:
            raise ValueError("No corresponde indicar un motivo.")
        return self


class MenuAction(Command):
    accion: Literal["asociar", "desasociar", "precio", "agotar", "disponible", "pausar", "reanudar", "verificar"]
    articulo: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,160}$")
    producto_id: int | None = Field(None, strict=True, ge=1, le=2147483647)

    @model_validator(mode="after")
    def check_item(self):
        item = self.accion not in {"pausar", "reanudar", "verificar"}
        if item != bool(self.articulo) or item != bool(self.producto_id):
            raise ValueError("Revisa el artículo y la presentación.")
        return self


@router.get("/estado")
def status(db: Session = Depends(get_db), user: Usuario = Depends(operator)):
    account = access.configured()
    manager = user.rol == RolUsuario.ADMINISTRADOR
    revoked = bool(account and access.revoked(db, account))
    if revoked:
        account = None
    mode = account.mode if account else "off"
    result = {
        "modo": mode if manager or mode == "operate" else "off",
        "pedidos": bool(account and account.allows("pedidos")),
        "desvinculada": revoked,
        "motivos": gateway.REASONS,
    }
    if manager:
        row = db.get(UberConsent, (account.client, account.store)) if account else None
        result.update(
            autorizar=bool(account and account.allows("autorizar")),
            verificada=row.verified if row else None, consulta=bool(account and account.allows("leer")),
            menu=bool(account and account.allows("menu")), ventas=bool(account and account.allows("ventas")),
        )
    return result


@router.post("/autorizar")
def authorize(form: Confirm, db: Session = Depends(get_db), user: Usuario = Depends(admin)):
    return consent.issue(db, user.id)


def read_orders(user: Usuario = Depends(operator)):
    if user.rol != RolUsuario.ADMINISTRADOR:
        access.require("pedidos")
    return user


@router.get("/pedidos")
def inbox(db: Session = Depends(get_db), user: Usuario = Depends(read_orders)):
    return orders.inbox(db, access.require("leer"))


@router.get("/tienda")
def store_status(db: Session = Depends(get_db), user: Usuario = Depends(read_orders)):
    account = access.require("leer")
    access.check_revocation(db, account)
    db.commit()
    current = gateway.status(account)
    access.check_revocation(db, account)
    return current


@router.get("/pedidos/{pedido_id}")
def detail(pedido_id: UUID, db: Session = Depends(get_db), user: Usuario = Depends(read_orders)):
    return orders.detail(db, access.require("leer"), user, str(pedido_id))


@router.post("/pedidos/{pedido_id}")
def action(pedido_id: UUID, form: OrderAction, db: Session = Depends(get_db), user: Usuario = Depends(operator)):
    return orders.act(db, access.require("pedidos"), user, str(pedido_id), form)


@router.get("/menu")
def menu(db: Session = Depends(get_db), user: Usuario = Depends(admin)):
    return catalog.read(db, access.require("leer"), user.id)


@router.post("/menu")
def update_menu(form: MenuAction, db: Session = Depends(get_db), user: Usuario = Depends(admin)):
    return catalog.change(db, access.require("leer"), user.id, form)
