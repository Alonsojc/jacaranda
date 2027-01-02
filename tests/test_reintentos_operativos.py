"""Un reintento confirma la captura original y no una operación distinta."""

from unittest.mock import patch

import pytest

from app.core.time_utils import operation_today
from app.models.cafeteria import CafeteriaCliente, CafeteriaVenta, PagoCafeteriaVenta
from app.models.inventario import MovimientoInventario, Producto
from app.models.pedido import EstadoPedido, Pedido
from app.models.venta import Venta
from app.schemas.pedido import PedidoCreate
from app.schemas.venta import VentaCreate
from app.services import pedido_service, venta_service
from app.services.reintentos_service import ReintentoDistinto


def _productos(db):
    db.add_all(Producto(codigo=f"P-{i}", nombre=f"Pan {i}", precio_unitario=15,
                        stock_actual=20, stock_minimo=0) for i in (1, 2))
    db.commit()


def _anterior(db, modelo):
    # Simular una operación guardada antes de la actualización.
    db.query(modelo).one().request_fingerprint = None
    db.commit()


def _conflicto(resp):
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["codigo"] == "reintento_distinto"
    assert "request_fingerprint" not in resp.text


@pytest.mark.parametrize("anterior", [True, False])
def test_caja_mismo_importe_otro_producto_no_confirma_la_venta_anterior(client, auth_headers, db, anterior):
    _productos(db)
    datos = {"idempotency_key": "ticket-0001", "monto_recibido": 20, "total_esperado": 15,
             "detalles": [{"producto_id": 1, "cantidad": 1}]}
    ruta = "/api/v1/punto-de-venta/ventas"
    alta = client.post(ruta, json=datos, headers=auth_headers)
    assert alta.status_code == 201, alta.text
    assert "request_fingerprint" not in alta.text
    if anterior:
        _anterior(db, Venta)
    for cambios in (
        {"detalles": [{"producto_id": 2, "cantidad": 1}]}, {"monto_recibido": 30},
        {"detalles": [{"producto_id": 1, "cantidad": 1, "descuento": 1}]},
        {"metodo_pago": "03"}, {"referencia_pago": "otra"}, {"cliente_id": 123},
    ):
        _conflicto(client.post(ruta, json=dict(datos, **cambios), headers=auth_headers))
    ok = client.post(ruta, json=dict(datos, monto_recibido="20.00"), headers=auth_headers)
    assert ok.status_code == 201 and ok.json()["id"] == alta.json()["id"]
    assert db.query(Venta).count() == db.query(MovimientoInventario).count() == 1
    assert [db.get(Producto, pid).stock_actual for pid in (1, 2)] == [19, 20]


@pytest.mark.parametrize("anterior", [True, False])
def test_pagos_divididos_comprueban_partidas_y_cambio(db, admin_user, anterior):
    _productos(db)
    datos = {"idempotency_key": "dividido", "monto_recibido": 20.000000000000004,
             "pagos": [{"metodo_pago": "03", "monto": 7}, {"metodo_pago": "01", "monto": 13}],
             "detalles": [{"producto_id": 1, "cantidad": 1}]}
    venta = venta_service.procesar_venta(db, VentaCreate(**datos), admin_user.id)
    assert venta.cambio == 5
    if anterior:
        _anterior(db, Venta)
    datos["monto_recibido"] = "20.00"
    assert venta_service.procesar_venta(db, VentaCreate(**datos), admin_user.id).id == venta.id
    with pytest.raises(ReintentoDistinto):
        venta_service.procesar_venta(db, VentaCreate(**datos), admin_user.id + 1)
    datos["pagos"] = [{"metodo_pago": "03", "monto": 8}, {"metodo_pago": "01", "monto": 12}]
    with pytest.raises(ReintentoDistinto):
        venta_service.procesar_venta(db, VentaCreate(**datos), admin_user.id)
    assert db.query(Venta).count() == 1


