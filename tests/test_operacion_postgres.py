"""Dos sesiones reales, exclusivamente en el PostgreSQL local desechable de pruebas."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import settings
from app.core.database import Base
from app.core.time_utils import operation_today
from app.models.auditoria import LogAuditoria
from app.models.cafeteria import CafeteriaCliente
from app.models.inventario import Ingrediente, MovimientoInventario, Producto, UnidadMedida
from app.models.pedido import Pedido
from app.models.usuario import Usuario
from app.models.venta import Venta
from app.schemas.cafeteria import CafeteriaVentaCreate, PagoCafeteriaCreate
from app.schemas.pedido import PedidoCreate
from app.schemas.venta import VentaCreate
from app.services import cafeteria_service, pedido_service, venta_service


@pytest.fixture
def sesiones(monkeypatch):
    raw = os.getenv("ASISTENCIA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Requiere la base desechable de PostgreSQL de CI")
    url = make_url(raw)
    assert url.drivername.startswith("postgresql")
    assert url.host in {"127.0.0.1", "localhost"} and not url.query
    assert url.database == "jacaranda_asistencia_test"
    monkeypatch.setattr(settings, "DATABASE_URL", raw)
    esquema = "operacion_" + uuid4().hex
    engine = create_engine(url, connect_args={
        "options": f"-csearch_path={esquema} -clock_timeout=5000 -cstatement_timeout=10000",
    })
    try:
        with engine.begin() as conn:
            conn.execute(CreateSchema(esquema))
            Base.metadata.create_all(conn)
        sesion = sessionmaker(bind=engine, autoflush=False)
        with sesion.begin() as db:
            db.add(Usuario(id=1, nombre="Prueba", email="prueba@example.test", hashed_password="prueba"))
            db.add(CafeteriaCliente(id=1, nombre="Café"))
            db.add(Ingrediente(id=1, nombre="Empaque", es_empaque=True, stock_actual=100,
                               unidad_medida=UnidadMedida.CAJA))
            db.flush()
            db.add_all(Producto(id=i, codigo=f"P{i}", nombre=f"Pan {i}", precio_unitario=10,
                                stock_actual=100, caja_ingrediente_id=1) for i in (1, 2))
        yield sesion
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(esquema, cascade=True, if_exists=True))
        engine.dispose()


def simultaneas(fn):
    barrera = Barrier(2, timeout=10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tareas = [pool.submit(fn, barrera, n) for n in range(2)]
        return [t.result(timeout=20) for t in tareas]


def test_reintentar_venta_en_dos_cajas_solo_descuenta_una_vez(sesiones):
    def cobrar(barrera, _):
        with sesiones() as db:
            barrera.wait()
            return venta_service.procesar_venta(db, VentaCreate(
                idempotency_key="mismo-ticket", monto_recibido=30,
                detalles=[{"producto_id": 2, "cantidad": 1}, {"producto_id": 1, "cantidad": 2}],
            ), 1).id

    assert len(set(simultaneas(cobrar))) == 1
    with sesiones() as db:
        assert db.query(Venta).count() == 1
        assert db.query(MovimientoInventario).count() == 4
        assert [db.get(Producto, pid).stock_actual for pid in [1, 2]] == [98, 99]
        assert db.get(Ingrediente, 1).stock_actual == 97


def venta_cafe(sesiones):
    with sesiones() as db:
        return cafeteria_service.crear_venta(db, CafeteriaVentaCreate(
            cafeteria_id=1, cafeteria_nombre="Café", detalles=[{"producto_id": 1, "cantidad": 3}],
        ), 1).id


def test_cancelacion_simultanea_devuelve_una_sola_vez(sesiones):
    venta_id = venta_cafe(sesiones)

    def cancelar(barrera, _):
        with sesiones() as db:
            anterior = cafeteria_service.obtener_venta(db, venta_id)
            barrera.wait()
            return cafeteria_service.cancelar_venta(db, anterior.id, 1, "Cambio de pedido").id

    assert simultaneas(cancelar) == [venta_id, venta_id]
    with sesiones() as db:
        assert db.query(LogAuditoria).filter_by(accion="cancelar", entidad="cafeteria_venta").count() == 1
        assert db.query(MovimientoInventario).count() == 4
        assert db.get(Producto, 1).stock_actual == db.get(Ingrediente, 1).stock_actual == 100


def test_abonos_simultaneos_no_pueden_superar_el_saldo(sesiones):
    venta_id = venta_cafe(sesiones)

    def abonar(barrera, _):
        with sesiones() as db:
            anterior = cafeteria_service.obtener_venta(db, venta_id)
            barrera.wait()
            try:
                cafeteria_service.registrar_pago(db, anterior.id, PagoCafeteriaCreate(monto=20), 1)
                return True
            except ValueError as exc:
                assert "saldo pendiente" in str(exc)
                return False

    assert sorted(simultaneas(abonar)) == [False, True]
    with sesiones() as db:
        venta = cafeteria_service.obtener_venta(db, venta_id)
        assert venta.monto_pagado == sum(p.monto for p in venta.pagos) == 20
        assert venta.saldo_pendiente == 10


@pytest.mark.parametrize("misma_clave", [True, False])
def test_pedidos_concurrentes_respetan_ultimo_cupo_y_avisan_una_vez(sesiones, monkeypatch, misma_clave):
    monkeypatch.setattr(settings, "PEDIDOS_CAPACIDAD_DIARIA", 1)

    def pedir(barrera, n):
        with sesiones() as db:
            solicitud = PedidoCreate(
                idempotency_key="mismo" if misma_clave else f"pedido-{n}",
                cliente_nombre="Prueba", fecha_entrega=operation_today(),
                detalles=[{"producto_id": 1, "descripcion": "Pan", "precio_unitario": 10}],
            )
            barrera.wait()
            try:
                pedido, creado = pedido_service.crear_pedido(db, solicitud)
                return pedido.id, creado
            except ValueError as exc:
                assert "Capacidad diaria llena" in str(exc)
                return None, False

    resultados = simultaneas(pedir)
    assert sum(creado for _, creado in resultados) == 1
    assert sum(pid is not None for pid, _ in resultados) == (2 if misma_clave else 1)
    with sesiones() as db:
        unico = db.query(Pedido).one()
        assert {pid for pid, _ in resultados if pid is not None} == {unico.id}


def test_alertas_comparan_instantes_sin_perder_el_huso_de_postgres(sesiones):
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import text

    from app.services.alertas_service import alertas_consolidadas

    ahora = datetime.now(timezone.utc)
    with sesiones.begin() as db:
        db.execute(text("SET LOCAL TIME ZONE 'America/Mexico_City'"))
        for minutos in (5, 125):
            db.add(Pedido(folio=f"P-{minutos}", cliente_nombre=str(minutos), fecha_entrega=operation_today(),
                          creado_en=ahora - timedelta(minutes=minutos)))
        db.flush()
        pendientes = alertas_consolidadas(db)["pedidos_pendientes"]
        assert {p["cliente"]: p["severidad"] for p in pendientes} == {"5": "media", "125": "alta"}
