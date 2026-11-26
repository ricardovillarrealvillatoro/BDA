#!/usr/bin/env bash
# =====================================================================
# MedAssist · Deja la base lista para la demostración (docs/DEMO.md)
#
# Reinstala PostgreSQL desde cero (BORRA todos los datos de la base, incluidas las bitácoras) y vuelve a
# cargar los datos de MongoDB, en el orden de docs/INSTALACION.md. Úselo antes de presentar y después de
# cada ensayo: la demostración deja recomendaciones, decisiones y registros de auditoría que no se borran.
#
#   db/preparar_demo.sh          # pide confirmación
#   db/preparar_demo.sh --si     # sin preguntar
#
# Usa las mismas variables que la app: DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD, MONGO_URI, MONGO_DB.
# =====================================================================
set -euo pipefail
cd "$(dirname "$0")/.."

DB_HOST="${DB_HOST:-localhost}"
DB_PORT="${DB_PORT:-5432}"
DB_NAME="${DB_NAME:-medassist}"
DB_USER="${DB_USER:-medassist_app}"
[ -n "${DB_PASSWORD:-}" ] && export PGPASSWORD="$DB_PASSWORD"
export PGOPTIONS="-c client_min_messages=warning"     # sin los avisos esperados de DROP ... IF EXISTS
PYTHON="${PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"

if [ "${1:-}" != "--si" ]; then
  read -r -p "Esto BORRA todos los datos de la base '$DB_NAME' en $DB_HOST:$DB_PORT y de MongoDB. ¿Continuar? [s/N] " respuesta
  [ "$respuesta" = "s" ] || [ "$respuesta" = "S" ] || { echo "Cancelado."; exit 1; }
fi

echo "PostgreSQL ($DB_NAME en $DB_HOST:$DB_PORT):"
for f in 01_schema 06_datos_prueba views funciones procedimientos triggers 07_multimodal 08_chatbot 09_notas_soap; do
  psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -X -q -v ON_ERROR_STOP=1 -f "db/$f.sql" >/dev/null
  echo "  ✓ $f.sql"
done

echo "MongoDB:"
"$PYTHON" -m db.mongo_datos_prueba --reiniciar | sed 's/^/  /'

echo
echo "Listo para la demostración. Siga docs/DEMO.md:"
echo "  python main.py   →   http://127.0.0.1:5000   ·   helen.rostova / MedAssist2026!"
