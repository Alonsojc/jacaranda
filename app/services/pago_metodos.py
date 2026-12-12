"""Helpers para separar forma SAT y canal operativo de pago."""

from collections.abc import Iterable
from decimal import Decimal
from typing import Literal, TypedDict, assert_never

from app.models.venta import MetodoPago, TerminalPago, Venta


SAT_FORMA_PAGO = {
    MetodoPago.EFECTIVO: "01 - Efectivo",
    MetodoPago.CHEQUE: "02 - Cheque nominativo",
    MetodoPago.TRANSFERENCIA: "03 - Transferencia electronica de fondos",
    MetodoPago.TARJETA_CREDITO: "04 - Tarjeta de credito",
    MetodoPago.TARJETA_DEBITO: "28 - Tarjeta de debito",
    MetodoPago.VALES_DESPENSA: "08 - Vales de despensa",
    MetodoPago.POR_DEFINIR: "99 - Por definir",
}

CanalPago = Literal["efectivo", "transferencia", "tarjeta", "clip", "bbva", "otro"]
CANAL_PAGO_LABELS: dict[CanalPago, str] = {
    "efectivo": "Efectivo",
    "clip": "CLIP",
    "bbva": "BBVA",
    "transferencia": "Transferencia",
    "tarjeta": "Otra tarjeta",
    "otro": "Otro",
}


def normalizar_metodo_terminal(
    metodo: MetodoPago,
    terminal: TerminalPago | None,
) -> MetodoPago:
    """Corrige payloads historicos donde una terminal tarjeta llegaba como SAT 03."""
    if terminal == TerminalPago.BBVA and metodo == MetodoPago.TRANSFERENCIA:
        return MetodoPago.TARJETA_DEBITO
    if terminal == TerminalPago.CLIP and metodo == MetodoPago.TRANSFERENCIA:
        return MetodoPago.TARJETA_CREDITO
    return metodo


def validar_metodo_terminal(metodo: MetodoPago, terminal: TerminalPago | None) -> None:
    metodo = normalizar_metodo_terminal(metodo, terminal)
    if terminal in (TerminalPago.CLIP, TerminalPago.BBVA) and metodo not in (
        MetodoPago.TARJETA_CREDITO,
        MetodoPago.TARJETA_DEBITO,
    ):
        raise ValueError("CLIP/BBVA deben registrarse como tarjeta SAT 04 o 28")


def canal_pago(metodo: MetodoPago, terminal: TerminalPago | None = None) -> CanalPago:
    metodo = normalizar_metodo_terminal(metodo, terminal)
    match metodo:
        case MetodoPago.EFECTIVO:
            return "efectivo"
        case MetodoPago.TRANSFERENCIA:
            return "transferencia"
        case MetodoPago.TARJETA_CREDITO | MetodoPago.TARJETA_DEBITO:
            canal: CanalPago = "tarjeta"
        case MetodoPago.CHEQUE | MetodoPago.VALES_DESPENSA | MetodoPago.POR_DEFINIR:
            canal = "otro"
        case _:
            assert_never(metodo)
    match terminal:
        case TerminalPago.CLIP:
            return "clip"
        case TerminalPago.BBVA:
            return "bbva"
        case TerminalPago.EFECTIVO | None:
            return canal
        case _:
            assert_never(terminal)


def etiqueta_canal_pago(metodo: MetodoPago, terminal: TerminalPago | None = None) -> str:
    return CANAL_PAGO_LABELS[canal_pago(metodo, terminal)]


def proveedor_por_terminal(terminal: TerminalPago | None) -> str | None:
    if terminal == TerminalPago.CLIP:
        return "clip"
    if terminal == TerminalPago.BBVA:
        return "bbva"
    return None


def descripcion_sat(metodo: MetodoPago) -> str:
    return SAT_FORMA_PAGO.get(metodo, metodo.value)


class ResumenPago(TypedDict):
    label: str
    cantidad: int
    total: Decimal


def resumir_pagos(ventas: Iterable[Venta]) -> dict[CanalPago, ResumenPago]:
    """Cuenta pagos por canal. Un ticket dividido puede aportar varios pagos."""
    resumen: dict[CanalPago, ResumenPago] = {}

    def sumar(canal: CanalPago, monto: Decimal) -> None:
        if canal not in resumen:
            resumen[canal] = ResumenPago(label=CANAL_PAGO_LABELS[canal], cantidad=0, total=Decimal(0))
        resumen[canal]["cantidad"] += 1
        resumen[canal]["total"] += monto

    for venta in ventas:
        if venta.pagos:
            for pago in venta.pagos:
                sumar(canal_pago(pago.metodo_pago, pago.terminal), pago.monto)
        else:
            sumar(canal_pago(venta.metodo_pago, venta.terminal), venta.total)
    return resumen
