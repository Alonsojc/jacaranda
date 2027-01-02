"""Startup, read recovery and mobile refresh execute without production APIs."""

from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest


HTML = Path("docs/index.html").read_text(encoding="utf-8")


def section(start, end):
    offset = HTML.index(start)
    return HTML[offset:HTML.index(end, offset)]


def node(script):
    executable = shutil.which("node")
    if not executable:
        pytest.skip("Node required")
    script += r"""
const watchdog=require('node:timers').setTimeout(()=>process.exit(97),8000);
run().then(()=>require('node:timers').clearTimeout(watchdog),e=>{
  require('node:timers').clearTimeout(watchdog);console.error(e);process.exitCode=1;
});
"""
    result = subprocess.run([executable, "-e", script], capture_output=True, text=True, timeout=12)
    assert result.returncode == 0, result.stderr


class HeadParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.head = False
        self.noscript = False
        self.tags = []

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.head = True
        if tag == "noscript":
            self.noscript = True
        if self.head and not self.noscript and tag in {"script", "link"}:
            self.tags.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if tag == "head":
            self.head = False
        if tag == "noscript":
            self.noscript = False


def test_rotating_does_not_hide_permitted_navigation_or_leave_a_mobile_overlay():
    code = section("window.addEventListener('resize', function()", "document.addEventListener('keydown'")
    node(r"""
const assert=require('node:assert/strict');
let menu=true, ticket=true, resize, refreshes=0;
const window={addEventListener:(evt,fn)=>{assert.equal(evt,'resize');resize=fn;}};
const document={body:{classList:{contains:name=>name==='mobile-menu-open' && menu}}};
function closeMobileTicket(){ticket=false;}
function cerrarMobileMenu(){menu=false;}
function _cartTotal(){return 25;}
function updateMobileTicketBar(total){assert.equal(total,25);refreshes++;}
""" + code + r"""
async function run(){
  window.innerWidth=390;resize();assert(menu&&ticket);
  window.innerWidth=844;resize();assert(!menu&&ticket);
  window.innerWidth=1024;resize();assert(!menu&&!ticket);assert.equal(refreshes,3);
}
""")
    assert "nav .nav-links a[data-pg]{display:none!important}" in HTML
    assert "addEventListener('resize', adaptiveNav)" not in HTML


def test_startup_does_not_wait_for_fonts_or_core_before_painting():
    parser = HeadParser()
    parser.feed(HTML)
    core = [attrs for tag, attrs in parser.tags if tag == "script" and urlsplit(attrs.get("src", "")).path == "js/jacaranda-core.js"]
    fonts = [attrs for tag, attrs in parser.tags if tag == "link" and "fonts.googleapis.com" in attrs.get("href", "")]
    assert len(core) == len(fonts) == 1
    assert "defer" in core[0]
    assert fonts[0]["rel"] == "preload"
    assert fonts[0]["as"] == "style"
    assert "this.rel='stylesheet'" in fonts[0]["onload"]


def test_core_url_is_pinned_to_the_same_build_as_html_and_worker_precache():
    parser = HeadParser()
    parser.feed(HTML)
    core = [attrs["src"] for tag, attrs in parser.tags if tag == "script" and urlsplit(attrs.get("src", "")).path == "js/jacaranda-core.js"]
    assert len(core) == 1
    build = parse_qs(urlsplit(core[0]).query)["v"][0]
    assert f"var APP_BUILD = '{build}'" in HTML
    sw = Path("docs/sw.js").read_text(encoding="utf-8")
    assert f"const CACHE_NAME = '{build}'" in sw
    assert f"'./{core[0]}'" in sw


START_HARNESS = r"""
const assert=require('node:assert/strict'),fields={},requests=[],posts=[],timers=new Map();
const document={getElementById:id=>fields[id]||=( {style:{},textContent:''}),querySelector:()=>({style:{}})};
const user={id:1,rol:'CAJERO',permisos_modulos:{pos:'editar',ped:'ver'}};
const stored=new Map([['jacaranda_token','test-token'],['jacaranda_user',JSON.stringify(user)]]);
const localStorage={getItem:key=>stored.get(key)||null};
let TOKEN='',REFRESH_TOKEN='',API_URL='https://api.test',_versionSesion=1,_currentUser=null,starts=0,active='pos';
let nextTimer=0;const connected=[];
function setTimeout(fn,ms){const id=++nextTimer;timers.set(id,{fn,ms});return id;}
function clearTimeout(id){timers.delete(id);}
function esRutaClientePublica(){return false;}
function esArchivoLocal(){return false;}
function usuarioCacheado(){return user;}
function mostrarInicioGuardado(u){starts++;_currentUser=u;active='pos';}
function apiLecturaRecuperable(path,options){return new Promise((resolve,reject)=>requests.push({path,options,resolve,reject}));}
function setConnecting(){}
function setConnected(ok){connected.push(ok);}
function esSesionExpirada(e){return e.status===401||e.status===403;}
function mostrarErrorLogin(message){document.getElementById('login-error').textContent=message;}
function postLogin(u,opts){posts.push({u,opts,active});}
""" + section("var _reconectar = 0;", "\nactualizarBannerOffline();\ninitNavDropdowns();")


