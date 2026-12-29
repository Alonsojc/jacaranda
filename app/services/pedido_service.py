"""Servicio de gestión de pedidos."""

from collections import Counter
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func, or_

from app.core.config import settings
from app.core.database import bloquear_transaccion
from app.core.time_utils import operation_today
from app.models.inventario import Producto
from app.models.pedido import Pedido, DetallePedido, EstadoPedido, OrigenPedido
from app.schemas.pedido import PedidoCreate, PedidoUpdate
from app.services.auditoria_service import registrar_evento
from app.services.inventario_service import bloquear_productos, registrar_movimientos_venta
from app.services.reintentos_service import ReintentoDistinto, huella_solicitud


# Las anulaciones pasan por cancelar_pedido, con autorización y motivo.
_TRANSICIONES_ESTADO: dict[EstadoPedido, set[EstadoPedido]] = {
    EstadoPedido.RECIBIDO: {EstadoPedido.CONFIRMADO},
    EstadoPedido.CONFIRMADO: {
        EstadoPedido.ENTREGADO,
        EstadoPedido.EN_PREPARACION,
    },
    EstadoPedido.EN_PREPARACION: {
        EstadoPedido.ENTREGADO,
        EstadoPedido.LISTO,
    },
    EstadoPedido.LISTO: {
        EstadoPedido.EN_RUTA,
        EstadoPedido.ENTREGADO,
    },
    EstadoPedido.EN_RUTA: {EstadoPedido.ENTREGADO},
    EstadoPedido.ENTREGADO: set(),
    EstadoPedido.CANCELADO: set(),
}

_ESTADOS_QUE_RESERVAN = (
    EstadoPedido.RECIBIDO,
    EstadoPedido.CONFIRMADO,
    EstadoPedido.EN_PREPARACION,
    EstadoPedido.LISTO,
    EstadoPedido.EN_RUTA,
)


def _capacidad_diaria() -> int:
    value = getattr(settings, "PEDIDOS_CAPACIDAD_DIARIA", 0)
    if isinstance(value, int):
        return max(value, 0)
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def _generar_folio_pedido(db: Session) -> str:
    # Una sola serie para mostrador y WhatsApp, incluso cuando aún no hay pedidos.
    bloquear_transaccion(db, 674324, 1)
    ultimo = db.query(Pedido.folio).order_by(Pedido.id.desc()).first()
    numero = (int(ultimo.folio.replace("P-", "")) + 1) if ultimo else 1
    return f"P-{numero:05d}"


def stock_reservado_producto(
    db: Session,
    producto_id: int,
    exclude_pedido_id: int | None = None,
) -> int:
    """Cantidad comprometida en pedidos activos."""
    query = (
        db.query(func.coalesce(func.sum(DetallePedido.cantidad), 0))
        .join(Pedido, Pedido.id == DetallePedido.pedido_id)
        .filter(
            DetallePedido.producto_id == producto_id,
            Pedido.estado.in_(_ESTADOS_QUE_RESERVAN),
            Pedido.fecha_entrega >= operation_today(),
        )
    )
    if exclude_pedido_id:
        query = query.filter(Pedido.id != exclude_pedido_id)
    return int(query.scalar() or 0)


def _validar_capacidad_diaria(db: Session, fecha_entrega: date) -> None:
    capacidad = _capacidad_diaria()
    if capacidad <= 0:
        return
    activos = db.query(func.count(Pedido.id)).filter(
        Pedido.fecha_entrega == fecha_entrega,
        Pedido.estado.in_(_ESTADOS_QUE_RESERVAN),
    ).scalar() or 0
    if activos >= capacidad:
        raise ValueError(
            f"Capacidad diaria llena para {fecha_entrega.isoformat()} "
            f"({activos}/{capacidad} pedidos activos)"
        )


def _validar_stock_reservado(db: Session, data: PedidoCreate) -> None:
    productos = {d.producto_id for d in data.detalles if d.producto_id is not None}
    if productos:
        activos = db.query(Producto.id).filter(Producto.id.in_(productos), Producto.activo.is_(True))
        faltantes = productos.difference(pid for pid, in activos)
        if faltantes:
            raise ValueError(f"Producto {min(faltantes)} no encontrado o inactivo")


def _mismo_pedido_anterior(pedido: Pedido, data: PedidoCreate) -> bool:
    def partidas(detalles):
        return Counter((d.producto_id, d.descripcion, d.cantidad, d.precio_unitario, d.notas) for d in detalles)

    return (
        pedido.cliente_nombre == data.cliente_nombre
        and pedido.cliente_id == data.cliente_id
        and pedido.cliente_telefono == data.cliente_telefono
        and pedido.fecha_entrega == data.fecha_entrega
        and pedido.hora_entrega == data.hora_entrega
        and pedido.lugar_entrega == data.lugar_entrega
        and pedido.anticipo == data.anticipo
        and pedido.notas == data.notas and pedido.notas_internas == data.notas_internas
        and pedido.origen.value == (data.origen or OrigenPedido.WHATSAPP.value)
        and partidas(pedido.detalles) == partidas(data.detalles)
    )


