"""Instruction formats that the kitchen and POS can relay verbatim."""


class UnsupportedInstructions(ValueError):
    """Kitchen instructions cannot be reproduced in the POS."""


def note(value: object) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not value.strip() or len(value) > 5000:
        raise UnsupportedInstructions("La instrucción no puede transmitirse completa a cocina.")
    return value


def item_notes(item: dict) -> tuple[str, str, str, str]:
    request = item.get("customer_request")
    if request is None:
        request = {}
    if not isinstance(request, dict) or request.keys() - {"special_instructions", "allergy"}:
        raise UnsupportedInstructions("El artículo contiene instrucciones de un formato no reconocido.")
    return (
        note(item.get("special_instructions")), note(request.get("special_instructions")),
        note(request.get("allergy")), note(item.get("allergy")),
    )
