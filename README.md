# MedAssist · Copiloto clínico

Aplicación web en Flask + PostgreSQL + MongoDB para el registro de pacientes, médicos y consultas,
con el seguimiento de las recomendaciones del copiloto clínico (Equipo 06).

- **Instalación desde cero**, probada sobre una base vacía, con los errores encontrados: [docs/INSTALACION.md](docs/INSTALACION.md)
- **Demostración** de los 7 pasos con la consulta SQL que verifica cada uno: [docs/DEMO.md](docs/DEMO.md)
  (`db/preparar_demo.sh` deja la base limpia antes de presentar)

## Requisitos

- Python 3.10 o superior
- PostgreSQL 14 o superior (`db/triggers.sql` usa `CREATE OR REPLACE TRIGGER`)
- MongoDB 6 o superior (signos vitales, metadatos de imagen, variantes genómicas y explicaciones del copiloto)
- `psql` reciente (17.6, 16.10, 15.14 o 14.19 en adelante): `db/06_datos_prueba.sql` es un volcado de
  `pg_dump` que usa los comandos `\restrict` / `\unrestrict`

## Instalación

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Base de datos

1. Crear el usuario y la base (como superusuario `postgres`):

   ```sql
   CREATE ROLE medassist_app LOGIN PASSWORD 'cambie-esta-clave';
   CREATE DATABASE medassist OWNER medassist_app;
   ```

2. Cargar los scripts **en este orden** (`01_schema.sql` borra todo lo anterior, así que sirve para reiniciar la base):

   ```bash
   for f in 01_schema 06_datos_prueba views funciones procedimientos triggers 07_multimodal 08_chatbot 09_notas_soap; do
     psql -h localhost -U medassist_app -d medassist -v ON_ERROR_STOP=1 -f "db/$f.sql" || break
   done
   ```

   | Archivo | Contenido |
   |---|---|
   | `01_schema.sql` | Tablas, restricciones e índices |
   | `06_datos_prueba.sql` | Datos sintéticos: 14 usuarios, 42 pacientes, 12 médicos, 93 consultas |
   | `views.sql` | 9 vistas (`vw_*`), documentadas en [`docs/vistas.md`](docs/vistas.md) |
   | `funciones.sql` | Funciones (`fn_*`) y motor de reglas: `fn_evaluar_condicion` y `fn_evaluar_grupo` (AND, OR, AL_MENOS) |
   | `procedimientos.sql` | 17 procedimientos almacenados (`sp_*`), entre ellos el motor `sp_evaluar_reglas_encuentro`; documentados en [`docs/procedimientos.md`](docs/procedimientos.md) |
   | `triggers.sql` | Auditoría automática de 16 tablas, bitácora inmutable e integridad del copiloto (sin recomendaciones pendientes duplicadas, evidencia de solo lectura) |
   | `07_multimodal.sql` | Hallazgos de imagen (CIE-10 R90–R93), variables clínicas de genómica e imagen y las reglas de ejemplo RC-31 (medicamento + genómica + laboratorio) y RC-81 (imagen + signo vital) |
   | `08_chatbot.sql` | Asistente por reglas: flujo (`chatbot_nodo`, `chatbot_opcion`), reconocimiento de palabras clave (`fn_chatbot_siguiente`) y registro de conversaciones (`chatbot_mensaje`) |
   | `09_notas_soap.sql` | Transcripción y nota SOAP: versiones (`nota_soap`), palabras clave por sección (`soap_palabra_clave`), clasificador `fn_soap_clasificar`, `sp_guardar_nota_soap`, `sp_firmar_nota_soap` y la nota firmada inmutable |
   | `consultas.sql` | 12 consultas JOIN y complementarias, cada una con su pregunta, resultado y aplicación (las ejecuta la página *Consultas SQL*), documentadas en [`docs/consultas.md`](docs/consultas.md) |

