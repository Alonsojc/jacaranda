"""Bandeja basada en acuses firmados. El operador siempre confirma una lectura reciente."""

from collections import defaultdict
from datetime import datetime
from time import time

from sqlalchemy import func, or_

from app.core.time_utils import operation_today
from app.models.uber_operacion import UberCommand
from app.models.uber_webhook import UberWebhookReceipt
from app.models.usuario import RolUsuario
from app.models.venta import Venta
from app.services.uber_pos import charges, commands, gateway, kitchen, sales
from app.services.uber_pos.access import Blocked, check_revocation, digest, lock, preview, require, verify_preview
from app.services.venta_service import bloquear_dia_caja

NEW = {"orders.notification", "orders.scheduled.notification"}
CHANGES = {"orders.customer_order_edit", "orders.fulfillment_issues.resolved", "order.fulfillment_issues.resolved"}
STOP = {"orders.cancel", "orders.failure"}


def _receipts(db, account):
    return db.query(UberWebhookReceipt).filter_by(**account.key).filter(
        UberWebhookReceipt.resource_id.is_not(None),
        UberWebhookReceipt.event_time >= account.since,
    ).order_by(UberWebhookReceipt.event_time.desc(), UberWebhookReceipt.event_id.desc())


def _events(db, account, oid):
    rows = _receipts(db, account).filter(UberWebhookReceipt.resource_id == oid).all()
    if not any(row.event_type in NEW for row in rows):
        raise Blocked("No hay un aviso firmado de ese pedido para esta tienda.", 404)
    return rows


