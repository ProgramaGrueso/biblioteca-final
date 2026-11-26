"""Reglas de acceso: portal del lector, roles y cuentas.

Misma convención que `servicios.py`: todas reciben una conexión pymssql como primer
argumento, devuelven filas como `dict` y levantan `ReglaNegocio` con un mensaje en español.
"""
from datetime import date, timedelta

from werkzeug.security import generate_password_hash

from app import servicios as svc
from app import servicios_ext as ext
from app.db import consultar, ejecutar
from app.servicios import ReglaNegocio

# Roles que trae el sistema: no se pueden borrar ni renombrar (sí cambiar sus permisos).
ROLES_SISTEMA = ("Administrador", "Encargado de sede", "Bibliotecario", "Consulta", "Lector")
PERMISO_LECTOR = "mi.cuenta"
MAX_PRESTAMOS = 3


# ---------------------------------------------------------------------------
# Portal del lector
# ---------------------------------------------------------------------------
def socio_de_usuario(conn, usuario_id):
    """Ficha completa del socio ligado a la cuenta (o None si la cuenta no es de lector)."""
    filas = consultar(
        conn,
        "SELECT s.id, s.codigo, s.nombre, s.dni, s.correo, s.carrera, s.tipo, s.activo, "
        "s.sede_id, sd.nombre AS sede FROM usuarios u JOIN socios s ON s.id = u.socio_id "
        "JOIN sedes sd ON sd.id = s.sede_id WHERE u.id = %s", (usuario_id,))
    return filas[0] if filas else None


def datos_lector(conn, socio_id):
    """Todo lo que el lector ve de sí mismo: préstamos, reservas y multas."""
    hoy = date.today()
    activos = consultar(
        conn,
        "SELECT p.id, p.fecha_prestamo, p.fecha_vencimiento, p.renovaciones, l.id AS libro_id, "
        "l.titulo, l.autores, e.codigo, sd.nombre AS sede FROM prestamos p "
        "JOIN ejemplares e ON e.id = p.ejemplar_id JOIN libros l ON l.id = e.libro_id "
        "JOIN sedes sd ON sd.id = p.sede_id "
        "WHERE p.socio_id = %s AND p.fecha_devolucion IS NULL ORDER BY p.fecha_vencimiento",
        (socio_id,))
    for p in activos:
        p["dias_atraso"] = max(0, (hoy - p["fecha_vencimiento"]).days)
        p["renovable"] = (p["dias_atraso"] == 0
                          and p["renovaciones"] < ext.MAX_RENOVACIONES)
    reservas = consultar(
        conn,
        "SELECT r.id, r.estado, r.creada_en, r.vence_el, l.id AS libro_id, l.titulo, "
        "e.codigo AS ejemplar, sd.nombre AS sede FROM reservas r "
        "JOIN libros l ON l.id = r.libro_id JOIN sedes sd ON sd.id = r.sede_id "
        "LEFT JOIN ejemplares e ON e.id = r.ejemplar_id "
        "WHERE r.socio_id = %s AND r.estado IN ('pendiente','lista') ORDER BY r.creada_en",
        (socio_id,))
    for r in reservas:
        r["posicion"] = None
        if r["estado"] == "pendiente":
            r["posicion"] = consultar(
                conn, "SELECT COUNT(*) AS n FROM reservas x JOIN reservas y ON y.id = %s "
                      "WHERE x.libro_id = y.libro_id AND x.sede_id = y.sede_id "
                      "AND x.estado = 'pendiente' AND (x.creada_en < y.creada_en "
                      "OR (x.creada_en = y.creada_en AND x.id <= y.id))", (r["id"],))[0]["n"]
    multas = consultar(
        conn,
        "SELECT m.id, m.dias, m.monto, m.pagada, m.creada_en, l.titulo FROM multas m "
        "JOIN prestamos p ON p.id = m.prestamo_id JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id WHERE m.socio_id = %s "
        "ORDER BY m.pagada, m.creada_en DESC", (socio_id,))
    pendientes = [m for m in multas if not m["pagada"]]
    return {
        "activos": activos,
        "historial": svc.historial_socio(conn, socio_id, limite=15),
        "reservas": reservas,
        "multas": multas,
        "multas_pendientes": len(pendientes),
        "multa_total": sum((m["monto"] for m in pendientes), 0),
        "cupo_prestamos": max(0, MAX_PRESTAMOS - len(activos)),
    }


