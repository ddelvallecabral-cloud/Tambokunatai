#!/bin/sh
set -e

echo "Esperando a PostgreSQL..."
python manage.py esperar_db

python manage.py migrate --noinput
python manage.py collectstatic --noinput -v0

if [ "${SEED_DEMO:-0}" = "1" ]; then
  python manage.py seed
elif [ "${CARGAR_APERTURA:-0}" = "1" ]; then
  # Datos reales (Codespace "datos reales"): el tambo, el Administrador y la carga de apertura, una sola vez.
  python manage.py iniciar --si-no-existe --establecimiento "Tambo Lechero Kuñatai" --usuario admin \
    --nombre "Administrador" --clave-desde SEED_CLAVE_ADMIN
  python manage.py cargar_apertura
  python manage.py cargar_ordene
fi

exec "$@"
