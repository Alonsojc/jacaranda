"""
Servicio de reportes financieros e impuestos.
Genera reportes de IVA, ISR, ventas y estado financiero.
"""

from decimal import Decimal
from datetime import date, timedelta
from typing import TypedDict
import calendar
from sqlalchemy.orm import Session, joinedload, load_only
from sqlalchemy import func, and_, case

from app.core.time_utils import (
    operation_datetime as _fecha_hora_operacion,
    operation_period_bounds,
    operation_today as _hoy_operacion,
)
from app.models.venta import Venta, DetalleVenta, EstadoVenta, PagoVenta
from app.models.cliente import Cliente
from app.models.empleado import Empleado, RegistroNomina
from app.models.gasto_fijo import GastoFijo
from app.models.inventario import MovimientoInventario, TipoMovimiento, Ingrediente, Producto
from app.models.egreso import Egreso
from app.schemas.venta import CanalVenta
from app.services.inventario_service import ingredientes_por_caducar
from app.services.pago_metodos import resumir_pagos


ETIQUETAS_CANAL_VENTA = {"mostrador": "Mostrador", "uber_eats": "Uber Eats", "cdmx": "México (CDMX)"}


def gastos_hoy(db: Session, fecha: date | None = None) -> dict:
    """Retorna egresos del día: compras de ingredientes + gastos operativos."""
    dia = fecha or _hoy_operacion()
    hoy_inicio, hoy_fin = operation_period_bounds(dia, dia)

    compras = db.query(MovimientoInventario).filter(
        and_(
            MovimientoInventario.tipo == TipoMovimiento.ENTRADA_COMPRA,
            MovimientoInventario.fecha >= hoy_inicio,
            MovimientoInventario.fecha <= hoy_fin,
        )
    ).order_by(MovimientoInventario.fecha.desc()).all()
    egresos = (
        db.query(Egreso)
        .filter(Egreso.activo.is_(True), Egreso.fecha == dia)
        .order_by(Egreso.id.desc())
        .all()
    )

    total_compras = sum(m.cantidad * m.costo_unitario for m in compras)
    total_egresos = sum(e.monto for e in egresos)
    total = total_compras + total_egresos

    desglose = []
    for m in compras:
        nombre = "Ingrediente"
        if m.ingrediente_id:
            ing = db.query(Ingrediente).filter(Ingrediente.id == m.ingrediente_id).first()
            if ing:
                nombre = ing.nombre
        desglose.append({
            "tipo": "compra",
            "concepto": nombre,
            "ingrediente": nombre,
            "cantidad": float(m.cantidad),
            "costo_unitario": float(m.costo_unitario),
            "total": float(m.cantidad * m.costo_unitario),
            "referencia": m.referencia,
            "hora": _fecha_hora_operacion(m.fecha).strftime("%H:%M") if m.fecha else "",
            "categoria": "ingredientes",
            "metodo_pago": "",
        })

    for e in egresos:
        desglose.append({
            "tipo": "egreso",
            "concepto": e.concepto,
            "ingrediente": e.concepto,
            "cantidad": 1,
            "costo_unitario": float(e.monto),
            "total": float(e.monto),
            "referencia": e.proveedor or e.notas or "",
            "hora": _fecha_hora_operacion(e.creado_en).strftime("%H:%M") if e.creado_en else "",
            "categoria": e.categoria,
            "metodo_pago": e.metodo_pago,
        })

    return {
        "total_gastos": float(total),
        "numero_compras": len(compras),
        "numero_egresos": len(egresos),
        "numero_movimientos": len(compras) + len(egresos),
        "desglose": desglose,
    }


def _proyeccion_mes_dias_completos(hoy: date, ventas_base: Decimal) -> dict:
    inicio = hoy.replace(day=1)
    dias_completos = (hoy - inicio).days
    dias_del_mes = calendar.monthrange(hoy.year, hoy.month)[1]
    promedio = ventas_base / dias_completos if dias_completos else None
    return {
        "proyeccion_mes": float(round(promedio * dias_del_mes, 2)) if promedio is not None else None,
        "ventas_base": float(ventas_base),
        "dias_transcurridos": dias_completos,
        "dias_del_mes": dias_del_mes,
        "fecha_inicio": inicio.isoformat(),
        "fecha_fin": (hoy - timedelta(days=1)).isoformat() if dias_completos else None,
    }


def _ventas_completadas_periodo(db: Session, fecha_inicio: date, fecha_fin: date):
    inicio_dt, fin_dt = operation_period_bounds(fecha_inicio, fecha_fin)
    return db.query(Venta).filter(
        Venta.fecha >= inicio_dt,
        Venta.fecha <= fin_dt,
        Venta.estado == EstadoVenta.COMPLETADA,
    )


def clientes_ventas_periodo(db: Session, fecha_inicio: date, fecha_fin: date) -> list[dict]:
    """Opciones del filtro, incluidas las cuentas inactivas con ventas históricas."""
    clientes = (
        _ventas_completadas_periodo(db, fecha_inicio, fecha_fin)
        .join(Venta.cliente)
        .with_entities(Cliente.id, Cliente.nombre)
        .distinct()
        .order_by(Cliente.nombre, Cliente.id)
        .all()
    )
    return [{"id": cliente.id, "nombre": cliente.nombre} for cliente in clientes]


class Acumulado(TypedDict):
    cantidad: int
    total: Decimal


