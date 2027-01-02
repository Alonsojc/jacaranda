"""
Jacaranda - Sistema de Gestión de Panadería
Cumple con normativa mexicana: SAT/CFDI 4.0, LFT, IMSS, COFEPRIS, NOM-051.
"""

import asyncio
import json
import logging
import os
import secrets
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from app.core.config import settings
from app.core.database import engine, Base, SessionLocal, get_db
from app.services.uber_pos import consent as uber_consent, gateway as uber_gateway
from app.services.uber_pos.access import Blocked as UberBlocked
from app.core.security import get_password_hash
from app.api.routes import router as api_router

from app.models import Usuario, RolUsuario


# ─── Logging estructurado ──────────────────────────────────────────
class JSONFormatter(logging.Formatter):
    """Formato JSON para logs en Railway/producción."""
    def format(self, record):
        log = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0]:
            log["exception"] = self.formatException(record.exc_info)
        return json.dumps(log, ensure_ascii=False)


def _setup_logging():
    level = logging.DEBUG if settings.DEBUG else logging.INFO
    root = logging.getLogger()
    root.setLevel(level)
    # Clear existing handlers
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    if settings.DEBUG:
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-8s [%(name)s] %(message)s"
        ))
    else:
        handler.setFormatter(JSONFormatter())
    root.addHandler(handler)
    # Quiet noisy libraries
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


_setup_logging()
logger = logging.getLogger("jacaranda")


def _seed_admin():
    """Crea usuario administrador inicial sin usar credenciales predecibles."""
    db = SessionLocal()
    try:
        admin = db.query(Usuario).filter(Usuario.rol == RolUsuario.ADMINISTRADOR).first()
        if not admin:
            # Usar contraseña de variable de entorno o generar una aleatoria
            password = os.environ.get("ADMIN_PASSWORD") or secrets.token_urlsafe(12)
            if os.environ.get("ADMIN_PASSWORD") and len(password) < 12:
                raise RuntimeError("ADMIN_PASSWORD debe tener al menos 12 caracteres")
            admin = Usuario(
                nombre="Administrador",
                email="admin@jacaranda.mx",
                hashed_password=get_password_hash(password),
                rol=RolUsuario.ADMINISTRADOR,
            )
            db.add(admin)
            db.commit()
            if not os.environ.get("ADMIN_PASSWORD"):
                logger.warning(
                    "========================================\n"
                    "  ADMIN CREADO - Cambie la contraseña!\n"
                    "  Email: admin@jacaranda.mx\n"
                    "  Password: (ver variable ADMIN_PASSWORD)\n"
                    "  Establezca ADMIN_PASSWORD en .env\n"
                    "========================================"
                )
                # Escribir password temporal a archivo seguro, no a logs
                try:
                    with open(".admin_password", "w") as f:
                        f.write(password)
                    os.chmod(".admin_password", 0o600)
                    logger.info("Password temporal guardado en .admin_password")
                except OSError:
                    pass  # En entornos read-only simplemente skip
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.core.security_validation import validate_secret_key
    validate_secret_key()

    if (
        settings.is_production
        and settings.DATABASE_URL.startswith("sqlite")
        and not settings.ALLOW_SQLITE_IN_PRODUCTION
    ):
        raise RuntimeError(
            "DATABASE_URL no puede usar SQLite en producción. Configure Postgres."
        )

    # Run Alembic migrations. In production, startup must fail if migrations fail.
    try:
        from alembic.config import Config
        from alembic import command
        alembic_cfg = Config("alembic.ini", attributes={"configure_logger": False})
        command.upgrade(alembic_cfg, "head")
        logger.info("Database migrations applied")
    except Exception as e:
        if settings.is_production and not settings.ALLOW_CREATE_ALL_FALLBACK:
            raise RuntimeError("Alembic migration failed in production") from e
        logger.warning("Alembic migration failed (%s), using create_all fallback", e)
        Base.metadata.create_all(bind=engine)
    from app.core.schema_guard import ensure_runtime_schema
    ensure_runtime_schema(engine)
    _seed_admin()
    if not settings.BACKUP_SCHEDULE_ENABLED:
        yield
        return
    from app.services.backup_service import programar_respaldos
    tarea = asyncio.create_task(programar_respaldos())
    try:
        yield
    finally:
        tarea.cancel()
        with suppress(asyncio.CancelledError):
            await tarea


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    description=(
        "Sistema integral de gestión para panadería y pastelería.\n\n"
        "## Módulos\n"
        "- **Inventario**: Control de ingredientes, productos, lotes y proveedores\n"
        "- **Recetas y Producción**: Costeo, planificación y trazabilidad\n"
        "- **Punto de Venta**: Ventas sin IVA por defecto y 8% al solicitar factura, tickets, corte de caja\n"
        "- **Facturación CFDI 4.0**: Emisión de comprobantes fiscales conforme al SAT\n"
        "- **Clientes**: Gestión con datos fiscales para facturación\n"
        "- **Empleados y Nómina**: LFT, IMSS, ISR, aguinaldo, vacaciones, PTU\n"
        "- **COFEPRIS**: Temperaturas, limpieza, inspecciones, control de plagas\n"
        "- **NOM-051**: Etiquetado con sellos de advertencia para productos empacados\n"
        "- **Reportes**: Ventas, IVA mensual, ISR provisional, dashboard\n\n"
        "## Cumplimiento Legal\n"
        "- SAT: CFDI 4.0, IVA (0% alimentos básicos / 16% preparados)\n"
        "- LFT: Jornadas, horas extra, aguinaldo, vacaciones (reforma 2023), PTU\n"
        "- IMSS: Cuotas obrero-patronales, SDI\n"
        "- COFEPRIS: NOM-251-SSA1-2009 (higiene alimentos)\n"
        "- NOM-051: Etiquetado frontal con sellos de advertencia"
    ),
    lifespan=lifespan,
)

