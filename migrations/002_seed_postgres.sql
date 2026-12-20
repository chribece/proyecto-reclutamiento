-- ============================================================================
-- Sistema de Reclutamiento GF
-- Migracion 002 - Seed de datos maestros (idempotente)
-- Motor objetivo: PostgreSQL 15/16
--
-- Caracteristicas:
--   * 100% idempotente: ON CONFLICT ... DO NOTHING
--   * NO crea usuarios ni contrasenas (el primer admin se crea por CLI,
--     ver migrations/README.md)
--   * Requiere que 001_schema_postgres.sql se haya aplicado antes
--
-- Ejecucion:
--   psql -d reclutamiento -v ON_ERROR_STOP=1 -f migrations/002_seed_postgres.sql
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- roles (IDs fijos: 1=admin, 2=reclutador, 3=gerente, 4=candidato)
-- ON CONFLICT sin objetivo cubre tanto la PK como el UNIQUE(nombre).
-- ----------------------------------------------------------------------------
INSERT INTO roles (id_rol, nombre, descripcion) VALUES
    (1, 'admin',     'Administrador del sistema'),
    (2, 'reclutador', 'Reclutador de personal'),
    (3, 'gerente',   'Gerente de RRHH'),
    (4, 'candidato', 'Candidato a puesto')
ON CONFLICT DO NOTHING;

-- Sincronizar la secuencia con los IDs insertados explicitamente
SELECT setval(
    pg_get_serial_sequence('roles', 'id_rol'),
    (SELECT COALESCE(MAX(id_rol), 1) FROM roles)
);

-- ----------------------------------------------------------------------------
-- sucursales (ciudad se deja NULL: no se inventan datos)
-- ----------------------------------------------------------------------------
INSERT INTO sucursales (nombre) VALUES
    ('El Inca'),
    ('Mitad del Mundo'),
    ('Occidental'),
    ('Calderón'),
    ('Tumbaco'),
    ('Labrador'),
    ('Selva Alegre')
ON CONFLICT (nombre) DO NOTHING;

-- ----------------------------------------------------------------------------
-- cat_estado_postulacion (codigos en minusculas, sin tildes, con orden)
-- ----------------------------------------------------------------------------
INSERT INTO cat_estado_postulacion (codigo, descripcion, orden) VALUES
    ('recibido',            'Recibido',            1),
    ('en_revision',         'En revisión',         2),
    ('entrevista_tecnica',  'Entrevista técnica',  3),
    ('entrevista_rrhh',     'Entrevista RRHH',     4),
    ('oferta',              'Oferta',              5),
    ('contratado',          'Contratado',          6),
    ('rechazado',           'Rechazado',           7),
    ('descartado',          'Descartado',          8)
ON CONFLICT (codigo) DO NOTHING;

-- ----------------------------------------------------------------------------
-- cat_tipo_documento
-- ----------------------------------------------------------------------------
INSERT INTO cat_tipo_documento (codigo, descripcion) VALUES
    ('CV', 'Currículum Vitae')
ON CONFLICT (codigo) DO NOTHING;

-- ----------------------------------------------------------------------------
-- cat_estado_licencia
-- ----------------------------------------------------------------------------
INSERT INTO cat_estado_licencia (codigo, descripcion) VALUES
    ('vigente',    'Vigente'),
    ('por_vencer', 'Por vencer'),
    ('vencida',    'Vencida'),
    ('suspendida', 'Suspendida')
ON CONFLICT (codigo) DO NOTHING;

-- ----------------------------------------------------------------------------
-- cat_estado_estudio
-- ----------------------------------------------------------------------------
INSERT INTO cat_estado_estudio (codigo, descripcion) VALUES
    ('en_curso',   'En curso'),
    ('completado', 'Completado'),
    ('abandonado', 'Abandonado'),
    ('pausado',    'Pausado')
ON CONFLICT (codigo) DO NOTHING;

COMMIT;
