# Instalación desde cero

Procedimiento **ejecutado completo sobre una base vacía** el 25/11/2026 y de nuevo el 26/11/2026 (con `07_multimodal.sql`, `08_chatbot.sql` y `09_notas_soap.sql`, y un entorno de Python nuevo con `requirements.txt`), con la salida y los errores que se
encontraron. Al final de la instalación se ejecutaron las 152 pruebas automatizadas, la demostración de
[DEMO.md](DEMO.md) y la de auditoría contra esa base nueva; todo pasó.

| Componente | Versión con la que se probó |
|---|---|
| PostgreSQL (servidor y `psql`) | 18.7 |
| MongoDB / `mongosh` | 8.3.9 / 2.14.0 |
| Python | 3.14.10 |
| Sistema | Arch Linux |

**Cómo se hizo la prueba.** Para no tocar la base de trabajo se levantó un clúster de PostgreSQL desechable
(`initdb` + `pg_ctl` en el puerto 5499, solo TCP) y una base de MongoDB aparte (`medassist_instalacion`). Los
comandos son los del README; el único cambio fue `PGPORT=5499` / `DB_PORT=5499` y `MONGO_DB=medassist_instalacion`.

---

## 1. Requisitos

- PostgreSQL 14 o superior (`db/triggers.sql` usa `CREATE OR REPLACE TRIGGER`; `fn_nuevo_object_id` usa
  `gen_random_uuid()`, incluida desde PostgreSQL 13).
- `psql` 17.6, 16.10, 15.14, 14.19 o posterior: `db/06_datos_prueba.sql` es un volcado de `pg_dump` con
  `\restrict` / `\unrestrict`.
- MongoDB 6 o superior (validación `$jsonSchema`, `$out` entre bases para las pruebas).
- Python 3.10 o superior.

## 2. Entorno de Python

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt          # Flask, psycopg 3, pymongo, fpdf2 (PDF) y pytest
```

## 3. PostgreSQL

Como superusuario (`postgres`):

```sql
CREATE ROLE medassist_app LOGIN PASSWORD 'cambie-esta-clave';
CREATE DATABASE medassist OWNER medassist_app;
```

```
CREATE ROLE
CREATE DATABASE
```

Scripts **en este orden** (desde la raíz del proyecto):

```bash
export PGPASSWORD='cambie-esta-clave'
for f in 01_schema 06_datos_prueba views funciones procedimientos triggers 07_multimodal 08_chatbot 09_notas_soap; do
  psql -h localhost -U medassist_app -d medassist -v ON_ERROR_STOP=1 -f "db/$f.sql" || break
done
```

| Script | Resultado | Contenido |
|---|---|---|
| `01_schema.sql` | código 0 | Borra lo anterior del esquema `public` y crea tablas, restricciones e índices (incluye `bitacora_acceso`) |
| `06_datos_prueba.sql` | código 0 | Datos sintéticos: 14 usuarios, 42 pacientes, 12 médicos, 93 consultas, 70 recomendaciones |
| `views.sql` | código 0 | Vistas `vw_*`, entre ellas `vw_concordancia` |
| `funciones.sql` | código 0 · 1 aviso | Funciones `fn_*`: motor de reglas, validación de reglas, indicadores, autorización |
| `procedimientos.sql` | código 0 · 2 avisos | 31 procedimientos `sp_*` |
| `triggers.sql` | código 0 | Auditoría, bitácoras inmutables e integridad del copiloto y del editor de reglas |
| `07_multimodal.sql` | código 0 | Hallazgos de imagen (CIE-10), variables de genómica e imagen y reglas RC-31 y RC-81 (se crean como borrador y se activan con `sp_activar_version_regla`); se puede volver a ejecutar sin duplicar |
| `08_chatbot.sql` | código 0 | Asistente por reglas: tablas del flujo y de conversaciones, función de palabras clave y el flujo; se puede volver a ejecutar (actualiza el flujo) |
| `09_notas_soap.sql` | código 0 | Transcripción y nota SOAP: tabla de versiones, palabras clave por sección, clasificador, procedimientos de guardar y firmar; se puede volver a ejecutar sin perder notas |

Los únicos mensajes fueron avisos esperados, no errores:

```
NOTICE:  function fn_evaluar_condicion(pg_catalog.int8,pg_catalog.int8) does not exist, skipping
NOTICE:  procedure sp_registrar_resultado_laboratorio(...) does not exist, skipping
NOTICE:  procedure sp_evaluar_reglas_encuentro(...) does not exist, skipping
```

Vienen de `DROP ... IF EXISTS`, que está ahí para poder recargar los scripts sobre una base que tenga la versión
anterior de esa función o procedimiento (cambió su firma). En una base nueva no hay nada que borrar.

## 4. MongoDB

```bash
python -m db.mongo_datos_prueba --reiniciar
```

```
MongoDB: localhost:27017 · base medassist
Colecciones borradas.
Colecciones con validación e índices: series_signos, metadatos_imagen, variantes_genomicas, explicaciones, evidencias
  Signos vitales  788 series nuevas con 1634 mediciones (90 consultas no canceladas)
  Imagen          12 estudios con metadatos nuevos
  Genómica        6 estudios genómicos nuevos
  Explicaciones   70 explicaciones nuevas