3. Cargar los datos de MongoDB y sus referencias en PostgreSQL (desde la raíz del proyecto, con el entorno virtual activo):

   ```bash
   python -m db.mongo_datos_prueba --reiniciar   # --reiniciar borra antes las colecciones; úselo tras recargar PostgreSQL
   ```

   Crea las colecciones con validación `$jsonSchema` e índices, genera los datos sintéticos, escribe en PostgreSQL los
   `mongo_*_id` de cada documento y al final verifica que cada referencia tenga su documento y al revés. Sin
   `--reiniciar` solo agrega lo que falte, así que se puede volver a ejecutar para revisar la integridad.

   | Colección | Referencia en PostgreSQL | Contenido |
   |---|---|---|
   | `series_signos` | `serie_signos_ref.mongo_serie_id` | Mediciones de un signo vital en una consulta |
   | `metadatos_imagen` | `estudio_imagen.mongo_metadatos_id` | Metadatos tipo DICOM del estudio |
   | `variantes_genomicas` | `estudio_genomico.mongo_variantes_id` | Variantes y diplotipos (estructura flexible) |
   | `explicaciones` | `recomendacion.mongo_explicacion_id` | Razonamiento paso a paso de cada recomendación |
   | `evidencias` | `evidencia.mongo_doc_id` | Datos crudos usados por una condición |

## Configuración

La conexión se toma de variables de entorno (`app/db.py`); los valores por defecto sirven para una instalación local:

| Variable | Por defecto | Uso |
|---|---|---|
| `DB_HOST` | `localhost` | Servidor de PostgreSQL |
| `DB_NAME` | `medassist` | Base de datos |
| `DB_USER` | `medassist_app` | Usuario |
| `DB_PASSWORD` | *(vacía)* | Contraseña del usuario |
| `FLASK_ENV` | `development` | `production` exige `SECRET_KEY` segura y activa cookies `Secure` + `SameSite=Strict` y HSTS (`app/seguridad.py`) |
| `SECRET_KEY` | `dev-cambiar-esta-clave` (solo en desarrollo) | Firma de la sesión. En producción es obligatoria: 32+ caracteres aleatorios (`python -c "import secrets; print(secrets.token_hex(32))"`) o la app no arranca |
| `PROXY_FIX` | *(vacía)* | `1` detrás de nginx: toma la IP real y el esquema https de `X-Forwarded-*` (la auditoría registra la IP del cliente) |
| `MONGO_URI` | `mongodb://localhost:27017` | Servidor de MongoDB |
| `MONGO_DB` | `medassist` | Base de MongoDB |

```bash
export DB_PASSWORD='cambie-esta-clave'   # Windows (PowerShell): $env:DB_PASSWORD = '...'
```

### Archivo de variables (`medassist.env`)

Un `export` solo dura en la terminal donde se escribió; al cerrar la sesión (por ejemplo, la conexión SSH a la
VM de Google Cloud) las variables se pierden y la app o los scripts fallan con `fe_sendauth: no password supplied`.
Para no escribirlas cada vez, guárdelas en un archivo **fuera de la carpeta del proyecto**, para que nunca se suba
al repositorio:

```bash
cat > ~/medassist.env <<'EOF'
export DB_HOST=localhost DB_PORT=5432 DB_NAME=medassist DB_USER=medassist_app
export DB_PASSWORD='la-clave-real-de-medassist_app'
export MONGO_URI='mongodb://localhost:27017'
EOF
chmod 600 ~/medassist.env        # solo su usuario puede leerlo
```

Cambie `la-clave-real-de-medassist_app` por la contraseña del `CREATE ROLE` (sección *Base de datos*). En producción
agregue también `FLASK_ENV=production`, `SECRET_KEY` y, detrás de nginx, `PROXY_FIX=1`.

En cada sesión nueva, antes de correr la app o los scripts:

```bash
source ~/medassist.env           # con la ruta completa, aunque esté dentro de BDA/
echo $DB_USER                    # debe imprimir medassist_app
```

## Pruebas

Con la base instalada (pasos anteriores), desde la raíz del proyecto:

```bash
python -m pytest -q
```

Las pruebas corren contra la base local sin modificarla: cada una trabaja en una transacción de PostgreSQL que
se revierte al final y en una copia temporal de MongoDB (`medassist_prueba`) que se borra (ver `tests/conftest.py`).

