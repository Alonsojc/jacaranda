"""Distinguir reintentos de capturas diferentes, sin reconstruir el historial."""

from alembic import op
import sqlalchemy as sa

revision = "e13457a8c962"
down_revision = "7c91b5d8f403"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for tabla in ("ventas", "cafeteria_ventas", "pedidos"):
        if inspector.has_table(tabla) and not any(
            columna["name"] == "request_fingerprint" for columna in inspector.get_columns(tabla)
        ):
            op.add_column(tabla, sa.Column("request_fingerprint", sa.String(64), nullable=True))


def downgrade():
    # La versión anterior ignora esta columna. No descartar las comprobaciones ya guardadas.
    pass