def _summary(events, history, recorded=False):
    kinds = {e.event_type for e in events}
    completed = {r.action for r in history if r.estado == "confirmada"}
    initial = min(e.event_time for e in events if e.event_type in NEW)
    scheduled = "orders.scheduled.notification" in kinds
    if kinds & STOP:
        state = "cancelado" if "orders.cancel" in kinds else "fallido"
    elif recorded:
        state = "registrado"
    elif any(c.estado in commands.UNRESOLVED for c in history):
        state = "verificar"
    elif "rechazar" in completed:
        state = "rechazado"
    elif any(e.event_type in CHANGES and (not history or e.event_time >= history[0].created // 1_000_000)
             for e in events):
        state = "cambio"
    elif "listo" in completed:
        state = "listo"
    elif "aceptar" in completed:
        state = "preparacion"
    elif time() >= initial + 690:
        state = "verificar"
    else:
        state = "programado" if scheduled else "nuevo"
    return {"id": events[0].resource_id, "estado": state, "programado": scheduled,
            "recibido": initial, "limite": initial + 690, "evento": _version(events, history)}


def inbox(db, account):
    check_revocation(db, account)
    if account.since <= 0 or account.since > time():
        return {"pedidos": [], "activos": 0}
    # Mantener accesibles los programados y los envíos dudosos al cambiar el día.
    cutoff = int(time()) - 48 * 3600
    past = db.query(UberWebhookReceipt.resource_id).filter_by(**account.key).filter(
        UberWebhookReceipt.event_type == "orders.scheduled.notification",
        UberWebhookReceipt.event_time >= cutoff - 28 * 86400,
    ).subquery()
    by_id, actions = defaultdict(list), defaultdict(list)
    for event in _receipts(db, account).filter(or_(
        UberWebhookReceipt.event_time >= cutoff,
        UberWebhookReceipt.resource_id.in_(db.query(past.c.resource_id)),
    )):
        by_id[event.resource_id].append(event)
    if by_id:
        for entry in db.query(UberCommand).filter_by(**account.key).filter(
            UberCommand.target.in_(list(by_id))
        ).order_by(UberCommand.created.desc()):
            actions[entry.target].append(entry)
    keys = {sales.sale_key(account, oid): oid for oid in by_id}
    recorded = {keys[key] for key, in db.query(Venta.idempotency_key).filter(
        Venta.pago_proveedor == "uber_eats", Venta.idempotency_key.in_(list(keys))
    )} if keys else set()
    rows = [_summary(ev, actions[oid], oid in recorded) for oid, ev in by_id.items() if any(e.event_type in NEW for e in ev)]
    priorities = ["nuevo", "programado", "cambio", "verificar", "preparacion", "cancelado", "fallido",
                  "listo", "rechazado", "registrado"]
    rows.sort(key=lambda r: (priorities.index(r["estado"]), -r["recibido"]))
    # El aviso de estado no describe la disponibilidad. Indica cuándo volver a consultarla.
    notices = db.query(UberWebhookReceipt.event_type, func.count(), func.max(UberWebhookReceipt.event_time)).filter(
        UberWebhookReceipt.client_id == account.client, UberWebhookReceipt.store_id == account.store,
        UberWebhookReceipt.event_time >= account.since,
        UberWebhookReceipt.event_type.in_(("store.status.changed", "store.menu_refresh_request")),
    ).group_by(UberWebhookReceipt.event_type)
    signals = {kind: digest([count, stamp]) for kind, count, stamp in notices}
    return {"pedidos": rows, "activos": sum(r["estado"] in priorities[:5] for r in rows),
            "aviso_tienda": signals.get("store.status.changed"),
            "aviso_menu": signals.get("store.menu_refresh_request")}


def _kitchen(order):
    notes = [kitchen.note(order.get("store_instructions"))]
    items = []
    carts = order.get("carts")
    if not isinstance(carts, list) or not 1 <= len(carts) <= 100:
        raise Blocked("El pedido no incluye un carrito completo.")
    for cart in carts:
        if not isinstance(cart, dict) or not isinstance(cart.get("items"), list) or not cart["items"]:
            raise Blocked("El pedido contiene un carrito incompleto.")
        notes.append(kitchen.note(cart.get("special_instructions")))
        for item in cart["items"]:
            if (len(items) >= 100 or not isinstance(item, dict) or item.get("selected_modifier_groups")
                    or item.get("fulfillment_action")):
                raise Blocked("Revisa los complementos y las sustituciones en Uber Eats Orders.")
            special, request, allergy, extra = kitchen.item_notes(item)
            items.append({"id": charges._text(item.get("id"), 160), "nombre": charges._text(item.get("title")),
                          "cantidad": charges._quantity(item.get("quantity")),
                          "notas": [n for n in (special, request) if n],
                          "alergias": [n for n in (allergy, extra) if n]})
    return items, [n for n in notes if n]


def _schedule(order):
    for key in ("scheduled_time", "estimated_ready_for_pickup_at", "estimated_pick_up_time", "pickup_at"):
        stamp = order.get(key)
        if isinstance(stamp, str) and len(stamp) <= 48:
            try:
                date = datetime.fromisoformat(stamp)
                if date.tzinfo is not None:
                    return int(date.timestamp())
            except (ValueError, OverflowError):
                continue
    return None


def _version(events, history):
    return digest([[e.event_id for e in events], [[c.request_id, c.estado] for c in history]])


def _local(db, account, oid):
    check_revocation(db, account)
    events = _events(db, account, oid)
    history = commands.history(db, account, oid)
    return events, history, _version(events, history)


def _fresh(db, account, oid):
    if not 0 < account.since <= time():
        raise Blocked("Revisa la fecha de inicio de la operación.")
    events, history, version = _local(db, account, oid)
    if any(e.event_type in STOP for e in events):
        return None, version
    db.commit()
    order = gateway.order(account, oid)
    if order.get("state") not in ("CREATED", "OFFERED", "ACCEPTED", "HANDED_OFF", "SUCCEEDED", "FAILED"):
        raise Blocked("Uber no confirmó el estado del pedido.")
    return order, version


def _review(db, account, operator, oid, order, version, *, locked=False):
    events, history, current = _local(db, account, oid)
    sale = sales.existing(db, account, oid)
    info = _summary(events, history, bool(sale))
    info.update(acciones=[], alertas=[], articulos=[], notas=[], total=None, folio=None, revision=None)
    if sale:
        info["folio"] = sale.folio
    if info["estado"] in {"cancelado", "fallido"}:
        info["alertas"].append("Detén la preparación y la entrega. Revisa el aviso en Uber Eats Orders.")
        if sale:
            info["alertas"].append("Hay una venta por conciliar. No se repuso inventario automáticamente.")
        return info, None, {}
    if current != version or order is None:
        raise Blocked("Llegó otro aviso. Abre el pedido de nuevo.")
    state = order["state"]
    info["remoto"] = state
    code = order.get("display_id")
    info["numero"] = code if isinstance(code, str) and len(code) <= 36 else oid[:8]
    info["hora"] = _schedule(order)
    if info["estado"] == "cambio":
        info["alertas"].append("Uber avisó de un cambio. Revisa de nuevo cantidades e instrucciones con cocina.")
    completed = {r.action for r in history if r.estado == "confirmada"}
    pending = next((r for r in history if r.estado in commands.UNRESOLVED), None)
    plan, products, prepared = None, {}, False
    try:
        info["articulos"], info["notas"] = _kitchen(order)
        products = sales.products_for(db, account, info["articulos"], locked=locked, stock=state != "ACCEPTED" and not sale)
        prepared = True
    except (Blocked, charges.ChargeError, kitchen.UnsupportedInstructions) as exc:
        info["alertas"].append(exc.detail if isinstance(exc, Blocked) else str(exc))
    inventory = sales.inventory_version(info["articulos"], products) if prepared else None
    accepted = next((r for r in history if r.action == "aceptar" and r.estado == "confirmada"), None)
    if prepared and accepted and not sale and accepted.desired != inventory:
        prepared = False
        info["alertas"].append(
            "Cambió la presentación, cantidad, empaque o dato fiscal desde la aceptación. "
            "Revisa el pedido con cocina y concilia el inventario antes de continuar."
        )
    try:
        plan = charges.plan_order(order)
        info["total"] = str(plan.total.gross)
    except charges.ChargeError as exc:
        info["alertas"].append("Conciliación pendiente. " + str(exc))
    if info["programado"] and not info["hora"]:
        prepared = False
        info["alertas"].append("Confirma la hora del pedido programado en Uber Eats Orders.")
    if state == "FAILED":
        info["estado"] = "fallido"
        info["alertas"].append("No preparar ni entregar este pedido.")
    elif sale:
        info["alertas"].append("Venta registrada una sola vez. Pendiente de conciliación con Uber.")
    elif pending:
        info["estado"] = "verificar"
        info["alertas"].append("Esperando confirmación de Uber. No repitas la acción ni entregues el pedido.")
        if pending.action == "aceptar" and state in {"ACCEPTED", "HANDED_OFF", "SUCCEEDED"}:
            info["acciones"].append("verificar")
    elif "rechazar" in completed or state in {"HANDED_OFF", "SUCCEEDED"}:
        if "rechazar" in completed and state == "ACCEPTED":
            info["estado"] = "verificar"
            info["alertas"].append("Uber muestra el pedido aceptado después del rechazo. Revisa Uber Eats Orders.")
        if state in {"HANDED_OFF", "SUCCEEDED"}:
            info["estado"] = "entregado" if state == "HANDED_OFF" else "concluido"
        if (state == "SUCCEEDED" and "aceptar" in completed and "rechazar" not in completed and plan and prepared
                and not sale and operator.rol == RolUsuario.ADMINISTRADOR and account.allows("ventas")):
            info["acciones"].append("registrar")
    elif state == "ACCEPTED":
        info["estado"] = "listo" if "listo" in completed else "preparacion"
        if "listo" not in completed and prepared:
            info["acciones"].append("listo")
        info["acciones"].append("cancelar")
    elif not completed and time() < info["limite"]:
        if prepared and plan:
            info["acciones"].append("aceptar")
        info["acciones"].append("rechazar")
    else:
        info["alertas"].append("Confirma el estado en Uber Eats Orders. No se reenviará la solicitud.")
    if not account.allows("pedidos"):
        info["acciones"] = []
    # Solo sale una huella firmada. La respuesta del proveedor nunca se guarda ni se reenvía a caja.
    reviewed_order = {k: order.get(k) for k in ("id", "display_id", "state", "status", "carts", "store_instructions")}
    reviewed_order["hora"] = info["hora"]
    payment = order.get("payment")
    if isinstance(payment, dict):
        reviewed_order["desglose"] = payment.get("payment_detail")
    data = {"version": current, "pedido": digest(reviewed_order), "inventario": inventory, "acciones": info["acciones"]}
    if not locked:
        info["revision"] = preview(account, operator.id, oid, data)
    return info, (data, plan), products


def detail(db, account, operator, oid):
    order, version = _fresh(db, account, oid)
    return _review(db, account, operator, oid, order, version)[0]


def act(db, account, operator, oid, form):
    if form.accion == "registrar":
        require("ventas", account)
        if operator.rol != RolUsuario.ADMINISTRADOR:
            raise Blocked("Solo administración puede registrar una venta de Uber.", 403)
    repeated = commands.replay(db, account, operator.id, oid, form)
    if repeated:
        return repeated
    order, version = _fresh(db, account, oid)
    if order is None:
        raise Blocked("El pedido se canceló o falló. Detén la entrega.")
    db.commit()
    gateway.check_manager(account)
    lock(db, account, oid)
    lock(db, account, "catalogo")
    actor = db.get(type(operator), operator.id, populate_existing=True)
    if not actor or not actor.activo or actor.permisos_modulos.get("pos") != "editar":
        raise Blocked("Ya no hay permiso para atender pedidos.", 403)
    if form.accion == "registrar":
        if actor.rol != RolUsuario.ADMINISTRADOR:
            raise Blocked("Solo administración puede registrar una venta de Uber.", 403)
        bloquear_dia_caja(db, operation_today())
    info, reviewed, products = _review(db, account, actor, oid, order, version, locked=True)
    if not reviewed or form.accion not in info["acciones"]:
        raise Blocked("No está disponible esa acción para el estado actual. Revisa el pedido.")
    data, plan = reviewed
    verify_preview(account, actor.id, oid, data, form.revision)
    if form.accion == "verificar":
        pending = next(c for c in commands.history(db, account, oid) if c.estado in commands.UNRESOLVED)
        pending.estado = "confirmada"
        db.commit()
        return {"estado": "confirmada", "accion": "verificar"}
    if form.accion == "registrar":
        if _local(db, account, oid)[2] != version:
            raise Blocked("El pedido cambió antes de registrar la venta.")
        return sales.register(db, account, actor, plan, products, form.revision)
    known = {e.event_id for e in _events(db, account, oid)}
    if _local(db, account, oid)[2] != version:
        raise Blocked("El pedido cambió antes de confirmar.")
    desired = data["inventario"] if form.accion == "aceptar" else form.motivo
    request_id = commands.claim(db, account, actor.id, oid, form, desired)

    def send():
        # Un aviso firmado de cancelación recibido durante la validación siempre prevalece.
        if any(e.event_type in STOP | CHANGES and e.event_id not in known for e in _events(db, account, oid)):
            raise Blocked("El pedido cambió.")
        db.commit()
        gateway.send_order(account, oid, form.accion, request_id, form.motivo)

    return commands.dispatch(db, account, oid, "pedidos", request_id, send, wait_notice=form.accion == "cancelar")
