"""Conciliación de importes de Uber Eats, con las comprobaciones del entorno de pruebas."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.services.uber_pos import kitchen

CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("9999999999.99")


class ChargeError(ValueError):
    """Reject an unsupported or unconfirmed case without making a sale."""


@dataclass(frozen=True)
class Money:
    net: Decimal
    tax: Decimal
    gross: Decimal


@dataclass(frozen=True)
class Line:
    item_id: str
    cart_item_id: str
    title: str
    quantity: int
    unit_net: Decimal
    discount_net: Decimal
    net: Decimal
    tax: Decimal
    gross: Decimal
    tax_rate: Decimal
    instructions: str


@dataclass(frozen=True)
class SalePlan:
    order_id: str
    state: str
    lines: tuple[Line, ...]
    total: Money
    instructions: str
    cash_due: Decimal | None


def _text(value, maximum=200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ChargeError("Identificador o texto de pedido no válido.")
    return value


def _kitchen_note(value) -> str:
    try:
        return kitchen.note(value)
    except kitchen.UnsupportedInstructions as exc:
        raise ChargeError(str(exc)) from None


def _amount(value) -> Decimal:
    if not isinstance(value, dict) or value.get("currency_code") != "MXN":
        raise ChargeError("Se requiere importe explícito en MXN.")
    raw = value.get("amount_e5")
    if type(raw) is not int or raw > 10**15 or raw < 0:
        raise ChargeError("Importe E5 no válido.")
    try:
        amount = Decimal(str(raw)) / Decimal(100000)
        if not amount.is_finite() or amount < 0 or amount > MAX_AMOUNT or amount != amount.quantize(CENT):
            raise ChargeError("Importe negativo, fuera de rango o sin precisión de centavos.")
    except InvalidOperation:
        raise ChargeError("Importe E5 no válido.") from None
    return amount.quantize(CENT)


def _money(value, *, zero_tax=False) -> Money:
    if not isinstance(value, dict):
        raise ChargeError("Falta desglose monetario del pedido.")
    gross = _amount(value.get("gross"))
    # The restaurant API omits per-item net/tax on tax-free orders.
    # Only an explicit zero tax on the entire item summary permits this case.
    net = gross if zero_tax and "net" not in value else _amount(value.get("net"))
    tax = Decimal("0.00") if zero_tax and "tax" not in value else _amount(value.get("tax"))
    if net + tax != gross:
        raise ChargeError("El desglose neto/impuesto/total no coincide.")
    return Money(net, tax, gross)


def _sum_money(values) -> Money:
    return Money(*(sum((getattr(value, key) for value in values), Decimal("0.00"))
                   for key in ("net", "tax", "gross")))


def _quantity(value) -> int:
    if (not isinstance(value, dict) or type(value.get("amount")) is not int
            or not 0 < value["amount"] <= 10000
            or value.get("unit", "PIECE") != "PIECE"
            or "in_sellable_unit" in value or "in_priceable_unit" in value):
        raise ChargeError("Solo se admiten cantidades enteras por pieza.")
    return value["amount"]


def plan_order(order: dict) -> SalePlan:
    """Solo importes confirmados por Uber, nunca precios recalculados en caja."""
    order_id = order["id"]
    try:
        payment = order["payment"]["payment_detail"]
        charges = payment["item_charges"]
        prices = charges["price_breakdown"]
    except (KeyError, TypeError):
        raise ChargeError("Revisa el desglose de artículos y cobro en Uber.") from None
    if not isinstance(payment, dict) or not isinstance(charges, dict) or payment.get("currency_code") != "MXN":
        raise ChargeError("Solo se permiten pedidos en MXN.")
    before = _money(charges.get("total"))
    total = _money(payment.get("order_total"))
    if total.gross <= 0:
        raise ChargeError("El pedido debe tener un total positivo.")
    for key in ("fees", "tips", "adjustment"):
        if key in payment:
            if not isinstance(payment[key], dict) or _money(payment[key].get("total")).gross != 0:
                raise ChargeError("Conciliar cargos, propinas o ajustes antes de importar.")
    cash_due = _money(payment["cash_amount_due"]).gross if "cash_amount_due" in payment else None
    if cash_due not in (None, Decimal("0.00")):
        raise ChargeError("Revisa el cobro de efectivo pendiente en Uber.")
    carts = order.get("carts")
    if not isinstance(carts, list) or not carts or len(carts) > 100 or not isinstance(prices, list) or len(prices) > 100:
        raise ChargeError("Detalle de artículos incompleto o demasiado grande.")
    by_id = {}
    for price in prices:
        if not isinstance(price, dict) or price.get("price_type") != "ITEM":
            raise ChargeError("Los complementos requieren una relación y un precio específicos.")
        cart_id = _text(price.get("cart_item_id"), 120)
        if cart_id in by_id:
            raise ChargeError("Partida de precio duplicada.")
        by_id[cart_id] = price
    lines, originals, discounts, seen, instructions = [], [], [], set(), []
    if order.get("store_instructions"):
        instructions.append(_kitchen_note(order["store_instructions"]))
    for cart in carts:
        if not isinstance(cart, dict) or not isinstance(cart.get("items"), list) or not cart["items"]:
            raise ChargeError("Carrito sin artículos.")
        if cart.get("special_instructions"):
            instructions.append(_kitchen_note(cart["special_instructions"]))
        for item in cart["items"]:
            if not isinstance(item, dict) or item.get("selected_modifier_groups") or item.get("fulfillment_action"):
                raise ChargeError("Revisar modificadores o sustituciones antes de importar.")
            cart_id = _text(item.get("cart_item_id"), 120)
            if cart_id in seen or cart_id not in by_id:
                raise ChargeError("Partida duplicada o sin precio explícito.")
            seen.add(cart_id)
            price = by_id[cart_id]
            quantity = _quantity(item.get("quantity"))
            if quantity != _quantity(price.get("quantity")):
                raise ChargeError("La cantidad no coincide con el precio.")
            original = _money(price.get("total"), zero_tax=before.tax == 0)
            unit = _money(price.get("unit"), zero_tax=before.tax == 0)
            if original != Money(unit.net * quantity, unit.tax * quantity, unit.gross * quantity):
                raise ChargeError("Precio unitario y total de partida no coinciden.")
            if "discount" in price and not isinstance(price["discount"], dict):
                raise ChargeError("Descuento de partida no válido.")
            discount = _money(price["discount"].get("total"), zero_tax=before.tax == 0) if "discount" in price else Money(Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))
            net, tax, gross = original.net - discount.net, original.tax - discount.tax, original.gross - discount.gross
            if min(net, tax, gross) < 0 or (net == 0 and tax != 0):
                raise ChargeError("Descuento o impuesto de partida no válido.")
            rate = (tax / net).quantize(Decimal("0.0001")) if net else Decimal("0.0000")
            if rate > 1 or (net * rate).quantize(CENT) != tax:
                raise ChargeError("Impuesto de partida no representable sin alterar importes.")
            try:
                notes = kitchen.item_notes(item)
            except kitchen.UnsupportedInstructions as exc:
                raise ChargeError(str(exc)) from None
            lines.append(Line(_text(item.get("id"), 120), cart_id, _text(item.get("title")), quantity,
                              unit.net, discount.net, net, tax, gross, rate, "\n".join(note for note in notes if note)))
            originals.append(original)
            discounts.append(discount)
    if len(lines) > 100 or seen != set(by_id) or _sum_money(originals) != before:
        raise ChargeError("Los artículos no concilian con el subtotal de Uber.")
    after = Money(sum((line.net for line in lines), Decimal(0)), sum((line.tax for line in lines), Decimal(0)),
                  sum((line.gross for line in lines), Decimal(0)))
    if after != total or ("subtotal_including_promos" in charges and _money(charges["subtotal_including_promos"]) != after):
        raise ChargeError("El total requiere conciliar promociones o cargos no distribuidos.")
    if "promotions" in payment:
        if not isinstance(payment["promotions"], dict) or _money(payment["promotions"].get("total")) != _sum_money(discounts):
            raise ChargeError("Las promociones no coinciden con los descuentos de las partidas.")
    return SalePlan(order_id, order["state"], tuple(lines), after, "\n".join(instructions), cash_due)
