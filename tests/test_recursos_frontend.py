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
