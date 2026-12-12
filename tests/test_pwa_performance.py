"""Tests para Sprint 8: PWA, cache seguro y estabilidad movil."""

import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read_text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def segment_between(text: str, start: str, end: str) -> str:
    start_idx = text.index(start)
    end_idx = text.index(end, start_idx)
    return text[start_idx:end_idx]


def test_api_responses_are_not_cached(client, auth_headers):
    response = client.get("/api/v1/auth/me", headers=auth_headers)

    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"].lower()
    assert response.headers["pragma"] == "no-cache"


def test_cors_allows_legacy_no_store_request_headers(client):
    response = client.options(
        "/api/v1/auth/me",
        headers={
            "Origin": "https://alonsojc.github.io",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": (
                "authorization,content-type,cache-control,pragma"
            ),
        },
    )

    assert response.status_code == 200
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed
    assert "content-type" in allowed
    assert "cache-control" in allowed
    assert "pragma" in allowed


def test_offline_build_matches_the_page_and_every_versioned_asset():
    html = read_text("docs/index.html")
    sw = read_text("docs/sw.js")
    build, = re.findall(r"var APP_BUILD = '(jacaranda-v\d+)'", html)
    assert f"const CACHE_NAME = '{build}'" in sw
    assets = set(re.findall(r'(?:src|href)="([^"]+\.(?:css|js)\?v=jacaranda-v\d+)"', html))
    assert assets and all(asset.endswith("?v=" + build) for asset in assets)
    assert assets == set(re.findall(r"'\./([^']+\.(?:css|js)\?v=[^']+)'", sw))


def test_service_worker_never_caches_authenticated_api_data():
    sw = read_text("docs/sw.js")

    assert "request.headers.has('Authorization')" in sw
    assert "offlineApiResponse" in sw
    assert "'Cache-Control': 'no-store'" in sw
    assert "fetch(event.request, {cache: 'no-store'})" in sw
    assert "Promise.all(STATIC_ASSETS.map" in sw
    assert "fetchStaticBounded(asset)" in sw
    assert "client.navigate(client.url)" not in sw


def test_frontend_api_cache_is_short_lived_and_not_persistent():
    html = read_text("docs/index.html")

    assert "function apiGetCacheTtl(path)" in html
    assert "if (clean === '/inventario/productos') return 45000" in html
    assert "if (clean === '/pedidos/reservas') return 15000" in html
    assert "function guardarCacheLocalJson" in html
    assert "function leerCacheLocalJson" in html
    assert "cache: 'no-store'" in html
    assert "function leerRespuestaJson" in html
    assert "localStorage.setItem('jacaranda_prods_cache'" not in html


def test_frontend_no_store_does_not_add_disallowed_cors_headers():
    html = read_text("docs/index.html")
    api_segment = segment_between(html, "function api(method, path", "function apiPublic")
    public_segment = segment_between(html, "function apiPublic", "function codigoTarjetaDesdeTexto")

    assert "cache: 'no-store'" in api_segment
    assert "'Cache-Control':'no-store'" not in api_segment
    assert "'Pragma':'no-cache'" not in api_segment
    assert "'Cache-Control':'no-store'" not in public_segment
    assert "'Pragma':'no-cache'" not in public_segment


def test_frontend_keeps_session_during_temporary_server_errors():
    html = read_text("docs/index.html")
    api_segment = segment_between(html, "function api(method, path", "function apiPublic")
    refresh_segment = segment_between(html, "function refreshAccessToken()", "function filenameFromDisposition")

    assert "function esErrorTemporal" in html
    assert "function marcarApiTemporalmenteNoDisponible" in html
    assert "Mantengo tu sesi" in html
    assert "expirarSesion();" in api_segment
    assert "if (r.status === 401)" in api_segment
    assert "marcarApiTemporalmenteNoDisponible(netErr, opciones)" in api_segment
    assert "marcarApiTemporalmenteNoDisponible(timeoutErr, opciones)" in api_segment
    assert "var versionSesionRefresh = _versionSesion" in refresh_segment
    assert "var refreshTokenSolicitado = REFRESH_TOKEN" in refresh_segment
    assert "function sesionRefreshSigueActiva()" in refresh_segment
    assert "localStorage.getItem('jacaranda_refresh_token')" in refresh_segment
    assert "refreshCompartido === refreshTokenSolicitado" in refresh_segment
    assert "return conBloqueoColasVentas(function(exigirBloqueoVigente)" in refresh_segment
    assert "}, 30000)" in refresh_segment
    assert refresh_segment.index("if (!sesionRefreshSigueActiva())") < refresh_segment.index("expirarSesion()")


def test_dashboard_uses_seven_day_ticket_average_without_global_offline_alert():
    html = read_text("docs/index.html")
    spark_segment = segment_between(html, "function cargarSparklines()", "var _dashAlertas")
    dash_segment = segment_between(html, "function dashGet(path)", "function deferDashboard")

    assert "var ultimos7 = dias.slice(-7)" in spark_segment
    assert "if (tickets7 > 0)" in spark_segment
    assert "total7 / tickets7" in spark_segment
    assert "api('GET', path, null, false, null, null, {silenciosa: true})" in dash_segment


