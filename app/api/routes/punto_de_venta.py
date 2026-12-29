"""Rutas de punto de venta (POS)."""

from datetime import date
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import desc

from app.core.database import get_db
from app.core.dependencies import (
    disabled_modules, get_current_user, require_admin_or_override, require_permission, require_role,
)
from app.models.usuario import RolUsuario, Usuario
from app.services.reintentos_service import ReintentoDistinto
from app.models.venta import CorteCaja, MetodoPago
from app.models.gasto_fijo import GastoFijo
from app.services.auditoria_service import registrar_evento
from app.schemas.inventario import ProductoCatalogo
from app.services.inventario_service import listar_productos
from app.schemas.venta import (
    VentaCreate, VentaResponse, CorteCajaCreate, CorteCajaResponse,
    CorteCajaResumen, CorteCajaUpdate, CorteCajaAccion,
    VentaEdicion,
    CorteCajaVista, HistorialVentasResponse,
)
from app.services import venta_service as svc
from app.services import ticket_edicion_service

router = APIRouter()


# --- Schemas inline para gastos fijos ---
class GastoFijoCreate(BaseModel):
    concepto: str
    monto: Decimal
    periodicidad: str = "mensual"
    dia_pago: int | None = None
    notas: str | None = None


class GastoFijoResponse(BaseModel):
    id: int
    concepto: str
    monto: Decimal
    periodicidad: str
    dia_pago: int | None
    notas: str | None
    activo: bool
    model_config = {"from_attributes": True}


class MotivoCriticoRequest(BaseModel):
    motivo: str


@router.get("/catalogo", response_model_exclude_none=True)
def catalogo_venta(
    db: Session = Depends(get_db),
    user: Usuario = Depends(get_current_user),
) -> list[ProductoCatalogo]:
    permisos = user.permisos_modulos
    activos = {m for m in ("pos", "cafeteria", "ped") if permisos.get(m) in ("ver", "editar")} - disabled_modules()
    if not activos:
        raise HTTPException(status_code=403, detail="Sin acceso al catálogo de venta")
    productos = [ProductoCatalogo.model_validate(p) for p in listar_productos(db, limit=None)]
    for producto in productos:
        if "pos" not in activos:
            producto.precio_uber_eats = producto.precio_cdmx = None
        if "cafeteria" not in activos:
            producto.precio_cafeteria = None
    return productos


@router.post("/ventas", response_model=VentaResponse, status_code=201)
def crear_venta(
    data: VentaCreate,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_permission("pos", "editar")),
):
    try:
        return svc.procesar_venta(db, data, user.id)
    except ReintentoDistinto as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=e.detalle()) from e
    except svc.VentaRequiereRevision as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/ventas", response_model=list[VentaResponse])
def listar_ventas(
    fecha_inicio: date | None = None,
    fecha_fin: date | None = None,
    limit: int = Query(default=100, le=500),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("pos", "ver")),
):
    return svc.listar_ventas(db, fecha_inicio, fecha_fin, limit)


@router.get("/ventas/historial", response_model=HistorialVentasResponse)
def historial_ventas(
    fecha_inicio: date, fecha_fin: date,
    metodo: MetodoPago | None = None,
    buscar: str = Query("", max_length=100),
    pagina: int = Query(1, ge=1),
    limite: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("pos", "ver")),
):
    try:
        return svc.historial_ventas(db, fecha_inicio, fecha_fin, metodo, buscar, pagina, limite)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/ventas/historial/csv")
def exportar_historial_ventas(
    fecha_inicio: date, fecha_fin: date,
    metodo: MetodoPago | None = None,
    buscar: str = Query("", max_length=100),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("pos", "ver")),
):
    try:
        filas = svc.exportar_historial_ventas(db, fecha_inicio, fecha_fin, metodo, buscar)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return StreamingResponse(filas, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="ventas_{fecha_inicio}_{fecha_fin}.csv"',
    })


