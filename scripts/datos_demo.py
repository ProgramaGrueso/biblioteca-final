"""Genera el historial de préstamos SINTÉTICO de la biblioteca.

Uso:
    PYTHONPATH=. .venv/bin/python scripts/datos_demo.py [--db NOMBRE]

Borra los préstamos existentes (el resto de la base no se toca) y crea ~3000
préstamos de los últimos 6 meses: casi todos devueltos y ~40 activos (algunos
vencidos). Cada carrera prefiere ciertas áreas académicas, con ruido, para que
el módulo de IA tenga señal real que aprender. Semilla fija: reproducible.
"""
import argparse
import datetime as dt
import os
import random
import sys
from collections import defaultdict
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app.db import conectar, consultar  # noqa: E402

TOTAL = 3000          # historial total
ACTIVOS = 40          # préstamos aún sin devolver
DIAS_HISTORIAL = 180  # últimos 6 meses

# Qué áreas prefiere cada carrera: (principales, secundarias). El resto es ruido.
PREFERENCIAS = {
    "Odontología": (["Odontología", "Medicina Humana"], ["Enfermería", "Ciencias Básicas"]),
    "Ingeniería de Sistemas": (["Ingeniería de Sistemas"], ["Ingeniería Industrial", "Ciencias Básicas"]),
    "Derecho": (["Derecho"], ["Administración", "Historia y Humanidades"]),
    "Medicina Humana": (["Medicina Humana", "Enfermería"], ["Odontología", "Psicología"]),
    "Administración": (["Administración", "Marketing"], ["Contabilidad", "Ingeniería Industrial"]),
    "Psicología": (["Psicología"], ["Educación", "Literatura"]),
    "Arquitectura": (["Arquitectura"], ["Ingeniería Civil", "Arte y Música"]),
    "Ingeniería Civil": (["Ingeniería Civil", "Arquitectura"], ["Ingeniería Industrial"]),
    "Contabilidad": (["Contabilidad", "Administración"], ["Marketing"]),
    "Educación": (["Educación"], ["Psicología", "Comunicaciones"]),
    "Enfermería": (["Enfermería", "Medicina Humana"], ["Psicología"]),
    "Marketing": (["Marketing"], ["Administración", "Comunicaciones"]),
    "Ingeniería Industrial": (["Ingeniería Industrial", "Administración"], ["Ingeniería de Sistemas"]),
    "Comunicaciones": (["Comunicaciones", "Marketing"], ["Educación", "Literatura"]),
}


def cargar_datos(conn):
    socios = consultar(
        conn,
        "SELECT id, carrera, sede_id FROM socios WHERE activo = 1 ORDER BY id",
    )
    filas = consultar(
        conn,
        "SELECT e.id AS ejemplar_id, e.sede_id, l.id AS libro_id, l.area "
        "FROM ejemplares e JOIN libros l ON l.id = e.libro_id "
        "WHERE e.estado = 'disponible' ORDER BY e.id",
    )
    usuarios = consultar(
        conn,
        "SELECT u.id, us.sede_id FROM usuarios u "
        "JOIN usuario_sede us ON us.usuario_id = u.id "
        "JOIN roles r ON r.id = u.rol_id "
        "WHERE r.nombre IN ('Administrador', 'Bibliotecario')",
    )
    return socios, filas, usuarios


def elegir_area(rng, carrera, areas_presentes):
    """Área del préstamo según la carrera del socio (con ruido)."""
    principales, secundarias = PREFERENCIAS.get(carrera, ([], []))
    dado = rng.random()
    if dado < 0.60 and principales:
        candidatas = [a for a in principales if a in areas_presentes]
        if candidatas:
            return rng.choice(candidatas)
    if dado < 0.85 and secundarias:
        candidatas = [a for a in secundarias if a in areas_presentes]
        if candidatas:
            return rng.choice(candidatas)
    return rng.choice(sorted(areas_presentes))


