# MedAssist · Copiloto clínico

Aplicación web en Flask + PostgreSQL + MongoDB para el registro de pacientes, médicos y consultas,
con el seguimiento de las recomendaciones del copiloto clínico (Equipo 06).

- **Instalación desde cero**, probada sobre una base vacía, con los errores encontrados: [docs/INSTALACION.md](docs/INSTALACION.md)
- **Despliegue en Google Cloud** (VM, Cloud SQL y Atlas): sección [Despliegue en Google Cloud](#despliegue-en-google-cloud)
- **Demostración** de toda la aplicación (los 7 pasos del copiloto, multimodal, nota SOAP, tablero, reportes, seguridad y despliegue) con la consulta SQL que verifica cada paso: [docs/DEMO.md](docs/DEMO.md)
  (`db/preparar_demo.sh` deja la base limpia antes de presentar)

## Requisitos

- Python 3.10 o superior
- PostgreSQL 14 o superior (`db/triggers.sql` usa `CREATE OR REPLACE TRIGGER`)
- MongoDB 6 o superior (signos vitales, metadatos de imagen, variantes genómicas y explicaciones del copiloto)
- `psql` reciente (17.6, 16.10, 15.14 o 14.19 en adelante): `db/06_datos_prueba.sql` es un volcado de
  `pg_dump` que usa los comandos `\restrict` / `\unrestrict`

## Instalación

```bash
git clone https://github.com/ricardovillarrealvillatoro/BDA.git && cd BDA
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
| `DB_PORT` | `5432` | Puerto de PostgreSQL |
| `DB_NAME` | `medassist` | Base de datos |
| `DB_USER` | `medassist_app` | Usuario |
| `DB_PASSWORD` | *(vacía)* | Contraseña del usuario |
| `FLASK_ENV` | `development` | `production` exige `SECRET_KEY` segura y activa cookies `Secure` + `SameSite=Strict` y HSTS (`app/seguridad.py`) |
| `SECRET_KEY` | `dev-cambiar-esta-clave` (solo en desarrollo) | Firma de la sesión. En producción es obligatoria: 32+ caracteres aleatorios (`python -c "import secrets; print(secrets.token_hex(32))"`) o la app no arranca |
| `PROXY_FIX` | *(vacía)* | `1` detrás de nginx: toma la IP real y el esquema https de `X-Forwarded-*` (la auditoría registra la IP del cliente) |
| `MONGO_URI` | `mongodb://localhost:27017` | Servidor de MongoDB |
| `MONGO_DB` | `medassist` | Base de MongoDB |
| `MONGO_TIMEOUT_MS` | `2000` | Espera máxima para conectar a MongoDB (en Atlas conviene `5000`) |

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

## Despliegue en Google Cloud

Así está publicada la aplicación (probado el 29/11/2026), en `https://IP-CON-GUIONES.sslip.io`:

```
Navegador ──HTTPS:443──▶ VM de Compute Engine
                           nginx (certificado Let's Encrypt) ──▶ Flask 127.0.0.1:8000 (servicio systemd)
                                                                  ├──IP privada (PSA)──▶ Cloud SQL for PostgreSQL 17
                                                                  └──TLS, lista de IP──▶ MongoDB Atlas M0 (sobre Google Cloud)
```

Orden recomendado: cree primero la VM (paso 3) y la red; después Cloud SQL y Atlas, y vuelva a la VM para el resto.
Los comandos de `psql` del paso 1 se ejecutan desde la VM, porque Cloud SQL solo tiene IP privada.

### 1. Cloud SQL for PostgreSQL

1. Consola → **SQL → Crear instancia → PostgreSQL**. Edición Enterprise (ajuste *Sandbox*), versión 17, una sola zona,
   **la misma región que la VM**. Guarde la contraseña de `postgres`.
2. **Conexiones**: marque **IP privada**, red `default`, método **PSA** (acceso privado a servicios) y
   **Configurar conexión**. Desmarque la IP pública; *Redes autorizadas*, *Autorización de servicios de Google Cloud*
   y *API de datos* se quedan vacías o desactivadas.
3. Desde la VM, cree el usuario de la app (sin privilegios de administrador) y la base:

   ```bash
   psql -h IP_PRIVADA_CLOUD_SQL -U postgres -d postgres
   ```
   ```sql
   CREATE ROLE medassist_app LOGIN PASSWORD 'una-clave-larga';
   GRANT medassist_app TO postgres;               -- para poder asignarle la base
   CREATE DATABASE medassist OWNER medassist_app;
   ALTER DATABASE medassist SET timezone = 'America/Monterrey';
   ```

   La zona horaria debe coincidir con la del navegador: las reglas evalúan ventanas de tiempo (p. ej. «últimas 2 h»)
   y la fecha que captura el médico llega en hora local.

### 2. MongoDB Atlas sobre Google Cloud

1. En la consola de Google Cloud, **Red de VPC → Direcciones IP**: promueva la IP externa de la VM a **estática**.
2. En cloud.mongodb.com: clúster **M0**, proveedor **Google Cloud**, región cercana a la VM.
3. **Database Access**: usuario `medassist_app` con rol **Atlas admin** (la app crea colecciones con validación
   `$jsonSchema` mediante `collMod`). Contraseña solo con letras y números.
4. **Network Access**: solo la IP estática de la VM (`/32`); nunca `0.0.0.0/0`.
5. **Connect → Drivers** da la URI `mongodb+srv://medassist_app:CLAVE@CLUSTER.mongodb.net/?retryWrites=true&w=majority`.

### 3. Máquina virtual (Compute Engine)

VM de **Compute Engine** con Linux de la familia Red Hat (Rocky / Alma / RHEL 9; en la prueba, con SELinux en modo
*Enforcing*), en la misma región que Cloud SQL; con 2 GB de RAM es suficiente. En **Editar → Firewall**, marque
**Permitir tráfico HTTP** y **Permitir tráfico HTTPS**. Después, por SSH:

```bash
sudo timedatectl set-timezone America/Monterrey
# Git, Python 3.12 y un psql 17 reciente (repositorio oficial de PostgreSQL)
sudo dnf install -y git python3.12 python3.12-pip
sudo dnf install -y https://download.postgresql.org/pub/repos/yum/reporpms/EL-$(rpm -E %rhel)-x86_64/pgdg-redhat-repo-latest.noarch.rpm
sudo dnf -qy module disable postgresql
sudo dnf install -y postgresql17

cd ~ && git clone https://github.com/ricardovillarrealvillatoro/BDA.git && cd BDA   # si el repositorio es privado, use un token personal de GitHub
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### 4. Variables de entorno del servicio

systemd no acepta `export` ni espacios al final de la línea, y los valores van sin comillas:

```bash
sudo tee /etc/medassist.env > /dev/null <<'EOF'
DB_HOST=IP_PRIVADA_CLOUD_SQL
DB_PORT=5432
DB_NAME=medassist
DB_USER=medassist_app
DB_PASSWORD=una-clave-larga
MONGO_URI=mongodb+srv://medassist_app:CLAVE@CLUSTER.mongodb.net/?retryWrites=true&w=majority
MONGO_TIMEOUT_MS=5000
SECRET_KEY=PEGUE_AQUI_LA_SALIDA_DE: python3 -c "import secrets; print(secrets.token_hex(32))"
FLASK_ENV=production
PROXY_FIX=1
EOF
sudo chmod 600 /etc/medassist.env
```

Para usar `psql`, `pytest` y los scripts desde la terminal SSH, cree también `~/medassist.env` con los mismos
valores (formato con `export`, sección *Archivo de variables*), sin `FLASK_ENV` ni `SECRET_KEY`, y cárguelo con
`source ~/medassist.env` en cada sesión.

`FLASK_ENV=production` exige la `SECRET_KEY` (32+ caracteres) y activa la cookie `Secure`/`Strict` y HSTS, por lo que
la app solo funciona por HTTPS (paso 7). `PROXY_FIX=1` hace que la auditoría registre la IP real del cliente y no la de
nginx. Para probar antes del paso 7 por HTTP, quite esas dos líneas y vuelva a agregarlas al terminar.

### 5. Cargar las bases

Guarde fuera del repositorio este script (`~/preparar_demo.sh`), que lee las credenciales del servicio, carga los
scripts SQL en Cloud SQL, los datos de MongoDB en Atlas y reinicia la app. Úselo también antes de cada demostración:

```bash
cat > ~/preparar_demo.sh <<'SCRIPT'
#!/usr/bin/env bash
# Deja Cloud SQL y Atlas con los datos de prueba (BORRA todo). Uso: ~/preparar_demo.sh [--si]
set -euo pipefail
cd "$HOME/BDA"
# Credenciales del servicio, línea por línea (la URI de Atlas tiene '&'), sin espacios sobrantes
while IFS= read -r linea; do
  [[ -z "$linea" || "$linea" == \#* ]] && continue
  linea="${linea%$'\r'}"; k="${linea%%=*}"; v="${linea#*=}"; k="${k//[[:space:]]/}"
  v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"; export "$k=$v"
done < <(sudo cat /etc/medassist.env)
export PGPASSWORD="$DB_PASSWORD" PGOPTIONS="-c client_min_messages=warning"
if [ "${1:-}" != "--si" ]; then
  read -r -p "Esto BORRA los datos de '$DB_NAME' en $DB_HOST y de Atlas. ¿Continuar? [s/N] " r
  [[ "$r" == [sS] ]] || exit 1
fi
for f in 01_schema 06_datos_prueba views funciones procedimientos triggers 07_multimodal 08_chatbot 09_notas_soap; do
  sed -e '/^\\restrict /d' -e '/^\\unrestrict /d' "db/$f.sql" \
    | psql -h "$DB_HOST" -p "${DB_PORT:-5432}" -U "$DB_USER" -d "$DB_NAME" -X -q -v ON_ERROR_STOP=1 >/dev/null
  echo "  ✓ $f.sql"
done
.venv/bin/python -m db.mongo_datos_prueba --reiniciar
sudo systemctl restart medassist 2>/dev/null || true
SCRIPT
chmod +x ~/preparar_demo.sh
~/preparar_demo.sh --si          # debe terminar en «Todo en orden.»
```

El `sed` quita `\restrict` / `\unrestrict` del volcado para que funcione con cualquier versión de `psql`.

### 6. Servicio systemd

```bash
sudo tee /etc/systemd/system/medassist.service > /dev/null <<EOF
[Unit]
Description=MedAssist (Flask)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$HOME/BDA
EnvironmentFile=/etc/medassist.env
ExecStart=$HOME/BDA/.venv/bin/flask --app main run --host 127.0.0.1 --port 8000
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
sudo chcon -R -t bin_t ~/BDA/.venv/bin      # solo con SELinux: permite a systemd ejecutar el entorno en /home
sudo systemctl daemon-reload
sudo systemctl enable --now medassist
systemctl is-active medassist               # active
curl -I http://127.0.0.1:8000/login         # HTTP/1.1 200 OK (si falla, espere unos segundos)
```

`flask run` no activa el modo de depuración. Flask solo escucha dentro de la VM; desde fuera se entra por nginx.

### 7. HTTPS con nginx y Let's Encrypt

Sin dominio propio se usa **sslip.io**, que resuelve `34-51-57-236.sslip.io` a la IP `34.51.57.236`
(requiere la IP estática del paso 2):

```bash
sudo dnf install -y epel-release            # en RHEL: dnf install https://dl.fedoraproject.org/pub/epel/epel-release-latest-$(rpm -E %rhel).noarch.rpm
sudo dnf install -y nginx certbot python3-certbot-nginx
sudo setsebool -P httpd_can_network_connect 1    # SELinux: nginx puede conectarse a Flask

IP=$(curl -s -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip)
DOMINIO="${IP//./-}.sslip.io"; echo "Dominio: $DOMINIO"
sudo tee /etc/nginx/conf.d/medassist.conf > /dev/null <<EOF
server {
    listen 80;
    server_name $DOMINIO;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header X-Forwarded-Host \$host;
    }
}
EOF
sudo nginx -t && sudo systemctl enable --now nginx
curl -I http://$DOMINIO/login               # 200 OK a través de nginx

sudo certbot --nginx -d "$DOMINIO" --agree-tos --register-unsafely-without-email --redirect
sudo systemctl enable --now certbot-renew.timer  # renovación automática del certificado
curl -I https://$DOMINIO/login              # 200 con Strict-Transport-Security y cookie Secure
curl -I http://$DOMINIO/login               # 301 hacia https
```

certbot agrega el puerto 443 a la configuración de nginx y redirige HTTP a HTTPS. La aplicación queda en
`https://$DOMINIO`, y nginx y medassist arrancan solos con la VM.

### 8. Verificación y operación

```bash
python -m pytest -q                          # con las variables de ~/medassist.env: 152 passed contra Cloud SQL y Atlas
sudo journalctl -u medassist -f              # bitácora del servicio
```

Para actualizar el código: `git pull origin main`, `pip install -r requirements.txt`,
`sudo chcon -R -t bin_t ~/BDA/.venv/bin` y `sudo systemctl restart medassist` (y `~/preparar_demo.sh --si` si
cambiaron los scripts SQL). Bitácora de nginx: `sudo journalctl -u nginx` y `/var/log/nginx/error.log`. Para ahorrar, Cloud SQL y la VM se detienen desde la consola (**Detener**) y se vuelven a
iniciar antes de presentar; los datos y la IP estática se conservan. Atlas M0 no tiene costo.

| Síntoma | Causa | Solución |
|---|---|---|
| `status=203/EXEC` al iniciar el servicio | SELinux impide a systemd ejecutar programas en `/home` | `sudo chcon -R -t bin_t ~/BDA/.venv/bin` |
| `could not translate host name "10.x.x.x   "` | Espacios al final de una línea de `/etc/medassist.env` | `sudo sed -i 's/[[:space:]]*$//' /etc/medassist.env` |
| `fe_sendauth: no password supplied` | La terminal no tiene las variables cargadas | `source ~/medassist.env` (o usar `~/preparar_demo.sh`) |
| `host:27017: Name or service not known` | `MONGO_URI` de ejemplo sin reemplazar | Poner la URI real de Atlas |
| Las pruebas fallan con `AutoReconnect ... connection closed` | Atlas M0 no admite `$out` entre bases | Ya resuelto: `tests/conftest.py` copia con `find` / `insert_many` |
| Se capturan los signos pero no se genera la recomendación | La base está en UTC y el navegador en hora de México: los signos quedan fuera de la ventana de la regla | `ALTER DATABASE medassist SET timezone = 'America/Monterrey'` y la misma zona en la VM |
| `invalid command \restrict` | `psql` anterior a 17.6 | El script del paso 5 quita esas líneas |
| La página no carga desde fuera pero `curl` local sí | Falta la regla de firewall | VM → Editar → **Permitir tráfico HTTP / HTTPS** |
| `curl: (7) Failed to connect to 127.0.0.1 port 8000` justo después de reiniciar | Flask tarda unos segundos en abrir el puerto | `sleep 3` y repetir; si sigue, `journalctl -u medassist` |
| `502 Bad Gateway` | SELinux no deja a nginx conectarse a Flask, o Flask no corre | `sudo setsebool -P httpd_can_network_connect 1`; `systemctl status medassist` |
| certbot: `Timeout during connect` | El puerto 80 no es accesible desde Internet | Marcar **Permitir tráfico HTTP** (y `firewall-cmd --add-service={http,https}` si usa firewalld) |
| El login no conserva la sesión | Con `FLASK_ENV=production` la cookie es `Secure` y no viaja por HTTP | Entrar por `https://` |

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
