# 🏢 Sistema de Reclutamiento GF

Sistema web para la gestión de procesos de reclutamiento y selección de personal.
Backend Flask sobre PostgreSQL, empaquetado con Docker para desplegar en VPS.

## 🚀 Características

- **Candidatos**: registro, perfil completo, historial educativo/laboral, referencias y subida de CVs.
- **Cargos**: creación de posiciones, requerimientos y tipo de contrato.
- **Postulaciones**: pipeline con estados, evaluación (1-10), notas y activación/desactivación.
- **Usuarios y roles**: Admin, Reclutador, Gerente de RRHH y Candidato, con control de acceso por rol.
- **Reportes**: PDF de candidatos y postulaciones, estadísticas del pipeline.
- **Operación**: healthcheck HTTP en `GET /api/health`.

## 🛠️ Stack tecnológico

| Capa | Tecnología |
|---|---|
| Lenguaje | Python 3.11 |
| Framework web | Flask 3.1 + Flask-Login + Flask-WTF |
| Base de datos | PostgreSQL 15/16 — **17 tablas normalizadas en 3FN** |
| Acceso a datos | `psycopg2-binary` + `ThreadedConnectionPool` (`database.py`) |
| Servidor de producción | Gunicorn 21 (2 workers, sin `--preload`) |
| Reportes | ReportLab 4 |
| Frontend | Jinja2, HTML5, CSS3, JavaScript |
| Contenedores | Docker + Docker Compose V2 |

## 📁 Estructura del proyecto

```
proyecto-reclutamiento/
├── app.py                     # Aplicación Flask (rutas, auth, healthcheck)
├── config.py                  # Configuración desde variables de entorno
├── database.py                # Pool de conexiones PostgreSQL
├── models.py                  # Acceso a datos (17 tablas)
├── forms.py                   # Formularios WTForms
├── utils.py                   # Utilidades (subida/descarga segura de archivos)
├── report_generator.py        # Generación de PDFs con ReportLab
├── requirements.txt           # Dependencias Python
├── Dockerfile                 # Imagen de producción (python:3.11-slim, usuario no-root)
├── docker-compose.vps.yml     # Despliegue en VPS (volumen, puerto, healthcheck)
├── .dockerignore              # Contexto de build (excluye .env, .git, venv, uploads)
├── migrations/
│   ├── 001_schema_postgres.sql
│   ├── 002_seed_postgres.sql
│   └── README.md              # Guía de migraciones
├── static/                    # CSS, JS e imágenes
└── templates/                 # Plantillas Jinja2
```

## 🧑‍💻 Instalación local

Requisitos: **Python 3.11** y **PostgreSQL 15/16** (cliente `psql` incluido).

```bash
git clone https://github.com/tu-usuario/proyecto-reclutamiento.git
cd proyecto-reclutamiento

python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env            # completar SECRET_KEY y DATABASE_URL
createdb reclutamiento
```

Aplicar el esquema y los datos maestros (ver [migrations/README.md](migrations/README.md)):

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/001_schema_postgres.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql
```

Ejecutar en desarrollo:

```bash
python app.py
```

## 🔧 Variables de entorno

Todas se leen en `config.py`; el archivo `.env` **nunca** se versiona.

| Variable | Obligatoria | Descripción |
|---|---|---|
| `FLASK_ENV` | No (`development`) | `development` o `production`. En `production` la `SECRET_KEY` es obligatoria (fail-fast) y `SESSION_COOKIE_SECURE` pasa a `True` por defecto. |
| `SECRET_KEY` | Sí en producción | Firma de sesiones. Generar con `python -c "import secrets; print(secrets.token_hex(32))"`. |
| `DATABASE_URL` | **Sí** | Única fuente de conexión: `postgresql://usuario:password@host:5432/reclutamiento`. El esquema heredado `postgres://` se normaliza automáticamente. |
| `DB_POOL_MIN` | No (`1`) | Conexiones mínimas del pool. |
| `DB_POOL_MAX` | No (`10`) | Conexiones máximas **por proceso**. Con Gunicorn `--workers 2` el peor caso es `2 × DB_POOL_MAX`. |
| `DB_CONNECT_TIMEOUT` | No (`10`) | Segundos de espera al abrir una conexión. |
| `UPLOAD_FOLDER` | No | Directorio de CVs subidos. Vacío = `tempdir` del sistema (desarrollo). En Docker: `/var/lib/reclutamiento/uploads`. |
| `SESSION_COOKIE_SECURE` | No | `True` = cookies solo por HTTPS. Ojo: con `FLASK_ENV=production` el valor por defecto es `True`. |

Además existen `HOST`, `PORT` y `FLASK_DEBUG` para el servidor de desarrollo.
El bloque `DB_HOST/DB_PORT/DB_USER/...` de `.env.example` es legado y se ignora:
la aplicación solo usa `DATABASE_URL`.

## 🗄️ Base de datos

