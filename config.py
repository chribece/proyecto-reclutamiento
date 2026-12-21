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
