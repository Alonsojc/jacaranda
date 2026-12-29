"""Schemas de punto de venta."""

from pydantic import BaseModel, RootModel, Field, field_validator, model_validator
from decimal import Decimal
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from app.models.venta import MetodoPago, FormaPago, EstadoVenta, TerminalPago


CanalVenta = Literal["mostrador", "uber_eats", "cdmx"]


def _cantidad_entera(v) -> int:
    try:
        cantidad = Decimal(str(v))
    except Exception as exc:
        raise ValueError("La cantidad debe ser un entero") from exc
    if not cantidad.is_finite() or cantidad != cantidad.to_integral_value():
        raise ValueError("La cantidad debe ser un entero")
    if not 0 < cantidad < 1_000_000:
        raise ValueError("La cantidad debe estar entre 1 y 999999 piezas")
    return int(cantidad)


class DetalleVentaCreate(BaseModel):
    producto_id: int
    cantidad: int = Field(..., gt=0, lt=1_000_000)
    descuento: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=2)

    @field_validator("cantidad", mode="before")
    @classmethod
    def validar_cantidad_entera(cls, v) -> int:
        return _cantidad_entera(v)


class PagoVentaCreate(BaseModel):
    metodo_pago: MetodoPago
    terminal: TerminalPago | None = None
    monto: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    referencia: str | None = Field(default=None, max_length=100)


class VentaCreate(BaseModel):
    idempotency_key: str | None = Field(default=None, max_length=80, pattern=r"\S")
    canal: CanalVenta = "mostrador"
    fecha_cobro_local: datetime | None = None
    total_esperado: Decimal | None = Field(default=None, ge=0, decimal_places=2)
    cliente_id: int | None = None
    metodo_pago: MetodoPago = MetodoPago.EFECTIVO
    terminal: TerminalPago = TerminalPago.EFECTIVO
    forma_pago: FormaPago = FormaPago.PUE
    monto_recibido: Decimal = Field(default=Decimal("0"), ge=0)
    pago_integrado: bool = False
    referencia_pago: str | None = Field(default=None, max_length=100)
    puntos_canjeados: int = Field(default=0, ge=0)
    canjear_recompensa_lealtad: bool = False
    recompensa_lealtad_motivo: str | None = None
    notas: str | None = None
    iva_factura_tasa: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("0.08"))
    detalles: list[DetalleVentaCreate] = Field(..., min_length=1)
    pagos: list[PagoVentaCreate] | None = None  # Split payments (optional)

    @field_validator("fecha_cobro_local")
    @classmethod
    def validar_hora_cobro(cls, value):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("La hora de cobro debe incluir zona horaria")
        return value.astimezone(timezone.utc) if value else None

    @field_validator("iva_factura_tasa", mode="before")
    @classmethod
    def validar_iva_factura_tasa(cls, v) -> Decimal:
        if v in (None, ""):
            return Decimal("0")
        try:
            tasa = Decimal(str(v))
        except Exception as exc:
            raise ValueError("La tasa de IVA para factura debe ser 0% u 8%") from exc
        if tasa not in {Decimal("0.00"), Decimal("0.08")}:
            raise ValueError("La tasa de IVA para factura debe ser 0% u 8%")
        return tasa.quantize(Decimal("0.01"))


class DetalleVentaResponse(BaseModel):
    id: int
    producto_id: int
    producto_nombre: str | None = None
    cantidad: Decimal
    precio_unitario: Decimal
    descuento: Decimal
    subtotal: Decimal
    tasa_iva: Decimal
    monto_iva: Decimal

    model_config = {"from_attributes": True}


class PagoVentaResponse(BaseModel):
    id: int
    metodo_pago: MetodoPago
    terminal: TerminalPago | None = None
    proveedor: str | None = None
    estado: str = "pagado"
    pago_externo_id: str | None = None
    monto: Decimal
    referencia: str | None

    model_config = {"from_attributes": True}


class VentaResponse(BaseModel):
    id: int
    folio: str
    serie: str
    canal: str = "mostrador"
    cliente_id: int | None
    subtotal: Decimal
    descuento: Decimal
    iva_0: Decimal
    iva_16: Decimal
    total_impuestos: Decimal
    total: Decimal
    recompensa_lealtad_canjeada: bool = False
    recompensa_lealtad_nombre: str | None = None
    recompensa_lealtad_monto: Decimal = Decimal("0")
    metodo_pago: MetodoPago
    terminal: TerminalPago
    forma_pago: FormaPago
    monto_recibido: Decimal
    cambio: Decimal
    pago_integrado: bool = False
    pago_proveedor: str | None = None
    pago_externo_id: str | None = None
    pago_externo_estado: str | None = None
    pago_externo_referencia: str | None = None
    pago_verificado_en: datetime | None = None
    estado: EstadoVenta
    facturada: bool
    edicion_revision: int = 0
    fecha: datetime
    fecha_cobro_local: datetime | None = None
    detalles: list[DetalleVentaResponse] = Field(default_factory=list)
    pagos: list[PagoVentaResponse] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class CambioProducto(BaseModel, extra="forbid"):
    id: int = Field(gt=0)
    producto_id: int = Field(gt=0)


