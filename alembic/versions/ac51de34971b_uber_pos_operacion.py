"""Controles de la integración. La migración carece de credenciales y activadores."""

import sqlalchemy as sa
from alembic import op


revision = "ac51de34971b"
down_revision = "468ce4bf713a"
branch_labels = None
depends_on = None


def upgrade():
    schema = sa.inspect(op.get_bind())
    if not schema.has_table("uber_pos_consent"):
        op.create_table(
            "uber_pos_consent",
            sa.Column("client_id", sa.String(160), primary_key=True),
            sa.Column("store_id", sa.String(36), primary_key=True),
            sa.Column("usuario_id", sa.Integer(), nullable=False),
            sa.Column("challenge", sa.String(64)),
            sa.Column("browser", sa.String(64)),
            sa.Column("expires", sa.BigInteger(), nullable=False),
            sa.Column("verified", sa.BigInteger()),
        )
    if not schema.has_table("uber_pos_mapping"):
        op.create_table(
            "uber_pos_mapping",
            sa.Column("client_id", sa.String(160), primary_key=True),
            sa.Column("store_id", sa.String(36), primary_key=True),
            sa.Column("item_id", sa.String(160), primary_key=True),
            sa.Column("producto_id", sa.Integer(), nullable=False),
            sa.Column("signature", sa.String(64), nullable=False),
            sa.Column("usuario_id", sa.Integer(), nullable=False),
            sa.Column("updated", sa.BigInteger(), nullable=False),
            sa.UniqueConstraint("client_id", "store_id", "producto_id", name="uq_uber_pos_producto"),
        )
    if not schema.has_table("uber_pos_commands"):
        op.create_table(
            "uber_pos_commands",
            sa.Column("request_id", sa.String(36), primary_key=True),
            sa.Column("client_id", sa.String(160), nullable=False),
            sa.Column("store_id", sa.String(36), nullable=False),
            sa.Column("target", sa.String(200), nullable=False),
            sa.Column("action", sa.String(32), nullable=False),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.Column("estado", sa.String(24), nullable=False),
            sa.Column("usuario_id", sa.Integer(), nullable=False),
            sa.Column("created", sa.BigInteger(), nullable=False),
            sa.Column("desired", sa.String(240)),
        )
        op.create_index("ix_uber_pos_target", "uber_pos_commands", ["client_id", "store_id", "target", "created"])


def downgrade():
    # Conservar las claves de reintento y los controles al volver a la versión anterior.
    pass
