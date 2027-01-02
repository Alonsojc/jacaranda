"""
Configuración central del sistema de gestión de panadería.
Incluye configuración fiscal mexicana (SAT, IVA, ISR, IMSS).
"""

from pydantic_settings import BaseSettings
from pydantic import Field, SecretStr
from decimal import Decimal
import secrets


def _default_secret():
    """Genera una clave secreta aleatoria si no se configura una."""
    return secrets.token_urlsafe(64)


class Settings(BaseSettings):
    # --- Aplicación ---
    APP_NAME: str = "Jacaranda - Sistema de Gestión de Panadería"
    APP_VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    RAILWAY_ENVIRONMENT: str = ""
    DEBUG: bool = False
    SECRET_KEY: str = Field(default_factory=_default_secret)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480  # 8 horas
    FRONTEND_URL: str = "https://alonsojc.github.io/jacaranda/"

    # --- Base de datos ---
    DATABASE_URL: str = "sqlite:///./jacaranda.db"
    ALLOW_SQLITE_IN_PRODUCTION: bool = False
    ALLOW_CREATE_ALL_FALLBACK: bool = False
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    DB_POOL_RECYCLE_SECONDS: int = 1800

    # --- Operación ---
    BACKUP_DIR: str = ""  # SQLite: junto a la base; PostgreSQL: configurar volumen privado.
    BACKUP_RETENTION_DAYS: int = 7
    BACKUP_MAX_FILES: int = 20
    BACKUP_AUTO_CLEANUP: bool = False
    BACKUP_SCHEDULE_ENABLED: bool = False
    BACKUP_TIMEOUT_SECONDS: int = 300
    BACKUP_MIN_FREE_BYTES: int = 64 * 1024 * 1024
    # Compatibilidad: no se ejecutan restauraciones contra esta URL.
    BACKUP_VERIFY_DATABASE_URL: str = ""
    ALLOW_DB_RESTORE: bool = False
    PEDIDOS_CAPACIDAD_DIARIA: int = 0  # 0 = sin límite duro
    APP_TIMEZONE: str = "America/Mexico_City"
    DISABLED_MODULES: str = ""  # comma-separated; defaults below are used only in production

    # --- CORS (comma-separated origins) ---
    CORS_ORIGINS: str = "https://alonsojc.github.io"

    # --- Datos del negocio ---
    RAZON_SOCIAL: str = "JACARANDA REPOSTERIA MEXICANA"
    RFC: str = "JRM250227BZ2"  # Persona Moral - 12 caracteres
    REGIMEN_FISCAL: str = "601"  # General de Ley Personas Morales
    DOMICILIO_FISCAL_CP: str = "76146"  # Querétaro, QRO
    LUGAR_EXPEDICION: str = "76146"  # Querétaro, QRO

    # --- Configuración fiscal mexicana ---
    # IVA
    IVA_TASA_GENERAL: Decimal = Decimal("0.16")  # 16%
    IVA_TASA_ALIMENTOS_BASICOS: Decimal = Decimal("0.00")  # 0% pan básico
    IVA_TASA_FRONTERA: Decimal = Decimal("0.08")  # 8% zona fronteriza
    ZONA_FRONTERIZA: bool = False

    # IEPS (Impuesto Especial sobre Producción y Servicios)
    IEPS_BEBIDAS_AZUCARADAS: Decimal = Decimal("0.08")  # si aplica
    IEPS_ALIMENTOS_CALORICOS: Decimal = Decimal("0.08")  # >275 kcal/100g

    # ISR - Retenciones
    ISR_RETENCION_SERVICIOS: Decimal = Decimal("0.10")

    # --- IMSS / Nómina ---
    SALARIO_MINIMO_GENERAL: Decimal = Decimal("278.80")  # 2025 diario
    SALARIO_MINIMO_ZONA_FRONTERIZA: Decimal = Decimal("419.88")
    UMA_DIARIO: Decimal = Decimal("113.14")  # Unidad de Medida y Actualización
    UMA_MENSUAL: Decimal = Decimal("3439.46")

    # Cuotas patronales IMSS (porcentajes)
    IMSS_ENFERMEDADES_MATERNIDAD_PATRON: Decimal = Decimal("0.2040")
    IMSS_INVALIDEZ_VIDA_PATRON: Decimal = Decimal("0.0175")
    IMSS_RETIRO_PATRON: Decimal = Decimal("0.02")
    IMSS_CESANTIA_VEJEZ_PATRON: Decimal = Decimal("0.0315")
    IMSS_GUARDERIAS: Decimal = Decimal("0.01")
    INFONAVIT_PATRON: Decimal = Decimal("0.05")

    # Prestaciones LFT
    AGUINALDO_DIAS_MINIMO: int = 15
    PRIMA_VACACIONAL_PORCENTAJE: Decimal = Decimal("0.25")
    PTU_PORCENTAJE: Decimal = Decimal("0.10")  # 10% utilidades
    PTU_TOPE_MESES: int = 3  # Tope de 3 meses de salario

    # --- CFDI 4.0 ---
    CFDI_VERSION: str = "4.0"
    CFDI_SERIE_FACTURAS: str = "A"
    CFDI_SERIE_TICKETS: str = "T"
    CFDI_MONEDA: str = "MXN"
    CFDI_TIPO_COMPROBANTE_INGRESO: str = "I"
    CFDI_TIPO_COMPROBANTE_EGRESO: str = "E"
    CFDI_TIPO_COMPROBANTE_NOMINA: str = "N"
    CFDI_METODO_PAGO_PUE: str = "PUE"  # Pago en Una sola Exhibición
    CFDI_METODO_PAGO_PPD: str = "PPD"  # Pago en Parcialidades o Diferido

    # Anthropic API (OCR de tickets)
    ANTHROPIC_API_KEY: str = ""
    OCR_MODEL: str = "claude-haiku-4-5-20251001"

    # Conekta (pagos online)
    CONEKTA_API_KEY: str = ""
    CONEKTA_API_VERSION: str = "2.1.0"
    CONEKTA_SANDBOX_MODE: bool = True
    CONEKTA_WEBHOOK_KEY: str = ""
    CONEKTA_WEBHOOK_PUBLIC_KEY: str = ""

    # CLIP API (terminal de pagos)
    CLIP_API_KEY: str = ""
    CLIP_API_SECRET: str = ""
    CLIP_API_URL: str = "https://api.clip.mx"
    CLIP_PINPAD_API_URL: str = "https://api.payclip.io"
    CLIP_PINPAD_ENABLED: bool = False
    CLIP_PINPAD_AUTHORIZATION: str = ""
    CLIP_PINPAD_SERIAL_NUMBER: str = ""
    CLIP_PINPAD_MOCK_MODE: bool = True
    # Conservadas para no romper entornos antiguos; PinPad no documenta headers
    # secretos en callbacks y el webhook se verifica consultando la API de Clip.
    CLIP_WEBHOOK_SECRET: str = ""
    CLIP_ALLOW_UNSIGNED_WEBHOOKS: bool = False
    BACKEND_PUBLIC_URL: str = ""

    # Uber Eats: consultas de prueba, sin operaciones reales.
    UBER_EATS_SANDBOX_ENABLED: bool = False
    UBER_EATS_SANDBOX_CLIENT_ID: str = ""
    UBER_EATS_SANDBOX_CLIENT_SECRET: SecretStr = SecretStr("")
    UBER_EATS_SANDBOX_STORE_ID: str = ""

    # La recepción de avisos funciona aun cuando la operación esté bloqueada.
    UBER_EATS_PRODUCTION_CLIENT_ID: str = ""
    UBER_EATS_PRODUCTION_WEBHOOK_SECRET: SecretStr = SecretStr("")

    # Autorizaciones independientes, únicamente desde la configuración del servidor.
    UBER_EATS_PRODUCTION_APPROVED: bool = False
    UBER_EATS_PRODUCTION_MODE: str = "off"
    UBER_EATS_PRODUCTION_STORE_ID: str = ""
    UBER_EATS_PRODUCTION_CLIENT_SECRET: SecretStr = SecretStr("")
    UBER_EATS_PRODUCTION_SINCE: int = 0
    UBER_EATS_PRODUCTION_ORDERS: bool = False
    UBER_EATS_PRODUCTION_MENU: bool = False
    UBER_EATS_PRODUCTION_SALES: bool = False

    # CrossChex: disabled until the dedicated account and device are verified.
    CROSSCHEX_ENABLED: bool = False
    CROSSCHEX_REGION: str = "us"
    CROSSCHEX_COMPANY_ID: str = ""
    CROSSCHEX_DEVICE_SERIALS: str = ""
    CROSSCHEX_API_KEY: SecretStr = SecretStr("")
    CROSSCHEX_API_SECRET: SecretStr = SecretStr("")

    # BBVA API Market (conciliación de pagos)
    BBVA_CLIENT_ID: str = ""
    BBVA_CLIENT_SECRET: str = ""
    BBVA_API_URL: str = "https://apis.bbva.com/mexico/v1"
    BBVA_TOKEN_URL: str = "https://connect.bbva.com/token"
    BBVA_ACCOUNT_ID: str = ""

    # PAXSTORE Cloud API (terminal PAX A910S)
    PAXSTORE_ENABLED: bool = False
    PAXSTORE_ALLOW_REMOTE_COMMANDS: bool = False
    PAXSTORE_API_KEY: str = ""
    PAXSTORE_API_SECRET: str = ""
    PAXSTORE_API_URL: str = "https://api.whatspos.com/p-market-api"
    PAX_TERMINAL_SN: str = ""

    # --- COFEPRIS ---
    TEMPERATURA_MAXIMA_REFRIGERACION: Decimal = Decimal("4.0")  # °C
    TEMPERATURA_MAXIMA_CONGELACION: Decimal = Decimal("-18.0")  # °C
    TEMPERATURA_MINIMA_COCCION: Decimal = Decimal("74.0")  # °C
    DIAS_REVISION_COFEPRIS: int = 30  # Frecuencia de revisión interna

    # --- NOM-051 Etiquetado ---
    CALORIAS_EXCESO_100ML: int = 10
    CALORIAS_EXCESO_100G: int = 275
    SODIO_EXCESO_MG: int = 350
    AZUCAR_EXCESO_G: Decimal = Decimal("10.0")
    GRASA_SATURADA_EXCESO_G: Decimal = Decimal("4.0")
    GRASA_TRANS_EXCESO_G: Decimal = Decimal("0.5")

    # --- WhatsApp Business API ---
    WA_API_TOKEN: str = ""
    WA_PHONE_NUMBER_ID: str = ""
    WA_VERIFY_TOKEN: str = "jacaranda_wa_verify"
    WA_APP_SECRET: str = ""
    WA_ALLOW_UNSIGNED_WEBHOOKS: bool = False

    # --- Firebase Cloud Messaging (notificaciones push web) ---
    FIREBASE_WEB_CONFIG_JSON: str = ""
    FIREBASE_VAPID_PUBLIC_KEY: str = ""
    FIREBASE_SERVICE_ACCOUNT_JSON: str = ""
    FIREBASE_SERVICE_ACCOUNT_FILE: str = ""

    # --- Wallet digital de cliente frecuente ---
    APPLE_WALLET_PASS_TYPE_ID: str = ""
    APPLE_WALLET_TEAM_ID: str = ""
    APPLE_WALLET_ORG_NAME: str = "Jacaranda"
    APPLE_WALLET_CERT_PEM: str = ""
    APPLE_WALLET_KEY_PEM: str = ""
    APPLE_WALLET_WWDR_PEM: str = ""
    GOOGLE_WALLET_ISSUER_ID: str = ""
    GOOGLE_WALLET_CLASS_ID: str = ""
    GOOGLE_WALLET_SERVICE_ACCOUNT_JSON: str = ""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}

    @property
    def is_production(self) -> bool:
        environment = (self.RAILWAY_ENVIRONMENT or self.ENVIRONMENT).lower()
        return environment in {"prod", "production"} and not self.DEBUG


settings = Settings()
