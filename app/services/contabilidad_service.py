"""
Servicio de contabilidad: catálogo de cuentas, pólizas de diario,
balance general, estado de resultados y conciliación bancaria.
"""

from decimal import Decimal
from datetime import date, datetime
from typing import TypedDict
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import func, and_, or_, case

from app.models.contabilidad import (
    CuentaContable, AsientoContable, LineaAsiento, MovimientoBancario,
    TipoCuenta, NaturalezaCuenta, TipoAsiento,
)
from app.models.venta import Venta, DetalleVenta, EstadoVenta
from app.models.cafeteria import CafeteriaVenta, DetalleCafeteriaVenta, EstadoCuentaCafeteria
from app.models.inventario import (
    Ingrediente, Producto, MovimientoInventario, TipoMovimiento,
)
from app.models.gasto_fijo import GastoFijo
from app.models.egreso import Egreso
from app.models.empleado import RegistroNomina
from app.models.merma import RegistroMerma
from app.core.time_utils import operation_period_bounds, operation_today
from app.services.pago_metodos import canal_pago, etiqueta_canal_pago
from app.services.venta_service import _normalizar_fecha_db, _zona_operacion

ZERO = Decimal("0")


def _pagos_operativos_venta(venta: Venta) -> list[dict]:
    """Devuelve pagos reales por canal; evita inflar bancos en ventas divididas."""
    if venta.pagos:
        return [
            {
                "canal": canal_pago(pago.metodo_pago, pago.terminal),
                "label": etiqueta_canal_pago(pago.metodo_pago, pago.terminal),
                "monto": pago.monto or ZERO,
                "referencia": pago.referencia,
            }
            for pago in venta.pagos
            if getattr(pago, "estado", "pagado") == "pagado"
        ]
    return [{
        "canal": canal_pago(venta.metodo_pago, venta.terminal),
        "label": etiqueta_canal_pago(venta.metodo_pago, venta.terminal),
        "monto": venta.total or ZERO,
        "referencia": venta.pago_externo_referencia,
    }]


# ─── Catálogo de cuentas ──────────────────────────────────────────