El esquema vive en `migrations/` y es **idempotente** (se puede reaplicar):

| Archivo | Contenido |
|---|---|
| [`migrations/001_schema_postgres.sql`](migrations/001_schema_postgres.sql) | DDL de las 17 tablas, claves foráneas e índices |
| [`migrations/002_seed_postgres.sql`](migrations/002_seed_postgres.sql) | Datos maestros (roles, sucursales, catálogos) |
| [`migrations/README.md`](migrations/README.md) | Orden de ejecución, verificación, creación del primer admin y rollback |

El orden **no es opcional** (`001` → `002`). El seed no crea usuarios: el primer
administrador se crea con el procedimiento interactivo de
`migrations/README.md` (§4), sin contraseñas en el repositorio.

Verificación rápida:

```bash
psql "$DATABASE_URL" -c "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';"
# debe devolver 17
```

## 🐳 Despliegue con Docker

### 1. Construir la imagen

```bash
docker build -t guarandaf_reclutamiento:latest .
```

La imagen usa `python:3.11-slim`, instala dependencias con `--no-cache-dir`, corre
como usuario **no-root** (`appuser`), expone el puerto `8000`, arranca con
`gunicorn --workers 2 --timeout 120 app:app` y trae `HEALTHCHECK` contra
`/api/health` (implementado con `urllib` de la stdlib).

### 2. Levantar con Compose

```bash
cp .env.example .env      # SECRET_KEY y DATABASE_URL reales
docker compose -f docker-compose.vps.yml up -d --build
```

`docker-compose.vps.yml` define:

- **Volumen persistente** `reclutamiento_uploads` montado en `/var/lib/reclutamiento/uploads`
  (coincide con `UPLOAD_FOLDER`; sobrevive a rebuilds).
- **Puerto** `8000:8000`, activo solo para pruebas. En el VPS con reverse proxy
  (nginx/traefik) comentar ese mapeo y exponer el servicio por la red interna.
- **`restart: unless-stopped`** y `healthcheck` equivalente al del `Dockerfile`.
- **`SECRET_KEY` y `DATABASE_URL` se inyectan desde `.env`** (`env_file`), nunca
  se escriben en el compose.

### 3. Cookies y HTTPS

```yaml
# Pruebas por HTTP sin SSL (temporal):
SESSION_COOKIE_SECURE: "False"
# Con subdominio y HTTPS activos: quitar la línea (default True en producción)
```

Si se deja el valor por defecto con `FLASK_ENV=production` y se navega por HTTP,
el navegador no enviará la cookie de sesión y el login fallará.

### 4. Red externa con `guarandaf_postgres`

El compose trae la red externa **comentada** porque su nombre depende del VPS:

```yaml
services:
  reclutamiento:
    # networks:
    #   - guarandaf_net

# networks:
#   guarandaf_net:
#     external: true
```

Descomentar cuando el administrador confirme el nombre real de la red compartida
con el contenedor `guarandaf_postgres`, y ajustar la conexión:

```bash
DATABASE_URL=postgresql://usuario:password@guarandaf_postgres:5432/reclutamiento
```

> En la red `bridge` por defecto de Docker no hay resolución DNS por nombre de
> contenedor: para usar `guarandaf_postgres` como host hace falta una red
> definida por el usuario (como la externa de arriba).

### 5. Migraciones en el VPS

`migrations/` viaja en el repositorio y en la imagen, pero la imagen de la
aplicación **no incluye `psql`** (solo `psycopg2`). Aplicar las migraciones con
el cliente del contenedor de PostgreSQL:

```bash
docker exec -i guarandaf_postgres psql -U "$POSTGRES_USER" -d reclutamiento \
  -v ON_ERROR_STOP=1 < migrations/001_schema_postgres.sql
docker exec -i guarandaf_postgres psql -U "$POSTGRES_USER" -d reclutamiento \
  -v ON_ERROR_STOP=1 < migrations/002_seed_postgres.sql
```

O desde el host del VPS, si tiene `psql` instalado:

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/001_schema_postgres.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql
```

> `POSTGRES_USER` corresponde al contenedor de la base de datos; el nombre real
> puede variar según su compose. El orden `001` → `002` no es opcional.

## 🔒 Seguridad

- Autenticación con Flask-Login, hashing de contraseñas y protección CSRF.
- Control de acceso por roles y validación de entrada en formularios.
- Subida de CVs validada (tipo y tamaño) y servida mediante descarga controlada.
- Contenedor con usuario no-root y `.env` excluido del contexto de build.

## 🤝 Contribución

1. Crear una rama: `git checkout -b feature/NuevaFuncionalidad`
2. Commit de cambios: `git commit -m 'Agrega nueva funcionalidad'`
3. Push y Pull Request

## 📄 Licencia

Este proyecto está licenciado bajo la Licencia MIT.

---

🏢 **GF Reclutamiento** — Transformando la gestión de talento humano