def reporte_ventas_periodo(
    db: Session,
    fecha_inicio: date,
    fecha_fin: date,
    *,
    canal: CanalVenta | None = None,
    cliente_id: int | None = None,
) -> dict:
    """Reporte de ventas del periodo y los filtros seleccionados."""
    query = _ventas_completadas_periodo(db, fecha_inicio, fecha_fin)
    nombre_cliente = None
    if cliente_id == 0:
        query = query.filter(Venta.cliente_id.is_(None))
        nombre_cliente = "Sin cliente registrado"
    elif cliente_id is not None:
        query = query.filter(Venta.cliente_id == cliente_id)
        nombre_cliente = query.join(Venta.cliente).with_entities(Cliente.nombre).limit(1).scalar()
        nombre_cliente = nombre_cliente or f"Cliente #{cliente_id}"
    if canal is not None:
        query = query.filter(Venta.canal == canal)

    # Cargar los pagos con sus ventas sin traer partidas ni payloads de terminales.
    ventas = query.options(
        load_only(
            Venta.fecha, Venta.total, Venta.subtotal, Venta.iva_0,
            Venta.iva_16, Venta.descuento, Venta.metodo_pago, Venta.terminal, Venta.canal,
        ),
        joinedload(Venta.pagos).load_only(
            PagoVenta.metodo_pago, PagoVenta.terminal, PagoVenta.monto,
        ),
    ).order_by(Venta.fecha, Venta.id).all()

    total_ventas = sum(v.total for v in ventas)
    total_subtotal = sum(v.subtotal for v in ventas)
    total_iva_0 = sum(v.iva_0 for v in ventas)
    total_iva_16 = sum(v.iva_16 for v in ventas)
    total_descuentos = sum(v.descuento for v in ventas)

    por_metodo = resumir_pagos(ventas)

    # Desgloses por día operativo y por canal de venta.
    por_dia: dict[str, Acumulado] = {}
    por_canal: dict[str, Acumulado] = {}
    for v in ventas:
        dia = _fecha_hora_operacion(v.fecha).date().isoformat()
        for grupo, clave in ((por_dia, dia), (por_canal, v.canal)):
            datos = grupo.setdefault(clave, {"cantidad": 0, "total": Decimal("0")})
            datos["cantidad"] += 1
            datos["total"] += v.total

    proyeccion = None
    hoy = _hoy_operacion()
    inicio_mes = hoy.replace(day=1)
    fin_mes = hoy.replace(day=calendar.monthrange(hoy.year, hoy.month)[1])
    ultimo_dia_base = max(inicio_mes, hoy - timedelta(days=1))
    if fecha_inicio == inicio_mes and ultimo_dia_base <= fecha_fin <= fin_mes:
        # Se reutiliza el desglose: hoy no entra en la base ni en el divisor.
        ventas_base = sum(
            (datos["total"] for dia, datos in por_dia.items() if dia < hoy.isoformat()),
            Decimal("0"),
        )
        proyeccion = _proyeccion_mes_dias_completos(hoy, ventas_base)

    return {
        "periodo": {"inicio": fecha_inicio.isoformat(), "fin": fecha_fin.isoformat()},
        "filtros": {
            "canal": canal,
            "canal_nombre": ETIQUETAS_CANAL_VENTA.get(canal) if canal else None,
            "cliente_id": cliente_id,
            "cliente_nombre": nombre_cliente,
        },
        "proyeccion": proyeccion,
        "resumen": {
            "numero_ventas": len(ventas),
            "subtotal": float(total_subtotal),
            "descuentos": float(total_descuentos),
            "iva_tasa_0_base": float(total_iva_0),
            "iva_tasa_16": float(total_iva_16),
            "total": float(total_ventas),
            "ticket_promedio": float(total_ventas / len(ventas)) if ventas else 0,
        },
        "por_metodo_pago": {
            k: {
                "label": v["label"],
                "cantidad": v["cantidad"],
                "total": float(v["total"]),
            }
            for k, v in por_metodo.items()
        },
        "por_dia": {
            k: {"cantidad": v["cantidad"], "total": float(v["total"])}
            for k, v in sorted(por_dia.items())
        },
        "por_canal": {
            k: {
                "label": ETIQUETAS_CANAL_VENTA.get(k, "Otro canal"),
                "cantidad": v["cantidad"],
                "total": float(v["total"]),
            }
            for k, v in por_canal.items()
        },
    }


def reporte_egresos_periodo(db: Session, fecha_inicio: date, fecha_fin: date) -> dict:
    """Gastos registrados, no presupuestos recurrentes ni retiros de caja."""
    egresos = db.query(Egreso).filter(
        Egreso.activo.is_(True),
        Egreso.fecha >= fecha_inicio,
        Egreso.fecha <= fecha_fin,
    ).order_by(Egreso.fecha.desc(), Egreso.id.desc()).all()

    total = Decimal("0")
    por_categoria: dict[str, Acumulado] = {}
    por_metodo: dict[str, Acumulado] = {}
    por_dia: dict[str, Acumulado] = {}
    detalle = []
    for egreso in egresos:
        monto = egreso.monto
        total += monto
        dia = egreso.fecha.isoformat()
        for grupo, clave in (
            (por_categoria, egreso.categoria),
            (por_metodo, egreso.metodo_pago),
            (por_dia, dia),
        ):
            agregado = grupo.setdefault(clave, {"cantidad": 0, "total": Decimal("0")})
            agregado["cantidad"] += 1
            agregado["total"] += monto
        detalle.append({
            "id": egreso.id,
            "fecha": dia,
            "concepto": egreso.concepto,
            "monto": float(monto),
            "categoria": egreso.categoria,
            "metodo_pago": egreso.metodo_pago,
            "proveedor": egreso.proveedor,
            "notas": egreso.notas,
            "origen": egreso.origen,
        })

    def convertir(grupo):
        return {
            clave: {"cantidad": valor["cantidad"], "total": float(valor["total"])}
            for clave, valor in sorted(grupo.items())
        }

    return {
        "periodo": {"inicio": fecha_inicio.isoformat(), "fin": fecha_fin.isoformat()},
        "resumen": {
            "total": float(total),
            "numero_egresos": len(egresos),
            "egreso_promedio": float(total / len(egresos)) if egresos else 0,
        },
        "por_categoria": convertir(por_categoria),
        "por_metodo_pago": convertir(por_metodo),
        "por_dia": convertir(por_dia),
        "detalle": detalle,
    }