@router.get("/ventas/{id}", response_model=VentaResponse)
def obtener_venta(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("pos", "ver")),
):
    try:
        return svc.obtener_venta(db, id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/ventas/{id}/ticket")
def obtener_ticket(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("pos", "ver")),
):
    try:
        return svc.generar_ticket(db, id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/ventas/{id}/edicion")
def contexto_edicion_ticket(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("pos", "editar")),
):
    try:
        return ticket_edicion_service.contexto_edicion(db, id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.patch("/ventas/{id}", response_model=VentaResponse)
def editar_ticket(
    id: int,
    data: VentaEdicion,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_admin_or_override("pos", "editar ticket", require_password=True)),
):
    try:
        return ticket_edicion_service.editar_ticket(db, id, data, user.id)
    except ticket_edicion_service.EdicionDesactualizada as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/ventas/{id}/ticket/pdf")
def ticket_pdf(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("pos", "ver")),
):
    """Descarga ticket de venta en PDF."""
    from app.services import pdf_service
    try:
        ticket_data = svc.generar_ticket(db, id)
        buf = pdf_service.generar_ticket_pdf(ticket_data)
        return StreamingResponse(
            buf, media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename=ticket_{ticket_data['folio']}.pdf"},
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/ventas/{id}/cancelar", response_model=VentaResponse)
def cancelar_venta(
    id: int,
    data: MotivoCriticoRequest,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_admin_or_override("pos", "cancelar venta")),
):
    motivo = data.motivo.strip()
    if len(motivo) < 5:
        raise HTTPException(status_code=422, detail="El motivo debe tener al menos 5 caracteres")
    try:
        return svc.cancelar_venta(db, id, user.id, motivo=motivo)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Corte de caja ---

@router.get("/corte-caja/vista", response_model=CorteCajaVista)
def vista_corte(
    fecha: date | None = None,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("corte", "ver")),
):
    return svc.vista_corte_caja(db, fecha)

@router.post("/corte-caja", response_model=CorteCajaResponse, status_code=201)
def realizar_corte(
    data: CorteCajaCreate,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_permission("corte", "editar")),
):
    if data.permitir_repetir:
        raise HTTPException(
            status_code=400,
            detail="Para corregir un corte usa Reabrir, no registres uno duplicado",
        )
    try:
        return svc.realizar_corte_caja(db, data, user.id)
    except svc.TurnoCambiado as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/corte-caja/resumen", response_model=CorteCajaResumen)
def resumen_corte(
    fecha: date | None = None,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("corte", "ver")),
):
    return svc.resumen_corte_caja(db, fecha)


@router.get("/corte-caja/ventas", response_model=list[VentaResponse])
def ventas_del_turno(
    fecha: date | None = None,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("corte", "ver")),
):
    """Ventas del periodo que corresponde al siguiente corte de turno."""
    return svc.ventas_periodo_corte(db, fecha)


@router.get("/cortes-caja", response_model=list[CorteCajaResponse])
def historial_cortes(
    limit: int = Query(default=30, le=100),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("corte", "ver")),
):
    """Historial de cortes de caja."""
    return db.query(CorteCaja).order_by(desc(CorteCaja.fecha)).limit(limit).all()


@router.put("/cortes-caja/{corte_id}", response_model=CorteCajaResponse)
def actualizar_corte(
    corte_id: int,
    data: CorteCajaUpdate,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_admin_or_override("corte", "editar corte de caja", require_password=True)),
):
    try:
        return svc.actualizar_corte_caja(db, corte_id, data, user.id)
    except ValueError as e:
        raise HTTPException(status_code=400 if "no encontrado" not in str(e).lower() else 404, detail=str(e))


