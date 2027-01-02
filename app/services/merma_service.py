"""
Servicio de gestión de merma (desperdicio/pérdida).
Registro, consulta, reportes y alertas de caducidad.
"""

from decimal import Decimal
from datetime import date, datetime, time, timedelta
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, and_

from app.models.merma import RegistroMerma, TipoMerma
from app.models.inventario import (
    Producto, Ingrediente, MovimientoInventario, LoteIngrediente,
    TipoMovimiento,
)
from app.services.inventario_service import ingredientes_por_caducar
from app.services.venta_service import _hoy_operacion, _normalizar_fecha_db, _zona_operacion


def registrar_merma(db: Session, data: dict) -> dict:
    """Registra merma, reduce stock y crea movimiento de inventario."""

    producto_id = data.get("producto_id")
    ingrediente_id = data.get("ingrediente_id")

    if not producto_id and not ingrediente_id:
        raise ValueError("Debe indicar producto_id o ingrediente_id")
    if producto_id and ingrediente_id:
        raise ValueError("Indique solo producto_id o ingrediente_id, no ambos")

    cantidad = Decimal(str(data["cantidad"]))
    if cantidad <= 0:
        raise ValueError("La cantidad debe ser mayor a cero")

    tipo = TipoMerma(data["tipo"])
    costo_unitario = Decimal(str(data.get("costo_unitario", 0)))
    costo_total = Decimal(str(data.get("costo_total", 0)))
    fecha_merma = data.get("fecha_merma") or _hoy_operacion()
    if isinstance(fecha_merma, str):
        fecha_merma = date.fromisoformat(fecha_merma)

    # Tomar el mismo bloqueo que el resto del inventario antes de comparar existencias.
    modelo = Producto if producto_id else Ingrediente
    articulo = db.query(modelo).filter(
        modelo.id == (producto_id or ingrediente_id),
    ).populate_existing().with_for_update().first()
    if not articulo:
        raise ValueError("Producto no encontrado" if producto_id else "Ingrediente no encontrado")
    if articulo.stock_actual < cantidad:
        raise ValueError(
            f"Stock insuficiente de '{articulo.nombre}': "
            f"disponible {articulo.stock_actual}, solicitado {cantidad}"
        )
    lote_id = data.get("lote_id")
    if lote_id is not None:
        lote = db.query(LoteIngrediente).filter(
            LoteIngrediente.id == lote_id,
        ).populate_existing().with_for_update().first()
        if not lote or not ingrediente_id or lote.ingrediente_id != ingrediente_id:
            raise ValueError("El lote no corresponde al ingrediente de la merma")
        if lote.cantidad_disponible < cantidad:
            raise ValueError("La merma supera la cantidad disponible en el lote")
        lote.cantidad_disponible -= cantidad

    articulo.stock_actual -= cantidad
    nombre_item = articulo.nombre
    unidad_medida = data.get("unidad_medida") or articulo.unidad_medida.value
    if not costo_unitario:
        costo_unitario = (articulo.costo_produccion if producto_id else articulo.costo_unitario) or Decimal("0")

    if not costo_total:
        costo_total = cantidad * costo_unitario

    # Crear registro de merma
    registro = RegistroMerma(
        producto_id=producto_id,
        ingrediente_id=ingrediente_id,
        tipo=tipo,
        cantidad=cantidad,
        unidad_medida=unidad_medida,
        costo_unitario=costo_unitario,
        costo_total=costo_total,
        motivo=data.get("motivo"),
        lote_id=data.get("lote_id"),
        fecha_merma=fecha_merma,
        responsable_id=data.get("responsable_id"),
    )
    db.add(registro)

    # Crear movimiento de inventario
    tipo_mov = (
        TipoMovimiento.SALIDA_CADUCIDAD
        if tipo == TipoMerma.CADUCIDAD
        else TipoMovimiento.SALIDA_MERMA
    )
    movimiento = MovimientoInventario(
        tipo=tipo_mov,
        producto_id=producto_id,
        ingrediente_id=ingrediente_id,
        cantidad=cantidad,
        costo_unitario=costo_unitario,
        lote_id=data.get("lote_id"),
        referencia=f"Merma ({tipo.value}): {nombre_item}"[:200],
        notas=data.get("motivo"),
        usuario_id=data.get("responsable_id"),
        fecha=_normalizar_fecha_db(
            datetime.combine(fecha_merma, time.min, tzinfo=_zona_operacion())
        ),
    )
    db.add(movimiento)

    db.commit()
    db.refresh(registro)

    return {
        "id": registro.id,
        "producto_id": registro.producto_id,
        "ingrediente_id": registro.ingrediente_id,
        "tipo": registro.tipo.value,
        "cantidad": float(registro.cantidad),
        "unidad_medida": registro.unidad_medida,
        "costo_unitario": float(registro.costo_unitario),
        "costo_total": float(registro.costo_total),
        "motivo": registro.motivo,
        "lote_id": registro.lote_id,
        "fecha_merma": registro.fecha_merma.isoformat(),
        "responsable_id": registro.responsable_id,
        "creado_en": registro.creado_en.isoformat() if registro.creado_en else None,
        "nombre_item": nombre_item,
    }


