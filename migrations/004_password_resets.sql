-- ============================================================================
-- 004 — Recuperación de contraseña
-- ----------------------------------------------------------------------------
-- Permite al usuario restablecer su contraseña por correo sin depender de un
-- administrador. Se guarda el HASH del token (SHA-256), nunca el token en claro:
-- quien lea la tabla no puede usarlo.
--
-- Diseño:
--   * Un token por solicitud; al pedir uno nuevo se invalidan los anteriores
--     del mismo usuario (UPDATE usado_en = now()).
--   * `expira_en` acota la vigencia (por defecto 30 min, ver config.py).
--   * `usado_en` hace el token de un solo uso.
--   * `ip_solicitud` queda para auditoría y para el límite de frecuencia.
--   * ON DELETE CASCADE: al borrar el usuario desaparecen sus tokens.
--
-- Idempotente: se puede reaplicar sin duplicar ni fallar.
-- Todo va en una transacción: si un statement falla, se revierte completo.
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS password_resets (
    id_reset     SERIAL PRIMARY KEY,
    id_usuario   INTEGER NOT NULL REFERENCES usuarios(id_usuario) ON DELETE CASCADE,
    token_hash   CHAR(64) NOT NULL,
    ip_solicitud VARCHAR(45),
    expira_en    TIMESTAMPTZ NOT NULL,
    usado_en     TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE password_resets IS
    'Tokens de recuperación de contraseña (hash SHA-256, un solo uso, con caducidad)';

-- Un token no puede repetirse (colisión imposible en la práctica, pero se cubre).
CREATE UNIQUE INDEX IF NOT EXISTS uq_password_resets_token
    ON password_resets (token_hash);

-- Búsqueda del último token por usuario (vigencia y límite de frecuencia).
CREATE INDEX IF NOT EXISTS idx_password_resets_usuario
    ON password_resets (id_usuario, created_at DESC);

-- Limpieza de tokens caducados.
CREATE INDEX IF NOT EXISTS idx_password_resets_expira
    ON password_resets (expira_en);

COMMIT;
