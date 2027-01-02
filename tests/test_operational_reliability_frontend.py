"""Execute checkout, order recovery and history controls with fictional data."""

import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parents[1] / "docs/index.html").read_text()


def function(name):
    start = HTML.index("function " + name + "(")
    return HTML[start:HTML.index("\n}", start) + 2]


def node(script):
    executable = shutil.which("node")
    if not executable:
        pytest.skip("Node required")
    result = subprocess.run([executable, "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_checkout_uses_the_same_cents_for_preview_submission_and_change():
    names = ["centavosCobro", "calcularCobro", "calcCambio", "calcSplit", "errorCobro",
             "indicarCobroEnProceso", "procesarVenta"]
    node(r"""
const assert=require('node:assert/strict'),fields={},writes=[];
const window={_permisos:{pos:'editar'}};
const document={getElementById:id=>fields[id]||={style:{},value:'',setAttribute(){},querySelectorAll(){return [];}}};
const el=document.getElementById, fmt=x=>x.toFixed(2),TOKEN='prueba',_versionSesion=1;
let total=22.50,_ventaEnProceso=false,_ventaIdempotencyKey=null,_ventaHoraCobro=null,_posCanal='mostrador',
  _posFacturaIvaActiva=false,_canjearRecompensaLealtad=false,_splitMode=true,cart=[{id:1,q:1}],pm='ef',complete;
function _cartTotal(){return total;}
function api(method,path,payload){writes.push(payload);return new Promise(ok=>complete=ok);}
function nuevaClaveIdempotencia(){return 'uno';}
function sesionColasVigente(){return true;}
function savePosDraft(){}function limpiar(){}function mostrarTicket(){}
function cargarPOSProductos(){}function cargarClientesPOS(){}function cerrarModal(){}
""" + "\n".join(function(name) for name in names) + r"""
(async()=>{
  el('mc-sp-ef').value='5.10';el('mc-sp-tar').value='10.95';el('mc-sp-bbva').value='6.45';
  el('mc-sp-bbva-tipo').value='04';calcSplit();
  assert.equal(el('mc-sp-falta').textContent,'$0.00');assert(el('mc-error').hidden);
  const p=procesarVenta();procesarVenta();assert.equal(writes.length,1);
  assert.equal(writes[0].monto_recibido,22.50);
  assert.deepEqual(writes[0].pagos.map(x=>[x.terminal,x.metodo_pago,x.monto]),
    [['efectivo','01',5.1],['clip','28',10.95],['bbva','04',6.45]]);
  complete({id:1});await p;assert(!_ventaEnProceso);
  el('mc-sp-ef').value='5.09';calcSplit();assert.equal(el('mc-sp-falta').textContent,'$0.01');
  procesarVenta();assert(!el('mc-error').hidden);
  el('mc-sp-ef').value='10';calcSplit();assert.equal(el('mc-sp-cambio').textContent,'$4.90');
  for (const value of ['5.11','-1','0.001','2e2','1000000000000']){
    el('mc-sp-trans').value=value;calcSplit();procesarVenta();
    assert(!el('mc-error').hidden);assert.equal(writes.length,1);
  }
  _splitMode=false;total=0.1+0.2;el('mc-recibido').value='0.30';calcCambio();
  assert.equal(el('mc-cambio').textContent,'$0.00');
  const cash=procesarVenta();assert.equal(writes[1].monto_recibido,0.3);complete({id:2});await cash;
  el('mc-recibido').value='0.299';procesarVenta();assert.equal(writes.length,2);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_only_the_current_customer_may_show_points_or_use_a_reward():
    names = ["reiniciarPuntosPOS", "reiniciarClientePOS", "selClientePOS", "limpiar"]
    node(r"""
const assert=require('node:assert/strict'),fields={},lookups=[];
const document={getElementById:id=>fields[id]||={style:{},value:'',textContent:''}};
const sel=document.getElementById('pos-cliente'),points=document.getElementById('pos-puntos');
let _puntosPOSSeq=0,_versionSesion=1,_clienteRecompensaActual=null,_canjearRecompensaLealtad=false;
function api(){return new Promise((ok,fail)=>lookups.push({ok,fail}));}
function actualizarCajaRecompensa(){}function ren(){}function refrescarTotalCobro(){}function escHtml(x){return x;}
""" + "\n".join(function(name) for name in names) + r"""
(async()=>{
  sel.value='1';const slow=selClientePOS();
  sel.value='2';const current=selClientePOS();
  lookups[1].ok({recompensa:{nombre:'Dos',disponibles:1}});await current;
  lookups[0].ok({recompensa:{nombre:'Uno',disponibles:1}});await slow;
  assert.equal(_clienteRecompensaActual.nombre,'Dos');_canjearRecompensaLealtad=true;
  sel.value='1';const late=selClientePOS();
  assert(!_canjearRecompensaLealtad);assert.equal(_clienteRecompensaActual,null);
  limpiar();assert.equal(sel.value,'');
  sel.value='1';const same=selClientePOS();
  lookups[3].ok({recompensa:{nombre:'Nuevo',disponibles:1}});await same;
  lookups[2].fail(new Error('anterior'));await late;
  assert.equal(_clienteRecompensaActual.nombre,'Nuevo');assert.notEqual(points.style.display,'none');
  limpiar();assert.equal(points.style.display,'none');assert.equal(sel.value,'');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_offline_payload_keeps_price_channel_time_and_original_identity():
    node("const assert=require('node:assert/strict');\n" + function("payloadVentaPendiente") + r"""
const original={idempotency_key:'sale-one', canal:'cdmx', _timestamp:'2026-11-10T18:00:00Z',
  _total:140, monto_recibido:150, metodo_pago:'01', terminal:'efectivo', detalles:[{producto_id:1,cantidad:1}]};
const sent=payloadVentaPendiente(original);
assert.equal(sent.idempotency_key,'sale-one');
assert.equal(sent.canal,'cdmx');
assert.equal(sent.total_esperado,140);
assert.equal(sent.fecha_cobro_local,original._timestamp);
assert.equal(sent.monto_recibido,150);
assert.equal(sent._timestamp,undefined);
""")


def test_closed_shift_review_does_not_instruct_the_cashier_to_charge_again():
    review = HTML[HTML.index("if (item.tipo === 'rechazada')"):HTML.index("  if (!item.venta) {", HTML.index("if (item.tipo === 'rechazada')"))]
    assert "item.error_status === 409" in review
    assert "No lo vuelvas a cobrar ni registrar en otro turno" in review
    assert "vuelve a capturarla" not in review


def test_history_pending_is_not_labelled_paid_and_can_only_query_original_attempt():
    node(r"""
const assert=require('node:assert/strict'), fields={};
const document={getElementById:id=>fields[id]||=( {value:'',style:{},textContent:'',innerHTML:''})};
let _versionSesion=1, _histVentas=[{id:1,folio:'TEST',estado:'pendiente',total:80,pago_integrado:true,pago_proveedor:'clip'}];
let _histVentasResumen={total:1,total_cobrado:0,completadas:0,pagina:1,limite:25};
function fmt(x){return Number(x).toFixed(2);}
function escHtml(x){return String(x);}
function etiquetaPagoVenta(){return 'CLIP';}
function resumenProductosVenta(){return '';}
function renderPaginador(){}
function toast(){}
function cargarHistVentas(){}
function cargarCorte(){}
const requests=[];
function api(method,path){requests.push([method,path]);return Promise.resolve({estado_venta:'pendiente',estado_pago:'pending'});}
""" + function("renderHistVentas") + function("consultarPagoPendiente") + r"""
(async()=>{
renderHistVentas();
const markup=fields['hv-list'].innerHTML;
assert.ok(markup.includes('Pendiente de confirmaci'));
assert.ok(!markup.includes('>OK<'));
assert.ok(markup.includes('Consultar pago CLIP'));
assert.equal(fields['hv-total'].textContent,'$0.00');
assert.equal(fields['hv-count'].textContent,0);
const button={disabled:false};
consultarPagoPendiente(1,button);consultarPagoPendiente(1,button);
await new Promise(resolve=>setImmediate(resolve));
assert.deepEqual(requests,[['GET','/pagos/clip/pinpad/1']]);
assert.equal(button.disabled,false);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


ORDER_HARNESS = r"""
const assert=require('node:assert/strict');
let TOKEN='fixture',_versionSesion=1,_pedidoSyncPromise=null,_calPedVisible=false,_pedidoLocalRevision=null;
let _pedidosPendientes=[{id:'key1',payload:{idempotency_key:'key1',cliente_nombre:'Prueba',fecha_entrega:'2026-11-01',detalles:[]}}];
let stored=JSON.parse(JSON.stringify(_pedidosPendientes)),requests=0,lastError=null;
function conBloqueoColasVentas(cb){return Promise.resolve().then(()=>cb(()=>{}));}
function exigirSesionColasVigente(v,t){if(v!==_versionSesion||t!==TOKEN) throw Error('Changed');}
function verificarPropietarioColasVentas(){}
function leerPedidosPendientesLocal(){return JSON.parse(JSON.stringify(stored));}
function guardarPedidosPendientes(){stored=JSON.parse(JSON.stringify(_pedidosPendientes));}
function toast(){}
function renderPedidos(){}
function renderCalPed(){}
function cargarPedidos(){}
function mensajeErrorPedido(e){return e.message;}
function esErrorVentaNoReintentable(e){return e.status>=400&&e.status<500&&e.status!==429;}
function api(){requests++;return Promise.reject({status:422,message:'Fecha anterior a hoy'});}
"""


def test_rejected_order_explains_error_and_does_not_loop_forever():
    node(ORDER_HARNESS + function("sincronizarPedidosPendientes") + r"""
(async()=>{
const a=sincronizarPedidosPendientes(false),b=sincronizarPedidosPendientes(false);
assert.equal(a,b);await a;
assert.equal(stored.length,1);
assert.equal(stored[0].requiere_revision,true);
assert.equal(stored[0].ultimo_error,'Fecha anterior a hoy');
await sincronizarPedidosPendientes(false);
assert.equal(requests,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_order_revision_preserves_original_key_and_prior_payload():
    node(ORDER_HARNESS + function("guardarRevisionPedidoLocal") + r"""
(async()=>{
stored[0].requiere_revision=true;stored[0].ultimo_error='Fecha anterior';
const original=JSON.stringify(stored[0].payload), context={id:'key1',original};
await guardarRevisionPedidoLocal({...stored[0].payload,fecha_entrega:'2026-11-11'},context,1,TOKEN);
assert.equal(stored.length,1);
assert.equal(stored[0].payload.idempotency_key,'key1');
assert.equal(stored[0].revisiones[0].payload.fecha_entrega,'2026-11-01');
assert.equal(stored[0].requiere_revision,false);
stored[0].requiere_revision=true;
await assert.rejects(guardarRevisionPedidoLocal({...stored[0].payload},context,1,TOKEN),/otra ventana/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_background_order_reply_does_not_overwrite_a_changed_payload():
    node(ORDER_HARNESS + function("sincronizarPedidosPendientes") + r"""
let finish;api=()=>new Promise(resolve=>finish=resolve);
(async()=>{
const syncing=sincronizarPedidosPendientes(true);await Promise.resolve();
stored[0].payload.cliente_nombre='Corregido en otra ventana';
finish({});await syncing;
assert.equal(stored.length,1);
assert.equal(stored[0].payload.cliente_nombre,'Corregido en otra ventana');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_order_list_and_calendar_render_customer_text_as_text():
    node(r"""
const assert=require('node:assert/strict'), fields={};
const window={_permisos:{ped:'ver'}}, _pedCambios={};
const document={getElementById:id=>fields[id]||=( {value:'',style:{},textContent:'',innerHTML:''})};
const row={id:1,folio:'T&1',cliente_nombre:'Pastel <grande> & caja',fecha_entrega:'2026-11-10',estado:'recibido',
  notas:'Empaque <azul>',notas_internas:'Solo <cocina>',cliente_telefono:'524421234567',
  lugar_entrega:'Local <A>',detalles:[{cantidad:1,descripcion:'Pan <chico>',notas:'Sin <nuez>'}]};
const _pedCalendario=[row],_pedFiltroEstado='',_pedResumen={hoy:1,manana:0,semana:1};
const _pedidosCache=[row];let wa;
window.open=link=>wa=decodeURIComponent(link);
function fechaHoyISO(){return '2026-11-10';}
function pedidosVisibles(){return [row];}
function pedidosPendientesComoCache(){return [];}
function fechaLocalDesdeISO(v){return new Date(v+'T12:00:00');}
function escHtml(v){return String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');}
function jsArg(v){return JSON.stringify(v);}
function fmt(v){return Number(v).toFixed(2);}
""" + function("pedidoActivoParaAlerta") + function("estadoVisualPedido") + function("detallePedidoHTML")
         + function("renderPedidos") + function("renderCalPed") + function("compartirPedidoWA") + r"""
renderPedidos();renderCalPed();
assert.ok(fields['ped-list'].innerHTML.includes('Pastel &lt;grande&gt; &amp; caja'));
assert.ok(!fields['ped-list'].innerHTML.includes('Pan <chico>'));
for (const text of ['Solo &lt;cocina&gt;', 'Sin &lt;nuez&gt;', 'Empaque &lt;azul&gt;', 'wa.me/524421234567']){
  assert(fields['ped-list'].innerHTML.includes(text));
}
assert(!fields['ped-list'].innerHTML.includes('avanzarPedido'));
assert(!fields['ped-list'].innerHTML.includes('borrarPedido'));
assert.ok(!fields['ped-cal-content'].innerHTML.includes('Pan <chico>'));
assert(fields['ped-cal-content'].innerHTML.includes('Pan &lt;chico&gt;'));
assert(fields['ped-cal-content'].innerHTML.includes('Con notas'));
assert(fields['ped-cal-content'].innerHTML.includes('buscarFolioPedido'));
assert.equal(fields['ped-sem'].textContent,1);
window._permisos.ped='editar';row.estado='en_ruta';renderPedidos();renderCalPed();
assert(fields['ped-list'].innerHTML.includes('avanzarPedido'));
assert(fields['ped-list'].innerHTML.includes('En ruta'));
assert(fields['ped-cal-content'].innerHTML.includes('En ruta'));
compartirPedidoWA(1);
assert(wa.includes('En ruta'));assert(!wa.includes('cocina'));assert(!wa.includes('nuez'));
""")


def test_double_tap_cannot_reach_the_next_order_or_advance_twice():
    node(r"""
const assert=require('node:assert/strict'),_pedCambios={},writes=[],notices=[];
let _versionSesion=1,release,updates=0,refresh='',summary=false;
const _pedidosCache=[{id:4, estado:'en_ruta'},{id:5, estado:'recibido'}],_pedCalendario=[];
const window={_permisos:{ped:'editar',deliveryp:'editar'}},button={disabled:false};
const document={querySelectorAll:()=>[button],getElementById:()=>({style:{display:summary?'block':'none'}})};
function esperar(ms){assert(ms>=300);return new Promise(resolve=>release=resolve);}
function api(method,path,data){
 writes.push([method,path]);return Promise.resolve({folio:'Prueba',estado:data?data.estado:'entregado'});
}
function cargarDeliveryEnRuta(){refresh='ruta';}
function cargarDeliveryDashboard(){refresh='resumen';}
function renderPedidos(){updates++;}
function cargarPedidos(){refresh='pedidos';}
function toast(text){notices.push(text);}
function playNotif(){}
""" + function("estadoVisualPedido") + function("bloquearAccionesPedido")
         + "async " + function("avanzarPedido") + r"""
(async()=>{
 for (const [id,estado,reparto,expected] of [[4,'entregado',true,'ruta'],[5,'confirmado',false,'pedidos'],[6,'entregado',true,'resumen']]) {
   const count=writes.length,draws=updates;refresh='';
   const pending=avanzarPedido(id,estado,reparto);
   await new Promise(setImmediate);
   assert(button.disabled);assert.equal(refresh,'');assert.equal(updates,draws);
   await avanzarPedido(id,estado,reparto);assert.equal(writes.length,count+1);
   summary=id===6;release();await pending;
   assert.equal(refresh,expected);assert(!button.disabled);
 }
 assert.equal(_pedidosCache[0].estado,'entregado');assert.equal(_pedidosCache[1].estado,'confirmado');
 assert.equal(notices[0],'Prueba · Entregado');
 window._permisos.deliveryp='ver';await avanzarPedido(7,'entregado',true);
 assert.equal(writes.length,3);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_orders_keep_price_and_instructions_offline_and_never_retry_under_another_user():
    node(r"""
const assert=require('node:assert/strict');
let _versionSesion=1,calls=0;
const payload={anticipo:'20.00',notas_internas:'Etiqueta azul',notas:'Hoy',
  detalles:[{cantidad:2,precio_unitario:'22.50',notas:'Sin nuez'},{cantidad:1,precio_unitario:'5.10'}]};
const _pedidosPendientes=[{payload},{payload:{anticipo:25,detalles:[]}}];
function esErrorTemporal(){return true;}
function esperar(){_versionSesion++;return Promise.resolve();}
function api(){calls++;return Promise.reject(new Error('temp'));}
function errorSesionSolicitudCambiada(){return new Error('otra sesion');}
""" + function("totalProductosPedido") + function("pedidosPendientesComoCache") + function("crearPedidoServidor") + r"""
const rows=pedidosPendientesComoCache();
assert.equal(rows[0].total,50.1);assert.equal(rows[0].anticipo,'20.00');assert.equal(rows[1].total,25);
assert.equal(rows[0].notas_internas,'Etiqueta azul');assert.equal(rows[0].detalles[0].notas,'Sin nuez');
(async()=>{
  await assert.rejects(crearPedidoServidor(payload),/otra sesion/);
  assert.equal(calls,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_exports_use_the_server_and_full_applied_filters_not_the_visible_page():
    node(r"""
const assert=require('node:assert/strict');
let _histVentasCargando=false,_histVentasResumen={total:501},_histVentasConsulta='?fecha_inicio=2026-11-01&fecha_fin=2026-11-10&buscar=H-1';
let request;
function descargarArchivoAutenticado(...args){request=args;return Promise.resolve();}
function toast(){}
""" + function("exportarHistVentasCSV") + r"""
exportarHistVentasCSV();
assert.equal(request[0],'/api/v1/punto-de-venta/ventas/historial/csv'+_histVentasConsulta);
assert.ok(!request[0].includes('pagina='));
""")


def test_el_aviso_de_red_no_tapa_el_resultado_de_una_captura():
    node(r"""
const assert=require('node:assert/strict'), TOKEN='prueba';
let _offline=false,_ventaEnProceso=false,_cafEnProceso=false,_pedidoEnProceso=false,
    _ultimoAvisoServidor=0, avisos=0, actualizaciones=0;
function esErrorTemporal(){return true;}
function actualizarBannerOffline(){actualizaciones++;}
function toast(){avisos++;}
""" + function("marcarApiTemporalmenteNoDisponible") + r"""
for(const estado of [[true,false,false],[false,true,false],[false,false,true]]) {
  [_ventaEnProceso,_cafEnProceso,_pedidoEnProceso]=estado;
  marcarApiTemporalmenteNoDisponible({status:502});
  assert.equal(_offline,true);assert.equal(avisos,0);
}
assert.equal(actualizaciones,3);
_pedidoEnProceso=false;
marcarApiTemporalmenteNoDisponible({status:502});assert.equal(avisos,1);
""")


def test_dos_capturas_sin_conexion_solo_se_unifican_si_son_la_misma_venta():
    names = ["ordenarValorHuella", "normalizarIdentidadVentas", "ventaPendienteProtegidaPara",
             "claveVentaPendienteCompartida", "payloadVentaPendiente", "mismaVentaPendiente",
             "errorPendientePorRevisar", "agregarVentaPendienteCompartida"]
    node(r"""
const assert=require('node:assert/strict'),VENTAS_QUEUE_ROW_VERSION=1;
let _ventasPendientes=[],almacen=[],revisiones=[],escrituras=0;
function usuarioIdDesdeTokenVentas(){return '8';}function leerPropietarioColasVentas(){return '8';}
function conBloqueoColasVentas(fn){return Promise.resolve().then(()=>fn(()=>{}));}
function exigirSesionColasVigente(){}function leerVentasLegacyRevision(){return revisiones;}
function leerVentasPendientesLocal(){return structuredClone(almacen);}
function guardarVentasPendientesLocal(){almacen=structuredClone(_ventasPendientes);escrituras++;return true;}
""" + "\n".join(function(n) for n in names) + r"""
(async()=>{
  const original={idempotency_key:'v1',monto_recibido:20,total_esperado:15,
    detalles:[{producto_id:1,cantidad:1}],_timestamp:'2026-12-29T11:00:00Z'};
  const guardar=v=>agregarVentaPendienteCompartida(v,1,'t');
  assert.equal(await guardar(original),1);
  assert.equal(await guardar({...original,detalles:[{cantidad:1,producto_id:1}],_timestamp:'otra'}),1);
  for(const cambios of [{detalles:[{producto_id:2,cantidad:1}]},{monto_recibido:30},{cliente_id:1}]) {
    await assert.rejects(guardar({...original,...cambios}),{code:'REVISAR_PENDIENTE'});
  }
  assert.equal(escrituras,1);assert.equal(almacen[0].detalles[0].producto_id,1);
  almacen[0]._queue_owner='otra';
  await assert.rejects(guardar(original),{code:'REVISAR_PENDIENTE'});
  revisiones=[{venta:original}];almacen=[];
  await assert.rejects(guardar(original),{code:'REVISAR_PENDIENTE'});
  assert.equal(escrituras,1);assert.equal(almacen.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_un_rechazo_o_un_error_de_pantalla_no_genera_una_venta_pendiente():
    node(r"""
const assert=require('node:assert/strict'),fields={},colas=[],avisos=[];
const document={getElementById:id=>fields[id]||={value:'',style:{}}};
const window={_permisos:{pos:'editar'}},TOKEN='prueba',_versionSesion=1,_offline=true;
let _ventaEnProceso=false,_ventaIdempotencyKey=null,_ventaHoraCobro=null,_posCanal='mostrador',
  _posFacturaIvaActiva=false,_canjearRecompensaLealtad=false,_splitMode=false,cart=[{id:1,q:1,p:25}],pm='ef',
  error=null,recargas=0,falloPantalla=false;
function _cartTotal(){return 25;}
function calcularCobro(){return {recibido:25};}
function api(){return error?Promise.reject(error):Promise.resolve({id:10,folio:'T-10'});}
function agregarVentaPendienteCompartida(body){colas.push(body);return Promise.resolve(colas.length);}
function mostrarTicket(){if(falloPantalla) throw new TypeError('error visual');}
function cargarClientesPOS(){recargas++;}
function toast(text){avisos.push(text);}
function nuevaClaveIdempotencia(){return 'misma-clave';}
function sesionColasVigente(){return true;}
function savePosDraft(){}function limpiar(){}function actualizarBannerOffline(){}
function cargarPOSProductos(){}function cerrarModal(){}function indicarCobroEnProceso(){}
""" + function("errorCobro") + function("procesarVenta") + r"""
(async()=>{
  for(const status of [400,403,409,422,429,500,502,503,504]) {
    error={status,message:'rechazada'};await procesarVenta();
    assert.equal(colas.length,0);assert(!fields['mc-error'].hidden);
  }
  assert.equal(avisos.length,0,'El aviso temporal taparía el error del formulario');
  error=null;falloPantalla=true;await procesarVenta();
  assert.equal(colas.length,0);assert(avisos.at(-1).includes('registrada'));
  falloPantalla=false;await procesarVenta();assert.equal(recargas,0);
  fields['pos-cliente'].value='21';await procesarVenta();assert.equal(recargas,1);
  error={status:0};await procesarVenta();assert.equal(colas.length,1);
  assert.equal(colas[0].idempotency_key,'misma-clave');assert.equal(colas[0].total_esperado,25);
  error={status:504,code:'TIMEOUT'};await procesarVenta();assert.equal(colas.length,2);
  pm='clip';await procesarVenta();assert.equal(colas.length,2);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
