#!/usr/bin/env python3
"""Aplica la extensión (renovaciones, reservas, multas, salas y equipos) a la base actual.

Uso:  PYTHONPATH=. .venv/bin/python scripts/migrar_extension.py
Es idempotente: se puede ejecutar varias veces. `construir_bd.py` también la llama
al crear una base nueva, así que hay una sola fuente de verdad.
"""
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app.db import conectar, consultar  # noqa: E402

EXTENSION_SQL = RAIZ / "db" / "extension.sql"

PERMISOS_NUEVOS = [
    ("reserva.ver", "Ver reservas de libros, salas y equipos"),
    ("reserva.registrar", "Crear y cancelar reservas"),
    ("multa.gestionar", "Ver y cobrar multas por atraso"),
]
# Consulta solo mira; Administrador y Bibliotecario reciben los tres.
PERMISOS_CONSULTA = {"reserva.ver"}

# Por sede: 3 salas, 5 tablets y 6 computadoras.
RECURSOS_POR_SEDE = ([("sala", f"Sala grupal {i}") for i in range(1, 4)]
                     + [("tablet", f"Tablet {i:02d}") for i in range(1, 6)]
                     + [("computadora", f"PC {i:02d}") for i in range(1, 7)])


def _bloques_go(texto):
    bloques, actual = [], []
    for linea in texto.splitlines():
        if linea.strip().upper() == "GO":
            if "".join(actual).strip():
                bloques.append("\n".join(actual))
            actual = []
        else:
            actual.append(linea)
    if "".join(actual).strip():
        bloques.append("\n".join(actual))
    return bloques


def aplicar(conn):
    """Crea tablas, permisos, grants y recursos que falten. Devuelve un resumen."""
    cur = conn.cursor()
    for bloque in _bloques_go(EXTENSION_SQL.read_text(encoding="utf-8")):
        cur.execute(bloque)
    conn.commit()

    for codigo, descripcion in PERMISOS_NUEVOS:
        cur.execute("IF NOT EXISTS (SELECT 1 FROM permisos WHERE codigo = %s) "
                    "INSERT INTO permisos (codigo, descripcion) VALUES (%s, %s)",
                    (codigo, codigo, descripcion))
    conn.commit()

    roles = {r["nombre"]: r["id"] for r in consultar(conn, "SELECT id, nombre FROM roles")}
    permisos = {p["codigo"]: p["id"] for p in consultar(conn, "SELECT id, codigo FROM permisos")}
    for rol, codigos in (("Administrador", [c for c, _ in PERMISOS_NUEVOS]),
                         ("Bibliotecario", [c for c, _ in PERMISOS_NUEVOS]),
                         ("Consulta", sorted(PERMISOS_CONSULTA))):
        if rol not in roles:
            continue
        for codigo in codigos:
            cur.execute("IF NOT EXISTS (SELECT 1 FROM rol_permiso WHERE rol_id = %s AND permiso_id = %s) "
                        "INSERT INTO rol_permiso (rol_id, permiso_id) VALUES (%s, %s)",
                        (roles[rol], permisos[codigo], roles[rol], permisos[codigo]))
    conn.commit()

    for sede in consultar(conn, "SELECT id FROM sedes"):
        for tipo, nombre in RECURSOS_POR_SEDE:
            cur.execute("IF NOT EXISTS (SELECT 1 FROM recursos WHERE sede_id = %s AND nombre = %s) "
                        "INSERT INTO recursos (sede_id, tipo, nombre) VALUES (%s, %s, %s)",
                        (sede["id"], nombre, sede["id"], tipo, nombre))
    conn.commit()
    cur.close()
    n = consultar(conn, "SELECT COUNT(*) AS n FROM recursos")[0]["n"]
    return {"recursos": n, "permisos": len(PERMISOS_NUEVOS)}


if __name__ == "__main__":
    with conectar() as conexion:
        print("Extensión aplicada:", aplicar(conexion))
