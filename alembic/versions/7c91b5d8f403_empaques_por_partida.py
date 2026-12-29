"""Conservar el empaque consumido sin modificar partidas históricas."""

import sqlalchemy as sa
from alembic import op

revision = "7c91b5d8f403"
down_revision = "6f4dc29ed853"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for tabla in ("detalles_venta", "detalles_cafeteria_venta"):
        if not inspector.has_table(tabla):
            continue
        columnas = {c["name"] for c in inspector.get_columns(tabla)}
        if "empaque_ingrediente_id" not in columnas:
            op.add_column(tabla, sa.Column("empaque_ingrediente_id", sa.Integer(), nullable=True))
        if "empaque_consumido" not in columnas:
            op.add_column(tabla, sa.Column("empaque_consumido", sa.Numeric(12, 4), nullable=True))


def downgrade():
    # La aplicación anterior ignora las columnas. Conservar la trazabilidad al volver.
    pass
