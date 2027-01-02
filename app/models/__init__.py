"""Importación de todos los modelos para que SQLAlchemy los registre."""

from app.models.usuario import Usuario, RolUsuario  # noqa: F401
from app.models.cliente import Cliente  # noqa: F401
from app.models.inventario import (  # noqa: F401
    CategoriaProducto, FamiliaProducto, Ingrediente, Producto, Proveedor,
    LoteIngrediente, MovimientoInventario,
    UnidadMedida, CategoriaProductoEnum, TipoMovimiento, TasaIVA,
)
from app.models.receta import (  # noqa: F401
    Receta, RecetaIngrediente, OrdenProduccion, EstadoProduccion,
)
from app.models.empleado import (  # noqa: F401
    Empleado, RegistroNomina, RegistroAsistencia,
    TipoContrato, TipoJornada, Departamento,
)
from app.models.venta import (  # noqa: F401
    Venta, DetalleVenta, CorteCaja,
    MetodoPago, FormaPago, EstadoVenta,
)
from app.models.cafeteria import (  # noqa: F401
    CafeteriaCliente, CafeteriaVenta, DetalleCafeteriaVenta, PagoCafeteriaVenta,
    EstadoCuentaCafeteria,
)
from app.models.facturacion import (  # noqa: F401
    CFDIComprobante, CFDIConcepto,
    EstadoCFDI, TipoComprobante, TipoRelacion,
)
from app.models.cofepris import (  # noqa: F401
    RegistroTemperatura, RegistroLimpieza, ControlPlagas,
    InspeccionSanitaria, LicenciaSanitaria,
    TipoRegistro, EstadoCumplimiento, AreaEstablecimiento,
)
from app.models.pedido import (  # noqa: F401
    Pedido, DetallePedido, EstadoPedido, OrigenPedido,
)
from app.models.conteo_inventario import ConteoInventario  # noqa: F401
from app.models.gasto_fijo import GastoFijo  # noqa: F401
from app.models.egreso import Egreso  # noqa: F401
from app.models.resguardo import ResguardoControl  # noqa: F401
from app.models.contabilidad import (  # noqa: F401
    CuentaContable, AsientoContable, LineaAsiento, MovimientoBancario,
    TipoCuenta, NaturalezaCuenta, TipoAsiento,
)
from app.models.compras import (  # noqa: F401
    OrdenCompra, DetalleOrdenCompra, RecepcionOrdenCompra, CuentaPagar, PagoCuentaPagar,
    EvaluacionProveedor, EstadoOrdenCompra, EstadoCuentaPagar,
)
from app.models.lealtad import (  # noqa: F401
    Cupon, CuponCliente, HistorialPuntos, LealtadConfiguracion,
    NivelLealtad, TipoCupon, EstadoCupon,
)
from app.models.sucursal import (  # noqa: F401
    Sucursal, InventarioSucursal, Traspaso, DetalleTraspaso,
    EstadoTraspaso,
)
from app.models.merma import RegistroMerma, TipoMerma  # noqa: F401
from app.models.crm import (  # noqa: F401
    Campana, EncuestaSatisfaccion, InteraccionCliente, SegmentoCliente,
)
from app.models.calidad import (  # noqa: F401
    ChecklistCalidad, TrazabilidadLote, AlertaRecall, EstadoInspeccion,
)
from app.models.auditoria import (  # noqa: F401
    LogAuditoria, ConfiguracionSeguridad,
)
from app.models.pago_online import (  # noqa: F401
    PagoOnline, EstadoPago, ConektaWebhookEvent, ClipWebhookEvent,
)
from app.models.whatsapp import WhatsAppWebhookEvent  # noqa: F401
from app.models.uber_webhook import UberWebhookReceipt  # noqa: F401
from app.models.uber_operacion import UberConsent, UberCommand, UberMapping  # noqa: F401
from app.models.notificacion import FCMToken  # noqa: F401
from app.models.asistencia import (  # noqa: F401
    ChecadaAsistencia, VinculoAsistencia, SincronizacionAsistencia,
    PersonaHorarioAsistencia, HorarioSemanalAsistencia, TurnoFechaAsistencia,
)
