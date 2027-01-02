"""Un registro pendiente de conciliación por pedido, solo tras confirmación del administrador."""

from collections import Counter
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from app.models.inventario import Producto, Ingrediente, UnidadMedida
from app.models.uber_operacion import UberMapping
from app.models.venta import Venta, DetalleVenta, EstadoVenta, PagoVenta, FormaPago, MetodoPago
from app.services.auditoria_service import registrar_evento
from app.services.inventario_service import registrar_movimientos_venta
from app.services.uber_pos.access import Blocked, digest, require
from app.services.uber_pos.catalog import signature


def products_for(db, account, items, *, locked=False, stock=True):
    """Solo relaciones revisadas. Acumular cantidades de artículos y empaques compartidos."""
    links = {link.item_id: link for link in db.query(UberMapping).filter_by(**account.key).populate_existing()}
    if not items or any(row["id"] not in links for row in items):
        raise Blocked("Falta relacionar una presentación del menú con un producto de caja.")
    ids = {links[row["id"]].producto_id for row in items}
    query = db.query(Producto).options(defer(Producto.imagen)).filter(Producto.id.in_(ids)).order_by(
        Producto.id
    ).populate_existing()
    products = {p.id: p for p in (query.with_for_update() if locked else query)}
    lookup, quantities, packaging = {}, Counter(), Counter()
    for line in items:
        link = links[line["id"]]
        product = products.get(link.producto_id)
        if (not product or not product.activo or product.unidad_medida != UnidadMedida.PIEZA
                or link.signature != signature(product, line["id"], line["nombre"])):
            raise Blocked("El producto o la presentación cambió. Revisa su relación en el menú.")
        quantities[product.id] += line["cantidad"]
        if stock and product.stock_actual < quantities[product.id]:
            raise Blocked("Existencias insuficientes para preparar el pedido.")
        if product.caja_ingrediente_id:
            if not product.caja_cantidad or product.caja_cantidad <= 0:
                raise Blocked("Revisa el empaque del producto.")
            packaging[product.caja_ingrediente_id] += product.caja_cantidad * line["cantidad"]
        lookup[line["id"]] = product
    if stock and packaging:
        query = db.query(Ingrediente).filter(Ingrediente.id.in_(packaging)).order_by(Ingrediente.id).populate_existing()
        boxes = (query.with_for_update() if locked else query).all()
        if len(boxes) != len(packaging) or any(
            not b.activo or not b.es_empaque or b.stock_actual < packaging[b.id] for b in boxes
        ):
            raise Blocked("Revisa las existencias de los empaques.")
    return lookup


def inventory_version(items, products):
    """Vincular el surtido aceptado a sus piezas y empaques, sin guardar la comanda."""
    quantities = Counter()
    for item in items:
        quantities[item["id"]] += item["cantidad"]
    return digest([
        (code, quantities[code], p.id, p.codigo, p.nombre, p.presentacion, p.caja_ingrediente_id,
         str(p.caja_cantidad) if p.caja_ingrediente_id else None, p.tasa_iva.value, p.objeto_impuesto)
        for code, p in sorted(products.items())
    ])


def sale_key(account, order_id):
    return "uber:" + digest([account.key, order_id])


def existing(db, account, order_id):
    return db.query(Venta).filter_by(idempotency_key=sale_key(account, order_id)).populate_existing().first()


def register(db, account, operator, plan, products, revision):
    require("ventas", account)
    if plan.state != "SUCCEEDED":
        raise Blocked("Uber aún no confirma que el pedido concluyó.")
    key = sale_key(account, plan.order_id)
    if existing(db, account, plan.order_id):
        raise Blocked("El pedido ya está registrado en caja.")
    for line in plan.lines:
        rate = products[line.item_id].tasa_iva.value
        if rate not in {"0.00", "0.16"} or (line.net * Decimal(rate)).quantize(Decimal("0.01")) != line.tax:
            raise Blocked("Los impuestos de Uber requieren revisión antes de registrar la venta.")
    sale = Venta(
        serie="UE", folio="UE-" + key[5:29], canal="uber_eats", idempotency_key=key,
        usuario_id=operator.id, subtotal=plan.total.net, descuento=sum(row.discount_net for row in plan.lines),
        iva_0=sum(line.net for line in plan.lines if products[line.item_id].tasa_iva.value == "0.00"),
        iva_16=plan.total.tax,
        total_impuestos=plan.total.tax, total=plan.total.gross, metodo_pago=MetodoPago.POR_DEFINIR,
        forma_pago=FormaPago.PPD, estado=EstadoVenta.PENDIENTE, monto_recibido=0, cambio=0,
        pago_integrado=False, pago_proveedor="uber_eats", pago_externo_id=plan.order_id,
        pago_externo_estado="por_conciliar", request_fingerprint=digest(revision),
        notas="Uber Eats · Pendiente de conciliación con la plataforma. Sin cobro en caja.",
    )
    try:
        db.add(sale)
        db.flush()
        details = []
        for line in plan.lines:
            p = products[line.item_id]
            detail = DetalleVenta(
                venta_id=sale.id, producto_id=p.id, cantidad=line.quantity, precio_unitario=line.unit_net,
                descuento=line.discount_net, subtotal=line.net, clave_prod_serv_sat=p.clave_prod_serv_sat,
                clave_unidad_sat=p.clave_unidad_sat, tasa_iva=Decimal(p.tasa_iva.value),
                monto_iva=line.tax, objeto_impuesto=p.objeto_impuesto,
            )
            details.append((p, detail))
            db.add(detail)
        db.add(PagoVenta(
            venta_id=sale.id, metodo_pago=MetodoPago.POR_DEFINIR, terminal=None, proveedor="uber_eats",
            estado="por_conciliar", pago_externo_id=plan.order_id, monto=plan.total.gross,
            referencia="Liquidación pendiente de Uber Eats",
        ))
        registrar_movimientos_venta(db, referencia=sale.folio, usuario_id=operator.id,
                                    salidas=details, permitir_stock_negativo=False)
        registrar_evento(db, operator.id, operator.nombre, "importar_uber", "ventas", "ventas", sale.id,
                         datos_nuevos={"folio": sale.folio, "total": str(plan.total.gross)}, commit=False)
        result = {"estado": "por_conciliar", "folio": sale.folio, "repetida": False}
        db.commit()
        return result
    except (ValueError, IntegrityError):
        db.rollback()
        raise Blocked("No se registró la venta. Comprueba existencias y si ya existe el pedido.") from None
