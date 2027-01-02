"""Caja en una BD desechable. El único transporte del proveedor es MockTransport."""

import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.core.dependencies import get_current_user
from app.models.inventario import Ingrediente, MovimientoInventario, Producto, UnidadMedida
from app.models.uber_operacion import UberCommand, UberConsent, UberMapping
from app.models.uber_webhook import UberWebhookReceipt
from app.models.usuario import RolUsuario, Usuario
from app.models.venta import EstadoVenta, Venta, PagoVenta
from app.services.uber_pos import access, gateway, consent, catalog, charges
from app.services.venta_service import cancelar_venta, resumen_corte_caja

ROOT = "/api/v1/uber-eats/operacion"
CLIENT = "fictional-pos-application"
STORE = "01234567-89ab-4def-8345-6789abcdefab"
ORDER = "01234567-89ab-4def-8345-6789abcdefac"
SIGN = "dummy-hmac-signing-for-transport-only"
ITEM = "brownie-individual"
PATH = ROOT + "/pedidos/" + ORDER
CALLBACK = gateway.SITE + gateway.CALLBACK


def money(net, tax=0):
    return {key: {"amount_e5": value * 1000, "currency_code": "MXN"}
            for key, value in (("gross", net + tax), ("net", net), ("tax", tax))}


def sample():
    qty = {"amount": 2, "unit": "PIECE"}
    return {
        "id": ORDER, "display_id": "ABC12", "state": "OFFERED", "store": {"id": STORE},
        "customers": [{"phone": "contacto-reservado"}], "store_instructions": "Entregar en bolsa.",
        "carts": [{"special_instructions": "Con etiqueta", "items": [
            {"id": ITEM, "title": "Brownie", "cart_item_id": "renglon", "quantity": qty,
             "customer_request": {"allergy": "Sin nueces", "special_instructions": "Separar"}}
        ]}],
        "payment": {"payment_detail": {
            "currency_code": "MXN", "order_total": money(9000),
            "item_charges": {"total": money(9000), "price_breakdown": [
                {"cart_item_id": "renglon", "price_type": "ITEM", "quantity": qty,
                 "total": money(9000), "unit": money(4500)}
            ]}
        }},
    }


class Provider:
    def __init__(self):
        self.calls, self.writes = [], []
        self.order = sample()
        self.menu = {"items": [{"id": ITEM, "title": {"translations": {"es_mx": "Brownie"}},
                                "price_info": {"price": 4500}}]}
        self.status = {"status": "ONLINE"}
        self.stores = [{"store_id": STORE}]
        self.manager = {"order_manager_client_id": CLIENT, "store_id": STORE, "pos_integration_enabled": True,
                        "integration_enabled": True, "require_manual_acceptance": False, "order_release_enabled": False}
        self.timeout = False
        self.grants = None
        self.before_send = None

    def handle(self, req):
        path = req.url.path
        self.calls.append((req.method, path))
        if path == "/oauth/v2/token":
            assert req.url.host == "auth.uber.com"
            form = parse_qs(req.content.decode())
            assert form["client_id"] == [CLIENT]
            if "code" in form:
                assert form["redirect_uri"] == [CALLBACK]
            return httpx.Response(200, json={
                "access_token": "credencial-reservada", "expires_in": 3000,
                "scope": self.grants if self.grants is not None else form.get("scope", [gateway.MERCHANT])[0],
            })
        assert req.url.host == "api.uber.com"
        assert req.headers["authorization"] == "Bearer credencial-reservada"
        if req.method == "GET":
            payload = {
                "/v1/eats/stores": {"stores": self.stores},
                f"/v1/eats/stores/{STORE}/pos_data": self.manager,
                f"/v1/delivery/store/{STORE}/status": self.status,
                f"/v2/eats/stores/{STORE}/menus": self.menu,
                f"/v1/delivery/order/{ORDER}": {"order": self.order},
            }[path]
            if "order/" in path:
                assert req.url.params["expand"] == "carts,payment"
                if self.before_send:
                    self.before_send()
            return httpx.Response(200, json=payload)
        assert req.method == "POST"
        body = json.loads(req.content)
        self.writes.append((path, body))
        if self.timeout:
            raise httpx.ReadTimeout("private upstream details")
        if path == f"/v2/eats/stores/{STORE}/menus/items/{ITEM}":
            self.menu["items"][0].update(body)
            return httpx.Response(204)
        if path == f"/v1/delivery/store/{STORE}/update-store-status":
            self.status = body
        else:
            assert path in [f"/v1/delivery/order/{ORDER}/{verb}" for verb in gateway.ACTIONS.values()]
            if path.endswith("/accept"):
                self.order["state"] = "ACCEPTED"
        return httpx.Response(200, json={})