def test_offline_sales_queue_keeps_failures_and_avoids_background_auth_tokens():
    html = read_text("docs/index.html")
    sync_segment = segment_between(
        html,
        "function sincronizarVentas",
        "function recuperarVentasIndexedDB",
    )
    queue_merge_segment = segment_between(
        html,
        "function claveVentaPendienteCompartida",
        "function sincronizarVentas",
    )
    queue_lock_segment = segment_between(
        html,
        "var VENTAS_QUEUE_LOCK_NAME",
        "function payloadVentaPendiente",
    )
    sale_segment = segment_between(
        html,
        "function procesarVenta()",
        "function esperarPagoClip",
    )
    payload_segment = segment_between(
        html,
        "function payloadVentaPendiente",
        "function sincronizarVentas",
    )
    recovery_segment = segment_between(
        html,
        "function recuperarVentasIndexedDB",
        "recuperarVentasIndexedDB();",
    )
    review_segment = segment_between(
        html,
        "async function revisarSiguienteVentaLegacy",
        "function sincronizarVentas",
    )
    review_mutation_segment = segment_between(
        html,
        "function quitarRevisionVentaCompartida",
        "async function revisarSiguienteVentaLegacy",
    )
    quarantine_segment = segment_between(
        html,
        "function moverVentasLocalesLegacyARevision",
        "function claveIdempotenciaVentaLegacy",
    )
    sw = read_text("docs/sw.js")
    logout_segment = segment_between(html, "function expirarSesion()", "async function confirmarCerrarSesion")
    logout_confirmation_segment = segment_between(
        html,
        "async function confirmarCerrarSesion",
        "// ─── Gestión de usuarios",
    )
    login_segment = segment_between(html, "function login(email, pass)", "function togglePassword")
    session_tasks_segment = segment_between(
        html,
        "function invalidarTareasSesion()",
        "function moduloDesactivado",
    )

    assert "fallidas.push(venta)" in sync_segment
    assert "fusionarVentasPendientesCompartidas(pending, fallidasAGuardar)" in sync_segment
    assert "revision: crearRevisionVentaRechazada(venta, e)" in sync_segment
    assert "ventaOriginal: venta" in sync_segment
    assert "esErrorVentaNoReintentable(e)" in sync_segment
    assert "requieren revisi\\u00f3n" in sync_segment
    assert "leerVentasPendientesLocal()" in queue_merge_segment
    assert "procesadasPorClave" in queue_merge_segment
    assert "fallidasPorClave" in queue_merge_segment
    assert "var sesionSync = _versionSesion" in sync_segment
    assert "var tokenSesionSync = TOKEN" in sync_segment
    assert "var propietarioSesionSync = usuarioIdDesdeTokenVentas(tokenSesionSync)" in sync_segment
    assert "ventaPendienteProtegidaPara(venta, propietarioSesionSync)" in sync_segment
    assert "function sesionCambioDuranteSync()" in sync_segment
    assert "sesionColasVigente(sesionSync, tokenSesionSync)" in sync_segment
    assert "if (sesionCancelada || sesionCambioDuranteSync()) return" in sync_segment
    assert ", false, null, sesionSync)" in sync_segment
    assert "guardarVentasPendientesLocal()" in sync_segment
    assert "var versionSesionVenta = _versionSesion" in sale_segment
    assert "var tokenSesionVenta = TOKEN" in sale_segment
    assert "function sesionVentaSigueActiva()" in sale_segment
    assert "api('POST', '/punto-de-venta/ventas', body, false, null, versionSesionVenta)" in sale_segment
    assert (
        "api('POST', '/pagos/clip/pinpad', {venta_id: venta.id}, false, null, versionSesionVenta)"
        in sale_segment
    )
    assert "esperarPagoClip(venta.id, null, versionSesionVenta, tokenSesionVenta)" in sale_segment
    assert "agregarVentaPendienteCompartida(body, versionSesionVenta, tokenSesionVenta).then" in sale_segment
    assert "navigator.locks.request" in queue_lock_segment
    assert "function conBloqueoLocalColasVentas" in queue_lock_segment
    assert "renovacion = setInterval(function()" in queue_lock_segment
    assert "if (renovacion) clearInterval(renovacion)" in queue_lock_segment
    assert "actual.expiresAt <= Date.now()" in queue_lock_segment
    assert "if (!bloqueoSigueVigente()) return false" in queue_lock_segment
    assert "return tarea(exigirBloqueoVigente)" in queue_lock_segment
    assert "function agregarVentaPendienteCompartida" in queue_lock_segment
    assert "function sesionColasVigente" in queue_lock_segment
    assert "exigirSesionColasVigente(versionSesion, tokenSesion)" in queue_lock_segment
    assert "var propietarioVenta = usuarioIdDesdeTokenVentas(tokenSesion)" in queue_lock_segment
    assert "propietarioCola && propietarioCola !== propietarioVenta" in queue_lock_segment
    assert "_queue_version: VENTAS_QUEUE_ROW_VERSION" in queue_lock_segment
    assert "_queue_owner: propietarioVenta" in queue_lock_segment
    assert queue_lock_segment.index("_ventasPendientes = leerVentasPendientesLocal()") < queue_lock_segment.index(
        "_ventasPendientes.push(ventaProtegida)"
    )
    assert queue_lock_segment.index("_ventasPendientes.push(ventaProtegida)") < queue_lock_segment.index(
        "guardarVentasPendientesLocal()"
    )
    assert "window.addEventListener('storage'" in queue_lock_segment
    assert "e.key === 'jacaranda_user'" in queue_lock_segment
    assert "e.key === 'jacaranda_token'" in queue_lock_segment
    assert "var cambioIdentidadCompartida" in queue_lock_segment
    assert "var cambioIdentidadToken" in queue_lock_segment
    assert "usuarioIdDesdeTokenVentas(TOKEN)" in queue_lock_segment
    assert "usuarioIdDesdeTokenVentas(tokenCompartido)" in queue_lock_segment
    assert "cambioIdentidadCompartida || cambioIdentidadToken" in queue_lock_segment
    assert "programarRecargaSesionCompartida()" in queue_lock_segment
    assert "invalidarTareasSesion()" in queue_lock_segment
    assert "window.location.reload()" in queue_lock_segment
    assert "body.referencia_pago = venta.referencia_pago" in payload_segment
    assert "localStorage.removeItem('jacaranda_ventas_pendientes')" not in sync_segment
    assert "function guardarVentaIndexedDB" not in html
    assert "sync-ventas" not in html
    assert "sync-ventas" not in sw
    assert "syncOfflineVentas" not in sw
    assert "Authorization" not in recovery_segment
    assert "item.headers" not in recovery_segment
    assert "_ventasLegacyRevision.push" in recovery_segment
    assert "ventaLimpia = payloadVentaPendiente(venta)" in recovery_segment
    assert "db.transaction('pending-sales', 'readwrite')" in recovery_segment
    assert "var versionSesionMigracion = _versionSesion" in recovery_segment
    assert "var tokenSesionMigracion = TOKEN" in recovery_segment
    assert "function sesionCambioDuranteMigracion()" in recovery_segment
    assert "_recuperacionVentasPromise = conBloqueoColasVentas(function(exigirBloqueoVigente)" in recovery_segment
    assert "function bloqueoMigracionSigueVigente()" in recovery_segment
    assert "function abortarSiPerdioBloqueo(tx)" in recovery_segment
    assert recovery_segment.count("abortarSiPerdioBloqueo(tx)") >= 5
    assert "exigirSesionColasVigente(versionSesionMigracion, tokenSesionMigracion)" in recovery_segment
    assert "emparejarVentasLegacyIndexedDB(registros)" in recovery_segment
    assert "var localesSinPropietario = !propietarioMigracion" in recovery_segment
    assert "asegurarPropietarioColasVentas(true, identidadActualColasVentas())" in recovery_segment
    assert "moverVentasLocalesLegacyARevision(localesSinPropietario)" in recovery_segment
    assert "propietario_desconocido: true" in recovery_segment
    assert "var idempotenciaIndexed = ventaLimpia && ventaLimpia.idempotency_key" in recovery_segment
    assert "existentes[idempotenciaIndexed] || legacyIdempotencias[idempotenciaIndexed]" in recovery_segment
    assert "_ventasPendientes.push(ventaLimpia)" not in recovery_segment
    assert "_ventasPendientes = fusionarVentasPendientesCompartidas([], [])" in recovery_segment
    assert "_ventasLegacyRevision = fusionarVentasLegacyCompartidas(legacyAgregadas)" in recovery_segment
    assert "marcarRevisionesNoProtegidas(propietarioMigracion)" in recovery_segment
    assert recovery_segment.index("fusionarVentasPendientesCompartidas([], [])") < recovery_segment.index(
        "var ventasGuardadas = guardarVentasPendientesLocal()"
    )
    assert "if (!completa) revertirVentasMigradas()" in recovery_segment
    assert "if (sesionCambioDuranteMigracion())" in recovery_segment
    assert "store.clear()" in recovery_segment
    assert "indexedDB.deleteDatabase('jacaranda-offline')" not in recovery_segment
    assert "if (!ventasGuardadas || !legacyGuardadas)" in recovery_segment
    assert "tx.abort()" in recovery_segment
    assert "tx.onabort = function() { finalizarMigracion(false); }" in recovery_segment
    assert "claveIdempotenciaVentaLegacy(itemActual)" in review_mutation_segment
    assert (
        "itemActual.propietario_desconocido || "
        "!revisionVentaProtegidaPara(itemActual, propietarioRecuperacion)"
        in review_mutation_segment
    )
    assert "_queue_owner: propietarioRecuperacion" in review_mutation_segment
    assert "confirmarAccion({" in review_segment
    assert "item.tipo === 'rechazada'" in review_segment
    assert "Venta no aceptada" in review_segment
    assert "S\\u00ed, ya aparece" in review_segment
    assert "await recuperarVentaLegacyCompartida(itemKeyRevision, versionSesionRevision, tokenSesionRevision)" in review_segment
    assert "if (item.propietario_desconocido)" in review_segment
    assert "Por seguridad no se enviará automáticamente" in review_segment
    assert review_segment.count(
        "await quitarRevisionVentaCompartida(itemKeyRevision, versionSesionRevision, tokenSesionRevision)"
    ) == 4
    assert review_mutation_segment.count(
        "return conBloqueoColasVentas(function(exigirBloqueoVigente)"
    ) == 2
    quitar_segment = segment_between(
        review_mutation_segment,
        "function quitarRevisionVentaCompartida",
        "function recuperarVentaLegacyCompartida",
    )
    assert quitar_segment.index("_ventasPendientes = leerVentasPendientesLocal()") < quitar_segment.index(
        "_ventasLegacyRevision = leerVentasLegacyRevision()"
    )
    assert "_ventasPendientes = leerVentasPendientesLocal()" in review_mutation_segment
    assert "_ventasLegacyRevision = leerVentasLegacyRevision()" in review_mutation_segment
    assert "guardarVentasPendientesLocal()" in review_mutation_segment
    assert "guardarVentasLegacyRevision()" in review_mutation_segment
    assert review_mutation_segment.index("guardarVentasPendientesLocal()") < review_mutation_segment.rindex(
        "guardarVentasLegacyRevision()"
    )
    assert "var versionSesionRevision = _versionSesion" in review_segment
    assert "var tokenSesionRevision = TOKEN" in review_segment
    assert review_segment.count("if (!revisionLegacySigueActiva()) return") == 5
    assert review_segment.count("if (!await recargarColasVentasCompartidas()) return") == 5
    assert "return conBloqueoColasVentas(function(exigirBloqueoVigente)" in quarantine_segment
    assert "exigirSesionColasVigente(versionSesionCuarentena, tokenSesionCuarentena)" in quarantine_segment
    assert quarantine_segment.index("_ventasPendientes = leerVentasPendientesLocal()") < quarantine_segment.index(
        "var movidas = moverVentasLocalesLegacyARevision(propietarioDesconocido)"
    )
    assert quarantine_segment.index("var movidas = moverVentasLocalesLegacyARevision(propietarioDesconocido)") < quarantine_segment.index(
        "guardarVentasLegacyRevision()"
    )
    assert "cuarentenarVentasLocalesLegacyCompartida().then" in sync_segment
    assert "marcarRevisionesNoProtegidas(propietarioSesionSync)" in sync_segment
    assert sync_segment.index("_ventasLegacyRevision = leerVentasLegacyRevision()") < sync_segment.index(
        "rechazadas.forEach(function(rechazo)"
    )
    assert "_ventasLegacyRevision = fusionarVentasLegacyCompartidas()" not in sync_segment
    assert "var total = _ventasPendientes.length + _ventasLegacyRevision.length" in html
    assert "total === 1 ? 'venta pendiente' : 'ventas pendientes'" in html
    assert 'onclick="accionVentasPendientes()"' in html
    assert "function leerVentasPendientesLocal" in html
    assert "function moverVentasLocalesLegacyARevision(propietarioDesconocido)" in html
    assert "moverVentasLocalesLegacyARevision(propietarioDesconocido);" in html
    assert "function ventaPendienteProtegidaPara(venta, propietario)" in html
    assert "Number(venta._queue_version) === VENTAS_QUEUE_ROW_VERSION" in html
    assert (
        "normalizarIdentidadVentas(venta._queue_owner) === normalizarIdentidadVentas(propietario)"
        in html
    )
    assert "if (!propietarioDesconocido && protegidaParaSesion && valida && venta.idempotency_key)" in html
    assert "if (propietarioDesconocido || !protegidaParaSesion) revision.propietario_desconocido = true" in html
    assert "rechazadasPorIdempotencia[venta.idempotency_key]" in html
    assert "_ventasLegacyRevision = leerVentasLegacyRevision()" in sync_segment
    assert "fallidasAGuardar.push(rechazo.ventaOriginal)" in sync_segment
    assert "_apiGetCache = {}" in logout_segment
    assert "invalidarTareasSesion()" in logout_segment
    assert "resolverConfirmacion(false)" in logout_segment
    assert "resolverEntrada(false)" in logout_segment
    assert "cancelarAdminAuth()" in logout_segment
    assert "invalidarTareasSesion()" in login_segment
    assert login_segment.count("verificarPropietarioColasVentas(d.access_token)") == 2
    assert "if (!leerPropietarioColasVentas()) _indexedDBSinPropietarioAlCargar = true" in login_segment
    assert "return conBloqueoColasVentas(function(exigirBloqueoVigente)" in login_segment
    assert login_segment.rindex("verificarPropietarioColasVentas(d.access_token)") > login_segment.index(
        "return conBloqueoColasVentas(function(exigirBloqueoVigente)"
    )
    assert login_segment.rindex("verificarPropietarioColasVentas(d.access_token)") < login_segment.index(
        "invalidarTareasSesion()"
    )
    assert "}, 30000)" in login_segment
    assert "_versionSesion++" in session_tasks_segment
    assert "tx.abort()" in session_tasks_segment
    assert "_ventasLegacyRevision = []" in logout_segment
    assert "var preservarVentasPendientes" in logout_segment
    assert "var tokenSesionCierre = TOKEN" in logout_segment
    assert "var refreshSesionCierre = REFRESH_TOKEN" in logout_segment
    assert "function credencialesCompartidasSiguenSiendoSesion()" in logout_segment
    assert "if (!credencialesCompartidasSiguenSiendoSesion()) return false" in logout_segment
    cleanup_segment = segment_between(
        logout_segment,
        "function limpiarSesionConBloqueo(exigirBloqueoVigente)",
        "var limpiezaSesionCompartida",
    )
    assert "(exigirBloqueoVigente || exigirBloqueoCierre)()" in cleanup_segment
    assert cleanup_segment.index("if (!credencialesCompartidasSiguenSiendoSesion()) return false") < cleanup_segment.index(
        "limpiarClavesSesionCompartida()"
    )
    assert "clearPosDraft()" in logout_segment
    assert "limpiezaSesionCompartida.then(function(limpiada)" in logout_segment
    assert "if (!limpiada)" in logout_segment
    assert "programarRecargaSesionCompartida()" in logout_segment
    assert "asegurarPropietarioColasVentas(true, propietarioVentasSesion)" in logout_segment
    assert "clearSensitiveCachesPreservingSales" in logout_segment
    assert "PENDING_SALES_OWNER_MISMATCH" in html
    assert "conBloqueoColasVentas(function(exigirBloqueoVigente)" in logout_segment
    assert "var exigirColasVacias" in logout_segment
    assert "var bloqueoColasAdquirido" in logout_segment
    assert "return conBloqueoColasVentas(function(exigirBloqueoVigente)" in logout_segment
    assert "_ventasPendientes = leerVentasPendientesLocal()" in logout_segment
    assert "_ventasLegacyRevision = leerVentasLegacyRevision()" in logout_segment
    assert "return {cerrada: false, ventasPendientes: ventasDetectadas, pedidosPendientes: pedidosDetectados}" in logout_segment
    assert "exigirBloqueoVigente: exigirBloqueoVigente" in logout_segment
    assert logout_segment.index("if (!preservarVentasPendientes && exigirColasVacias") < logout_segment.index(
        "invalidarTareasSesion()"
    )
    assert "localStorage.removeItem('jacaranda_ventas_pendientes')" in logout_segment
    assert logout_segment.index("localStorage.removeItem('jacaranda_ventas_pendientes')") < logout_segment.index(
        "localStorage.removeItem('jacaranda_token')"
    )
    assert "{type: 'CLEAR_AUTH_DATA'}" in logout_segment
    assert "await recargarColasVentasCompartidas()" in logout_confirmation_segment
    assert "await recuperarVentasIndexedDB()" in logout_confirmation_segment
    assert "!_ultimaRecuperacionVentasCompleta" in logout_confirmation_segment
    assert "var ventasSinCerrar = _ventasPendientes.length + _ventasLegacyRevision.length" in logout_confirmation_segment
    assert "Hay ventas pendientes" in logout_confirmation_segment
    assert "cerrarSesion({exigirColasVacias: true})" in logout_confirmation_segment
    assert "if (resultadoCierre && !resultadoCierre.cerrada)" in logout_confirmation_segment