def crear_pedido(db: Session, data: PedidoCreate, usuario_id: int | None = None) -> tuple[Pedido, bool]:
    """El indicador de alta y el pedido provienen de la misma transacción."""
    total = sum(d.precio_unitario * d.cantidad for d in data.detalles)
    huella = huella_solicitud(data, usuario_id=usuario_id)
    for _attempt in range(3):
        folio = _generar_folio_pedido(db)
        if data.idempotency_key:
            existente = db.query(Pedido).filter(Pedido.idempotency_key == data.idempotency_key).first()
            if existente:
                coincide = existente.request_fingerprint == huella
                if existente.request_fingerprint is None:
                    coincide = _mismo_pedido_anterior(existente, data)
                if not coincide or existente.estado == EstadoPedido.CANCELADO:
                    raise ReintentoDistinto(
                        "El intento anterior ya tiene un pedido. Revisa la bandeja antes de continuar. "
                        "No vuelvas a registrar el pedido."
                    )
                return existente, False
        _validar_capacidad_diaria(db, data.fecha_entrega)
        _validar_stock_reservado(db, data)

        pedido = Pedido(
            folio=folio,
            idempotency_key=data.idempotency_key,
            request_fingerprint=huella,
            cliente_nombre=data.cliente_nombre,
            cliente_telefono=data.cliente_telefono,
            cliente_id=data.cliente_id,
            fecha_entrega=data.fecha_entrega,
            hora_entrega=data.hora_entrega,
            lugar_entrega=data.lugar_entrega,
            estado=EstadoPedido.RECIBIDO,
            origen=OrigenPedido(data.origen) if data.origen else OrigenPedido.WHATSAPP,
            anticipo=data.anticipo,
            total=total if total > 0 else data.anticipo,
            notas=data.notas,
            notas_internas=data.notas_internas,
        )
        db.add(pedido)
        try:
            db.flush()

            for d in data.detalles:
                detalle = DetallePedido(
                    pedido_id=pedido.id,
                    producto_id=d.producto_id,
                    descripcion=d.descripcion,
                    cantidad=d.cantidad,
                    precio_unitario=d.precio_unitario,
                    notas=d.notas,
                )
                db.add(detalle)

            db.commit()
            db.refresh(pedido)
            return pedido, True
        except IntegrityError:
            db.rollback()

    raise ValueError("No se pudo generar un folio único, intente de nuevo")


def actualizar_pedido(
    db: Session, pedido_id: int, data: PedidoUpdate, usuario_id: int | None = None
) -> Pedido:
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise ValueError("Pedido no encontrado")

    updates = data.model_dump(exclude_none=True)
    if "pagado" in updates:
        raise ValueError("No se puede marcar pagado desde edición general; use el flujo de pago")

    if "estado" in updates:
        estado = updates.pop("estado")
        pedido = cambiar_estado_pedido(db, pedido_id, estado, usuario_id, commit=False)

    datos_anteriores = {field: getattr(pedido, field, None) for field in updates}

    for field, value in updates.items():
        setattr(pedido, field, value)

    if updates:
        registrar_evento(
            db,
            usuario_id=usuario_id,
            usuario_nombre=None,
            accion="actualizar",
            modulo="pedidos",
            entidad="pedidos",
            entidad_id=pedido.id,
            datos_anteriores=datos_anteriores,
            datos_nuevos={field: getattr(pedido, field, None) for field in updates},
            commit=False,
        )

    db.commit()
    db.refresh(pedido)
    return pedido