def test_startup_deduplicates_validation_and_reconnect_preserves_active_view():
    node(START_HARNESS + r"""
async function run(){
  const first=autoConectar();assert.equal(autoConectar(),first);assert.equal(requests.length,1);
  assert.equal(starts,1);assert.equal(requests[0].options.silenciosa,true);
  active='ped';requests[0].reject({status:503});await first;
  assert.equal(fields['login-screen'].style.display,'none');assert.equal(stored.get('jacaranda_token'),'test-token');
  assert.equal(timers.size,1);assert.equal([...timers.values()][0].ms,15000);
  const retry=autoConectar();assert.equal(starts,1);requests[1].resolve(user);await retry;
  assert.equal(posts[0].active,'ped');assert.equal(posts[0].opts.conservarVista,true);
  assert.equal(timers.size,0);assert.equal(_autoConectarEnCurso,null);
}
""")


@pytest.mark.parametrize("result", ["success", "failure"])
def test_old_startup_cannot_hide_login_or_schedule_retry_after_logout(result):
    node(START_HARNESS + "const result=" + repr(result) + r""";
async function run(){
  const old=autoConectar();_versionSesion++;_currentUser=null;
  fields['login-screen'].style.display='flex';
  if(result==='success')requests[0].resolve(user);else requests[0].reject({status:503});
  await old;assert.equal(fields['login-screen'].style.display,'flex');
  assert.equal(posts.length,0);assert.equal(timers.size,0);
  const current=autoConectar();requests[1].resolve(user);await current;assert.equal(posts.length,1);
}
""")


def test_cached_products_are_rendered_before_session_validation_finishes():
    harness = r"""
const assert=require('node:assert/strict');
let _currentUser=null,_userRole='',_offline=false,renders=[],drafts=0,selected='',reconciled=0;
const APP_DEFAULT_PAGE='pos',products=[{id:1,precio_unitario:100}],document={getElementById:()=>({})};
function pantallaInicialUsuario(){return 'pos';}function mostrarBotonActualizarApp(){}
function aplicarPermisosModulos(){}function restorePosDraft(){drafts++;}
function activarPagina(tab){selected=tab;}function leerCacheLocalJson(){return {usuario:1,productos:products};}
function actualizarBannerOffline(){}function renderPOSFromData(p){renders.push(p);}
function reconcilePosDraftWithProducts(){reconciled++;}
"""
    node(harness + section("function mostrarInicioGuardado(u)", "function aplicarPostLogin") + r"""
async function run(){mostrarInicioGuardado({id:1,rol:'CAJERO'});
  assert.equal(selected,'pos');assert.equal(drafts,1);assert.deepEqual(renders,[products]);assert.equal(_offline,true);
  assert.equal(reconciled,0);mostrarInicioGuardado({id:2,rol:"CAJERO"});assert.equal(renders.length,1);}
""")


def test_post_login_preserves_working_view_and_draft_only_for_same_customer_session():
    harness = r"""
const assert=require('node:assert/strict'),tabs=[],orderChecks=[];
let _currentUser={id:1},_userRole='',drafts=0,_ultimaRecuperacionVentasCompleta=false,TOKEN='token',rejectOwner=false;
const _ventasPendientes=[],savedOrders=[{id:'order-1'}];let _pedidosPendientes=[];
const document={querySelector:()=>({id:'ped'}),getElementById:()=>({style:{}})};
function guardarUsuarioCache(){}function aplicarPermisosModulos(){}function restorePosDraft(){drafts++;}
function puedeVerModuloUsuario(u,p){return !!u.permisos_modulos[p];}
function pantallaInicialUsuario(){return 'pos';}function go(tab){tabs.push(tab);}
function iniciarPollPedidos(){}function detenerPollPedidos(){}function deferDashboard(){}function mostrarBotonActualizarApp(){}
function iniciarNotifPeriodicas(){}function solicitarPermisoNotif(){}function registrarFCMPush(){}function initWebSocket(){}
function recuperarVentasIndexedDB(){return Promise.resolve();}
function leerPedidosPendientesLocal(){orderChecks.push('read');return savedOrders;}
function verificarPropietarioColasVentas(){orderChecks.push('owner');if(rejectOwner)throw Error('owner mismatch');}
"""
    node(harness + section("function aplicarPostLogin(u, opciones)", "function postLogin") + r"""
async function run(){
  aplicarPostLogin({id:1,permisos_modulos:{ped:'ver'}},{conservarVista:true});
  assert.equal(tabs[0],'ped');assert.equal(drafts,0);
  assert.deepEqual(_pedidosPendientes,savedOrders);
  aplicarPostLogin({id:2,permisos_modulos:{pos:'editar'}},{conservarVista:true});
  assert.equal(tabs[1],'pos');assert.equal(drafts,1);
  assert.deepEqual(orderChecks,['read','owner','read','owner']);rejectOwner=true;
  assert.throws(()=>aplicarPostLogin({id:3,permisos_modulos:{ped:'ver'}},{conservarVista:true}));
  assert.equal(tabs.length,2);
}
""")