def estado_libro_lector(conn, libro_id, socio_id):
    """Cómo está este libro respecto al lector: sirve para el botón de la ficha."""
    reserva = consultar(conn, "SELECT TOP 1 estado FROM reservas WHERE libro_id = %s AND socio_id = %s "
                              "AND estado IN ('pendiente','lista') ORDER BY id DESC", (libro_id, socio_id))
    prestado = consultar(conn, "SELECT 1 AS x FROM prestamos p JOIN ejemplares e ON e.id = p.ejemplar_id "
                               "WHERE e.libro_id = %s AND p.socio_id = %s AND p.fecha_devolucion IS NULL",
                         (libro_id, socio_id))
    n_multas, _ = ext.multas_pendientes_socio(conn, socio_id)
    return {"reserva": reserva[0]["estado"] if reserva else None,
            "en_prestamo": bool(prestado), "con_multa": n_multas > 0}


def pedir_libro(conn, libro_id, socio_id, usuario_id):
    """El lector pide un libro en su sede.

    Con ejemplar disponible se le aparta (reserva «lista», queda guardado ``DIAS_RETIRO`` días
    para retirarlo en mostrador); sin ejemplar entra a la cola. Devuelve un dict con el resultado.
    """
    socio = consultar(conn, "SELECT id, sede_id, activo FROM socios WHERE id = %s", (socio_id,))
    if not socio or not socio[0]["activo"]:
        raise ReglaNegocio("Tu ficha de socio no está activa. Consulta en mostrador.")
    sede_id = socio[0]["sede_id"]
    if not consultar(conn, "SELECT 1 AS x FROM libros WHERE id = %s", (libro_id,)):
        raise ReglaNegocio("El libro no existe.")
    n_multas, total = ext.multas_pendientes_socio(conn, socio_id)
    if n_multas:
        raise ReglaNegocio(f"Tienes {n_multas} multa(s) pendiente(s) por S/ {total}. "
                           "Págala en mostrador antes de pedir otro libro.")
    if consultar(conn, "SELECT 1 AS x FROM reservas WHERE libro_id = %s AND socio_id = %s "
                       "AND estado IN ('pendiente','lista')", (libro_id, socio_id)):
        raise ReglaNegocio("Ya tienes una reserva activa de este libro.")
    if consultar(conn, "SELECT 1 AS x FROM prestamos p JOIN ejemplares e ON e.id = p.ejemplar_id "
                       "WHERE e.libro_id = %s AND p.socio_id = %s AND p.fecha_devolucion IS NULL",
                 (libro_id, socio_id)):
        raise ReglaNegocio("Ya tienes este libro en préstamo.")
    activos = consultar(conn, "SELECT COUNT(*) AS n FROM prestamos WHERE socio_id = %s "
                              "AND fecha_devolucion IS NULL", (socio_id,))[0]["n"]
    reservas = consultar(conn, "SELECT COUNT(*) AS n FROM reservas WHERE socio_id = %s "
                               "AND estado IN ('pendiente','lista')", (socio_id,))[0]["n"]
    if activos + reservas >= MAX_PRESTAMOS:
        raise ReglaNegocio(f"Llegaste al máximo de {MAX_PRESTAMOS} libros entre préstamos y "
                           "reservas. Devuelve o cancela uno para pedir otro.")
    if reservas >= ext.MAX_RESERVAS_LIBRO:
        raise ReglaNegocio(f"Ya tienes {ext.MAX_RESERVAS_LIBRO} reservas activas (máximo).")

    ejemplar = consultar(
        conn, "SELECT TOP 1 id, codigo FROM ejemplares WITH (UPDLOCK, HOLDLOCK) "
              "WHERE libro_id = %s AND sede_id = %s AND estado = 'disponible' ORDER BY id",
        (libro_id, sede_id))
    if not ejemplar:
        posicion = ext.reservar_libro(conn, libro_id, socio_id, sede_id, usuario_id)
        return {"resultado": "cola", "posicion": posicion}

    tomados = ejecutar(conn, "UPDATE ejemplares SET estado = 'reservado' "
                             "WHERE id = %s AND estado = 'disponible'", (ejemplar[0]["id"],))
    if tomados != 1:
        conn.rollback()
        raise ReglaNegocio("Otro lector acaba de tomar ese ejemplar. Intenta de nuevo.")
    vence = date.today() + timedelta(days=ext.DIAS_RETIRO)
    ejecutar(conn, "INSERT INTO reservas (libro_id, socio_id, sede_id, estado, ejemplar_id, vence_el) "
                   "VALUES (%s, %s, %s, 'lista', %s, %s)",
             (libro_id, socio_id, sede_id, ejemplar[0]["id"], vence))
    fila = consultar(conn, "SELECT MAX(id) AS id FROM reservas WHERE socio_id = %s", (socio_id,))[0]
    svc.auditar(conn, usuario_id, sede_id, "reserva.apartar", "reserva", fila["id"],
                f"Libro {libro_id}: ejemplar {ejemplar[0]['codigo']} apartado por el lector")
    return {"resultado": "apartado", "codigo": ejemplar[0]["codigo"], "vence": vence}


