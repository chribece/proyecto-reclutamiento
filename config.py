import os
import tempfile

from dotenv import load_dotenv

# Cargar variables de entorno desde .env (si existe) antes de leer os.environ
load_dotenv()

# Obtener el directorio base del proyecto
basedir = os.path.abspath(os.path.dirname(__file__))

FLASK_ENV = os.environ.get('FLASK_ENV', 'development')
IS_PRODUCTION = FLASK_ENV == 'production'

# Fail-fast: en producción la SECRET_KEY es obligatoria (sin fallback silencioso)
if IS_PRODUCTION and not os.getenv("SECRET_KEY"):
    raise Exception("SECRET_KEY is required in production")

# PostgreSQL puro: DATABASE_URL es la única fuente de conexión
DATABASE_URL = os.environ.get('DATABASE_URL')

# Normalizar el esquema heredado postgres:// (Heroku/Neon/Supabase) a postgresql://
if DATABASE_URL and DATABASE_URL.startswith('postgres://'):
    DATABASE_URL = DATABASE_URL.replace('postgres://', 'postgresql://', 1)

if not DATABASE_URL or not DATABASE_URL.startswith('postgresql://'):
    raise Exception("DATABASE_URL must be a postgresql:// URI")


class Config:
    # Seguridad
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'dev-secret-key-2024-reclutamiento'
    DEBUG = os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'
    SESSION_COOKIE_SECURE = os.environ.get(
        'SESSION_COOKIE_SECURE', 'true' if IS_PRODUCTION else 'false'
    ).lower() == 'true'
    SESSION_COOKIE_HTTPONLY = True
    PERMANENT_SESSION_LIFETIME = 3600  # 1 hora

    # Configuración del servidor
    HOST = os.environ.get('HOST', '0.0.0.0')
    PORT = int(os.environ.get('PORT', 5000))

    # Base de datos PostgreSQL (única fuente de conexión)
    DATABASE_URL = DATABASE_URL
    DB_CONNECT_TIMEOUT = int(os.environ.get('DB_CONNECT_TIMEOUT', 10))
    DB_POOL_MIN = int(os.environ.get('DB_POOL_MIN', 1))
    DB_POOL_MAX = int(os.environ.get('DB_POOL_MAX', 10))

    # Archivos subidos: fuera del árbol del repositorio.
    # En producción debe fijarse UPLOAD_FOLDER (ver DEPLOY_CHECKLIST.md).
    UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER') or os.path.join(
        tempfile.gettempdir(), 'reclutamiento_uploads'
    )
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB

    # Correo saliente (recuperación de contraseña).
    # Por defecto apunta a MailHog (127.0.0.1:1025, sin TLS ni credenciales),
    # que es el servidor de pruebas local. En producción se fijan MAIL_* reales.
    MAIL_SERVER = os.environ.get('MAIL_SERVER', '127.0.0.1')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', 1025))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'false').lower() == 'true'
    MAIL_USE_SSL = os.environ.get('MAIL_USE_SSL', 'false').lower() == 'true'
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME') or None
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD') or None
    MAIL_DEFAULT_SENDER = os.environ.get(
        'MAIL_DEFAULT_SENDER', 'no-reply@repuestosguarandafigueroa.com'
    )
    MAIL_TIMEOUT = int(os.environ.get('MAIL_TIMEOUT', 10))

    # URL pública del sitio para armar el enlace del correo detrás de un proxy.
    APP_BASE_URL = (os.environ.get('APP_BASE_URL') or '').rstrip('/') or None

    # Proxies inversos de confianza (nginx/traefik). 0 = ninguno.
    # Con proxy detrás de TLS: 1, para que request.remote_addr (límite de IP)
    # y el esquema https del enlace del correo sean los reales.
    TRUST_PROXY_HOPS = int(os.environ.get('TRUST_PROXY_HOPS', 0))

    # Recuperación de contraseña
    PASSWORD_RESET_MINUTOS = int(os.environ.get('PASSWORD_RESET_MINUTOS', 30))
    PASSWORD_RESET_ESPERA_MINUTOS = int(os.environ.get('PASSWORD_RESET_ESPERA_MINUTOS', 5))
    PASSWORD_RESET_MAX_POR_IP = int(os.environ.get('PASSWORD_RESET_MAX_POR_IP', 5))
    PASSWORD_RESET_VENTANA_IP_MINUTOS = int(
        os.environ.get('PASSWORD_RESET_VENTANA_IP_MINUTOS', 10)
    )

    # Colores corporativos para uso en templates
    COLORS = {
        'primary': '#f2a517',      # Amarillo/Dorado
        'secondary': '#ef9120',    # Naranja
        'dark': '#161930',         # Azul oscuro/Navy
        'light': '#dcdde3'         # Gris claro
    }

    # Roles disponibles
    ROLES = {
        'admin': 'Administrador',
        'reclutador': 'Reclutador',
        'candidato': 'Candidato',
        'gerente': 'Gerente de RRHH'
    }
