"""
Servicio de punto de venta (POS).
Procesa ventas con desglose fiscal correcto de IVA.
Genera tickets conforme a Ley Federal de Protección al Consumidor.
"""

import json
from collections import defaultdict
from typing import TypedDict
from decimal import Decimal
from datetime import datetime, timezone, date, timedelta
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from app.core.database import bloquear_transaccion
from app.models.venta import (
    Venta, DetalleVenta, PagoVenta, CorteCaja, MetodoPago, EstadoVenta, TerminalPago
)
from app.models.inventario import Producto
from app.models.cliente import Cliente
from app.schemas.venta import VentaCreate, CorteCajaCreate, CorteCajaUpdate
from app.services.inventario_service import bloquear_productos, registrar_movimientos_venta
from app.services.auditoria_service import registrar_evento
from app.services.reintentos_service import ReintentoDistinto, huella_solicitud
from app.services.resguardo_service import bloquear_resguardo, validar_cambio_retiro
from app.services.pago_metodos import (
    resumir_pagos,
    etiqueta_canal_pago,
    normalizar_metodo_terminal,
    proveedor_por_terminal,
    validar_metodo_terminal,
)
from app.core.config import settings
from app.core.time_utils import (
    normalize_database_datetime as _normalizar_fecha_db,
    operation_datetime as _fecha_hora_operacion,
    operation_today as _hoy_operacion,
    operation_timezone as _zona_operacion,
)

# Loyalty: 1 punto por cada $10 MXN gastados, 100 puntos = $50 descuento
PUNTOS_POR_PESO = Decimal("0.1")  # 1 punto por $10
VALOR_PUNTO = Decimal("0.5")      # cada punto vale $0.50
CENTAVO = Decimal("0.01")
LIMITE_IMPORTE = Decimal("1e12")  # Numeric(14, 2) admite 12 dígitos enteros.

# Compatibilidad con módulos previos que importaban el helper privado desde POS.
_normalizar_metodo_terminal = normalizar_metodo_terminal


class VentaRequiereRevision(ValueError):
    pass


def _validar_cobro_local(db: Session, data: VentaCreate) -> None:
    if not data.fecha_cobro_local:
        return
    ahora = datetime.now(timezone.utc)
    cobro = data.fecha_cobro_local
    if cobro > ahora + timedelta(minutes=5):
        raise VentaRequiereRevision("Revisa la hora del dispositivo; el cobro tiene fecha futura")
    dia = _fecha_hora_operacion(cobro).date()
    if dia != _fecha_hora_operacion(ahora).date():
        raise VentaRequiereRevision(
            "El cobro pertenece a otro dia. Conserva el pendiente y solicita conciliacion al administrador"
        )
    for corte in _cortes_cerrados_del_dia(db, dia):
        fin = corte.periodo_fin or corte.fecha
        if _normalizar_fecha_db(cobro) <= _normalizar_fecha_db(_fecha_hora_operacion(fin)):
            raise VentaRequiereRevision(
                "El turno de este cobro ya cerro. Conserva el pendiente para conciliacion; no vuelvas a cobrar"
            )


class PagoNormalizado(TypedDict):
    metodo_pago: MetodoPago
    terminal: TerminalPago
    monto: Decimal
    referencia: str | None


def _terminal_por_defecto_pago(metodo: MetodoPago, terminal: TerminalPago | None) -> TerminalPago:
    if terminal:
        return terminal
    if metodo in (MetodoPago.TARJETA_CREDITO, MetodoPago.TARJETA_DEBITO):
        # Compatibilidad con UI previa: el campo "Tarjeta" en pago dividido era CLIP.
        return TerminalPago.CLIP
    return TerminalPago.EFECTIVO


def _generar_folio(db: Session, serie: str = "T") -> str:
    """Genera folio secuencial por serie."""
    ultima_venta = (
        db.query(Venta.folio)
        .filter(Venta.serie == serie)
        .order_by(Venta.id.desc())
        .first()
    )
    if ultima_venta:
        numero = int(ultima_venta.folio.split("-")[-1]) + 1
    else:
        numero = 1
    return f"{serie}-{numero:08d}"


def _obtener_tasa_iva_pos(tasa_factura: Decimal) -> Decimal:
    """En mostrador la tasa se decide por venta, no por la ficha del producto."""
    if tasa_factura <= 0:
        return Decimal("0.00")
    return tasa_factura


def _aplicar_descuento_global(detalles: list[DetalleVenta], descuento_bruto: Decimal) -> None:
    """Distribuye un descuento con IVA incluido entre partidas."""
    if descuento_bruto <= 0:
        return

    totales_brutos = [d.subtotal + d.monto_iva for d in detalles]
    total_bruto = sum(totales_brutos, Decimal("0"))
    if total_bruto <= 0:
        raise ValueError("No se puede aplicar descuento a una venta sin total")
    if descuento_bruto > total_bruto:
        raise ValueError("El descuento por puntos no puede exceder el total de la venta")

    restante_bruto = descuento_bruto
    for index, detalle in enumerate(detalles):
        if index == len(detalles) - 1:
            descuento_linea_bruto = restante_bruto
        else:
            descuento_linea_bruto = (
                descuento_bruto * (totales_brutos[index] / total_bruto)
            ).quantize(CENTAVO)
            restante_bruto -= descuento_linea_bruto

        divisor = Decimal("1") + detalle.tasa_iva
        descuento_base = (descuento_linea_bruto / divisor).quantize(CENTAVO)
        descuento_base = min(descuento_base, detalle.subtotal)
        if descuento_base <= 0:
            continue

        detalle.descuento += descuento_base
        detalle.subtotal -= descuento_base
        detalle.monto_iva = (detalle.subtotal * detalle.tasa_iva).quantize(CENTAVO)


def _aplicar_recompensa_pastel_chico(
    detalles: list[DetalleVenta],
    productos_por_id: dict[int, Producto],
) -> tuple[Decimal, str]:
    """Aplica una pieza gratis al pastel chico más barato del ticket."""
    candidatos: list[tuple[Decimal, DetalleVenta, Producto]] = []
    for detalle in detalles:
        producto = productos_por_id.get(detalle.producto_id)
        if not producto:
            continue
        nombre = (producto.nombre or "").lower()
        if "chico" not in nombre:
            continue
        if detalle.cantidad < 1 or detalle.subtotal <= 0:
            continue
        candidatos.append((Decimal(str(detalle.precio_unitario)), detalle, producto))

    if not candidatos:
        raise ValueError("Agrega un pastel chico al ticket para canjear la recompensa")

    _, detalle, producto = min(candidatos, key=lambda item: item[0])
    bruto_antes = (detalle.subtotal + detalle.monto_iva).quantize(CENTAVO)
    descuento_base = min(
        Decimal(str(detalle.precio_unitario)).quantize(CENTAVO),
        Decimal(str(detalle.subtotal)).quantize(CENTAVO),
    )
    if descuento_base <= 0:
        raise ValueError("El pastel chico seleccionado ya no tiene importe por descontar")

    detalle.descuento += descuento_base
    detalle.subtotal -= descuento_base
    detalle.monto_iva = (detalle.subtotal * detalle.tasa_iva).quantize(CENTAVO)
    bruto_despues = (detalle.subtotal + detalle.monto_iva).quantize(CENTAVO)
    monto_canjeado = max(Decimal("0"), bruto_antes - bruto_despues)
    return monto_canjeado.quantize(CENTAVO), producto.nombre