def reporte_iva_mensual(db: Session, mes: int, anio: int) -> dict:
    """
    Reporte de IVA mensual para declaración.
    Separa operaciones gravadas al 0% y 16%.
    """
    fecha_inicio = date(anio, mes, 1)
    if mes == 12:
        fecha_fin = date(anio + 1, 1, 1)
    else:
        fecha_fin = date(anio, mes + 1, 1)
    inicio_dt, _ = operation_period_bounds(fecha_inicio, fecha_inicio)
    fin_dt, _ = operation_period_bounds(fecha_fin, fecha_fin)

    ventas = db.query(Venta).filter(
        and_(
            Venta.fecha >= inicio_dt,
            Venta.fecha < fin_dt,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).all()

    # IVA trasladado
    iva_trasladado_16 = sum(v.iva_16 for v in ventas)
    base_gravada_16 = Decimal("0")
    base_gravada_0 = sum(v.iva_0 for v in ventas)

    for v in ventas:
        for d in v.detalles:
            if d.tasa_iva > 0:
                base_gravada_16 += d.subtotal

    # IVA acreditable (simplificado - de compras de ingredientes)
    compras_periodo = db.query(
        func.sum(MovimientoInventario.cantidad * MovimientoInventario.costo_unitario)
    ).filter(
        and_(
            MovimientoInventario.tipo == TipoMovimiento.ENTRADA_COMPRA,
            MovimientoInventario.fecha >= fecha_inicio,
            MovimientoInventario.fecha < fecha_fin,
        )
    ).scalar() or Decimal("0")

    # Estimación IVA acreditable (16% de compras gravadas)
    iva_acreditable = (compras_periodo * Decimal("0.16")).quantize(Decimal("0.01"))

    iva_por_pagar = iva_trasladado_16 - iva_acreditable

    return {
        "periodo": f"{anio}-{mes:02d}",
        "iva_trasladado": {
            "tasa_16": {
                "base": float(base_gravada_16),
                "iva": float(iva_trasladado_16),
            },
            "tasa_0": {
                "base": float(base_gravada_0),
                "iva": 0,
            },
            "total_trasladado": float(iva_trasladado_16),
        },
        "iva_acreditable": float(iva_acreditable),
        "iva_por_pagar": float(max(iva_por_pagar, Decimal("0"))),
        "iva_a_favor": float(abs(min(iva_por_pagar, Decimal("0")))),
        "total_compras_periodo": float(compras_periodo),
    }


def reporte_isr_provisional(db: Session, mes: int, anio: int) -> dict:
    """
    ISR provisional mensual — Persona Moral, Régimen 601.
    Art. 14 LISR: Pagos provisionales = Ingresos nominales acumulados
    × Coeficiente de utilidad × Tasa 30%.
    """
    fecha_inicio = date(anio, 1, 1)  # Acumulado desde enero
    if mes == 12:
        fecha_fin = date(anio + 1, 1, 1)
    else:
        fecha_fin = date(anio, mes + 1, 1)
    inicio_dt, _ = operation_period_bounds(fecha_inicio, fecha_inicio)
    fin_dt, _ = operation_period_bounds(fecha_fin, fecha_fin)

    # Ingresos nominales acumulados (sin IVA)
    ventas = db.query(Venta).filter(
        and_(
            Venta.fecha >= inicio_dt,
            Venta.fecha < fin_dt,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).all()
    ingresos_brutos = sum((v.total or Decimal("0")) for v in ventas)
    iva_cobrado = sum((v.iva_16 or Decimal("0")) for v in ventas)
    ingresos_nominales = ingresos_brutos - iva_cobrado

    # Deducciones autorizadas (compras + nómina + gastos fijos)
    compras = db.query(
        func.sum(MovimientoInventario.cantidad * MovimientoInventario.costo_unitario)
    ).filter(
        and_(
            MovimientoInventario.tipo == TipoMovimiento.ENTRADA_COMPRA,
            MovimientoInventario.fecha >= fecha_inicio,
            MovimientoInventario.fecha < fecha_fin,
        )
    ).scalar() or Decimal("0")

    nomina = db.query(func.sum(RegistroNomina.total_percepciones)).filter(
        and_(
            RegistroNomina.periodo_inicio >= fecha_inicio,
            RegistroNomina.periodo_fin < fecha_fin,
        )
    ).scalar() or Decimal("0")

    # Gastos fijos prorrateados al periodo
    gastos_fijos = db.query(GastoFijo).filter(GastoFijo.activo.is_(True)).all()
    total_gastos_fijos = Decimal("0")
    for g in gastos_fijos:
        if g.periodicidad == "mensual":
            total_gastos_fijos += g.monto * mes
        elif g.periodicidad == "quincenal":
            total_gastos_fijos += g.monto * mes * 2
        elif g.periodicidad == "semanal":
            total_gastos_fijos += g.monto * mes * Decimal("4.33")

    deducciones = compras + nomina + total_gastos_fijos
    utilidad_fiscal = max(ingresos_nominales - deducciones, Decimal("0"))

    # Coeficiente de utilidad (Art. 14 LISR)
    # CU = Utilidad fiscal del ejercicio anterior / Ingresos nominales anterior
    # Primer ejercicio o sin datos: usar utilidad actual como estimación
    coeficiente_utilidad = Decimal("0.30")  # Default conservador primer ejercicio
    if ingresos_nominales > 0:
        cu_calculado = utilidad_fiscal / ingresos_nominales
        if cu_calculado > 0:
            coeficiente_utilidad = min(cu_calculado, Decimal("0.90"))

    # Base para pago provisional
    base_provisional = ingresos_nominales * coeficiente_utilidad

    # Tasa ISR Personas Morales: 30% (Art. 9 LISR)
    tasa_isr = Decimal("0.30")
    isr_provisional = (base_provisional * tasa_isr).quantize(Decimal("0.01"))

    # PTU por pagar (10% de utilidad fiscal, Art. 9 LISR / Art. 120 LFT)
    ptu_estimado = (utilidad_fiscal * Decimal("0.10")).quantize(Decimal("0.01"))

    meses = ['', 'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
             'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre']

    return {
        "regimen": "601 - General de Ley Personas Morales",
        "periodo": f"Enero - {meses[mes]} {anio}",
        "ingresos_acumulados": float(ingresos_nominales),
        "ingresos_brutos": float(ingresos_brutos),
        "iva_cobrado": float(iva_cobrado),
        "deducciones_acumuladas": {
            "compras": float(compras),
            "nomina": float(nomina),
            "gastos_fijos": float(total_gastos_fijos),
            "total": float(deducciones),
        },
        "utilidad_fiscal": float(utilidad_fiscal),
        "coeficiente_utilidad": float(coeficiente_utilidad),
        "base_provisional": float(base_provisional),
        "tasa_provisional": float(tasa_isr),
        "isr_provisional": float(isr_provisional),
        "ptu_estimado": float(ptu_estimado),
    }


def reporte_productos_mas_vendidos(
    db: Session, fecha_inicio: date, fecha_fin: date, limit: int = 20,
) -> list[dict]:
    """Top productos más vendidos en un periodo."""

    inicio, fin = operation_period_bounds(fecha_inicio, fecha_fin)

    resultados = (
        db.query(
            DetalleVenta.producto_id,
            Producto.nombre,
            func.sum(DetalleVenta.cantidad).label("total_cantidad"),
            func.sum(DetalleVenta.subtotal).label("total_ingresos"),
        )
        .join(Venta, DetalleVenta.venta_id == Venta.id)
        .join(Producto, DetalleVenta.producto_id == Producto.id)
        .filter(
            and_(
                Venta.fecha >= inicio,
                Venta.fecha <= fin,
                Venta.estado == EstadoVenta.COMPLETADA,
            )
        )
        .group_by(DetalleVenta.producto_id, Producto.nombre)
        .order_by(func.sum(DetalleVenta.cantidad).desc())
        .limit(limit)
        .all()
    )

    return [
        {
            "producto_id": r.producto_id,
            "nombre": r.nombre,
            "cantidad_vendida": float(r.total_cantidad),
            "ingresos": float(r.total_ingresos),
        }
        for r in resultados
    ]


def dashboard_resumen(db: Session) -> dict:
    """Resumen ejecutivo para el dashboard principal."""
    hoy = _hoy_operacion()
    inicio_hoy, fin_hoy = operation_period_bounds(hoy, hoy)
    inicio_7_dias, fin_7_dias = operation_period_bounds(hoy - timedelta(days=6), hoy)

    # Ventas del día
    ventas_hoy = db.query(func.sum(Venta.total)).filter(
        and_(
            Venta.fecha >= inicio_hoy,
            Venta.fecha <= fin_hoy,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).scalar() or Decimal("0")

    num_ventas_hoy = db.query(func.count(Venta.id)).filter(
        and_(
            Venta.fecha >= inicio_hoy,
            Venta.fecha <= fin_hoy,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).scalar() or 0

    # El KPI visible del dashboard no debe depender de una consulta diferida:
    # en un día sin ventas, el promedio de hoy es cero aunque haya ventas en
    # los seis días anteriores.
    promedio_7_dias = db.query(
        func.sum(Venta.total).label("total"),
        func.count(Venta.id).label("cantidad"),
    ).filter(
        and_(
            Venta.fecha >= inicio_7_dias,
            Venta.fecha <= fin_7_dias,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).first()
    total_7_dias = promedio_7_dias.total if promedio_7_dias else Decimal("0")
    cantidad_7_dias = promedio_7_dias.cantidad if promedio_7_dias else 0

    return {
        "fecha": hoy.isoformat(),
        "ventas_hoy": {
            "total": float(ventas_hoy),
            "numero_ventas": num_ventas_hoy,
        },
        "ticket_promedio_7_dias": round(
            float(total_7_dias / cantidad_7_dias), 2
        ) if cantidad_7_dias else 0,
    }


def reporte_margenes_producto(db: Session) -> list[dict]:
    """Margen de ganancia por producto (precio venta - costo producción)."""
    productos = db.query(Producto).filter(Producto.activo.is_(True)).all()
    result: list[dict] = []
    for p in productos:
        precio = float(p.precio_unitario)
        costo = float(p.costo_produccion)
        margen = precio - costo
        pct = (margen / precio * 100) if precio > 0 else 0
        result.append({
            "id": p.id,
            "nombre": p.nombre,
            "precio": precio,
            "costo": costo,
            "margen": margen,
            "margen_pct": round(pct, 1),
            "stock": float(p.stock_actual),
        })
    result.sort(key=lambda x: x["margen_pct"], reverse=True)
    return result


def reporte_ventas_por_dia(db: Session, dias: int = 30) -> list[dict]:
    """Ventas diarias de los últimos N días."""
    hoy = _hoy_operacion()
    inicio = hoy - timedelta(days=dias - 1)
    inicio_dt, fin_dt = operation_period_bounds(inicio, hoy)
    ventas = db.query(Venta).filter(
        and_(
            Venta.fecha >= inicio_dt,
            Venta.fecha <= fin_dt,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).all()

    por_dia = {}
    for d in range(dias):
        dia = (inicio + timedelta(days=d)).isoformat()
        por_dia[dia] = {"total": 0.0, "tickets": 0}
    for v in ventas:
        dia = _fecha_hora_operacion(v.fecha).date().isoformat()
        if dia in por_dia:
            por_dia[dia]["total"] += float(v.total)
            por_dia[dia]["tickets"] += 1

    return [{"fecha": k, "total": round(v["total"], 2), "tickets": v["tickets"]}
            for k, v in sorted(por_dia.items())]


def pronostico_produccion(db: Session) -> list[dict]:
    """Sugiere cuánto hornear hoy basado en ventas históricas del mismo día de la semana."""
    from collections import defaultdict
    from app.models.pedido import DetallePedido, EstadoPedido, Pedido

    hoy = _hoy_operacion()

    # Obtener ventas de los últimos 28 días (4 semanas) del mismo día de la semana
    semanas = 4
    ventas_por_producto = defaultdict(list)

    for w in range(1, semanas + 1):
        dia = hoy - timedelta(weeks=w)
        inicio, fin = operation_period_bounds(dia, dia)

        detalles = db.query(
            DetalleVenta.producto_id,
            func.sum(DetalleVenta.cantidad).label("total")
        ).join(Venta).filter(
            and_(
                Venta.fecha >= inicio,
                Venta.fecha <= fin,
                Venta.estado == EstadoVenta.COMPLETADA,
            )
        ).group_by(DetalleVenta.producto_id).all()

        for d in detalles:
            ventas_por_producto[d.producto_id].append(float(d.total))

    reservas = {
        row.producto_id: int(row.total or 0)
        for row in db.query(
            DetallePedido.producto_id,
            func.sum(DetallePedido.cantidad).label("total"),
        ).join(Pedido, Pedido.id == DetallePedido.pedido_id).filter(
            and_(
                Pedido.fecha_entrega == hoy,
                Pedido.estado.in_([
                    EstadoPedido.RECIBIDO,
                    EstadoPedido.CONFIRMADO,
                    EstadoPedido.EN_PREPARACION,
                    EstadoPedido.LISTO,
                    EstadoPedido.EN_RUTA,
                ]),
                DetallePedido.producto_id.isnot(None),
            )
        ).group_by(DetallePedido.producto_id).all()
    }

    result = []
    for prod_id in set(ventas_por_producto.keys()) | set(reservas.keys()):
        cantidades = ventas_por_producto.get(prod_id, [])
        promedio = sum(cantidades) / len(cantidades) if cantidades else 0
        producto = db.query(Producto).filter(Producto.id == prod_id).first()
        if not producto or not producto.activo:
            continue
        stock = float(producto.stock_actual)
        reservado = reservas.get(prod_id, 0)
        demanda_total = round(promedio * 1.1) + reservado
        sugerido = max(demanda_total - stock, 0)  # 10% extra margen + pedidos de hoy
        receta = producto.receta
        result.append({
            "producto_id": prod_id,
            "nombre": producto.nombre,
            "stock_actual": stock,
            "promedio_venta_dia": round(promedio, 1),
            "reservado_pedidos": reservado,
            "demanda_total": demanda_total,
            "sugerido_hornear": sugerido,
            "semanas_analizadas": len(cantidades),
            "tiene_receta": bool(receta and receta.activo),
            "receta_completa": bool(receta and receta.activo and receta.ingredientes),
            "costo_ok": producto.costo_produccion > 0,
        })

    result.sort(key=lambda x: x["sugerido_hornear"], reverse=True)
    return result


def alertas_caducidad(db: Session, dias: int = 7) -> list[dict]:
    """Ingredientes con lotes por caducar en los próximos N días."""
    hoy = _hoy_operacion()
    result = []
    for lote in ingredientes_por_caducar(db, dias, hoy=hoy):
        assert lote.fecha_caducidad is not None
        ing = lote.ingrediente
        dias_restantes = (lote.fecha_caducidad - hoy).days
        result.append({
            "lote_id": lote.id,
            "ingrediente": ing.nombre if ing else "Desconocido",
            "numero_lote": lote.numero_lote,
            "fecha_caducidad": lote.fecha_caducidad.isoformat(),
            "dias_restantes": dias_restantes,
            "cantidad_disponible": float(lote.cantidad_disponible),
            "vencido": dias_restantes < 0,
        })

    return result


def _monto_mensual(gasto: GastoFijo) -> Decimal:
    if gasto.periodicidad == "quincenal":
        return gasto.monto * 2
    if gasto.periodicidad == "semanal":
        return gasto.monto * Decimal("4.33")
    return gasto.monto


def resumen_gastos_fijos(db: Session) -> dict:
    """Resumen de gastos fijos mensuales para cálculo de utilidad real."""

    gastos = db.query(GastoFijo).filter(GastoFijo.activo.is_(True)).all()
    total_mensual = Decimal("0")
    desglose = []
    for g in gastos:
        monto_mensual = _monto_mensual(g)
        total_mensual += monto_mensual
        desglose.append({
            "id": g.id,
            "concepto": g.concepto,
            "monto": float(g.monto),
            "periodicidad": g.periodicidad,
            "monto_mensual": float(monto_mensual.quantize(Decimal("0.01"))),
        })

    return {
        "total_mensual": float(total_mensual.quantize(Decimal("0.01"))),
        "total_diario": float((total_mensual / 30).quantize(Decimal("0.01"))),
        "gastos": desglose,
    }


def historial_compras_cliente(db: Session, cliente_id: int) -> dict:
    """Historial de compras de un cliente con totales."""
    from app.models.cliente import Cliente

    cliente = db.query(Cliente).filter(Cliente.id == cliente_id).first()
    if not cliente:
        return {"error": "Cliente no encontrado"}

    ventas = db.query(Venta).filter(
        and_(
            Venta.cliente_id == cliente_id,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).order_by(Venta.fecha.desc()).limit(50).all()

    total_compras = sum(v.total for v in ventas)

    return {
        "cliente": {
            "id": cliente.id,
            "nombre": cliente.nombre,
            "telefono": cliente.telefono,
            "email": cliente.email,
            "puntos": cliente.puntos_acumulados,
        },
        "total_compras": float(total_compras),
        "numero_visitas": len(ventas),
        "ticket_promedio": float(total_compras / len(ventas)) if ventas else 0,
        "ultima_visita": ventas[0].fecha.isoformat() if ventas else None,
        "compras": [
            {
                "id": v.id,
                "folio": v.folio,
                "total": float(v.total),
                "fecha": v.fecha.strftime("%Y-%m-%d %H:%M"),
                "metodo_pago": v.metodo_pago.value,
            }
            for v in ventas
        ],
    }


# ─── Reporte de mermas ─────────────────────────────────────────────

def reporte_mermas(
    db: Session, dias: int = 30,
) -> dict:
    """Resumen de mermas en los últimos N días."""

    limite, _ = operation_period_bounds(
        _hoy_operacion() - timedelta(days=dias), _hoy_operacion()
    )

    mermas = db.query(MovimientoInventario).options(
        joinedload(MovimientoInventario.producto), joinedload(MovimientoInventario.ingrediente),
    ).filter(
        and_(
            MovimientoInventario.tipo.in_([
                TipoMovimiento.SALIDA_MERMA,
                TipoMovimiento.SALIDA_CADUCIDAD,
            ]),
            MovimientoInventario.fecha >= limite,
        )
    ).order_by(MovimientoInventario.fecha.desc()).all()

    # Aggregate by product/ingredient
    por_producto: dict[tuple[str, int], dict] = {}
    total_unidades = 0.0
    total_costo = Decimal("0")

    for m in mermas:
        if m.producto_id:
            key = ("producto", m.producto_id)
        elif m.ingrediente_id:
            key = ("ingrediente", m.ingrediente_id)
        else:
            continue

        if key not in por_producto:
            nombre = "Desconocido"
            costo_ref = Decimal("0")
            if m.producto_id:
                prod = m.producto
                if prod:
                    nombre = prod.nombre
                    costo_ref = prod.costo_produccion
            elif m.ingrediente_id:
                ing = m.ingrediente
                if ing:
                    nombre = ing.nombre
                    costo_ref = ing.costo_unitario
            por_producto[key] = {
                "tipo": key[0], "id": key[1], "nombre": nombre,
                "total_cantidad": 0, "costo_estimado": Decimal("0"),
                "costo_unitario_ref": float(costo_ref), "movimientos": 0,
            }

        costo_u = m.costo_unitario if m.costo_unitario else Decimal(str(por_producto[key]["costo_unitario_ref"]))
        por_producto[key]["total_cantidad"] += float(m.cantidad)
        por_producto[key]["costo_estimado"] += m.cantidad * costo_u
        por_producto[key]["movimientos"] += 1
        total_unidades += float(m.cantidad)
        total_costo += m.cantidad * costo_u

    desglose = sorted(por_producto.values(), key=lambda x: x["costo_estimado"], reverse=True)
    for item in desglose:
        item["costo_estimado"] = float(item["costo_estimado"])

    return {
        "dias": dias,
        "total_mermas": len(mermas),
        "total_unidades": total_unidades,
        "costo_total_estimado": float(total_costo),
        "desglose": desglose,
        "detalle": [
            {
                "id": m.id,
                "tipo": m.tipo.value,
                "producto_id": m.producto_id,
                "ingrediente_id": m.ingrediente_id,
                "cantidad": float(m.cantidad),
                "referencia": m.referencia,
                "notas": m.notas,
                "fecha": m.fecha.strftime("%Y-%m-%d %H:%M") if m.fecha else "",
            }
            for m in mermas[:100]  # Limit detail to 100
        ],
    }


# ─── Kardex de ingrediente ─────────────────────────────────────────

def kardex_ingrediente(db: Session, ingrediente_id: int, limit: int = 100) -> dict:
    """Historial de movimientos con saldo acumulado para un ingrediente."""
    ing = db.query(Ingrediente).filter(Ingrediente.id == ingrediente_id).first()
    if not ing:
        raise ValueError("Ingrediente no encontrado")

    movimientos = db.query(MovimientoInventario).filter(
        MovimientoInventario.ingrediente_id == ingrediente_id,
    ).order_by(MovimientoInventario.fecha.asc()).all()

    kardex = []
    saldo = Decimal("0")
    tipo_labels = {
        "entrada_compra": "Compra",
        "entrada_produccion": "Producción",
        "entrada_devolucion": "Devolución",
        "entrada_ajuste": "Ajuste +",
        "salida_venta": "Venta",
        "salida_produccion": "Uso receta",
        "salida_merma": "Merma",
        "salida_ajuste": "Ajuste -",
        "salida_caducidad": "Caducidad",
    }

    for m in movimientos:
        es_entrada = m.tipo.value.startswith("entrada")
        cantidad = float(m.cantidad)
        saldo += m.cantidad if es_entrada else -m.cantidad
        kardex.append({
            "id": m.id,
            "fecha": m.fecha.strftime("%Y-%m-%d %H:%M") if m.fecha else "",
            "tipo": tipo_labels.get(m.tipo.value, m.tipo.value),
            "entrada": cantidad if es_entrada else 0,
            "salida": 0 if es_entrada else cantidad,
            "saldo": float(saldo),
            "costo_unitario": float(m.costo_unitario),
            "referencia": m.referencia or "",
        })

    # Return last N entries (most recent) but keep correct saldo
    kardex_reciente = kardex[-limit:] if len(kardex) > limit else kardex

    return {
        "ingrediente_id": ing.id,
        "nombre": ing.nombre,
        "unidad_medida": ing.unidad_medida.value,
        "stock_actual": float(ing.stock_actual),
        "total_movimientos": len(movimientos),
        "kardex": kardex_reciente,
    }


# ─── Dashboard de empleados ────────────────────────────────────────

def dashboard_empleados(db: Session) -> dict:
    """Resumen de empleados: cumpleaños próximos, documentos por vencer."""

    hoy = _hoy_operacion()
    empleados = db.query(Empleado).filter(Empleado.activo.is_(True)).all()

    # Solo fechas reales, incluido el 29 de febrero cuando corresponde.
    proximos = (hoy + timedelta(days=i) for i in range(31))
    calendario = {(dia.month, dia.day): dia for dia in proximos}
    cumpleanios: list[dict] = []
    docs_por_vencer: list[dict] = []
    departamentos: dict[str, int] = {}
    resumen = {
        "total_activos": len(empleados),
        "por_departamento": departamentos,
    }

    for emp in empleados:
        # Count by department
        dept = emp.departamento.value if emp.departamento else "otro"
        departamentos[dept] = departamentos.get(dept, 0) + 1

        nacimiento = emp.fecha_nacimiento
        cumple = calendario.get((nacimiento.month, nacimiento.day)) if nacimiento else None
        if cumple and nacimiento:
            cumpleanios.append({
                "nombre": f"{emp.nombre} {emp.apellido_paterno}",
                "fecha": cumple.strftime("%d/%m"),
                "dias_para": (cumple - hoy).days,
                "edad": cumple.year - nacimiento.year,
            })

        # Health card / medical revision
        if emp.fecha_ultima_revision_medica:
            dias_desde = (hoy - emp.fecha_ultima_revision_medica).days
            if dias_desde > 330:  # Alert 35 days before annual renewal
                docs_por_vencer.append({
                    "empleado": f"{emp.nombre} {emp.apellido_paterno}",
                    "documento": "Revisión médica",
                    "fecha": emp.fecha_ultima_revision_medica.isoformat(),
                    "dias_vencido": dias_desde - 365 if dias_desde > 365 else 0,
                    "urgente": dias_desde > 365,
                })
        elif emp.tiene_tarjeta_salud:
            docs_por_vencer.append({
                "empleado": f"{emp.nombre} {emp.apellido_paterno}",
                "documento": "Revisión médica",
                "fecha": None,
                "dias_vencido": 0,
                "urgente": True,
            })

        # Hygiene training
        if emp.fecha_capacitacion_higiene:
            dias_desde_cap = (hoy - emp.fecha_capacitacion_higiene).days
            if dias_desde_cap > 330:
                docs_por_vencer.append({
                    "empleado": f"{emp.nombre} {emp.apellido_paterno}",
                    "documento": "Capacitación higiene",
                    "fecha": emp.fecha_capacitacion_higiene.isoformat(),
                    "dias_vencido": dias_desde_cap - 365 if dias_desde_cap > 365 else 0,
                    "urgente": dias_desde_cap > 365,
                })
        elif not emp.capacitacion_higiene:
            docs_por_vencer.append({
                "empleado": f"{emp.nombre} {emp.apellido_paterno}",
                "documento": "Capacitación higiene pendiente",
                "fecha": None,
                "dias_vencido": 0,
                "urgente": True,
            })

    cumpleanios.sort(key=lambda x: x["dias_para"])
    docs_por_vencer.sort(key=lambda x: (not x["urgente"], -x.get("dias_vencido", 0)))

    return {
        "resumen": resumen,
        "cumpleanios": cumpleanios,
        "documentos_por_vencer": docs_por_vencer,
    }


# ─── Ventas por hora ──────────────────────────────────────────────

def reporte_ventas_por_hora(db: Session, dias: int = 7) -> list[dict]:
    """Ventas agrupadas por hora del día (últimos N días)."""

    hoy = _hoy_operacion()
    inicio, fin = operation_period_bounds(hoy - timedelta(days=dias - 1), hoy)

    ventas = db.query(Venta).filter(
        and_(
            Venta.fecha >= inicio,
            Venta.fecha <= fin,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).all()

    por_hora: dict[int, dict] = {}
    for h in range(24):
        por_hora[h] = {"hora": h, "total": 0, "tickets": 0}

    for v in ventas:
        hora = _fecha_hora_operacion(v.fecha).hour if v.fecha else 0
        por_hora[hora]["total"] += float(v.total)
        por_hora[hora]["tickets"] += 1

    return [por_hora[h] for h in range(24)]


# ─── Análisis ABC de inventario ───────────────────────────────────

def analisis_abc(db: Session, dias: int = 30) -> dict:
    """Análisis ABC (Pareto 80/20) de productos por ingresos."""

    hoy = _hoy_operacion()
    inicio, fin = operation_period_bounds(hoy - timedelta(days=dias - 1), hoy)

    detalles = db.query(DetalleVenta).join(Venta).filter(
        and_(
            Venta.fecha >= inicio,
            Venta.fecha <= fin,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).all()

    # Aggregate by product
    por_prod: dict[int, dict] = {}
    ingreso_total = Decimal("0")
    for d in detalles:
        pid = d.producto_id
        if pid not in por_prod:
            prod = db.query(Producto).filter(Producto.id == pid).first()
            por_prod[pid] = {
                "producto_id": pid,
                "nombre": prod.nombre if prod else f"Producto #{pid}",
                "ingresos": Decimal("0"),
                "cantidad": Decimal("0"),
                "costo": Decimal("0"),
                "costo_unitario": prod.costo_produccion if prod else Decimal("0"),
            }
        por_prod[pid]["ingresos"] += d.subtotal
        por_prod[pid]["cantidad"] += d.cantidad
        por_prod[pid]["costo"] += d.cantidad * por_prod[pid]["costo_unitario"]
        ingreso_total += d.subtotal

    # Sort by revenue descending
    productos = sorted(por_prod.values(), key=lambda x: x["ingresos"], reverse=True)

    # Classify ABC
    acumulado = Decimal("0")
    for p in productos:
        acumulado += p["ingresos"]
        pct_acum = float(acumulado / ingreso_total * 100) if ingreso_total > 0 else 0
        utilidad = p["ingresos"] - p["costo"]
        p["clase"] = "A" if pct_acum <= 80 else ("B" if pct_acum <= 95 else "C")
        p["pct_ingresos"] = round(float(p["ingresos"] / ingreso_total * 100), 1) if ingreso_total else 0
        p["pct_acumulado"] = round(pct_acum, 1)
        p["ingresos"] = float(p["ingresos"])
        p["cantidad"] = float(p["cantidad"])
        p["utilidad"] = float(utilidad)
        p["costo"] = float(p["costo"])
        del p["costo_unitario"]

    conteo = {"A": 0, "B": 0, "C": 0}
    for p in productos:
        conteo[p["clase"]] += 1

    return {
        "dias": dias,
        "total_ingresos": float(ingreso_total),
        "total_productos": len(productos),
        "conteo_abc": conteo,
        "productos": productos,
    }


# ─── Dashboard avanzado ──────────────────────────────────────────

def dashboard_avanzado(db: Session) -> dict:
    """Dashboard con comparativos mensuales, proyección y clientes top."""
    from app.models.cliente import Cliente

    hoy = _hoy_operacion()

    # --- Comparativo: este mes vs mes anterior ---
    inicio_mes = date(hoy.year, hoy.month, 1)
    if hoy.month == 1:
        inicio_mes_ant = date(hoy.year - 1, 12, 1)
        fin_mes_ant = date(hoy.year - 1, 12, 31)
    else:
        inicio_mes_ant = date(hoy.year, hoy.month - 1, 1)
        fin_mes_ant = inicio_mes - timedelta(days=1)

    inicio_este_mes, fin_este_mes = operation_period_bounds(inicio_mes, hoy)
    inicio_hoy, _ = operation_period_bounds(hoy, hoy)
    inicio_anterior, fin_anterior = operation_period_bounds(inicio_mes_ant, fin_mes_ant)

    ventas_este_mes = db.query(
        func.sum(Venta.total), func.count(Venta.id),
        func.sum(case((Venta.fecha < inicio_hoy, Venta.total), else_=0)),
    ).filter(
        and_(
            Venta.fecha >= inicio_este_mes,
            Venta.fecha <= fin_este_mes,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).one()

    ventas_mes_ant = db.query(
        func.sum(Venta.total), func.count(Venta.id)
    ).filter(
        and_(
            Venta.fecha >= inicio_anterior,
            Venta.fecha <= fin_anterior,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).one()

    total_este_mes = float(ventas_este_mes[0] or 0)
    tickets_este_mes = ventas_este_mes[1] or 0
    total_mes_ant = float(ventas_mes_ant[0] or 0)
    tickets_mes_ant = ventas_mes_ant[1] or 0

    cambio_pct = 0.0
    if total_mes_ant > 0:
        cambio_pct = round((total_este_mes - total_mes_ant) / total_mes_ant * 100, 1)

    proyeccion = _proyeccion_mes_dias_completos(hoy, ventas_este_mes[2] or Decimal("0"))

    # --- Ventas últimos 12 meses para gráfica ---
    meses = []
    sumas_meses = []
    for i in range(11, -1, -1):
        m = hoy.month - i
        y = hoy.year
        while m <= 0:
            m += 12
            y -= 1
        mes_inicio = date(y, m, 1)
        if m == 12:
            mes_fin = date(y + 1, 1, 1) - timedelta(days=1)
        else:
            mes_fin = date(y, m + 1, 1) - timedelta(days=1)

        mes_inicio_dt, mes_fin_dt = operation_period_bounds(mes_inicio, mes_fin)
        if i == 11:
            inicio_12meses = mes_inicio_dt
        sumas_meses.append(func.sum(case((
            and_(
                Venta.fecha >= mes_inicio_dt,
                Venta.fecha <= mes_fin_dt,
            ), Venta.total,
        ), else_=0)))

        nombres_mes = ['', 'Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun',
                        'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']
        meses.append({
            "mes": f"{nombres_mes[m]} {y}",
            "total": 0,
        })
    totales_meses = db.query(*sumas_meses).filter(
        Venta.estado == EstadoVenta.COMPLETADA,
        Venta.fecha >= inicio_12meses,
        Venta.fecha <= fin_este_mes,
    ).one()
    for mes, total in zip(meses, totales_meses, strict=True):
        mes["total"] = float(total or 0)

    # --- Top 10 clientes VIP ---
    top_clientes = db.query(
        Cliente.id, Cliente.nombre, Cliente.telefono, Cliente.puntos_acumulados,
        func.sum(Venta.total).label("total"),
        func.count(Venta.id).label("visitas"),
    ).select_from(Venta).join(Cliente, Cliente.id == Venta.cliente_id).filter(
        and_(
            Venta.cliente_id.isnot(None),
            Venta.estado == EstadoVenta.COMPLETADA,
            Venta.fecha <= fin_este_mes,
        )
    ).group_by(Cliente.id, Cliente.nombre, Cliente.telefono, Cliente.puntos_acumulados).order_by(
        func.sum(Venta.total).desc()
    ).limit(10).all()

    clientes_vip = []
    for tc in top_clientes:
        clientes_vip.append({
            "id": tc.id,
            "nombre": tc.nombre,
            "telefono": tc.telefono,
            "puntos": tc.puntos_acumulados,
            "total_compras": float(tc.total),
            "visitas": tc.visitas,
            "ticket_promedio": round(float(tc.total) / tc.visitas, 2),
        })

    # --- Utilidad estimada (ventas - costos - gastos fijos) ---
    costos = db.query(
        func.sum(DetalleVenta.cantidad * func.coalesce(Producto.costo_produccion, 0)),
        func.sum(case((func.coalesce(Producto.costo_produccion, 0) <= 0, 1), else_=0)),
    ).join(Venta, Venta.id == DetalleVenta.venta_id).outerjoin(
        Producto, Producto.id == DetalleVenta.producto_id,
    ).filter(
        and_(
            Venta.fecha >= inicio_este_mes,
            Venta.fecha <= fin_este_mes,
            Venta.estado == EstadoVenta.COMPLETADA,
        )
    ).one()
    costo_ventas = costos[0] or Decimal("0")

    gastos_fijos = db.query(GastoFijo).filter(GastoFijo.activo.is_(True)).all()
    total_gastos_fijos = sum((_monto_mensual(g) for g in gastos_fijos), Decimal(0))

    utilidad_bruta = Decimal(str(total_este_mes)) - costo_ventas
    utilidad_neta = utilidad_bruta - total_gastos_fijos

    return {
        "comparativo": {
            "este_mes": total_este_mes,
            "mes_anterior": total_mes_ant,
            "cambio_pct": cambio_pct,
            "tickets_este_mes": tickets_este_mes,
            "tickets_mes_ant": tickets_mes_ant,
        },
        "proyeccion": proyeccion,
        "utilidad": {
            "ingresos": total_este_mes,
            "costo_ventas": float(costo_ventas),
            "utilidad_bruta": float(utilidad_bruta),
            "gastos_fijos": float(total_gastos_fijos),
            "utilidad_neta": float(utilidad_neta),
            "partidas_sin_costo": int(costos[1] or 0),
        },
        "meses": meses,
        "clientes_vip": clientes_vip,
    }


# ─── Punto de equilibrio ─────────────────────────────────────────

def _nomina_mensual_estimada(db: Session) -> float:
    """Presupuesto base de 30 días, sin generar ni consultar pagos de nómina."""
    diario = db.query(func.sum(Empleado.salario_diario)).filter(Empleado.activo.is_(True)).scalar()
    return float((diario or Decimal(0)) * 30)


def punto_de_equilibrio(db: Session, dias: int = 30) -> dict:
    """
    Calcula punto de equilibrio (break-even) de la panadería.
    Costos fijos / (1 - costos variables / ingresos) = PE en pesos.
    """

    hoy = _hoy_operacion()
    ventas = _ventas_completadas_periodo(db, hoy - timedelta(days=dias - 1), hoy).options(
        load_only(Venta.total),
        joinedload(Venta.detalles).load_only(DetalleVenta.cantidad).joinedload(DetalleVenta.producto).load_only(Producto.costo_produccion),
    ).all()
    ingresos = sum(float(v.total or 0) for v in ventas)
    costo_variable = sum(
        float(d.cantidad * d.producto.costo_produccion)
        for v in ventas for d in v.detalles if d.producto and d.producto.costo_produccion
    )
    nomina_mensual = _nomina_mensual_estimada(db)
    costos_fijos_mensual = resumen_gastos_fijos(db)["total_mensual"] + nomina_mensual

    # Prorrateo al periodo
    costos_fijos_periodo = costos_fijos_mensual * (dias / 30)

    # Margen de contribución
    margen_contribucion_pct = ((ingresos - costo_variable) / ingresos * 100) if ingresos > 0 else 0

    # Punto de equilibrio en pesos
    pe_pesos = costos_fijos_periodo / (1 - costo_variable / ingresos) if ingresos > costo_variable else 0
    pe_diario = pe_pesos / dias if dias > 0 else 0

    # Ticket promedio
    num_ventas = len(ventas)
    ticket_promedio = ingresos / num_ventas if num_ventas > 0 else 0

    # PE en unidades (tickets)
    pe_unidades = pe_pesos / ticket_promedio if ticket_promedio > 0 else 0

    # Situación actual
    excedente = ingresos - pe_pesos
    pct_sobre_pe = (excedente / pe_pesos * 100) if pe_pesos > 0 else 0

    return {
        "dias_analizados": dias,
        "ingresos": round(ingresos, 2),
        "costo_variable": round(costo_variable, 2),
        "costos_fijos_periodo": round(costos_fijos_periodo, 2),
        "costos_fijos_mensuales": round(costos_fijos_mensual, 2),
        "nomina_mensual": round(nomina_mensual, 2),
        "margen_contribucion_pct": round(margen_contribucion_pct, 1),
        "punto_equilibrio_pesos": round(pe_pesos, 2),
        "punto_equilibrio_diario": round(pe_diario, 2),
        "punto_equilibrio_unidades": round(pe_unidades, 0),
        "ticket_promedio": round(ticket_promedio, 2),
        "excedente_sobre_pe": round(excedente, 2),
        "pct_sobre_pe": round(pct_sobre_pe, 1),
        "es_rentable": excedente > 0,
        "numero_ventas": num_ventas,
    }


def flujo_efectivo_proyectado(db: Session, meses: int = 3) -> dict:
    """
    Proyección de flujo de efectivo a N meses basado en tendencias históricas.
    """

    hoy = _hoy_operacion()

    # Retroceder al cierre anterior conserva febrero y los meses de 31 días.
    ingresos_mensuales = []
    inicio = hoy.replace(day=1)
    for _ in range(3):
        fin = inicio - timedelta(days=1)
        inicio = fin.replace(day=1)
        total = _ventas_completadas_periodo(db, inicio, fin).with_entities(func.sum(Venta.total)).scalar()
        ingresos_mensuales.append(float(total or 0))

    ingreso_promedio = sum(ingresos_mensuales) / 3
    fijos = resumen_gastos_fijos(db)
    gastos_fijos_mes = fijos["total_mensual"]
    desglose_gastos = {g["concepto"]: g["monto_mensual"] for g in fijos["gastos"]}
    nomina = _nomina_mensual_estimada(db)
    total_egresos = gastos_fijos_mes + nomina

    # Proyección
    proyeccion = []
    saldo_acumulado = 0.0
    for i in range(1, meses + 1):
        mes_futuro = hoy.month + i
        anio = hoy.year + (mes_futuro - 1) // 12
        mes = ((mes_futuro - 1) % 12) + 1
        flujo_neto = ingreso_promedio - total_egresos
        saldo_acumulado += flujo_neto
        proyeccion.append({
            "mes": f"{anio}-{mes:02d}",
            "ingresos_estimados": round(ingreso_promedio, 2),
            "egresos_estimados": round(total_egresos, 2),
            "flujo_neto": round(flujo_neto, 2),
            "saldo_acumulado": round(saldo_acumulado, 2),
        })

    return {
        "meses_proyectados": meses,
        "ingreso_promedio_mensual": round(ingreso_promedio, 2),
        "ingresos_ultimos_3_meses": [round(x, 2) for x in ingresos_mensuales],
        "gastos_fijos_mensuales": round(gastos_fijos_mes, 2),
        "nomina_mensual": round(nomina, 2),
        "total_egresos_mensuales": round(total_egresos, 2),
        "desglose_gastos": desglose_gastos,
        "proyeccion": proyeccion,
    }


# ─── Comparativo anual (Year-over-Year) ──────────────────────────

def comparativo_anual(db: Session, anio: int) -> list[dict]:
    """
    Compara ventas mes a mes del año indicado vs. el año anterior.
    Retorna lista de {mes, ventas_actual, ventas_anterior, cambio_pct}.
    """
    inicio, fin = operation_period_bounds(date(anio - 1, 1, 1), date(anio, 12, 31))
    ventas = db.query(Venta.fecha, Venta.total).filter(
        Venta.estado == EstadoVenta.COMPLETADA,
        Venta.fecha >= inicio,
        Venta.fecha <= fin,
    ).all()
    totales: dict[tuple[int, int], float] = {}
    for fecha, total in ventas:
        local = _fecha_hora_operacion(fecha)
        clave = (local.year, local.month)
        totales[clave] = totales.get(clave, 0.0) + float(total or 0)

    resultados = []
    for mes in range(1, 13):
        ventas_actual = totales.get((anio, mes), 0.0)
        ventas_anterior = totales.get((anio - 1, mes), 0.0)

        if ventas_anterior > 0:
            cambio_pct = round(
                ((ventas_actual - ventas_anterior) / ventas_anterior) * 100, 2
            )
        elif ventas_actual > 0:
            cambio_pct = 100.0
        else:
            cambio_pct = 0.0

        resultados.append({
            "mes": mes,
            "ventas_actual": round(ventas_actual, 2),
            "ventas_anterior": round(ventas_anterior, 2),
            "cambio_pct": cambio_pct,
        })

    return resultados


# ─── Análisis de estacionalidad ──────────────────────────────────

def analisis_estacionalidad(db: Session) -> dict:
    """
    Analiza patrones estacionales de ventas históricas.
    Identifica meses y fechas pico (Día de Muertos, Navidad,
    Día de las Madres, San Valentín, etc.)
    """
    ventas = db.query(Venta.fecha, Venta.total).filter(
        Venta.estado == EstadoVenta.COMPLETADA
    ).all()
    ventas_locales = [
        (_fecha_hora_operacion(fecha), float(total or 0))
        for fecha, total in ventas
        if fecha is not None
    ]

    # --- Ventas promedio por mes (todos los años) ---
    ventas_por_mes: list[dict] = []
    for mes in range(1, 13):
        ventas_mes = [(fecha, total) for fecha, total in ventas_locales if fecha.month == mes]
        total = sum(total for _, total in ventas_mes)
        conteo = len(ventas_mes)
        anios_distintos = len({fecha.year for fecha, _ in ventas_mes}) or 1
        promedio_mensual = total / anios_distintos
        ventas_por_mes.append({
            "mes": mes,
            "total_historico": round(total, 2),
            "promedio_anual": round(promedio_mensual, 2),
            "transacciones_totales": conteo,
        })

    # Promedio global para calcular índice estacional
    promedio_global = sum(m["promedio_anual"] for m in ventas_por_mes) / 12 if ventas_por_mes else 1
    for m in ventas_por_mes:
        m["indice_estacional"] = round(
            m["promedio_anual"] / promedio_global, 2
        ) if promedio_global > 0 else 0.0

    # --- Fechas especiales mexicanas ---
    fechas_especiales = [
        ("San Valentín", 2, 10, 14),
        ("Día de las Madres", 5, 7, 10),
        ("Día del Padre", 6, 15, 20),
        ("Independencia", 9, 13, 16),
        ("Día de Muertos", 10, 28, 31),
        ("Día de Muertos", 11, 1, 2),
        ("Navidad", 12, 20, 25),
        ("Año Nuevo", 12, 28, 31),
    ]

    picos_festivos: list[dict] = []
    for nombre, mes, desde, hasta in fechas_especiales:
        ventas_evento = [
            total
            for fecha, total in ventas_locales
            if fecha.month == mes and desde <= fecha.day <= hasta
        ]
        total_evento = sum(ventas_evento)
        if total_evento > 0:
            picos_festivos.append({
                "evento": nombre,
                "periodo": f"{desde}-{hasta}/{mes:02d}",
                "ventas_totales": round(float(total_evento), 2),
                "transacciones": len(ventas_evento),
            })

    # Ordenar picos por ventas descendente
    picos_festivos.sort(key=lambda x: x["ventas_totales"], reverse=True)

    # --- Día de la semana más fuerte ---
    ventas_por_dia_semana = []
    nombres_dia = {0: "Domingo", 1: "Lunes", 2: "Martes", 3: "Miércoles",
                   4: "Jueves", 5: "Viernes", 6: "Sábado"}
    for dow in range(7):
        ventas_dow = [
            total
            for fecha, total in ventas_locales
            if (fecha.weekday() + 1) % 7 == dow
        ]

        ventas_por_dia_semana.append({
            "dia": nombres_dia[dow],
            "dia_numero": dow,
            "ventas_totales": round(sum(ventas_dow), 2),
            "transacciones": len(ventas_dow),
        })

    # Mejor y peor mes
    mejor_mes = max(ventas_por_mes, key=lambda x: x["promedio_anual"]) if ventas_por_mes else None
    peor_mes = min(ventas_por_mes, key=lambda x: x["promedio_anual"]) if ventas_por_mes else None

    nombres_mes = {
        1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril",
        5: "Mayo", 6: "Junio", 7: "Julio", 8: "Agosto",
        9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre",
    }

    return {
        "ventas_por_mes": ventas_por_mes,
        "picos_festivos": picos_festivos,
        "ventas_por_dia_semana": ventas_por_dia_semana,
        "mejor_mes": {
            "mes": nombres_mes.get(mejor_mes["mes"], ""),
            "promedio_anual": mejor_mes["promedio_anual"],
        } if mejor_mes else None,
        "peor_mes": {
            "mes": nombres_mes.get(peor_mes["mes"], ""),
            "promedio_anual": peor_mes["promedio_anual"],
        } if peor_mes else None,
    }