_CATALOGO_DEFAULT = [
    # (codigo, nombre, tipo, naturaleza, nivel)
    ("1000", "Activo", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 1),
    ("1100", "Activo circulante", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 2),
    ("1101", "Caja", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1102", "Bancos", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1103", "Clientes", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1104", "Inventario materia prima", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1105", "Inventario producto terminado", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1106", "IVA acreditable", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1200", "Activo fijo", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 2),
    ("1201", "Equipo de panadería", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1202", "Mobiliario y equipo", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("1203", "Vehículos", TipoCuenta.ACTIVO, NaturalezaCuenta.DEUDORA, 3),
    ("2000", "Pasivo", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 1),
    ("2100", "Pasivo circulante", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 2),
    ("2101", "Proveedores", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 3),
    ("2102", "Impuestos por pagar", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 3),
    ("2103", "IVA por pagar", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 3),
    ("2104", "ISR por pagar", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 3),
    ("2105", "IMSS por pagar", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 3),
    ("2106", "Nómina por pagar", TipoCuenta.PASIVO, NaturalezaCuenta.ACREEDORA, 3),
    ("3000", "Capital", TipoCuenta.CAPITAL, NaturalezaCuenta.ACREEDORA, 1),
    ("3100", "Capital contable", TipoCuenta.CAPITAL, NaturalezaCuenta.ACREEDORA, 2),
    ("3101", "Capital social", TipoCuenta.CAPITAL, NaturalezaCuenta.ACREEDORA, 3),
    ("3102", "Utilidades acumuladas", TipoCuenta.CAPITAL, NaturalezaCuenta.ACREEDORA, 3),
    ("3103", "Utilidad del ejercicio", TipoCuenta.CAPITAL, NaturalezaCuenta.ACREEDORA, 3),
    ("4000", "Ingresos", TipoCuenta.INGRESO, NaturalezaCuenta.ACREEDORA, 1),
    ("4100", "Ingresos operativos", TipoCuenta.INGRESO, NaturalezaCuenta.ACREEDORA, 2),
    ("4101", "Ventas de mostrador", TipoCuenta.INGRESO, NaturalezaCuenta.ACREEDORA, 3),
    ("4102", "Ventas por pedido", TipoCuenta.INGRESO, NaturalezaCuenta.ACREEDORA, 3),
    ("4103", "Ventas WhatsApp", TipoCuenta.INGRESO, NaturalezaCuenta.ACREEDORA, 3),
    ("5000", "Costos", TipoCuenta.COSTO, NaturalezaCuenta.DEUDORA, 1),
    ("5100", "Costo de ventas", TipoCuenta.COSTO, NaturalezaCuenta.DEUDORA, 2),
    ("5101", "Materia prima consumida", TipoCuenta.COSTO, NaturalezaCuenta.DEUDORA, 3),
    ("5102", "Mano de obra directa", TipoCuenta.COSTO, NaturalezaCuenta.DEUDORA, 3),
    ("5103", "Mermas y desperdicios", TipoCuenta.COSTO, NaturalezaCuenta.DEUDORA, 3),
    ("6000", "Gastos", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 1),
    ("6100", "Gastos de operación", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 2),
    ("6101", "Renta", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 3),
    ("6102", "Servicios (luz, agua, gas)", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 3),
    ("6103", "Nómina administrativa", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 3),
    ("6104", "Impuestos y derechos", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 3),
    ("6105", "Mantenimiento", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 3),
    ("6106", "Publicidad", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 3),
    ("6107", "Depreciación", TipoCuenta.GASTO, NaturalezaCuenta.DEUDORA, 3),
]


def catalogo_cuentas(db: Session) -> dict[str, list[dict]]:
    """Retorna catálogo de cuentas agrupado por tipo."""
    cuentas = db.query(CuentaContable).filter(
        CuentaContable.activa.is_(True)
    ).order_by(CuentaContable.codigo).all()

    resultado: dict[str, list[dict]] = {}
    for c in cuentas:
        tipo = c.tipo.value
        resultado.setdefault(tipo, []).append({
            "id": c.id,
            "codigo": c.codigo,
            "nombre": c.nombre,
            "tipo": tipo,
            "naturaleza": c.naturaleza.value,
            "nivel": c.nivel,
            "padre_id": c.padre_id,
        })
    return resultado


def crear_cuenta(db: Session, data: dict) -> CuentaContable:
    """Crea una cuenta contable."""
    cuenta = CuentaContable(
        codigo=data["codigo"],
        nombre=data["nombre"],
        tipo=TipoCuenta(data["tipo"]),
        naturaleza=NaturalezaCuenta(data["naturaleza"]),
        nivel=data.get("nivel", 3),
        padre_id=data.get("padre_id"),
    )
    db.add(cuenta)
    db.commit()
    db.refresh(cuenta)
    return cuenta


def seedear_catalogo(db: Session) -> int:
    """Siembra catálogo de cuentas por defecto si está vacío. Retorna cuentas creadas."""
    existentes = db.query(CuentaContable).count()
    if existentes > 0:
        return 0

    # Build parent mapping
    cuentas_map: dict[str, int] = {}
    for codigo, nombre, tipo, naturaleza, nivel in _CATALOGO_DEFAULT:
        padre_id = None
        if nivel == 2:
            padre_code = codigo[:1] + "000"
            padre_id = cuentas_map.get(padre_code)
        elif nivel == 3:
            padre_code = codigo[:2] + "00"
            padre_id = cuentas_map.get(padre_code)

        cuenta = CuentaContable(
            codigo=codigo, nombre=nombre, tipo=tipo,
            naturaleza=naturaleza, nivel=nivel, padre_id=padre_id,
        )
        db.add(cuenta)
        db.flush()
        cuentas_map[codigo] = cuenta.id

    db.commit()
    return len(_CATALOGO_DEFAULT)


# ─── Asientos contables (pólizas) ────────────────────────────────

def crear_asiento(
    db: Session,
    fecha: date,
    concepto: str,
    tipo: str,
    lineas: list[dict],
    usuario_id: int,
    referencia_id: int | None = None,
    referencia_tipo: str | None = None,
) -> AsientoContable:
    """
    Crea asiento contable con validación de partida doble.
    lineas: [{cuenta_codigo, debe, haber, concepto}]
    """
    total_debe = sum(Decimal(str(l.get("debe", 0))) for l in lineas)
    total_haber = sum(Decimal(str(l.get("haber", 0))) for l in lineas)
    if total_debe != total_haber:
        raise ValueError(
            f"Asiento descuadrado: debe={total_debe}, haber={total_haber}"
        )

    # Generate sequential number
    prefijo = {"ingreso": "I", "egreso": "E", "nomina": "N", "ajuste": "A"}.get(tipo, "P")
    ultimo = db.query(AsientoContable).filter(
        AsientoContable.numero.like(f"{prefijo}-%")
    ).order_by(AsientoContable.id.desc()).first()
    if ultimo:
        num = int(ultimo.numero.split("-")[1]) + 1
    else:
        num = 1
    numero = f"{prefijo}-{num:04d}"

    asiento = AsientoContable(
        numero=numero, fecha=fecha, concepto=concepto,
        tipo=TipoAsiento(tipo), usuario_id=usuario_id,
        referencia_id=referencia_id, referencia_tipo=referencia_tipo,
    )
    db.add(asiento)
    db.flush()

    for l in lineas:
        cuenta = db.query(CuentaContable).filter(
            CuentaContable.codigo == l["cuenta_codigo"]
        ).first()
        if not cuenta:
            raise ValueError(f"Cuenta {l['cuenta_codigo']} no encontrada")
        db.add(LineaAsiento(
            asiento_id=asiento.id,
            cuenta_id=cuenta.id,
            debe=Decimal(str(l.get("debe", 0))),
            haber=Decimal(str(l.get("haber", 0))),
            concepto=l.get("concepto"),
        ))

    db.commit()
    db.refresh(asiento)
    return asiento


class LineaDiario(TypedDict):
    cuenta_codigo: str
    cuenta_nombre: str
    debe: float
    haber: float
    concepto: str | None


class SaldoCuenta(TypedDict):
    cuenta: str
    saldo: float


def libro_diario(db: Session, fecha_inicio: date, fecha_fin: date) -> list[dict]:
    """Libro diario: asientos con líneas en un periodo."""
    asientos = db.query(AsientoContable).options(
        selectinload(AsientoContable.lineas).joinedload(LineaAsiento.cuenta),
    ).filter(
        and_(
            AsientoContable.fecha >= fecha_inicio,
            AsientoContable.fecha <= fecha_fin,
        )
    ).order_by(AsientoContable.fecha, AsientoContable.numero).all()

    resultado = []
    for a in asientos:
        lineas: list[LineaDiario] = []
        for l in a.lineas:
            lineas.append({
                "cuenta_codigo": l.cuenta.codigo,
                "cuenta_nombre": l.cuenta.nombre,
                "debe": float(l.debe),
                "haber": float(l.haber),
                "concepto": l.concepto,
            })
        resultado.append({
            "id": a.id,
            "numero": a.numero,
            "fecha": a.fecha.isoformat(),
            "concepto": a.concepto,
            "tipo": a.tipo.value,
            "aprobado": a.aprobado,
            "lineas": lineas,
            "total_debe": sum(l["debe"] for l in lineas),
            "total_haber": sum(l["haber"] for l in lineas),
        })
    return resultado


# ─── Balance general ──────────────────────────────────────────────

def balance_general(db: Session, fecha_corte: date | None = None) -> dict:
    """
    Balance general a una fecha de corte.
    Combina saldos de pólizas contables + estimaciones de datos operativos.
    """
    corte = fecha_corte or operation_today()
    _, corte_dt = operation_period_bounds(corte, corte)

    # 1. Saldos desde pólizas contables
    saldos_polizas = _saldos_cuentas(db, corte)

    # 2. Estimaciones directas de datos operativos
    # Caja: solo la porción en efectivo, incluso cuando la venta fue dividida.
    ventas_corte = db.query(Venta).options(selectinload(Venta.pagos)).filter(
        and_(Venta.estado == EstadoVenta.COMPLETADA, Venta.fecha <= corte_dt)
    ).all()
    efectivo = sum(
        pago["monto"]
        for venta in ventas_corte
        for pago in _pagos_operativos_venta(venta)
        if pago["canal"] == "efectivo"
    )

    # Inventario materia prima
    inv_mp = ZERO
    ingredientes = db.query(Ingrediente).filter(Ingrediente.activo.is_(True)).all()
    for ing in ingredientes:
        inv_mp += (ing.stock_actual or ZERO) * (ing.costo_unitario or ZERO)

    # Inventario producto terminado
    inv_pt = ZERO
    productos = db.query(Producto).filter(Producto.activo.is_(True)).all()
    for p in productos:
        inv_pt += (p.stock_actual or ZERO) * (p.costo_produccion or ZERO)

    # IVA por pagar (cobrado en ventas)
    iva_cobrado = db.query(func.coalesce(func.sum(Venta.iva_16), 0)).filter(
        and_(Venta.estado == EstadoVenta.COMPLETADA, Venta.fecha <= corte_dt)
    ).scalar()

    # Build balance
    activos: list[SaldoCuenta] = [
        {"cuenta": "1101 - Caja", "saldo": float(efectivo)},
        {"cuenta": "1102 - Bancos", "saldo": float(saldos_polizas.get("1102", ZERO))},
        {"cuenta": "1104 - Inventario materia prima", "saldo": float(inv_mp)},
        {"cuenta": "1105 - Inventario producto terminado", "saldo": float(inv_pt)},
    ]
    nombres_cuentas = {c: n for c, n in db.query(CuentaContable.codigo, CuentaContable.nombre)}
    # Add any poliza-based activo accounts not already listed
    for codigo, saldo in saldos_polizas.items():
        if codigo.startswith("1") and codigo not in ("1101", "1102", "1104", "1105") and saldo != ZERO:
            nombre = nombres_cuentas.get(codigo, codigo)
            activos.append({"cuenta": f"{codigo} - {nombre}", "saldo": float(saldo)})

    pasivos: list[SaldoCuenta] = [
        {"cuenta": "2103 - IVA por pagar", "saldo": float(iva_cobrado)},
    ]
    for codigo, saldo in saldos_polizas.items():
        if codigo.startswith("2") and codigo != "2103" and saldo != ZERO:
            nombre = nombres_cuentas.get(codigo, codigo)
            pasivos.append({"cuenta": f"{codigo} - {nombre}", "saldo": float(saldo)})

    capital_items: list[SaldoCuenta] = []
    for codigo, saldo in saldos_polizas.items():
        if codigo.startswith("3") and saldo != ZERO:
            nombre = nombres_cuentas.get(codigo, codigo)
            capital_items.append({"cuenta": f"{codigo} - {nombre}", "saldo": float(saldo)})

    total_activos = sum(a["saldo"] for a in activos)
    total_pasivos = sum(p["saldo"] for p in pasivos)
    total_capital = sum(c["saldo"] for c in capital_items)

    # Utilidad implícita = Activos - Pasivos - Capital registrado
    utilidad_implicita = total_activos - total_pasivos - total_capital
    if abs(utilidad_implicita) > 0.01:
        capital_items.append({
            "cuenta": "3103 - Utilidad del ejercicio",
            "saldo": round(utilidad_implicita, 2),
        })
        total_capital += utilidad_implicita

    return {
        "fecha_corte": corte.isoformat(),
        "activos": activos,
        "pasivos": pasivos,
        "capital": capital_items,
        "total_activos": round(total_activos, 2),
        "total_pasivos": round(total_pasivos, 2),
        "total_capital": round(total_capital, 2),
        "cuadra": abs(total_activos - total_pasivos - total_capital) < 0.01,
    }


def _saldos_cuentas(db: Session, fecha_corte: date) -> dict[str, Decimal]:
    """Calcula saldos acumulados por cuenta desde pólizas."""
    lineas = db.query(
        CuentaContable.codigo,
        CuentaContable.naturaleza,
        func.coalesce(func.sum(LineaAsiento.debe), 0).label("total_debe"),
        func.coalesce(func.sum(LineaAsiento.haber), 0).label("total_haber"),
    ).join(
        LineaAsiento, LineaAsiento.cuenta_id == CuentaContable.id
    ).join(
        AsientoContable, AsientoContable.id == LineaAsiento.asiento_id
    ).filter(
        AsientoContable.fecha <= fecha_corte
    ).group_by(
        CuentaContable.codigo, CuentaContable.naturaleza
    ).all()

    saldos = {}
    for codigo, naturaleza, total_debe, total_haber in lineas:
        if naturaleza == NaturalezaCuenta.DEUDORA:
            saldos[codigo] = Decimal(str(total_debe)) - Decimal(str(total_haber))
        else:
            saldos[codigo] = Decimal(str(total_haber)) - Decimal(str(total_debe))
    return saldos


# ─── Estado de resultados ─────────────────────────────────────────

def estado_resultados(db: Session, fecha_inicio: date, fecha_fin: date) -> dict:
    """Estado de resultados (P&L) para un periodo."""
    zona = _zona_operacion()
    inicio_dt = _normalizar_fecha_db(datetime.combine(fecha_inicio, datetime.min.time(), tzinfo=zona))
    fin_dt = _normalizar_fecha_db(datetime.combine(fecha_fin, datetime.max.time(), tzinfo=zona))

    # Ingresos: mostrador + entregas B2B de cafetería no canceladas.
    filtro_ventas = and_(Venta.estado == EstadoVenta.COMPLETADA,
                         Venta.fecha >= inicio_dt, Venta.fecha <= fin_dt)
    filtro_cafe = and_(CafeteriaVenta.estado != EstadoCuentaCafeteria.CANCELADA,
                      CafeteriaVenta.fecha >= inicio_dt, CafeteriaVenta.fecha <= fin_dt)
    numero_ventas, ingresos_mostrador, iva_mostrador = db.query(
        func.count(Venta.id), func.coalesce(func.sum(Venta.total), 0),
        func.coalesce(func.sum(Venta.iva_16), 0),
    ).filter(filtro_ventas).one()
    numero_entregas, ingresos_cafeteria, iva_cafe, cobrado_cafeteria, saldo_cafeteria = db.query(
        func.count(CafeteriaVenta.id), func.coalesce(func.sum(CafeteriaVenta.total), 0),
        func.coalesce(func.sum(CafeteriaVenta.iva_16), 0),
        func.coalesce(func.sum(CafeteriaVenta.monto_pagado), 0),
        func.coalesce(func.sum(case(
            (CafeteriaVenta.total > CafeteriaVenta.monto_pagado,
             CafeteriaVenta.total - CafeteriaVenta.monto_pagado), else_=0,
        )), 0),
    ).filter(filtro_cafe).one()
    ingresos_brutos = ingresos_mostrador + ingresos_cafeteria
    iva_cobrado = iva_mostrador + iva_cafe
    ingresos_netos = ingresos_brutos - iva_cobrado

    # Aggregate in SQL: report latency must not grow by one round trip per line.
    sin_costo = or_(Producto.costo_produccion.is_(None), Producto.costo_produccion <= 0)
    costo_mostrador, lineas_mostrador, faltantes_mostrador = db.query(func.coalesce(func.sum(
        DetalleVenta.cantidad * Producto.costo_produccion,
    ), 0), func.count(DetalleVenta.id), func.coalesce(func.sum(case((sin_costo, 1), else_=0)), 0)
    ).select_from(DetalleVenta).join(Venta, Venta.id == DetalleVenta.venta_id).outerjoin(
        Producto, Producto.id == DetalleVenta.producto_id,
    ).filter(filtro_ventas).one()
    costo_cafe, lineas_cafe, faltantes_cafe = db.query(func.coalesce(func.sum(
        DetalleCafeteriaVenta.cantidad * Producto.costo_produccion,
    ), 0), func.count(DetalleCafeteriaVenta.id), func.coalesce(func.sum(case((sin_costo, 1), else_=0)), 0)
    ).select_from(DetalleCafeteriaVenta).join(
        CafeteriaVenta, CafeteriaVenta.id == DetalleCafeteriaVenta.venta_id,
    ).outerjoin(Producto, Producto.id == DetalleCafeteriaVenta.producto_id).filter(filtro_cafe).one()
    costo_ventas = costo_mostrador + costo_cafe

    utilidad_bruta = ingresos_netos - costo_ventas

    # Gastos de operación configurados o capturados explícitamente.
    gastos_fijos = db.query(GastoFijo).filter(GastoFijo.activo.is_(True)).all()
    dias_periodo = max((fecha_fin - fecha_inicio).days, 1)
    gastos_desglose_decimal: dict[str, Decimal] = {}
    total_gastos_op = ZERO
    for g in gastos_fijos:
        monto_periodo = _prorratear_gasto(g.monto, g.periodicidad, dias_periodo)
        concepto = f"{g.concepto} (recurrente)"
        gastos_desglose_decimal[concepto] = (
            gastos_desglose_decimal.get(concepto, ZERO) + monto_periodo
        )
        total_gastos_op += monto_periodo

    egresos = db.query(Egreso).filter(
        and_(
            Egreso.activo.is_(True),
            Egreso.fecha >= fecha_inicio,
            Egreso.fecha <= fecha_fin,
        )
    ).all()
    total_recurrentes = total_gastos_op
    costos_capturados = ZERO
    egresos_sin_clasificar = ZERO
    cantidad_costos = cantidad_sin_clasificar = 0
    categorias: dict[str, Decimal] = {}
    proveedores: dict[str, Decimal] = {}
    for egreso in egresos:
        monto = egreso.monto or ZERO
        if egreso.clasificacion == "costo":
            costos_capturados += monto
            cantidad_costos += 1
            continue
        if egreso.clasificacion is None:
            egresos_sin_clasificar += monto
            cantidad_sin_clasificar += 1
        concepto = egreso.concepto
        gastos_desglose_decimal[concepto] = (
            gastos_desglose_decimal.get(concepto, ZERO) + monto
        )
        total_gastos_op += monto
        categorias[egreso.categoria] = categorias.get(egreso.categoria, ZERO) + monto
        proveedor = egreso.proveedor or "Sin proveedor"
        proveedores[proveedor] = proveedores.get(proveedor, ZERO) + monto
    total_egresos = total_gastos_op - total_recurrentes

    # Nómina en el periodo
    nominas = db.query(RegistroNomina).filter(
        and_(RegistroNomina.periodo_inicio >= fecha_inicio,
             RegistroNomina.periodo_fin <= fecha_fin)
    ).all()
    total_nomina = sum((n.neto_a_pagar or ZERO for n in nominas), ZERO)
    if total_nomina > 0:
        gastos_desglose_decimal["Nómina registrada"] = total_nomina
        total_gastos_op += total_nomina

    # Las mermas del módulo dedicado usan su fecha declarada. Los movimientos
    # restantes cubren la captura rápida y pérdidas generadas por producción.
    mermas_registradas = Decimal(str(
        db.query(func.coalesce(func.sum(RegistroMerma.costo_total), 0)).filter(
            and_(
                RegistroMerma.fecha_merma >= fecha_inicio,
                RegistroMerma.fecha_merma <= fecha_fin,
            )
        ).scalar() or 0
    ))
    mermas_movimientos = Decimal(str(
        db.query(func.coalesce(
            func.sum(
                MovimientoInventario.cantidad * MovimientoInventario.costo_unitario
            ),
            0,
        )).filter(
            and_(
                MovimientoInventario.tipo.in_([
                    TipoMovimiento.SALIDA_MERMA,
                    TipoMovimiento.SALIDA_CADUCIDAD,
                ]),
                MovimientoInventario.fecha >= inicio_dt,
                MovimientoInventario.fecha <= fin_dt,
                or_(
                    MovimientoInventario.referencia.is_(None),
                    ~MovimientoInventario.referencia.like("Merma (%): %"),
                ),
            )
        ).scalar() or 0
    ))
    mermas = mermas_registradas + mermas_movimientos

    utilidad_operacion = utilidad_bruta - total_gastos_op - mermas
    # Los impuestos sólo reducen la utilidad cuando fueron capturados como egreso.
    utilidad_neta = utilidad_operacion
    gastos_desglose = {
        concepto: float(monto)
        for concepto, monto in gastos_desglose_decimal.items()
    }
    notas = ["El costo de ventas usa el costo actual del catálogo; no es un costo histórico congelado."]
    if cantidad_costos:
        notas.append("Los costos capturados son compras registradas y no se suman al costo de ventas ni a los gastos; concílialos con inventario y recetas para evitar duplicados.")
    if cantidad_sin_clasificar:
        notas.append(f"{cantidad_sin_clasificar} egresos sin clasificar siguen incluidos en gastos; revisa si alguno es costo.")
    faltantes = faltantes_mostrador + faltantes_cafe
    if faltantes:
        notas.append(f"{faltantes} líneas vendidas no tienen costo positivo registrado. La utilidad puede estar sobreestimada.")
    if total_recurrentes:
        notas.append("Los recurrentes son estimaciones prorrateadas, no pagos confirmados. Revisar coincidencias con los egresos capturados.")
    if total_nomina and categorias.get("nomina", ZERO):
        notas.append("Hay nómina registrada y egresos de nómina en el periodo; verificar que no correspondan al mismo pago.")
    if categorias.get("insumos", ZERO):
        notas.append("Los egresos de insumos se suman a los gastos; revisar su posible coincidencia con el costo de ventas.")
    if saldo_cafeteria:
        notas.append("Los ingresos incluyen entregas B2B pendientes de cobro; la utilidad no equivale al efectivo disponible.")

    return {
        "periodo": {"inicio": fecha_inicio.isoformat(), "fin": fecha_fin.isoformat()},
        "ingresos_brutos": float(ingresos_brutos),
        "ingresos_mostrador": float(ingresos_mostrador),
        "ingresos_cafeteria": float(ingresos_cafeteria),
        "cafeteria_b2b": {
            "entregas": numero_entregas,
            "llevado": float(ingresos_cafeteria),
            "cobrado": float(cobrado_cafeteria),
            "cuentas_por_cobrar": float(saldo_cafeteria),
            "separado_corte_diario_mostrador": True,
        },
        "iva_cobrado": float(iva_cobrado),
        "ingresos_netos": float(ingresos_netos),
        "costo_ventas": float(costo_ventas),
        "utilidad_bruta": float(utilidad_bruta),
        "margen_bruto_pct": round(float(utilidad_bruta / ingresos_netos * 100), 1) if ingresos_netos else 0,
        "gastos_operacion": gastos_desglose,
        "total_gastos_operacion": float(total_gastos_op),
        "composicion_gastos": {
            "egresos_registrados": float(total_egresos),
            "cantidad_egresos": len(egresos),
            "costos_capturados": float(costos_capturados),
            "cantidad_costos": cantidad_costos,
            "egresos_sin_clasificar": float(egresos_sin_clasificar),
            "cantidad_sin_clasificar": cantidad_sin_clasificar,
            "recurrentes_estimados": float(total_recurrentes),
            "nomina_registrada": float(total_nomina),
        },
        "egresos_por_categoria": {k: float(v) for k, v in sorted(categorias.items(), key=lambda item: (-item[1], item[0]))},
        "egresos_por_proveedor": {k: float(v) for k, v in sorted(proveedores.items(), key=lambda item: (-item[1], item[0]))},
        "calidad_datos": {
            "resultado_estimado": True,
            "lineas_vendidas": lineas_mostrador + lineas_cafe,
            "lineas_sin_costo": faltantes,
            "notas": notas,
        },
        "mermas": float(mermas),
        "utilidad_operacion": float(utilidad_operacion),
        "utilidad_neta": float(utilidad_neta),
        "margen_neto_pct": round(float(utilidad_neta / ingresos_netos * 100), 1) if ingresos_netos else 0,
        "numero_ventas": numero_ventas,
        "numero_entregas_cafeteria": numero_entregas,
    }


def _prorratear_gasto(monto: Decimal, periodicidad: str, dias: int) -> Decimal:
    """Prorratea un gasto fijo al número de días del periodo."""
    if periodicidad == "mensual":
        diario = monto / Decimal("30")
    elif periodicidad == "quincenal":
        diario = monto / Decimal("15")
    elif periodicidad == "semanal":
        diario = monto / Decimal("7")
    else:
        diario = monto / Decimal("30")
    return (diario * Decimal(str(dias))).quantize(Decimal("0.01"))


# ─── Conciliación bancaria ────────────────────────────────────────

def registrar_movimiento_banco(db: Session, data: dict) -> MovimientoBancario:
    """Registra un movimiento bancario."""
    mov = MovimientoBancario(
        fecha=date.fromisoformat(data["fecha"]) if isinstance(data["fecha"], str) else data["fecha"],
        concepto=data["concepto"],
        referencia=data.get("referencia"),
        deposito=Decimal(str(data.get("deposito", 0))),
        retiro=Decimal(str(data.get("retiro", 0))),
        saldo=Decimal(str(data.get("saldo", 0))),
        notas=data.get("notas"),
    )
    db.add(mov)
    db.commit()
    db.refresh(mov)
    return mov


def conciliar_movimiento(
    db: Session, movimiento_id: int, venta_id: int | None = None
) -> MovimientoBancario:
    """Marca un movimiento bancario como conciliado."""
    mov = db.query(MovimientoBancario).filter(
        MovimientoBancario.id == movimiento_id
    ).first()
    if not mov:
        raise ValueError("Movimiento bancario no encontrado")
    mov.conciliado = True
    if venta_id:
        mov.venta_id = venta_id
    db.commit()
    db.refresh(mov)
    return mov


def conciliacion_bancaria(db: Session, mes: int, anio: int) -> dict:
    """Conciliación bancaria del mes: banco vs sistema."""
    primer_dia = date(anio, mes, 1)
    if mes == 12:
        ultimo_dia = date(anio + 1, 1, 1)
    else:
        ultimo_dia = date(anio, mes + 1, 1)

    zona = _zona_operacion()
    inicio_dt = _normalizar_fecha_db(
        datetime.combine(primer_dia, datetime.min.time(), tzinfo=zona)
    )
    fin_dt = _normalizar_fecha_db(
        datetime.combine(ultimo_dia, datetime.min.time(), tzinfo=zona)
    )

    # Movimientos bancarios del mes
    movs_banco = db.query(MovimientoBancario).filter(
        and_(MovimientoBancario.fecha >= primer_dia,
             MovimientoBancario.fecha < ultimo_dia)
    ).order_by(MovimientoBancario.fecha).all()

    # Ventas con tarjeta/transferencia del mes (depósitos esperados).
    # Se calcula por pago para no mezclar efectivo en ventas divididas.
    ventas_mes = db.query(Venta).options(selectinload(Venta.pagos)).filter(
        and_(Venta.estado == EstadoVenta.COMPLETADA,
             Venta.fecha >= inicio_dt, Venta.fecha < fin_dt)
    ).all()
    pagos_electronicos = []
    for venta in ventas_mes:
        for pago in _pagos_operativos_venta(venta):
            if pago["canal"] in {"transferencia", "clip", "bbva", "tarjeta"}:
                pagos_electronicos.append({"venta": venta, **pago})

    # Identify conciliadas vs pendientes
    ventas_conciliadas_ids = {m.venta_id for m in movs_banco if m.venta_id and m.conciliado}
    pagos_no_conciliados = [
        item for item in pagos_electronicos
        if item["venta"].id not in ventas_conciliadas_ids
    ]

    total_depositos = sum(float(m.deposito or 0) for m in movs_banco)
    total_retiros = sum(float(m.retiro or 0) for m in movs_banco)
    saldo_banco = total_depositos - total_retiros
    saldo_sistema = sum(float(item["monto"]) for item in pagos_electronicos)
    conciliados = sum(1 for m in movs_banco if m.conciliado)

    movs_list = []
    for m in movs_banco:
        movs_list.append({
            "id": m.id,
            "fecha": m.fecha.isoformat(),
            "concepto": m.concepto,
            "referencia": m.referencia,
            "deposito": float(m.deposito),
            "retiro": float(m.retiro),
            "saldo": float(m.saldo),
            "conciliado": m.conciliado,
            "venta_id": m.venta_id,
        })

    ventas_pend = []
    for item in pagos_no_conciliados:
        v = item["venta"]
        ventas_pend.append({
            "id": v.id,
            "folio": v.folio,
            "fecha": v.fecha.isoformat() if v.fecha else "",
            "total": float(item["monto"]),
            "metodo": item["label"],
            "canal": item["canal"],
            "referencia": item.get("referencia") or "",
        })

    return {
        "mes": mes,
        "anio": anio,
        "movimientos_banco": movs_list,
        "ventas_no_conciliadas": ventas_pend,
        "total_depositos": round(total_depositos, 2),
        "total_retiros": round(total_retiros, 2),
        "saldo_banco": round(saldo_banco, 2),
        "saldo_sistema": round(saldo_sistema, 2),
        "diferencia": round(saldo_banco - saldo_sistema, 2),
        "total_movimientos": len(movs_banco),
        "conciliados": conciliados,
        "porcentaje_conciliado": round(conciliados / max(len(movs_banco), 1) * 100, 1),
    }
