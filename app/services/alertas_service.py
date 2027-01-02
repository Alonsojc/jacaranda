"""
Servicio de alertas automáticas del sistema.
Consolida alertas de stock, caducidades, pedidos y mermas.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy.orm import Session
from sqlalchemy import func, or_

from app.core.time_utils import operation_datetime, operation_day_bounds, operation_today
from app.models.inventario import (
    Ingrediente, Producto,
    MovimientoInventario, TipoMovimiento,
)
from app.services.inventario_service import ingredientes_por_caducar
from app.models.pedido import Pedido, EstadoPedido


def alertas_consolidadas(db: Session) -> dict:
    """Genera todas las alertas activas del sistema."""
    return {
        "stock_bajo": _alertas_stock_bajo(db),
        "productos_sin_receta": _alertas_productos_sin_receta(db),
        "productos_sin_costo": _alertas_productos_sin_costo(db),
        "recetas_sin_ingredientes": _alertas_recetas_sin_ingredientes(db),
        "caducidades": _alertas_caducidades(db),
        "pedidos_pendientes": _alertas_pedidos(db),
        "merma_hoy": _alertas_merma(db),
        "resumen": {},  # Se calcula al final
    }


def _alertas_stock_bajo(db: Session) -> list[dict]:
    """Ingredientes y productos con stock por debajo del mínimo."""
    alertas = []

    for modelo, tipo in ((Ingrediente, "ingrediente"), (Producto, "producto")):
        existencias = db.query(
            modelo.id, modelo.nombre, modelo.stock_actual, modelo.stock_minimo, modelo.unidad_medida,
        ).filter(
            modelo.activo.is_(True),
            modelo.stock_actual <= modelo.stock_minimo,
            modelo.stock_minimo > 0,
        ).all()
        for item in existencias:
            alertas.append({
                "tipo": tipo,
                "id": item.id,
                "nombre": item.nombre,
                "stock_actual": float(item.stock_actual),
                "stock_minimo": float(item.stock_minimo),
                "unidad": item.unidad_medida.value if item.unidad_medida else "",
                "porcentaje": round(float(item.stock_actual / item.stock_minimo * 100), 1),
                "severidad": "critica" if item.stock_actual <= 0 else "alta",
            })

    return sorted(alertas, key=lambda a: a["porcentaje"])


def _alertas_productos_sin_receta(db: Session) -> list[dict]:
    """Productos activos que no pueden producirse/costearse por falta de receta."""
    from app.models.receta import Receta

    productos = db.query(Producto.id, Producto.nombre).filter(
        Producto.activo.is_(True),
        ~Producto.receta.has(Receta.activo.is_(True)),
    ).all()
    return [
        {
            "tipo": "producto_sin_receta",
            "id": p.id,
            "nombre": p.nombre,
            "severidad": "alta",
            "razon": "No tiene receta activa",
        }
        for p in productos
    ]


def _alertas_productos_sin_costo(db: Session) -> list[dict]:
    """Productos activos con costo cero, negativo o sin precio."""
    productos = db.query(
        Producto.id, Producto.nombre, Producto.costo_produccion, Producto.precio_unitario,
    ).filter(
        Producto.activo.is_(True),
        or_(func.coalesce(Producto.costo_produccion, 0) <= 0, func.coalesce(Producto.precio_unitario, 0) <= 0),
    ).all()
    alertas = []
    for p in productos:
        precio = p.precio_unitario or 0
        alertas.append({
            "tipo": "producto_sin_costo",
            "id": p.id,
            "nombre": p.nombre,
            "precio_unitario": float(precio),
            "costo_produccion": float(p.costo_produccion or 0),
            "severidad": "alta" if precio <= 0 else "media",
            "razon": "Sin precio" if precio <= 0 else "Costo de producción en cero",
        })
    return alertas


def _alertas_recetas_sin_ingredientes(db: Session) -> list[dict]:
    """Recetas activas que no descuentan ingredientes."""
    from app.models.receta import Receta

    recetas = db.query(Receta.id, Receta.producto_id, Receta.nombre).filter(
        Receta.activo.is_(True),
        ~Receta.ingredientes.any(),
    ).all()
    return [
        {
            "tipo": "receta_sin_ingredientes",
            "id": r.id,
            "producto_id": r.producto_id,
            "nombre": r.nombre,
            "severidad": "alta",
            "razon": "Receta sin ingredientes",
        }
        for r in recetas
    ]


def _alertas_caducidades(db: Session, dias_aviso: int = 3) -> list[dict]:
    """Lotes de ingredientes próximos a caducar o ya caducados."""
    hoy = operation_today()
    alertas = []
    for lote in ingredientes_por_caducar(db, dias_aviso, hoy=hoy):
        assert lote.fecha_caducidad is not None
        ing = lote.ingrediente
        dias_restantes = (lote.fecha_caducidad - hoy).days
        alertas.append({
            "ingrediente": ing.nombre if ing else f"ID {lote.ingrediente_id}",
            "lote": lote.numero_lote,
            "cantidad_disponible": float(lote.cantidad_disponible),
            "fecha_caducidad": lote.fecha_caducidad.isoformat(),
            "dias_restantes": dias_restantes,
            "severidad": "critica" if dias_restantes <= 0 else (
                "alta" if dias_restantes <= 1 else "media"
            ),
        })

    return alertas


def _alertas_pedidos(db: Session) -> list[dict]:
    """Pedidos pendientes: sin confirmar o con entrega próxima."""
    hoy = operation_today()

    # Pedidos sin confirmar (recibidos hace > 2 horas)
    hace_2h = datetime.now(timezone.utc) - timedelta(hours=2)
    pedidos = db.query(
        Pedido.id, Pedido.estado, Pedido.fecha_entrega, Pedido.creado_en, Pedido.cliente_nombre,
    ).filter(
        Pedido.estado.in_([
            EstadoPedido.RECIBIDO,
            EstadoPedido.CONFIRMADO,
            EstadoPedido.EN_PREPARACION,
        ]),
    ).all()

    alertas = []
    for p in pedidos:
        dias_para_entrega = (p.fecha_entrega - hoy).days
        # Determinar severidad
        if p.estado == EstadoPedido.RECIBIDO:
            if p.creado_en and operation_datetime(p.creado_en) < hace_2h:
                severidad = "alta"
                razon = "Sin confirmar por más de 2 horas"
            else:
                severidad = "media"
                razon = "Pendiente de confirmación"
        elif dias_para_entrega <= 0:
            severidad = "critica"
            razon = "Entrega hoy" if dias_para_entrega == 0 else "Entrega atrasada"
        elif dias_para_entrega == 1:
            severidad = "alta"
            razon = "Entrega mañana"
        else:
            severidad = "baja"
            razon = f"Entrega en {dias_para_entrega} días"

        alertas.append({
            "pedido_id": p.id,
            "cliente": p.cliente_nombre,
            "estado": p.estado.value,
            "fecha_entrega": p.fecha_entrega.isoformat(),
            "dias_para_entrega": dias_para_entrega,
            "razon": razon,
            "severidad": severidad,
        })

    return sorted(alertas, key=lambda a: a["dias_para_entrega"])


def _alertas_merma(db: Session) -> dict:
    """Merma del día actual."""
    hoy_inicio, hoy_fin = operation_day_bounds(operation_today())

    es_merma = MovimientoInventario.tipo.in_([
        TipoMovimiento.SALIDA_MERMA, TipoMovimiento.SALIDA_CADUCIDAD,
    ])
    es_produccion = MovimientoInventario.tipo == TipoMovimiento.ENTRADA_PRODUCCION
    movimientos, unidades, producidas = db.query(
        func.count(MovimientoInventario.id).filter(es_merma),
        func.sum(MovimientoInventario.cantidad).filter(es_merma),
        func.sum(MovimientoInventario.cantidad).filter(es_produccion),
    ).filter(MovimientoInventario.fecha.between(hoy_inicio, hoy_fin)).one()
    total_unidades = float(unidades or 0)
    produccion = producidas or Decimal("0")

    porcentaje_merma = (
        round(total_unidades / float(produccion) * 100, 1)
        if produccion > 0 else 0
    )

    return {
        "total_movimientos": movimientos,
        "total_unidades": round(total_unidades, 2),
        "produccion_dia": float(produccion),
        "porcentaje_merma": porcentaje_merma,
        "severidad": "alta" if porcentaje_merma > 5 else (
            "media" if porcentaje_merma > 2 else "baja"
        ),
    }
