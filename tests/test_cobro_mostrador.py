"""Los importes, existencias y movimientos deben coincidir con el ticket."""

import json
from decimal import Decimal

import pytest
from sqlalchemy import event

from app.models.auditoria import LogAuditoria
from app.models.inventario import Ingrediente, MovimientoInventario, Producto, UnidadMedida
from app.models.venta import Venta
from app.schemas.venta import VentaCreate, VentaResponse
from app.services import venta_service


def catalogo(db, cantidad):
    caja = Ingrediente(nombre="Caja común", unidad_medida=UnidadMedida.CAJA,
                       es_empaque=True, stock_actual=200)
    db.add(caja)
    db.flush()
    productos = [
        Producto(codigo=f"PAN-{i}", nombre=f"Pan {i}", precio_unitario=Decimal("22.50"),
                 precio_cdmx=30, stock_actual=10, caja_ingrediente_id=caja.id,
                 caja_cantidad=Decimal("0.5"))
        for i in range(cantidad)
    ]
    db.add_all(productos)
    db.commit()
    return caja.id, [p.id for p in productos]


@pytest.mark.parametrize("descuento,estado", [("35", 400), ("22.51", 400), ("0.001", 422)])
def test_el_descuento_no_pasa_a_otro_producto(db, client, auth_headers, descuento, estado):
    caja_id, ids = catalogo(db, 2)
    respuesta = client.post("/api/v1/punto-de-venta/ventas", headers=auth_headers, json={
        "detalles": [
            {"producto_id": ids[0], "cantidad": 1, "descuento": descuento},
            {"producto_id": ids[1], "cantidad": 2},
        ],
        "monto_recibido": 100,
    })
    assert respuesta.status_code == estado
    if estado == 400:
        assert "descuento" in respuesta.json()["detail"].lower()
    db.expire_all()
    assert db.query(Venta).count() == db.query(MovimientoInventario).count() == 0
    assert db.get(Ingrediente, caja_id).stock_actual == 200
    assert [db.get(Producto, pid).stock_actual for pid in ids] == [10, 10]


@pytest.mark.parametrize("cantidad", [1, 15])
def test_cobro_en_lote_conserva_partidas_empaques_y_bitacora(db, admin_user, cantidad):
    caja_id, ids = catalogo(db, cantidad)
    usuario_id = admin_user.id
    partidas = [{"producto_id": pid, "cantidad": 1, "descuento": "0.25"} for pid in reversed(ids)]
    partidas.append({"producto_id": ids[0], "cantidad": 2, "descuento": "45.00"})
    data = VentaCreate(detalles=partidas, monto_recibido=1000, idempotency_key="ticket-prueba")
    db.expunge_all()
    consultas = []

    def registrar(conn, cursor, sql, params, context, many):
        if sql.lstrip().upper().startswith("SELECT"):
            consultas.append(sql)

    event.listen(db.get_bind(), "before_cursor_execute", registrar)
    try:
        respuesta = VentaResponse.model_validate(venta_service.procesar_venta(db, data, usuario_id))
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", registrar)

    assert respuesta.total == Decimal("22.25") * cantidad
    assert respuesta.cambio == 1000 - respuesta.total
    assert len(respuesta.detalles) == cantidad + 1
    assert all(d.producto_nombre for d in respuesta.detalles)
    assert sorted(d.subtotal for d in respuesta.detalles) == [0] + [Decimal("22.25")] * cantidad
    repetida = venta_service.procesar_venta(db, data, usuario_id)
    assert repetida.id == respuesta.id
    assert db.query(Venta).count() == 1
    assert db.get(Ingrediente, caja_id).stock_actual == 200 - Decimal("0.5") * (cantidad + 2)
    assert [db.get(Producto, pid).stock_actual for pid in ids] == [7] + [9] * (cantidad - 1)

    movimientos = db.query(MovimientoInventario).all()
    eventos = db.query(LogAuditoria).filter_by(entidad="movimiento_inventario").all()
    assert len(movimientos) == len(eventos) == 2 * (cantidad + 1)
    por_id = {e.entidad_id: e for e in eventos}
    for mov in movimientos:
        entrada = por_id[mov.id]
        assert entrada.usuario_nombre == "Admin Test"
        datos = json.loads(entrada.datos_nuevos)
        assert datos["producto_id"] == mov.producto_id
        assert datos["ingrediente_id"] == mov.ingrediente_id
        assert Decimal(datos["cantidad"]) == mov.cantidad
        assert datos["referencia"] == mov.referencia == f"Venta {respuesta.folio}"
        assert datos["notas"] == mov.notas
    assert len(consultas) <= 7
    assert all(".imagen " not in sql and ".imagen," not in sql for sql in consultas)
    venta_service.cancelar_venta(db, respuesta.id, usuario_id, motivo="Prueba controlada")
    assert db.get(Ingrediente, caja_id).stock_actual == 200
    assert all(db.get(Producto, pid).stock_actual == 10 for pid in ids)
    assert db.query(MovimientoInventario).count() == 4 * (cantidad + 1)


def test_se_valida_el_descuento_con_el_precio_del_canal(db, admin_user):
    _, ids = catalogo(db, 1)
    data = VentaCreate(canal="cdmx", monto_recibido=10, detalles=[
        {"producto_id": ids[0], "cantidad": 1, "descuento": "25.50"},
    ])
    venta = venta_service.procesar_venta(db, data, admin_user.id)
    assert (venta.total, venta.cambio) == (Decimal("4.50"), Decimal("5.50"))


