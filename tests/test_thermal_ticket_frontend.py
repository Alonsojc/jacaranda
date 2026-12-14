"""Regresiones para imprimir tickets de 58 mm con Easy POS Print."""

from pathlib import Path
import shutil
import subprocess

import pytest


HTML = Path("docs/index.html").read_text(encoding="utf-8")


def _segment(start: str, end: str) -> str:
    return HTML[HTML.index(start):HTML.index(end, HTML.index(start))]


def test_ticket_modal_only_offers_easy_pos_print():
    modal = _segment("<!-- MODAL: Ticket confirmación / ver ticket -->", "<!-- MODAL: Usuario -->")
    assert 'id="mt-easy-pos-print-btn"' in modal
    assert "Enviar a Easy POS" in modal
    assert 'onclick="enviarTicketAEasyPosPrint()"' in modal
    assert "Guardar PDF" in modal
    assert 'onclick="imprimirTicket()"' not in modal
    assert "Thermer" not in HTML
    assert "thermer://" not in HTML


def test_ticket_actions_stay_outside_the_scrollable_details():
    modal = _segment("<!-- MODAL: Ticket confirmación / ver ticket -->", "<!-- MODAL: Correccion de ticket -->")
    details, actions = modal.split('<div class="ticket-modal-actions">', 1)
    assert 'class="ticket-modal-body" id="mt-body" tabindex="0"' in details
    assert 'id="mt-productos"' in details
    assert 'onclick="cancelarVentaActual()"' in details
    assert 'id="mt-easy-pos-print-btn"' in actions
    assert 'onclick="cerrarModal(\'modal-ticket\')"' in actions
    assert ".ticket-modal-body{min-height:0;overflow-y:auto;" in HTML
    assert ".ticket-modal-actions{display:grid;" in HTML
    for function, next_function in (
        ("function mostrarTicket(venta)", "var _ultimoTicket = null"),
        ("function verTicket(ventaId, cancelada)", "async function cancelarVentaActual"),
    ):
        assert "document.getElementById('mt-body').scrollTop = 0;" in _segment(function, next_function)


def test_product_lines_keep_subtotal_next_to_quantity_and_name():
    assert "fmtQty(producto.cantidad) + 'x  $' + fmt(producto.subtotal)" in HTML
    assert "txt += formatoLineaProductoTicket(p) + '\\n';" in HTML


def test_easy_pos_sends_ascii_separators_without_changing_product_names():
    node = shutil.which("node")
    if not node:
        pytest.skip("Se necesita Node para ejecutar el formato del ticket")
    script = (
        _segment("function fmt(n)", "function escHtml")
        + _segment("function textoTicketTermico", "function agregarFilaImpresion")
        + _segment("function textoTicketParaEasyPos", "function compartirWhatsApp")
        + r"""
const assert = require('node:assert/strict');
const window = {location: {}};
function toast() {}
function cerrarModal() {}
const _ultimoTicket = {
  razon_social: 'Tienda', rfc: 'PRUEBA', direccion: 'C.P. 00000',
  folio: 'T-PRUEBA', fecha: '01/01/2026', cajero: 'Caja',
  productos: [{cantidad: 2, subtotal: 50, nombre: 'Piña & limón'}],
  subtotal: '$50.00', iva: '$0.00', total: '$50.00', metodo_pago: 'Efectivo',
  monto_recibido: '$100.00', cambio: '$50.00', leyenda_fiscal: 'Fin'
};
enviarTicketAEasyPosPrint();
const text = new URL(window.location.href).searchParams.get('text');
const sections = text.split('-'.repeat(32) + '\n');
assert.equal(sections.length, 5);
assert.equal(sections[2], '2x  $50.00  Piña & limón\n');
assert.ok(sections[3].includes('Cambio:    $50.00\n'));
assert.equal(sections[4], 'Fin\n\n\n\n');
"""
    )
    result = subprocess.run([node, "-e", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_easy_pos_uses_direct_scheme_without_paid_autoprint_and_closes_modal():
    easy = _segment("function textoTicketParaEasyPos", "function compartirWhatsApp")
    assert "function copiarTicketParaEasyPosPrint()" in easy
    assert "easyposprint://print?text=' + encodeURIComponent(texto)" in easy
    assert "&paper=58&source=' + encodeURIComponent('Jacaranda')" in easy
    assert "cerrarModal('modal-ticket');" in easy
    assert "window.location.href = url;" in easy
    assert "autoprint=1" not in easy
    assert "txt += '\\n\\n\\n';" in easy
    assert "fallbackCopy(txt, mensajeExito);" in easy


def test_cut_print_uses_plain_text_and_marks_unregistered_preview():
    thermal = _segment("function textoCorteParaEasyPos", "// ─── Fotos masivas")
    assert "PROVISIONAL - NO REGISTRADO" in thermal
    assert "'TOTAL DEL TURNO'" in thermal
    assert "'Retiro a resguardo'" in thermal
    assert "'Recibido por (resguardo):'" in thermal
    assert "'\\n\\n\\n\\n'" in thermal
    assert "function imprimirCorteActual" in thermal
    assert "var guardado = corteGuardadoParaExportar();" in thermal
    assert "_corteVistaLista" in thermal
    assert "'Sin contar'" in thermal
    assert "easyposprint://print?text=' + encodeURIComponent(textoCorteParaEasyPos(corte))" in thermal
    assert 'onclick="imprimirCorteActual()"' in HTML
    assert 'onclick="exportarCorte()"' not in HTML