# Rate limiting global
from app.core.rate_limit import RateLimitMiddleware
app.add_middleware(RateLimitMiddleware)

# Auditoría automática de operaciones de escritura
from app.core.audit_middleware import AuditMiddleware
app.add_middleware(AuditMiddleware)

# CORS — restringido a dominios configurados
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    allow_headers=[
        "Content-Type",
        "Authorization",
        "Cache-Control",
        "Pragma",
        "X-Admin-Override-Password",
        "X-Admin-Override-Motivo",
        "X-Requested-With",
    ],
)

# Rutas API
app.include_router(api_router, prefix="/api/v1")


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.rstrip("/") == "/api/v1/auth/clave-autorizacion":
        # Validation errors can otherwise echo the credential request body.
        return JSONResponse(status_code=422, content={"detail": "Completa los tres campos de la clave correctamente"})
    return await request_validation_exception_handler(request, exc)


# ─── Request logging middleware ─────────────────────────────────────
import time as _time


def _cors_headers_for_origin(origin: str | None) -> dict[str, str]:
    allowed_origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
    if origin and origin in allowed_origins:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }
    return {}


def _mark_api_response_uncacheable(request: Request, response) -> None:
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = _time.time()
    try:
        response = await call_next(request)
    except Exception:
        ms = round((_time.time() - start) * 1000)
        logger.exception(
            "%s %s failed %dms",
            request.method, request.url.path, ms,
        )
        if request.url.path.startswith("/api/"):
            return JSONResponse(
                status_code=500,
                content={"detail": "Error interno del servidor"},
                headers={
                    **_cors_headers_for_origin(request.headers.get("origin")),
                    "Cache-Control": "no-store",
                    "Pragma": "no-cache",
                },
            )
        raise
    ms = round((_time.time() - start) * 1000)
    if not request.url.path.startswith("/health"):
        logger.info(
            "%s %s %s %dms",
            request.method, request.url.path, response.status_code, ms,
        )
    _mark_api_response_uncacheable(request, response)
    return response


@app.get("/", tags=["Root"])
def root():
    return {
        "sistema": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "documentacion": "/docs",
        "modulos": [
            "inventario", "recetas", "produccion", "punto-de-venta",
            "facturacion-cfdi", "clientes", "empleados", "nomina",
            "cofepris", "nom-051", "reportes",
        ],
    }


_PUBLIC_DIR = Path(__file__).resolve().parent / "app" / "public"
_PUBLIC_HTML_HEADERS = {
    "Content-Language": "es-MX",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


@app.api_route("/aviso-de-privacidad", methods=["GET", "HEAD"], include_in_schema=False)
async def aviso_de_privacidad():
    return FileResponse(
        _PUBLIC_DIR / "aviso-de-privacidad.html",
        media_type="text/html",
        headers={**_PUBLIC_HTML_HEADERS, "Cache-Control": "no-cache"},
    )


_UBER_CALLBACK = uber_gateway.CALLBACK
_UBER_HEADERS = {
    **_PUBLIC_HTML_HEADERS, "Cache-Control": "no-store", "Pragma": "no-cache", "X-Robots-Tag": "noindex, nofollow",
}


@app.get(uber_consent.START, include_in_schema=False)
@app.get(uber_consent.START + "/", include_in_schema=False)
def uber_inicio(request: Request, db=Depends(get_db)):
    if str(request.base_url).rstrip("/") == uber_gateway.SITE and request.url.path == uber_consent.START:
        try:
            url, browser = uber_consent.begin(db, request.query_params)
            response = RedirectResponse(url, status_code=303, headers=_UBER_HEADERS)
            response.set_cookie(uber_consent.COOKIE, browser, secure=True, httponly=True, samesite="lax", max_age=600)
            return response
        except UberBlocked:
            pass
    return RedirectResponse(_UBER_CALLBACK, status_code=303, headers=_UBER_HEADERS)


@app.api_route(_UBER_CALLBACK, methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route(_UBER_CALLBACK + "/", methods=["GET", "HEAD"], include_in_schema=False)
def uber_regreso(request: Request, db=Depends(get_db)):
    """Sin un flujo solicitado por administración se descarta toda respuesta."""
    # También cubrimos la barra final para evitar que el 307 automático copie la consulta.
    if request.scope["query_string"] or request.url.path.endswith("/"):
        response = RedirectResponse(_UBER_CALLBACK, status_code=303, headers=_UBER_HEADERS)
        browser = request.cookies.get(uber_consent.COOKIE)
        if (browser and request.method == "GET" and request.url.path == _UBER_CALLBACK
                and str(request.base_url).rstrip("/") == uber_gateway.SITE):
            try:
                uber_consent.finish(db, request.query_params, browser)
            except UberBlocked:
                db.rollback()
            response.delete_cookie(uber_consent.COOKIE, secure=True, httponly=True, samesite="lax")
        return response
    return FileResponse(_PUBLIC_DIR / "uber-regreso.html", media_type="text/html", headers=_UBER_HEADERS)


@app.get("/health", tags=["Root"])
def health():
    return {"status": "ok"}


@app.get("/ready", tags=["Root"])
def ready():
    from sqlalchemy import text
    try:
        with engine.connect() as conn:
            if conn.dialect.name == "postgresql":
                conn.execute(text("SET LOCAL statement_timeout = '2000ms'"))
            conn.execute(text("SELECT 1"))
        return {"status": "ready"}
    except Exception:
        logger.warning("Database readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
