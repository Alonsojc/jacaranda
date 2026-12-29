"""Schemas de inventario: ingredientes, productos, movimientos."""

from pydantic import BaseModel, Field, field_validator
from decimal import Decimal
from datetime import datetime, date

from app.models.inventario import (
    UnidadMedida, CategoriaProductoEnum, TipoMovimiento, TasaIVA,
)


class ExistenciaResponse(BaseModel):
    id: int
    nombre: str
    unidad_medida: UnidadMedida
    stock_actual: Decimal
    stock_minimo: Decimal

    model_config = {"from_attributes": True}


class ExistenciasTablero(BaseModel):
    productos: list[ExistenciaResponse]
    ingredientes: list[ExistenciaResponse]


# --- Categorías ---

class CategoriaCreate(BaseModel):
    nombre: str = Field(..., max_length=100)
    tipo: CategoriaProductoEnum = CategoriaProductoEnum.PAN_DULCE
    descripcion: str | None = None


class CategoriaResponse(BaseModel):
    id: int
    nombre: str
    tipo: CategoriaProductoEnum
    descripcion: str | None
    activo: bool

    model_config = {"from_attributes": True}


# --- Proveedores ---

class ProveedorCreate(BaseModel):
    nombre: str = Field(..., max_length=200)
    rfc: str | None = None
    contacto: str | None = None
    telefono: str | None = None
    email: str | None = None
    direccion: str | None = None
    licencia_sanitaria: str | None = None
    certificaciones: str | None = None


class ProveedorResponse(BaseModel):
    id: int
    nombre: str
    rfc: str | None
    contacto: str | None
    telefono: str | None
    email: str | None
    activo: bool
    creado_en: datetime

    model_config = {"from_attributes": True}


# --- Ingredientes ---

class IngredienteCreate(BaseModel):
    nombre: str = Field(..., max_length=150)
    descripcion: str | None = None
    unidad_medida: UnidadMedida
    stock_minimo: Decimal = Field(default=Decimal("0"), ge=0)
    costo_unitario: Decimal = Field(default=Decimal("0"), ge=0)
    proveedor_id: int | None = None
    es_alergeno: bool = False
    tipo_alergeno: str | None = None
    requiere_refrigeracion: bool = False
    temperatura_almacenamiento: str | None = None
    es_empaque: bool = False


class IngredienteUpdate(BaseModel):
    nombre: str | None = None
    costo_unitario: Decimal | None = Field(default=None, ge=0)
    stock_minimo: Decimal | None = Field(default=None, ge=0)
    proveedor_id: int | None = Field(default=None, gt=0)
    activo: bool | None = None


class IngredienteResponse(BaseModel):
    id: int
    nombre: str
    descripcion: str | None
    unidad_medida: UnidadMedida
    stock_actual: Decimal
    stock_minimo: Decimal
    costo_unitario: Decimal
    proveedor_id: int | None
    es_alergeno: bool
    tipo_alergeno: str | None
    requiere_refrigeracion: bool
    es_empaque: bool = False
    activo: bool
    creado_en: datetime

    model_config = {"from_attributes": True}


class EmpaqueCreate(BaseModel):
    nombre: str = Field(..., min_length=2, max_length=150)
    unidad_medida: UnidadMedida = UnidadMedida.CAJA
    stock_actual: Decimal = Field(default=Decimal("0"), ge=0)
    stock_minimo: Decimal = Field(default=Decimal("0"), ge=0)
    costo_unitario: Decimal = Field(default=Decimal("0"), ge=0)

    @field_validator("nombre", mode="before")
    @classmethod
    def limpiar_nombre(cls, value) -> str:
        return str(value or "").strip()

    @field_validator("unidad_medida")
    @classmethod
    def validar_unidad_empaque(cls, value: UnidadMedida) -> UnidadMedida:
        if value not in {UnidadMedida.CAJA, UnidadMedida.BOLSA, UnidadMedida.PIEZA}:
            raise ValueError("El empaque debe usar unidad caja, bolsa o pieza")
        return value

    @field_validator("stock_actual", "stock_minimo", mode="before")
    @classmethod
    def validar_existencia_entera(cls, value) -> Decimal:
        cantidad = Decimal(str(value or 0))
        if cantidad != cantidad.to_integral_value():
            raise ValueError("Las existencias de cajas y empaques deben ser enteras")
        return cantidad