def cambiar_estado_pedido(
    db: Session,
    pedido_id: int,
    nuevo_estado: str,
    usuario_id: int | None = None,
    commit: bool = True,
    *,
    estado_requerido: EstadoPedido | None = None,
) -> Pedido:
    # La edición general puede haber leído el pedido antes de esperar el bloqueo.
    # Usar el estado vigente evita descontar dos veces la misma entrega.
    pedido = (
        db.query(Pedido)
        .filter(Pedido.id == pedido_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if not pedido:
        raise ValueError("Pedido no encontrado")
    if estado_requerido is not None and pedido.estado != estado_requerido:
        raise ValueError(f"El pedido debe estar {estado_requerido.value.replace('_', ' ')}")

    try:
        estado_destino = EstadoPedido(nuevo_estado)
    except ValueError as exc:
        raise ValueError("Estado de pedido inválido") from exc

    estado_anterior = pedido.estado
    if estado_destino == estado_anterior:
        return pedido
    permitidas = _TRANSICIONES_ESTADO.get(estado_anterior, set())
    if estado_destino not in permitidas:
        raise ValueError(
            f"Transición inválida de '{estado_anterior.value}' a '{estado_destino.value}'"
        )

    pedido.estado = estado_destino
    ahora = datetime.now(timezone.utc)
    if estado_destino == EstadoPedido.EN_RUTA:
        pedido.en_ruta_en = ahora
    elif estado_destino == EstadoPedido.ENTREGADO:
        pedido.entregado_en = ahora
        _descontar_inventario_pedido_entregado(db, pedido, usuario_id)

    registrar_evento(
        db,
        usuario_id=usuario_id,
        usuario_nombre=None,
        accion="cambiar_estado",
        modulo="pedidos",
        entidad="pedidos",
        entidad_id=pedido.id,
        datos_anteriores={"estado": estado_anterior.value},
        datos_nuevos={"estado": estado_destino.value},
        commit=False,
    )
    if commit:
        db.commit()
        db.refresh(pedido)
    return pedido


def _descontar_inventario_pedido_entregado(
    db: Session,
    pedido: Pedido,
    usuario_id: int | None = None,
) -> None:
    """Descuenta producto y empaque al cerrar el pedido como entregado."""
    detalles = [d for d in pedido.detalles if d.producto_id and d.cantidad > 0]
    if not detalles:
        return
    productos = bloquear_productos(db, {d.producto_id for d in detalles})
    if any(d.producto_id not in productos for d in detalles):
        raise ValueError("Producto no encontrado")
    registrar_movimientos_venta(
        db, salidas=[(productos[d.producto_id], d) for d in detalles],
        referencia=f"Pedido {pedido.folio}", usuario_id=usuario_id, notas="Entrega de pedido",
    )


def cancelar_pedido(
    db: Session,
    pedido_id: int,
    usuario_id: int | None = None,
    motivo: str | None = None,
) -> Pedido:
    motivo_limpio = (motivo or "").strip()
    if len(motivo_limpio) < 5:
        raise ValueError("El motivo de cancelación es obligatorio")
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).populate_existing().with_for_update().first()
    if not pedido:
        raise ValueError("Pedido no encontrado")
    if pedido.estado == EstadoPedido.CANCELADO:
        return pedido
    if pedido.estado == EstadoPedido.ENTREGADO:
        raise ValueError("No se puede borrar un pedido entregado; revise el flujo de devolución")

    estado_anterior = pedido.estado
    pedido.estado = EstadoPedido.CANCELADO
    registrar_evento(
        db,
        usuario_id=usuario_id,
        usuario_nombre=None,
        accion="cancelar",
        modulo="pedidos",
        entidad="pedidos",
        entidad_id=pedido.id,
        datos_anteriores={"estado": estado_anterior.value},
        datos_nuevos={"estado": EstadoPedido.CANCELADO.value, "motivo": motivo_limpio},
        motivo=motivo_limpio,
        commit=False,
    )
    db.commit()
    db.refresh(pedido)
    return pedido


def marcar_pago_manual(
    db: Session,
    pedido_id: int,
    pagado: bool,
    usuario_id: int | None = None,
    motivo: str | None = None,
) -> Pedido:
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).populate_existing().with_for_update().first()
    if not pedido:
        raise ValueError("Pedido no encontrado")
    if pedido.estado == EstadoPedido.CANCELADO:
        raise ValueError("No se puede cambiar pago de un pedido cancelado")
    if pedido.pagado == pagado:
        return pedido

    pagado_anterior = pedido.pagado
    pedido.pagado = pagado
    registrar_evento(
        db,
        usuario_id=usuario_id,
        usuario_nombre=None,
        accion="marcar_pago",
        modulo="pedidos",
        entidad="pedidos",
        entidad_id=pedido.id,
        datos_anteriores={"pagado": pagado_anterior},
        datos_nuevos={"pagado": pagado, "motivo": motivo},
        commit=False,
    )
    db.commit()
    db.refresh(pedido)
    return pedido


def listar_pedidos(
    db: Session,
    fecha: date | None = None,
    estado: str | None = None,
    limit: int = 50,
) -> list[Pedido]:
    query = db.query(Pedido)
    if fecha:
        query = query.filter(Pedido.fecha_entrega == fecha)
    if estado:
        query = query.filter(Pedido.estado == EstadoPedido(estado))
    return query.options(selectinload(Pedido.detalles)).order_by(
        Pedido.fecha_entrega.asc(), Pedido.id.asc(),
    ).limit(limit).all()


