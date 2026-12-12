"""Periodos operativos, egresos registrados y costo de consultas."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO

import pytest
from pypdf import PdfReader
from sqlalchemy import event

from app.core.config import settings
from app.models.cliente import Cliente
from app.models.egreso import Egreso
from app.models.gasto_fijo import GastoFijo
from app.models.venta import EstadoVenta, MetodoPago, PagoVenta, TerminalPago, Venta
from app.services.reportes_service import reporte_egresos_periodo, reporte_ventas_periodo


def _venta(db, usuario_id, folio, fecha, total="100", estado=EstadoVenta.COMPLETADA):
    venta = Venta(
        usuario_id=usuario_id, folio=folio, fecha=fecha, estado=estado,
        subtotal=Decimal(total), total=Decimal(total), metodo_pago=MetodoPago.EFECTIVO,
    )
    db.add(venta)
    db.flush()
    return venta


def test_periodo_septiembre_respeta_cdmx_pagos_y_estados(db, admin_user, monkeypatch):
    monkeypatch.setattr(settings, "APP_TIMEZONE", "America/Mexico_City")
    _venta(db, admin_user.id, "ANTES", datetime(2026, 9, 1, 5, 59, 59, tzinfo=timezone.utc))
    primero = _venta(db, admin_user.id, "PRIMERO", datetime(2026, 9, 1, 6, tzinfo=timezone.utc))
    ultimo = _venta(db, admin_user.id, "ULTIMO", datetime(2026, 10, 1, 5, 59, 59, tzinfo=timezone.utc), "300")
    _venta(db, admin_user.id, "DESPUES", datetime(2026, 10, 1, 6, tzinfo=timezone.utc))
    _venta(db, admin_user.id, "CANCELADA", datetime(2026, 9, 2, 12, tzinfo=timezone.utc), estado=EstadoVenta.CANCELADA)
    _venta(db, admin_user.id, "PENDIENTE", datetime(2026, 9, 2, 12, tzinfo=timezone.utc), estado=EstadoVenta.PENDIENTE)
    db.add_all([
        PagoVenta(venta_id=primero.id, metodo_pago=MetodoPago.EFECTIVO, monto=Decimal("100")),
        PagoVenta(venta_id=ultimo.id, metodo_pago=MetodoPago.EFECTIVO, monto=Decimal("50")),
        PagoVenta(venta_id=ultimo.id, metodo_pago=MetodoPago.TARJETA_CREDITO, terminal=TerminalPago.BBVA, monto=Decimal("250")),
    ])
    db.commit()
    r = reporte_ventas_periodo(db, date(2026, 9, 1), date(2026, 9, 30))
    assert r["resumen"]["numero_ventas"] == 2
    assert r["resumen"]["total"] == 400
    assert r["resumen"]["ticket_promedio"] == 200
    assert r["por_metodo_pago"]["efectivo"]["total"] == 150
    assert r["por_metodo_pago"]["bbva"]["total"] == 250
    assert r["por_dia"] == {
        "2026-09-01": {"cantidad": 1, "total": 100},
        "2026-09-30": {"cantidad": 1, "total": 300},
    }


def test_reporte_ventas_evitar_n_mas_uno(db, admin_user):
    for indice in range(120):
        venta = _venta(db, admin_user.id, f"PERF-{indice}", datetime(2026, 9, 2, 12, tzinfo=timezone.utc))
        db.add(PagoVenta(venta_id=venta.id, metodo_pago=MetodoPago.EFECTIVO, monto=Decimal("100")))
    db.commit()
    db.expunge_all()
    sentencias = []

    def capturar(_conn, _cursor, statement, _parameters, _context, _executemany):
        sentencias.append(statement)

    event.listen(db.bind, "before_cursor_execute", capturar)
    try:
        r = reporte_ventas_periodo(db, date(2026, 9, 1), date(2026, 9, 30))
    finally:
        event.remove(db.bind, "before_cursor_execute", capturar)
    assert r["resumen"]["total"] == 12000
    assert r["resumen"]["numero_ventas"] == 120
    assert len(sentencias) == 1
    assert "pagos_venta" in sentencias[0]
    assert "pago_externo_payload" not in sentencias[0]
    assert "detalles_venta" not in sentencias[0]


def test_filtros_ventas_por_cliente_canal_y_periodo(client, auth_headers, db, admin_user, monkeypatch):
    monkeypatch.setattr(settings, "APP_TIMEZONE", "America/Mexico_City")
    cliente = Cliente(nombre="Cliente & Asociación <Sur>", activo=False, telefono="5551234567")
    otro = Cliente(nombre="Cliente adicional")
    anterior = Cliente(nombre="Cliente de otro periodo")
    db.add_all([cliente, otro, anterior])
    db.flush()
    en_periodo = datetime(2026, 9, 4, 18, tzinfo=timezone.utc)
    antes = datetime(2026, 9, 1, 5, 59, tzinfo=timezone.utc)
    for folio, fecha, canal, vinculado, total, estado in [
        ("MOSTRADOR", en_periodo, "mostrador", cliente, "120", EstadoVenta.COMPLETADA),
        ("UBER", en_periodo, "uber_eats", cliente, "85.50", EstadoVenta.COMPLETADA),
        ("CDMX", en_periodo, "cdmx", cliente, "150.25", EstadoVenta.COMPLETADA),
        ("OTRO", en_periodo, "cdmx", otro, "600", EstadoVenta.COMPLETADA),
        ("ANON-UBER", en_periodo, "uber_eats", None, "55", EstadoVenta.COMPLETADA),
        ("ANON-POS", en_periodo, "mostrador", None, "30", EstadoVenta.COMPLETADA),
        ("CANCELADA", en_periodo, "cdmx", cliente, "999", EstadoVenta.CANCELADA),
        ("ANTERIOR", antes, "cdmx", anterior, "990", EstadoVenta.COMPLETADA),
    ]:
        venta = _venta(db, admin_user.id, folio, fecha, total, estado)
        venta.canal = canal
        venta.cliente = vinculado
    db.commit()
    ruta = "/api/v1/reportes/ventas"
    periodo = {"fecha_inicio": "2026-09-01", "fecha_fin": "2026-09-30"}

    def consultar(**filtros):
        respuesta = client.get(ruta, params={**periodo, **filtros}, headers=auth_headers)
        assert respuesta.status_code == 200
        return respuesta.json()

    todos = consultar()
    assert todos["resumen"]["total"] == 1040.75
    assert {c["nombre"] for c in todos["clientes"]} == {cliente.nombre, otro.nombre}
    assert all(set(c) == {"id", "nombre"} for c in todos["clientes"])
    assert todos["por_canal"]["uber_eats"] == {"label": "Uber Eats", "cantidad": 2, "total": 140.5}
    assert todos["por_canal"]["cdmx"]["total"] == 750.25

    assert consultar(cliente_id=cliente.id)["resumen"]["total"] == 355.75
    assert consultar(canal="uber_eats")["resumen"]["total"] == 140.5
    assert consultar(cliente_id=0, canal="uber_eats")["resumen"]["total"] == 55
    assert consultar(cliente_id=otro.id, canal="uber_eats")["resumen"]["total"] == 0
    filtrado = consultar(cliente_id=cliente.id, canal="cdmx")
    assert filtrado["filtros"] == {
        "cliente_id": cliente.id, "cliente_nombre": cliente.nombre,
        "canal": "cdmx", "canal_nombre": "México (CDMX)",
    }
    assert filtrado["resumen"]["numero_ventas"] == 1
    assert filtrado["resumen"]["total"] == filtrado["resumen"]["ticket_promedio"] == 150.25
    assert filtrado["por_metodo_pago"]["efectivo"]["total"] == 150.25
    assert filtrado["por_dia"] == {"2026-09-04": {"cantidad": 1, "total": 150.25}}
    assert set(filtrado["por_canal"]) == {"cdmx"}
    assert filtrado["clientes"] == todos["clientes"]

    pdf = client.get(ruta + "/pdf", params={**periodo, "cliente_id": cliente.id, "canal": "cdmx"}, headers=auth_headers)
    assert pdf.status_code == 200
    assert pdf.headers["content-disposition"].endswith(f"_cdmx_cliente_{cliente.id}.pdf")
    paginas = PdfReader(BytesIO(pdf.content)).pages
    assert len(paginas) == 1
    texto = paginas[0].extract_text()
    assert cliente.nombre in texto
    assert "México (CDMX)" in texto and "$150.25" in texto
    assert "$750.25" not in texto and "$1,040.75" not in texto

    for endpoint in (ruta, ruta + "/pdf"):
        assert client.get(endpoint, params={**periodo, "canal": "méxico"}, headers=auth_headers).status_code == 422
        assert client.get(endpoint, params={**periodo, "cliente_id": -1}, headers=auth_headers).status_code == 422
        assert client.get(endpoint, params=periodo).status_code == 401


def test_egresos_incluye_limites_y_excluye_anulados_y_presupuestos(db):
    for dia, monto, activo in [
        (date(2026, 8, 31), "999", True), (date(2026, 9, 1), "100.50", True),
        (date(2026, 9, 30), "200", True), (date(2026, 10, 1), "999", True),
        (date(2026, 9, 15), "999", False),
    ]:
        db.add(Egreso(concepto="Empaque", monto=Decimal(monto), fecha=dia, activo=activo,
                      categoria="empaque", metodo_pago="efectivo", proveedor="Proveedor"))
    db.add(GastoFijo(concepto="Presupuesto de renta", monto=Decimal("12000")))
    db.commit()
    r = reporte_egresos_periodo(db, date(2026, 9, 1), date(2026, 9, 30))
    assert r["resumen"] == {"total": 300.5, "numero_egresos": 2, "egreso_promedio": 150.25}
    assert r["por_categoria"]["empaque"] == {"cantidad": 2, "total": 300.5}
    assert r["por_metodo_pago"]["efectivo"]["total"] == 300.5
    assert [e["fecha"] for e in r["detalle"]] == ["2026-09-30", "2026-09-01"]


def test_egresos_no_trunca_mas_de_500_movimientos(db):
    db.add_all([Egreso(concepto=f"Gasto {i}", monto=Decimal("1.25"), fecha=date(2026, 9, 10)) for i in range(501)])
    db.commit()
    r = reporte_egresos_periodo(db, date(2026, 9, 1), date(2026, 9, 30))
    assert len(r["detalle"]) == r["resumen"]["numero_egresos"] == 501
    assert r["resumen"]["total"] == 626.25


@pytest.mark.parametrize("endpoint", ["ventas", "ventas/pdf", "egresos"])
@pytest.mark.parametrize("inicio,fin", [("2026-10-02", "2026-10-01"), ("2024-01-01", "2026-01-01")])
def test_rechaza_periodos_invalidos(client, auth_headers, endpoint, inicio, fin):
    r = client.get(f"/api/v1/reportes/{endpoint}?fecha_inicio={inicio}&fecha_fin={fin}", headers=auth_headers)
    assert r.status_code == 400


def test_egresos_endpoint_permisos_y_periodo_vacio(client, auth_headers, admin_user, db):
    ruta = "/api/v1/reportes/egresos?fecha_inicio=2026-09-01&fecha_fin=2026-09-30"
    r = client.get(ruta, headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["resumen"]["total"] == 0
    assert r.json()["detalle"] == []
    admin_user.permisos_modulos = {"egresos": "oculto"}
    db.commit()
    assert client.get(ruta, headers=auth_headers).status_code == 403
    admin_user.permisos_modulos = {"egresos": "ver", "rep": "oculto"}
    db.commit()
    assert client.get(ruta, headers=auth_headers).status_code == 403
    assert client.get(ruta).status_code == 401


def test_ventas_periodo_vacio_no_divide_por_cero(db):
    hoy = date.today()
    r = reporte_ventas_periodo(db, hoy - timedelta(days=1), hoy)
    assert r["resumen"]["total"] == 0
    assert r["resumen"]["ticket_promedio"] == 0
    assert r["por_dia"] == {}


def test_flujo_proyecta_tres_meses_calendario_cerrados(db, admin_user, monkeypatch):
    from app.services import reportes_service as reportes

    monkeypatch.setattr(settings, "APP_TIMEZONE", "America/Mexico_City")
    monkeypatch.setattr(reportes, "_hoy_operacion", lambda: date(2028, 3, 10))
    for mes, dia, anio, total in [(12, 31, 2027, "60"), (1, 30, 2028, "90"), (2, 29, 2028, "150"), (3, 1, 2028, "999")]:
        _venta(db, admin_user.id, f"M-{mes}", datetime(anio, mes, dia, 12, tzinfo=timezone.utc), total)
    db.commit()
    flujo = reportes.flujo_efectivo_proyectado(db)
    assert flujo["ingresos_ultimos_3_meses"] == [150, 90, 60]
    assert flujo["ingreso_promedio_mensual"] == 100


def test_proyecciones_comparten_presupuesto_mensual_sin_generar_nomina(db):
    from app.models.empleado import Empleado, RegistroNomina
    from app.services import reportes_service as reportes

    for i, activo in enumerate((True, False)):
        db.add(Empleado(nombre="Prueba", apellido_paterno="Local", puesto="Caja", activo=activo,
                        numero_empleado=str(i), curp=f"CURP{i}", rfc=f"RFC{i}", nss=f"NSS{i}",
                        fecha_nacimiento=date(1990, 1, 1), fecha_ingreso=date(2026, 1, 1), salario_diario=100))
    db.add_all(GastoFijo(concepto=p, periodicidad=p, monto=100) for p in ("semanal", "quincenal", "mensual"))
    db.commit()
    equilibrio = reportes.punto_de_equilibrio(db, dias=15)
    flujo = reportes.flujo_efectivo_proyectado(db)
    assert equilibrio["nomina_mensual"] == flujo["nomina_mensual"] == 3000
    assert equilibrio["costos_fijos_mensuales"] == flujo["total_egresos_mensuales"] == 3733
    assert equilibrio["costos_fijos_periodo"] == 1866.5
    assert flujo["gastos_fijos_mensuales"] == reportes.resumen_gastos_fijos(db)["total_mensual"]
    assert db.query(RegistroNomina).count() == 0


def test_cumpleanios_solo_en_fechas_reales_de_los_proximos_30_dias(db, monkeypatch):
    from app.models.empleado import Empleado
    from app.services import reportes_service as reportes

    for i, fecha in enumerate((date(2000, 2, 29), date(2000, 1, 1))):
        db.add(Empleado(nombre="Prueba", apellido_paterno="Local", puesto="Caja", activo=True,
                        numero_empleado=str(i), curp=f"CURP{i}", rfc=f"RFC{i}", nss=f"NSS{i}",
                        fecha_nacimiento=fecha, fecha_ingreso=date(2025, 1, 1), salario_diario=100))
    db.commit()
    for hoy, fechas in ((date(2026, 2, 1), []), (date(2027, 12, 31), ["01/01"]), (date(2028, 2, 1), ["29/02"])):
        monkeypatch.setattr(reportes, "_hoy_operacion", lambda fecha=hoy: fecha)
        proximos = reportes.dashboard_empleados(db)["cumpleanios"]
        assert [e["fecha"] for e in proximos] == fechas
        assert all(e["edad"] == 28 for e in proximos)
