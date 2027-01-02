"""Conteo en el navegador con la implementación real y un servidor simulado."""

from pathlib import Path
import shutil
import subprocess

import pytest


COMPONENT = Path("docs/js/conteo.js").read_text(encoding="utf-8")
HARNESS = r"""
const assert=require('node:assert/strict');
const campos={}, lecturas=[], escrituras=[], confirmaciones=[], avisos=[];
let _versionSesion=1,aceptar=true;
const window={_permisos:{inv:'editar'}};
const document={getElementById:id=>campos[id]||={value:'',textContent:'',checked:false,innerHTML:'',
  setAttribute(k,v){this[k]=v},focus(){this.enfocado=true},scrollIntoView(){this.visible=true}}};
function escHtml(s){return String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;')}
function toast(m){avisos.push(m)}
function cargarProductos(){}
function cargarPOSProductos(){}
function apiLecturaRecuperable(url){
  assert.equal(url,'/inventario/existencias');
  return new Promise((resolve,reject)=>lecturas.push({resolve,reject}));
}
function api(method,url,body){
  assert.equal(method,'POST');assert.equal(url,'/inventario/conteo-nocturno');
  return new Promise((resolve,reject)=>escrituras.push({body,resolve,reject}));
}
function confirmarAccion(opciones){confirmaciones.push(opciones);return Promise.resolve(aceptar);}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const catalogo=(stock=10)=>({productos:[
  {id:31,nombre:'Pan <grande>',stock_actual:String(stock)},
  {id:33,nombre:'Brioche',stock_actual:'5.0000'},
  {id:77,nombre:'Galleta',stock_actual:'0'},
  {id:90,nombre:'Fracción heredada',stock_actual:'3.5000'}
]});
function editar(i,str){
  const input=elementoConteo('real-'+i);input.value=str;calcDifConteo(i,input);
}
async function iniciar(){
  const carga=cargarConteo();lecturas[0].resolve(catalogo());await carga;
}
"""


def node(example):
    executable = shutil.which("node")
    if not executable:
        pytest.skip("Requiere Node")
    script = HARNESS + COMPONENT + "\n(async()=>{\n" + example + r"""
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run([executable, "-e", script], capture_output=True, text=True, timeout=12)
    assert result.returncode == 0, result.stderr


def test_blank_and_invalid_values_do_not_become_zero_or_round():
    node(r"""
await iniciar();
assert(elementoConteo('list').innerHTML.includes('Pan &lt;grande>'));
assert(elementoConteo('real-3').disabled);
assert(elementoConteo('guardar').disabled);await guardarConteo();
for (const valor of ['0.9','-1','1e2','no','100000000']) {
  editar(0,valor);await guardarConteo();
  assert.equal(elementoConteo('real-0')['aria-invalid'],'true');
  assert(elementoConteo('estado').textContent.includes('enteras'));
}
editar(0,'');editar(1,'0');editar(2,'  ');
assert.equal(escrituras.length,0);
aceptar=false;await guardarConteo();
assert.equal(escrituras.length,0);assert.equal(confirmaciones[0].detail,'Brioche · 5 → 0');
aceptar=true;const guarda=guardarConteo();await guardarConteo();await tick();
assert.equal(escrituras.length,1);
assert.deepEqual(escrituras[0].body,[{producto_id:33,cantidad_contada:0,cantidad_esperada:5}]);
escrituras[0].resolve({mensaje:'Guardado'});await tick();lecturas[1].reject(new Error());await guarda;
assert.deepEqual(avisos,['Guardado']);assert.equal(_filasConteo.length,0);
assert(elementoConteo('guardar').disabled);
""")


def test_conflict_reloads_and_requires_explicit_revision_without_losing_other_counts():
    node(r"""
await iniciar();editar(0,'8');editar(1,'5');
assert(hayConteoAbierto());
elementoConteo('buscar').value='brioche';filtrarConteo();
assert(elementoConteo('fila-0').hidden);
const guarda=guardarConteo();await tick();
escrituras[0].reject({status:409,message:'Cambió la existencia de Pan'});await tick();
lecturas[1].resolve(catalogo(9));await guarda;
assert.equal(_filasConteo[0].texto,'8');assert(_filasConteo[0].revisar);
assert.equal(_filasConteo[1].texto,'5');assert(!_filasConteo[1].revisar);
assert(!elementoConteo('fila-0').hidden);
await guardarConteo();assert.equal(escrituras.length,1);assert(elementoConteo('real-0').enfocado);
const recarga=cargarConteo();lecturas[2].resolve(catalogo(9));await recarga;
assert(_filasConteo[0].revisar);
editar(0,'7');const otra=guardarConteo();await tick();
assert.deepEqual(escrituras[1].body,[
  {producto_id:31,cantidad_contada:7,cantidad_esperada:9},
  {producto_id:33,cantidad_contada:5,cantidad_esperada:5}
]);
escrituras[1].reject({status:0});await otra;
assert(elementoConteo('estado').textContent.includes('No se confirmó'));
assert(elementoConteo('guardar').disabled);await guardarConteo();assert.equal(escrituras.length,2);
""")


def test_disabled_inactive_or_fractional_rows_and_prior_sessions_cannot_submit():
    node(r"""
await iniciar();editar(0,'3');editar(1,'1');editar(2,'0');
const nueva=cargarConteo(),datos=catalogo('2.5000');
datos.productos.splice(1,1);lecturas[1].resolve(datos);await nueva;
assert(elementoConteo('estado').textContent.includes('Brioche (1)'));
assert(elementoConteo('estado').textContent.includes('Pan <grande> (3)'));
assert.equal(_filasConteo[0].texto,'');assert.equal(_filasConteo[1].texto,'0');
assert(elementoConteo('real-0').disabled);
window._permisos.inv='ver';await guardarConteo();assert.equal(escrituras.length,0);
const lectura=cargarConteo();lecturas[2].resolve(catalogo());await lectura;
assert(elementoConteo('guardar').hidden);assert(elementoConteo('real-1').disabled);
window._permisos.inv='editar';
const vieja=cargarConteo();_versionSesion++;reiniciarConteo();lecturas[3].resolve(catalogo());await vieja;
assert.equal(_filasConteo.length,0);assert.equal(elementoConteo('buscar').value,'');
""")


def test_logout_before_confirmation_or_after_sending_does_not_repaint_or_retry():
    node(r"""
await iniciar();editar(0,'9');const canceled=guardarConteo();_versionSesion++;reiniciarConteo();
await canceled;assert.equal(escrituras.length,0);assert(!hayConteoAbierto());
const siguiente=cargarConteo();lecturas[1].resolve(catalogo());await siguiente;
editar(0,'10');const enviado=guardarConteo();assert.equal(escrituras.length,1);
_versionSesion++;reiniciarConteo();escrituras[0].resolve({mensaje:'Sesión previa'});await enviado;
assert.deepEqual(avisos,[]);assert.equal(lecturas.length,2);assert.equal(_filasConteo.length,0);
""")
