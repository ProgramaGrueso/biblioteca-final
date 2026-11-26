"""Construye desde cero la base de datos de la biblioteca (SQL Server).

Uso:
    PYTHONPATH=. .venv/bin/python scripts/construir_bd.py [--db NOMBRE]

Hace DROP/CREATE de la base indicada (por defecto MSSQL_DB del .env), aplica
db/schema.sql y db/procedimientos.sql, y carga sedes, roles, permisos, usuarios
demo, los libros de data/origen/libros.json, sus ejemplares y socios sintéticos.
Se puede volver a ejecutar las veces que haga falta: siempre deja la base limpia.
"""
import argparse
import json
import os
import random
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from werkzeug.security import generate_password_hash  # noqa: E402

from app.db import conectar  # noqa: E402

LIBROS_JSON = RAIZ / "data" / "origen" / "libros.json"
SCHEMA_SQL = RAIZ / "db" / "schema.sql"
PROCEDIMIENTOS_SQL = RAIZ / "db" / "procedimientos.sql"

CLAVE_DEMO = "demo1234"

# ---------------------------------------------------------------------------
# Áreas académicas (alineadas a las carreras del SPEC) y palabras clave.
# El orden importa: se usa la primera regla que coincida con las materias.
# ---------------------------------------------------------------------------
REGLAS_AREA = [
    ("Odontología", ["odontolog", "dental", "dentist", "ortodon", "periodon",
                     "endodon", "caries", "diente", "dientes", "boca", "oral"]),
    ("Enfermería", ["enfermer", "nursing", "nurse", "cuidados intensivos",
                    "cuidado de pacientes", "paciente"]),
    ("Medicina Humana", ["medicina", "medicine", "medical", "salud", "health",
                         "enfermedad", "disease", "anatom", "cirug", "surgery",
                         "farmacolog", "pharmacolog", "pediatr", "cardio",
                         "nutric", "physical fitness", "ejercicio",
                         "aptitud física", "primeros auxilios", "diagnóstico"]),
    ("Psicología", ["psicolog", "psycholog", "psicoanal", "psychoanal", "mental",
                    "emocion", "emotion", "self-actualization", "autoestima",
                    "conducta", "behavior"]),
    ("Derecho", ["derecho", "law", "legal", "legislac", "jurisprud",
                 "constitucional", "constitutional", "penal", "criminal",
                 "tribunal", "justicia", "human rights"]),
    ("Ingeniería Civil", ["civil engineering", "estructura", "structural",
                          "construcc", "construction", "puente", "bridge",
                          "topograf", "surveying", "suelo", "concreto",
                          "hormigón", "hidráulic", "hidraúlic"]),
    ("Arquitectura", ["arquitectur", "architectur", "urban", "vivienda",
                      "diseño arquitect", "patrimonio", "building", "edificac"]),
    ("Ingeniería de Sistemas", ["informátic", "informatic", "comput", "software",
                                "programac", "programming", "database",
                                "base de datos", "internet", "sistema",
                                "algorithm", "algoritmo", "digital", "redes",
                                "network", "inteligencia artificial",
                                "artificial intelligence"]),
    # "ingeniería" genérica va después de civil / sistemas / arquitectura.
    ("Ingeniería Industrial", ["industrial", "producc", "production",
                               "manufactur", "calidad", "quality control",
                               "logístic", "logistic", "operaciones",
                               "operations research", "procesos", "ingenier",
                               "engineering", "mecánic", "mechanic", "electric"]),
    ("Administración", ["administrac", "management", "business", "empresa", "economía", "economics", "economic",
                        "negocio", "organizacion", "organizational", "liderazgo",
                        "leadership", "emprendimiento"]),
    ("Contabilidad", ["contabilidad", "contabilid", "accounting", "auditoría",
                      "auditoria", "audit", "finanzas", "finance", "financial",
                      "tributar", "impuesto", "presupuesto"]),
    ("Marketing", ["marketing", "publicidad", "advertising", "venta", "sales",
                   "comercio", "commerce", "consumidor", "consumer",
                   "mercadotecnia", "branding"]),
    ("Educación", ["educac", "education", "enseñanza", "teaching", "pedagog",
                   "docencia", "escuela", "school", "maestro", "didáctic"]),
    ("Comunicaciones", ["comunicac", "communication", "periodismo", "journalism",
                        "mass media", "medios", "radio", "televis", "cine",
                        "cinema", "film", "public relations"]),
]

CARRERAS = [area for area, _ in REGLAS_AREA]