PED_HARNESS = r"""
const assert=require('node:assert/strict'),fields={},reads=[],rendered=[];
const document={getElementById:id=>fields[id]||=( {style:{},textContent:'',hidden:true})};
let _pedCargaSeq=0,_versionSesion=1,_pedidosCache=[{id:9}],_pedidosPendientes=[],_calPedVisible=true;
let _pedPagina=1,_pedCargando=false,_pedResumen=null,_pedFiltroEstado='';
fields['ped-buscar']={value:''};
function mostrarFiltrosPedidos(){return !!(_pedFiltroEstado||fields['ped-buscar'].value);}
function actualizarCalendarioPedidos(){}
function renderPaginador(){}
function apiLecturaRecuperable(path,options){return new Promise((resolve,reject)=>reads.push({path,options,resolve,reject}));}
function registrarPedidosConocidos(){}function sincronizarPedidosPendientes(){}
function renderPedidos(){rendered.push(_pedidosCache.map(p=>p.id));}
function cargarReservasPedidos(){}function renderCalPed(){}function pedidosVisibles(){return _pedidosCache;}
""" + section("function cargarPedidos(opciones)", "function cargarReservasPedidos()")


ACTIVITY = r"""
const assert=require('node:assert/strict'),fields={},reads=[],notices=[],toasts=[];
let TOKEN='token',_versionSesion=1,_currentUser={id:1},_ws=null,permitido=true,visible=false;
let callback=null,_pedidosPendientes=[],sonidos=0,recargas=0;
const document={hidden:false,getElementById:id=>fields[id]||={style:{},classList:{contains:()=>visible}}};
function setInterval(fn){callback=fn;return 1;}
function clearInterval(){callback=null;}
function puedeVerModuloUsuario(u,modulo){return permitido && modulo==='ped';}
function playPedidoNotif(){sonidos++;}
function enviarNotifLocal(titulo,txt,opts){notices.push(opts.tag);}
function toast(msg){toasts.push(msg);}
function cargarPedidos(opts){assert.equal(opts.silenciosa,true);recargas++;return Promise.resolve(true);}
function api(method,path,a,b,c,d,options){
  assert.equal(path,'/pedidos/actividad');assert.equal(method,'GET');assert.equal(options.silenciosa,true);
  return new Promise((resolve,reject)=>reads.push({resolve,reject}));
}
const previos=Array.from({length:103},(_,i)=>({id:i+1,folio:'P'+i}));
const next=()=>new Promise(resolve=>setImmediate(resolve));
""" + section("var _pedidosConocidos =", "function mostrarFiltrosPedidos()") + section(
    "var _pedActivos =", "function cargarReservasPedidos()"
) + section("var _pedidoPollInterval =", "function seleccionarRepTab")


