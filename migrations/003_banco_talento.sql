-- ============================================================================
-- 003 — Banco de Talento / postulación espontánea
-- ----------------------------------------------------------------------------
-- Añade a `postulaciones` la posibilidad de registrar a un candidato SIN una
-- vacante concreta (postulación espontánea), sin crear una tabla nueva.
--
-- Diseño (opción elegida: columna discriminadora + id_cargo NULL):
--   * `tipo_postulacion` ∈ {'vacante', 'espontanea'}; por defecto 'vacante',
--     así que todas las filas existentes quedan correctas sin backfill.
--   * `id_cargo` pasa a NULLABLE, pero el CHECK exige id_cargo NOT NULL
--     cuando tipo_postulacion = 'vacante'. Una espontánea no apunta a cargo.
--   * El UNIQUE(cedula, id_cargo) se sustituye por un índice único PARCIAL
--     (WHERE id_cargo IS NOT NULL): en PostgreSQL los NULL no colisionan
--     entre sí, así que el constraint original ya no serviría.
--   * Índice único parcial extra: una sola espontánea por candidato.
--
-- Idempotente: se puede reaplicar sin duplicar ni fallar.
-- Todo va en una transacción: si un statement falla, se revierte completo.
--
-- IMPACTO EN CÓDIGO (no incluido en esta migración):
--   * models.py / app.py: los INSERT de postulaciones deben enviar
--     tipo_postulacion y permitir id_cargo = None para espontáneas.
--   * Los SELECT con `JOIN cargos` deben pasar a `LEFT JOIN` para que las
--     espontáneas no desaparezcan de los listados y reportes.
--   * Cargo.get_all(estado='Activo') no cambia: la espontánea no usa cargos.
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- 1. Columna discriminadora
--    ADD COLUMN con DEFAULT no volátil no reescribe la tabla (PG 11+).
-- ----------------------------------------------------------------------------
ALTER TABLE postulaciones
    ADD COLUMN IF NOT EXISTS tipo_postulacion VARCHAR(20) NOT NULL DEFAULT 'vacante';

COMMENT ON COLUMN postulaciones.tipo_postulacion IS
    'vacante = postulación a un cargo concreto; espontanea = Banco de Talento';

-- ----------------------------------------------------------------------------
-- 2. id_cargo deja de ser obligatorio (solo se usa en tipo_postulacion='vacante')
--    DROP NOT NULL es idempotente por naturaleza.
-- ----------------------------------------------------------------------------
ALTER TABLE postulaciones
    ALTER COLUMN id_cargo DROP NOT NULL;

-- ----------------------------------------------------------------------------
-- 3. CHECK tipo <-> id_cargo
--    PostgreSQL no soporta ADD CONSTRAINT IF NOT EXISTS: se comprueba antes.
-- ----------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ck_postulaciones_tipo_cargo'
          AND conrelid = 'postulaciones'::regclass
    ) THEN
        ALTER TABLE postulaciones
            ADD CONSTRAINT ck_postulaciones_tipo_cargo CHECK (
                (tipo_postulacion = 'vacante'    AND id_cargo IS NOT NULL)
             OR (tipo_postulacion = 'espontanea' AND id_cargo IS NULL)
            );
    END IF;
END
$$;

-- ----------------------------------------------------------------------------
-- 4. Unicidad por (cedula, id_cargo): de constraint a índice único parcial
--    Se conserva el nombre para no romper referencias existentes.
-- ----------------------------------------------------------------------------
ALTER TABLE postulaciones
    DROP CONSTRAINT IF EXISTS uq_postulaciones_cedula_cargo;

CREATE UNIQUE INDEX IF NOT EXISTS uq_postulaciones_cedula_cargo
    ON postulaciones (cedula, id_cargo)
    WHERE id_cargo IS NOT NULL;

-- ----------------------------------------------------------------------------
-- 5. Una sola postulación espontánea por candidato
-- ----------------------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS uq_postulaciones_espontanea
    ON postulaciones (cedula)
    WHERE tipo_postulacion = 'espontanea';

-- ----------------------------------------------------------------------------
-- 6. Índice de apoyo para filtrar por tipo (Banco de Talento en RRHH)
-- ----------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_postulaciones_tipo
    ON postulaciones (tipo_postulacion);

COMMIT;

-- ============================================================================
-- Verificación (ejecutar aparte, después del COMMIT)
-- ----------------------------------------------------------------------------
-- -- Estructura
-- SELECT column_name, is_nullable, column_default
--   FROM information_schema.columns
--  WHERE table_name = 'postulaciones'
--    AND column_name IN ('id_cargo', 'tipo_postulacion');
--
-- -- Constraints e índices relevantes
-- SELECT conname, pg_get_constraintdef(oid)
--   FROM pg_constraint
--  WHERE conrelid = 'postulaciones'::regclass AND contype IN ('c', 'u');
--
-- SELECT indexname, indexdef
--   FROM pg_indexes
--  WHERE tablename = 'postulaciones' AND indexname LIKE 'uq_%';
--
-- -- Todas las filas existentes deben quedar como 'vacante'
-- SELECT tipo_postulacion, count(*) FROM postulaciones GROUP BY 1;
--
-- -- Prueba funcional (en una transacción de prueba, con ROLLBACK)
-- BEGIN;
--   INSERT INTO postulaciones (cedula, id_cargo, tipo_postulacion, estado)
--   VALUES ('0000000000', NULL, 'espontanea', 'recibido');
--   -- Repetir el INSERT debe fallar por uq_postulaciones_espontanea
-- ROLLBACK;
-- ============================================================================
--
-- Rollback (manual y destructivo si ya hay espontáneas; hacer pg_dump antes)
-- ----------------------------------------------------------------------------
-- BEGIN;
--   DELETE FROM postulaciones WHERE tipo_postulacion = 'espontanea';
--   DROP INDEX IF EXISTS uq_postulaciones_espontanea;
--   DROP INDEX IF EXISTS idx_postulaciones_tipo;
--   DROP INDEX IF EXISTS uq_postulaciones_cedula_cargo;
--   ALTER TABLE postulaciones ADD CONSTRAINT uq_postulaciones_cedula_cargo
--       UNIQUE (cedula, id_cargo);
--   ALTER TABLE postulaciones ALTER COLUMN id_cargo SET NOT NULL;
--   ALTER TABLE postulaciones DROP CONSTRAINT IF EXISTS ck_postulaciones_tipo_cargo;
--   ALTER TABLE postulaciones DROP COLUMN IF EXISTS tipo_postulacion;
-- COMMIT;
-- ============================================================================
