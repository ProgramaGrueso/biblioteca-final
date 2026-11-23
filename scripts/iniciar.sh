#!/bin/bash
# Arranca SQL Server (Docker) si está detenido, espera a que responda y levanta la aplicación.
cd "$(dirname "$0")/.." || exit 1
PUERTO=${1:-8095}
docker start bibliotecafinal-sql >/dev/null 2>&1
for i in $(seq 1 30); do
  PYTHONPATH=. .venv/bin/python -c "from app.db import conectar; conectar().close()" 2>/dev/null && break
  sleep 2
done
echo "Aplicación en http://127.0.0.1:$PUERTO  (usuario admin, clave demo1234)"
PYTHONPATH=. exec .venv/bin/python -m app.web --port "$PUERTO"
