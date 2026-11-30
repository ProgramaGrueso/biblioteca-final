#!/usr/bin/env python3
"""Carga títulos digitales (Biblioteca Virtual) de acceso abierto: textos de OpenStax.

Uso:  PYTHONPATH=. .venv/bin/python scripts/cargar_digitales.py
Idempotente: no repite un título ya cargado. Aplica antes la extensión (columna url_digital).
"""
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app.db import conectar, consultar  # noqa: E402
from scripts.migrar_extension import aplicar  # noqa: E402

BASE = "https://openstax.org/details/books/"
# (título, área, materias, slug OpenStax)
DIGITALES = [
    ("Anatomy and Physiology 2e", "Medicina Humana", "Anatomía; Fisiología; Cuerpo humano", "anatomy-and-physiology-2e"),
    ("Microbiology", "Enfermería", "Microbiología; Infecciones; Salud", "microbiology"),
    ("Biology 2e", "Ciencias Básicas", "Biología; Células; Genética", "biology-2e"),
    ("Chemistry 2e", "Ciencias Básicas", "Química; Reacciones; Materia", "chemistry-2e"),
    ("College Physics 2e", "Ciencias Básicas", "Física; Mecánica; Energía", "college-physics-2e"),
    ("Calculus Volume 1", "Ingeniería Civil", "Cálculo; Derivadas; Integrales", "calculus-volume-1"),
    ("Introductory Statistics", "Ciencias Básicas", "Estadística; Probabilidad; Datos", "statistics"),
    ("Psychology 2e", "Psicología", "Psicología; Conducta; Cognición", "psychology-2e"),
    ("Principles of Economics 3e", "Administración", "Economía; Mercados; Negocios", "principles-economics-3e"),
    ("Introduction to Sociology 3e", "Historia y Humanidades", "Sociología; Sociedad; Cultura", "introduction-sociology-3e"),
]


def main():
    conn = conectar()
    aplicar(conn)
    cur = conn.cursor()
    nuevos = 0
    for titulo, area, materias, slug in DIGITALES:
        if consultar(conn, "SELECT 1 AS x FROM libros WHERE titulo = %s AND url_digital IS NOT NULL", (titulo,)):
            continue
        cur.execute(
            "INSERT INTO libros (titulo, autores, editorial, idioma, materias, area, url_digital) "
            "VALUES (%s, 'OpenStax', 'OpenStax, Rice University', 'eng', %s, %s, %s)",
            (titulo, materias, area, BASE + slug))
        nuevos += 1
    conn.commit()
    print(f"Títulos digitales nuevos: {nuevos} (total digitales: "
          f"{consultar(conn, 'SELECT COUNT(*) AS n FROM libros WHERE url_digital IS NOT NULL')[0]['n']})")


if __name__ == "__main__":
    main()
