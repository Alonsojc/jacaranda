"""Servicio de tracking de entregas."""

from sqlalchemy.orm import Session
from sqlalchemy import func

from app.core.time_utils import operation_day_bounds, operation_today
from app.models.pedido import Pedido, EstadoPedido
from app.services.pedido_service import cambiar_estado_pedido


def marcar_en_ruta(
    db: Session,
    pedido_id: int,
    repartidor_nombre: str,
    repartidor_telefono: str | None = None,
    usuario_id: int | None = None,
) -> Pedido:
    pedido = cambiar_estado_pedido(
        db, pedido_id, EstadoPedido.EN_RUTA, usuario_id,
        commit=False, estado_requerido=EstadoPedido.LISTO,
    )
    pedido.repartidor_nombre = repartidor_nombre
    pedido.repartidor_telefono = repartidor_telefono
    db.commit()
    db.refresh(pedido)
    return pedido


def marcar_entregado(db: Session, pedido_id: int, usuario_id: int | None = None) -> Pedido:
    return cambiar_estado_pedido(
        db, pedido_id, EstadoPedido.ENTREGADO, usuario_id,
        estado_requerido=EstadoPedido.EN_RUTA,
    )


def pedidos_en_ruta(db: Session) -> list[Pedido]:
    return (
        db.query(Pedido)
        .filter(Pedido.estado == EstadoPedido.EN_RUTA)
        .order_by(Pedido.en_ruta_en.asc())
        .all()
    )


def tracking_pedido(db: Session, folio: str) -> dict:
    """El folio permite ver el avance sin exponer datos del cliente o del repartidor."""
    pedido = db.query(Pedido).filter(Pedido.folio == folio).first()
    if not pedido:
        raise ValueError("Pedido no encontrado")
    return {
        "folio": pedido.folio,
        "estado": pedido.estado.value,
        "fecha_entrega": pedido.fecha_entrega,
        "hora_entrega": pedido.hora_entrega,
        "en_ruta_en": pedido.en_ruta_en,
        "entregado_en": pedido.entregado_en,
    }


def dashboard_delivery(db: Session) -> dict:
    hoy = operation_today()
    inicio_hoy, fin_hoy = operation_day_bounds(hoy)

    en_ruta = (
        db.query(func.count(Pedido.id))
        .filter(Pedido.estado == EstadoPedido.EN_RUTA)
        .scalar()
    )

    listos_para_envio = (
        db.query(func.count(Pedido.id))
        .filter(Pedido.estado == EstadoPedido.LISTO)
        .scalar()
    )

    # Contar y promediar el mismo conjunto, excluyendo recogidas en mostrador.
    entregas_hoy = (
        db.query(Pedido.en_ruta_en, Pedido.entregado_en)
        .filter(Pedido.estado == EstadoPedido.ENTREGADO)
        .filter(Pedido.en_ruta_en.isnot(None))
        .filter(Pedido.entregado_en >= inicio_hoy, Pedido.entregado_en <= fin_hoy)
        .all()
    )
    minutos = [(llegada - salida).total_seconds() / 60 for salida, llegada in entregas_hoy]
    tiempo_promedio = round(sum(minutos) / len(minutos), 1) if minutos else 0.0

    return {
        "en_ruta": en_ruta,
        "listos_para_envio": listos_para_envio,
        "entregados_hoy": len(entregas_hoy),
        "tiempo_promedio_entrega_min": tiempo_promedio,
    }
