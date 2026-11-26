#!/usr/bin/env python3
"""Aplica el modelo de acceso por roles a la base actual (idempotente).

Uso:  PYTHONPATH=. .venv/bin/python scripts/migrar_acceso.py [--cuentas]

Qué hace:
  * usuarios.socio_id: vincula una cuenta de lector con su ficha de socio.
  * Permisos nuevos: moroso.ver (morosos, vencidos y multas) y mi.cuenta (portal del lector).
  * Roles del sistema: Administrador, Encargado de sede, Bibliotecario, Consulta y Lector,
    con sus permisos (se reescriben a los valores de abajo cada vez que se ejecuta).
  * Con --cuentas: crea cuentas de prueba para cada rol (clave demo1234).

`construir_bd.py` también la llama al crear una base nueva.
"""
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from werkzeug.security import generate_password_hash  # noqa: E402

from app.db import conectar, consultar  # noqa: E402

CLAVE_PRUEBA = "demo1234"

PERMISOS_NUEVOS = [
    ("moroso.ver", "Ver morosos, préstamos vencidos, multas y avisos de cobranza"),
    ("mi.cuenta", "Portal del lector: ver sus datos, pedir libros y renovar sus préstamos"),
]

ADMIN_ONLY = {"usuario.admin", "rol.admin", "sede.admin"}

# Permisos por rol del sistema. None = todos.
ROLES_SISTEMA = {
    "Administrador": (
        "Control total: usuarios, roles, sedes, auditoría y morosos de todas sus sedes", None),
    "Encargado de sede": (
        "Responsable de una o varias sedes: opera la biblioteca y ve morosos y multas", {
            "catalogo.ver", "catalogo.editar", "prestamo.ver", "prestamo.registrar",
            "prestamo.devolver", "socio.ver", "socio.editar", "reserva.ver",
            "reserva.registrar", "multa.gestionar", "moroso.ver", "reporte.ver", "ia.usar"}),
    "Bibliotecario": (
        "Mostrador: catálogo, préstamos, devoluciones, socios y reservas (sin morosos)", {
            "catalogo.ver", "catalogo.editar", "prestamo.ver", "prestamo.registrar",
            "prestamo.devolver", "socio.ver", "socio.editar", "reserva.ver",
            "reserva.registrar", "reporte.ver", "ia.usar"}),
    "Consulta": (
        "Solo catálogo, estadísticas generales y asistente de IA", {
            "catalogo.ver", "reporte.ver", "ia.usar"}),
    "Lector": (
        "Socio de la biblioteca: catálogo, asistente de IA y su propio portal", {
            "catalogo.ver", "ia.usar", "mi.cuenta"}),
}

# (usuario, nombre, rol, índices de sede 1..3 o "todas")
CUENTAS_STAFF = [
    ("admin", "Administrador del Sistema", "Administrador", "todas"),
    ("encargado_centro", "Marisol Paredes Lazo", "Encargado de sede", [1]),
    ("encargado_norte", "Ernesto Ramos Cueva", "Encargado de sede", [2]),
    ("encargado_aqp", "Teresa Salas Bedoya", "Encargado de sede", [3]),
    ("biblio_centro", "Rosa Quispe Huamán", "Bibliotecario", [1]),
    ("biblio_norte", "Carlos Mendoza Ríos", "Bibliotecario", [2]),
    ("consulta", "Lucía Torres Vega", "Consulta", "todas"),
]
# Un lector por sede, ligado a un socio real (con historial, el de más préstamos).
CUENTAS_LECTOR = [("lector_centro", 1), ("lector_norte", 2), ("lector_aqp", 3)]