# --- Productos ---

class FamiliaProductoCreate(BaseModel):
    nombre: str = Field(..., min_length=2, max_length=200)

    @field_validator("nombre", mode="before")
    @classmethod
    def limpiar_nombre(cls, value) -> str:
        return " ".join(str(value or "").strip().split())


class FamiliaProductoUpdate(BaseModel):
    nombre: str | None = Field(default=None, min_length=2, max_length=200)
    activo: bool | None = None

    @field_validator("nombre", mode="before")
    @classmethod
    def limpiar_nombre(cls, value) -> str | None:
        if value is None:
            return None
        return " ".join(str(value).strip().split())


class FamiliaProductoResponse(BaseModel):
    id: int
    nombre: str
    activo: bool
    creado_en: datetime

    model_config = {"from_attributes": True}


class ProductoCreate(BaseModel):
    codigo: str = Field(..., max_length=50)
    nombre: str = Field(..., max_length=200)
    descripcion: str | None = None
    categoria_id: int | None = None
    familia_id: int | None = Field(default=None, gt=0)
    presentacion: str | None = Field(default=None, max_length=100)
    precio_unitario: Decimal = Field(..., gt=0)
    precio_cafeteria: Decimal | None = Field(default=None, gt=0)
    precio_uber_eats: Decimal | None = Field(default=None, gt=0)
    precio_cdmx: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    costo_produccion: Decimal = Field(default=Decimal("0"), ge=0)
    unidad_medida: UnidadMedida = UnidadMedida.PIEZA
    stock_minimo: Decimal = Field(default=Decimal("0"), ge=0)
    caja_ingrediente_id: int | None = Field(default=None, gt=0)
    caja_cantidad: Decimal = Field(default=Decimal("1"), ge=0)
    clave_prod_serv_sat: str = "50181900"
    clave_unidad_sat: str = "H87"
    tasa_iva: TasaIVA = TasaIVA.TASA_0
    objeto_impuesto: str = "02"
    vida_util_dias: int | None = None
    requiere_refrigeracion: bool = False
    alergenos: str | None = None

    # NOM-051
    peso_neto_g: Decimal | None = None
    calorias_por_100g: int | None = None
    sodio_mg_por_100g: int | None = None
    azucar_g_por_100g: Decimal | None = None
    grasa_saturada_g_por_100g: Decimal | None = None
    grasa_trans_g_por_100g: Decimal | None = None
    contiene_edulcorantes: bool = False
    contiene_cafeina: bool = False

    @field_validator("codigo", mode="before")
    @classmethod
    def normalizar_codigo(cls, value) -> str:
        codigo = str(value or "").strip().upper()
        if not codigo:
            raise ValueError("El código es obligatorio")
        return codigo


class ProductoUpdate(BaseModel):
    nombre: str | None = None
    familia_id: int | None = Field(default=None, gt=0)
    presentacion: str | None = Field(default=None, max_length=100)
    precio_unitario: Decimal | None = Field(default=None, gt=0)
    precio_cafeteria: Decimal | None = Field(default=None, gt=0)
    precio_uber_eats: Decimal | None = Field(default=None, gt=0)
    precio_cdmx: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    costo_produccion: Decimal | None = Field(default=None, ge=0)
    tasa_iva: TasaIVA | None = None
    activo: bool | None = None
    stock_minimo: Decimal | None = Field(default=None, ge=0)
    caja_ingrediente_id: int | None = Field(default=None, gt=0)
    caja_cantidad: Decimal | None = Field(default=None, ge=0)


