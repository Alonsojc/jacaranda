"""Cliente de producción de destino fijo. Nunca sigue enlaces recibidos en un aviso."""

import json
import re
from threading import Lock
from time import monotonic
from uuid import UUID

import httpx

from app.core.config import settings
from app.services.uber_pos.access import Blocked, Identity, digest, require

CALLBACK = "/uber-eats/oauth/callback"
SITE = "https://web-production-b51486.up.railway.app"
AUTH = "https://auth.uber.com/oauth/v2"
API = "https://api.uber.com"
STORE = "eats.store"
STATUS = "eats.store.status.write"
ORDER = "eats.order"
MERCHANT = "eats.pos_provisioning"
ACTIONS = {"aceptar": "accept", "rechazar": "deny", "cancelar": "cancel", "listo": "ready"}
REASONS = {
    "ITEM_ISSUE": "Producto no disponible",
    "STORE_CLOSED": "Tienda cerrada",
    "POS_NOT_READY": "Punto de venta no disponible",
    "SPECIAL_INSTRUCTIONS": "No se pueden cumplir las instrucciones",
    "TECHNICAL_FAILURE": "Falla técnica",
}

_tokens: dict[str, tuple[str, str, float]] = {}
_token_lock = Lock()


class ProviderError(Blocked):
    def __init__(self, uncertain=False):
        self.uncertain = uncertain
        super().__init__(
            "Sin confirmación de Uber. Revisa el resultado en Uber Eats Orders antes de continuar."
            if uncertain else "Uber no confirmó la consulta. Revisa la conexión y los permisos.", 502
        )


def _client():
    return httpx.Client(timeout=httpx.Timeout(8, connect=4), follow_redirects=False, trust_env=False)


def _read(response: httpx.Response, limit: int, writing: bool) -> dict:
    body = bytearray()
    for part in response.iter_bytes():
        if len(body) + len(part) > limit:
            raise ProviderError(writing)
        body.extend(part)
    if not body and writing and response.status_code in (200, 204):
        return {}
    try:
        result = json.loads(body)
        # Rechazar también secuencias Unicode que el POS no puede presentar completas.
        json.dumps(result, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError):
        raise ProviderError(writing) from None
    if not isinstance(result, dict) or any(key in result for key in ("error", "errors", "error_description")):
        raise ProviderError(writing)
    return result


def _token(client, account, scope, code=None):
    secret = settings.UBER_EATS_PRODUCTION_CLIENT_SECRET.get_secret_value()
    form = {"client_id": account.client, "client_secret": secret}
    if code is not None:
        form.update(grant_type="authorization_code", redirect_uri=SITE + CALLBACK, code=code)
    else:
        form.update(grant_type="client_credentials", scope=scope)
    try:
        with client.stream("POST", AUTH + "/token", data=form) as response:
            if response.status_code != 200:
                raise ProviderError()
            data = _read(response, 65536, False)
    except httpx.HTTPError:
        raise ProviderError() from None
    token, grants, expires = data.get("access_token"), data.get("scope"), data.get("expires_in")
    if (not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,32000}", token)
            or not isinstance(grants, str) or not set(scope.split()) <= set(grants.split())
            or type(expires) is not int or expires <= 0):
        raise ProviderError()
    return token, min(expires, 86400)


def _app_token(client, account, scope):
    key = digest([account.key, settings.UBER_EATS_PRODUCTION_CLIENT_SECRET.get_secret_value()])
    with _token_lock:
        cached = _tokens.get(scope)
        if cached and cached[0] == key and cached[2] > monotonic():
            return cached[1]
        token, ttl = _token(client, account, scope)
        _tokens[scope] = (key, token, monotonic() + ttl - 60)
        return token


def verify_merchant(account: Identity, code: str) -> None:
    """Verificar la cuenta sin conservar credenciales del comercio ni provisionar."""
    require("autorizar", account)
    with _client() as client:
        token, _ = _token(client, account, MERCHANT, code)
        try:
            with client.stream("GET", API + "/v1/eats/stores", headers={"Authorization": "Bearer " + token}) as r:
                if r.status_code != 200:
                    raise ProviderError()
                stores = _read(r, 2**20, False).get("stores")
        except httpx.HTTPError:
            raise ProviderError() from None
    if (not isinstance(stores, list) or len(stores) != 1 or not isinstance(stores[0], dict)
            or stores[0].get("store_id", stores[0].get("id")) != account.store
            or stores[0].get("id", account.store) != account.store):
        raise Blocked("La autorización no corresponde exclusivamente a la sucursal esperada.")


