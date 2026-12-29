"""Comprueba que una clave de reintento identifica la misma captura."""

from datetime import date
from decimal import Decimal
import hashlib
import json

from pydantic import BaseModel


class ReintentoDistinto(ValueError):
    """La clave ya fue utilizada y la nueva solicitud no puede confirmarse."""

    def detalle(self) -> dict[str, str]:
        return {"codigo": "reintento_distinto", "mensaje": str(self)}


def _serializar(valor):
    if isinstance(valor, Decimal):
        # Pydantic admite tanto 15 como "15.00". Ambos representan el mismo importe.
        if not valor:
            return "0"
        signo, digitos, exponente = valor.as_tuple()
        # No redondear según la precisión del contexto decimal ni expandir exponentes.
        cifra = "".join(map(str, digitos)).rstrip("0")
        return ("-" if signo else "") + cifra + "e" + str(exponente + len(digitos) - len(cifra))
    if isinstance(valor, date):
        return valor.isoformat()
    raise TypeError(f"Tipo de dato inesperado en la captura: {type(valor).__name__}")


def huella_solicitud(
    datos: BaseModel, *, omitir: tuple[str, ...] = (), usuario_id: int | None = None,
) -> str | None:
    if not getattr(datos, "idempotency_key", None):
        return None
    # Conservar el valor original aunque después se edite el ticket o se agreguen pagos.
    # La clave identifica la operación, nunca la sustituye en la comparación.
    campos = datos.model_dump(exclude={"idempotency_key", *omitir}, exclude_defaults=True)
    if usuario_id is not None:
        campos["usuario_id"] = usuario_id
    contenido = json.dumps(campos, sort_keys=True, default=_serializar, separators=(",", ":"))
    return hashlib.sha256(contenido.encode()).hexdigest()