Verificación PostgreSQL <-> MongoDB
  colección            referencia en PostgreSQL                  refs  docs  rotas huérf.
  series_signos        serie_signos_ref.mongo_serie_id            788   788      0      0
  metadatos_imagen     estudio_imagen.mongo_metadatos_id           12    12      0      0
  variantes_genomicas  estudio_genomico.mongo_variantes_id          6     6      0      0
  explicaciones        recomendacion.mongo_explicacion_id          70    70      0      0
  evidencias           evidencia.mongo_doc_id                       0     0      0      0
  Todo en orden.
```

`evidencias` empieza vacía: la llena el motor de reglas cuando un signo vital participa en una recomendación.
Sin `--reiniciar`, el script solo agrega lo que falte y vuelve a verificar; sirve para revisar la integridad
entre las dos bases en cualquier momento.

## 5. Verificación

```bash
python -m pytest -q             # 152 passed: no modifica la base (ROLLBACK + copia temporal de MongoDB)
python -m db.demo_auditoria     # 5 intentos de modificar las bitácoras, los 5 rechazados
python main.py                  # http://127.0.0.1:5000 · helen.rostova / MedAssist2026!
```

Prueba de humo por HTTP contra la base nueva: `GET /login` 200, `POST /login` 302, `/`, `/consultas/85`,
`/pacientes/1`, `/reglas/`, `/lab/` 200; `/pacientes/13` (paciente de otro médico) 403. La cookie de sesión salió
con `HttpOnly; SameSite=Lax` y las respuestas con `X-Content-Type-Options: nosniff` y `X-Frame-Options: DENY`.

## 6. Variables de entorno

| Variable | Por defecto | Uso |
|---|---|---|
| `DB_HOST` / `DB_PORT` | `localhost` / `5432` | Servidor de PostgreSQL |
| `DB_NAME` / `DB_USER` | `medassist` / `medassist_app` | Base y usuario |
| `DB_PASSWORD` | *(vacía)* | Contraseña (o `~/.pgpass`) |
| `MONGO_URI` / `MONGO_DB` | `mongodb://localhost:27017` / `medassist` | MongoDB |
| `FLASK_ENV` | `development` | `production`: exige `SECRET_KEY` segura; cookies `Secure` y `SameSite=Strict`; HSTS |
| `SECRET_KEY` | solo en desarrollo | Obligatoria en producción (32+ caracteres aleatorios) |
| `PROXY_FIX` | *(vacía)* | `1` detrás de nginx, para que la auditoría registre la IP real del cliente |
| `MONGO_DB_ORIGEN` | `medassist` | Solo pruebas: base de MongoDB que se copia para cada prueba |

Las credenciales van solo en variables de entorno; el repositorio no guarda ninguna.

---

## Errores encontrados y cómo se resolvieron

### Durante la instalación de prueba

| Síntoma | Causa | Solución |
|---|---|---|
| `NOTICE: procedure sp_registrar_resultado_laboratorio(...) does not exist, skipping` | `DROP PROCEDURE IF EXISTS` en una base nueva | Ninguna: es un aviso esperado |
| `Unix-domain socket path ... is too long (maximum 107 bytes)` al iniciar el clúster de prueba | Directorio de datos con una ruta muy larga | Iniciar solo por TCP: `-c unix_socket_directories=''` (afecta solo al clúster desechable) |

### Reproducidos a propósito, para documentarlos