def test_activity_starts_silently_and_deduplicates_events_across_pages_and_channels():
    node(ACTIVITY + r"""
async function run(){
  const primera=iniciarPollPedidos();iniciarPollPedidos();assert.equal(reads.length,1);
  reads[0].resolve(previos);await primera;
  assert.equal(fields['ped-badge'].textContent,'103');
  assert.equal(fields['ped-badge-movil'].textContent,'103');
  assert.equal(sonidos,0);
  const repetida=consultarActividadPedidos(true);reads[1].resolve(previos);await repetida;
  assert.deepEqual(notices,[]);assert.equal(recargas,0);
  const nueva={id:104,folio:'P104',cliente_nombre:'Prueba'};
  const lectura=consultarActividadPedidos(true);
  recibirAvisoPedido({pedido_id:'104',folio:'P104',cliente:'Prueba'});
  recibirAvisoPedido(nueva);assert.equal(reads.length,3);
  reads[2].resolve(previos);await next();assert.equal(reads.length,4);
  reads[3].resolve([nueva,...previos]);await lectura;
  assert.deepEqual(notices,['pedido-104']);assert.equal(toasts.length,1);assert.equal(sonidos,1);
  assert.equal(fields['ped-badge'].textContent,'104');assert.equal(recargas,0);
  visible=true;_pedidosPendientes=[{}];
  const otra=consultarActividadPedidos(true);
  reads[4].resolve([...previos,nueva,{id:105}]);await otra;
  assert.equal(fields['ped-badge-movil'].textContent,'106');
  assert.deepEqual(notices,['pedido-104','pedido-105']);assert.equal(recargas,1);
  const fin=consultarActividadPedidos(true);_pedidosPendientes=[];reads[5].resolve([]);await fin;
  assert.equal(fields['ped-badge-movil'].style.display,'none');
  assert.equal(fields['ped-badge'].textContent,'');
}
""")


def test_activity_guards_retry_after_failure_hidden_tab_permission_and_previous_session():
    node(ACTIVITY + r"""
async function run(){
  document.hidden=true;iniciarPollPedidos();callback();assert.equal(reads.length,0);
  document.hidden=false;callback();assert.equal(reads.length,1);
  reads[0].reject({status:503});await next();assert.equal(_pedidoPoll.inicializado,false);
  let retry=consultarActividadPedidos(true);reads[1].resolve(previos);await retry;
  assert.deepEqual(notices,[]);
  const old=consultarActividadPedidos(true);
  detenerPollPedidos();_versionSesion++;assert.equal(callback,null);
  const fresh=iniciarPollPedidos();reads[3].resolve([{id:5}]);await fresh;
  reads[2].resolve([{id:106},{id:7}]);await old;
  assert.deepEqual(notices,[]);assert.equal(fields['ped-badge'].textContent,'1');
  permitido=false;recibirAvisoPedido({id:120});consultarActividadPedidos(true);
  assert.equal(reads.length,4);assert.deepEqual(notices,[]);
  detenerPollPedidos();assert.equal(fields['ped-badge'].style.display,'none');
}
""")


def test_orders_error_keeps_existing_data_and_retry_clears_warning_on_success():
    node(PED_HARNESS + r"""
async function run(){
  let load=cargarPedidos();reads[0].reject({status:503});assert.equal(await load,false);
  assert.equal(_pedidosCache[0].id,9);assert.equal(fields['ped-reintentar'].hidden,false);
  assert(fields['ped-datos-estado'].textContent.includes('al d'));
  load=cargarPedidos();assert.equal(fields['ped-reintentar'].hidden,true);
  reads[1].resolve({items:[{id:10,estado:'recibido'}],total:1,activos:1});assert.equal(await load,true);
  assert.equal(fields['ped-datos-estado'].hidden,true);assert.equal(_pedidosCache[0].id,10);
}
""")


def test_old_orders_response_cannot_replace_newer_data_or_repaint_after_logout():
    node(PED_HARNESS + r"""
async function run(){
  let old=cargarPedidos(),current=cargarPedidos({silenciosa:true});
  assert.equal(reads[1].options.silenciosa,true);
  reads[1].resolve({items:[{id:10}],total:1,activos:1});await current;reads[0].resolve({items:[{id:99}]});await old;
  assert.deepEqual(rendered,[[10]]);
  old=cargarPedidos();_versionSesion++;reads[2].resolve({items:[{id:88}]});await old;
  assert.deepEqual(rendered,[[10]]);
}
""")


def test_order_form_catalog_is_loaded_only_when_opening_new_order():
    assert "prepararDatosNuevoPedido" not in section("function cargarPagina(p, opts)", "function activarPagina")
    assert "prepararDatosNuevoPedido();" in section("function abrirNuevoPedido()", "function cerrarNuevoPedido()")


def test_post_login_owner_mismatch_restores_login_and_preserves_queued_work():
    harness = r"""
const assert=require('node:assert/strict'),fields={},messages=[],reads=[];
let _versionSesion=1;
const document={getElementById:id=>fields[id]||={style:{display:'none'}}};
function mostrarErrorLogin(message){messages.push(message);}
function apiLecturaRecuperable(){return new Promise((resolve,reject)=>reads.push({resolve,reject}));}
function aplicarPostLogin(){const error=new Error('owner');error.code='PENDING_SALES_OWNER_MISMATCH';throw error;}
"""
    node(harness + section("function postLogin(usuario, opciones)", "function aplicarPermisosModulos") + r"""
async function run(){
  let login=postLogin();reads[0].resolve({id:2});assert.equal(await login,false);
  assert.equal(fields['login-screen'].style.display,'flex');assert.match(messages[0],/cuenta anterior/);
  fields['login-screen'].style.display='none';assert.equal(await postLogin({id:2}),false);
  assert.equal(fields['login-screen'].style.display,'flex');assert.equal(messages.length,2);
  login=postLogin();_versionSesion++;fields['login-screen'].style.display='none';
  reads[1].reject({code:'PENDING_SALES_OWNER_MISMATCH'});await login;
  assert.equal(fields['login-screen'].style.display,'none');assert.equal(messages.length,2);
}
""")


