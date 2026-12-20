# Checklist de Despliegue — VPS (PostgreSQL puro)

Pasos obligatorios antes y después del primer despliegue en producción.
Ningún ítem se considera completo sin evidencia (comando + salida).

---

## 1. Credenciales — ROTACIÓN OBLIGATORIA

- [ ] Rotar la contraseña del usuario `admin@reclutamiento.com`.
      Motivo: `Admin123!` está en el historial de Git (commits anteriores a
      Fase 1) y en scripts eliminados.
- [ ] Rotar/eliminar los usuarios sembrados con `Reclutador123!`
      (`reclutador@empresa.com`, `reclutador2@empresa.com`).
- [ ] Rotar `Candidato123!` (`candidato@ejemplo.com`).
- [ ] Verificar que **ningún usuario con contraseña por defecto** sobreviva:
      `SELECT email FROM usuarios;` contra la BD de producción.
- [ ] Confirmar que el seed de Fase 2 **no crea usuarios** (solo catálogos).
- [ ] Crear el primer admin con un script CLI que lea la contraseña por stdin
      (nunca en el repositorio, nunca en un `.env` versionado).

## 2. Variables de entorno

- [ ] `SECRET_KEY` generada con `secrets.token_hex(32)` (no reutilizada de dev).
- [ ] `FLASK_ENV=production` (activa el fail-fast de `config.py`).
- [ ] `DATABASE_URL` apuntando a PostgreSQL real.
- [ ] `SESSION_COOKIE_SECURE=True` (requiere TLS).
- [ ] `FLASK_DEBUG=False`.
- [ ] `.env` con permisos `600` y propietario = usuario del servicio.
- [ ] Verificar que `config.py` **falla** sin `SECRET_KEY`:
      `FLASK_ENV=production python -c "import config"` → debe lanzar
      `SECRET_KEY is required in production`.

## 3. Archivos subidos (CVs)

- [ ] `UPLOAD_FOLDER` fuera del árbol de la aplicación
      (ej. `/var/lib/reclutamiento/uploads`).
- [ ] Permisos: `rwx` para el usuario de Gunicorn, `r-x` para nginx; **sin**
      acceso público directo.
- [ ] Descarga solo vía vista autenticada (`@login_required` +
      `send_from_directory`), nunca desde `static/`.
- [ ] Backup diario del directorio de uploads (separado del backup de BD).
- [ ] Verificar que `git ls-files uploads/` está vacío en el repo desplegado.

## 4. Base de datos

- [ ] `pg_dump` previo si la BD ya tiene datos.
- [ ] Aplicar `migrations/001_schema_postgres.sql` con `ON_ERROR_STOP=1`.
- [ ] Aplicar `migrations/002_seed_postgres.sql` **dos veces** → mismos
      `COUNT(*)` (idempotencia).
- [ ] Verificar `\dt` = 16 tablas y FKs en `information_schema`.
- [ ] `SELECT COUNT(*) FROM usuarios;` = 0 tras el seed.

## 5. Servicio

- [ ] Gunicorn con `--workers` acorde a CPU y `max_connections` de PG.
- [ ] `systemd` con `Restart=always` y `EnvironmentFile=/ruta/.env`.
- [ ] nginx como reverse proxy + TLS (Let's Encrypt).
- [ ] `/api/health` responde 200.
- [ ] `/debug/auth` responde **404** (eliminado en Fase 1).

## 6. Post-despliegue

- [ ] Login con los 4 roles.
- [ ] Alta de candidato + subida de CV + descarga autenticada.
- [ ] Generación de los 2 PDF de reportes.
- [ ] Revisar logs: 0 `UndefinedColumn` / `UndefinedTable`.
- [ ] Confirmar que no existe `instance/*.db` (no debe haber fallback SQLite).