## Ejecutar

```bash
python main.py
```

Abrir <http://127.0.0.1:5000>.

### Usuarios de prueba

Todos usan la contraseña `MedAssist2026!`.

| Usuario | Rol | Qué ve |
|---|---|---|
| `admin` | Administrador clínico y médico | Todo; da de alta y baja a médicos y pacientes |
| `helen.rostova` | Médico | Su espacio clínico, consultas, pacientes, médicos, laboratorio e informes |
| `auditor` | Auditor | Consultas (solo lectura), médicos, rendimiento, auditoría y consultas SQL |
| `copiloto` | Sistema | Solo el tablero general |

Los demás médicos (`clara.mercer`, `jorge.salinas`, …) también tienen rol de médico.

## Estructura

```
main.py              App Flask, registro de Blueprints, filtros y páginas de error
app/
  auth.py            Inicio de sesión, permisos por rol (PERMISOS) y token CSRF
  db.py              Conexión a PostgreSQL (psycopg 3)
  seguridad.py       SECRET_KEY, cookies y encabezados según FLASK_ENV
  acceso.py          Autorización por paciente y bitácora de consultas (bitacora_acceso)
  mongo.py           Conexión a MongoDB, esquema de las colecciones y verificación de referencias
  signos.py          Captura de signos vitales y lectura de sus series para las gráficas
  explicaciones.py   Explicación de cada recomendación (se guarda en MongoDB)
  chatbot.py         Asistente por reglas: sigue el flujo guardado en PostgreSQL (no es IA)
  notas.py           Transcripción y nota SOAP: clasifica frases por palabras clave y completa con datos de la consulta
  pdf.py             Informe de consulta y nota SOAP en PDF (fpdf2)
  motor.py           Ejecuta el motor de reglas (sp_evaluar_reglas_encuentro) y guarda evidencias en MongoDB
  panel.py           Panel principal: espacio del médico y tablero ejecutivo con gráficas Highcharts (vw_tablero_mensual)
  pacientes.py       CRUD de pacientes
  medicos.py         CRUD de médicos y especialidades
  consultas.py       CRUD de consultas: diagnósticos, órdenes, recetas y decisiones
  laboratorio.py     Captura de resultados de laboratorio
  reportes.py        Informes médicos imprimibles
  rendimiento.py     Concordancia del copiloto por regla, médico y especialidad
  auditoria.py       Bitácora de auditoría con filtros y exportación a CSV
  consultas_sql.py   Ejecuta en solo lectura las consultas de db/consultas.sql
templates/           Plantillas Jinja2 (una carpeta por módulo)
static/              CSS y JavaScript
db/                  Scripts SQL (ver la tabla de arriba)
```

## Dónde se usa cada objeto de la base

- **Procedimientos almacenados:** todas las altas y cambios de pacientes, médicos y consultas pasan por un `sp_*`
  que valida las reglas de negocio. Por ejemplo, no se puede cancelar una consulta con resultados o decisiones,
  ni dar de baja a un médico con consultas abiertas.
- **Vistas:**
  - `vw_pacientes_ultima_consulta`: lista de pacientes y búsqueda de informes.
  - `vw_historial_consultas_medico`: expediente del paciente y consultas.
  - `vw_pacientes_consultas_pendientes` y `vw_alertas_activas`: panel principal.
  - `vw_resultados_laboratorio`: laboratorio y órdenes de la consulta.
  - `vw_contexto_clinico`: contexto clínico de la consulta.
  - `vw_consultas_por_especialidad` y `vw_indicadores_atencion`: rendimiento.
  - `vw_auditoria_por_usuario`: auditoría.
- **Triggers:** cada alta, cambio o baja hecha desde la app queda en la tabla `auditoria` con el usuario
  y la IP de la sesión, sin el hash de la contraseña. Los registros de auditoría no se pueden modificar ni borrar.
- **Consultas JOIN:** la página *Consultas SQL* (administrador y auditor) lee `db/consultas.sql`, muestra el tipo
  de JOIN de cada consulta y la ejecuta en una transacción de solo lectura.