def test_logout_clears_local_business_cache_even_when_deferred_core_is_unavailable():
    cleanup = section("function limpiarClavesSesionCompartida()", "function limpiarSesionConBloqueo")
    for key in ("jacaranda_prods_cache", "jacaranda_pedido_contactos", "jacaranda_tab"):
        assert key in cleanup
    assert "jacaranda_pedidos_pendientes" not in cleanup
    assert "'jacaranda_ventas_pendientes'" in cleanup
    assert "if (!preservarVentasPendientes)" in cleanup


def test_expired_session_cleanup_preserves_pending_orders_and_their_owner():
    harness = r"""
const assert=require('node:assert/strict');
const order={id:'order-1',payload:{idempotency_key:'order-1'}};
const stored=new Map([['jacaranda_pedidos_pendientes',JSON.stringify([order])],['jacaranda_ventas_propietario','1'],
  ['jacaranda_token','token'],['jacaranda_refresh_token','refresh'],['jacaranda_prods_cache','cache']]);
const localStorage={getItem:key=>stored.get(key)||null,setItem:(key,value)=>stored.set(key,value),removeItem:key=>stored.delete(key)};
const window={};let preservarVentasPendientes=true,_fcmRegistroIntentado=true;
let _currentUser={id:1},TOKEN='token',_ventasPendientes=[],_ventasLegacyRevision=[];
const FCM_TOKEN_KEY='fcm';function clearPosDraft(){}
"""
    code = section("var VENTAS_QUEUE_OWNER_KEY", "function leerVentasPendientesLocal()")
    code += section("function limpiarClavesSesionCompartida()", "function limpiarSesionConBloqueo")
    code += Path("docs/js/jacaranda-core.js").read_text(encoding="utf-8")
    node(harness + code + r"""
async function run(){
  limpiarClavesSesionCompartida();await window.JacarandaCore.clearSensitiveCachesPreservingSales();
  assert.deepEqual(leerPedidosPendientesLocal(),[order]);assert.equal(stored.has('jacaranda_token'),false);
  assert.equal(stored.has('jacaranda_prods_cache'),false);
  actualizarPropietarioColasVentas();assert.equal(leerPropietarioColasVentas(),'1');
  const token=id=>'header.'+Buffer.from(JSON.stringify({sub:id})).toString('base64url')+'.signature';
  assert.throws(()=>verificarPropietarioColasVentas(token(2)),{code:'PENDING_SALES_OWNER_MISMATCH'});
  verificarPropietarioColasVentas(token(1));
  stored.set('jacaranda_pedidos_pendientes','[]');actualizarPropietarioColasVentas();
  assert.equal(leerPropietarioColasVentas(),'');
}
""")
    logout = section("function cerrarSesion(opciones)", "async function confirmarCerrarSesion()")
    assert "if (leerPedidosPendientesLocal().length) preservarVentasPendientes = true" in logout
    assert "ventasDetectadas || pedidosDetectados" in logout


def test_manual_logout_warns_before_closing_with_pending_orders():
    harness = r"""
const assert=require('node:assert/strict'),messages=[];
function leerPedidosPendientesLocal(){return [{id:'order-1'}];}
function confirmarAccion(options){messages.push(options);return Promise.resolve(true);}
function recuperarVentasIndexedDB(){throw Error('Logout continued despite pending orders');}
"""
    node(harness + section("async function confirmarCerrarSesion()", "// ─── Gestión de usuarios") + r"""
async function run(){await confirmarCerrarSesion();assert.equal(messages.length,1);
  assert.equal(messages[0].title,'Hay pedidos pendientes');}
""")