def _call(account, path, scope, *, operation="leer", payload=None, status=200, params=None):
    require(operation, account)
    writing = payload is not None
    if not path.startswith(("/v1/delivery/", "/v1/eats/stores/", "/v2/eats/stores/")) or ".." in path:
        raise Blocked("Ruta de Uber no permitida.")
    if writing and operation not in {"menu", "pedidos"}:
        raise Blocked("Se requiere autorización de escritura.")
    with _client() as client:
        token = _app_token(client, account, scope)
        try:
            with client.stream(
                "POST" if writing else "GET", API + path,
                headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
                params=params, json=payload,
            ) as response:
                if response.status_code == 401:
                    with _token_lock:
                        _tokens.pop(scope, None)
                if response.status_code != status:
                    raise ProviderError(writing and response.status_code not in {400, 401, 403, 404, 422})
                result = _read(response, 2**21, writing)
                # Un acuse no equivale a recibir el aviso de cancelación.
                if writing and ("code" in result or (path.endswith("/cancel") and result)):
                    raise ProviderError(True)
                return result
        except httpx.HTTPError:
            raise ProviderError(writing) from None


def check_manager(account):
    info = _call(account, f"/v1/eats/stores/{account.store}/pos_data", STORE)
    # El campo vigente es integration_enabled. Si llegan campos anteriores,
    # una contradicción siempre detiene la operación.
    if (info.get("store_id") != account.store or info.get("order_manager_client_id") != account.client
            or info.get("integration_enabled") is not True or info.get("pos_integration_enabled", True) is not True
            or info.get("is_order_manager_pending", False) is not False
            or info.get("require_manual_acceptance", False) is not False):
        raise Blocked("Uber no confirmó a Jacaranda POS como responsable de esta tienda. Revisa Uber Eats Orders.")
    if info.get("order_release_enabled") is not False:
        raise Blocked("Confirma en Uber Eats Orders cuándo se puede preparar. Caja no admite liberación diferida.")


def order(account, order_id: str) -> dict:
    data = _call(account, f"/v1/delivery/order/{UUID(order_id)}", ORDER, params={"expand": "carts,payment"})
    result = data.get("order")
    if (not isinstance(result, dict) or result.get("id") != order_id or not isinstance(result.get("store"), dict)
            or result["store"].get("id") != account.store):
        raise ProviderError()
    return result


def send_order(account, order_id: str, action: str, request_id: str, reason: str | None):
    if action in {"rechazar", "cancelar"}:
        if reason not in REASONS:
            raise Blocked("Elige un motivo específico.", 422)
        payload = {"deny_reason" if action == "rechazar" else "cancellation_reason": {
            "type": reason, "info": REASONS[reason],
        }}
    elif action == "aceptar":
        payload = {"external_reference_id": "jacaranda-" + str(UUID(request_id))}
    elif action == "listo":
        payload = {}
    else:
        raise Blocked("Acción de pedido desconocida.")
    _call(account, f"/v1/delivery/order/{UUID(order_id)}/{ACTIONS[action]}", ORDER, operation="pedidos", payload=payload)


def menu(account) -> dict:
    return _call(account, f"/v2/eats/stores/{account.store}/menus", STORE)


def item_path(item_id: str):
    if not re.fullmatch(r"[0-9a-zA-Z_-]{1,160}", item_id):
        raise Blocked("Identificador de menú no compatible.", 422)
    return "/items/" + item_id


def update_item(account, item_id, payload):
    _call(account, f"/v2/eats/stores/{account.store}/menus" + item_path(item_id), STORE,
          operation="menu", payload=payload, status=204)


def status(account) -> dict:
    data = _call(account, f"/v1/delivery/store/{account.store}/status", STORE)
    if data.get("status") not in ("ONLINE", "OFFLINE") or data.get("store_id", account.store) != account.store:
        raise ProviderError()
    until = data.get("is_offline_until")
    if until is not None and (not isinstance(until, str) or len(until) > 48):
        raise ProviderError()
    return {"status": data["status"], "until": until}


def change_status(account, payload):
    _call(account, f"/v1/delivery/store/{account.store}/update-store-status", STATUS, operation="menu", payload=payload)