class ProductoCatalogo(BaseModel):
    """Datos de venta. Los costos y la configuración pertenecen a Inventario."""

    id: int
    nombre: str
    imagen: str | None = None
    familia_id: int | None = None
    familia_nombre: str | None = None
    presentacion: str | None = None
    precio_unitario: Decimal
    precio_cafeteria: Decimal | None = None
    precio_uber_eats: Decimal | None = None
    precio_cdmx: Decimal | None = None
    stock_actual: Decimal
    stock_minimo: Decimal
    activo: bool

    model_config = {"from_attributes": True}


class ProductoResponse(ProductoCatalogo):
    codigo: str
    descripcion: str | None
    categoria_id: int | None
    costo_produccion: Decimal
    unidad_medida: UnidadMedida
    caja_ingrediente_id: int | None = None
    caja_cantidad: Decimal
    tasa_iva: TasaIVA
    clave_prod_serv_sat: str
    alergenos: str | None
    vida_util_dias: int | None
    creado_en: datetime


# --- Movimientos de inventario ---

class ConteoProducto(BaseModel):
    producto_id: int = Field(gt=0, le=2_147_483_647, strict=True)
    cantidad_contada: int = Field(ge=0, lt=100_000_000, strict=True)
    cantidad_esperada: int | None = Field(default=None, gt=-100_000_000, lt=100_000_000, strict=True)
    notas: str | None = None


class MovimientoCreate(BaseModel):
    tipo: TipoMovimiento
    ingrediente_id: int | None = None
    producto_id: int | None = None
    cantidad: Decimal = Field(..., gt=0)
    costo_unitario: Decimal = Field(default=Decimal("0"), ge=0)
    lote_id: int | None = None
    referencia: str | None = None
    notas: str | None = None


class MovimientoResponse(BaseModel):
    id: int
    tipo: TipoMovimiento
    ingrediente_id: int | None
    producto_id: int | None
    cantidad: Decimal
    costo_unitario: Decimal
    referencia: str | None
    fecha: datetime

    model_config = {"from_attributes": True}


class CompraProductoItem(BaseModel):
    producto_id: int = Field(..., gt=0)
    cantidad: int = Field(..., gt=0)

    @field_validator("cantidad", mode="before")
    @classmethod
    def validar_cantidad_entera(cls, value) -> int:
        try:
            cantidad = Decimal(str(value))
        except Exception as exc:
            raise ValueError("La cantidad debe ser un entero") from exc
        if cantidad != cantidad.to_integral_value():
            raise ValueError("La cantidad debe ser un entero")
        return int(cantidad)


class CompraProductosCreate(BaseModel):
    items: list[CompraProductoItem] = Field(..., min_length=1, max_length=500)
    referencia: str | None = Field(default=None, max_length=200)
    notas: str | None = Field(default=None, max_length=500)


class CompraProductoDetalleResponse(BaseModel):
    producto_id: int
    producto_nombre: str
    cantidad: int
    stock_anterior: Decimal
    stock_nuevo: Decimal


class CompraProductosResponse(BaseModel):
    mensaje: str
    total_productos: int
    total_piezas: int
    detalles: list[CompraProductoDetalleResponse]


# --- Lotes ---

class LoteCreate(BaseModel):
    ingrediente_id: int
    numero_lote: str
    proveedor_id: int | None = None
    fecha_recepcion: date
    fecha_caducidad: date | None = None
    cantidad: Decimal = Field(..., gt=0)
    costo_unitario: Decimal = Field(..., ge=0)
    temperatura_recepcion: Decimal | None = None
    notas: str | None = None


class LoteResponse(BaseModel):
    id: int
    ingrediente_id: int
    numero_lote: str
    fecha_recepcion: date
    fecha_caducidad: date | None
    cantidad: Decimal
    cantidad_disponible: Decimal
    costo_unitario: Decimal

    model_config = {"from_attributes": True}
