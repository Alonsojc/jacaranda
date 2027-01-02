"""Relacionar presentaciones de un menú existente sin reemplazarlo ni alterar sus horarios."""

import time
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from app.models.inventario import Producto, UnidadMedida, Ingrediente
from app.models.uber_operacion import UberMapping
from app.services.uber_pos import commands, consent, gateway
from app.services.uber_pos.access import Blocked, check_revocation, digest, lock, preview, require, verify_preview


def signature(product, item_id, title):
    return digest([item_id, title, product.id, product.codigo, product.nombre, product.presentacion])


def _item(item):
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        raise Blocked("Hay un artículo sin identificador. Revisa el menú en Uber.")
    code = item["id"]
    labels = item.get("title", {})
    translations = labels.get("translations") if isinstance(labels, dict) else None
    if not isinstance(translations, dict):
        raise Blocked("Uber no devolvió el nombre del artículo.")
    name = translations.get("es_mx") or translations.get("es") or next(iter(translations.values()), None)
    if not isinstance(name, str) or not name.strip() or len(name) > 300:
        raise Blocked("Nombre de artículo no válido.")
    pricing, availability = item.get("price_info", {}), item.get("suspension_info") or {}
    if not isinstance(pricing, dict) or not isinstance(availability, dict):
        raise Blocked("Revisa el precio y la disponibilidad en Uber.")
    suspension = availability.get("suspension") or {}
    price = pricing.get("price")
    until = suspension.get("suspend_until") if isinstance(suspension, dict) else "invalid"
    restricted = bool(
        item.get("modifier_group_ids") or pricing.get("overrides") or availability.get("overrides")
        or (suspension and until is None) or (type(until) is int and until < 0)
        or type(price) is not int or price <= 0 or (until is not None and type(until) is not int)
    )
    try:
        gateway.item_path(code)
    except Blocked:
        restricted = True
    return {
        "id": code, "nombre": name, "precio": price if type(price) is int else None, "restringido": restricted,
        "agotado": type(until) is int and until > time.time(), "hasta": until if type(until) is int else None,
    }


def remote_items(account):
    raw = gateway.menu(account)
    items = raw.get("items")
    if not isinstance(items, list) or len(items) > 5000:
        raise Blocked("Uber no confirmó el menú de la sucursal.")
    rows = [_item(item) for item in items]
    if len({item["id"] for item in rows}) != len(rows):
        raise Blocked("Hay artículos duplicados en el menú de Uber.")
    # Los complementos pueden compartir ID con un producto principal y tener precios contextuales.
    modifiers = raw.get("modifier_groups") or []
    try:
        extras = {option["id"] for group in modifiers for option in group["modifier_options"]}
    except (KeyError, TypeError):
        raise Blocked("Revisa los complementos del menú en Uber.") from None
    for row in rows:
        if row["id"] in extras:
            row["restringido"] = True
    return rows


def local_row(product, packaging):
    price = product.precio_uber_eats
    box = packaging.get(product.caja_ingrediente_id)
    available = product.stock_actual >= 1 and (product.caja_ingrediente_id is None or (
        box is not None and box.activo and box.es_empaque and (product.caja_cantidad or 0) > 0
        and box.stock_actual >= product.caja_cantidad
    ))
    return {"id": product.id, "nombre": product.nombre, "presentacion": product.presentacion,
            "precio": int(price * 100) if price and price > 0 else None, "disponible": available,
            "pieza": product.unidad_medida == UnidadMedida.PIEZA}


