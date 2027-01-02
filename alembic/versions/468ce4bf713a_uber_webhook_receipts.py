"""Add a receipt log independent of orders, sales and store configuration."""

import sqlalchemy as sa
from alembic import op

revision = "468ce4bf713a"
down_revision = "e13457a8c962"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("uber_webhook_receipts"):
        return
    op.create_table(
        "uber_webhook_receipts",
        sa.Column("client_id", sa.String(160), primary_key=True),
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("event_type", sa.String(80), nullable=False),
        sa.Column("store_id", sa.String(36), nullable=False),
        sa.Column("resource_id", sa.String(36), nullable=True),
        sa.Column("event_time", sa.BigInteger(), nullable=False),
        sa.Column("recibido_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    # Older versions ignore this table. Keep receipts and retry protection across rollbacks.
    pass
