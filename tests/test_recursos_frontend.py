"""Browser dependencies and loyalty card actions with a local DOM harness."""

from pathlib import Path
import shutil
import subprocess

import pytest

HTML = (Path(__file__).resolve().parents[1] / "docs/index.html").read_text(encoding="utf-8")


def function(name):
    start = HTML.index("function " + name + "(")
    return HTML[start:HTML.index("\n}", start) + 2]


def run(names, body):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required")
    script = "const assert = require('node:assert/strict');\n" + "\n".join(function(name) for name in names)
    script += "\n(async () => {\n" + body + "\n})().catch(e => {console.error(e); process.exitCode=1;});"
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_recursos_bajo_demanda_comparten_la_carga_y_permiten_reintentar():
    head = HTML[:HTML.index("</head>")]
    assert "chart.umd" not in head and "jspdf.umd" not in head
    run(["loadScriptOnce", "ensureJsPDF"], """
const scripts=[];
global.window={};
global.JSPDF_SRC='pdf.js';
global._scriptLoads={};
global.document={createElement:()=>({remove(){this.removed=true;}}),head:{appendChild:s=>scripts.push(s)}};
const request=ensureJsPDF();
assert.equal(ensureJsPDF(),request);
assert.equal(scripts.length,1);
scripts[0].onerror();
await assert.rejects(request,/conexión/);
assert.ok(scripts[0].removed);
const invalid=ensureJsPDF();
scripts[1].onload();
await assert.rejects(invalid,/no disponible/);
assert.ok(scripts[1].removed);
const retry=ensureJsPDF();
window.jspdf={jsPDF:class {}};
scripts[2].onload();
await retry;
await ensureJsPDF();
assert.equal(scripts.length,3);
assert.ok(!scripts[2].removed);
""")


def test_tarjeta_utiliza_imagen_visible_y_solo_reintenta_si_fallo():
    assert "qrcode@1.5.4" not in HTML and "dibujarQR(" not in HTML
    assert 'id="cliente-publico-qr-img" crossorigin="anonymous"' in HTML
    run(["imagenTarjetaCliente", "generarTarjetaClientePublicoDataUrl"], """
const events={}, fallback={style:{}}, img={style:{},complete:true,naturalWidth:220,src:'prueba/qr.svg',
  addEventListener(k,f){events[k]=f;},removeEventListener(k,f){assert.equal(events[k],f);delete events[k];}};
global.document={getElementById:id=>id==='cliente-publico-qr-img'?img:fallback};
global._clientePublicoActual={nombre:'Uno'};
global.crearTarjetaClientePublicoDataUrl=(cliente,qr)=>{assert.equal(qr,img);return cliente.nombre;};
assert.equal(await generarTarjetaClientePublicoDataUrl(),'Uno');
assert.equal(img.src,'prueba/qr.svg');
img.naturalWidth=0;
const fallo=generarTarjetaClientePublicoDataUrl();
assert.ok(img.src.startsWith('prueba/qr.svg?reintento='));
events.error();
await assert.rejects(fallo,/cargar el QR/);
assert.deepEqual(events,{});
const retry=generarTarjetaClientePublicoDataUrl();
events.load();
assert.equal(await retry,'Uno');
assert.equal(fallback.style.display,'none');
assert.equal(img.style.display,'block');
assert.deepEqual(events,{});
img.complete=false;
const old=img.src;
const pending=generarTarjetaClientePublicoDataUrl();
assert.equal(img.src,old);
global._clientePublicoActual={nombre:'Dos'};
events.load();
await assert.rejects(pending);
assert.deepEqual(events,{});
""")


def test_cancelar_la_hoja_de_compartir_no_abre_whatsapp():
    run(["compartirTarjetaClientePublico"], """
let opened=0, shared=0;
global._clientePublicoActual={tarjeta_qr:'abc',url_publica:'test'};
global.mensajeTarjetaCliente=()=> 'Prueba';
global.generarTarjetaClientePublicoDataUrl=()=>Promise.resolve('png');
global.nombreArchivoTarjetaCliente=()=> 'test.png';
global.dataUrlToBlob=()=> 'blob';
global.File=class {};
global.abrirWhatsAppConFallback=()=>opened++;
global.toast=()=>{};
Object.defineProperty(global,'navigator',{value:{canShare:()=>true,
  share:()=>{shared++;return Promise.reject({name:'AbortError'});}}});
await compartirTarjetaClientePublico();
assert.equal(shared,1);
assert.equal(opened,0);
""")