ORDER_SYNC_HARNESS = r"""
const assert=require('node:assert/strict'),requests=[];
const original={id:'order-1',payload:{idempotency_key:'order-1'}};
let _versionSesion=1,TOKEN='token',_pedidosPendientes=[original],_calPedVisible=false,_pedidoSyncPromise=null;
let stored=JSON.stringify(_pedidosPendientes);
const localStorage={getItem:()=>stored,setItem:(key,value)=>stored=value};
function asegurarPropietarioColasVentas(){return true;}function actualizarPropietarioColasVentas(){}
function verificarPropietarioColasVentas(){}
function exigirSesionColasVigente(version,token){if(version!==_versionSesion||!TOKEN||!token)throw Error('Session changed');}
function conBloqueoColasVentas(task){return Promise.resolve().then(()=>task(()=>true));}
function api(){return new Promise((resolve,reject)=>requests.push({resolve,reject}));}
function esErrorVentaNoReintentable(e){return e.status>=400&&e.status<500;}
function mensajeErrorPedido(e){return e.message||'Error';}
function toast(){}function renderPedidos(){}function cargarPedidos(){}
async function flush(){for(let i=0;i<10;i++)await Promise.resolve();}
"""


def test_order_sync_cannot_clear_pending_orders_after_session_expiry():
    code = section("function leerPedidosPendientesLocal()", "function hayColasVentasConPropietario()")
    code += section("function guardarPedidosPendientes()", "function guardarPedidoPendiente(pedido, versionSesion, tokenSesion)")
    code += section("function sincronizarPedidosPendientes(silencioso)", "function guardarPed()")
    node(ORDER_SYNC_HARNESS + code + r"""
async function run(){
  const second={id:'order-2',payload:{idempotency_key:'order-2'}};
  _pedidosPendientes.push(second);guardarPedidosPendientes();const before=stored;
  const sync=sincronizarPedidosPendientes(true);await flush();
  _versionSesion++;TOKEN='';_pedidosPendientes=[];requests[0].reject(new Error('401'));
  assert.equal(await sync,false);assert.equal(stored,before);assert.equal(requests.length,1);
}
""")


def test_order_sync_preserves_orders_added_while_a_request_is_pending():
    code = section("function leerPedidosPendientesLocal()", "function hayColasVentasConPropietario()")
    code += section("function guardarPedidosPendientes()", "function guardarPedidoPendiente(pedido, versionSesion, tokenSesion)")
    code += section("function sincronizarPedidosPendientes(silencioso)", "function guardarPed()")
    node(ORDER_SYNC_HARNESS + code + r"""
async function run(){
  const sync=sincronizarPedidosPendientes(true);await flush();
  const added={id:'order-2',payload:{idempotency_key:'order-2'}};
  stored=JSON.stringify([original,added]);requests[0].resolve({id:1});await sync;
  assert.deepEqual(_pedidosPendientes,[added]);assert.deepEqual(JSON.parse(stored),[added]);
}
""")


def test_pending_order_writes_share_the_login_lock_and_reject_an_old_account_tab():
    harness = r"""
const assert=require('node:assert/strict');
let _versionSesion=1,TOKEN='old-token',_pedidosPendientes=[],tail=Promise.resolve();
const stored=new Map([['jacaranda_token',TOKEN]]);
const localStorage={getItem:key=>stored.get(key)||null,setItem:(key,value)=>stored.set(key,value)};
function conBloqueoColasVentas(task){const job=tail.then(()=>task(()=>true));tail=job.catch(()=>{});return job;}
function exigirSesionColasVigente(version,token){
  if(version!==_versionSesion||token!==TOKEN||stored.get('jacaranda_token')!==TOKEN)throw Error('Session changed');}
function verificarPropietarioColasVentas(){}function asegurarPropietarioColasVentas(){return true;}
function actualizarPropietarioColasVentas(){}function nuevaClaveIdempotencia(){throw Error('Key already supplied');}
async function flush(){for(let i=0;i<10;i++)await Promise.resolve();}
"""
    code = section("function leerPedidosPendientesLocal()", "function hayColasVentasConPropietario()")
    code += section("function ordenarValorHuella(", "function diferenciaFechasVentaLegacy(")
    code += section("function errorPendientePorRevisar(", "function mismaVentaPendiente(")
    code += section("function guardarPedidosPendientes()", "function pedidosPendientesComoCache()")
    node(harness + code + r"""
async function run(){
  let release;const held=conBloqueoColasVentas(()=>new Promise(resolve=>release=resolve));await flush();
  const pending=guardarPedidoPendiente({idempotency_key:'late'},1,'old-token');
  await flush();assert.equal(stored.has('jacaranda_pedidos_pendientes'),false);
  stored.set('jacaranda_token','new-token');release();await held;
  await assert.rejects(pending,/Session changed/);assert.equal(stored.has('jacaranda_pedidos_pendientes'),false);
  stored.set('jacaranda_token','old-token');
  stored.set('jacaranda_pedidos_pendientes',JSON.stringify([{id:'existing',payload:{idempotency_key:'existing'}}]));
  await guardarPedidoPendiente({idempotency_key:'mine'},1,'old-token');
  await guardarPedidoPendiente({idempotency_key:'mine'},1,'old-token');
  await assert.rejects(guardarPedidoPendiente({idempotency_key:'mine',anticipo:10},1,'old-token'),
    {code:'REVISAR_PENDIENTE'});
  assert.deepEqual(leerPedidosPendientesLocal()[1].payload,{idempotency_key:'mine'});
  assert.deepEqual(leerPedidosPendientesLocal().map(p=>p.id),['existing','mine']);
}
""")


