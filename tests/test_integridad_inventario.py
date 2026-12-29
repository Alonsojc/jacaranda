"""El conteo y las mermas no deben perder movimientos ni corregir otro lote."""

from decimal import Decimal

import pytest
from sqlalchemy import event

from app.core.time_utils import operation_today
from app.models.conteo_inventario import ConteoInventario
from app.models.inventario import Ingrediente, LoteIngrediente, MovimientoInventario, Producto, UnidadMedida
from app.models.merma import RegistroMerma
from app.models.auditoria import LogAuditoria

CONTEO = "/api/v1/inventario/conteo-nocturno"


@pytest.fixture
def productos(db):
    db.add_all([Producto(id=i, codigo=f"P{i}", nombre=f"Pan {i}", precio_unitario=10, stock_actual=10,
                         activo=i != 3) for i in range(1, 4)])
    db.commit()


@pytest.mark.parametrize("segunda,estado", [
    ({"producto_id": 2}, 422),
    ({"producto_id": 2, "cantidad_contada": -1}, 422),
    ({"producto_id": 2, "cantidad_contada": 1.4}, 422),
    ({"producto_id": 2, "cantidad_contada": False}, 422),
    ({"producto_id": 1, "cantidad_contada": 2}, 400),
    ({"producto_id": 3, "cantidad_contada": 2}, 400),
    ({"producto_id": 40, "cantidad_contada": 2}, 400),
    ({"producto_id": 2, "cantidad_contada": 2, "cantidad_esperada": 11}, 409),
])
def test_conteo_invalido_o_desactualizado_no_guarda_ninguna_fila(
    client, auth_headers, db, productos, segunda, estado,
):
    respuesta = client.post(CONTEO, headers=auth_headers, json=[
        {"producto_id": 1, "cantidad_contada": 5, "cantidad_esperada": 10}, segunda,
    ])
    assert respuesta.status_code == estado, respuesta.text
    if estado == 409:
        assert "Pan 2" in respuesta.json()["detail"]
    db.expire_all()
    assert db.get(Producto, 1).stock_actual == db.get(Producto, 2).stock_actual == 10
    assert db.query(ConteoInventario).count() == db.query(MovimientoInventario).count() == 0


def test_conteo_en_lote_registra_cero_explicito_y_diferencias_con_bitacora(client, auth_headers, db):
    db.add_all([Producto(id=i, codigo=f"P{i}", nombre=f"Pan {i}", precio_unitario=10, stock_actual=10)
                for i in range(1, 31)])
    db.commit()
    datos = [{"producto_id": i, "cantidad_contada": i - 1, "cantidad_esperada": 10} for i in range(30, 0, -1)]
    consultas = []

    def anotar(conn, cursor, stmt, *args):
        if stmt.lstrip().startswith("SELECT"):
            consultas.append(stmt)

    event.listen(db.get_bind(), "before_cursor_execute", anotar)
    try:
        respuesta = client.post(CONTEO, headers=auth_headers, json=datos)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", anotar)

    assert respuesta.status_code == 200, respuesta.text
    assert len(consultas) <= 4
    assert [r["diferencia"] for r in respuesta.json()["resultados"]] == list(range(19, -11, -1))
    assert db.query(ConteoInventario).count() == 30
    assert db.query(MovimientoInventario).count() == 29
    assert db.query(LogAuditoria).filter_by(entidad="movimiento_inventario").count() == 29
    assert [p.stock_actual for p in db.query(Producto).order_by(Producto.id)] == list(range(30))
    assert client.post(CONTEO, headers=auth_headers, json=datos).status_code == 409
    assert db.query(ConteoInventario).count() == 30


@pytest.mark.parametrize("caso", ["excede", "otro", "ausente", "producto", "correcto"])
def test_merma_afecta_solo_al_lote_que_corresponde(db, client, auth_headers, caso):
    harina, azucar = (Ingrediente(nombre=n, unidad_medida=UnidadMedida.KILOGRAMO, stock_actual=10)
                      for n in ("Harina", "Azúcar"))
    lote = LoteIngrediente(ingrediente=harina, numero_lote="L-1", fecha_recepcion=operation_today(),
                           cantidad=4, cantidad_disponible=2, costo_unitario=1)
    pan = Producto(nombre="Pan", codigo="M1", stock_actual=10, precio_unitario=10)
    db.add_all([harina, azucar, lote, pan])
    db.commit()
    datos = {"tipo": "caducidad", "cantidad": 3 if caso == "excede" else 1.25,
             "lote_id": 999 if caso == "ausente" else lote.id}
    if caso == "producto":
        datos["producto_id"] = pan.id
    else:
        datos["ingrediente_id"] = azucar.id if caso == "otro" else harina.id
    resp = client.post("/api/v1/merma/", json=datos, headers=auth_headers)
    valido = caso == "correcto"
    assert resp.status_code == (201 if valido else 400), resp.text
    db.expire_all()
    assert harina.stock_actual == (Decimal("8.75") if valido else 10)
    assert lote.cantidad_disponible == (Decimal("0.75") if valido else 2)
    assert pan.stock_actual == azucar.stock_actual == 10
    assert db.query(RegistroMerma).count() == db.query(MovimientoInventario).count() == int(valido)