def main():
    parser = argparse.ArgumentParser(description="Carga el historial de préstamos sintético.")
    parser.add_argument("--db", default=None)
    args = parser.parse_args()
    nombre_db = args.db or os.environ["MSSQL_DB"]

    rng = random.Random(20261124)
    hoy = dt.date.today()

    conn = conectar(nombre_db)
    socios, filas, usuarios = cargar_datos(conn)

    # Índices para elegir rápido: (área, sede) -> [(libro_id, ejemplar_id)],
    # y libros por área con sus ejemplares por sede.
    por_area_sede = defaultdict(list)
    ejemplares_de_libro = defaultdict(lambda: defaultdict(list))
    libros_por_area = defaultdict(set)
    for f in filas:
        por_area_sede[(f["area"], f["sede_id"])].append((f["libro_id"], f["ejemplar_id"]))
        ejemplares_de_libro[f["libro_id"]][f["sede_id"]].append(f["ejemplar_id"])
        libros_por_area[f["area"]].add(f["libro_id"])
    libros_por_area = {area: sorted(libros) for area, libros in libros_por_area.items()}
    # Peso tipo "popularidad": unos pocos títulos concentran más préstamos
    # (así el filtrado colaborativo de la IA tiene co-ocurrencias reales).
    pesos_por_area = {}
    for area, libros in libros_por_area.items():
        orden = libros[:]
        rng.shuffle(orden)
        pesos_por_area[area] = [1.0 / (i + 1) ** 1.1 for i in range(len(orden))]
        libros_por_area[area] = orden

    areas_presentes = {area for area, _ in por_area_sede}
    usuarios_por_sede = defaultdict(list)
    for u in usuarios:
        usuarios_por_sede[u["sede_id"]].append(u["id"])

    def elegir_ejemplar(socio):
        """Elige (libro_id, ejemplar_id) de la sede del socio según su carrera."""
        sede = socio["sede_id"]
        for _ in range(12):
            area = elegir_area(rng, socio["carrera"], areas_presentes)
            candidatos = por_area_sede.get((area, sede))
            if not candidatos:
                continue
            libros = libros_por_area[area]
            libro_id = rng.choices(libros, weights=pesos_por_area[area])[0]
            opciones = ejemplares_de_libro[libro_id].get(sede)
            if opciones:
                return libro_id, rng.choice(opciones)
        # Respaldo: cualquier ejemplar de la sede del socio.
        opciones = [c for (area, s), lista in por_area_sede.items() if s == sede for c in lista]
        return rng.choice(opciones)

    # 1) Limpieza: se puede volver a ejecutar sin duplicar.
    cur = conn.cursor()
    cur.execute("DELETE FROM prestamos")
    cur.execute("UPDATE ejemplares SET estado = 'disponible' WHERE estado = 'prestado'")
    conn.commit()
    cur.close()

    prestamos = []

    # 2) Historial devuelto (últimos 6 meses).
    for _ in range(TOTAL - ACTIVOS):
        socio = rng.choice(socios)
        _libro, ejemplar_id = elegir_ejemplar(socio)
        dias_atras = rng.randint(11, DIAS_HISTORIAL)
        f_prestamo = hoy - dt.timedelta(days=dias_atras)
        f_devolucion = min(f_prestamo + dt.timedelta(days=rng.randint(1, 14)),
                           hoy - dt.timedelta(days=1))
        usuario_id = rng.choice(usuarios_por_sede[socio["sede_id"]])
        prestamos.append((
            ejemplar_id, socio["id"], usuario_id, socio["sede_id"],
            f_prestamo, f_prestamo + dt.timedelta(days=7), f_devolucion,
        ))

    # 3) Préstamos activos: socios distintos (nadie supera el tope de 3) y
    #    ejemplares distintos, algunos ya vencidos (más de 7 días).
    socios_activos = rng.sample(socios, ACTIVOS)
    usados = set()
    activos = []
    for i, socio in enumerate(socios_activos):
        if i < 12:  # 12 vencidos
            dias_atras = rng.randint(8, 20)
        else:
            dias_atras = rng.randint(0, 7)
        ejemplar_id = None
        for _ in range(20):
            _libro, candidato = elegir_ejemplar(socio)
            if candidato not in usados:
                ejemplar_id = candidato
                break
        if ejemplar_id is None:  # respaldo: cualquier ejemplar libre de su sede
            libres = [c for (area, s), lista in por_area_sede.items()
                      if s == socio["sede_id"] for _libro, c in lista if c not in usados]
            ejemplar_id = rng.choice(libres)
        usados.add(ejemplar_id)
        f_prestamo = hoy - dt.timedelta(days=dias_atras)
        usuario_id = rng.choice(usuarios_por_sede[socio["sede_id"]])
        activos.append((
            ejemplar_id, socio["id"], usuario_id, socio["sede_id"],
            f_prestamo, f_prestamo + dt.timedelta(days=7), None,
        ))

    cur = conn.cursor()
    insertar = (
        "INSERT INTO prestamos (ejemplar_id, socio_id, usuario_id, sede_id, "
        "fecha_prestamo, fecha_vencimiento, fecha_devolucion) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)"
    )
    for i in range(0, len(prestamos), 500):
        cur.executemany(insertar, prestamos[i:i + 500])
    cur.executemany(insertar, activos)
    cur.executemany(
        "UPDATE ejemplares SET estado = 'prestado' WHERE id = %s",
        [(a[0],) for a in activos],
    )
    conn.commit()

    resumen = consultar(
        conn,
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN fecha_devolucion IS NULL THEN 1 ELSE 0 END) AS activos, "
        "SUM(CASE WHEN fecha_devolucion IS NULL AND fecha_vencimiento < CAST(GETDATE() AS DATE) "
        "    THEN 1 ELSE 0 END) AS vencidos, "
        "SUM(CASE WHEN fecha_devolucion IS NOT NULL THEN 1 ELSE 0 END) AS devueltos "
        "FROM prestamos",
    )[0]
    estados = consultar(conn, "SELECT estado, COUNT(*) AS n FROM ejemplares GROUP BY estado")
    por_sede = consultar(
        conn,
        "SELECT s.nombre AS sede, COUNT(*) AS n FROM prestamos p "
        "JOIN sedes s ON s.id = p.sede_id GROUP BY s.nombre ORDER BY n DESC",
    )
    print("Prestamos:", resumen)
    print("Ejemplares por estado:", estados)
    print("Por sede:", por_sede)
    conn.close()

    if nombre_db == os.environ["MSSQL_DB"]:
        (RAIZ / "data" / "agentes" / "A_demo.ok").write_text("", encoding="utf-8")
        print("Marcador data/agentes/A_demo.ok creado.")


if __name__ == "__main__":
    main()
