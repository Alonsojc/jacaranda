"""Configuración de base de datos SQLAlchemy (SQLite / PostgreSQL)."""

from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker, DeclarativeBase, Session

from app.core.config import settings

_connect_args: dict[str, bool | int] = {}
_engine_options = {
    "connect_args": _connect_args,
    "echo": settings.DEBUG,
    "pool_pre_ping": True,
}
if settings.DATABASE_URL.startswith("sqlite"):
    _connect_args["check_same_thread"] = False
else:
    _connect_args["connect_timeout"] = 5
    _engine_options.update(
        {
            "pool_timeout": 5,
            "pool_size": settings.DB_POOL_SIZE,
            "max_overflow": settings.DB_MAX_OVERFLOW,
            "pool_recycle": settings.DB_POOL_RECYCLE_SECONDS,
        }
    )

engine = create_engine(settings.DATABASE_URL, **_engine_options)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def bloquear_transaccion(db: Session, grupo: int, clave: int) -> None:
    """Serializa cambios aun cuando todavía no hay una fila que bloquear."""
    connection = db.connection()
    if connection.dialect.name == "postgresql":
        db.execute(func.pg_advisory_xact_lock(grupo, clave).select())
    elif connection.dialect.name == "sqlite":
        sqlite = connection.connection.driver_connection
        if sqlite is not None and not sqlite.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")


def get_db():
    """Dependency para obtener sesión de base de datos."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