# Áreas generales (no son carreras): ordenan el resto del catálogo en vez de dejarlo como "General".
REGLAS_GENERALES = [
    ("Ciencias Básicas", ["science", "ciencia", "mathematic", "matemátic", "physics", "física", "físic", "biolog",
                          "chemistry", "química", "quimic", "astronom", "geolog", "ecolog", "natural"]),
    ("Literatura", ["fiction", "ficción", "novel", "poetry", "poesía", "poema", "drama", "teatro", "literatur",
                    "cuento", "short stories", "ensayo", "essay", "biograph", "biografía", "narrativ", "romance"]),
    ("Historia y Humanidades", ["history", "historia", "philosoph", "filosof", "antropolog", "anthropolog", "civiliz",
                                "antiquit", "sociolog", "religion", "religión", "cultura", "culture", "geograph",
                                "geografía", "indians", "mythology", "mitolog", "politic", "política"]),
    ("Arte y Música", ["music", "música", "musica", "art ", "arte", "exhibition", "museo", "museum", "painting",
                       "pintura", "photograph", "fotograf", "dance", "danza"]),
]


def derivar_area(materias):
    """Devuelve el área académica del libro a partir de sus materias (o 'General')."""
    texto = (materias or "").lower()
    if not texto:
        return "General"
    tokens = re.findall(r"[a-záéíóúüñ]+", texto)
    for area, palabras in REGLAS_AREA + REGLAS_GENERALES:
        for palabra in palabras:
            if " " in palabra:
                if palabra in texto:
                    return area
            elif any(t.startswith(palabra) for t in tokens):
                return area
    return "General"


def dividir_sql(texto):
    """Parte un archivo .sql en sentencias (quita comentarios de línea)."""
    lineas = [ln for ln in texto.splitlines() if not ln.lstrip().startswith("--")]
    return [s.strip() for s in "\n".join(lineas).split(";") if s.strip()]


def dividir_go(texto):
    """Parte un archivo .sql por líneas GO (para procedimientos)."""
    bloques, actual = [], []
    for linea in texto.splitlines():
        if linea.strip().upper() == "GO":
            bloque = "\n".join(actual).strip()
            if bloque:
                bloques.append(bloque)
            actual = []
        else:
            actual.append(linea)
    bloque = "\n".join(actual).strip()
    if bloque:
        bloques.append(bloque)
    return bloques


def ejecutar_script(conn, ruta, separador=";"):
    texto = ruta.read_text(encoding="utf-8")
    sentencias = dividir_go(texto) if separador == "GO" else dividir_sql(texto)
    cur = conn.cursor()
    for sentencia in sentencias:
        cur.execute(sentencia)
    cur.close()
    conn.commit()


def borrar_y_crear(nombre):
    if not re.fullmatch(r"[A-Za-z0-9_]{1,60}", nombre):
        raise SystemExit(f"Nombre de base inválido: {nombre!r}")
    with conectar("master", autocommit=True) as conn:
        cur = conn.cursor()
        cur.execute(
            f"IF DB_ID(N'{nombre}') IS NOT NULL BEGIN "
            f"ALTER DATABASE [{nombre}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE [{nombre}]; END"
        )
        cur.execute(f"CREATE DATABASE [{nombre}]")
        cur.close()
    print(f"Base de datos [{nombre}] creada (limpia).")


# ---------------------------------------------------------------------------
# Datos semilla
# ---------------------------------------------------------------------------
PERMISOS = [
    ("catalogo.ver", "Ver el catálogo de libros"),
    ("catalogo.editar", "Crear y editar libros y ejemplares"),
    ("prestamo.ver", "Ver préstamos activos e historial"),
    ("prestamo.registrar", "Registrar préstamos"),
    ("prestamo.devolver", "Registrar devoluciones"),
    ("socio.ver", "Ver socios"),
    ("socio.editar", "Crear y editar socios"),
    ("usuario.admin", "Administrar usuarios del sistema"),
    ("rol.admin", "Administrar roles y permisos"),
    ("sede.admin", "Administrar sedes"),
    ("auditoria.ver", "Ver la auditoría"),
    ("ia.usar", "Usar el asistente y las recomendaciones de IA"),
    ("reporte.ver", "Ver reportes y estadísticas"),
]

SEDES = [
    ("Sede Lima Centro", "Av. Arequipa 1250, Cercado de Lima"),
    ("Sede Lima Norte", "Av. Universitaria 1801, Los Olivos"),
    ("Sede Arequipa", "Av. Independencia 1200, Arequipa"),
]

# (usuario, nombre, rol, códigos de sede: "todas" o lista de índices 1..3)
USUARIOS_DEMO = [
    ("admin", "Administrador del Sistema", "Administrador", "todas"),
    ("biblio_centro", "Rosa Quispe Huamán", "Bibliotecario", [1]),
    ("biblio_norte", "Carlos Mendoza Ríos", "Bibliotecario", [2]),
    ("consulta", "Lucía Torres Vega", "Consulta", "todas"),
]