COTIZACION = [
    "redondearCentavosMitadPar", "ivaFacturaPorLinea", "importePartidaCentavos",
    "recompensaLealtadActiva", "descuentoRecompensaCarrito", "_cartTotal",
    "_cartResumenCotizacion", "_textoCotizacion",
]


def test_la_cotizacion_y_el_cobro_respetan_la_misma_recompensa_y_los_centavos():
    run(COTIZACION, """
global.POS_FACTURA_IVA_TASA=0.08;
global._posFacturaIvaActiva=true;
global._canjearRecompensaLealtad=true;
global._clienteRecompensaActual={disponibles:1};
global._clienteCotizacion=()=>'Cliente';
global.fmt=n=>n.toFixed(2);
global.cart=[{n:'Pastel chico limón',q:1,p:50,desc:0},{n:'Pastel chico fresa',q:1,p:100,desc:80}];
for (const orden of [cart,cart.slice().reverse()]) {
  global.cart=orden;
  const resumen=_cartResumenCotizacion();
  const premio=resumen.items.find(i=>i.recompensa>0);
  assert.equal(premio.nombre,'Pastel chico limón');
  assert.deepEqual([resumen.bruto,resumen.descuento,resumen.subtotal,resumen.iva,resumen.total],
    [150,130,20,1.6,21.6]);
  assert.equal(premio.total,0);
  assert.equal(_cartTotal().toFixed(2),'21.60');
  const texto=_textoCotizacion('COT',resumen);
  assert.ok(texto.includes('$21.60') && texto.includes('sujeta a validación'));
}
global.cart=[{n:'Chico',q:3,p:0.10,desc:0.30},{n:'Otro chico',q:2,p:10,desc:0.01}];
assert.equal(descuentoRecompensaCarrito().indice,1);
assert.equal(_cartResumenCotizacion().total,10.79);
global.cart=[{n:'Chico',q:1,p:5,desc:4.5},{n:'Otro chico',q:1,p:5,desc:0}];
assert.equal(descuentoRecompensaCarrito().indice,0);
assert.equal(_cartResumenCotizacion().recompensa,0.5);
assert.equal(_cartResumenCotizacion().total,5.40);
global._canjearRecompensaLealtad=false;
global.cart=[{n:'Alfajor',p:22.50,q:2,desc:6.75}];
assert.equal(_cartResumenCotizacion().total,41.31);
assert.ok(!_textoCotizacion('COT',_cartResumenCotizacion()).includes('recompensa'));
global._posFacturaIvaActiva=false;
assert.equal(_cartResumenCotizacion().total,38.25);
""")


def test_cotizaciones_en_curso_no_se_envian_dos_veces_ni_tras_cambiar_el_cliente_o_la_sesion():
    run(["prepararCotizacion", "descargarCotizacionPDF", "enviarCotizacionWhatsApp", "_puedeCompartirArchivoNativo"], """
const sel={value:1}, descargas=[], avisos=[];
let liberar, compartidas=0;
global._versionSesion=1;
global._posFacturaIvaActiva=false;
global._posCanal='mostrador';
global._cotizacionEnCurso=null;
global.cart=[{n:'Pan',p:10,q:1}];
global.document={getElementById:id=>id==='pos'?{classList:{contains:()=>true}}:sel};
global._clienteCotizacion=()=> 'Cliente';
global.descuentoRecompensaCarrito=()=>({base:0});
global._crearCotizacionPDF=()=>({blob:'pdf',filename:'test.pdf'});
global.ensureJsPDF=()=>new Promise(resolve=>liberar=resolve);
global._descargarBlob=b=>descargas.push(b);
global.toast=msg=>avisos.push(msg);
for (const cambiar of [()=>sel.value++,()=>cart[0].q++,()=>_versionSesion++]) {
  const anterior=descargarCotizacionPDF();
  cambiar();
  liberar();
  await anterior;
  assert.equal(descargas.length,0);
}
const pdf=descargarCotizacionPDF();
assert.equal(descargarCotizacionPDF(),undefined);
liberar();
await pdf;
assert.deepEqual(descargas,['pdf']);
global._textoCotizacion=()=> 'Cotización';
global.File=class {};
Object.defineProperty(global,'navigator',{value:{userAgent:'Macintosh',maxTouchPoints:5,canShare:()=>true,
  share:()=>{compartidas++;return Promise.reject({name:'AbortError'});}}});
const compartir=enviarCotizacionWhatsApp();
liberar();
await compartir;
assert.equal(compartidas,1);
assert.deepEqual(descargas,['pdf']);
assert.equal(avisos.at(-1),'Preparando cotización...');
assert.equal(_cotizacionEnCurso,null);
""")
