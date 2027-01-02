"""
Servicio de generación de PDFs con ReportLab.
Tickets, reportes de ventas, corte de caja, reportes fiscales.
"""

import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm, cm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, Flowable, KeepTogether,
)

from app.core.config import settings
from app.core.time_utils import operation_now


def _header(story, styles, titulo: str, subtitulo: str = ""):
    """Agrega header estándar de Jacaranda."""
    story.append(Paragraph(
        f"<b>{settings.RAZON_SOCIAL}</b>",
        styles["Title"],
    ))
    story.append(Paragraph(
        f"RFC: {settings.RFC} | C.P. {settings.DOMICILIO_FISCAL_CP}",
        styles["Normal"],
    ))
    story.append(Spacer(1, 4 * mm))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#c4988a")))
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph(f"<b>{titulo}</b>", styles["Heading2"]))
    if subtitulo:
        story.append(Paragraph(subtitulo, styles["Normal"]))
    story.append(Spacer(1, 4 * mm))


def _tabla(data, col_widths=None):
    """Crea una tabla estilizada."""
    t = Table(data, colWidths=col_widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#c4988a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("FONTSIZE", (0, 1), (-1, -1), 8),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("ALIGN", (-1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e5e7eb")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#faf5f2")]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def generar_ticket_pdf(ticket_data: dict) -> io.BytesIO:
    """Ticket de 80 mm con el precio, descuento e importe neto de cada partida."""
    buf = io.BytesIO()
    page_w = 80 * mm
    margen = 5 * mm
    normal = ParagraphStyle("Ticket", fontName="Helvetica", fontSize=8, leading=11)
    centro = ParagraphStyle("Centro", parent=normal, alignment=1)
    titulo = ParagraphStyle("Titulo", parent=centro, fontName="Helvetica-Bold", fontSize=10, leading=13)
    total = ParagraphStyle("Total", parent=titulo, alignment=0, leading=16)
    story: list[Flowable] = []

    def linea(texto, estilo=normal):
        story.append(Paragraph(escape(str(texto)), estilo))

    def separador():
        story.extend([
            Spacer(1, 2 * mm),
            HRFlowable(width="100%", thickness=0.5, color=colors.grey, spaceBefore=0, spaceAfter=0),
            Spacer(1, 2 * mm),
        ])

    linea(settings.RAZON_SOCIAL, titulo)
    linea(f"RFC: {settings.RFC}", centro)
    linea(f"C.P. {settings.DOMICILIO_FISCAL_CP}", centro)
    aviso = {"cancelada": "VENTA CANCELADA", "pendiente": "PAGO PENDIENTE"}.get(ticket_data.get("estado"))
    if aviso:
        linea(aviso, titulo)
    separador()
    linea(f"Folio: {ticket_data.get('folio', '')}")
    linea(f"Fecha: {ticket_data.get('fecha', '')}")
    linea(f"Cajero: {ticket_data.get('cajero', '')}")
    separador()

    for prod in ticket_data.get("productos", []):
        nombre = escape(str(prod.get("nombre", "")))
        cantidad = f"{prod.get('cantidad', 1):.4f}".rstrip("0").rstrip(".")
        precio = prod.get("precio_unitario", 0)
        descuento = prod.get("descuento", 0)
        ajuste = f" - ${descuento:,.2f}" if descuento else ""
        operacion = f"{cantidad} x ${precio:,.2f}{ajuste} = ${prod.get('subtotal', 0):,.2f}"
        story.append(Paragraph(f"<b>{nombre}</b><br/>{operacion}", normal))

    inicio_totales = len(story)
    separador()
    descuento = ticket_data.get("descuento")
    if descuento and descuento != "$0.00":
        if ticket_data.get("subtotal_antes_descuento"):
            linea(f"Antes del descuento: {ticket_data['subtotal_antes_descuento']}")
        linea(f"Descuento: -{descuento}")
    linea(f"Subtotal: {ticket_data.get('subtotal', '$0.00')}")
    linea(f"IVA: {ticket_data.get('iva', '$0.00')}")
    linea(f"TOTAL: {ticket_data.get('total', '$0.00')}", total)
    linea(f"Pago: {ticket_data.get('metodo_pago', '')}")
    linea(f"Recibido: {ticket_data.get('monto_recibido', '$0.00')}")
    linea(f"Cambio: {ticket_data.get('cambio', '$0.00')}")
    separador()
    linea(ticket_data.get("leyenda_fiscal", ""), centro)
    if not aviso:
        linea("¡Gracias por su compra!", centro)

    # SimpleDocTemplate reserva otros 6 puntos por lado en el marco de texto.
    marco = 2 * (margen + 6)
    alto = sum(elemento.wrap(page_w - marco, 297 * mm)[1] for elemento in story)
    page_h = min(297 * mm, marco + alto + 2 * mm)
    story[inicio_totales:] = [KeepTogether(story[inicio_totales:])]
    doc = SimpleDocTemplate(
        buf, pagesize=(page_w, page_h), leftMargin=margen, rightMargin=margen,
        topMargin=margen, bottomMargin=margen,
    )
    doc.build(story)
    buf.seek(0)
    return buf


def generar_reporte_ventas_pdf(reporte: dict) -> io.BytesIO:
    """Genera PDF de reporte de ventas por periodo."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter,
                            leftMargin=2*cm, rightMargin=2*cm,
                            topMargin=2*cm, bottomMargin=2*cm)
    styles = getSampleStyleSheet()
    story: list[Flowable] = []

    periodo = reporte.get("periodo", {})
    resumen = reporte.get("resumen", {})

    _header(story, styles, "Reporte de Ventas",
            f"Periodo del {periodo.get('inicio', '')} al {periodo.get('fin', '')}")

    filtros = reporte.get("filtros", {})
    if filtros.get("canal_nombre"):
        story.append(Paragraph(f"Canal <b>{escape(filtros['canal_nombre'])}</b>", styles["Normal"]))
    if filtros.get("cliente_nombre"):
        story.append(Paragraph(f"Cliente <b>{escape(filtros['cliente_nombre'])}</b>", styles["Normal"]))
    if filtros.get("canal_nombre") or filtros.get("cliente_nombre"):
        story.append(Spacer(1, 4*mm))

    # KPIs
    kpi_data = [
        ["Total Ventas", "Tickets", "Ticket Promedio"],
        [f"${resumen.get('total', 0):,.2f}",
         str(resumen.get("numero_ventas", 0)),
         f"${resumen.get('ticket_promedio', 0):,.2f}"],
    ]
    story.append(_tabla(kpi_data, col_widths=[6*cm, 4*cm, 5*cm]))
    story.append(Spacer(1, 6*mm))

    # Desglose fiscal
    story.append(Paragraph("<b>Desglose fiscal</b>", styles["Heading3"]))
    fiscal_data = [
        ["Concepto", "Monto"],
        ["Subtotal", f"${resumen.get('subtotal', 0):,.2f}"],
        ["IVA 0% (base)", f"${resumen.get('iva_tasa_0_base', 0):,.2f}"],
        ["IVA trasladado", f"${resumen.get('iva_tasa_16', 0):,.2f}"],
        ["Descuentos", f"${resumen.get('descuentos', 0):,.2f}"],
        ["Total", f"${resumen.get('total', 0):,.2f}"],
    ]
    story.append(_tabla(fiscal_data, col_widths=[10*cm, 5*cm]))
    story.append(Spacer(1, 6*mm))

    por_canal = reporte.get("por_canal", {})
    if por_canal:
        story.append(Paragraph("<b>Ventas por canal</b>", styles["Heading3"]))
        canales = [[v["label"], str(v["cantidad"]), f"${v['total']:,.2f}"] for v in por_canal.values()]
        story.append(_tabla([["Canal", "Tickets", "Total"], *canales], col_widths=[6*cm, 4*cm, 5*cm]))
        story.append(Spacer(1, 6*mm))

    # Por método de pago
    por_metodo = reporte.get("por_metodo_pago", {})
    if por_metodo:
        metodo_nombres = {"01": "Efectivo", "04": "Tarjeta crédito", "28": "Tarjeta débito", "03": "Transferencia"}
        story.append(Paragraph("<b>Por método de pago</b>", styles["Heading3"]))
        met_data = [["Método", "Cantidad", "Total"]]
        for k, v in por_metodo.items():
            label = v.get("label") or metodo_nombres.get(k, k)
            met_data.append([label, str(v["cantidad"]), f"${v['total']:,.2f}"])
        story.append(_tabla(met_data, col_widths=[6*cm, 4*cm, 5*cm]))
        story.append(Spacer(1, 6*mm))

    # Por día
    por_dia = reporte.get("por_dia", {})
    if por_dia:
        story.append(Paragraph("<b>Ventas por día</b>", styles["Heading3"]))
        dia_data = [["Fecha", "Tickets", "Total"]]
        for k, v in sorted(por_dia.items()):
            dia_data.append([k, str(v["cantidad"]), f"${v['total']:,.2f}"])
        story.append(_tabla(dia_data, col_widths=[6*cm, 4*cm, 5*cm]))

    pie = Paragraph(
        f"<i>Generado el {operation_now().strftime('%d/%m/%Y %H:%M')} — {escape(settings.RAZON_SOCIAL)}</i>",
        ParagraphStyle("Footer", parent=styles["Normal"], fontSize=7, textColor=colors.grey),
    )
    _, altura_pie = pie.wrap(doc.width, doc.bottomMargin)

    def imprimir_pie(canvas, documento):
        pie.drawOn(canvas, documento.leftMargin, (documento.bottomMargin - altura_pie) / 2)

    doc.build(story, onFirstPage=imprimir_pie, onLaterPages=imprimir_pie)
    buf.seek(0)
    return buf


def generar_corte_caja_pdf(corte: dict) -> io.BytesIO:
    """Genera PDF de corte de caja."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter,
                            leftMargin=2*cm, rightMargin=2*cm,
                            topMargin=2*cm, bottomMargin=2*cm)
    styles = getSampleStyleSheet()
    story: list[Flowable] = []

    _header(story, styles, "Corte de Caja",
            f"Fecha: {corte.get('fecha', '')}")

    data = [
        ["Concepto", "Monto"],
        ["Fondo inicial", f"${corte.get('fondo_inicial', 0):,.2f}"],
        ["Ventas efectivo", f"${corte.get('total_ventas_efectivo', 0):,.2f}"],
        ["Ventas CLIP", f"${corte.get('total_ventas_clip', 0):,.2f}"],
        ["Ventas BBVA", f"${corte.get('total_ventas_bbva', 0):,.2f}"],
        ["Ventas tarjeta", f"${corte.get('total_ventas_tarjeta', 0):,.2f}"],
        ["Ventas transferencia", f"${corte.get('total_ventas_transferencia', 0):,.2f}"],
        ["Total ventas", f"${corte.get('total_ventas', 0):,.2f}"],
        ["Efectivo esperado", f"${corte.get('efectivo_esperado', 0):,.2f}"],
        ["Efectivo real", f"${corte.get('efectivo_real', 0):,.2f}"],
        ["Diferencia", f"${corte.get('diferencia', 0):,.2f}"],
    ]
    story.append(_tabla(data, col_widths=[10*cm, 5*cm]))
    story.append(Spacer(1, 4*mm))

    if corte.get("fondo_entregado") is not None:
        story.append(_tabla([
            ["Entrega de efectivo", "Monto"],
            ["Retiro a resguardo", f"${corte.get('retiros', 0):,.2f}"],
            ["Fondo entregado al siguiente turno", f"${corte['fondo_entregado']:,.2f}"],
        ], col_widths=[10*cm, 5*cm]))
        story.append(Paragraph(
            f"<b>Recibido por (resguardo):</b> {escape(corte.get('recibido_por') or 'Sin retiro')}",
            styles["Normal"],
        ))
        story.append(Spacer(1, 4*mm))

    story.append(Paragraph(
        f"Número de ventas: {corte.get('numero_ventas', 0)} | "
        f"Cancelaciones: {corte.get('numero_cancelaciones', 0)}",
        styles["Normal"],
    ))

    if corte.get("notas"):
        story.append(Spacer(1, 4*mm))
        story.append(Paragraph(f"<b>Notas:</b> {corte['notas']}", styles["Normal"]))

    story.append(Spacer(1, 10*mm))
    story.append(Paragraph(
        f"<i>Generado el {operation_now().strftime('%d/%m/%Y %H:%M')} — {settings.RAZON_SOCIAL}</i>",
        ParagraphStyle("Footer", parent=styles["Normal"], fontSize=7, textColor=colors.grey),
    ))

    doc.build(story)
    buf.seek(0)
    return buf


