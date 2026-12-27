-- ============================================================================
-- Sistema de Reclutamiento GF
-- Migracion 001 - Esquema PostgreSQL (17 tablas)
-- Motor objetivo: PostgreSQL 15/16
--
-- Caracteristicas:
--   * Sintaxis exclusivamente PostgreSQL (SERIAL, BOOLEAN, TIMESTAMPTZ, NUMERIC)
--   * Idempotente: CREATE TABLE / CREATE INDEX IF NOT EXISTS
--   * Tablas ordenadas respetando dependencias de claves foraneas
--   * Sin datos: el seed vive en 002_seed_postgres.sql
--
-- Ejecucion:
--   psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/001_schema_postgres.sql
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- 1. roles
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS roles (
    id_rol      SERIAL PRIMARY KEY,
    nombre      VARCHAR(50) NOT NULL,
    descripcion TEXT,
    CONSTRAINT uq_roles_nombre UNIQUE (nombre)
);

-- ----------------------------------------------------------------------------
-- 2. usuarios
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS usuarios (
    id_usuario     SERIAL PRIMARY KEY,
    nombre_usuario VARCHAR(50) NOT NULL,
    email          VARCHAR(100) NOT NULL,
    password_hash  VARCHAR(255) NOT NULL,
    rol_id         INTEGER NOT NULL,
    activo         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    ultimo_acceso  TIMESTAMPTZ,
    CONSTRAINT uq_usuarios_nombre_usuario UNIQUE (nombre_usuario),
    CONSTRAINT uq_usuarios_email UNIQUE (email),
    CONSTRAINT fk_usuarios_rol FOREIGN KEY (rol_id) REFERENCES roles (id_rol)
);

CREATE INDEX IF NOT EXISTS idx_usuarios_rol_id ON usuarios (rol_id);
CREATE INDEX IF NOT EXISTS idx_usuarios_activo ON usuarios (activo);

-- ----------------------------------------------------------------------------
-- 3. sucursales
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sucursales (
    id_sucursal    SERIAL PRIMARY KEY,
    nombre         VARCHAR(100) NOT NULL,
    ciudad         VARCHAR(100),
    direccion      TEXT,
    telefono       VARCHAR(20),
    activa         BOOLEAN NOT NULL DEFAULT TRUE,
    fecha_creacion TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_sucursales_nombre UNIQUE (nombre)
);

CREATE INDEX IF NOT EXISTS idx_sucursales_activa ON sucursales (activa);

