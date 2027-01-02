"""Rutas de gestión de clientes."""

from decimal import Decimal
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.models.cliente import Cliente
from app.models.usuario import Usuario
from app.schemas.cliente import ClienteCreate, ClienteUpdate, ClienteResponse, ClienteSelector
from app.services import lealtad_service

router = APIRouter()


@router.post("/", response_model=ClienteResponse, status_code=201)
def crear_cliente(
    data: ClienteCreate,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "editar")),
):
    cliente = Cliente(**data.model_dump())
    db.add(cliente)
    db.flush()
    if cliente.cliente_frecuente:
        lealtad_service.generar_tarjeta_qr(db, cliente.id)
    db.commit()
    db.refresh(cliente)
    return cliente


@router.get("/", response_model=list[ClienteResponse])
def listar_clientes(
    q: str | None = Query(None, description="Buscar por nombre o teléfono"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "ver")),
):
    query = db.query(Cliente).filter(Cliente.activo.is_(True))
    if q:
        query = query.filter(
            Cliente.nombre.ilike(f"%{q}%") | Cliente.telefono.ilike(f"%{q}%")
        )
    return query.order_by(Cliente.nombre, Cliente.id).offset(skip).limit(limit).all()


@router.get("/selector", response_model=list[ClienteSelector], response_model_exclude_none=True)
def selector_clientes(
    uso: Literal["pos", "ped"],
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "ver")),
):
    """La caja necesita los puntos y los pedidos necesitan el teléfono."""
    campo = Cliente.puntos_acumulados if uso == "pos" else Cliente.telefono
    return db.query(Cliente.id, Cliente.nombre, campo).filter(
        Cliente.activo.is_(True),
    ).order_by(Cliente.nombre, Cliente.id).offset(skip).limit(limit).all()


@router.get("/{id}", response_model=ClienteResponse)
def obtener_cliente(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "ver")),
):
    cliente = db.query(Cliente).filter(Cliente.id == id).first()
    if not cliente:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")
    return cliente


@router.put("/{id}", response_model=ClienteResponse)
def actualizar_cliente(
    id: int,
    data: ClienteUpdate,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "editar")),
):
    cliente = db.query(Cliente).filter(Cliente.id == id).first()
    if not cliente:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")
    _ALLOWED_FIELDS = {"nombre", "telefono", "email", "rfc", "razon_social",
                        "regimen_fiscal", "domicilio_fiscal_cp", "uso_cfdi",
                        "fecha_cumpleanos", "cliente_frecuente", "notas",
                        "activo"}
    for key, value in data.model_dump(exclude_unset=True).items():
        if key not in _ALLOWED_FIELDS:
            continue
        setattr(cliente, key, value)
    if cliente.cliente_frecuente and not cliente.tarjeta_qr:
        lealtad_service.generar_tarjeta_qr(db, cliente.id)
    db.commit()
    db.refresh(cliente)
    return cliente


@router.get("/{id}/facturas")
def facturas_cliente(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "ver")),
):
    from app.models.facturacion import CFDIComprobante
    return db.query(CFDIComprobante).filter(CFDIComprobante.cliente_id == id).all()


@router.get("/{id}/historial")
def historial_cliente(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "ver")),
):
    from app.services.reportes_service import historial_compras_cliente
    return historial_compras_cliente(db, id)


@router.get("/{id}/historial-completo")
def historial_cliente_completo(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "ver")),
):
    try:
        data = lealtad_service.historial_cliente_completo(db, id)
        db.commit()
        return data
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/{id}/puntos")
def consultar_puntos(
    id: int,
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "ver")),
):
    """Consulta puntos acumulados y su valor en pesos."""
    cliente = db.query(Cliente).filter(Cliente.id == id).first()
    if not cliente:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")
    config = lealtad_service.obtener_configuracion(db)
    expiracion = lealtad_service.aplicar_expiracion_puntos(db, cliente, config)
    if expiracion["puntos_expirados"]:
        db.commit()
        db.refresh(cliente)
    valor_punto = lealtad_service.valor_punto(config)
    return {
        "puntos": cliente.puntos_acumulados,
        "valor_punto": float(valor_punto),
        "descuento_disponible": float(Decimal(str(cliente.puntos_acumulados)) * valor_punto),
        "cliente_frecuente": cliente.cliente_frecuente,
        "monto_lealtad_acumulado": float(cliente.monto_lealtad_acumulado or 0),
        "recompensa": lealtad_service.progreso_recompensa(cliente, config),
    }


@router.post("/{id}/canjear-puntos")
def canjear_puntos(
    id: int,
    puntos: int = Query(..., gt=0),
    db: Session = Depends(get_db),
    _user: Usuario = Depends(require_permission("listas", "editar")),
):
    """Cotiza un canje; el descuento real se aplica al crear la venta."""
    cliente = db.query(Cliente).filter(Cliente.id == id).first()
    if not cliente:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")
    config = lealtad_service.obtener_configuracion(db)
    expiracion = lealtad_service.aplicar_expiracion_puntos(db, cliente, config)
    if expiracion["puntos_expirados"]:
        db.commit()
        db.refresh(cliente)
    if puntos > cliente.puntos_acumulados:
        raise HTTPException(
            status_code=400,
            detail=f"Puntos insuficientes: tiene {cliente.puntos_acumulados}, pidió {puntos}",
        )
    descuento = float(
        Decimal(str(puntos))
        * lealtad_service.valor_punto(config)
    )
    return {
        "puntos_canjeados": puntos,
        "descuento": descuento,
        "puntos_restantes": cliente.puntos_acumulados - puntos,
        "requiere_venta": True,
        "mensaje": "El canje se descuenta al registrar la venta con puntos_canjeados",
    }