PREFIJOS_SEDE = {1: "LC", 2: "LN", 3: "AQ"}

NOMBRES = [
    "Luis", "María", "José", "Ana", "Carlos", "Rosa", "Jorge", "Patricia",
    "Miguel", "Carmen", "Pedro", "Gloria", "Juan", "Elena", "Víctor", "Silvia",
    "Ricardo", "Mónica", "Raúl", "Sandra", "Andrés", "Lucía", "Fernando",
    "Verónica", "César", "Gabriela", "Hugo", "Daniela", "Marco", "Paola",
    "Renzo", "Milagros", "Diego", "Camila", "Álvaro", "Natalia", "Óscar",
    "Yolanda", "Iván", "Rocío",
]
APELLIDOS = [
    "Quispe", "Huamán", "Mendoza", "Rojas", "Flores", "Vargas", "Ramos",
    "Castillo", "Chávez", "Torres", "García", "Salazar", "Romero", "Espinoza",
    "Gutiérrez", "Paredes", "Vásquez", "Cruz", "Ríos", "Medina", "Alvarado",
    "Cáceres", "Palacios", "Herrera", "Aguilar", "Cabrera", "Valdez", "Ortiz",
    "Sánchez", "Delgado",
]


def cargar_referencias(conn):
    """Devuelve diccionarios id-por-nombre/código de las tablas semilla."""
    cur = conn.cursor(as_dict=True)
    cur.execute("SELECT id, nombre FROM roles")
    roles = {f["nombre"]: f["id"] for f in cur.fetchall()}
    cur.execute("SELECT id, codigo FROM permisos")
    permisos = {f["codigo"]: f["id"] for f in cur.fetchall()}
    cur.execute("SELECT id, nombre FROM sedes")
    sedes = {f["nombre"]: f["id"] for f in cur.fetchall()}
    cur.close()
    return roles, permisos, sedes


def insertar_catalogo_institucional(conn):
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO sedes (nombre, direccion) VALUES (%s, %s)", SEDES
    )
    cur.executemany(
        "INSERT INTO permisos (codigo, descripcion) VALUES (%s, %s)", PERMISOS
    )
    cur.executemany(
        "INSERT INTO roles (nombre, descripcion) VALUES (%s, %s)",
        [
            ("Administrador", "Acceso total al sistema"),
            ("Bibliotecario", "Gestión de la biblioteca en sus sedes"),
            ("Consulta", "Solo consulta del catálogo y préstamos"),
        ],
    )
    conn.commit()
    cur.close()

    roles, permisos, sedes = cargar_referencias(conn)
    todos = list(permisos)
    sin_admin = [c for c in todos if c not in ("usuario.admin", "rol.admin", "sede.admin")]
    solo_consulta = ["catalogo.ver", "prestamo.ver", "socio.ver", "reporte.ver", "ia.usar"]

    filas = [(roles["Administrador"], permisos[c]) for c in todos]
    filas += [(roles["Bibliotecario"], permisos[c]) for c in sin_admin]
    filas += [(roles["Consulta"], permisos[c]) for c in solo_consulta]

    cur = conn.cursor()
    cur.executemany("INSERT INTO rol_permiso (rol_id, permiso_id) VALUES (%s, %s)", filas)
    conn.commit()
    cur.close()

    hash_demo = generate_password_hash(CLAVE_DEMO)
    for usuario, nombre, rol, sedes_usuario in USUARIOS_DEMO:
        cur = conn.cursor(as_dict=True)
        cur.execute(
            "INSERT INTO usuarios (usuario, nombre, clave_hash, rol_id) "
            "OUTPUT INSERTED.id VALUES (%s, %s, %s, %s)",
            (usuario, nombre, hash_demo, roles[rol]),
        )
        usuario_id = cur.fetchone()["id"]
        cur.close()
        if sedes_usuario == "todas":
            ids_sede = list(sedes.values())
        else:
            ids_sede = [sedes[SEDES[i - 1][0]] for i in sedes_usuario]
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO usuario_sede (usuario_id, sede_id) VALUES (%s, %s)",
            [(usuario_id, s) for s in ids_sede],
        )
        cur.close()
    conn.commit()

    print(f"  sedes: {len(SEDES)} · permisos: {len(PERMISOS)} · roles: 3 · "
          f"usuarios demo: {len(USUARIOS_DEMO)}")