def test_offline_sale_retry_never_crosses_into_a_new_session():
    html = read_text("docs/index.html")
    api_segment = segment_between(html, "function api(method, path", "function apiPublic")
    sync_segment = segment_between(
        html,
        "function sincronizarVentas",
        "function recuperarVentasIndexedDB",
    )
    sale_segment = segment_between(html, "function procesarVenta()", "function esperarPagoClip")
    clip_segment = segment_between(html, "function esperarPagoClip", "function actualizarBannerOffline")

    assert "versionSesionEsperada" in api_segment
    assert "var versionSesionSolicitud = versionSesionEsperada == null ? _versionSesion : versionSesionEsperada" in api_segment
    assert "function sesionSolicitudSigueActiva()" in api_segment
    assert "errorSesionSolicitudCambiada()" in api_segment
    assert "api(method, path, body, true, extraHeaders, versionSesionSolicitud, opciones)" in api_segment
    assert "dedupeKey = versionSesionSolicitud + ':' + path" in api_segment
    assert api_segment.index("if (!sesionSolicitudSigueActiva())") < api_segment.index(
        "refreshAccessToken()"
    )
    assert api_segment.count("if (!sesionSolicitudSigueActiva())") >= 4
    assert ", false, null, sesionSync)" in sync_segment
    assert "function sesionVentaSigueActiva()" in sale_segment
    assert "body, false, null, versionSesionVenta)" in sale_segment
    assert "{venta_id: venta.id}, false, null, versionSesionVenta)" in sale_segment
    assert "if (!sesionVentaSigueActiva()) return" in sale_segment
    assert "function esperarPagoClip(ventaId, intentos, versionSesionPago, tokenSesionPago)" in clip_segment
    assert "function sesionPagoSigueActiva()" in clip_segment
    assert clip_segment.count("false, null, versionSesionPago)") == 2
    assert clip_segment.count(
        "esperarPagoClip(ventaId, intentos - 1, versionSesionPago, tokenSesionPago)"
    ) == 2