| Síntoma | Causa | Solución |
|---|---|---|
| `psql:db/funciones.sql:442: ERROR: relation "vw_concordancia" does not exist` | `funciones.sql` cargado antes que `views.sql`: `fn_indicadores_concordancia` es `LANGUAGE sql` y PostgreSQL valida su cuerpo al crearla | Respetar el orden: `views` → `funciones` → `procedimientos` → `triggers` |
| La verificación de `mongo_datos_prueba` reporta cientos de referencias **rotas** (en la prueba, 879) | Se usó `--reiniciar` sin recargar PostgreSQL: se borraron documentos que PostgreSQL sigue referenciando | Recargar los scripts SQL (paso 3) y después `--reiniciar`; o, si PostgreSQL no se recargó, usar el script **sin** `--reiniciar` |

### Durante el desarrollo

| Síntoma | Causa | Solución |
|---|---|---|
| `ModuleNotFoundError: No module named 'pymongo'` | pymongo estaba instalado en el Python del sistema pero no en `.venv` | `pymongo` se agregó a `requirements.txt`; instalar con `pip install -r requirements.txt` dentro del entorno |
| `procedure sp_registrar_signo_vital(smallint, ..., double precision, unknown, ...) does not exist` | PostgreSQL no convierte implícitamente `double precision` a `numeric` al elegir un procedimiento | Conversiones explícitas en la llamada: `%s::numeric, %s::timestamp` |
| `ERROR: cannot use subquery in CALL argument` al probar procedimientos en `psql` y al escribir `07_multimodal.sql` | `CALL` no admite subconsultas como argumento | En `psql`, obtener antes el id con `SELECT ... \gset` y pasar `:variable`; en PL/pgSQL, leerlo en una variable |
| `permission denied to create database` | `medassist_app` no tiene `CREATEDB` (correcto en producción) | La base la crea `postgres` (paso 3); las pruebas no crean bases: usan una transacción que se revierte |
| `duplicate key value violates unique constraint "ux_encuentro_abierto_paciente"` | Un paciente solo puede tener una consulta abierta | Cerrar o cancelar la consulta abierta antes de abrir otra |
| `relation "tmp_signos" already exists, skipping` (avisos repetidos al evaluar reglas) | `CREATE TEMP TABLE IF NOT EXISTS` en cada llamada del motor | El procedimiento revisa `to_regclass('pg_temp.tmp_signos')` antes de crearla |

---

## Actualizar una base instalada antes de estos cambios

`01_schema.sql` borra todo, así que la forma segura es **reinstalar** (pasos 3 y 4) y perder solo los datos de
prueba. Para conservar la base actual, aplique lo nuevo sin recargar el esquema:

```bash
# Tabla nueva de la bitácora de consultas (solo si no existe)
psql -h localhost -U medassist_app -d medassist -c "$(sed -n '/^CREATE TABLE bitacora_acceso/,$p' db/01_schema.sql)"
# Scripts que se pueden volver a ejecutar sin borrar datos
for f in views funciones procedimientos triggers 07_multimodal 08_chatbot 09_notas_soap; do
  psql -h localhost -U medassist_app -d medassist -v ON_ERROR_STOP=1 -f "db/$f.sql" || break
done
python -m db.mongo_datos_prueba            # sin --reiniciar: completa MongoDB y verifica
```

## Producción (GCP)

El despliegue en Google Cloud (VM de Compute Engine, Cloud SQL y MongoDB Atlas), con los pasos y los problemas
encontrados, está en el README, sección **Despliegue en Google Cloud**. Ajustes adicionales que la app soporta:

- `FLASK_ENV=production` y una `SECRET_KEY` generada con
  `python -c "import secrets; print(secrets.token_hex(32))"`. Sin ella, la app se niega a arrancar.
- Servir por HTTPS detrás de nginx con `PROXY_FIX=1`, para que la cookie `Secure` funcione y la auditoría registre la IP
  del cliente.
- Servidor WSGI en lugar de `python main.py`, por ejemplo `pip install gunicorn` y
  `gunicorn -w 3 -b 127.0.0.1:8000 main:app`.
- MongoDB con autenticación activada (`security.authorization: enabled`) y `MONGO_URI` con usuario y contraseña.
- En Cloud SQL el esquema `public` no pertenece al usuario de la app; por eso `01_schema.sql` borra objetos uno
  por uno en lugar de `DROP SCHEMA`.