def _recalcular_totales(
    detalles: list[DetalleVenta],
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    subtotal_total = sum((d.subtotal for d in detalles), Decimal("0")).quantize(CENTAVO)
    descuento_total = sum((d.descuento for d in detalles), Decimal("0")).quantize(CENTAVO)
    iva_0_total = sum(
        (d.subtotal for d in detalles if d.tasa_iva == Decimal("0.00")),
        Decimal("0"),
    ).quantize(CENTAVO)
    iva_16_total = sum(
        (d.monto_iva for d in detalles if d.tasa_iva != Decimal("0.00")),
        Decimal("0"),
    ).quantize(CENTAVO)
    total_impuestos = iva_16_total
    return subtotal_total, descuento_total, iva_0_total, iva_16_total, total_impuestos


def _mismo_pago_anterior(venta: Venta, data: VentaCreate) -> bool:
    if venta.forma_pago != data.forma_pago or venta.pago_integrado != data.pago_integrado:
        return False
    if not data.pagos:
        referencia = (data.referencia_pago or "").strip()
        return (
            venta.terminal == data.terminal
            and venta.metodo_pago == normalizar_metodo_terminal(data.metodo_pago, data.terminal)
            and (data.pago_integrado or venta.monto_recibido == data.monto_recibido)
            and (data.pago_integrado or [p.referencia for p in venta.pagos] == ([referencia] if referencia else []))
        )

    # En la base el pago en efectivo ya descuenta el cambio.
    if venta.monto_recibido != sum(p.monto for p in data.pagos):
        return False
    diferencias = defaultdict(Decimal)
    for p in data.pagos:
        terminal = _terminal_por_defecto_pago(p.metodo_pago, p.terminal)
        diferencias[normalizar_metodo_terminal(p.metodo_pago, terminal), terminal, p.referencia] += p.monto
    for p in venta.pagos:
        diferencias[p.metodo_pago, p.terminal, p.referencia] -= p.monto
    return all(
        monto == 0 or (metodo == MetodoPago.EFECTIVO and monto > 0)
        for (metodo, _, _), monto in diferencias.items()
    ) and sum(diferencias.values()) == venta.cambio


def _venta_repetida(
    db: Session, data: VentaCreate, usuario_id: int, huella: str | None,
) -> Venta | None:
    if not data.idempotency_key:
        return None
    venta_id = db.query(Venta.id).filter(Venta.idempotency_key == data.idempotency_key).scalar()
    if venta_id is None:
        return None
    venta = obtener_venta(db, venta_id)
    coincide = venta.request_fingerprint == huella
    if venta.request_fingerprint is None:
        # Las ventas previas a la migración no guardan el cuerpo de la solicitud.
        # Comprobar lo que se puede cotejar sin usar los precios del catálogo actual.
        coincide = (
            venta.cliente_id == data.cliente_id and venta.canal == data.canal
            and _mismo_pago_anterior(venta, data)
            and venta.notas == data.notas
            # No es posible separar el descuento manual de un canje antiguo con certeza.
            and not (venta.recompensa_lealtad_canjeada or data.canjear_recompensa_lealtad or data.puntos_canjeados)
            and (data.total_esperado is None or data.total_esperado == venta.total)
            and all(d.tasa_iva == data.iva_factura_tasa for d in venta.detalles)
            and sorted((d.producto_id, d.cantidad, d.descuento) for d in data.detalles)
            == sorted((d.producto_id, d.cantidad, d.descuento) for d in venta.detalles)
        )
    if not coincide or venta.usuario_id != usuario_id or venta.estado == EstadoVenta.CANCELADA:
        raise ReintentoDistinto(
            "El intento anterior ya tiene un ticket y no se puede confirmar con estos datos. "
            "Revisa el historial antes de continuar. No vuelvas a cobrar."
        )
    return venta


def procesar_venta(db: Session, data: VentaCreate, usuario_id: int) -> Venta:
    """
    Procesa una venta completa:
    1. Valida productos activos
    2. Calcula IVA por partida (0% por defecto, 8% si caja activa factura)
    3. Descuenta inventario
    4. Genera ticket
    """
    # La segunda caja que reintenta espera el resultado de la primera antes de validar el turno.
    bloquear_dia_caja(db, _hoy_operacion())
    # La hora del dispositivo puede variar al recuperar una venta de la cola antigua.
    # En pagos divididos prevalecen las partidas, no la suma aproximada del navegador.
    omitir = ("fecha_cobro_local", "monto_recibido") if data.pagos else ("fecha_cobro_local",)
    huella = huella_solicitud(data, omitir=omitir)
    existente = _venta_repetida(db, data, usuario_id, huella)
    if existente:
        return existente

    _validar_cobro_local(db, data)

    cliente_lealtad = None
    lealtad_config = None
    if data.cliente_id:
        from app.services.lealtad_service import aplicar_expiracion_puntos, obtener_configuracion

        lealtad_config = obtener_configuracion(db)
        cliente_lealtad = db.query(Cliente).filter(
            Cliente.id == data.cliente_id
        ).populate_existing().with_for_update().first()
        if not cliente_lealtad:
            raise ValueError("Cliente no encontrado")
        aplicar_expiracion_puntos(db, cliente_lealtad, lealtad_config)
    if data.puntos_canjeados:
        if not cliente_lealtad:
            raise ValueError("El canje de puntos requiere cliente asociado")
        if data.puntos_canjeados > cliente_lealtad.puntos_acumulados:
            raise ValueError(
                "Puntos insuficientes: tiene "
                f"{cliente_lealtad.puntos_acumulados}, pidió {data.puntos_canjeados}"
            )
    recompensa_canjeada = False
    recompensa_nombre = None
    recompensa_producto_nombre = None
    recompensa_monto = Decimal("0")
    recompensas_canjeadas_antes = None
    recompensa_motivo = None
    if data.canjear_recompensa_lealtad:
        if not cliente_lealtad:
            raise ValueError("El canje de recompensa requiere cliente asociado")
        recompensa_motivo = (data.recompensa_lealtad_motivo or "").strip()
        if not recompensa_motivo:
            raise ValueError("Indica el motivo del canje de recompensa")
        from app.services.lealtad_service import (
            obtener_configuracion,
            recompensas_disponibles,
        )

        lealtad_config = lealtad_config or obtener_configuracion(db)
        recompensas_disponibles_antes = recompensas_disponibles(
            cliente_lealtad,
            lealtad_config,
        )
        if recompensas_disponibles_antes <= 0:
            raise ValueError("El cliente no tiene recompensas disponibles")
        recompensa_nombre = (lealtad_config.recompensa_nombre or "Pastel chico gratis").strip()
        recompensas_canjeadas_antes = int(cliente_lealtad.recompensas_lealtad_canjeadas or 0)

    subtotal_total = Decimal("0")
    descuento_total = Decimal("0")
    iva_0_total = Decimal("0")
    iva_16_total = Decimal("0")

    detalles = []
    stock_por_producto: dict[int, dict] = {}
    productos_por_id = bloquear_productos(db, {item.producto_id for item in data.detalles})
    tasa_factura_pos = Decimal(str(data.iva_factura_tasa or Decimal("0"))).quantize(
        Decimal("0.01")
    )

    for item in data.detalles:
        producto = productos_por_id.get(item.producto_id)
        if not producto:
            raise ValueError(f"Producto ID {item.producto_id} no encontrado")
        if not producto.activo:
            raise ValueError(f"Producto '{producto.nombre}' no está activo")
        stock_antes = Decimal(str(producto.stock_actual or 0))
        cantidad_solicitada = Decimal(str(item.cantidad))
        stock_info = stock_por_producto.setdefault(
            producto.id,
            {
                "producto_id": producto.id,
                "producto": producto.nombre,
                "stock_antes": stock_antes,
                "cantidad_vendida": Decimal("0"),
            },
        )
        stock_info["cantidad_vendida"] += cantidad_solicitada

        if data.canal == "uber_eats":
            if producto.precio_uber_eats is None or producto.precio_uber_eats <= 0:
                raise ValueError(
                    f"Producto '{producto.nombre}' no tiene precio de Uber Eats configurado"
                )
            precio = producto.precio_uber_eats
        elif data.canal == "cdmx":
            if producto.precio_cdmx is None or producto.precio_cdmx <= 0:
                raise ValueError(f"El producto {producto.nombre} no tiene precio CDMX configurado")
            precio = producto.precio_cdmx
        else:
            precio = producto.precio_unitario
        subtotal_linea = (precio * item.cantidad) - item.descuento
        if subtotal_linea < 0:
            raise ValueError(f"El descuento supera el importe de '{producto.nombre}'. Revisa la cantidad")
        tasa_iva = _obtener_tasa_iva_pos(tasa_factura_pos)
        monto_iva = (subtotal_linea * tasa_iva).quantize(Decimal("0.01"))

        subtotal_total += subtotal_linea
        descuento_total += item.descuento

        if tasa_iva == Decimal("0.00"):
            iva_0_total += subtotal_linea  # Base gravable a 0%
        else:
            iva_16_total += monto_iva

        detalle = DetalleVenta(
            producto_id=producto.id,
            cantidad=item.cantidad,
            precio_unitario=precio,
            descuento=item.descuento,
            subtotal=subtotal_linea,
            clave_prod_serv_sat=producto.clave_prod_serv_sat,
            clave_unidad_sat=producto.clave_unidad_sat,
            tasa_iva=tasa_iva,
            monto_iva=monto_iva,
            objeto_impuesto="02",
        )
        detalles.append(detalle)

    if data.canjear_recompensa_lealtad:
        recompensa_monto, recompensa_producto_nombre = _aplicar_recompensa_pastel_chico(
            detalles,
            productos_por_id,
        )
        recompensa_canjeada = True
        subtotal_total, descuento_total, iva_0_total, iva_16_total, total_impuestos = (
            _recalcular_totales(detalles)
        )

    if data.puntos_canjeados:
        from app.services.lealtad_service import obtener_configuracion, valor_punto

        lealtad_config = lealtad_config or obtener_configuracion(db)
        descuento_puntos = Decimal(str(data.puntos_canjeados)) * valor_punto(lealtad_config)
        _aplicar_descuento_global(detalles, descuento_puntos)
        subtotal_total, descuento_total, iva_0_total, iva_16_total, total_impuestos = (
            _recalcular_totales(detalles)
        )
    else:
        total_impuestos = iva_16_total
    total = subtotal_total + total_impuestos
    if total >= LIMITE_IMPORTE or descuento_total >= LIMITE_IMPORTE:
        raise ValueError("El importe de la venta o el descuento supera el máximo permitido")
    if data.total_esperado is not None and total.quantize(CENTAVO) != data.total_esperado:
        raise VentaRequiereRevision(
            f"El total capturado ({data.total_esperado}) no coincide con el actual ({total}). "
            "Conserva el pendiente y revisa los precios; no vuelvas a cobrar"
        )

    # Validar pago
    cambio = Decimal("0")
    monto_recibido = data.monto_recibido
    metodo_principal = normalizar_metodo_terminal(data.metodo_pago, data.terminal)
    terminal_principal = data.terminal
    estado_venta = EstadoVenta.COMPLETADA
    pagos_normalizados: list[PagoNormalizado] = []

    if data.pago_integrado:
        if data.pagos:
            raise ValueError("El cobro integrado de terminal no permite pago dividido")
        if data.terminal != TerminalPago.CLIP:
            raise ValueError("Por ahora el cobro integrado solo está disponible para CLIP")
        if data.puntos_canjeados or data.canjear_recompensa_lealtad:
            raise ValueError("El canje de lealtad requiere cerrar la venta en caja")
        validar_metodo_terminal(metodo_principal, data.terminal)
        monto_recibido = total
        cambio = Decimal("0")
        estado_venta = EstadoVenta.PENDIENTE
    elif data.pagos:
        for pago_data in data.pagos:
            terminal_pago = _terminal_por_defecto_pago(pago_data.metodo_pago, pago_data.terminal)
            metodo_pago = normalizar_metodo_terminal(pago_data.metodo_pago, terminal_pago)
            validar_metodo_terminal(metodo_pago, terminal_pago)
            pagos_normalizados.append({
                "metodo_pago": metodo_pago,
                "terminal": terminal_pago,
                "monto": pago_data.monto,
                "referencia": pago_data.referencia,
            })
        suma_pagos = sum((p["monto"] for p in pagos_normalizados), Decimal(0))
        if suma_pagos >= LIMITE_IMPORTE:
            raise ValueError("La suma de pagos supera el importe máximo permitido")
        if suma_pagos < total:
            raise ValueError(
                f"Suma de pagos ({suma_pagos}) menor al total ({total})"
            )
        # Set monto_recibido to sum, cambio from cash portion
        monto_recibido = suma_pagos
        efectivo_recibido = sum(
            p["monto"] for p in pagos_normalizados if p["metodo_pago"] == MetodoPago.EFECTIVO
        )
        no_efectivo = suma_pagos - efectivo_recibido
        if no_efectivo > total:
            raise ValueError("Los pagos sin efectivo no pueden superar el total del ticket")
        cambio = suma_pagos - total
        cambio_pendiente = cambio
        for pago in pagos_normalizados:
            if pago["metodo_pago"] == MetodoPago.EFECTIVO:
                devuelto = min(pago["monto"], cambio_pendiente)
                pago["monto"] -= devuelto
                cambio_pendiente -= devuelto
        pagos_normalizados = [p for p in pagos_normalizados if p["monto"] > 0]
        principal = max(pagos_normalizados, key=lambda p: p["monto"], default=None)
        metodo_principal = principal["metodo_pago"] if principal else MetodoPago.EFECTIVO
        terminal_principal = principal["terminal"] if principal else TerminalPago.EFECTIVO
    else:
        validar_metodo_terminal(metodo_principal, data.terminal)
        # Single payment
        if (data.monto_recibido >= LIMITE_IMPORTE
                or data.monto_recibido != data.monto_recibido.quantize(CENTAVO)):
            raise ValueError("Revisa el monto recibido. Usa hasta dos decimales")
        if metodo_principal == MetodoPago.EFECTIVO:
            if data.monto_recibido < total:
                raise ValueError(
                    f"Monto recibido ({data.monto_recibido}) menor al total ({total})"
                )
            cambio = data.monto_recibido - total

    # Retry folio generation to handle race conditions
    for _attempt in range(3):
        folio = _generar_folio(db, "T")
        venta = Venta(
            folio=folio,
            serie="T",
            idempotency_key=data.idempotency_key,
            request_fingerprint=huella,
            canal=data.canal,
            cliente_id=data.cliente_id,
            usuario_id=usuario_id,
            subtotal=subtotal_total,
            descuento=descuento_total,
            iva_0=iva_0_total,
            iva_16=iva_16_total,
            total_impuestos=total_impuestos,
            total=total,
            recompensa_lealtad_canjeada=recompensa_canjeada,
            recompensa_lealtad_nombre=recompensa_nombre,
            recompensa_lealtad_monto=recompensa_monto,
            metodo_pago=metodo_principal,
            terminal=terminal_principal,
            forma_pago=data.forma_pago,
            monto_recibido=monto_recibido,
            cambio=cambio,
            estado=estado_venta,
            pago_integrado=data.pago_integrado,
            pago_proveedor="clip" if data.pago_integrado else None,
            pago_externo_estado="pendiente" if data.pago_integrado else None,
            pago_externo_referencia=folio if data.pago_integrado else None,
            notas=data.notas,
            fecha_cobro_local=data.fecha_cobro_local,
        )
        try:
            # Un conflicto de folio no debe soltar los bloqueos de caja, cliente y productos.
            with db.begin_nested():
                db.add(venta)
                db.flush()
            break
        except IntegrityError:
            existente = _venta_repetida(db, data, usuario_id, huella)
            if existente:
                return existente
    else:
        raise ValueError("No se pudo generar un folio único, intente de nuevo")

    productos_sin_stock = []
    for stock_info in stock_por_producto.values():
        stock_despues = stock_info["stock_antes"] - stock_info["cantidad_vendida"]
        if stock_despues < 0:
            productos_sin_stock.append({
                "producto_id": stock_info["producto_id"],
                "producto": stock_info["producto"],
                "stock_antes": str(stock_info["stock_antes"]),
                "cantidad_vendida": str(stock_info["cantidad_vendida"]),
                "stock_despues": str(stock_despues),
            })

    # Agregar detalles
    for detalle in detalles:
        detalle.venta_id = venta.id
        db.add(detalle)

    if data.puntos_canjeados and cliente_lealtad:
        from app.models.lealtad import HistorialPuntos

        saldo_anterior = cliente_lealtad.puntos_acumulados
        cliente_lealtad.puntos_acumulados -= data.puntos_canjeados
        db.add(HistorialPuntos(
            cliente_id=cliente_lealtad.id,
            puntos=-data.puntos_canjeados,
            concepto=f"Canje en venta {folio}",
            venta_id=venta.id,
            saldo_anterior=saldo_anterior,
            saldo_nuevo=cliente_lealtad.puntos_acumulados,
        ))

    if recompensa_canjeada and cliente_lealtad:
        from app.models.lealtad import HistorialPuntos

        cliente_lealtad.recompensas_lealtad_canjeadas += 1
        saldo_puntos = int(cliente_lealtad.puntos_acumulados or 0)
        db.add(HistorialPuntos(
            cliente_id=cliente_lealtad.id,
            puntos=0,
            concepto=f"Recompensa canjeada: {recompensa_nombre} ({recompensa_motivo})",
            venta_id=venta.id,
            saldo_anterior=saldo_puntos,
            saldo_nuevo=saldo_puntos,
        ))
        registrar_evento(
            db,
            usuario_id=usuario_id,
            usuario_nombre=None,
            accion="canjear_recompensa_lealtad",
            modulo="ventas",
            entidad="ventas",
            entidad_id=venta.id,
            datos_anteriores={
                "cliente_id": cliente_lealtad.id,
                "recompensas_canjeadas": recompensas_canjeadas_antes,
            },
            datos_nuevos={
                "folio": folio,
                "cliente_id": cliente_lealtad.id,
                "recompensa": recompensa_nombre,
                "producto": recompensa_producto_nombre,
                "monto": str(recompensa_monto),
                "motivo": recompensa_motivo,
                "recompensas_canjeadas": cliente_lealtad.recompensas_lealtad_canjeadas,
            },
            commit=False,
        )

    # Agregar pagos (split payment records). Los pagos integrados se agregan al
    # confirmarse por webhook para que no entren al corte antes de tiempo.
    if pagos_normalizados:
        for parte in pagos_normalizados:
            db.add(PagoVenta(
                venta_id=venta.id, proveedor=proveedor_por_terminal(parte["terminal"]),
                estado="pagado", **parte,
            ))
    else:
        referencia_pago = data.referencia_pago.strip() if data.referencia_pago else ""
        if referencia_pago and not data.pago_integrado:
            db.add(PagoVenta(
                venta_id=venta.id,
                metodo_pago=metodo_principal,
                terminal=terminal_principal,
                proveedor=proveedor_por_terminal(terminal_principal),
                estado="pagado",
                monto=total,
                referencia=referencia_pago,
            ))

    registrar_movimientos_venta(
        db, salidas=[(productos_por_id[d.producto_id], d) for d in detalles],
        referencia=f"Venta {folio}", usuario_id=usuario_id,
    )

    if productos_sin_stock:
        registrar_evento(
            db,
            usuario_id=usuario_id,
            usuario_nombre=None,
            accion="venta_stock_negativo",
            modulo="ventas",
            entidad="ventas",
            entidad_id=venta.id,
            datos_anteriores={
                "productos": [
                    {
                        "producto_id": item["producto_id"],
                        "producto": item["producto"],
                        "stock": item["stock_antes"],
                    }
                    for item in productos_sin_stock
                ],
            },
            datos_nuevos={
                "folio": folio,
                "productos": productos_sin_stock,
            },
            commit=False,
        )

    # Acumular puntos de lealtad si hay cliente asociado y la venta ya cerró.
    if venta.cliente_id and venta.estado == EstadoVenta.COMPLETADA:
        from app.services.lealtad_service import acumular_puntos
        acumular_puntos(db, venta.cliente_id, venta.id, total)

    venta_id = venta.id
    db.commit()
    return obtener_venta(db, venta_id)


def finalizar_pago_integrado(
    db: Session,
    venta_id: int,
    proveedor: str,
    payment_id: str | None,
    payload: dict | None = None,
    usuario_id: int | None = None,
    commit: bool = True,
) -> Venta:
    """Cierra una venta pendiente cuando la terminal confirma el cobro."""
    venta = db.query(Venta).filter(Venta.id == venta_id).with_for_update().first()
    if not venta:
        raise ValueError("Venta no encontrada")
    if not venta.pago_integrado:
        raise ValueError("La venta no usa pago integrado")
    if venta.pago_proveedor and venta.pago_proveedor != proveedor:
        raise ValueError("El proveedor del pago no coincide con la venta")
    if not payment_id:
        raise ValueError("Falta el identificador externo del pago")
    if venta.pago_externo_id and venta.pago_externo_id != payment_id:
        raise ValueError("El identificador externo no coincide con la venta")
    if venta.estado == EstadoVenta.CANCELADA:
        raise ValueError("La venta ya está cancelada")

    estado_anterior = venta.estado.value
    externo_anterior = {
        "pago_externo_id": venta.pago_externo_id,
        "pago_externo_estado": venta.pago_externo_estado,
    }
    venta.pago_proveedor = proveedor
    venta.pago_externo_id = payment_id or venta.pago_externo_id
    venta.pago_externo_estado = "pagado"
    venta.pago_externo_payload = json.dumps(payload or {}, default=str)
    venta.pago_verificado_en = datetime.now(timezone.utc)
    venta.monto_recibido = venta.total
    venta.cambio = Decimal("0")

    if venta.estado != EstadoVenta.COMPLETADA:
        venta.estado = EstadoVenta.COMPLETADA
        if not venta.pagos:
            db.add(PagoVenta(
                venta_id=venta.id,
                metodo_pago=venta.metodo_pago,
                terminal=venta.terminal,
                proveedor=proveedor,
                estado="pagado",
                pago_externo_id=payment_id,
                monto=venta.total,
                referencia=payment_id,
            ))

        if venta.cliente_id:
            from app.models.lealtad import HistorialPuntos
            from app.services.lealtad_service import acumular_puntos

            puntos_existentes = db.query(HistorialPuntos.id).filter(
                HistorialPuntos.cliente_id == venta.cliente_id,
                HistorialPuntos.venta_id == venta.id,
                HistorialPuntos.puntos > 0,
            ).first()
            if not puntos_existentes:
                acumular_puntos(db, venta.cliente_id, venta.id, venta.total)

        registrar_evento(
            db,
            usuario_id=usuario_id,
            usuario_nombre=None,
            accion="confirmar_pago_integrado",
            modulo="pagos",
            entidad="ventas",
            entidad_id=venta.id,
            datos_anteriores={
                "estado": estado_anterior,
                **externo_anterior,
            },
            datos_nuevos={
                "estado": venta.estado.value,
                "proveedor": proveedor,
                "payment_id": payment_id,
                "total": str(venta.total),
            },
            commit=False,
        )

    if commit:
        db.commit()
        db.refresh(venta)
    else:
        db.flush()
    return venta


def marcar_pago_integrado_fallido(
    db: Session,
    venta_id: int,
    proveedor: str,
    payment_id: str | None,
    estado: str,
    payload: dict | None = None,
    commit: bool = True,
) -> Venta:
    """Guarda el rechazo/fallo de terminal sin cancelar automáticamente la venta."""
    venta = db.query(Venta).filter(Venta.id == venta_id).with_for_update().first()
    if not venta:
        raise ValueError("Venta no encontrada")
    if not venta.pago_integrado:
        raise ValueError("La venta no usa pago integrado")
    if venta.pago_proveedor and venta.pago_proveedor != proveedor:
        raise ValueError("El proveedor del pago no coincide con la venta")
    if venta.pago_externo_id and payment_id and venta.pago_externo_id != payment_id:
        raise ValueError("El identificador externo no coincide con la venta")
    estado_anterior = venta.pago_externo_estado
    venta.pago_proveedor = proveedor
    venta.pago_externo_id = payment_id or venta.pago_externo_id
    venta.pago_externo_estado = estado or "fallido"
    venta.pago_externo_payload = json.dumps(payload or {}, default=str)
    registrar_evento(
        db,
        usuario_id=None,
        usuario_nombre=None,
        accion="fallar_pago_integrado",
        modulo="pagos",
        entidad="ventas",
        entidad_id=venta.id,
        datos_anteriores={
            "pago_externo_estado": estado_anterior,
        },
        datos_nuevos={
            "proveedor": proveedor,
            "payment_id": payment_id,
            "estado": venta.pago_externo_estado,
        },
        commit=False,
    )
    if commit:
        db.commit()
        db.refresh(venta)
    else:
        db.flush()
    return venta


def cancelar_venta(
    db: Session,
    venta_id: int,
    usuario_id: int,
    motivo: str,
) -> Venta:
    """Cancela una venta y devuelve el inventario."""
    motivo_limpio = (motivo or "").strip()
    if len(motivo_limpio) < 5:
        raise ValueError("El motivo de cancelación es obligatorio")
    venta = bloquear_venta_y_caja(db, venta_id)
    if not venta:
        raise ValueError("Venta no encontrada")
    if venta.pago_proveedor == "uber_eats":
        raise ValueError("Revisa la cancelación en Uber y concilia el pedido antes de ajustar el inventario.")
    if venta.estado == EstadoVenta.CANCELADA:
        raise ValueError("La venta ya está cancelada")
    if (
        venta.pago_integrado
        and venta.pago_proveedor == "clip"
        and venta.pago_externo_estado == "revision_requerida"
    ):
        raise ValueError(
            "La operación de CLIP requiere conciliación antes de cancelar la venta"
        )

    estado_anterior = venta.estado.value
    puntos_revertidos = 0
    puntos_restaurados = 0
    recompensas_restauradas = 0
    puntos_antes = None
    puntos_despues = None

    if (
        venta.pago_integrado
        and venta.pago_proveedor == "clip"
        and venta.estado == EstadoVenta.PENDIENTE
        and venta.pago_externo_id
    ):
        from app.services import clip_service

        try:
            respuesta_clip = clip_service.cancelar_pago_pinpad(venta.pago_externo_id)
            venta.pago_externo_estado = "cancelado"
            venta.pago_externo_payload = json.dumps(respuesta_clip or {}, default=str)
        except clip_service.ClipAPIError as e:
            raise ValueError(f"No se pudo cancelar el cobro activo en CLIP: {e}") from e

    venta.estado = EstadoVenta.CANCELADA

    ids = {d.producto_id for d in venta.detalles}
    productos = bloquear_productos(db, ids)
    if len(productos) != len(ids):
        raise ValueError("Producto no encontrado")
    registrar_movimientos_venta(
        db, devoluciones=[(productos[d.producto_id], d) for d in venta.detalles],
        referencia=f"Cancelación venta {venta.folio}", usuario_id=usuario_id,
    )

    if venta.cliente_id:
        from app.models.lealtad import HistorialPuntos
        from app.services.lealtad_service import (
            calcular_nivel,
            obtener_configuracion,
            puntos_por_peso,
        )

        cliente = db.query(Cliente).filter(
            Cliente.id == venta.cliente_id
        ).populate_existing().with_for_update().first()
        if cliente:
            puntos_antes = cliente.puntos_acumulados
            monto_antes = Decimal(str(cliente.monto_lealtad_acumulado or 0))
            puntos_generados = db.query(func.coalesce(func.sum(HistorialPuntos.puntos), 0)).filter(
                HistorialPuntos.cliente_id == cliente.id,
                HistorialPuntos.venta_id == venta.id,
                HistorialPuntos.puntos > 0,
                HistorialPuntos.concepto.like("Compra%"),
            ).scalar()
            puntos_canjeados = db.query(func.coalesce(func.sum(HistorialPuntos.puntos), 0)).filter(
                HistorialPuntos.cliente_id == cliente.id,
                HistorialPuntos.venta_id == venta.id,
                HistorialPuntos.puntos < 0,
            ).scalar()
            config = obtener_configuracion(db)
            puntos_revertidos = int(
                puntos_generados
                or int(venta.total * puntos_por_peso(config))
            )
            puntos_restaurados = abs(int(puntos_canjeados or 0))
            saldo_actual = cliente.puntos_acumulados
            cliente.puntos_totales_historicos = max(
                0,
                cliente.puntos_totales_historicos - puntos_revertidos,
            )
            cliente.monto_lealtad_acumulado = max(
                Decimal("0"),
                monto_antes - Decimal(str(venta.total or 0)),
            )
            if venta.recompensa_lealtad_canjeada:
                cliente.recompensas_lealtad_canjeadas = max(
                    0,
                    int(cliente.recompensas_lealtad_canjeadas or 0) - 1,
                )
                recompensas_restauradas = 1
                db.add(HistorialPuntos(
                    cliente_id=cliente.id,
                    puntos=0,
                    concepto=f"Recompensa restaurada por cancelacion venta {venta.folio}",
                    venta_id=venta.id,
                    saldo_anterior=saldo_actual,
                    saldo_nuevo=saldo_actual,
                ))
            cliente.nivel_lealtad = calcular_nivel(cliente.puntos_totales_historicos).value
            if puntos_revertidos:
                saldo_despues_reversion = saldo_actual - puntos_revertidos
                db.add(HistorialPuntos(
                    cliente_id=cliente.id,
                    puntos=-puntos_revertidos,
                    concepto=f"Cancelación venta {venta.folio}",
                    venta_id=venta.id,
                    saldo_anterior=saldo_actual,
                    saldo_nuevo=saldo_despues_reversion,
                ))
                saldo_actual = saldo_despues_reversion
            if puntos_restaurados:
                saldo_despues_restauracion = saldo_actual + puntos_restaurados
                db.add(HistorialPuntos(
                    cliente_id=cliente.id,
                    puntos=puntos_restaurados,
                    concepto=f"Restauración canje venta {venta.folio}",
                    venta_id=venta.id,
                    saldo_anterior=saldo_actual,
                    saldo_nuevo=saldo_despues_restauracion,
                ))
                saldo_actual = saldo_despues_restauracion
            cliente.puntos_acumulados = saldo_actual
            puntos_despues = cliente.puntos_acumulados

    registrar_evento(
        db,
        usuario_id=usuario_id,
        usuario_nombre=None,
        accion="cancelar",
        modulo="ventas",
        entidad="ventas",
        entidad_id=venta.id,
        datos_anteriores={
            "estado": estado_anterior,
            "cliente_id": venta.cliente_id,
            "puntos_acumulados": puntos_antes,
        },
        datos_nuevos={
            "estado": EstadoVenta.CANCELADA.value,
            "puntos_revertidos": puntos_revertidos,
            "puntos_restaurados": puntos_restaurados,
            "recompensas_restauradas": recompensas_restauradas,
            "recompensa_lealtad_canjeada": venta.recompensa_lealtad_canjeada,
            "puntos_acumulados": puntos_despues,
            "motivo": motivo_limpio,
        },
        motivo=motivo_limpio,
        commit=False,
    )

    db.commit()
    db.refresh(venta)
    return venta


def obtener_venta(db: Session, venta_id: int) -> Venta:
    venta = (
        db.query(Venta)
        .options(
            joinedload(Venta.detalles).joinedload(DetalleVenta.producto).load_only(Producto.nombre),
            joinedload(Venta.pagos),
        )
        .filter(Venta.id == venta_id)
        .first()
    )
    if not venta:
        raise ValueError("Venta no encontrada")
    return venta


def listar_ventas(
    db: Session,
    fecha_inicio: date | None = None,
    fecha_fin: date | None = None,
    limit: int = 100,
):
    query = db.query(Venta).options(
        joinedload(Venta.detalles).joinedload(DetalleVenta.producto).load_only(Producto.nombre),
        joinedload(Venta.pagos),
    )
    if fecha_inicio:
        query = query.filter(
            Venta.fecha >= _normalizar_fecha_db(
                datetime.combine(fecha_inicio, datetime.min.time(), tzinfo=_zona_operacion())
            )
        )
    if fecha_fin:
        query = query.filter(
            Venta.fecha <= _normalizar_fecha_db(
                datetime.combine(fecha_fin, datetime.max.time(), tzinfo=_zona_operacion())
            )
        )
    return query.order_by(Venta.fecha.desc(), Venta.id.desc()).limit(limit).all()


def _consulta_historial(db, fecha_inicio, fecha_fin, metodo=None, buscar=""):
    if fecha_inicio > fecha_fin:
        raise ValueError("La fecha inicial debe ser anterior a la final")
    inicio = datetime.combine(fecha_inicio, datetime.min.time(), tzinfo=_zona_operacion())
    fin = datetime.combine(fecha_fin, datetime.max.time(), tzinfo=_zona_operacion())
    query = db.query(Venta).filter(
        Venta.fecha >= _normalizar_fecha_db(inicio),
        Venta.fecha <= _normalizar_fecha_db(fin),
    )
    if metodo:
        query = query.filter(or_(
            Venta.metodo_pago == metodo,
            Venta.pagos.any(PagoVenta.metodo_pago == metodo),
        ))
    if buscar.strip():
        query = query.filter(func.lower(Venta.folio).contains(buscar.strip().lower(), autoescape=True))
    return query


def historial_ventas(db, fecha_inicio, fecha_fin, metodo=None, buscar="", pagina=1, limite=25):
    query = _consulta_historial(db, fecha_inicio, fecha_fin, metodo, buscar)
    completadas, cobrado = query.filter(Venta.estado == EstadoVenta.COMPLETADA).with_entities(
        func.count(Venta.id), func.coalesce(func.sum(Venta.total), 0),
    ).one()
    total = query.count()
    items = query.options(
        selectinload(Venta.detalles).joinedload(DetalleVenta.producto).load_only(Producto.nombre),
        selectinload(Venta.pagos),
    ).order_by(Venta.fecha.desc(), Venta.id.desc()).offset((pagina - 1) * limite).limit(limite).all()
    return {"items": items, "total": total, "total_cobrado": cobrado,
            "completadas": completadas, "pagina": pagina, "limite": limite}


def exportar_historial_ventas(db, fecha_inicio, fecha_fin, metodo=None, buscar=""):
    import csv
    from io import StringIO

    query = _consulta_historial(db, fecha_inicio, fecha_fin, metodo, buscar)

    def filas():
        buf = StringIO()
        writer = csv.writer(buf)
        writer.writerow(["Folio", "Fecha registro", "Hora cobro local", "Metodo pago", "Referencia", "Productos",
                         "Subtotal", "IVA", "Total", "Estado"])
        yield "\ufeff" + buf.getvalue()
        ventas = query.options(
            selectinload(Venta.detalles).joinedload(DetalleVenta.producto).load_only(Producto.nombre),
            selectinload(Venta.pagos),
        ).order_by(Venta.fecha.desc(), Venta.id.desc()).yield_per(200)
        for venta in ventas:
            buf.seek(0)
            buf.truncate(0)
            textos = [
                venta.folio, _fecha_hora_operacion(venta.fecha).isoformat(),
                _fecha_hora_operacion(venta.fecha_cobro_local).isoformat() if venta.fecha_cobro_local else "",
                etiqueta_canal_pago(venta.metodo_pago, venta.terminal),
                " / ".join(p.referencia for p in venta.pagos if p.referencia),
                " / ".join(f"{d.cantidad} x {d.producto_nombre or ''}" for d in venta.detalles),
            ]
            textos = ["'" + t if t.lstrip().startswith(("=", "+", "-", "@")) else t for t in textos]
            writer.writerow(textos + [str(venta.subtotal), str(venta.total_impuestos), str(venta.total), venta.estado.value])
            yield buf.getvalue()
    return filas()


def generar_ticket(db: Session, venta_id: int) -> dict:
    """
    Genera datos del ticket de venta.
    Cumple Ley Federal de Protección al Consumidor:
    - Razón social y RFC del negocio
    - Desglose de productos con precio
    - Desglose de IVA
    - Fecha y folio
    """
    venta = obtener_venta(db, venta_id)
    productos = []
    for d in venta.detalles:
        prod = d.producto
        productos.append({
            "nombre": prod.nombre if prod else "Producto",
            "cantidad": float(d.cantidad),
            "precio_unitario": float(d.precio_unitario),
            "descuento": float(d.descuento or 0),
            "subtotal": float(d.subtotal),
            "iva": float(d.monto_iva),
        })

    # Build payment description
    pagos_info = []
    if venta.pagos:
        for p in venta.pagos:
            terminal_pago = p.terminal or (venta.terminal if len(venta.pagos) == 1 else None)
            desc = etiqueta_canal_pago(p.metodo_pago, terminal_pago)
            pagos_info.append({
                "metodo": desc,
                "monto": float(p.monto),
                "referencia": p.referencia,
            })
    metodo_str = etiqueta_canal_pago(venta.metodo_pago, venta.terminal)
    if pagos_info and len(pagos_info) > 1:
        metodo_str = " + ".join(
            f"{p['metodo']} ${p['monto']:,.2f}"
            + (f" ({p['referencia']})" if p.get("referencia") else "")
            for p in pagos_info
        )
    elif pagos_info and pagos_info[0].get("referencia"):
        metodo_str = f"{metodo_str} ({pagos_info[0]['referencia']})"

    puntos_ganados = 0
    if venta.cliente_id and venta.estado == EstadoVenta.COMPLETADA:
        from app.models.lealtad import HistorialPuntos

        puntos_ganados = db.query(func.sum(HistorialPuntos.puntos)).filter(
            HistorialPuntos.venta_id == venta.id,
            HistorialPuntos.cliente_id == venta.cliente_id,
            HistorialPuntos.puntos > 0,
        ).scalar() or 0

    return {
        "puntos_ganados": puntos_ganados,
        "razon_social": settings.RAZON_SOCIAL,
        "rfc": settings.RFC,
        "direccion": f"C.P. {settings.DOMICILIO_FISCAL_CP}",
        "folio": venta.folio,
        "estado": venta.estado.value,
        "fecha": _fecha_hora_operacion(venta.fecha).strftime("%d/%m/%Y %H:%M:%S"),
        "cajero": f"Usuario #{venta.usuario_id}",
        "productos": productos,
        "subtotal_antes_descuento": f"${venta.subtotal + venta.descuento:,.2f}",
        "subtotal": f"${venta.subtotal:,.2f}",
        "descuento": f"${venta.descuento:,.2f}",
        "iva": f"${venta.total_impuestos:,.2f}",
        "total": f"${venta.total:,.2f}",
        "recompensa_lealtad": {
            "canjeada": venta.recompensa_lealtad_canjeada,
            "nombre": venta.recompensa_lealtad_nombre,
            "monto": float(venta.recompensa_lealtad_monto or 0),
        },
        "metodo_pago": metodo_str,
        "pagos": pagos_info,
        "monto_recibido": f"${venta.monto_recibido:,.2f}",
        "cambio": f"${venta.cambio:,.2f}",
        "leyenda_fiscal": "Este ticket NO es un comprobante fiscal.",
    }


# --- Corte de caja ---

def bloquear_dia_caja(db: Session, fecha: date) -> None:
    """Serialize corrections and shift snapshots, including days without a cut row."""
    bloquear_transaccion(db, 674321, fecha.toordinal())


def bloquear_venta_y_caja(db: Session, venta_id: int) -> Venta:
    fecha = db.query(Venta.fecha).filter(Venta.id == venta_id).scalar()
    if fecha is None:
        raise ValueError("Venta no encontrada")
    bloquear_dia_caja(db, _fecha_hora_operacion(fecha).date())
    return db.query(Venta).filter(Venta.id == venta_id).populate_existing().with_for_update().one()


def _rango_dia_corte(fecha: date) -> tuple[datetime, datetime]:
    zona = _zona_operacion()
    return (
        _normalizar_fecha_db(datetime.combine(fecha, datetime.min.time(), tzinfo=zona)),
        _normalizar_fecha_db(datetime.combine(fecha, datetime.max.time(), tzinfo=zona)),
    )


def _cortes_cerrados_del_dia(db: Session, fecha: date) -> list[CorteCaja]:
    inicio, fin = _rango_dia_corte(fecha)
    return (
        db.query(CorteCaja)
        .filter(
            CorteCaja.fecha >= inicio,
            CorteCaja.fecha <= fin,
            CorteCaja.estado == "cerrado",
        )
        .order_by(CorteCaja.fecha.desc())
        .all()
    )


def _siguiente_turno_corte(db: Session, fecha: date) -> int:
    inicio, fin = _rango_dia_corte(fecha)
    cortes = (
        db.query(CorteCaja)
        .filter(CorteCaja.fecha >= inicio, CorteCaja.fecha <= fin)
        .order_by(CorteCaja.fecha.asc())
        .all()
    )
    if not cortes:
        return 1
    numeros = [corte.turno or indice for indice, corte in enumerate(cortes, start=1)]
    return max(numeros) + 1


def _totales_corte(
    db: Session,
    fecha: date,
    hasta: datetime | None = None,
) -> dict:
    inicio_dia, fin_dia = _rango_dia_corte(fecha)
    momento_fin = hasta or datetime.now(timezone.utc)
    fin_periodo = (
        _normalizar_fecha_db(momento_fin)
        if fecha == _fecha_hora_operacion(momento_fin).date()
        else fin_dia
    )
    cortes_cerrados = _cortes_cerrados_del_dia(db, fecha)
    corte_anterior = cortes_cerrados[0] if cortes_cerrados else None
    periodo_inicio = (
        corte_anterior.periodo_fin
        or corte_anterior.fecha
        if corte_anterior
        else inicio_dia
    )
    limite_inferior = periodo_inicio if corte_anterior else inicio_dia

    ventas_query = db.query(Venta).options(
        joinedload(Venta.detalles).joinedload(DetalleVenta.producto).load_only(Producto.nombre),
        joinedload(Venta.pagos),
    ).filter(
        Venta.fecha > limite_inferior if corte_anterior else Venta.fecha >= limite_inferior,
        Venta.fecha <= fin_periodo,
        Venta.estado == EstadoVenta.COMPLETADA,
    )
    ventas = ventas_query.all()

    importes = {canal: item["total"] for canal, item in resumir_pagos(ventas).items()}
    cero = Decimal(0)

    cancelaciones_query = db.query(func.count(Venta.id)).filter(
        Venta.fecha > limite_inferior if corte_anterior else Venta.fecha >= limite_inferior,
        Venta.fecha <= fin_periodo,
        Venta.estado == EstadoVenta.CANCELADA,
    )
    cancelaciones = cancelaciones_query.scalar() or 0
    cobros_pendientes = db.query(func.count(Venta.id)).filter(
        Venta.fecha >= inicio_dia, Venta.fecha <= fin_periodo,
        Venta.estado == EstadoVenta.PENDIENTE, Venta.pago_integrado.is_(True),
    ).scalar() or 0

    return {
        "fecha": fecha,
        "inicio": limite_inferior,
        "fin": fin_periodo,
        "periodo_inicio": periodo_inicio,
        "periodo_fin": fin_periodo,
        "ventas": ventas,
        "total_efectivo": importes.get("efectivo", cero),
        # El corte histórico agrupa otros medios en la columna de tarjeta.
        "total_tarjeta": importes.get("tarjeta", cero) + importes.get("otro", cero),
        "total_transferencia": importes.get("transferencia", cero),
        "total_clip": importes.get("clip", cero),
        "total_bbva": importes.get("bbva", cero),
        "total_ventas": sum(importes.values(), cero),
        "numero_ventas": len(ventas),
        "numero_cancelaciones": int(cancelaciones),
        "cobros_pendientes": int(cobros_pendientes),
        "corte_existente": corte_anterior,
        "siguiente_turno": _siguiente_turno_corte(db, fecha),
    }


def resumen_corte_caja(db: Session, fecha: date | None = None, *, totales: dict | None = None) -> dict:
    """Resumen calculado antes de registrar el corte."""
    dia = fecha or _hoy_operacion()
    totales = totales if totales is not None else _totales_corte(db, dia)
    corte_existente = totales["corte_existente"]
    return {
        "fecha": dia.isoformat(),
        "total_ventas_efectivo": totales["total_efectivo"],
        "total_ventas_tarjeta": totales["total_tarjeta"],
        "total_ventas_transferencia": totales["total_transferencia"],
        "total_ventas_clip": totales["total_clip"],
        "total_ventas_bbva": totales["total_bbva"],
        "total_ventas": totales["total_ventas"],
        "efectivo_esperado_base": totales["total_efectivo"],
        "numero_ventas": totales["numero_ventas"],
        "numero_cancelaciones": totales["numero_cancelaciones"],
        "cobros_pendientes": totales["cobros_pendientes"],
        "corte_existente": corte_existente is not None,
        "corte_id": corte_existente.id if corte_existente else None,
        "corte": corte_existente,
        "siguiente_turno": totales["siguiente_turno"],
        "periodo_inicio": totales["periodo_inicio"],
        "periodo_fin": totales["periodo_fin"],
    }


def vista_corte_caja(db: Session, fecha: date | None = None) -> dict:
    dia = fecha or _hoy_operacion()
    bloquear_dia_caja(db, dia)
    totales = _totales_corte(db, dia)
    return {"resumen": resumen_corte_caja(db, dia, totales=totales), "ventas": totales["ventas"]}


def ventas_periodo_corte(db: Session, fecha: date | None = None) -> list[Venta]:
    """Devuelve solo las ventas del turno que está por cerrarse."""
    dia = fecha or _hoy_operacion()
    return _totales_corte(db, dia)["ventas"]


def _datos_corte(corte: CorteCaja) -> dict:
    return {
        "estado": corte.estado,
        "fondo_inicial": corte.fondo_inicial,
        "retiros": corte.retiros,
        "fondo_entregado": corte.fondo_entregado,
        "recibido_por": corte.recibido_por,
        "efectivo_real": corte.efectivo_real,
        "efectivo_esperado": corte.efectivo_esperado,
        "diferencia": corte.diferencia,
        "notas": corte.notas,
        "motivo_estado": corte.motivo_estado,
    }


def _motivo_corte(motivo: str) -> str:
    limpio = (motivo or "").strip()
    if len(limpio) < 5:
        raise ValueError("Escribe un motivo de al menos 5 caracteres")
    return limpio


def _validar_diferencia_corte(
    fondo_inicial: Decimal,
    efectivo_real: Decimal,
    total_ventas_efectivo: Decimal,
    notas: str | None,
) -> tuple[Decimal, Decimal]:
    efectivo_esperado = fondo_inicial + total_ventas_efectivo
    diferencia = efectivo_real - efectivo_esperado
    if abs(diferencia) >= Decimal("1") and not (notas or "").strip():
        raise ValueError("Agrega una nota explicando la diferencia de caja")
    return efectivo_esperado, diferencia


def _validar_entrega_corte(
    efectivo_real: Decimal,
    retiros: Decimal,
    fondo_entregado: Decimal | None,
    recibido_por: str | None,
) -> str | None:
    recibido = (recibido_por or "").strip() or None
    if fondo_entregado is None:
        if retiros or recibido:
            raise ValueError("Indica el fondo entregado al siguiente turno")
        return None  # Los cortes anteriores no registraban la entrega.
    if retiros + fondo_entregado != efectivo_real:
        raise ValueError("Retiro a resguardo y fondo entregado deben sumar el efectivo contado")
    if retiros > 0 and not recibido:
        raise ValueError("Indica quién recibe el retiro a resguardo")
    return recibido


class TurnoCambiado(ValueError):
    """El turno mostrado al contar ya no es el que se puede cerrar."""


def realizar_corte_caja(db: Session, data: CorteCajaCreate, usuario_id: int) -> CorteCaja:
    """Realiza el corte del turno actual y deja listo el siguiente."""
    bloquear_resguardo(db)
    corte_momento = datetime.now(timezone.utc)
    dia = _fecha_hora_operacion(corte_momento).date()
    bloquear_dia_caja(db, dia)
    corte_momento = datetime.now(timezone.utc)
    if _fecha_hora_operacion(corte_momento).date() != dia:
        raise TurnoCambiado("Cambió el día. Actualiza el corte.")
    totales = _totales_corte(db, dia, hasta=corte_momento)
    # Comparar bajo el bloqueo del día, antes de registrar el retiro.
    turno = data.turno_esperado
    if turno and (turno.fecha != dia or turno.numero != totales["siguiente_turno"]):
        raise TurnoCambiado("El turno cambió. Revisa el historial de cortes antes de contar de nuevo.")
    if turno and turno.totales is not None:
        # Una venta o cancelación en otra caja puede cambiar los totales sin
        # cambiar el número del turno. Comparar bajo el mismo bloqueo del día.
        actual = resumen_corte_caja(db, dia, totales=totales)
        if any(actual[k] != v for k, v in turno.totales.model_dump().items()):
            raise TurnoCambiado("Cambiaron los totales del turno. Revisa las ventas antes de cerrar la caja.")
    if totales["cobros_pendientes"]:
        raise ValueError("Hay cobros CLIP pendientes de resolver. Consulta el intento original antes de cerrar caja")

    efectivo_esperado, diferencia = _validar_diferencia_corte(
        data.fondo_inicial,
        data.efectivo_real,
        totales["total_efectivo"],
        data.notas,
    )
    recibido_por = _validar_entrega_corte(
        data.efectivo_real, data.retiros, data.fondo_entregado, data.recibido_por,
    )

    corte = CorteCaja(
        usuario_id=usuario_id,
        fecha=_normalizar_fecha_db(corte_momento),
        turno=totales["siguiente_turno"],
        periodo_inicio=totales["periodo_inicio"],
        periodo_fin=totales["periodo_fin"],
        fondo_inicial=data.fondo_inicial,
        retiros=data.retiros,
        fondo_entregado=data.fondo_entregado,
        recibido_por=recibido_por,
        total_ventas_efectivo=totales["total_efectivo"],
        total_ventas_tarjeta=totales["total_tarjeta"],
        total_ventas_transferencia=totales["total_transferencia"],
        total_ventas_clip=totales["total_clip"],
        total_ventas_bbva=totales["total_bbva"],
        total_ventas=totales["total_ventas"],
        efectivo_esperado=efectivo_esperado,
        efectivo_real=data.efectivo_real,
        diferencia=diferencia,
        numero_ventas=totales["numero_ventas"],
        numero_cancelaciones=totales["numero_cancelaciones"],
        notas=data.notas,
    )
    db.add(corte)
    db.flush()
    registrar_evento(
        db,
        usuario_id=usuario_id,
        usuario_nombre=None,
        accion="crear",
        modulo="corte",
        entidad="corte_caja",
        entidad_id=corte.id,
        datos_nuevos={
            "fondo_inicial": data.fondo_inicial,
            "retiros": data.retiros,
            "fondo_entregado": data.fondo_entregado,
            "recibido_por": recibido_por,
            "total_ventas_efectivo": totales["total_efectivo"],
            "total_ventas_tarjeta": totales["total_tarjeta"],
            "total_ventas_transferencia": totales["total_transferencia"],
            "total_ventas_clip": totales["total_clip"],
            "total_ventas_bbva": totales["total_bbva"],
            "total_ventas": totales["total_ventas"],
            "efectivo_esperado": efectivo_esperado,
            "efectivo_real": data.efectivo_real,
            "diferencia": diferencia,
            "numero_ventas": totales["numero_ventas"],
            "numero_cancelaciones": totales["numero_cancelaciones"],
            "notas": data.notas,
        },
        commit=False,
    )
    db.commit()
    db.refresh(corte)
    return corte


def actualizar_corte_caja(
    db: Session,
    corte_id: int,
    data: CorteCajaUpdate,
    usuario_id: int,
) -> CorteCaja:
    """Corrige el conteo de un corte cerrado sin alterar su fotografía de ventas."""
    control = bloquear_resguardo(db)
    corte = db.query(CorteCaja).filter_by(id=corte_id).populate_existing().with_for_update().first()
    if not corte:
        raise ValueError("Corte de caja no encontrado")
    if corte.estado != "cerrado":
        raise ValueError("Solo se puede editar un corte cerrado")

    motivo = _motivo_corte(data.motivo)
    anterior = _datos_corte(corte)
    retiros = data.retiros if "retiros" in data.model_fields_set else corte.retiros
    fondo_entregado = (
        data.fondo_entregado if "fondo_entregado" in data.model_fields_set else corte.fondo_entregado
    )
    if corte.fondo_entregado is not None and fondo_entregado is None:
        raise ValueError("Conserva el registro de fondo entregado al corregir este corte")
    recibido_por = data.recibido_por if "recibido_por" in data.model_fields_set else corte.recibido_por
    recibido_por = _validar_entrega_corte(
        data.efectivo_real, retiros, fondo_entregado, recibido_por,
    )
    esperado, diferencia = _validar_diferencia_corte(
        data.fondo_inicial,
        data.efectivo_real,
        corte.total_ventas_efectivo,
        data.notas,
    )
    validar_cambio_retiro(db, control, corte, retiros or Decimal("0"))
    corte.fondo_inicial = data.fondo_inicial
    corte.retiros = retiros
    corte.fondo_entregado = fondo_entregado
    corte.recibido_por = recibido_por
    corte.efectivo_real = data.efectivo_real
    corte.efectivo_esperado = esperado
    corte.diferencia = diferencia
    corte.notas = data.notas
    db.flush()
    registrar_evento(
        db,
        usuario_id=usuario_id,
        usuario_nombre=None,
        accion="actualizar",
        modulo="corte",
        entidad="corte_caja",
        entidad_id=corte.id,
        datos_anteriores=anterior,
        datos_nuevos=_datos_corte(corte),
        motivo=motivo,
        commit=False,
    )
    db.commit()
    db.refresh(corte)
    return corte


def cambiar_estado_corte_caja(
    db: Session,
    corte_id: int,
    estado: str,
    motivo: str,
    usuario_id: int,
) -> CorteCaja:
    """Reabre o cancela un corte manteniéndolo disponible para auditoría."""
    if estado not in {"reabierto", "cancelado"}:
        raise ValueError("Estado de corte inválido")
    control = bloquear_resguardo(db)
    corte = db.query(CorteCaja).filter_by(id=corte_id).populate_existing().with_for_update().first()
    if not corte:
        raise ValueError("Corte de caja no encontrado")
    if corte.estado != "cerrado":
        raise ValueError("Este corte ya no está cerrado")

    motivo_limpio = _motivo_corte(motivo)
    validar_cambio_retiro(db, control, corte, Decimal("0"))
    anterior = _datos_corte(corte)
    corte.estado = estado
    corte.motivo_estado = motivo_limpio
    db.flush()
    registrar_evento(
        db,
        usuario_id=usuario_id,
        usuario_nombre=None,
        accion="reabrir" if estado == "reabierto" else "cancelar",
        modulo="corte",
        entidad="corte_caja",
        entidad_id=corte.id,
        datos_anteriores=anterior,
        datos_nuevos=_datos_corte(corte),
        motivo=motivo_limpio,
        commit=False,
    )
    db.commit()
    db.refresh(corte)
    return corte
