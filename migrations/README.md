# Migraciones PostgreSQL — Sistema de Reclutamiento GF

Esquema normalizado (3FN, 17 tablas) para PostgreSQL 15/16.
Los scripts son **idempotentes**: se pueden reaplicar sin duplicar datos ni fallar.

| Archivo | Contenido | Idempotencia |
|---|---|---|
| `001_schema_postgres.sql` | DDL de las 17 tablas, FKs e índices | `CREATE TABLE/INDEX IF NOT EXISTS` |
| `002_seed_postgres.sql` | Datos maestros (roles, sucursales, catálogos) | `ON CONFLICT ... DO NOTHING` |
| `003_banco_talento.sql` | Banco de Talento: `postulaciones.tipo_postulacion`, `id_cargo` nullable e índices únicos parciales | `ADD COLUMN IF NOT EXISTS`, `DROP ... IF EXISTS`, `DO $$ ... $$` |
| `004_password_resets.sql` | Recuperación de contraseña: tabla `password_resets` (hash SHA-256, un solo uso, caducidad) | `CREATE TABLE/INDEX IF NOT EXISTS` |

`003` **no crea tablas**: el esquema sigue teniendo 17 tablas. `004` añade una
tabla nueva (18) para los tokens de recuperación de contraseña.

Los scripts están envueltos en `BEGIN; ... COMMIT;`: si un statement falla, la
transacción se revierte completa.

---

## 1. Requisitos

- PostgreSQL **15 o 16** (usa `TIMESTAMPTZ`, `CREATE INDEX IF NOT EXISTS` y
  `ON CONFLICT`, disponibles desde 9.5/9.6).
- Cliente `psql` de la misma versión mayor.
- Base de datos vacía (el esquema se crea en `public`).

```bash
createdb reclutamiento
```

---

## 2. Orden de ejecución

El orden **no es opcional**: `002` inserta datos que dependen de las tablas de
`001`, `001` crea las tablas respetando las dependencias de FKs
(`roles → usuarios`, `sucursales → cargos`, `cat_estado_* → postulaciones`,
`postulaciones → documentos/historial`) y `003` altera `postulaciones`, que debe
existir ya.

```bash
# 1) Esquema
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/001_schema_postgres.sql

# 2) Datos maestros
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql

# 3) Banco de Talento / postulación espontánea
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/003_banco_talento.sql

# 4) Recuperación de contraseña
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/004_password_resets.sql
```

`ON_ERROR_STOP=1` es obligatorio: sin él, `psql` continúa tras un error y deja
la base en un estado parcial.

### Con variables de entorno

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/001_schema_postgres.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/003_banco_talento.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/004_password_resets.sql
```

---

## 3. Verificación

### 3.1 Estructura

```sql
-- Deben ser 17
SELECT count(*) AS tablas
FROM information_schema.tables
WHERE table_schema = 'public' AND table_type = 'BASE TABLE';

-- Inventario de claves foraneas
SELECT conname        AS constraint,
       conrelid::regclass AS tabla,
       confrelid::regclass AS referencia
FROM pg_constraint
WHERE contype = 'f'
ORDER BY 2, 1;
```

`psql` equivalente:

```bash
psql -d reclutamiento -c '\dt'
psql -d reclutamiento -c '\d+ postulaciones'
```

### 3.2 Datos maestros

```sql
SELECT 'roles'                 AS tabla, count(*) FROM roles
UNION ALL SELECT 'sucursales',            count(*) FROM sucursales
UNION ALL SELECT 'cat_estado_postulacion', count(*) FROM cat_estado_postulacion
UNION ALL SELECT 'cat_tipo_documento',    count(*) FROM cat_tipo_documento
UNION ALL SELECT 'cat_estado_licencia',   count(*) FROM cat_estado_licencia
UNION ALL SELECT 'cat_estado_estudio',    count(*) FROM cat_estado_estudio
ORDER BY 1;
```

Resultado esperado:

| tabla | filas |
|---|---|
| `cat_estado_estudio` | 4 |
| `cat_estado_licencia` | 4 |
| `cat_estado_postulacion` | 8 |
| `cat_tipo_documento` | 1 |
| `roles` | 4 |
| `sucursales` | 7 |

Además:

```sql
-- No debe haber usuarios sembrados
SELECT count(*) FROM usuarios;          -- 0