def generar_reporte_iva_pdf(iva: dict) -> io.BytesIO:
    """Genera PDF de reporte mensual de IVA."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter,
                            leftMargin=2*cm, rightMargin=2*cm,
                            topMargin=2*cm, bottomMargin=2*cm)
    styles = getSampleStyleSheet()
    story: list[Flowable] = []

    _header(story, styles, "Reporte de IVA Mensual",
            f"Periodo: {iva.get('periodo', '')}")

    # IVA Trasladado
    story.append(Paragraph("<b>IVA Trasladado (cobrado a clientes)</b>", styles["Heading3"]))
    trasl = iva.get("iva_trasladado", {})
    t16 = trasl.get("tasa_16", {})
    t0 = trasl.get("tasa_0", {})
    data = [
        ["Concepto", "Base gravable", "IVA"],
        ["Tasa gravada", f"${t16.get('base', 0):,.2f}", f"${t16.get('iva', 0):,.2f}"],
        ["Tasa 0%", f"${t0.get('base', 0):,.2f}", f"${t0.get('iva', 0):,.2f}"],
        ["Total trasladado", "", f"${trasl.get('total_trasladado', 0):,.2f}"],
    ]
    story.append(_tabla(data, col_widths=[5*cm, 5*cm, 5*cm]))
    story.append(Spacer(1, 6*mm))

    # IVA Acreditable
    story.append(Paragraph("<b>IVA Acreditable (pagado en compras)</b>", styles["Heading3"]))
    story.append(Paragraph(
        f"Total compras del periodo: ${iva.get('total_compras_periodo', 0):,.2f}",
        styles["Normal"],
    ))
    story.append(Paragraph(
        f"IVA Acreditable (estimado 16%): ${iva.get('iva_acreditable', 0):,.2f}",
        styles["Normal"],
    ))
    story.append(Spacer(1, 6*mm))

    # Resultado
    story.append(Paragraph("<b>Resultado</b>", styles["Heading3"]))
    result_data = [
        ["Concepto", "Monto"],
        ["IVA por pagar", f"${iva.get('iva_por_pagar', 0):,.2f}"],
        ["IVA a favor", f"${iva.get('iva_a_favor', 0):,.2f}"],
    ]
    story.append(_tabla(result_data, col_widths=[10*cm, 5*cm]))

    story.append(Spacer(1, 10*mm))
    story.append(Paragraph(
        f"<i>Generado el {operation_now().strftime('%d/%m/%Y %H:%M')} — {settings.RAZON_SOCIAL}</i>",
        ParagraphStyle("Footer", parent=styles["Normal"], fontSize=7, textColor=colors.grey),
    ))

    doc.build(story)
    buf.seek(0)
    return buf


def generar_reporte_isr_pdf(isr: dict) -> io.BytesIO:
    """Genera PDF de reporte ISR provisional — Persona Moral Art. 14 LISR."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter,
                            leftMargin=2*cm, rightMargin=2*cm,
                            topMargin=2*cm, bottomMargin=2*cm)
    styles = getSampleStyleSheet()
    story: list[Flowable] = []

    _header(story, styles, "ISR Provisional — Persona Moral",
            f"Periodo: {isr.get('periodo', '')}")

    # Régimen fiscal
    story.append(Paragraph(
        f"<b>Régimen:</b> {isr.get('regimen', '')}",
        styles["Normal"],
    ))
    story.append(Spacer(1, 4*mm))

    # Ingresos
    story.append(Paragraph("<b>Ingresos</b>", styles["Heading3"]))
    ing_data = [
        ["Concepto", "Monto"],
        ["Ingresos brutos (con IVA)", f"${isr.get('ingresos_brutos', 0):,.2f}"],
        ["(-) IVA cobrado", f"${isr.get('iva_cobrado', 0):,.2f}"],
        ["Ingresos nominales acumulados", f"${isr.get('ingresos_acumulados', 0):,.2f}"],
    ]
    story.append(_tabla(ing_data, col_widths=[10*cm, 5*cm]))
    story.append(Spacer(1, 4*mm))

    # Deducciones
    ded = isr.get("deducciones_acumuladas", {})
    story.append(Paragraph("<b>Deducciones autorizadas</b>", styles["Heading3"]))
    ded_data = [
        ["Concepto", "Monto"],
        ["Compras de insumos", f"${ded.get('compras', 0):,.2f}"],
        ["Nómina", f"${ded.get('nomina', 0):,.2f}"],
        ["Gastos fijos", f"${ded.get('gastos_fijos', 0):,.2f}"],
        ["Total deducciones", f"${ded.get('total', 0):,.2f}"],
    ]
    story.append(_tabla(ded_data, col_widths=[10*cm, 5*cm]))
    story.append(Spacer(1, 4*mm))

    # Cálculo ISR
    story.append(Paragraph("<b>Cálculo del pago provisional (Art. 14 LISR)</b>", styles["Heading3"]))
    calc_data = [
        ["Concepto", "Monto"],
        ["Utilidad fiscal", f"${isr.get('utilidad_fiscal', 0):,.2f}"],
        ["Coeficiente de utilidad", f"{isr.get('coeficiente_utilidad', 0):.4f}"],
        ["Base provisional", f"${isr.get('base_provisional', 0):,.2f}"],
        ["Tasa ISR PM (30%)", ""],
        ["ISR Provisional", f"${isr.get('isr_provisional', 0):,.2f}"],
    ]
    story.append(_tabla(calc_data, col_widths=[10*cm, 5*cm]))
    story.append(Spacer(1, 4*mm))

    # PTU
    ptu = isr.get('ptu_estimado', 0)
    if ptu > 0:
        story.append(Paragraph(
            f"<b>PTU estimado (10% utilidad fiscal):</b> ${ptu:,.2f}",
            styles["Normal"],
        ))
        story.append(Spacer(1, 4*mm))

    story.append(Spacer(1, 6*mm))
    story.append(Paragraph(
        "<i>Nota: Este es un cálculo estimado conforme al Art. 14 LISR. "
        "Consulte a su contador para la declaración oficial.</i>",
        ParagraphStyle("Nota", parent=styles["Normal"], fontSize=8, textColor=colors.grey),
    ))

    story.append(Spacer(1, 6*mm))
    story.append(Paragraph(
        f"<i>Generado el {operation_now().strftime('%d/%m/%Y %H:%M')} — {settings.RAZON_SOCIAL}</i>",
        ParagraphStyle("Footer", parent=styles["Normal"], fontSize=7, textColor=colors.grey),
    ))

    doc.build(story)
    buf.seek(0)
    return buf