def _build(db, account, user, items, status, *, locked=False):
    products = db.query(Producto).options(defer(Producto.imagen)).filter(Producto.activo.is_(True))
    products = products.order_by(Producto.id).populate_existing()
    if locked:
        products = products.with_for_update()
    products = {p.id: p for p in products}
    box_ids = {p.caja_ingrediente_id for p in products.values() if p.caja_ingrediente_id}
    boxes = db.query(Ingrediente).filter(Ingrediente.id.in_(box_ids)).order_by(Ingrediente.id).populate_existing()
    if locked:
        boxes = boxes.with_for_update()
    packaging = {b.id: b for b in boxes}
    local = [local_row(p, packaging) for p in products.values()]
    links = {r.item_id: r for r in db.query(UberMapping).filter_by(**account.key).populate_existing()}
    for item in items:
        link = links.get(item["id"])
        product = products.get(link.producto_id) if link else None
        item["producto"] = link.producto_id if link else None
        item["confirmado"] = bool(product and link.signature == signature(product, item["id"], item["nombre"]))
    history = commands.history(db, account, "catalogo")
    last_change = {}
    for entry in history:
        if entry.estado == "confirmada" and entry.action in {"agotar", "disponible"}:
            last_change.setdefault(entry.desired.split("|", 1)[0], entry)
    for item in items:
        entry = last_change.get(item["id"])
        item["pausa_propia"] = bool(item["agotado"] and entry and entry.action == "agotar"
                                    and entry.desired == item["id"] + "|" + str(item["hasta"]))
    previous = next((r for r in history if r.action in {"pausar", "reanudar"} and r.estado == "confirmada"), None)
    status["pausa_propia"] = _own_pause(status, previous)
    control = {"articulos": items, "locales": local, "tienda": status,
               "cambio": [history[0].request_id, history[0].estado] if history else None}
    control["revision"] = preview(account, user, "catalogo", control)
    return control, products


def read(db, account, user):
    check_revocation(db, account)
    db.commit()
    items, status = remote_items(account), gateway.status(account)
    check_revocation(db, account)
    result, _ = _build(db, account, user, items, status)
    result.pop("cambio")
    pending = [row for row in commands.history(db, account, "catalogo") if row.estado in commands.UNRESOLVED]
    result["por_revisar"] = pending[0].action if pending else None
    return result


def _link(db, account, user, item, product):
    existing = db.get(UberMapping, (account.client, account.store, item["id"]))
    if existing and existing.producto_id != product.id:
        raise Blocked("La presentación ya está asociada. Revisa la relación antes de sustituirla.")
    if not existing:
        existing = UberMapping(**account.key, item_id=item["id"], producto_id=product.id)
        db.add(existing)
    existing.signature = signature(product, item["id"], item["nombre"])
    existing.usuario_id = user
    existing.updated = int(time.time())
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise Blocked("Ya existe una relación para este producto o presentación.") from None
    return {"estado": "asociado"}


def _item_payload(action, item, local):
    if action == "precio":
        if not local["precio"] or local["precio"] == item["precio"]:
            raise Blocked("No hay un precio nuevo válido.")
        return {"price_info": {"price": local["precio"]}}, str(local["precio"])
    if action == "agotar" and not item["agotado"]:
        until = int(time.time()) + 3600
        return {"suspension_info": {"suspension": {"suspend_until": until, "reason": "Sin existencias"}}}, str(until)
    if (action == "disponible" and item["pausa_propia"] and local["disponible"]
            and local["precio"] and local["precio"] == item["precio"]):
        return {"suspension_info": {"suspension": None}}, "0"
    raise Blocked("Comprueba las existencias, el empaque y el estado actual del artículo.")


def _own_pause(current, previous):
    if current["status"] != "OFFLINE" or not previous or previous.action != "pausar":
        return False
    try:
        end = datetime.fromisoformat(current["until"])
        return bool(end.tzinfo and end.timestamp() > time.time() and previous.desired == "|" + str(int(end.timestamp())))
    except (TypeError, ValueError, OverflowError):
        return False


def _store_payload(action, current, previous):
    if action == "pausar" and current["status"] == "ONLINE":
        until = int(time.time()) + 900
        return {"status": "OFFLINE", "reason": "Pausa de preparación en Jacaranda",
                "is_offline_until": datetime.fromtimestamp(until, timezone.utc).isoformat()}, str(until)
    if action == "reanudar" and _own_pause(current, previous):
        return {"status": "ONLINE", "reason": "Fin de pausa de preparación en Jacaranda"}, "ONLINE"
    raise Blocked("Solo se puede reanudar una pausa temporal iniciada aquí y aún vigente.")