def actividad_pedidos(db: Session):
    """Solo datos del aviso. Los pedidos nuevos pueden estar en cualquier fecha o página."""
    return db.query(Pedido.id, Pedido.folio, Pedido.cliente_nombre, Pedido.total).filter(
        Pedido.estado.in_(_ESTADOS_QUE_RESERVAN),
    ).order_by(Pedido.id).all()


def bandeja_pedidos(db: Session, estado=None, buscar="", pagina=1, limite=25) -> dict:
    activos = db.query(Pedido).filter(Pedido.estado.in_(_ESTADOS_QUE_RESERVAN))
    query = db.query(Pedido).filter(Pedido.estado == EstadoPedido(estado)) if estado else activos
    texto = buscar.strip().lower()
    if texto:
        query = query.filter(or_(*[
            func.lower(columna).contains(texto, autoescape=True)
            for columna in (Pedido.folio, Pedido.cliente_nombre, Pedido.cliente_telefono)
        ]))
    hoy = operation_today()
    manana = hoy + timedelta(days=1)
    totales = activos.with_entities(
        func.count(Pedido.id).label("activos"),
        func.count(Pedido.id).filter(Pedido.fecha_entrega == hoy).label("hoy"),
        func.count(Pedido.id).filter(Pedido.fecha_entrega == manana).label("manana"),
        func.count(Pedido.id).filter(Pedido.fecha_entrega.between(hoy, hoy + timedelta(days=6))).label("semana"),
    ).one()
    total = query.count() if estado or texto else totales.activos
    items = query.options(selectinload(Pedido.detalles)).order_by(
        Pedido.fecha_entrega.asc(), Pedido.id.asc(),
    ).offset((pagina - 1) * limite).limit(limite).all()
    return {"items": items, "total": total, "pagina": pagina, "limite": limite,
            "activos": totales.activos, "hoy": totales.hoy, "manana": totales.manana,
            "semana": totales.semana}


def calendario_pedidos(db: Session, desde: date, hasta: date) -> list[Pedido]:
    if desde > hasta or (hasta - desde).days > 30:
        raise ValueError("El calendario admite periodos de hasta 31 dias")
    return db.query(Pedido).options(selectinload(Pedido.detalles)).filter(
        Pedido.fecha_entrega >= desde, Pedido.fecha_entrega <= hasta,
        Pedido.estado.notin_([EstadoPedido.CANCELADO, EstadoPedido.ENTREGADO]),
    ).order_by(Pedido.fecha_entrega.asc(), Pedido.id.asc()).all()


def pedidos_del_dia(db: Session, fecha: date | None = None) -> list[Pedido]:
    if not fecha:
        fecha = operation_today()
    return (
        db.query(Pedido)
        .filter(Pedido.fecha_entrega == fecha)
        .filter(Pedido.estado != EstadoPedido.CANCELADO)
        .options(selectinload(Pedido.detalles))
        .order_by(Pedido.hora_entrega.asc(), Pedido.id.asc())
        .all()
    )


def obtener_pedido(db: Session, pedido_id: int) -> Pedido:
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise ValueError("Pedido no encontrado")
    return pedido


def resumen_reservas(db: Session, fecha: date | None = None) -> dict:
    """Resumen de stock/capacidad comprometidos por pedidos activos."""
    dia = fecha or operation_today()
    capacidad = _capacidad_diaria()
    activos = db.query(func.count(Pedido.id)).filter(
        Pedido.fecha_entrega == dia,
        Pedido.estado.in_(_ESTADOS_QUE_RESERVAN),
    ).scalar()
    reservas = (
        db.query(
            DetallePedido.producto_id,
            Producto.nombre,
            Producto.stock_actual,
            func.sum(DetallePedido.cantidad).label("reservado"),
        )
        .join(Pedido, Pedido.id == DetallePedido.pedido_id)
        .join(Producto, Producto.id == DetallePedido.producto_id)
        .filter(
            Pedido.estado.in_(_ESTADOS_QUE_RESERVAN),
            Pedido.fecha_entrega >= operation_today(),
            DetallePedido.producto_id.isnot(None),
        )
        .group_by(DetallePedido.producto_id, Producto.nombre, Producto.stock_actual)
        .all()
    )
    return {
        "fecha": dia.isoformat(),
        "capacidad_diaria": capacidad,
        "pedidos_activos_dia": activos,
        "capacidad_disponible": None if capacidad <= 0 else max(capacidad - activos, 0),
        "productos": [
            {
                "producto_id": r.producto_id,
                "nombre": r.nombre,
                "stock_actual": float(r.stock_actual or 0),
                "reservado": int(r.reservado or 0),
                "disponible": float(Decimal(r.stock_actual or 0) - Decimal(r.reservado or 0)),
            }
            for r in reservas
        ],
    }