def test_authenticated_downloads_and_api_cache_are_invalidated_with_the_session():
    html = read_text("docs/index.html")
    download_segment = segment_between(
        html,
        "function descargarArchivoAutenticado",
        "function login(email, pass)",
    )
    session_tasks_segment = segment_between(
        html,
        "function invalidarTareasSesion()",
        "function moduloDesactivado",
    )

    assert "versionSesionDescarga" in download_segment
    assert "function sesionDescargaSigueActiva()" in download_segment
    assert "'Authorization': 'Bearer ' + tokenDescarga" in download_segment
    assert "true, versionSesionDescarga)" in download_segment
    assert "if (!sesionDescargaSigueActiva()) return false" in download_segment
    assert "_apiGetCache = {}" in session_tasks_segment
    assert "_apiGetInFlight = {}" in session_tasks_segment


def test_logout_revokes_push_without_reusing_a_new_session():
    html = read_text("docs/index.html")
    revoke_segment = segment_between(
        html,
        "function revocarFCMPushActual()",
        "// Periodic check for urgent alerts",
    )
    logout_segment = segment_between(
        html,
        "function cerrarSesion(opciones)",
        "async function confirmarCerrarSesion",
    )

    assert "var tokenSesionPush = TOKEN" in revoke_segment
    assert "'Authorization': 'Bearer ' + tokenSesionPush" in revoke_segment
    assert "refreshAccessToken" not in revoke_segment
    assert "localStorage.removeItem(FCM_TOKEN_KEY)" not in revoke_segment
    shared_cleanup_segment = segment_between(
        logout_segment,
        "function limpiarClavesSesionCompartida()",
        "function limpiarSesionConBloqueo(exigirBloqueoVigente)",
    )
    locked_cleanup_segment = segment_between(
        logout_segment,
        "function limpiarSesionConBloqueo(exigirBloqueoVigente)",
        "var limpiezaSesionCompartida",
    )
    assert "localStorage.removeItem(FCM_TOKEN_KEY)" in shared_cleanup_segment
    assert locked_cleanup_segment.index("if (!credencialesCompartidasSiguenSiendoSesion()) return false") < locked_cleanup_segment.index(
        "limpiarClavesSesionCompartida()"
    )