def form(verb, details, **extra):
    return {"solicitud": str(uuid4()), "accion": verb, "revision": details["revision"], "confirmado": True, **extra}


def notice(kind="orders.notification", **values):
    return UberWebhookReceipt(**{
        "client_id": CLIENT, "store_id": STORE, "event_id": str(uuid4()), "event_type": kind,
        "event_time": int(time.time()), "resource_id": ORDER, **values,
    })


def configure(monkeypatch, **overrides):
    data = dict(RAILWAY_ENVIRONMENT="production", DEBUG=False, UBER_EATS_PRODUCTION_CLIENT_ID=CLIENT,
                UBER_EATS_PRODUCTION_WEBHOOK_SECRET=SecretStr(SIGN), UBER_EATS_PRODUCTION_STORE_ID=STORE,
                UBER_EATS_PRODUCTION_CLIENT_SECRET=SecretStr("fictional-server-only"),
                UBER_EATS_SANDBOX_ENABLED=False, UBER_EATS_PRODUCTION_APPROVED=True,
                UBER_EATS_PRODUCTION_MODE="operate", UBER_EATS_PRODUCTION_SINCE=int(time.time()) - 3600,
                UBER_EATS_PRODUCTION_MENU=True, UBER_EATS_PRODUCTION_SALES=True, UBER_EATS_PRODUCTION_ORDERS=True)
    for key, value in {**data, **overrides}.items():
        monkeypatch.setattr(settings, key, value)


@pytest.fixture
def pos(db, client, admin_user, monkeypatch):
    from main import app
    configure(monkeypatch)
    mock = Provider()
    monkeypatch.setattr(gateway, "_tokens", {})
    monkeypatch.setattr(gateway, "_client", lambda: httpx.Client(transport=httpx.MockTransport(mock.handle)))
    app.dependency_overrides[get_current_user] = lambda: admin_user
    box = Ingrediente(nombre="Empaque", unidad_medida=UnidadMedida.CAJA, es_empaque=True,
                      stock_actual=8, stock_minimo=0, costo_unitario=1)
    db.add(box)
    db.flush()
    p = Producto(codigo="CJ-1", nombre="Brownie indiv.", presentacion="Individual", precio_unitario=35,
                 precio_uber_eats=49, stock_actual=8, caja_ingrediente_id=box.id, caja_cantidad=1)
    db.add(p)
    db.flush()
    link = UberMapping(client_id=CLIENT, store_id=STORE, item_id=ITEM, producto_id=p.id, usuario_id=admin_user.id,
                       updated=int(time.time()), signature=catalog.signature(p, ITEM, "Brownie"))
    db.add_all([link, notice()])
    db.commit()
    yield SimpleNamespace(db=db, client=client, provider=mock, product=p, box=box, user=admin_user, link=link)
    app.dependency_overrides.pop(get_current_user, None)