class CambioPrecio(BaseModel, extra="forbid"):
    id: int = Field(gt=0)
    precio_unitario: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class CorreccionTicket(BaseModel, extra="forbid"):
    revision: int = Field(ge=0)
    motivo: str = Field(min_length=5, max_length=500)

    @field_validator("motivo")
    @classmethod
    def validar_motivo(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 5:
            raise ValueError("El motivo debe tener al menos 5 caracteres")
        return value


class CorreccionProductos(CorreccionTicket):
    modo: Literal["productos"]
    detalles: list[CambioProducto] = Field(min_length=1, max_length=500)


class CorreccionPrecios(CorreccionTicket):
    modo: Literal["precios"]
    detalles: list[CambioPrecio] = Field(min_length=1, max_length=500)
    monto_recibido: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)


class VentaEdicion(RootModel[Annotated[CorreccionProductos | CorreccionPrecios, Field(discriminator="modo")]]):
    @model_validator(mode="after")
    def validar_partidas(self):
        items = self.root.detalles
        if len({item.id for item in items}) != len(items):
            raise ValueError("No repitas partidas del ticket")
        return self


class TicketResponse(BaseModel):
    """Representación del ticket de venta para impresión."""
    puntos_ganados: int = 0
    razon_social: str
    rfc: str
    direccion: str
    folio: str
    fecha: str
    cajero: str
    productos: list[dict]
    subtotal: str
    descuento: str | None = None
    iva: str
    total: str
    recompensa_lealtad: dict | None = None
    metodo_pago: str
    monto_recibido: str
    cambio: str
    leyenda_fiscal: str


# --- Corte de caja ---

ImporteCaja = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]


class TotalesTurno(BaseModel):
    """Importes y conteos visibles al comenzar el arqueo."""

    total_ventas_efectivo: ImporteCaja
    total_ventas_tarjeta: ImporteCaja
    total_ventas_transferencia: ImporteCaja
    total_ventas_clip: ImporteCaja
    total_ventas_bbva: ImporteCaja
    total_ventas: ImporteCaja
    numero_ventas: int = Field(ge=0, strict=True)
    numero_cancelaciones: int = Field(ge=0, strict=True)


class TurnoCorte(BaseModel):
    fecha: date
    numero: int = Field(ge=1)
    totales: TotalesTurno | None = None


class CorteCajaCreate(BaseModel):
    turno_esperado: TurnoCorte | None = None
    fondo_inicial: ImporteCaja
    efectivo_real: ImporteCaja
    retiros: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    fondo_entregado: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    recibido_por: str | None = Field(default=None, max_length=150)
    notas: str | None = None
    permitir_repetir: bool = False


class CorteCajaUpdate(BaseModel):
    fondo_inicial: ImporteCaja
    efectivo_real: ImporteCaja
    retiros: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    fondo_entregado: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    recibido_por: str | None = Field(default=None, max_length=150)
    notas: str | None = None
    motivo: str = Field(..., min_length=5, max_length=500)


class CorteCajaAccion(BaseModel):
    motivo: str = Field(..., min_length=5, max_length=500)


class CorteCajaResponse(BaseModel):
    id: int
    fecha: datetime
    turno: int | None = None
    periodo_inicio: datetime | None = None
    periodo_fin: datetime | None = None
    fondo_inicial: Decimal
    retiros: Decimal = Decimal("0")
    fondo_entregado: Decimal | None = None
    recibido_por: str | None = None
    total_ventas_efectivo: Decimal
    total_ventas_tarjeta: Decimal
    total_ventas_transferencia: Decimal
    total_ventas_clip: Decimal = Decimal("0")
    total_ventas_bbva: Decimal = Decimal("0")
    total_ventas: Decimal
    efectivo_esperado: Decimal
    efectivo_real: Decimal
    diferencia: Decimal
    numero_ventas: int
    numero_cancelaciones: int
    estado: str = "cerrado"
    motivo_estado: str | None = None
    notas: str | None = None

    model_config = {"from_attributes": True}


class CorteCajaResumen(BaseModel):
    entrega_efectivo_disponible: bool = True
    cobros_pendientes: int = 0
    fecha: str
    total_ventas_efectivo: Decimal
    total_ventas_tarjeta: Decimal
    total_ventas_transferencia: Decimal
    total_ventas_clip: Decimal = Decimal("0")
    total_ventas_bbva: Decimal = Decimal("0")
    total_ventas: Decimal
    efectivo_esperado_base: Decimal
    numero_ventas: int
    numero_cancelaciones: int
    corte_existente: bool
    corte_id: int | None = None
    corte: CorteCajaResponse | None = None
    siguiente_turno: int = 1
    periodo_inicio: datetime | None = None
    periodo_fin: datetime | None = None


class CorteCajaVista(BaseModel):
    resumen: CorteCajaResumen
    ventas: list[VentaResponse]


class HistorialVentasResponse(BaseModel):
    items: list[VentaResponse]
    total: int
    total_cobrado: Decimal
    completadas: int
    pagina: int
    limite: int
