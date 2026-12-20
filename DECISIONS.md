# Registro de Decisiones Técnicas — Sistema de Reclutamiento GF

Decisiones confirmadas durante la migración a PostgreSQL puro.
Formato: ID · fecha · decisión · justificación · estado.

---

## D-001 · Scripts legacy de prueba en raíz eliminados
**Fecha:** Fase 1
**Decisión:** Los 8 archivos `test_*.py` de la raíz (`test_db`, `test_health`,
`test_health_debug`, `test_login`, `test_registro`, `test_seguridad_registro`)
y `start_test.bat` se eliminan. No se restauran.
**Justificación:** No son una suite automatizada (no hay `pytest`, no hay
`tests/`, no hay fixtures ni aserciones); son scripts manuales que golpean una
app corriendo y referencian el esquema MySQL/SQLite viejo.
**Estado:** Aplicado en Fase 1. Sin reemplazo hasta que exista suite real.

---

## D-002 · Exposición histórica de 9 CVs en Git — aceptada
**Fecha:** Fase 1
**Decisión:** Se acepta la exposición histórica de 9 CVs (`uploads/curriculum/*.pdf`,
nombres con cédula) en el historial de Git. **No se reescribe el historial**
(`filter-branch`/BFG descartados). Los archivos se desindexan
(`git rm --cached`) y `uploads/` pasa a `.gitignore`.
**Justificación:** La reescritura de historial es destructiva, exige coordinar a
todos los clones y no aporta garantía real (los objetos siguen en reflogs y en
réplicas). El riesgo se gestiona en el despliegue.
**Mitigación asociada:** rotar el acceso al directorio `uploads/` en el VPS y
restringir la descarga a usuarios autenticados (ver `DEPLOY_CHECKLIST.md`).
**Estado:** Aplicado en Fase 1 (desindexado). Acción de deploy pendiente.

---

## D-003 · Roles del sistema (IDs fijos)
**Decisión:** `1=admin`, `2=reclutador`, `3=gerente`, `4=candidato`.
**Justificación:** Coincide con `config.ROLES` y con el seed histórico; elimina la
contradicción de `emergency_auth_fix.py` (que sembraba 2=gerente, 3=reclutador).
**Estado:** A aplicar en `002_seed_postgres.sql` (Fase 2).

---

## D-004 · Esquema: `estudios` y `telefonos` se conservan
**Decisión:** `estudios` (`nivel_estudio`, `titulo_obtenido`, `institucion`) y
`telefonos` (con FK `cedula → candidatos` `ON DELETE CASCADE`) forman parte del
esquema final.
**Estado:** A aplicar en `001_schema_postgres.sql` (Fase 2).

---

## D-005 · Archivos: `documentos` es la fuente de verdad
**Decisión:** Se elimina cualquier `curriculum_path` desnormalizada en
`candidatos`. El CV se registra en `documentos` vinculado por `cedula` y/o
`id_aplicacion`. Almacenamiento físico en `UPLOAD_FOLDER` (fuera del repo),
nombre `uuid4().hex` + extensión, descarga con `@login_required` +
`send_from_directory`.
**Estado:** A aplicar en Fase 4.

---

## D-006 · Stack y versiones objetivo
**Decisión:** PostgreSQL 15/16, Python 3.11+. Flask + psycopg2 (sin ORM).
**Estado:** Vigente.

---

## D-007 · Sin migración de datos desde el dump
**Decisión:** No se migran los datos de `dump-reclutamiento-202603211324.sql`.
Base limpia + seed idempotente. El dump es solo referencia de estructura
histórica.
**Nota:** el dump está doblemente codificado (`GestiÃ³n`), lo que refuerza la
decisión.
**Estado:** Vigente.