-- ----------------------------------------------------------------------------
-- 4. cargos
--    Sin columna de ubicacion/direccion: la ubicacion se resuelve por
--    id_sucursal (normalizacion 3FN).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cargos (
    id_cargo       SERIAL PRIMARY KEY,
    nombre         VARCHAR(100) NOT NULL,
    descripcion    TEXT,
    departamento   VARCHAR(100),
    salario_minimo NUMERIC(10,2),
    salario_maximo NUMERIC(10,2),
    tipo_contrato  VARCHAR(50),
    id_sucursal    INTEGER,
    estado         VARCHAR(50) NOT NULL DEFAULT 'Activo',
    fecha_creacion TIMESTAMPTZ NOT NULL DEFAULT now(),
    fecha_cierre   DATE,
    CONSTRAINT fk_cargos_sucursal FOREIGN KEY (id_sucursal)
        REFERENCES sucursales (id_sucursal) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_cargos_id_sucursal ON cargos (id_sucursal);
CREATE INDEX IF NOT EXISTS idx_cargos_estado ON cargos (estado);
CREATE INDEX IF NOT EXISTS idx_cargos_departamento ON cargos (departamento);

-- ----------------------------------------------------------------------------
-- 5. candidatos
--    Sin curriculum_path (la fuente de verdad de archivos es documentos),
--    sin licencia (tabla licencias) y sin nivel_educativo (tabla estudios).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS candidatos (
    cedula           VARCHAR(10) PRIMARY KEY,
    nombre           VARCHAR(100) NOT NULL,
    apellido         VARCHAR(100) NOT NULL,
    email            VARCHAR(100) NOT NULL,
    resumen          TEXT,
    habilidades      TEXT,
    experiencia_anos INTEGER NOT NULL DEFAULT 0,
    direccion        VARCHAR(150),
    disponibilidad   VARCHAR(50),
    salario_esperado NUMERIC(10,2),
    fecha_registro   TIMESTAMPTZ NOT NULL DEFAULT now(),
    activo           BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_candidatos_email UNIQUE (email)
);

CREATE INDEX IF NOT EXISTS idx_candidatos_activo ON candidatos (activo);
CREATE INDEX IF NOT EXISTS idx_candidatos_disponibilidad ON candidatos (disponibilidad);
CREATE INDEX IF NOT EXISTS idx_candidatos_nombre_apellido ON candidatos (nombre, apellido);

-- ----------------------------------------------------------------------------
-- 6. telefonos
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS telefonos (
    id_telefono SERIAL PRIMARY KEY,
    cedula      VARCHAR(10) NOT NULL,
    numero      VARCHAR(20) NOT NULL,
    tipo        VARCHAR(50),
    CONSTRAINT fk_telefonos_candidato FOREIGN KEY (cedula)
        REFERENCES candidatos (cedula) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_telefonos_cedula ON telefonos (cedula);

-- ----------------------------------------------------------------------------
-- 7. referencias_personales
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS referencias_personales (
    id          SERIAL PRIMARY KEY,
    cedula      VARCHAR(10) NOT NULL,
    nombre      VARCHAR(100) NOT NULL,
    empresa     VARCHAR(150),
    cargo       VARCHAR(100),
    telefono    VARCHAR(20),
    email       VARCHAR(100),
    relacion    VARCHAR(50),
    descripcion TEXT,
    CONSTRAINT fk_referencias_candidato FOREIGN KEY (cedula)
        REFERENCES candidatos (cedula) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_referencias_cedula ON referencias_personales (cedula);

-- ----------------------------------------------------------------------------
-- 8. experiencias
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS experiencias (
    id_experiencia SERIAL PRIMARY KEY,
    cedula         VARCHAR(10) NOT NULL,
    empresa        VARCHAR(100) NOT NULL,
    cargo          VARCHAR(100) NOT NULL,
    fecha_inicio   DATE NOT NULL,
    fecha_fin      DATE,
    actual         BOOLEAN NOT NULL DEFAULT FALSE,
    descripcion    TEXT,
    CONSTRAINT fk_experiencias_candidato FOREIGN KEY (cedula)
        REFERENCES candidatos (cedula) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_experiencias_cedula ON experiencias (cedula);

-- ----------------------------------------------------------------------------
-- 9. cat_estado_estudio
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cat_estado_estudio (
    id_estado   SERIAL PRIMARY KEY,
    codigo      VARCHAR(50) NOT NULL,
    descripcion VARCHAR(100) NOT NULL,
    CONSTRAINT uq_cat_estado_estudio_codigo UNIQUE (codigo)
);

-- ----------------------------------------------------------------------------
-- 10. estudios
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS estudios (
    id_estudio      SERIAL PRIMARY KEY,
    cedula          VARCHAR(10) NOT NULL,
    nivel_estudio   VARCHAR(100) NOT NULL,
    titulo_obtenido VARCHAR(150),
    institucion     VARCHAR(150),
    fecha_inicio    DATE,
    fecha_fin       DATE,
    id_estado       INTEGER,
    CONSTRAINT fk_estudios_candidato FOREIGN KEY (cedula)
        REFERENCES candidatos (cedula) ON DELETE CASCADE,
    CONSTRAINT fk_estudios_estado FOREIGN KEY (id_estado)
        REFERENCES cat_estado_estudio (id_estado)
);

CREATE INDEX IF NOT EXISTS idx_estudios_cedula ON estudios (cedula);
CREATE INDEX IF NOT EXISTS idx_estudios_id_estado ON estudios (id_estado);

-- ----------------------------------------------------------------------------
-- 11. cat_estado_licencia
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cat_estado_licencia (
    id_estado   SERIAL PRIMARY KEY,
    codigo      VARCHAR(50) NOT NULL,
    descripcion VARCHAR(100) NOT NULL,
    CONSTRAINT uq_cat_estado_licencia_codigo UNIQUE (codigo)
);

-- ----------------------------------------------------------------------------
-- 12. licencias
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS licencias (
    id_licencia       SERIAL PRIMARY KEY,
    cedula            VARCHAR(10) NOT NULL,
    tipo              VARCHAR(100) NOT NULL,
    fecha_emision     DATE,
    fecha_vencimiento DATE,
    id_estado         INTEGER,
    CONSTRAINT fk_licencias_candidato FOREIGN KEY (cedula)
        REFERENCES candidatos (cedula) ON DELETE CASCADE,
    CONSTRAINT fk_licencias_estado FOREIGN KEY (id_estado)
        REFERENCES cat_estado_licencia (id_estado)
);

CREATE INDEX IF NOT EXISTS idx_licencias_cedula ON licencias (cedula);
CREATE INDEX IF NOT EXISTS idx_licencias_id_estado ON licencias (id_estado);
CREATE INDEX IF NOT EXISTS idx_licencias_vencimiento ON licencias (fecha_vencimiento);

-- ----------------------------------------------------------------------------
-- 13. cat_estado_postulacion
--     codigo en minusculas sin tildes (ej. en_revision, entrevista_tecnica).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cat_estado_postulacion (
    id_estado   SERIAL PRIMARY KEY,
    codigo      VARCHAR(50) NOT NULL,
    descripcion VARCHAR(100) NOT NULL,
    orden       INTEGER,
    CONSTRAINT uq_cat_estado_postulacion_codigo UNIQUE (codigo),
    CONSTRAINT ck_cat_estado_postulacion_codigo CHECK (codigo ~ '^[a-z_]+$')
);

-- ----------------------------------------------------------------------------
-- 14. cat_tipo_documento
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cat_tipo_documento (
    id_tipo     SERIAL PRIMARY KEY,
    codigo      VARCHAR(50) NOT NULL,
    descripcion VARCHAR(100) NOT NULL,
    CONSTRAINT uq_cat_tipo_documento_codigo UNIQUE (codigo)
);

-- ----------------------------------------------------------------------------
-- 15. postulaciones
--     estado referencia el catalogo por codigo (no por id).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS postulaciones (
    id_postulacion       SERIAL PRIMARY KEY,
    cedula               VARCHAR(10) NOT NULL,
    id_cargo             INTEGER NOT NULL,
    fecha_postulacion    TIMESTAMPTZ NOT NULL DEFAULT now(),
    estado               VARCHAR(50) NOT NULL DEFAULT 'recibido',
    fuente_reclutamiento VARCHAR(100),
    notas                TEXT,
    puntaje_evaluacion   INTEGER,
    fecha_actualizacion  TIMESTAMPTZ,
    activo               BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_postulaciones_cedula_cargo UNIQUE (cedula, id_cargo),
    CONSTRAINT fk_postulaciones_candidato FOREIGN KEY (cedula)
        REFERENCES candidatos (cedula) ON DELETE CASCADE,
    CONSTRAINT fk_postulaciones_cargo FOREIGN KEY (id_cargo)
        REFERENCES cargos (id_cargo) ON DELETE CASCADE,
    CONSTRAINT fk_postulaciones_estado FOREIGN KEY (estado)
        REFERENCES cat_estado_postulacion (codigo)
);

CREATE INDEX IF NOT EXISTS idx_postulaciones_cedula ON postulaciones (cedula);
CREATE INDEX IF NOT EXISTS idx_postulaciones_id_cargo ON postulaciones (id_cargo);
CREATE INDEX IF NOT EXISTS idx_postulaciones_estado ON postulaciones (estado);
CREATE INDEX IF NOT EXISTS idx_postulaciones_fecha ON postulaciones (fecha_postulacion);
CREATE INDEX IF NOT EXISTS idx_postulaciones_activo ON postulaciones (activo);

-- ----------------------------------------------------------------------------
-- 16. documentos
--     id_postulacion es NULLABLE: un CV de perfil se vincula solo por cedula.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documentos (
    id_documento   SERIAL PRIMARY KEY,
    cedula         VARCHAR(10) NOT NULL,
    id_postulacion INTEGER,
    id_tipo        INTEGER NOT NULL,
    nombre_archivo VARCHAR(255) NOT NULL,
    ruta_archivo   VARCHAR(500) NOT NULL,
    fecha_subida   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_documentos_candidato FOREIGN KEY (cedula)
        REFERENCES candidatos (cedula) ON DELETE CASCADE,
    CONSTRAINT fk_documentos_postulacion FOREIGN KEY (id_postulacion)
        REFERENCES postulaciones (id_postulacion) ON DELETE CASCADE,
    CONSTRAINT fk_documentos_tipo FOREIGN KEY (id_tipo)
        REFERENCES cat_tipo_documento (id_tipo)
);

CREATE INDEX IF NOT EXISTS idx_documentos_cedula ON documentos (cedula);
CREATE INDEX IF NOT EXISTS idx_documentos_id_postulacion ON documentos (id_postulacion);
CREATE INDEX IF NOT EXISTS idx_documentos_id_tipo ON documentos (id_tipo);

-- ----------------------------------------------------------------------------
-- 17. historial (bitacora de cambios de estado de una postulacion)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS historial (
    id_historial   SERIAL PRIMARY KEY,
    id_postulacion INTEGER NOT NULL,
    estado         VARCHAR(50) NOT NULL,
    fecha_registro TIMESTAMPTZ NOT NULL DEFAULT now(),
    descripcion    TEXT,
    CONSTRAINT fk_historial_postulacion FOREIGN KEY (id_postulacion)
        REFERENCES postulaciones (id_postulacion) ON DELETE CASCADE,
    CONSTRAINT fk_historial_estado FOREIGN KEY (estado)
        REFERENCES cat_estado_postulacion (codigo)
);

CREATE INDEX IF NOT EXISTS idx_historial_id_postulacion ON historial (id_postulacion);
CREATE INDEX IF NOT EXISTS idx_historial_estado ON historial (estado);
CREATE INDEX IF NOT EXISTS idx_historial_fecha ON historial (fecha_registro);

COMMIT;