-- Codigos de estado en minusculas y sin tildes
SELECT codigo FROM cat_estado_postulacion WHERE codigo !~ '^[a-z_]+$';  -- 0 filas

-- Roles con IDs fijos
SELECT id_rol, nombre FROM roles ORDER BY id_rol;  -- 1 admin, 2 reclutador, 3 gerente, 4 candidato
```

### 3.3 Idempotencia

Ejecutar `002` dos veces seguidas y comparar los conteos de la sección 3.2:

```bash
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql
```

Ambas ejecuciones deben terminar con `COMMIT` y los `count(*)` deben ser
idénticos. `001` también puede reaplicarse sin efecto (no crea nada nuevo).

> Nota: al reejecutar el seed, las secuencias de los catálogos avanzan aunque no
> se inserten filas (`INSERT ... ON CONFLICT` consume `nextval`). Eso deja
> huecos en los IDs autoincrementales, lo cual es inofensivo. La secuencia de
> `roles` se resincroniza con `setval` al final del seed.

### 3.4 Banco de Talento (`003`)

```sql
-- id_cargo debe quedar NULLABLE y tipo_postulacion debe existir
SELECT column_name, is_nullable, column_default
  FROM information_schema.columns
 WHERE table_name = 'postulaciones'
   AND column_name IN ('id_cargo', 'tipo_postulacion');

-- CHECK tipo <-> id_cargo
SELECT conname, pg_get_constraintdef(oid) AS definicion
  FROM pg_constraint
 WHERE conrelid = 'postulaciones'::regclass
   AND conname = 'ck_postulaciones_tipo_cargo';

-- Índices únicos parciales
SELECT indexname, indexdef
  FROM pg_indexes
 WHERE tablename = 'postulaciones'
   AND indexname IN ('uq_postulaciones_cedula_cargo', 'uq_postulaciones_espontanea');

-- Todas las filas existentes deben haber quedado como 'vacante'
SELECT tipo_postulacion, count(*) FROM postulaciones GROUP BY 1;
```

Resultado esperado:

| Comprobación | Esperado |
|---|---|
| `id_cargo` | `is_nullable = YES` |
| `tipo_postulacion` | `is_nullable = NO`, default `'vacante'` |
| `ck_postulaciones_tipo_cargo` | existe y exige `id_cargo NOT NULL` solo para `'vacante'` |
| `uq_postulaciones_cedula_cargo` | índice único **parcial** con `WHERE id_cargo IS NOT NULL` |
| `uq_postulaciones_espontanea` | índice único parcial con `WHERE tipo_postulacion = 'espontanea'` |
| `GROUP BY tipo_postulacion` | solo `vacante` (salvo espontáneas ya insertadas) |

> ⚠️ `003` cambia el **esquema**, no el **código**. Mientras `models.py` y
> `app.py` no envíen `tipo_postulacion` y no usen `LEFT JOIN cargos`, las
> postulaciones espontáneas no se podrán insertar desde la aplicación ni
> aparecerán en listados y reportes. Ver la cabecera de
> `003_banco_talento.sql` y la sección 7.

---

## 4. Crear el primer administrador (sin contraseñas en el repo)

El seed **no crea usuarios**. El primer admin se crea una sola vez, en el
servidor, con la contraseña leída por teclado (nunca en el historial de shell,
nunca en `.env`, nunca en el repositorio).

Requisitos: `DATABASE_URL` exportada y el `venv` activo con `psycopg2-binary`
y `Werkzeug` instalados.

```bash
python - <<'PY'
import getpass
import os

import psycopg2
from werkzeug.security import generate_password_hash

email = input("Email del admin: ").strip()
nombre_usuario = input("Nombre de usuario: ").strip()
password = getpass.getpass("Contrasena: ")
if password != getpass.getpass("Repetir contrasena: "):
    raise SystemExit("Las contrasenas no coinciden")
