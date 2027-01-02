"""Ejecuta la bandeja con DOM mínimo, temporizadores manuales y sin acceso a la red."""

from pathlib import Path
import shutil
import subprocess

import pytest


HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const callbacks = new Map(), timers = new Map(), calls = [];
let sequence = 0, refreshCount = 0;
global.setTimeout = (cb,delay) => { timers.set(++sequence, {cb,delay}); return sequence; };
global.clearTimeout = id => { timers.delete(id); };
const crypto = require('node:crypto').webcrypto;
class Node {
  constructor(tag) {
    this.tag=tag; this.children=[]; this.dataset={}; this.events={}; this.value='';
    this.checked=false; this.hidden=false; this.open=false;
    this.classList={add(){},remove(){},contains(){return false;}};
  }
  set textContent(text) { this.caption=text; this.children=[]; }
  get textContent() { return [this.caption || '', ...this.children.map(c=>c.textContent)].join(' ').trim(); }
  get childElementCount() {return this.children.length}
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children=children; this.caption=''; }
  setAttribute(name,value) { this[name]=value; }
  addEventListener(name,callback) { this.events[name]=callback; }
  showModal() { this.open=true; }
  close() { this.open=false; }
  querySelector(){return null;}
  focus(){}
}
const nodes={};
const get=id=>nodes[id] ||= new Node(id);
const body=get('ue-body');
const all=n=>[n,...n.children.flatMap(all)];
const find=(tag,label='')=>{
  const result=all(body).find(n=>n.tag===tag && (!label || n.textContent.includes(label)));
  assert.ok(result,'Falta '+tag+' '+label+' en '+body.textContent);
  return result;
};
const btn=text=>find('button',text);
const click=text=>btn(text).events.click();
const check=()=>{const box=find('input');box.checked=true;box.events.change()};
const settled=()=>new Promise(resolve=>setImmediate(resolve));
const events=(name,cb)=>callbacks.set(name,cb);
global.document={body:new Node('body'),hidden:false,createElement:tag=>new Node(tag),
  addEventListener:events, getElementById:get,querySelectorAll:()=>[get('ue-abrir')]};