@pytest.mark.parametrize("anterior", [True, False])
@pytest.mark.parametrize("anticipo", [0, 5])
def test_cafeteria_misma_clave_y_otro_anticipo_no_confirman_la_entrega(client, auth_headers, db, anterior, anticipo):
    _productos(db)
    db.add(CafeteriaCliente(nombre="Cafetería de prueba"))
    db.commit()
    datos = {"idempotency_key": "entrega-0001", "cafeteria_id": 1,
             "cafeteria_nombre": "Cafetería de prueba", "pago_inicial": anticipo, "total_esperado": 15,
             "detalles": [{"producto_id": 1, "cantidad": 1, "precio_esperado": 15}]}
    ruta = "/api/v1/cafeteria/ventas"
    alta = client.post(ruta, json=datos, headers=auth_headers)
    assert alta.status_code == 201, alta.text
    assert "request_fingerprint" not in alta.text
    if anterior:
        _anterior(db, CafeteriaVenta)
    abono = client.post(f"{ruta}/{alta.json()['id']}/pagos", json={"monto": 10}, headers=auth_headers)
    assert abono.status_code == 200, abono.text
    _conflicto(client.post(ruta, json=dict(datos, pago_inicial=10), headers=auth_headers))
    distinto = dict(datos, detalles=[{"producto_id": 1, "cantidad": 1, "precio_esperado": 25}])
    _conflicto(client.post(ruta, json=distinto, headers=auth_headers))
    ok = client.post(ruta, json=dict(datos, pago_inicial=f"{anticipo}.00"), headers=auth_headers)
    assert ok.status_code == 201 and ok.json()["id"] == alta.json()["id"]
    assert db.query(CafeteriaVenta).one().monto_pagado == anticipo + 10
    assert db.query(PagoCafeteriaVenta).count() == (2 if anticipo else 1)
    assert db.query(MovimientoInventario).count() == 1


@pytest.mark.parametrize("anterior", [True, False])
def test_pedido_no_confirma_otro_cliente_con_la_misma_clave(client, auth_headers, db, anterior):
    datos = {"idempotency_key": "pedido-0001", "cliente_nombre": "Cliente Uno",
             "fecha_entrega": operation_today().isoformat(),
             "detalles": [{"descripcion": "Pan", "precio_unitario": 15}]}
    ruta = "/api/v1/pedidos/"
    with patch("app.api.routes.pedidos.notificar_pedido_nuevo") as aviso:
        alta = client.post(ruta, json=datos, headers=auth_headers)
        assert alta.status_code == 200, alta.text
        assert "request_fingerprint" not in alta.text
        if anterior:
            _anterior(db, Pedido)
        else:
            with pytest.raises(ReintentoDistinto):
                pedido_service.crear_pedido(db, PedidoCreate(**datos), usuario_id=12345)
        _conflicto(client.post(ruta, json=dict(datos, cliente_nombre="Cliente Dos"), headers=auth_headers))
        ok = client.post(ruta, json=datos, headers=auth_headers)
        assert ok.status_code == 200 and ok.json()["id"] == alta.json()["id"]
        db.query(Pedido).one().estado = EstadoPedido.CANCELADO
        db.commit()
        _conflicto(client.post(ruta, json=datos, headers=auth_headers))
        aviso.assert_awaited_once()
    assert db.query(Pedido).one().cliente_nombre == "Cliente Uno"


@pytest.mark.parametrize(("cambios", "estado"), [
    ({"metodo_pago": "03", "monto_recibido": "9999999999999"}, 400),
    ({"metodo_pago": "03", "monto_recibido": "10.001"}, 400),
    ({"idempotency_key": "  "}, 422),
    ({"pagos": [{"metodo_pago": "01", "monto": 20, "referencia": "X" * 101}]}, 422),
])
def test_pago_invalido_no_deja_ningun_movimiento(client, auth_headers, db, cambios, estado):
    _productos(db)
    datos = {"detalles": [{"producto_id": 1, "cantidad": 1}], "monto_recibido": 20, **cambios}
    resp = client.post("/api/v1/punto-de-venta/ventas", json=datos, headers=auth_headers)
    assert resp.status_code == estado, resp.text
    assert db.query(Venta).count() == db.query(MovimientoInventario).count() == 0