def test_recibir_no_actua_y_venta_separada_de_caja(pos):
    db, client, provider = pos.db, pos.client, pos.provider
    assert client.get(ROOT + "/pedidos").json()["activos"] == 1
    assert not provider.calls
    review = client.get(PATH).json()
    assert review["acciones"] == ["aceptar", "rechazar"]
    assert review["articulos"][0]["alergias"] == ["Sin nueces"] and review["total"] == "90.00"
    assert "contacto-reservado" not in str(review)
    accept = form("aceptar", review)
    accepted = client.post(PATH, json=accept)
    assert accepted.status_code == 200 and accepted.json()["estado"] == "confirmada", accepted.text
    assert client.post(PATH, json=accept).json()["repetida"]
    assert client.post(PATH, json=form("aceptar", review)).status_code == 409
    assert db.query(Venta).count() == db.query(MovimientoInventario).count() == 0
    review = client.get(PATH).json()
    assert review["acciones"] == ["listo", "cancelar"]
    assert client.post(PATH, json=form("listo", review)).status_code == 200
    assert client.post(PATH, json=form("listo", review)).status_code == 409
    provider.order["state"] = "SUCCEEDED"
    review = client.get(PATH).json()
    assert review["acciones"] == ["registrar"]
    register = form("registrar", review)
    result = client.post(PATH, json=register)
    assert result.status_code == 200 and result.json()["estado"] == "por_conciliar", result.text
    assert client.post(PATH, json=register).status_code == 409
    db.expire_all()
    sale = db.query(Venta).one()
    assert sale.total == 90 and sale.canal == "uber_eats" and sale.estado == EstadoVenta.PENDIENTE
    assert not sale.pago_externo_payload and sale.monto_recibido == 0
    assert db.query(PagoVenta).one().estado == "por_conciliar"
    assert client.get(ROOT + "/pedidos").json()["pedidos"][0]["estado"] == "registrado"
    assert client.get(PATH).json()["acciones"] == []
    assert pos.product.stock_actual == pos.box.stock_actual == 6
    assert db.query(MovimientoInventario).count() == 2
    assert len(provider.writes) == 2
    corte = resumen_corte_caja(db)
    assert corte["total_ventas_efectivo"] == corte["total_ventas"] == corte["numero_ventas"] == 0
    with pytest.raises(ValueError, match="Uber"):
        cancelar_venta(db, sale.id, pos.user.id, "Evitar ajuste duplicado")
    assert pos.product.stock_actual == pos.box.stock_actual == 6