def _matches(action, desired, items, status):
    item_id, value = desired.split("|", 1)
    item = next((item for item in items if item["id"] == item_id), None)
    matches = False
    if item and action == "precio":
        matches = item["precio"] == int(value)
    elif item and action in {"agotar", "disponible"}:
        matches = not item["restringido"] and (item["hasta"] or 0) == int(value)
    elif action == "reanudar":
        matches = status["status"] == "ONLINE"
    elif action == "pausar" and status["status"] == "OFFLINE":
        try:
            end = datetime.fromisoformat(status["until"])
            matches = end.tzinfo is not None and int(end.timestamp()) == int(value)
        except (TypeError, ValueError, OverflowError):
            pass
    return matches


def _reconcile(db, history, items, status):
    previous = next((r for r in history if r.estado in commands.UNRESOLVED), None)
    if not previous:
        raise Blocked("No hay cambios de menú pendientes.")
    if previous.estado == "enviando" and time.time() - previous.created / 1e6 < 60:
        raise Blocked("Espera a que termine la operación antes de verificarla.")
    if not _matches(previous.action, previous.desired, items, status):
        raise Blocked("El estado actual de Uber no confirma el cambio. Revisa Uber Eats Orders. No se repitió la acción.")
    previous.estado = "confirmada"
    db.commit()
    return {"estado": "confirmada"}


def change(db, account, user, form):
    action = form.accion
    local_only = action in {"asociar", "desasociar", "verificar"}
    if not local_only:
        require("menu", account)
    check_revocation(db, account)
    repeated = commands.replay(db, account, user, "catalogo", form)
    if repeated:
        return repeated
    db.commit()
    if not local_only:
        gateway.check_manager(account)
    items, current = remote_items(account), gateway.status(account)
    lock(db, account, "catalogo")
    if not consent.is_admin(db, user):
        raise Blocked("Se requiere una cuenta administradora de caja.", 403)
    check_revocation(db, account)
    state, products = _build(db, account, user, items, current, locked=True)
    state.pop("revision")
    verify_preview(account, user, "catalogo", state, form.revision)
    history = commands.history(db, account, "catalogo")
    if action == "verificar":
        return _reconcile(db, history, items, current)
    if any(row.estado in commands.UNRESOLVED for row in history):
        raise Blocked("Verifica primero la acción de menú pendiente.")
    if action in {"pausar", "reanudar"}:
        previous = next((r for r in history if r.action in {"pausar", "reanudar"} and r.estado == "confirmada"), None)
        payload, expected = _store_payload(action, current, previous)
        item_id = ""
    else:
        item_id = form.articulo
        item = next((i for i in items if i["id"] == item_id), None)
        if not item:
            raise Blocked("El artículo ya no está en el menú.")
        if action == "desasociar":
            link = db.get(UberMapping, (account.client, account.store, item_id))
            if not link or link.producto_id != form.producto_id:
                raise Blocked("Revisa la relación actual.")
            db.delete(link)
            db.commit()
            return {"estado": "desasociado"}
        local = next((p for p in state["locales"] if p["id"] == form.producto_id), None)
        if item["restringido"] or not local or not local["pieza"]:
            raise Blocked("Revisa la presentación, los modificadores y los precios especiales en Uber.")
        if action == "asociar":
            if not local["precio"]:
                raise Blocked("Define primero el precio de Uber Eats en caja.")
            return _link(db, account, user, item, products[local["id"]])
        if not item["confirmado"] or item["producto"] != local["id"]:
            raise Blocked("Confirma primero la relación del artículo con la presentación de caja.")
        payload, expected = _item_payload(action, item, local)
    desired = item_id + "|" + expected
    request_id = commands.claim(db, account, user, "catalogo", form, desired)

    def send():
        if item_id:
            gateway.update_item(account, item_id, payload)
        else:
            gateway.change_status(account, payload)
        # Un acuse HTTP sin el cambio visible deja la operación bloqueada para consulta.
        try:
            matched = _matches(action, desired, remote_items(account) if item_id else [],
                               {} if item_id else gateway.status(account))
        except Blocked:
            raise gateway.ProviderError(True) from None
        if not matched:
            raise gateway.ProviderError(True)

    return commands.dispatch(db, account, "catalogo", "menu", request_id, send)