@router.post("/cortes-caja/{corte_id}/reabrir", response_model=CorteCajaResponse)
def reabrir_corte(
    corte_id: int,
    data: CorteCajaAccion,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_admin_or_override("corte", "reabrir corte de caja", require_password=True)),
):
    try:
        return svc.cambiar_estado_corte_caja(db, corte_id, "reabierto", data.motivo, user.id)
    except ValueError as e:
        raise HTTPException(status_code=400 if "no encontrado" not in str(e).lower() else 404, detail=str(e))


@router.post("/cortes-caja/{corte_id}/cancelar", response_model=CorteCajaResponse)
def cancelar_corte(
    corte_id: int,
    data: CorteCajaAccion,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_admin_or_override("corte", "cancelar corte de caja", require_password=True)),
):
    try:
        return svc.cambiar_estado_corte_caja(db, corte_id, "cancelado", data.motivo, user.id)
    except ValueError as e:
        raise HTTPException(status_code=400 if "no encontrado" not in str(e).lower() else 404, detail=str(e))


# --- Gastos fijos ---

@router.get("/gastos-fijos", response_model=list[GastoFijoResponse])
def listar_gastos_fijos(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, le=500),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_role(RolUsuario.ADMINISTRADOR)),
):
    return db.query(GastoFijo).filter(GastoFijo.activo.is_(True)).offset(skip).limit(limit).all()


@router.get("/gastos-fijos/inactivos", response_model=list[GastoFijoResponse])
def listar_gastos_fijos_inactivos(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, le=500),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("papelera", "ver")),
):
    return db.query(GastoFijo).filter(GastoFijo.activo.is_(False)).offset(skip).limit(limit).all()


@router.post("/gastos-fijos", response_model=GastoFijoResponse, status_code=201)
def crear_gasto_fijo(
    data: GastoFijoCreate,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_role(RolUsuario.ADMINISTRADOR)),
):
    gasto = GastoFijo(**data.model_dump())
    db.add(gasto)
    db.commit()
    db.refresh(gasto)
    return gasto


@router.put("/gastos-fijos/{id}", response_model=GastoFijoResponse)
def actualizar_gasto_fijo(
    id: int,
    data: GastoFijoCreate,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_admin_or_override("corte", "editar gasto fijo")),
):
    gasto = db.query(GastoFijo).filter(GastoFijo.id == id).first()
    if not gasto:
        raise HTTPException(status_code=404, detail="Gasto no encontrado")
    _ALLOWED_FIELDS = {"concepto", "monto", "periodicidad", "dia_pago", "notas"}
    for key, value in data.model_dump().items():
        if key not in _ALLOWED_FIELDS:
            continue
        setattr(gasto, key, value)
    db.commit()
    db.refresh(gasto)
    return gasto


@router.delete("/gastos-fijos/{id}")
def eliminar_gasto_fijo(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_admin_or_override("corte", "desactivar gasto fijo")),
):
    gasto = db.query(GastoFijo).filter(GastoFijo.id == id).first()
    if not gasto:
        raise HTTPException(status_code=404, detail="Gasto no encontrado")
    gasto.activo = False
    db.commit()
    return {"ok": True}


@router.post("/gastos-fijos/{id}/reactivar", response_model=GastoFijoResponse)
def reactivar_gasto_fijo(
    id: int,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_admin_or_override("papelera", "reactivar gasto fijo")),
):
    gasto = db.query(GastoFijo).filter(GastoFijo.id == id).first()
    if not gasto:
        raise HTTPException(status_code=404, detail="Gasto no encontrado")
    if gasto.activo:
        raise HTTPException(status_code=400, detail="El gasto ya está activo")
    gasto.activo = True
    registrar_evento(
        db,
        usuario_id=user.id,
        usuario_nombre=user.nombre,
        accion="actualizar",
        modulo="papelera",
        entidad="gasto_fijo",
        entidad_id=id,
        datos_anteriores={"activo": False},
        datos_nuevos={"activo": True, "accion": "reactivar gasto fijo"},
        commit=False,
    )
    db.commit()
    db.refresh(gasto)
    return gasto