def test_sensitive_cache_cleanup_finishes_before_releasing_the_session_queue_lock():
    cleanup = section("function limpiarSesionConBloqueo(exigirBloqueoVigente)", "var limpiezaSesionCompartida =")
    after = section("limpiezaSesionCompartida.then(function(limpiada)", "if (navigator.serviceWorker && navigator.serviceWorker.controller)")
    assert "if (leerPedidosPendientesLocal().length) preservarVentasPendientes = true" in cleanup
    assert "return Promise.resolve(limpiezaCore()).then(function() { return true; })" in cleanup
    assert "clearSensitiveCaches" not in after
    for start, end in (
        ("function guardarPedidoPendiente(pedido, versionSesion, tokenSesion)", "function pedidosPendientesComoCache()"),
        ("function sincronizarPedidosPendientes(silencioso)", "function guardarPed()"),
        ("function borrarPedidoLocal(localId)", "function "),
    ):
        if end == "function ":
            offset = HTML.index(start)
            code = HTML[offset:HTML.index(end, offset + len(start))]
        else:
            code = section(start, end)
        assert "conBloqueoColasVentas(function(exigirBloqueoVigente)" in code
        assert "exigirSesionColasVigente(" in code


def test_mobile_refresh_only_reports_success_after_actual_reads_complete():
    harness = r"""
const assert=require('node:assert/strict'),handlers={},loads=[],messages=[];
let _versionSesion=1;
const window={scrollY:0},localStorage={getItem:()=> 'pos'},document={addEventListener:(n,fn)=>handlers[n]=fn};
function moduloDesactivado(){return false;}function paginaDesactivada(){return false;}
function activarPagina(p){return p;}function apiCacheInvalidate(){}
function setTimeout(fn){queueMicrotask(fn);}function programarCargaPagina(){return ()=>{};}
function cargarPagina(){return new Promise((resolve,reject)=>loads.push({resolve,reject}));}
function reportarErrorPagina(){}function toast(message){messages.push(message);}
function pull(){handlers.touchstart({target:{closest:()=>null},touches:[{clientY:100,clientX:10}]});
  handlers.touchend({changedTouches:[{clientY:240,clientX:10}]});}
async function flush(){for(let i=0;i<15;i++)await Promise.resolve();}
"""
    code = section("function go(p, opts)", "function activarConTeclado")
    code += section("var _pullStart = 0;", "// Register Service Worker for PWA")
    node(harness + code + r"""
async function run(){
  pull();await flush();assert.equal(messages.length,0);loads[0].resolve([false,true]);await flush();assert.equal(messages.length,0);
  pull();await flush();loads[1].resolve(true);await flush();assert.deepEqual(messages,['Actualizado']);
  pull();await flush();_versionSesion++;loads[2].resolve(true);await flush();assert.equal(messages.length,1);
  pull();await flush();loads[3].reject(new Error('temporary'));await flush();assert.equal(messages.length,1);
}
""")