def aplicar(conn):
    cur = conn.cursor()
    cur.execute("IF COL_LENGTH('usuarios', 'socio_id') IS NULL "
                "ALTER TABLE usuarios ADD socio_id INT NULL REFERENCES socios(id)")
    conn.commit()
    cur.execute("IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ux_usuarios_socio') "
                "CREATE UNIQUE INDEX ux_usuarios_socio ON usuarios(socio_id) WHERE socio_id IS NOT NULL")
    conn.commit()

    # SIGECQ: los roles son un maestro con código único y estado A/I; nunca se borran.
    cur.execute("IF COL_LENGTH('roles', 'codigo') IS NULL ALTER TABLE roles ADD codigo NVARCHAR(20) NULL")
    cur.execute("IF COL_LENGTH('roles', 'activo') IS NULL ALTER TABLE roles ADD activo BIT NOT NULL "
                "CONSTRAINT df_roles_activo DEFAULT 1 WITH VALUES")
    conn.commit()
    for i, fila in enumerate(consultar(conn, "SELECT id FROM roles WHERE codigo IS NULL ORDER BY id"), 1):
        cur.execute("UPDATE roles SET codigo = %s WHERE id = %s", (f"ROL_{i:02d}", fila["id"]))
    cur.execute("IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ux_roles_codigo') "
                "CREATE UNIQUE INDEX ux_roles_codigo ON roles(codigo) WHERE codigo IS NOT NULL")
    conn.commit()

    for codigo, descripcion in PERMISOS_NUEVOS:
        cur.execute("IF NOT EXISTS (SELECT 1 FROM permisos WHERE codigo = %s) "
                    "INSERT INTO permisos (codigo, descripcion) VALUES (%s, %s)",
                    (codigo, codigo, descripcion))
    conn.commit()

    for nombre, (descripcion, _) in ROLES_SISTEMA.items():
        cur.execute("IF NOT EXISTS (SELECT 1 FROM roles WHERE nombre = %s) "
                    "INSERT INTO roles (nombre, descripcion) VALUES (%s, %s) "
                    "ELSE UPDATE roles SET descripcion = %s WHERE nombre = %s",
                    (nombre, nombre, descripcion, descripcion, nombre))
    conn.commit()

    roles = {r["nombre"]: r["id"] for r in consultar(conn, "SELECT id, nombre FROM roles")}
    permisos = {p["codigo"]: p["id"] for p in consultar(conn, "SELECT id, codigo FROM permisos")}
    for nombre, (_, codigos) in ROLES_SISTEMA.items():
        deseados = (set(permisos) - {"mi.cuenta"}) if codigos is None else set(codigos)  # el personal no usa el portal del lector
        faltan = deseados - set(permisos)
        if faltan:
            raise SystemExit(f"Permisos inexistentes para {nombre}: {sorted(faltan)}")
        cur.execute("DELETE FROM rol_permiso WHERE rol_id = %s", (roles[nombre],))
        cur.executemany("INSERT INTO rol_permiso (rol_id, permiso_id) VALUES (%s, %s)",
                        [(roles[nombre], permisos[c]) for c in sorted(deseados)])
    conn.commit()
    cur.close()
    return {"roles": len(ROLES_SISTEMA), "permisos": len(permisos)}


def _usuario(cur, conn, usuario, nombre, rol_id, sedes_ids, socio_id=None):
    existente = consultar(conn, "SELECT id FROM usuarios WHERE usuario = %s", (usuario,))
    if existente:
        uid = existente[0]["id"]
        # La clave de una cuenta que ya existe no se toca.
        cur.execute("UPDATE usuarios SET nombre = %s, rol_id = %s, activo = 1, socio_id = %s "
                    "WHERE id = %s", (nombre, rol_id, socio_id, uid))
    else:
        cur.execute("INSERT INTO usuarios (usuario, nombre, clave_hash, rol_id, socio_id) "
                    "OUTPUT INSERTED.id VALUES (%s, %s, %s, %s, %s)",
                    (usuario, nombre, generate_password_hash(CLAVE_PRUEBA), rol_id, socio_id))
        uid = cur.fetchone()[0]
    cur.execute("DELETE FROM usuario_sede WHERE usuario_id = %s", (uid,))
    cur.executemany("INSERT INTO usuario_sede (usuario_id, sede_id) VALUES (%s, %s)",
                    [(uid, s) for s in sedes_ids])
    conn.commit()
    return uid