def test_expired_session_preserves_account_bound_sales():
    html = read_text("docs/index.html")
    core = read_text("docs/js/jacaranda-core.js")
    expiry_segment = segment_between(
        html,
        "function expirarSesion()",
        "async function confirmarCerrarSesion",
    )
    login_segment = segment_between(html, "function login(email, pass)", "function togglePassword")

    assert html.count("expirarSesion();") == 3
    assert "preservarVentasPendientes: true" in expiry_segment
    assert "if (!preservarVentasPendientes)" in expiry_segment
    assert "asegurarPropietarioColasVentas(true, propietarioVentasSesion)" in expiry_segment
    assert "verificarPropietarioColasVentas(d.access_token)" in login_segment
    assert "PENDING_SALES_OWNER_MISMATCH" in html
    assert "clearSensitiveCachesPreservingSales" in expiry_segment
    assert "return clearSensitiveCaches({preserveSales: true})" in core
    assert "if (!preserveSales && window.indexedDB" in core


def test_fallback_sales_lock_never_revives_an_expired_lease():
    html = read_text("docs/index.html")
    lock_source = segment_between(
        html,
        "var VENTAS_QUEUE_LOCK_NAME",
        "function conBloqueoColasVentas",
    )
    script = f"""
const vm = require('vm');
let now = 1000;
let tokenSequence = 0;
const values = new Map();
const intervals = [];
const localStorage = {{
  get length() {{ return values.size; }},
  key(index) {{ return Array.from(values.keys())[index] || null; }},
  getItem(key) {{ return values.has(key) ? values.get(key) : null; }},
  setItem(key, value) {{ values.set(key, String(value)); }},
  removeItem(key) {{ values.delete(key); }}
}};
const FakeDate = Date;
FakeDate.now = () => now;
const context = {{
  Promise,
  JSON,
  Date: FakeDate,
  localStorage,
  setTimeout,
  setInterval(callback) {{ intervals.push(callback); return intervals.length; }},
  clearInterval() {{}},
  nuevaClaveIdempotencia() {{ tokenSequence += 1; return 'token-' + tokenSequence; }}
}};
vm.createContext(context);
vm.runInContext({json.dumps(lock_source)}, context);

(async () => {{
  let continueTask;
  let signalStarted;
  let mutated = false;
  const started = new Promise(resolve => {{ signalStarted = resolve; }});
  const running = context.conBloqueoLocalColasVentas(function(assertLease) {{
    signalStarted();
    return new Promise((resolve, reject) => {{
      continueTask = function() {{
        try {{
          assertLease();
          mutated = true;
          resolve();
        }} catch (error) {{
          reject(error);
        }}
      }};
    }});
  }}, 1000);

  await started;
  now += 16001;
  context.contendientesBloqueoVentas();
  localStorage.setItem(context.VENTAS_QUEUE_LOCK_PREFIX + 'other', JSON.stringify({{
    token: 'other',
    ticket: now,
    expiresAt: now + 15000
  }}));
  intervals[0]();
  if (localStorage.getItem(context.VENTAS_QUEUE_LOCK_PREFIX + 'token-1')) {{
    throw new Error('The expired lease was recreated');
  }}

  continueTask();
  let rejected = false;
  try {{ await running; }} catch (error) {{ rejected = true; }}
  if (!rejected || mutated) throw new Error('A stale task mutated after losing its lease');
}})().catch(error => {{
  console.error(error.stack || error);
  process.exitCode = 1;
}});
"""

    result = subprocess.run(
        ["node", "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_unmatched_legacy_indexeddb_sales_stay_in_manual_quarantine():
    html = read_text("docs/index.html")
    owner_segment = segment_between(
        html,
        "function hayColasVentasConPropietario",
        "function verificarPropietarioColasVentas",
    )
    recovery_segment = segment_between(
        html,
        "function recuperarVentasIndexedDB",
        "recuperarVentasIndexedDB();",
    )
    review_segment = segment_between(
        html,
        "function recuperarVentaLegacyCompartida",
        "function sincronizarVentas",
    )

    assert "return !(item && item.propietario_desconocido)" in owner_segment
    assert "if (!forzar && !hayColasVentasConPropietario()) return true" in owner_segment
    assert "var _indexedDBSinPropietarioAlCargar = !leerPropietarioColasVentas() && !identidadActualColasVentas()" in html
    assert "var localesSinPropietario = !propietarioMigracion" in recovery_segment
    assert "moverVentasLocalesLegacyARevision(localesSinPropietario)" in recovery_segment
    assert "var idempotenciaIndexed = ventaLimpia && ventaLimpia.idempotency_key" in recovery_segment
    assert "_ventasPendientes.push(ventaLimpia)" not in recovery_segment
    assert "propietario_desconocido: true" in recovery_segment
    assert "!revisionVentaProtegidaPara(itemActual, propietarioRecuperacion)" in review_segment
    assert review_segment.index("if (item.propietario_desconocido)") < review_segment.index(
        "if (item.tipo === 'rechazada')"
    )
    assert "no se enviará automáticamente" in review_segment


def test_preupgrade_localstorage_sales_are_not_submitted_by_a_new_cashier():
    html = read_text("docs/index.html")
    queue_segment = segment_between(
        html,
        "function agregarVentaPendienteCompartida",
        "window.addEventListener('storage'",
    )
    quarantine_segment = segment_between(
        html,
        "function moverVentasLocalesLegacyARevision",
        "function claveIdempotenciaVentaLegacy",
    )
    sync_segment = segment_between(
        html,
        "function sincronizarVentasPreparadas",
        "function recuperarVentasIndexedDB",
    )
    payload_segment = segment_between(
        html,
        "function payloadVentaPendiente",
        "function ventaPendienteProtegidaPara",
    )

    assert "var VENTAS_QUEUE_ROW_VERSION = 1" in html
    assert "_queue_version: VENTAS_QUEUE_ROW_VERSION" in queue_segment
    assert "_queue_owner: propietarioVenta" in queue_segment
    assert "ventaPendienteProtegidaPara(venta, propietarioSesionSync)" in sync_segment
    assert "!protegidaParaSesion" in quarantine_segment
    assert "revision.propietario_desconocido = true" in quarantine_segment
    assert "_queue_owner" not in payload_segment
    assert "_queue_version" not in payload_segment


def test_preupgrade_review_rows_cannot_be_recovered_by_a_new_cashier():
    html = read_text("docs/index.html")
    rejected_segment = segment_between(
        html,
        "function crearRevisionVentaRechazada",
        "function huellaVentaLegacy",
    )
    quarantine_segment = segment_between(
        html,
        "function marcarRevisionesNoProtegidas",
        "function claveIdempotenciaVentaLegacy",
    )
    recovery_segment = segment_between(
        html,
        "function recuperarVentaLegacyCompartida",
        "async function revisarSiguienteVentaLegacy",
    )

    assert "function revisionVentaProtegidaPara(item, propietario)" in html
    assert "revision._queue_version = VENTAS_QUEUE_ROW_VERSION" in rejected_segment
    assert "revision._queue_owner = propietarioRevision" in rejected_segment
    assert "revision.propietario_desconocido = true" in rejected_segment
    assert "marcarRevisionesNoProtegidas(propietarioActual)" in quarantine_segment
    assert "revisionVentaProtegidaPara(item, propietario)" in quarantine_segment
    assert "var propietarioRecuperacion = usuarioIdDesdeTokenVentas(tokenSesion)" in recovery_segment
    assert "!revisionVentaProtegidaPara(itemActual, propietarioRecuperacion)" in recovery_segment
    assert "{propietario_desconocido: true}" in recovery_segment
    assert "propietarioCola && propietarioCola !== propietarioRecuperacion" in recovery_segment
    assert "asegurarPropietarioColasVentas(true, propietarioRecuperacion)" in recovery_segment
    assert recovery_segment.index("!revisionVentaProtegidaPara(itemActual, propietarioRecuperacion)") < recovery_segment.index(
        "_ventasPendientes.push(ventaRecuperada)"
    )


def test_sync_does_not_restore_a_review_removed_by_another_window():
    html = read_text("docs/index.html")
    merge_segment = segment_between(
        html,
        "function fusionarVentasLegacyCompartidas",
        "function sincronizarVentas",
    )
    sync_segment = segment_between(
        html,
        "function sincronizarVentasPreparadas",
        "function recuperarVentasIndexedDB",
    )
    migration_segment = segment_between(
        html,
        "function recuperarVentasIndexedDB",
        "recuperarVentasIndexedDB();",
    )

    assert "leerVentasLegacyRevision().concat(nuevas || [])" in merge_segment
    assert "_ventasLegacyRevision.concat(leerVentasLegacyRevision())" not in merge_segment
    assert "_ventasLegacyRevision = leerVentasLegacyRevision()" in sync_segment
    assert sync_segment.index("_ventasLegacyRevision = leerVentasLegacyRevision()") < sync_segment.index(
        "rechazadas.forEach(function(rechazo)"
    )
    assert "fusionarVentasLegacyCompartidas(legacyAgregadas)" in migration_segment


def test_legacy_sale_matching_uses_complete_payload_and_nearest_timestamp():
    html = read_text("docs/index.html")
    matching_segment = segment_between(
        html,
        "function huellaVentaLegacy",
        "function moverVentasLocalesLegacyARevision",
    )

    assert "var payload = payloadVentaPendiente(venta || {})" in matching_segment
    assert "delete payload.idempotency_key" in matching_segment
    assert "function ordenarValorHuella" in matching_segment
    assert "Object.keys(valor).sort()" in matching_segment
    assert "item.key.indexOf('localstorage-') !== 0" in matching_segment
    assert "diferencia <= 30000" in matching_segment
    assert "candidatos.sort" in matching_segment
    assert "a.diferencia - b.diferencia" in matching_segment
    assert "indexedEmparejadas[candidato.indexedKey]" in matching_segment
    assert "localesUsadas[candidato.localKey]" in matching_segment


def test_legacy_quarantine_persists_pending_copy_already_in_review():
    html = read_text("docs/index.html")
    quarantine_segment = segment_between(
        html,
        "function moverVentasLocalesLegacyARevision",
        "function claveIdempotenciaVentaLegacy",
    )

    assert "existentes[key] = true;\n    }\n    movidas++;" in quarantine_segment


def test_mobile_navigation_has_loading_feedback_and_guarded_pull_refresh():
    html = read_text("docs/index.html")

    assert '<div class="app-status" id="app-status"' in html
    assert ".page-load-chip" in html
    assert "function programarCargaPagina" in html
    assert "function go(p, opts)" in html
    assert "go(pg, {force: true})" in html
    assert "function esTargetPullRefreshSeguro" in html
    assert "deltaX < 60" in html
    assert "@media(hover:none)" in html
    assert "function initNavDropdowns" in html
    assert "trigger.addEventListener('touchend', activar, {passive: false})" in html
    assert "aria-expanded" in html
    assert "mobileMenuOpenedAt > 450" in html


def test_frontend_defaults_to_pos_when_opening_app():
    html = read_text("docs/index.html")
    initial_segment = segment_between(
        html,
        "function pantallaInicialUsuario",
        "function irInicio",
    )
    cached_start_segment = segment_between(
        html,
        "function mostrarInicioGuardado",
        "function aplicarPostLogin",
    )

    assert "var APP_DEFAULT_PAGE = 'pos';" in html
    assert "return moduloInicioUsuario(u);" in initial_segment
    assert "localStorage.getItem('jacaranda_tab')" not in initial_segment
    assert "var tab = u ? pantallaInicialUsuario(u) : APP_DEFAULT_PAGE;" in cached_start_segment


def test_frontend_keeps_dashboard_access_without_making_it_default():
    html = read_text("docs/index.html")
    dashboard_segment = segment_between(
        html,
        "function moduloDashboardUsuario",
        "function reportarErrorPagina",
    )

    assert '>Dashboard</a>' in html
    assert '<span class="mn-label">Dashboard</span>' in html
    assert 'aria-label="Ver dashboard"' in html
    assert "function moduloDashboardUsuario" in html
    assert "if (puedeVerModuloUsuario(usuario, 'dash')) return 'dash';" in dashboard_segment
    assert "go(moduloDashboardUsuario());" in dashboard_segment
    assert "var APP_DEFAULT_PAGE = 'pos';" in html


def test_frontend_has_manual_installed_app_refresh():
    html = read_text("docs/index.html")
    refresh_segment = segment_between(
        html,
        "async function actualizarAppInstalada",
        "// ─── PDF Downloads",
    )

    assert 'id="btn-update-app"' in html
    assert "Actualizar app" in html
    assert "function mostrarBotonActualizarApp" in html
    assert "function limpiarCacheAppInstalada" in html
    assert "sessionStorage.setItem('jacaranda_app_refresh_pending'" in html
    assert "navigator.serviceWorker.getRegistrations" in html
    assert "registration.unregister()" in html
    assert "caches.keys()" in html
    assert "_jc_refresh" in html
    assert "confirmarAccion({" in refresh_segment
    assert "confirm(" not in refresh_segment
    assert "alert(" not in refresh_segment


def test_inventory_does_not_eager_load_hidden_ingredients_or_recipes():
    html = read_text("docs/index.html")
    inventory_segment = segment_between(
        html,
        "function cargarInventarioCompleto",
        "// ─── Edit modals",
    )

    assert "return cargarProductos();" in inventory_segment
    assert "cargarIngredientes()" not in inventory_segment
    assert "cargarRecetas()" not in inventory_segment


def test_core_sensitive_cleanup_preserves_static_cache_and_clears_offline_db():
    core = read_text("docs/js/jacaranda-core.js")

    assert "function clearSensitiveCaches" in core
    assert "function clearSensitiveCachesPreservingSales" in core
    assert "preserveSales" in core
    assert "jacaranda_prods_cache" in core
    assert "jacaranda_ventas_legacy_revision" in core
    assert "jacaranda_ventas_propietario" in core
    assert "if (!preserveSales && window.indexedDB" in core
    assert "indexedDB.deleteDatabase('jacaranda-offline')" in core
    assert "jacaranda-(auth|api|data|offline)" in core
    assert "caches.delete(name)" in core