def test_installed_version_waits_for_an_idle_safe_pos_and_ignores_other_workers():
    program = section("var _actualizandoApp = false;", "function mostrarBotonActualizarApp")
    node(r"""
const assert=require('node:assert/strict'),controller={},navigator={onLine:true,serviceWorker:{controller}};
let now=200000;Date.now=()=>now;const reloads=[];
const window={indexedDB:{}},texto={textContent:''},btn={},aviso={querySelector:()=>btn};
let modal=null,pagina={id:'pos'};
const document={hidden:false,activeElement:null,querySelector:s=>s==='.page.on'?pagina:modal,
  getElementById:id=>id==='app-update-text'?texto:aviso};
let TOKEN='test',_currentUser={},APP_BUILD='jacaranda-v137',_offline=false,_sincronizandoVentas=false,
  _pedidoSyncPromise=null,_ventasPendientes=[],_ventasLegacyRevision=[],_pedidosPendientes=[],
  _ultimaRecuperacionVentasCompleta=true,cart=[],cafCart=[],_ventaEnProceso=false,_cafEnProceso=false,
  _cafPagoGuardando=false,_pedidoEnProceso=false,_loginEnCurso=false;
const api={},localVentas=[],localPedidos=[];
function leerVentasPendientesLocal(){return localVentas;}function leerPedidosPendientesLocal(){return localPedidos;}
function leerVentasLegacyRevision(){return [];} function setInterval(){return 1;} function clearInterval(){}
function recargarAppConCacheBuster(build){reloads.push(build);}
""" + program + r"""
async function run(){
  const send=(build,source=controller)=>recibirVersionApp({source,data:{type:'VERSION_INSTALADA',build}});
  send('jacaranda-v137');send('jacaranda-v130');send('jacaranda-v138',{});assert.equal(_versionAppLista,'');
  cart.push({});send('jacaranda-v138');now+=60001;actualizarVistaVersionApp();assert(btn.disabled);
  assert.deepEqual(reloads,[]);cart.length=0;localVentas.push({});actualizarVistaVersionApp();assert(btn.disabled);
  localVentas.length=0;localPedidos.push({});aplicarVersionAppLista();assert.deepEqual(reloads,[]);localPedidos.length=0;
  _ultimaRecuperacionVentasCompleta=false;aplicarVersionAppLista();_ultimaRecuperacionVentasCompleta=true;
  _ventaEnProceso=true;aplicarVersionAppLista();_ventaEnProceso=false;api.escriturasEnCurso=1;aplicarVersionAppLista();api.escriturasEnCurso=0;
  modal={};aplicarVersionAppLista();modal=null;navigator.onLine=false;aplicarVersionAppLista();navigator.onLine=true;
  pagina.id='corte';actualizarVistaVersionApp();pagina.id='pos';_edicionFueraCaja=true;actualizarVistaVersionApp();
  _edicionFueraCaja=false;document.hidden=true;actualizarVistaVersionApp();document.hidden=false;
  assert.deepEqual(reloads,[]);actualizarVistaVersionApp();actualizarVistaVersionApp();
  assert.deepEqual(reloads,['jacaranda-v138']);
}
""")


def test_offline_notice_is_visible_before_selecting_a_product_and_preserves_pending_actions():
    pos = section('<div class="page" id="pos">', '<!-- CAFETERIA -->')
    assert pos.index('id="pos-offline-banner"') < pos.index('id="pos-products"') < pos.index('id="pos-ticket-panel"')
    assert 'id="pos-ticket-aviso"' in pos
    assert 'id="mc-conexion"' in HTML
    node(r"""
const assert=require('node:assert/strict'),fields={},navigator={onLine:false};
const document={getElementById:id=>fields[id]||={style:{},textContent:'',disabled:false,hidden:true}};
let _offline=true,_catalogoPOSLocal=true,_ventasPendientes=[],_ventasLegacyRevision=[],acciones=[];
function revisarSiguienteVentaLegacy(){acciones.push('revisar');}
function apiCacheInvalidate(path){acciones.push(path);}
function cargarPOSProductos(){acciones.push('productos');}
function sincronizarVentas(){acciones.push('sincronizar');}
""" + section("function actualizarBannerOffline()", "function guardarVentasPendientesLocal()")
         + section("function accionVentasPendientes()", "function claveVentaPendienteCompartida") + r"""
async function run(){
  actualizarBannerOffline();
  assert.equal(fields['pos-offline-banner'].style.display,'block');
  assert(fields['pos-pending-info'].hidden);assert(fields['pos-pending-action'].disabled);
  assert(!fields['mc-conexion'].hidden && !fields['pos-ticket-aviso'].hidden);
  navigator.onLine=true;_offline=false;actualizarBannerOffline();
  assert.equal(fields['pos-pending-label'].textContent,'Catálogo guardado');
  accionVentasPendientes();assert.deepEqual(acciones,['/punto-de-venta/catalogo','productos']);
  _catalogoPOSLocal=false;actualizarBannerOffline();
  assert.equal(fields['pos-offline-banner'].style.display,'none');
  assert(fields['mc-conexion'].hidden && fields['pos-ticket-aviso'].hidden);
  _ventasPendientes=[{}];actualizarBannerOffline();accionVentasPendientes();
  assert.equal(acciones[2],'sincronizar');assert.equal(fields['pos-pending-noun'].textContent,'venta pendiente');
  _ventasLegacyRevision=[{}];actualizarBannerOffline();accionVentasPendientes();
  assert.equal(acciones[3],'revisar');assert.equal(fields['pos-pending-count'].textContent,2);
  assert.equal(fields['pos-pending-action'].textContent,'Revisar');
}
""")