if len(password) < 12:
    raise SystemExit("Usa al menos 12 caracteres")

with psycopg2.connect(os.environ["DATABASE_URL"]) as conn:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO usuarios (nombre_usuario, email, password_hash, rol_id)
            VALUES (%s, %s, %s, 1)
            ON CONFLICT DO NOTHING
            RETURNING id_usuario
            """,
            (nombre_usuario, email, generate_password_hash(password, method="pbkdf2:sha256")),
        )
        row = cur.fetchone()

if row:
    print("Admin creado con id_usuario =", row[0])
else:
    print("El usuario ya existia; no se modifico nada")
PY
```

Verificación:

```sql
SELECT id_usuario, nombre_usuario, email, rol_id, activo
FROM usuarios ORDER BY id_usuario;
```

Para **rotar** la contraseña de un admin existente, repetir el procedimiento con
un `UPDATE` en lugar del `INSERT` (nunca reutilizar la contraseña inicial).

---

## 5. Notas de integridad y compatibilidad

| Tema | Detalle |
|---|---|
| **Estados en minúsculas** | `postulaciones.estado` y `historial.estado` referencian `cat_estado_postulacion(codigo)`. Insertar `'Recibido'` (con mayúscula) **falla por FK**. La capa de datos (Fase 3/4) debe enviar `'recibido'`, `'en_revision'`, etc. |
| **`fecha_actualizacion`** | PostgreSQL no tiene `ON UPDATE CURRENT_TIMESTAMP`. La columna queda `NULL` y debe actualizarla la aplicación (o un trigger, si se decide añadirlo en una migración posterior). |
| **`documentos` + CASCADE** | Borrar una postulación elimina sus filas de `documentos`, pero **no** los archivos en `UPLOAD_FOLDER`. La limpieza del binario es responsabilidad de la aplicación (Fase 4). |
| **CV de perfil** | `documentos.id_postulacion` es `NULL` para CVs asociados solo al candidato (`cedula` + `id_tipo = 1`). |
| **Sin columnas desnormalizadas** | No existen `candidatos.curriculum_path`, `candidatos.licencia` ni `candidatos.nivel_educativo`: se resuelven con `documentos`, `licencias` y `estudios`. Tampoco `cargos.ubicacion`: se resuelve con `id_sucursal`. |
| **`candidatos.direccion`** | Texto libre (no se normaliza contra `sucursales`). |

---

## 6. Rollback / reinicio (solo desarrollo)

Los scripts **no borran datos** (no hay `DROP TABLE` ni `DELETE`). `003` sí usa
`DROP CONSTRAINT IF EXISTS` / `DROP INDEX IF EXISTS`, porque sustituye el
`UNIQUE (cedula, id_cargo)` por índices únicos parciales; su rollback completo
está comentado al final de `003_banco_talento.sql`.

Para reiniciar una base de desarrollo desde cero, la operación es manual y
**destructiva**:

```bash
# ¡Borra TODOS los datos del esquema public! Solo en desarrollo.
psql -d reclutamiento -c 'DROP SCHEMA public CASCADE; CREATE SCHEMA public;'
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/001_schema_postgres.sql
psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql
```

En producción: `pg_dump` antes de cualquier cambio de esquema y nunca ejecutar
el bloque anterior.

---

## 7. Qué NO hacen estas migraciones

- No crean usuarios ni contraseñas (ver sección 4).
- No migran datos del dump MySQL histórico (`dump-reclutamiento-*.sql`): el
  proyecto arranca con base limpia (ver `DECISIONS.md`, D-007).
- No crean triggers ni funciones.
- No configuran roles/permisos de PostgreSQL ni `pg_hba.conf`.
- `003` **no toca el código**: `models.py`/`app.py` deben enviar
  `tipo_postulacion` y cambiar los `JOIN cargos` por `LEFT JOIN` antes de usar
  el Banco de Talento desde la aplicación.
- `003` no crea una tabla catálogo para el tipo de postulación (sería la 18ª
  tabla): el dominio `{'vacante', 'espontanea'}` se controla con un `CHECK`.
