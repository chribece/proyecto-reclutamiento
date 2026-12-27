# ============================================================
# Imagen de producción — Sistema de Reclutamiento GF
# ============================================================
FROM python:3.11-slim

# Sin .pyc en el contenedor y logs sin buffer (visibles en docker logs)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# requirements.txt usa psycopg2-binary (wheel precompilado):
# NO se necesitan libpq-dev ni gcc. Si se migrara a psycopg2 (fuente),
# habría que añadirlos en ESTA MISMA capa y purgarlos después
# (apt-get purge -y gcc && apt-get autoremove -y).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Usuario no-root. /app se cede a appuser para que el árbol de trabajo
# (y py_compile/__pycache__) sea escribible por el usuario de ejecución.
RUN useradd --create-home --shell /bin/bash appuser \
    && chown appuser:appuser /app

# Directorio de subidas fuera del árbol del repo (== UPLOAD_FOLDER)
RUN mkdir -p /var/lib/reclutamiento/uploads \
    && chown -R appuser:appuser /var/lib/reclutamiento

# .dockerignore ya excluye .env, .git/, venv/, uploads/, dump-*.sql, etc.
COPY --chown=appuser:appuser . .

USER appuser

EXPOSE 8000

# python:3.11-slim no trae curl ni wget -> urllib de la stdlib.
# /api/health responde 200 (app.py:1423); comprueba que Gunicorn sirve la app,
# NO que PostgreSQL esté accesible.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health', timeout=3)" || exit 1

# --workers 2: el ThreadedConnectionPool de psycopg2 es por proceso, así que
# se crean 2 pools independientes. Con DB_POOL_MAX=10 (config.py) el peor caso
# es 2 x 10 = 20 conexiones: revisar max_connections en PostgreSQL.
# NO usar --preload: el pool se inicializaría en el master y se rompería.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "120", "app:app"]