def test_si_falla_un_empaque_no_queda_una_venta_parcial(db, admin_user):
    caja_id, ids = catalogo(db, 2)
    db.get(Ingrediente, caja_id).activo = False
    db.commit()
    data = VentaCreate(monto_recibido=100, detalles=[{"producto_id": pid, "cantidad": 1} for pid in ids])
    with pytest.raises(ValueError, match="empaque"):
        venta_service.procesar_venta(db, data, admin_user.id)
    db.rollback()
    assert db.query(Venta).count() == db.query(MovimientoInventario).count() == 0
    assert db.get(Ingrediente, caja_id).stock_actual == 200
    assert [db.get(Producto, pid).stock_actual for pid in ids] == [10, 10]


def test_error_de_auditoria_revierte_productos_empaques_y_ticket(db, admin_user, monkeypatch):
    caja_id, ids = catalogo(db, 2)
    data = VentaCreate(monto_recibido=100, detalles=[{"producto_id": pid, "cantidad": 1} for pid in ids])

    def falla(*args, **kwargs):
        raise RuntimeError("Bitácora no disponible")

    monkeypatch.setattr("app.services.auditoria_service.registrar_evento", falla)
    with pytest.raises(RuntimeError, match="Bitácora"):
        venta_service.procesar_venta(db, data, admin_user.id)
    db.rollback()
    assert db.query(Venta).count() == db.query(MovimientoInventario).count() == 0
    assert db.get(Ingrediente, caja_id).stock_actual == 200
    assert [db.get(Producto, pid).stock_actual for pid in ids] == [10, 10]


@pytest.mark.parametrize("cafeteria", [False, True])
@pytest.mark.parametrize("usaba_empaque,existencia", [
    (False, 200), (True, 200), (True, Decimal("1.5")),
])
def test_devolucion_conserva_el_empaque_del_dia_de_la_venta(db, admin_user, cafeteria, usaba_empaque, existencia):
    from app.api.routes.inventario import desactivar_ingrediente
    from app.models.cafeteria import CafeteriaCliente
    from app.schemas.cafeteria import CafeteriaVentaCreate
    from app.services import cafeteria_service

    caja_id, ids = catalogo(db, 1)
    original = db.get(Ingrediente, caja_id)
    original.stock_actual = existencia
    producto = db.get(Producto, ids[0])
    if not usaba_empaque:
        producto.caja_ingrediente_id = None
    nueva = Ingrediente(nombre="Caja nueva", unidad_medida=UnidadMedida.CAJA, es_empaque=True, stock_actual=80)
    cliente = CafeteriaCliente(nombre="Café de prueba")
    db.add_all([cliente, nueva])
    db.commit()

    detalles = [{"producto_id": producto.id, "cantidad": 3}]
    if cafeteria:
        servicio = cafeteria_service
        venta = servicio.crear_venta(db, CafeteriaVentaCreate(
            cafeteria_id=cliente.id, cafeteria_nombre=cliente.nombre, detalles=detalles,
        ), admin_user.id)
    else:
        servicio = venta_service
        venta = servicio.procesar_venta(db, VentaCreate(monto_recibido=100, detalles=detalles), admin_user.id)
    assert original.stock_actual == existencia - (Decimal("1.5") if usaba_empaque else 0)
    producto.caja_ingrediente_id = nueva.id
    producto.caja_cantidad = 2
    db.commit()
    agotada = original.stock_actual == 0
    if agotada:
        desactivar_ingrediente(caja_id, db, admin_user)
        assert not original.activo

    servicio.cancelar_venta(db, venta.id, admin_user.id, "Cambio del cliente")
    assert producto.stock_actual == 10
    assert original.stock_actual == existencia
    assert original.activo == (not agotada)
    assert nueva.stock_actual == 80
    assert db.query(MovimientoInventario).count() == (4 if usaba_empaque else 2)
    if agotada:
        movimiento = db.query(MovimientoInventario).filter_by(ingrediente_id=caja_id).order_by(
            MovimientoInventario.id.desc(),
        ).first()
        assert movimiento.tipo.value == "entrada_devolucion"
        assert movimiento.cantidad == existencia
        assert db.query(LogAuditoria).filter_by(
            entidad="movimiento_inventario", entidad_id=movimiento.id,
        ).count() == 1


@pytest.mark.parametrize("historico", [False, True])
def test_no_devolver_a_empaque_inactivo_sin_registro_o_a_uno_inexistente(db, admin_user, historico):
    caja_id, ids = catalogo(db, 1)
    venta = venta_service.procesar_venta(db, VentaCreate(
        monto_recibido=100, detalles=[{"producto_id": ids[0], "cantidad": 2}],
    ), admin_user.id)
    if historico:
        venta.detalles[0].empaque_ingrediente_id = caja_id + 1
    else:
        venta.detalles[0].empaque_consumido = None
        venta.detalles[0].empaque_ingrediente_id = None
        db.get(Ingrediente, caja_id).activo = False
    db.commit()
    with pytest.raises(ValueError, match="no encontrado o inactivo"):
        venta_service.cancelar_venta(db, venta.id, admin_user.id, "Cambio de pedido")
    db.rollback()
    assert db.get(Producto, ids[0]).stock_actual == 8
    assert db.get(Ingrediente, caja_id).stock_actual == 199
    assert db.query(MovimientoInventario).count() == 2


@pytest.mark.parametrize("cantidad", ["Infinity", "NaN", "1000000", "1e16", "-1", "1.25"])
def test_cantidad_fuera_de_los_limites_del_detalle_se_rechaza_antes_de_cobrar(cantidad):
    from pydantic import ValidationError

    from app.schemas.cafeteria import DetalleCafeteriaCreate
    from app.schemas.venta import DetalleVentaCreate

    for modelo in (DetalleVentaCreate, DetalleCafeteriaCreate):
        with pytest.raises(ValidationError):
            modelo(producto_id=1, cantidad=cantidad)