def test_autorizacion_navegador_una_sola_vez_sin_vincular(pos, monkeypatch):
    configure(monkeypatch, UBER_EATS_PRODUCTION_MODE="authorize")
    client = pos.client
    url = client.post(ROOT + "/autorizar", json={"confirmado": True}).json()["url"]
    begin = client.get(url, follow_redirects=False)
    assert begin.status_code == 303 and begin.headers["location"].startswith(gateway.AUTH + "/authorize?")
    cookies = begin.headers["set-cookie"]
    assert "HttpOnly" in cookies and "SameSite=lax" in cookies and "Secure" in cookies
    assert client.get(url, follow_redirects=False).headers["location"] == gateway.CALLBACK
    state = parse_qs(urlsplit(begin.headers["location"]).query)["state"][0]
    callback = CALLBACK + "?state=" + state + "&code=valor-ficticio"
    first = client.get(callback, follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"] == gateway.CALLBACK
    assert len(pos.provider.calls) == 2 and not pos.provider.writes
    assert client.get(ROOT + "/estado").json()["verificada"]
    assert "credencial-reservada" not in str(vars(pos.db.query(UberConsent).one()))
    client.get(callback, headers={"Cookie": cookies.split(";")[0]})
    assert len(pos.provider.calls) == 2


@pytest.mark.parametrize("field,value", [
    ("RAILWAY_ENVIRONMENT", "uber-sandbox"), ("DEBUG", True), ("UBER_EATS_PRODUCTION_APPROVED", False),
    ("UBER_EATS_PRODUCTION_MODE", "off"), ("UBER_EATS_PRODUCTION_MODE", "true"),
    ("UBER_EATS_PRODUCTION_CLIENT_SECRET", SecretStr("")), ("UBER_EATS_SANDBOX_ENABLED", True),
    ("UBER_EATS_SANDBOX_STORE_ID", STORE), ("UBER_EATS_SANDBOX_CLIENT_ID", CLIENT),
    ("UBER_EATS_PRODUCTION_CLIENT_SECRET", SecretStr(SIGN)), ("UBER_EATS_PRODUCTION_STORE_ID", ""),
])
def test_bloqueado_aun_con_los_demas_permisos(pos, monkeypatch, field, value):
    monkeypatch.setattr(settings, field, value)
    client = pos.client
    safe = client.get(ROOT + "/estado")
    assert safe.status_code == 200 and safe.json()["modo"] == "off"
    assert not any(safe.json()[k] for k in ("pedidos", "menu", "ventas", "autorizar", "consulta"))
    assert not any(s in safe.text for s in (STORE, CLIENT, SIGN, "fictional-server-only"))
    for path in [ROOT + "/pedidos", PATH, ROOT + "/menu"]:
        assert client.get(path).status_code == 403
    for path, body in [(ROOT + "/autorizar", {"confirmado": True}),
                       (PATH, form("aceptar", {"revision": "1" * 10 + "." + "a" * 64})),
                       (ROOT + "/menu", form("pausar", {"revision": "1" * 10 + "." + "a" * 64}))]:
        assert client.post(path, json=body).status_code == 403
    assert not pos.provider.calls
    assert pos.db.query(UberCommand).count() == pos.db.query(UberConsent).count() == 0


def test_sin_sesion_y_roles(pos, monkeypatch):
    from main import app
    client = pos.client
    app.dependency_overrides.pop(get_current_user)
    assert client.get(ROOT + "/estado").status_code == 401
    user = Usuario(nombre="Paty", email="test@sample.local", rol=RolUsuario.CONSULTA, hashed_password="x")
    pos.db.add(user)
    pos.db.commit()
    app.dependency_overrides[get_current_user] = lambda: user
    assert client.get(ROOT + "/pedidos").status_code == 403
    user.rol = RolUsuario.CAJERO
    pos.db.commit()
    assert client.get(ROOT + "/pedidos").status_code == 200
    assert client.get(ROOT + "/menu").status_code == 403
    assert client.post(ROOT + "/autorizar", json={"confirmado": True}).status_code == 403
    assert "ventas" not in client.get(ROOT + "/estado").json()
    assert client.post(PATH, json=form("registrar", client.get(PATH).json())).status_code == 403
    configure(monkeypatch, UBER_EATS_PRODUCTION_MODE="review")
    assert client.get(PATH).status_code == 403 and not pos.provider.writes


def test_cambios_despues_de_la_lectura_bloquean_el_envio(pos):
    c = pos.client
    original = c.get(PATH).json()
    pos.provider.order["carts"][0]["items"][0]["customer_request"]["allergy"] = "Sin almendra"
    assert c.post(PATH, json=form("aceptar", original)).status_code == 409
    latest = c.get(PATH).json()
    pos.db.add(notice("orders.customer_order_edit"))
    pos.db.commit()
    assert c.post(PATH, json=form("aceptar", latest)).status_code == 409
    latest = c.get(PATH).json()
    pos.provider.manager["order_manager_client_id"] = "otra-aplicacion"
    assert c.post(PATH, json=form("aceptar", latest)).status_code == 409
    assert not pos.provider.writes


def test_responsable_confirmado_sin_alias_antiguos(pos):
    del pos.provider.manager["pos_integration_enabled"]
    del pos.provider.manager["require_manual_acceptance"]
    c = pos.client
    assert c.post(PATH, json=form("aceptar", c.get(PATH).json())).json()["estado"] == "confirmada"
    assert len(pos.provider.writes) == 1


@pytest.mark.parametrize("field,value", [
    ("integration_enabled", False), ("pos_integration_enabled", False), ("require_manual_acceptance", True),
    ("is_order_manager_pending", True), ("is_order_manager_pending", "false"), ("order_manager_client_id", None),
    ("order_release_enabled", True), ("order_release_enabled", None),
])
def test_no_operar_con_responsable_incierto_o_liberacion_diferida(pos, field, value):
    if value is None:
        del pos.provider.manager[field]
    else:
        pos.provider.manager[field] = value
    c = pos.client
    assert c.post(PATH, json=form("aceptar", c.get(PATH).json())).status_code == 409
    assert not pos.provider.writes and not pos.db.query(UberCommand).count()


@pytest.mark.parametrize("change", ["producto", "empaque", "cantidad", "impuesto"])
def test_no_descontar_otra_presentacion_despues_de_aceptar(pos, change):
    c, db = pos.client, pos.db
    assert c.post(PATH, json=form("aceptar", c.get(PATH).json())).json()["estado"] == "confirmada"
    if change == "producto":
        other = Producto(codigo="CJ-2", nombre="Brownie grande", presentacion="Grande", precio_unitario=70,
                         precio_uber_eats=90, stock_actual=8)
        db.add(other)
        db.flush()
        pos.link.producto_id = other.id
        pos.link.signature = catalog.signature(other, ITEM, "Brownie")
    elif change == "empaque":
        pos.product.caja_cantidad = 2
    elif change == "impuesto":
        pos.product.objeto_impuesto = "01"
    else:
        item = pos.provider.order["carts"][0]["items"][0]
        item["quantity"]["amount"] = 1
        pos.provider.order["payment"]["payment_detail"]["item_charges"]["price_breakdown"][0]["unit"] = money(9000)
    db.commit()
    assert c.get(PATH).json()["acciones"] == ["cancelar"]
    pos.provider.order["state"] = "SUCCEEDED"
    result = c.get(PATH).json()
    assert result["acciones"] == [] and any("inventario" in a for a in result["alertas"])
    assert c.post(PATH, json=form("registrar", result)).status_code == 409
    assert len(pos.provider.writes) == 1 and db.query(Venta).count() == db.query(MovimientoInventario).count() == 0
    assert pos.product.stock_actual == pos.box.stock_actual == 8


def test_otras_ventas_no_invalidan_el_surtido_y_se_conserva_el_importe_de_uber(pos):
    c = pos.client
    assert c.post(PATH, json=form("aceptar", c.get(PATH).json())).json()["estado"] == "confirmada"
    pos.product.stock_actual = 7
    pos.box.stock_actual = 7
    pos.product.precio_uber_eats = 55
    pos.db.commit()
    pos.provider.order["state"] = "SUCCEEDED"
    preview = c.get(PATH).json()
    assert preview["acciones"] == ["registrar"]
    assert c.post(PATH, json=form("registrar", preview)).json()["estado"] == "por_conciliar"
    assert pos.db.query(Venta).one().total == 90
    assert pos.product.stock_actual == pos.box.stock_actual == 5


def test_cambio_de_empaque_invalida_la_confirmacion_del_pedido(pos):
    req = form("aceptar", pos.client.get(PATH).json())
    pos.product.caja_cantidad = 2
    pos.db.commit()
    assert pos.client.post(PATH, json=req).status_code == 409
    assert not pos.provider.writes
    assert not pos.db.query(UberCommand).count()


def test_cancelacion_con_acuse_no_equivale_a_confirmacion(pos):
    c = pos.client
    pos.provider.order["state"] = "ACCEPTED"
    review = c.get(PATH).json()
    for reason in (None, "OTHER", "UNKNOWN", "ITEM_ISSUE "):
        assert c.post(PATH, json=form("cancelar", review, motivo=reason)).status_code == 422
    action = form("cancelar", review, motivo="ITEM_ISSUE")
    assert c.post(PATH, json=action).json()["estado"] == "esperando_aviso"
    assert c.get(PATH).json()["acciones"] == []
    assert pos.provider.writes[0][1]["cancellation_reason"]["type"] == "ITEM_ISSUE"
    assert c.post(PATH, json=action).json()["repetida"]
    assert c.post(PATH, json=form("listo", review)).status_code == 409
    pos.provider.order["state"] = "SUCCEEDED"
    pos.db.add(notice("orders.cancel"))
    pos.db.commit()
    seen = len(pos.provider.calls)
    assert c.get(PATH).json()["estado"] == "cancelado"
    assert c.get(ROOT + "/pedidos").json()["activos"] == 0
    assert len(pos.provider.calls) == seen
    assert len(pos.provider.writes) == 1 and not pos.db.query(Venta).count()


def test_timeout_se_revisa_sin_reenviar(pos):
    c = pos.client
    req = form("aceptar", c.get(PATH).json())
    pos.provider.timeout = True
    assert c.post(PATH, json=req).json()["estado"] == "incierta"
    assert c.post(PATH, json=req).json()["repetida"]
    assert c.get(PATH).json()["acciones"] == []
    pos.provider.order["state"] = "ACCEPTED"
    fresh = c.get(PATH).json()
    assert fresh["acciones"] == ["verificar"]
    assert c.post(PATH, json=form("verificar", fresh)).status_code == 200
    assert "listo" in c.get(PATH).json()["acciones"]
    assert len(pos.provider.writes) == 1


def test_operar_solo_sobre_aviso_autentico_y_tienda_propia(pos):
    c = pos.client
    other = str(uuid4())
    pos.db.add_all([notice(store_id=str(uuid4()), resource_id=other),
                    notice(client_id="app-ajena", resource_id=other), notice("orders.release", resource_id=other)])
    pos.db.commit()
    assert c.get(ROOT + "/pedidos/" + other).status_code == 404 and not pos.provider.calls
    pos.provider.order["store"]["id"] = other
    assert c.get(PATH).status_code == 502
    pos.provider.order["store"]["id"] = STORE
    payload = form("aceptar", c.get(PATH).json())
    pos.db.add(notice("store.deprovisioned", resource_id=None))
    pos.db.commit()
    assert c.get(PATH).status_code == 409
    assert c.post(PATH, json=payload).status_code == 409 and not pos.provider.writes


MENU = ROOT + "/menu"


def change(pos, action, **kwargs):
    review = pos.client.get(MENU)
    assert review.status_code == 200, review.text
    args = ({"articulo": ITEM, "producto_id": pos.product.id}
            if action not in {"pausar", "reanudar", "verificar"} else {})
    return pos.client.post(MENU, json=form(action, review.json(), **{**args, **kwargs}))


def test_catalogo_relacion_local_y_precio_de_un_articulo(pos, monkeypatch):
    configure(monkeypatch, UBER_EATS_PRODUCTION_MODE="review")
    assert change(pos, "desasociar").json()["estado"] == "desasociado"
    assert pos.client.get(MENU).json()["articulos"][0]["producto"] is None
    assert change(pos, "asociar").json()["estado"] == "asociado"
    assert change(pos, "precio").status_code == 403
    assert change(pos, "pausar").status_code == 403
    assert pos.client.get(PATH).json()["acciones"] == []
    assert not pos.provider.writes
    configure(monkeypatch)
    review = pos.client.get(MENU).json()
    assert review["locales"][0]["precio"] == 4900 and review["articulos"][0]["precio"] == 4500
    req = form("precio", review, articulo=ITEM, producto_id=pos.product.id)
    assert pos.client.post(MENU, json=req).json()["estado"] == "confirmada"
    assert pos.client.post(MENU, json=req).json()["repetida"]
    assert change(pos, "precio").status_code == 409
    assert pos.provider.writes == [(f"/v2/eats/stores/{STORE}/menus/items/{ITEM}", {"price_info": {"price": 4900}})]
    pos.provider.menu["items"][0]["title"]["translations"]["es_mx"] = "Brownie familiar"
    assert not pos.client.get(MENU).json()["articulos"][0]["confirmado"]
    assert change(pos, "agotar").status_code == 409
    assert len(pos.provider.writes) == 1


def test_existencias_empaque_y_suspension_ajena(pos):
    assert change(pos, "precio").json()["estado"] == "confirmada"
    assert change(pos, "agotar").json()["estado"] == "confirmada"
    suspension = pos.provider.writes[-1][1]["suspension_info"]["suspension"]
    assert 3585 <= suspension["suspend_until"] - time.time() <= 3600
    for supply in [pos.product, pos.box]:
        supply.stock_actual = 0
        pos.db.commit()
        assert change(pos, "disponible").status_code == 409
        assert pos.client.get(PATH).json()["acciones"] == ["rechazar"]
        supply.stock_actual = 8
        pos.db.commit()
    assert change(pos, "disponible").json()["estado"] == "confirmada"
    assert pos.provider.writes[-1][1] == {"suspension_info": {"suspension": None}}
    pos.provider.menu["items"][0]["suspension_info"]["suspension"] = {"suspend_until": int(time.time()) + 4000}
    assert change(pos, "disponible").status_code == 409
    assert len(pos.provider.writes) == 3


def test_pausa_limitada_y_solo_reanudar_la_propia(pos):
    assert change(pos, "pausar").json()["estado"] == "confirmada"
    assert pos.provider.status["status"] == "OFFLINE"
    end = pos.provider.status["is_offline_until"]
    from datetime import datetime
    assert 885 <= datetime.fromisoformat(end).timestamp() - time.time() <= 900
    pos.provider.status["is_offline_until"] = "2040-03-01T00:00:00Z"
    assert change(pos, "reanudar").status_code == 409
    pos.provider.status["is_offline_until"] = end
    assert change(pos, "reanudar").json()["estado"] == "confirmada"
    assert pos.provider.status["status"] == "ONLINE"
    assert len(pos.provider.writes) == 2


def test_precio_incierto_solo_verifica_sin_repetir(pos):
    pos.provider.timeout = True
    assert change(pos, "precio").json()["estado"] == "incierta"
    assert change(pos, "precio").status_code == 409
    assert change(pos, "pausar").status_code == 409
    assert change(pos, "verificar").status_code == 409
    pos.provider.menu["items"][0]["price_info"]["price"] = 4900
    assert change(pos, "verificar").json()["estado"] == "confirmada"
    assert len(pos.provider.writes) == 1


def test_sin_modificadores_ni_precios_contextuales_ni_identificadores_arbitrarios(pos):
    pos.provider.menu["modifier_groups"] = [{"modifier_options": [{"id": ITEM}]}]
    assert change(pos, "precio").status_code == 409
    del pos.provider.menu["modifier_groups"]
    pos.provider.menu["items"][0]["price_info"]["overrides"] = [{"price": 500}]
    assert change(pos, "agotar").status_code == 409
    assert change(pos, "precio", articulo="../otra-tienda").status_code == 422
    assert not pos.provider.writes


def test_permiso_limitado_y_sin_error_del_proveedor_en_respuesta(pos):
    pos.provider.grants = "eats.store"
    result = pos.client.get(PATH)
    assert result.status_code == 502
    assert all(word not in result.text for word in ("credencial-reservada", "fictional-server", ORDER))
    assert not pos.provider.writes


def test_cambios_durante_consulta_no_se_aceptan(pos):
    req = form("aceptar", pos.client.get(PATH).json())
    def notify():
        pos.db.add(notice("orders.cancel"))
        pos.db.commit()
    pos.provider.before_send = notify
    assert pos.client.post(PATH, json=req).status_code == 409
    assert pos.client.get(PATH).json()["estado"] == "cancelado"
    assert not pos.provider.writes


def test_rechazo_motivo_especifico_sin_movimientos(pos):
    review = pos.client.get(PATH).json()
    for value in ("UNKNOWN", "OTHER", " ", None):
        assert pos.client.post(PATH, json=form("rechazar", review, motivo=value)).status_code == 422
    assert pos.client.post(PATH, json=form("rechazar", review, motivo="STORE_CLOSED")).status_code == 200
    assert pos.provider.writes[0][1]["deny_reason"]["type"] == "STORE_CLOSED"
    assert not pos.db.query(MovimientoInventario).count() and not pos.db.query(Venta).count()


def test_lectura_vencida_no_autoriza_otra_persona_ni_pedido(pos):
    identity = access.configured()
    issued = int(time.time())
    for key in (access.preview(identity, pos.user.id, ORDER, {}, issued - 121),
                access.preview(identity, pos.user.id + 1, ORDER, {}),
                access.preview(identity, pos.user.id, str(uuid4()), {})):
        with pytest.raises(access.Blocked):
            access.verify_preview(identity, pos.user.id, ORDER, {}, key)


@pytest.mark.parametrize("kind", ["sin_codigo", "dos_codigos", "denegado", "tienda_ajena", "caducado", "otra_sesion"])
def test_autorizacion_falla_cerrada(pos, monkeypatch, kind):
    configure(monkeypatch, UBER_EATS_PRODUCTION_MODE="authorize")
    c = pos.client
    url = c.post(ROOT + "/autorizar", json={"confirmado": True}).json()["url"]
    begin = c.get(url, follow_redirects=False)
    state = parse_qs(urlsplit(begin.headers["location"]).query)["state"][0]
    query = "?state=" + state + ("" if kind == "sin_codigo" else "&code=valor-ficticio")
    if kind == "dos_codigos":
        query += "&code=otro"
    if kind == "denegado":
        query += "&error=access_denied"
    if kind == "tienda_ajena":
        pos.provider.stores.append({"id": str(uuid4())})
    if kind == "caducado":
        pos.db.query(UberConsent).one().expires = int(time.time()) - 5
        pos.db.commit()
    if kind == "otra_sesion":
        c.cookies.clear()
    result = c.get(CALLBACK + query, follow_redirects=False)
    assert result.headers["location"] == gateway.CALLBACK
    assert not c.get(ROOT + "/estado").json()["verificada"]
    assert not pos.provider.writes and len(pos.provider.calls) == (2 if kind == "tienda_ajena" else 0)


def test_realizar_solo_tras_aviso_firmado_y_dentro_del_periodo(pos, monkeypatch):
    pos.db.query(UberWebhookReceipt).delete()
    pos.db.commit()
    c = pos.client
    assert c.get(PATH).status_code == 404
    raw = json.dumps({"event_type": "orders.scheduled.notification", "event_time": int(time.time()),
                      "event_id": str(uuid4()), "meta": {"user_id": STORE, "resource_id": ORDER},
                      "resource_href": "https://otra-tienda.invalid/no-usar"}).encode()
    signature = hmac.new(SIGN.encode(), raw, hashlib.sha256).hexdigest()
    route = "/api/v1/uber-eats/webhook"
    assert c.post(route, content=raw, headers={"x-uber-signature": "0" * 64}).status_code == 401
    assert c.get(PATH).status_code == 404
    for _ in range(2):
        assert c.post(route, content=raw, headers={"x-uber-signature": signature}).status_code == 200
    assert pos.db.query(UberWebhookReceipt).count() == 1 and not pos.provider.calls
    assert c.get(PATH).json()["acciones"] == ["rechazar"]
    pos.provider.order["scheduled_time"] = "2030-09-11T12:00:00-06:00"
    reviewed = c.get(PATH).json()
    assert reviewed["hora"] and reviewed["acciones"] == ["aceptar", "rechazar"]
    configure(monkeypatch, UBER_EATS_PRODUCTION_SINCE=int(time.time()) + 100)
    assert c.get(ROOT + "/pedidos").json()["pedidos"] == []
    assert c.post(PATH, json=form("aceptar", reviewed)).status_code == 403
    assert not pos.provider.writes


@pytest.mark.parametrize("reason", ["moneda", "efectivo", "cantidades", "complementos", "alergia", "cargo", "total"])
def test_sin_aceptar_pedidos_incompletos_o_no_conciliables(pos, reason):
    order = pos.provider.order
    item = order["carts"][0]["items"][0]
    detail = order["payment"]["payment_detail"]
    if reason == "moneda":
        detail["currency_code"] = "USD"
    elif reason == "efectivo":
        detail["cash_amount_due"] = money(500)
    elif reason == "cantidades":
        item["quantity"] = {"amount": 2.5}
    elif reason == "complementos":
        item["selected_modifier_groups"] = [{"id": "extra"}]
    elif reason == "alergia":
        item["customer_request"]["allergy"] = ["alérgeno"]
    elif reason == "cargo":
        detail["fees"] = {"total": money(900)}
    elif reason == "total":
        detail["order_total"] = money(8999)
    reviewed = pos.client.get(PATH).json()
    assert reviewed["alertas"] and reviewed["acciones"] == ["rechazar"]
    assert pos.client.post(PATH, json=form("aceptar", reviewed)).status_code == 409
    assert not pos.provider.writes


def test_venta_fallida_revierte_todo_el_movimiento(pos, monkeypatch):
    from app.services.uber_pos import sales
    c = pos.client
    assert c.post(PATH, json=form("aceptar", c.get(PATH).json())).status_code == 200
    pos.provider.order["state"] = "SUCCEEDED"
    reviewed = c.get(PATH).json()
    def fail(*args, **kwargs):
        raise ValueError("Forzar rollback")
    monkeypatch.setattr(sales, "registrar_evento", fail)
    assert c.post(PATH, json=form("registrar", reviewed)).status_code == 409
    for model in (PagoVenta, Venta, MovimientoInventario):
        assert not pos.db.query(model).count()
    pos.db.expire_all()
    assert pos.box.stock_actual == pos.product.stock_actual == 8
    assert len(pos.provider.writes) == 1


def test_aviso_de_tienda_no_inventa_el_estado_ni_toca_pedidos(pos):
    c = pos.client
    first = c.get(ROOT + "/pedidos").json()
    assert first["aviso_tienda"] is None and first["aviso_menu"] is None
    pos.db.add_all([notice("store.status.changed", resource_id=None),
                    notice("store.menu_refresh_request", resource_id=None),
                    notice("store.deprovisioned", resource_id=None, store_id=str(uuid4()))])
    pos.db.commit()
    with_signal = c.get(ROOT + "/pedidos").json()
    assert with_signal["aviso_tienda"] and with_signal["aviso_menu"]
    assert with_signal["pedidos"] == first["pedidos"] and not pos.provider.calls
    pos.provider.status = {"status": "OFFLINE"}
    assert c.get(ROOT + "/tienda").json()["status"] == "OFFLINE"
    assert not pos.provider.writes
    seen = len(pos.provider.calls)
    pos.db.add(notice("store.deprovisioned", resource_id=None))
    pos.db.commit()
    status = c.get(ROOT + "/estado").json()
    assert status["desvinculada"] and not any(status[k] for k in ("menu","pedidos","ventas","consulta","autorizar"))
    for suffix in ("tienda", "pedidos", "menu"):
        assert c.get(ROOT + "/" + suffix).status_code == 409
    assert len(pos.provider.calls) == seen