def cancelar_reserva_propia(conn, reserva_id, socio_id, usuario_id):
    fila = consultar(conn, "SELECT socio_id FROM reservas WHERE id = %s", (reserva_id,))
    if not fila or fila[0]["socio_id"] != socio_id:
        raise ReglaNegocio("Esa reserva no es tuya.")
    ext.cancelar_reserva(conn, reserva_id, usuario_id)


def renovar_propio(conn, prestamo_id, socio_id, usuario_id):
    fila = consultar(conn, "SELECT socio_id FROM prestamos WHERE id = %s", (prestamo_id,))
    if not fila or fila[0]["socio_id"] != socio_id:
        raise ReglaNegocio("Ese préstamo no es tuyo.")
    return ext.renovar(conn, prestamo_id, usuario_id)


# ---------------------------------------------------------------------------
# Roles (alta, edición y baja)
# ---------------------------------------------------------------------------
def _nombre_rol(nombre):
    nombre = " ".join((nombre or "").split())
    if not 3 <= len(nombre) <= 50:
        raise ReglaNegocio("El nombre del rol debe tener entre 3 y 50 caracteres.")
    return nombre


def crear_rol(conn, nombre, descripcion, codigos, actor_id):
    nombre = _nombre_rol(nombre)
    if consultar(conn, "SELECT 1 AS x FROM roles WHERE nombre = %s", (nombre,)):
        raise ReglaNegocio("Ya existe un rol con ese nombre.")
    ejecutar(conn, "INSERT INTO roles (nombre, descripcion) VALUES (%s, %s)",
             (nombre, (descripcion or "").strip()[:200] or None))
    rol_id = consultar(conn, "SELECT id FROM roles WHERE nombre = %s", (nombre,))[0]["id"]
    conn.commit()
    svc.set_permisos_rol(conn, rol_id, codigos, actor_id)
    svc.auditar(conn, actor_id, None, "rol.crear", "rol", rol_id, f"Rol {nombre}")
    return rol_id


def actualizar_rol(conn, rol_id, nombre, descripcion, actor_id):
    actual = consultar(conn, "SELECT nombre FROM roles WHERE id = %s", (rol_id,))
    if not actual:
        raise ReglaNegocio("El rol no existe.")
    nombre = _nombre_rol(nombre)
    if actual[0]["nombre"] in ROLES_SISTEMA and nombre != actual[0]["nombre"]:
        raise ReglaNegocio("Los roles del sistema no se pueden renombrar.")
    if consultar(conn, "SELECT 1 AS x FROM roles WHERE nombre = %s AND id <> %s", (nombre, rol_id)):
        raise ReglaNegocio("Ya existe un rol con ese nombre.")
    ejecutar(conn, "UPDATE roles SET nombre = %s, descripcion = %s WHERE id = %s",
             (nombre, (descripcion or "").strip()[:200] or None, rol_id))
    svc.auditar(conn, actor_id, None, "rol.editar", "rol", rol_id, f"Rol {nombre}")
    conn.commit()


def eliminar_rol(conn, rol_id, actor_id):
    fila = consultar(conn, "SELECT nombre FROM roles WHERE id = %s", (rol_id,))
    if not fila:
        raise ReglaNegocio("El rol no existe.")
    if fila[0]["nombre"] in ROLES_SISTEMA:
        raise ReglaNegocio("Los roles del sistema no se pueden eliminar.")
    usuarios = consultar(conn, "SELECT COUNT(*) AS n FROM usuarios WHERE rol_id = %s", (rol_id,))[0]["n"]
    if usuarios:
        raise ReglaNegocio(f"El rol tiene {usuarios} usuario(s) asignados. Reasígnalos antes de eliminarlo.")
    ejecutar(conn, "DELETE FROM rol_permiso WHERE rol_id = %s", (rol_id,))
    ejecutar(conn, "DELETE FROM roles WHERE id = %s", (rol_id,))
    svc.auditar(conn, actor_id, None, "rol.eliminar", "rol", rol_id, f"Rol {fila[0]['nombre']}")
    conn.commit()


# ---------------------------------------------------------------------------
# Cuentas (alta de lector, edición, clave y baja)
# ---------------------------------------------------------------------------
def _rol_es_lector(conn, rol_id):
    return bool(consultar(
        conn, "SELECT 1 AS x FROM rol_permiso rp JOIN permisos p ON p.id = rp.permiso_id "
              "WHERE rp.rol_id = %s AND p.codigo = %s", (rol_id, PERMISO_LECTOR)))


def _validar_socio(conn, rol_id, socio_id, usuario_id=None):
    """Un rol con portal de lector exige un socio libre; los demás roles no llevan socio."""
    if not _rol_es_lector(conn, rol_id):
        return None
    if not socio_id:
        raise ReglaNegocio("Un usuario con portal de lector debe estar ligado a un socio.")
    socio = consultar(conn, "SELECT id, sede_id FROM socios WHERE id = %s AND activo = 1", (socio_id,))
    if not socio:
        raise ReglaNegocio("El socio no existe o está inactivo.")
    if consultar(conn, "SELECT 1 AS x FROM usuarios WHERE socio_id = %s AND id <> %s",
                 (socio_id, usuario_id or 0)):
        raise ReglaNegocio("Ese socio ya tiene una cuenta.")
    return socio[0]