def insertar_libros(conn, libros):
    filas = []
    for libro in libros:
        filas.append((
            libro.get("ol_key"),
            libro.get("titulo") or "Sin título",
            libro.get("subtitulo"),
            libro.get("autores"),
            libro.get("anio_primera_edicion"),
            libro.get("editorial"),
            libro.get("isbn"),
            libro.get("idioma"),
            libro.get("materias"),
            libro.get("paginas"),
            libro.get("portada_url"),
            libro.get("ediciones"),
            derivar_area(libro.get("materias")),
        ))
    cur = conn.cursor()
    for i in range(0, len(filas), 500):
        cur.executemany(
            "INSERT INTO libros (ol_key, titulo, subtitulo, autores, "
            "anio_primera_edicion, editorial, isbn, idioma, materias, paginas, "
            "portada_url, ediciones, area) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            filas[i:i + 500],
        )
    conn.commit()
    cur.close()
    print(f"  libros: {len(filas)}")


def insertar_ejemplares(conn, cantidad_libros, rng):
    filas = []
    for libro_id in range(1, cantidad_libros + 1):
        n = rng.choices([1, 2, 3], weights=[40, 45, 15])[0]
        sedes = rng.choices([1, 2, 3], weights=[40, 35, 25], k=n)
        for k, sede_id in enumerate(sedes, start=1):
            codigo = f"{PREFIJOS_SEDE[sede_id]}-{libro_id:05d}-{k}"
            filas.append((libro_id, sede_id, codigo, "disponible"))
    cur = conn.cursor()
    for i in range(0, len(filas), 500):
        cur.executemany(
            "INSERT INTO ejemplares (libro_id, sede_id, codigo, estado) "
            "VALUES (%s, %s, %s, %s)",
            filas[i:i + 500],
        )
    conn.commit()
    cur.close()
    print(f"  ejemplares: {len(filas)}")


def insertar_socios(conn, cantidad, rng):
    usados = set()
    filas = []
    for i in range(1, cantidad + 1):
        while True:
            dni = str(rng.randint(10000000, 79999999))
            if dni not in usados:
                usados.add(dni)
                break
        nombre = f"{rng.choice(NOMBRES)} {rng.choice(APELLIDOS)} {rng.choice(APELLIDOS)}"
        carrera = rng.choice(CARRERAS)
        tipo = "estudiante" if rng.random() < 0.85 else "docente"
        sede_id = rng.choices([1, 2, 3], weights=[40, 35, 25])[0]
        codigo = f"SOC-{i:04d}"
        correo = f"{codigo.lower()}@universidad.edu.pe"
        filas.append((codigo, nombre, dni, correo, carrera, tipo, sede_id))
    cur = conn.cursor()
    for i in range(0, len(filas), 500):
        cur.executemany(
            "INSERT INTO socios (codigo, nombre, dni, correo, carrera, tipo, sede_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            filas[i:i + 500],
        )
    conn.commit()
    cur.close()
    print(f"  socios: {len(filas)}")


def construir(nombre_db):
    borrar_y_crear(nombre_db)

    with conectar(nombre_db) as conn:
        print("Aplicando db/schema.sql ...")
        ejecutar_script(conn, SCHEMA_SQL)

        print("Instalando db/procedimientos.sql ...")
        ejecutar_script(conn, PROCEDIMIENTOS_SQL, separador="GO")

        print("Cargando datos ...")
        insertar_catalogo_institucional(conn)

        libros = json.loads(LIBROS_JSON.read_text(encoding="utf-8"))
        insertar_libros(conn, libros)

        rng = random.Random(20261123)  # semilla fija: resultados reproducibles
        insertar_ejemplares(conn, len(libros), rng)
        insertar_socios(conn, 400, rng)

        print("Aplicando db/extension.sql (reservas, multas, salas y equipos) ...")
        from scripts.migrar_extension import aplicar
        print("  ", aplicar(conn))

        print("Aplicando roles y accesos (Encargado de sede, Lector, morosos) ...")
        from scripts.migrar_acceso import aplicar as aplicar_acceso, cuentas_prueba
        print("  ", aplicar_acceso(conn))
        cuentas_prueba(conn)

        cur = conn.cursor(as_dict=True)
        cur.execute(
            "SELECT COUNT(*) AS libros, "
            "(SELECT COUNT(*) FROM ejemplares) AS ejemplares, "
            "(SELECT COUNT(*) FROM socios) AS socios, "
            "(SELECT COUNT(*) FROM usuarios) AS usuarios, "
            "(SELECT COUNT(*) FROM libros WHERE area IS NULL) AS sin_area "
            "FROM libros"
        )
        print("Resumen:", cur.fetchone())
        cur.close()

    print(f"Listo: base [{nombre_db}] construida.")


def main():
    parser = argparse.ArgumentParser(description="Construye la base de la biblioteca.")
    parser.add_argument("--db", default=None,
                        help="Nombre de la base (por defecto, MSSQL_DB del .env)")
    args = parser.parse_args()
    nombre = args.db or os.environ["MSSQL_DB"]
    construir(nombre)


if __name__ == "__main__":
    main()