def cuentas_prueba(conn):
    """Crea o restablece las cuentas de prueba. Devuelve [(usuario, rol, sedes)]."""
    roles = {r["nombre"]: r["id"] for r in consultar(conn, "SELECT id, nombre FROM roles")}
    sedes = [s["id"] for s in consultar(conn, "SELECT id FROM sedes ORDER BY id")]
    cur = conn.cursor()
    hechas = []
    for usuario, nombre, rol, indices in CUENTAS_STAFF:
        ids = sedes if indices == "todas" else [sedes[i - 1] for i in indices]
        _usuario(cur, conn, usuario, nombre, roles[rol], ids)
        hechas.append((usuario, rol, "todas" if indices == "todas" else f"sede {indices[0]}"))
    for usuario, indice in CUENTAS_LECTOR:
        sede_id = sedes[indice - 1]
        socio = consultar(
            conn,
            "SELECT TOP 1 s.id, s.nombre FROM socios s LEFT JOIN prestamos p ON p.socio_id = s.id "
            "WHERE s.sede_id = %s AND s.activo = 1 "
            "AND NOT EXISTS (SELECT 1 FROM usuarios u WHERE u.socio_id = s.id AND u.usuario <> %s) "
            "GROUP BY s.id, s.nombre ORDER BY COUNT(p.id) DESC, s.id", (sede_id, usuario))
        if not socio:
            continue
        _usuario(cur, conn, usuario, socio[0]["nombre"], roles["Lector"], [sede_id], socio[0]["id"])
        hechas.append((usuario, "Lector", f"socio {socio[0]['nombre']}"))
    cur.close()
    return hechas


PREFIJOS_LECTOR = {1: "centro", 2: "norte", 3: "aqp"}


def cuentas_lectores(conn, por_sede=10):
    """Crea hasta `por_sede` cuentas de lector por sede (lector_<sede>_01...), ligadas a socios
    estudiantes con historial. Idempotente: no repite socios que ya tienen cuenta."""
    rol = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Lector'")[0]["id"]
    sedes = [s["id"] for s in consultar(conn, "SELECT id FROM sedes ORDER BY id")]
    cur = conn.cursor()
    hechas = []
    for i, sede_id in enumerate(sedes, 1):
        prefijo = PREFIJOS_LECTOR.get(i, f"sede{i}")
        ya = consultar(conn, "SELECT usuario FROM usuarios WHERE usuario LIKE %s", (f"lector_{prefijo}_%",))
        existentes = {u["usuario"] for u in ya}
        libres = consultar(
            conn,
            "SELECT TOP (%s) s.id, s.codigo, s.nombre FROM socios s LEFT JOIN prestamos p ON p.socio_id = s.id "
            "WHERE s.sede_id = %s AND s.activo = 1 AND s.tipo = 'estudiante' "
            "AND NOT EXISTS (SELECT 1 FROM usuarios u WHERE u.socio_id = s.id) "
            "GROUP BY s.id, s.codigo, s.nombre ORDER BY COUNT(p.id) DESC, s.id",
            (por_sede, sede_id))
        n = 0
        for socio in libres:
            n += 1
            usuario = f"lector_{prefijo}_{n:02d}"
            while usuario in existentes:
                n += 1
                usuario = f"lector_{prefijo}_{n:02d}"
            if n > por_sede:
                break
            existentes.add(usuario)
            _usuario(cur, conn, usuario, socio["nombre"], rol, [sede_id], socio["id"])
            hechas.append((usuario, socio["codigo"], socio["nombre"], i))
    cur.close()
    return hechas


if __name__ == "__main__":
    with conectar() as conexion:
        print("Acceso por roles aplicado:", aplicar(conexion))
        if "--cuentas" in sys.argv:
            print(f"Cuentas de prueba (clave {CLAVE_PRUEBA}):")
            for usuario, rol, detalle in cuentas_prueba(conexion):
                print(f"  {usuario:<18} {rol:<18} {detalle}")
        if "--lectores" in sys.argv:
            for usuario, codigo, nombre, _ in cuentas_lectores(conexion):
                print(f"  {usuario:<22} {codigo:<8} {nombre}")