def crear_cuenta(conn, usuario, nombre, clave, rol_id, sedes_ids, socio_id, actor_id):
    """Crea una cuenta (personal o lector). Un lector toma la sede de su socio."""
    socio = _validar_socio(conn, rol_id, socio_id)
    if socio:
        sedes_ids = [socio["sede_id"]]
    nuevo = svc.crear_usuario(conn, usuario, nombre, clave, rol_id, sedes_ids, actor_id)
    if socio:
        ejecutar(conn, "UPDATE usuarios SET socio_id = %s WHERE id = %s", (socio["id"], nuevo))
        conn.commit()
    return nuevo


def editar_cuenta(conn, usuario_id, nombre, rol_id, sedes_ids, socio_id, actor_id):
    socio = _validar_socio(conn, rol_id, socio_id, usuario_id)
    nombre = (nombre or "").strip()
    if not nombre:
        raise ReglaNegocio("El nombre es obligatorio.")
    if socio:
        sedes_ids = [socio["sede_id"]]
    activo = consultar(conn, "SELECT activo FROM usuarios WHERE id = %s", (usuario_id,))
    if not activo:
        raise ReglaNegocio("El usuario no existe.")
    if es_ultimo_administrador(conn, usuario_id) and not consultar(
            conn, "SELECT 1 AS x FROM rol_permiso rp JOIN permisos p ON p.id = rp.permiso_id "
                  "WHERE rp.rol_id = %s AND p.codigo = 'usuario.admin'", (rol_id,)):
        raise ReglaNegocio("Es el único administrador activo: no se le puede cambiar a un rol sin administración.")
    svc.actualizar_usuario(conn, usuario_id, nombre, rol_id, sedes_ids, activo[0]["activo"], actor_id)
    ejecutar(conn, "UPDATE usuarios SET socio_id = %s WHERE id = %s",
             (socio["id"] if socio else None, usuario_id))
    conn.commit()


def restablecer_clave(conn, usuario_id, clave, actor_id):
    if len(clave or "") < 8:
        raise ReglaNegocio("La clave debe tener al menos 8 caracteres.")
    fila = consultar(conn, "SELECT usuario FROM usuarios WHERE id = %s", (usuario_id,))
    if not fila:
        raise ReglaNegocio("El usuario no existe.")
    ejecutar(conn, "UPDATE usuarios SET clave_hash = %s WHERE id = %s",
             (generate_password_hash(clave), usuario_id))
    svc.auditar(conn, actor_id, None, "usuario.clave", "usuario", usuario_id,
                f"Clave restablecida por el administrador: {fila[0]['usuario']}")
    conn.commit()


def eliminar_usuario(conn, usuario_id, actor_id):
    """Borra la cuenta. Si ya tiene historial (auditoría, préstamos) no se puede: se desactiva."""
    fila = consultar(conn, "SELECT usuario FROM usuarios WHERE id = %s", (usuario_id,))
    if not fila:
        raise ReglaNegocio("El usuario no existe.")
    if es_ultimo_administrador(conn, usuario_id):
        raise ReglaNegocio("Es el único administrador activo: no se puede eliminar.")
    try:
        ejecutar(conn, "DELETE FROM usuario_sede WHERE usuario_id = %s", (usuario_id,))
        ejecutar(conn, "DELETE FROM usuarios WHERE id = %s", (usuario_id,))
        conn.commit()
    except Exception as error:  # noqa: BLE001
        conn.rollback()
        if "REFERENCE" in str(error).upper() or "FOREIGN" in str(error).upper():
            ejecutar(conn, "UPDATE usuarios SET activo = 0 WHERE id = %s", (usuario_id,))
            conn.commit()
            raise ReglaNegocio("La cuenta tiene historial y no se puede borrar: quedó desactivada.") from error
        raise
    svc.auditar(conn, actor_id, None, "usuario.eliminar", "usuario", usuario_id, fila[0]["usuario"])


def es_ultimo_administrador(conn, usuario_id):
    """True si la cuenta es la única activa que puede administrar usuarios (no se debe quitar)."""
    admins = consultar(
        conn, "SELECT DISTINCT u.id FROM usuarios u JOIN rol_permiso rp ON rp.rol_id = u.rol_id "
              "JOIN permisos p ON p.id = rp.permiso_id WHERE p.codigo = 'usuario.admin' AND u.activo = 1")
    ids = {a["id"] for a in admins}
    return ids == {usuario_id}
