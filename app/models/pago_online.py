"""Modelo de pagos online (Conekta)."""

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import (
    String, DateTime, ForeignKey, Text, Numeric, Boolean, Enum as SAEnum,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
import enum

from typing import TYPE_CHECKING

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.pedido import Pedido


class EstadoPago(str, enum.Enum):
    PENDIENTE = "pendiente"
    PAGADO = "pagado"
    FALLIDO = "fallido"
    REEMBOLSADO = "reembolsado"


class PagoOnline(Base):
    __tablename__ = "pagos_online"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    pedido_id: Mapped[int] = mapped_column(ForeignKey("pedidos.id"), index=True)
    order_id_externo: Mapped[str] = mapped_column(String(100), unique=True)
    metodo: Mapped[str] = mapped_column(String(20))  # card, oxxo, spei
    monto: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    moneda: Mapped[str] = mapped_column(String(3), default="MXN")
    estado: Mapped[EstadoPago] = mapped_column(
        SAEnum(EstadoPago), default=EstadoPago.PENDIENTE
    )
    checkout_url: Mapped[str | None] = mapped_column(String(500))
    referencia: Mapped[str | None] = mapped_column(String(100))
    metadata_json: Mapped[str | None] = mapped_column(Text)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    pedido: Mapped["Pedido"] = relationship()  # noqa: F821


class ConektaWebhookEvent(Base):
    """Eventos de webhook recibidos para evitar reprocesar reintentos."""
    __tablename__ = "conekta_webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    event_type: Mapped[str | None] = mapped_column(String(80))
    order_id_externo: Mapped[str | None] = mapped_column(String(100), index=True)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    payload_json: Mapped[str | None] = mapped_column(Text)
    recibido_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class ClipWebhookEvent(Base):
    """Eventos de webhook de Clip para evitar replays y dobles cierres."""
    __tablename__ = "clip_webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    event_type: Mapped[str | None] = mapped_column(String(100))
    payment_id: Mapped[str | None] = mapped_column(String(120), index=True)
    venta_id: Mapped[int | None] = mapped_column(ForeignKey("ventas.id"), index=True)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    payload_json: Mapped[str | None] = mapped_column(Text)
    recibido_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