global.window={addEventListener:events};
Object.defineProperty(global,'navigator',{configurable:true,value:{onLine:true}});
global.TOKEN='test';
global._currentUser={id:12,permisos_modulos:{pos:'editar'}};
global._versionSesion=7;global._posCanal='uber_eats';
global.cerrarModal=()=>{};global.esAdminActual=()=>true;global.moduloDesactivado=()=>false;
global.cargarPOSProductos=async()=>{refreshCount++;return true;};
let mode='off', state='nuevo', revision='a', storeEvent=null;
const actions = {nuevo:['aceptar','rechazar'],preparacion:['listo','cancelar'],concluido:['registrar'],registrado:[]};
let resolveAction;
global.api=async(method,path,data,_retry,headers,version,opts)=>{
  assert.equal(version,7);
  assert.ok(opts.silenciosa);
  assert.ok(path.startsWith('/uber-eats/operacion/'));
  calls.push({method,path,data});
  if (path.endsWith('/estado')) return {modo:mode,pedidos:mode==='operate',
    motivos:{ITEM_ISSUE:'Producto no disponible', STORE_CLOSED:'Tienda cerrada'}};
  assert.equal(mode,'operate','El ensayo no debe consultar un pedido ni enviarlo');
  const summary={id:'pedido-1',estado:state,recibido:1700011100,evento:revision};
  if (path.endsWith('/pedidos')) return {activos:state==='registrado'?0:1,pedidos:[summary],aviso_tienda:storeEvent};
  if (path.endsWith('/tienda')) return {status:'OFFLINE'};
  if (method==='POST') return new Promise(resolve=>{resolveAction=resolve;});
  return {...summary,numero:'Ejemplo',total:'80.00',notas:['<img onerror=error>'],alertas:[],
     articulos:[],acciones:actions[state],revision};
};
const launch=async()=>{get('ue-abrir').events.click();await settled()};
const live=async()=>{
  mode='operate';window.UberCaja.start();await settled();await launch();
  click('Pedido pedido-1');await settled();
};
const writes=()=>calls.filter(c=>c.method==='POST');
"""
SOURCE = Path("docs/js/uber-caja.js").read_text(encoding="utf-8")


def run_js(test):
    exe = shutil.which("node")
    if not exe:
        pytest.skip("Node requerido para pruebas de caja")
    script = HARNESS + SOURCE + "\n(async()=>{\n" + test + "\n})().catch(e=>{console.error(e);process.exitCode=1});"
    result = subprocess.run([exe, "-"], input=script, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_ensayo_sin_tienda_y_sin_persistencia():
    run_js("""
    await launch();
    assert.equal(get('ue-entrada').hidden,false);
    click('Ensayar un pedido');
    assert.match(body.textContent,/Alergia/);
    click('Rechazar pedido');
    assert.match(body.textContent,/No se enviará nada a Uber/);
    assert.ok(btn('Confirmar ensayo').disabled);
    check();
    assert.ok(btn('Confirmar ensayo').disabled);
    const reason=find('select');
    reason.value='ITEM_ISSUE';reason.events.change();
    assert.equal(btn('Confirmar ensayo').disabled,false);
    click('Confirmar ensayo');
    assert.match(body.textContent,/Rechazado/);
    click('Volver a practicar');
    for(const verb of ['Aceptar pedido','Marcar como listo']){
      click(verb); check(); click('Confirmar ensayo');
    }
    assert.match(body.textContent,/Ensayo terminado/);
    get('ue-cerrar').events.click();
    assert.equal(body.textContent,'');
    assert.ok(calls.every(c=>c.method==='GET' && c.path.endsWith('/estado')));
    assert.equal(timers.size,0);
    assert.equal(refreshCount,0);
    """)


def test_un_solo_envio_y_sin_datos_al_cambiar_usuario():
    run_js("""
    await live();
    assert.ok(!get('ue-alerta').hidden);
    assert.ok(body.textContent.includes('<img onerror=error>'));
    click('Aceptar pedido');
    check();
    const submit=btn('Confirmar');
    submit.events.click();submit.events.click();
    assert.equal(writes().length,1);
    assert.equal(writes()[0].data.revision,'a');
    assert.equal(writes()[0].data.accion,'aceptar');
    ++global._versionSesion;window.UberCaja.reset();
    resolveAction({estado:'confirmada'});
    await settled();
    assert.equal(get('ue-panel').open,false);
    assert.equal(body.textContent,'');
    assert.equal(get('ue-noticia').textContent,'');
    assert.equal(timers.size,0);
    assert.equal(get('ue-alerta').hidden,true);
    """)


def test_cambio_de_pedido_y_desconexion_invalidan_revision():
    run_js("""
    await live();
    click('Aceptar pedido');check();
    const old=btn('Confirmar');
    revision='b';
    await [...timers.values()].find(t=>t.delay===15000).cb();
    assert.match(body.textContent,/cambió/);
    old.events.click();
    assert.equal(writes().length,0);
    click('Volver a consultar');await settled();
    click('Rechazar pedido');
    const select=find('select');
    select.value='STORE_CLOSED'; select.events.change(); check();
    const next=btn('Confirmar');
    navigator.onLine=false;callbacks.get('offline')();
    next.events.click();
    assert.equal(writes().length,0);
    assert.doesNotMatch(body.textContent,/Confirmar/);
    """)


def test_venta_refresca_existencias_solo_al_confirmarse():
    run_js("""
    state='concluido';await live();
    click('Registrar venta pendiente');
    assert.match(body.textContent,/no se capturó a mano/);
    check();click('Confirmar');
    assert.equal(refreshCount,0);
    state='registrado'; revision='b';
    resolveAction({estado:'por_conciliar',folio:'UE-1'});
    await settled();
    assert.equal(refreshCount,1);
    assert.equal(writes().length,1);
    assert.match(get('ue-noticia').textContent,/Sin cobro en caja/);
    assert.doesNotMatch(body.textContent,/Registrar venta pendiente/);
    """)


def test_aviso_de_tienda_solo_dispara_una_consulta_por_cambio():
    run_js("""
    mode='operate';storeEvent='a';window.UberCaja.start();await settled();
    assert.match(get('ue-aviso').textContent,/Tienda en pausa/);
    const poll=()=>[...timers.values()].find(t=>t.delay===15000).cb();
    await poll();
    assert.equal(calls.filter(c=>c.path.endsWith('/tienda')).length,1);
    storeEvent='b';await poll();
    assert.equal(calls.filter(c=>c.path.endsWith('/tienda')).length,2);
    assert.equal(writes().length,0);
    """)