def listar_mermas(
    db: Session,
    fecha_inicio: date | None = None,
    fecha_fin: date | None = None,
    tipo: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> list[dict]:
    """Lista registros de merma con filtros opcionales."""
    query = db.query(RegistroMerma)

    if fecha_inicio:
        query = query.filter(RegistroMerma.fecha_merma >= fecha_inicio)
    if fecha_fin:
        query = query.filter(RegistroMerma.fecha_merma <= fecha_fin)
    if tipo:
        query = query.filter(RegistroMerma.tipo == TipoMerma(tipo))

    registros = query.order_by(RegistroMerma.fecha_merma.desc()).offset(skip).limit(limit).all()

    resultados = []
    for r in registros:
        nombre = ""
        if r.producto_id:
            prod = db.query(Producto).filter(Producto.id == r.producto_id).first()
            nombre = prod.nombre if prod else ""
        elif r.ingrediente_id:
            ing = db.query(Ingrediente).filter(Ingrediente.id == r.ingrediente_id).first()
            nombre = ing.nombre if ing else ""

        resultados.append({
            "id": r.id,
            "producto_id": r.producto_id,
            "ingrediente_id": r.ingrediente_id,
            "nombre_item": nombre,
            "tipo": r.tipo.value,
            "cantidad": float(r.cantidad),
            "unidad_medida": r.unidad_medida,
            "costo_unitario": float(r.costo_unitario),
            "costo_total": float(r.costo_total),
            "motivo": r.motivo,
            "lote_id": r.lote_id,
            "fecha_merma": r.fecha_merma.isoformat(),
            "responsable_id": r.responsable_id,
            "creado_en": r.creado_en.isoformat() if r.creado_en else None,
        })

    return resultados


def resumen_merma(
    db: Session,
    fecha_inicio: date,
    fecha_fin: date,
) -> dict:
    """Resumen de merma: totales, por tipo y top 10 productos."""
    registros = db.query(RegistroMerma).filter(
        and_(
            RegistroMerma.fecha_merma >= fecha_inicio,
            RegistroMerma.fecha_merma <= fecha_fin,
        )
    ).all()

    total_kg = Decimal("0")
    total_pesos = Decimal("0")
    por_tipo: dict[str, dict] = {}

    for r in registros:
        total_kg += r.cantidad
        total_pesos += r.costo_total
        t = r.tipo.value
        if t not in por_tipo:
            por_tipo[t] = {"cantidad": Decimal("0"), "costo_total": Decimal("0"), "registros": 0}
        por_tipo[t]["cantidad"] += r.cantidad
        por_tipo[t]["costo_total"] += r.costo_total
        por_tipo[t]["registros"] += 1

    # Top 10 productos con mayor merma en pesos
    producto_merma: dict[int, dict] = {}
    for r in registros:
        if r.producto_id:
            if r.producto_id not in producto_merma:
                prod = db.query(Producto).filter(Producto.id == r.producto_id).first()
                producto_merma[r.producto_id] = {
                    "producto_id": r.producto_id,
                    "nombre": prod.nombre if prod else "Desconocido",
                    "cantidad": Decimal("0"),
                    "costo_total": Decimal("0"),
                }
            producto_merma[r.producto_id]["cantidad"] += r.cantidad
            producto_merma[r.producto_id]["costo_total"] += r.costo_total

    top_productos = sorted(
        producto_merma.values(), key=lambda x: x["costo_total"], reverse=True
    )[:10]

    return {
        "fecha_inicio": fecha_inicio.isoformat(),
        "fecha_fin": fecha_fin.isoformat(),
        "total_registros": len(registros),
        "total_kg": float(total_kg),
        "total_pesos": float(total_pesos),
        "por_tipo": {
            k: {
                "cantidad": float(v["cantidad"]),
                "costo_total": float(v["costo_total"]),
                "registros": v["registros"],
            }
            for k, v in por_tipo.items()
        },
        "top_productos": [
            {
                "producto_id": p["producto_id"],
                "nombre": p["nombre"],
                "cantidad": float(p["cantidad"]),
                "costo_total": float(p["costo_total"]),
            }
            for p in top_productos
        ],
    }


def merma_vs_produccion(db: Session, dias: int = 30) -> dict:
    """Calcula porcentaje de merma vs producción en el periodo."""
    from app.models.receta import OrdenProduccion, EstadoProduccion

    hoy = _hoy_operacion()
    fecha_inicio = hoy - timedelta(days=dias)

    # Total producido (órdenes completadas)
    ordenes = db.query(OrdenProduccion).filter(
        and_(
            OrdenProduccion.estado == EstadoProduccion.COMPLETADA,
            OrdenProduccion.fecha_fin.isnot(None),
            OrdenProduccion.fecha_fin >= _normalizar_fecha_db(
                datetime.combine(fecha_inicio, datetime.min.time(), tzinfo=_zona_operacion())
            ),
        )
    ).all()

    total_producido = sum(o.cantidad_producida for o in ordenes)

    # Total merma en el periodo
    total_merma = db.query(
        func.coalesce(func.sum(RegistroMerma.cantidad), Decimal("0"))
    ).filter(
        and_(
            RegistroMerma.fecha_merma >= fecha_inicio,
            RegistroMerma.fecha_merma <= hoy,
        )
    ).scalar() or Decimal("0")

    porcentaje = (
        float(total_merma / total_producido * 100)
        if total_producido > 0
        else 0.0
    )

    return {
        "dias": dias,
        "fecha_inicio": fecha_inicio.isoformat(),
        "fecha_fin": hoy.isoformat(),
        "total_producido": float(total_producido),
        "total_merma": float(total_merma),
        "porcentaje_merma": round(porcentaje, 2),
    }


def alertas_caducidad(db: Session, dias: int = 7) -> list[dict]:
    """Ingredientes y lotes que caducan en los próximos N días."""
    hoy = _hoy_operacion()
    alertas = []
    for lote in ingredientes_por_caducar(db, dias, hoy=hoy):
        assert lote.fecha_caducidad is not None
        ingrediente = lote.ingrediente
        dias_restantes = (lote.fecha_caducidad - hoy).days
        estado = "vencido" if dias_restantes < 0 else "por_vencer"

        alertas.append({
            "lote_id": lote.id,
            "ingrediente_id": lote.ingrediente_id,
            "ingrediente_nombre": ingrediente.nombre if ingrediente else "Desconocido",
            "numero_lote": lote.numero_lote,
            "fecha_caducidad": lote.fecha_caducidad.isoformat(),
            "cantidad_disponible": float(lote.cantidad_disponible),
            "costo_unitario": float(lote.costo_unitario),
            "valor_en_riesgo": float(lote.cantidad_disponible * lote.costo_unitario),
            "dias_restantes": dias_restantes,
            "estado": estado,
        })

    return alertas


def dashboard_merma(db: Session) -> dict:
    """Consolidado de merma para dashboard: hoy, semana, mes y top productos."""
    hoy = _hoy_operacion()
    inicio_semana = hoy - timedelta(days=hoy.weekday())
    inicio_mes = hoy.replace(day=1)

    # Merma hoy
    merma_hoy = db.query(
        func.coalesce(func.sum(RegistroMerma.costo_total), Decimal("0"))
    ).filter(RegistroMerma.fecha_merma == hoy).scalar() or Decimal("0")

    merma_hoy_cantidad = db.query(
        func.coalesce(func.sum(RegistroMerma.cantidad), Decimal("0"))
    ).filter(RegistroMerma.fecha_merma == hoy).scalar() or Decimal("0")

    # Merma semana
    merma_semana = db.query(
        func.coalesce(func.sum(RegistroMerma.costo_total), Decimal("0"))
    ).filter(
        and_(
            RegistroMerma.fecha_merma >= inicio_semana,
            RegistroMerma.fecha_merma <= hoy,
        )
    ).scalar() or Decimal("0")

    # Merma mes
    merma_mes = db.query(
        func.coalesce(func.sum(RegistroMerma.costo_total), Decimal("0"))
    ).filter(
        and_(
            RegistroMerma.fecha_merma >= inicio_mes,
            RegistroMerma.fecha_merma <= hoy,
        )
    ).scalar() or Decimal("0")

    # Porcentaje vs producción (últimos 30 días)
    ratio = merma_vs_produccion(db, dias=30)

    # Top 5 productos con mayor merma en el mes
    registros_mes = db.query(RegistroMerma).options(joinedload(RegistroMerma.producto)).filter(
        and_(
            RegistroMerma.fecha_merma >= inicio_mes,
            RegistroMerma.fecha_merma <= hoy,
            RegistroMerma.producto_id.isnot(None),
        )
    ).all()

    producto_merma: dict[int, dict] = {}
    for r in registros_mes:
        pid = r.producto_id
        assert pid is not None
        if pid not in producto_merma:
            prod = r.producto
            producto_merma[pid] = {
                "producto_id": pid,
                "nombre": prod.nombre if prod else "Desconocido",
                "cantidad": Decimal("0"),
                "costo_total": Decimal("0"),
            }
        producto_merma[pid]["cantidad"] += r.cantidad
        producto_merma[pid]["costo_total"] += r.costo_total

    top_productos = sorted(
        producto_merma.values(), key=lambda x: x["costo_total"], reverse=True
    )[:5]

    return {
        "merma_hoy": {
            "costo_total": float(merma_hoy),
            "cantidad": float(merma_hoy_cantidad),
        },
        "merma_semana": float(merma_semana),
        "merma_mes": float(merma_mes),
        "pct_vs_produccion": ratio["porcentaje_merma"],
        "top_productos_merma": [
            {
                "producto_id": p["producto_id"],
                "nombre": p["nombre"],
                "cantidad": float(p["cantidad"]),
                "costo_total": float(p["costo_total"]),
            }
            for p in top_productos
        ],
    }
