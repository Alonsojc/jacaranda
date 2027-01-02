"""Registros de control. No guardan contactos, códigos, tokens ni la comanda."""

from sqlalchemy import BigInteger, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class UberConsent(Base):
    __tablename__ = "uber_pos_consent"

    client_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(Integer)
    challenge: Mapped[str | None] = mapped_column(String(64))
    browser: Mapped[str | None] = mapped_column(String(64))
    expires: Mapped[int] = mapped_column(BigInteger)
    verified: Mapped[int | None] = mapped_column(BigInteger)


class UberMapping(Base):
    __tablename__ = "uber_pos_mapping"
    __table_args__ = (
        UniqueConstraint("client_id", "store_id", "producto_id", name="uq_uber_pos_producto"),
    )

    client_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    producto_id: Mapped[int] = mapped_column(Integer)
    signature: Mapped[str] = mapped_column(String(64))
    usuario_id: Mapped[int] = mapped_column(Integer)
    updated: Mapped[int] = mapped_column(BigInteger)


class UberCommand(Base):
    __tablename__ = "uber_pos_commands"
    __table_args__ = (
        Index("ix_uber_pos_target", "client_id", "store_id", "target", "created"),
    )

    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(160))
    store_id: Mapped[str] = mapped_column(String(36))
    target: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(32))
    fingerprint: Mapped[str] = mapped_column(String(64))
    estado: Mapped[str] = mapped_column(String(24))
    usuario_id: Mapped[int] = mapped_column(Integer)
    created: Mapped[int] = mapped_column(BigInteger)
    desired: Mapped[str | None] = mapped_column(String(240))
