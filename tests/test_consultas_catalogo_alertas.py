"""El catálogo y las alertas se leen por conjunto, incluso con relaciones opcionales."""

from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import event

from app.core.time_utils import operation_today
from app.models.inventario import FamiliaProducto, Ingrediente, LoteIngrediente, Producto, UnidadMedida
from app.models.receta import Receta, RecetaIngrediente
from app.schemas.inventario import ProductoResponse
from app.services.alertas_service import alertas_consolidadas
from app.services.inventario_service import listar_productos


@contextmanager
def consultas_select(db):
    consultas = []

    def registrar(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            consultas.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", registrar)
    try:
        yield consultas
    finally:
        event.remove(engine, "before_cursor_execute", registrar)


def test_catalogo_serializa_familias_en_una_consulta(db):
    for codigo, familia in [("A", "Brownies"), ("B", "Galletas"), ("C", None)]:
        db.add(Producto(
            codigo=codigo, nombre=codigo, precio_unitario=10,
            familia=FamiliaProducto(nombre=familia) if familia else None,
        ))
    db.commit()
    db.expunge_all()

    with consultas_select(db) as consultas:
        productos = [ProductoResponse.model_validate(p) for p in listar_productos(db)]

    assert [p.familia_nombre for p in productos] == ["Brownies", "Galletas", None]
    assert len(consultas) == 1


def test_alertas_no_consultan_ingredientes_por_receta_ni_por_lote(db):
    hoy = operation_today()
    harina = Ingrediente(nombre="Harina", unidad_medida=UnidadMedida.KILOGRAMO)
    for codigo in ("completa", "vacia", "inactiva"):
        producto = Producto(codigo=codigo, nombre=codigo, precio_unitario=10)
        receta = Receta(producto=producto, nombre=codigo, rendimiento=1, activo=codigo != "inactiva")
        if codigo == "completa":
            receta.ingredientes.append(RecetaIngrediente(ingrediente=harina, cantidad=1))
        db.add(receta)
    for dia in (-1, 1, 4):
        db.add(LoteIngrediente(
            ingrediente=harina, numero_lote=f"L{dia}", fecha_recepcion=hoy - timedelta(days=2),
            fecha_caducidad=hoy + timedelta(days=dia), cantidad=1, cantidad_disponible=1,
            costo_unitario=10,
        ))
    db.commit()
    db.expunge_all()

    with consultas_select(db) as consultas:
        alertas = alertas_consolidadas(db)

    assert [r["nombre"] for r in alertas["recetas_sin_ingredientes"]] == ["vacia"]
    assert [(a["lote"], a["ingrediente"]) for a in alertas["caducidades"]] == [
        ("L-1", "Harina"), ("L1", "Harina"),
    ]
    assert len(consultas) <= 10

    from app.services.reportes_service import alertas_caducidad

    db.expunge_all()
    with consultas_select(db) as consultas:
        caducidad = alertas_caducidad(db)
    assert [(f["ingrediente"], f["dias_restantes"]) for f in caducidad] == [
        ("Harina", -1), ("Harina", 1), ("Harina", 4),
    ]
    assert len(consultas) == 1


def test_cien_tickets_con_pagos_divididos_cuadran_sin_consultar_pago_por_pago(db):
    from app.models.venta import MetodoPago, PagoVenta, TerminalPago, Venta
    from app.services.kpi_service import distribucion_metodos_pago
    from app.services.reportes_service import reporte_ventas_periodo
    from app.services.venta_service import resumen_corte_caja

    hoy = operation_today()
    for i in range(100):
        venta = Venta(folio=f"T-{i}", usuario_id=1, subtotal=100, total=100)
        if i % 2:
            venta.pagos = [
                PagoVenta(metodo_pago=MetodoPago.EFECTIVO, monto=20),
                PagoVenta(metodo_pago=MetodoPago.TARJETA_DEBITO, monto=80, terminal=TerminalPago.BBVA),
            ]
        db.add(venta)
    db.commit()
    db.expunge_all()
    with consultas_select(db) as consultas:
        canales = distribucion_metodos_pago(db, dias=1)
    reporte = reporte_ventas_periodo(db, hoy, hoy)
    corte = resumen_corte_caja(db, hoy)
    assert reporte["resumen"]["numero_ventas"] == corte["numero_ventas"] == 100
    assert reporte["resumen"]["total"] == corte["total_ventas"] == 10000
    assert {p["metodo"]: p["total"] for p in canales} == {"efectivo": 6000, "bbva": 4000}
    for p in canales:
        canal = p["metodo"]
        assert p["total"] == corte[f"total_ventas_{canal}"] == reporte["por_metodo_pago"][canal]["total"]
        assert p["cantidad"] == reporte["por_metodo_pago"][canal]["cantidad"]
    assert len(consultas) <= 2


def test_tablero_cuenta_cancelaciones_de_todo_el_dia_local_sin_traer_tickets(db, monkeypatch):
    from datetime import date

    from app.core.time_utils import operation_day_bounds
    from app.models.venta import EstadoVenta, Venta
    from app.services.reportes_service import dashboard_resumen

    dia = date(2026, 12, 24)
    monkeypatch.setattr("app.services.reportes_service._hoy_operacion", lambda: dia)
    inicio, fin = operation_day_bounds(dia)

    def vender(folio, fecha, monto, estado=EstadoVenta.COMPLETADA):
        db.add(Venta(folio=folio, fecha=fecha, usuario_id=1, subtotal=monto, total=monto, estado=estado))

    vender("Anulada", inicio, 13, EstadoVenta.CANCELADA)
    vender("Ayer", inicio - timedelta(microseconds=1), 20, EstadoVenta.CANCELADA)
    vender("Manana", fin + timedelta(microseconds=1), 30, EstadoVenta.CANCELADA)
    vender("Semana", inicio - timedelta(days=6), 112)
    vender("Fuera", inicio - timedelta(days=7), 5000)
    for n in range(101):
        vender(f"Ticket-{n}", fin, 10)
    db.commit()
    with consultas_select(db) as consultas:
        datos = dashboard_resumen(db, incluir_canceladas=True)
    assert len(consultas) == 1
    assert datos["canceladas_hoy"] == 1
    assert datos["ventas_hoy"] == {"total": 1010, "numero_ventas": 101}
    assert datos["ticket_promedio_7_dias"] == 11
    assert "canceladas_hoy" not in dashboard_resumen(db)


def test_tablero_respeta_permisos_y_modulos_desactivados(client, auth_headers, db, admin_user, monkeypatch):
    from app.core.config import settings

    def tablero():
        respuesta = client.get("/api/v1/reportes/dashboard", headers=auth_headers)
        assert respuesta.status_code == 200
        return respuesta.json()

    assert tablero()["canceladas_hoy"] == 0
    for modulo in ("pos", "corte"):
        admin_user.permisos_modulos = {modulo: "oculto"}
        db.commit()
        assert "canceladas_hoy" not in tablero()
    admin_user.permisos_modulos = {"inv": "oculto", "listas": "oculto"}
    db.commit()
    monkeypatch.setattr(settings, "DISABLED_MODULES", "corte")
    assert "canceladas_hoy" not in tablero()
    for ruta in ("inventario/existencias", "clientes/selector?uso=pos", "clientes/selector?uso=ped"):
        assert client.get("/api/v1/" + ruta, headers=auth_headers).status_code == 403


def test_existencias_sin_tope_de_pagina_ni_fotos_y_sin_alertas_de_inactivos(db, client, auth_headers):
    for i in range(205):
        db.add(Producto(
            codigo=f"P-{i}", nombre=f"Pan {i:03}", precio_unitario=10,
            activo=i != 0, imagen="foto", stock_actual=1, stock_minimo=2,
        ))
    for i in range(107):
        db.add(Ingrediente(nombre=f"Insumo {i:03}", unidad_medida=UnidadMedida.KILOGRAMO,
                           stock_actual=0, stock_minimo=1, activo=i != 0))
    db.commit()
    with consultas_select(db) as consultas:
        datos = client.get("/api/v1/inventario/existencias", headers=auth_headers).json()
        alertas = alertas_consolidadas(db)

    assert len(datos["productos"]) == 204
    assert len(datos["ingredientes"]) == 106
    assert datos["productos"][-1]["nombre"] == "Pan 204"
    campos = {"id", "nombre", "stock_actual", "stock_minimo", "unidad_medida"}
    assert all(set(item) == campos for lista in datos.values() for item in lista)
    assert len(alertas["stock_bajo"]) == 310
    assert all("productos.imagen" not in sql for sql in consultas)
    assert len(consultas) <= 11  # usuario, dos de existencias y ocho de alertas


def test_selectores_de_clientes_paginan_nombres_repetidos_y_limitan_datos(db, client, auth_headers):
    from app.models.cliente import Cliente
    from app.models.cafeteria import CafeteriaCliente

    for i in range(503):
        db.add(Cliente(nombre="Igual", telefono=f"55{i}", puntos_acumulados=i, activo=i != 0,
                       notas="privado", rfc="XAXX010101000"))
    db.add_all([CafeteriaCliente(nombre="B"), CafeteriaCliente(nombre="A")])
    db.commit()

    def leer(ruta):
        respuesta = client.get("/api/v1/" + ruta, headers=auth_headers)
        assert respuesta.status_code == 200
        return respuesta.json()

    caja = leer("clientes/selector?uso=pos&limit=500") + leer("clientes/selector?uso=pos&limit=500&skip=500")
    assert [item["puntos_acumulados"] for item in caja] == list(range(1, 503))
    assert all(set(item) == {"id", "nombre", "puntos_acumulados"} for item in caja)
    pedido = leer("clientes/selector?uso=ped&limit=1&skip=501")[0]
    assert pedido == {"id": caja[-1]["id"], "nombre": "Igual", "telefono": "55502"}
    assert leer("clientes/?limit=1&skip=501")[0]["id"] == caja[-1]["id"]
    assert leer("cafeteria/clientes?skip=1&limit=1")[0]["nombre"] == "B"
    assert client.get("/api/v1/clientes/selector?uso=otro", headers=auth_headers).status_code == 422
