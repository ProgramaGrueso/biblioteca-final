"""Reglas de acceso: portal del lector, roles y cuentas.

Misma convención que `servicios.py`: todas reciben una conexión pymssql como primer
argumento, devuelven filas como `dict` y levantan `ReglaNegocio` con un mensaje en español.
"""
from datetime import date, timedelta

from app import servicios as svc
from app import servicios_ext as ext
from app.db import consultar, ejecutar
from app.servicios import ReglaNegocio

# Roles que trae el sistema: no se pueden borrar ni renombrar (sí cambiar sus permisos).
ROLES_SISTEMA = ("Administrador", "Encargado de sede", "Bibliotecario", "Consulta", "Lector")
PERMISO_LECTOR = "mi.cuenta"
MAX_PRESTAMOS = ext.MAX_PRESTAMOS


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
        "cupo_prestamos": max(0, MAX_PRESTAMOS - len(activos) - len(reservas)),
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


def _codigo_rol(codigo, conn=None, rol_id=None):
    codigo = (codigo or "").strip().upper()
    if not 3 <= len(codigo) <= 20 or not all(c.isalnum() or c in "_-" for c in codigo):
        raise ReglaNegocio("El código del rol debe tener entre 3 y 20 caracteres: letras, números, guion o guion bajo.")
    if conn and consultar(conn, "SELECT 1 AS x FROM roles WHERE codigo = %s AND id <> %s",
                          (codigo, rol_id or 0)):
        raise ReglaNegocio("Ya existe un rol con ese código.")
    return codigo


def crear_rol(conn, codigo, nombre, descripcion, codigos, actor_id):
    """Alta de rol. Código único (ROL_XX), nombre único, permisos validados y auditoría."""
    nombre = _nombre_rol(nombre)
    codigo = _codigo_rol(codigo, conn) if (codigo or "").strip() else _codigo_sugerido(conn)
    if consultar(conn, "SELECT 1 AS x FROM roles WHERE nombre = %s", (nombre,)):
        raise ReglaNegocio("Ya existe un rol con ese nombre.")
    desconocidos = set(codigos or []) - {p["codigo"] for p in consultar(conn, "SELECT codigo FROM permisos")}
    if desconocidos:
        raise ReglaNegocio(f"Permisos inexistentes: {', '.join(sorted(desconocidos))}.")
    ejecutar(conn, "INSERT INTO roles (codigo, nombre, descripcion, activo) VALUES (%s, %s, %s, 1)",
             (codigo, nombre, (descripcion or "").strip()[:200] or None))
    rol_id = consultar(conn, "SELECT id FROM roles WHERE codigo = %s", (codigo,))[0]["id"]
    conn.commit()
    svc.set_permisos_rol(conn, rol_id, codigos or [], actor_id)
    svc.auditar(conn, actor_id, None, "rol.crear", "rol", rol_id, f"Rol {codigo} {nombre}")
    return rol_id


def _codigo_sugerido(conn):
    n = consultar(conn, "SELECT COUNT(*) AS n FROM roles")[0]["n"] + 1
    while consultar(conn, "SELECT 1 AS x FROM roles WHERE codigo = %s", (f"ROL_{n:02d}",)):
        n += 1
    return f"ROL_{n:02d}"


def actualizar_rol(conn, rol_id, codigo, nombre, descripcion, actor_id):
    actual = consultar(conn, "SELECT codigo, nombre FROM roles WHERE id = %s", (rol_id,))
    if not actual:
        raise ReglaNegocio("El rol no existe.")
    sistema = actual[0]["nombre"] in ROLES_SISTEMA
    nombre = _nombre_rol(nombre)
    codigo = _codigo_rol(codigo or actual[0]["codigo"], conn, rol_id)
    if sistema and (nombre != actual[0]["nombre"] or codigo != actual[0]["codigo"]):
        raise ReglaNegocio("Los roles del sistema no se pueden renombrar ni cambiar de código.")
    if consultar(conn, "SELECT 1 AS x FROM roles WHERE nombre = %s AND id <> %s", (nombre, rol_id)):
        raise ReglaNegocio("Ya existe un rol con ese nombre.")
    ejecutar(conn, "UPDATE roles SET codigo = %s, nombre = %s, descripcion = %s WHERE id = %s",
             (codigo, nombre, (descripcion or "").strip()[:200] or None, rol_id))
    svc.auditar(conn, actor_id, None, "rol.editar", "rol", rol_id, f"Rol {codigo} {nombre}")
    conn.commit()


def cambiar_estado_rol(conn, rol_id, activo, actor_id):
    """Activa o inactiva un rol (A/I). No se borra: la historia y la auditoría se conservan."""
    fila = consultar(conn, "SELECT codigo, nombre, activo FROM roles WHERE id = %s", (rol_id,))
    if not fila:
        raise ReglaNegocio("El rol no existe.")
    rol = fila[0]
    if rol["nombre"] in ROLES_SISTEMA and not activo:
        raise ReglaNegocio("Los roles del sistema no se pueden inactivar.")
    if not activo:
        activos = consultar(conn, "SELECT COUNT(*) AS n FROM usuarios WHERE rol_id = %s AND activo = 1",
                            (rol_id,))[0]["n"]
        if activos:
            raise ReglaNegocio(f"El rol tiene {activos} cuenta(s) activas: reasígnalas o desactívalas antes.")
    ejecutar(conn, "UPDATE roles SET activo = %s WHERE id = %s", (1 if activo else 0, rol_id))
    svc.auditar(conn, actor_id, None, "rol.activar" if activo else "rol.inactivar", "rol", rol_id,
                f"Rol {rol['codigo']} {rol['nombre']}")
    conn.commit()


# ---------------------------------------------------------------------------
# Cuentas (alta de lector, edición, clave y baja)
# ---------------------------------------------------------------------------
def _rol_es_lector(conn, rol_id):
    return bool(consultar(
        conn, "SELECT 1 AS x FROM rol_permiso rp JOIN permisos p ON p.id = rp.permiso_id "
              "WHERE rp.rol_id = %s AND p.codigo = %s", (rol_id, PERMISO_LECTOR)))


def _validar_rol_activo(conn, rol_id):
    fila = consultar(conn, "SELECT nombre, activo FROM roles WHERE id = %s", (rol_id,))
    if not fila:
        raise ReglaNegocio("El rol seleccionado no existe.")
    if not fila[0]["activo"]:
        raise ReglaNegocio("Ese rol está inactivo: elige uno activo.")
    return fila[0]["nombre"]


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
    _validar_rol_activo(conn, rol_id)
    socio = _validar_socio(conn, rol_id, socio_id)
    if socio:
        sedes_ids = [socio["sede_id"]]
    nuevo = svc.crear_usuario(conn, usuario, nombre, clave, rol_id, sedes_ids, actor_id)
    if socio:
        ejecutar(conn, "UPDATE usuarios SET socio_id = %s WHERE id = %s", (socio["id"], nuevo))
        conn.commit()
    return nuevo


def editar_cuenta(conn, usuario_id, nombre, rol_id, sedes_ids, socio_id, actor_id):
    _validar_rol_activo(conn, rol_id)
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


def desactivar_usuario(conn, usuario_id, actor_id):
    """SIGECQ: una cuenta no se borra, se inactiva (A/I) conservando su historia y auditoría."""
    fila = consultar(conn, "SELECT usuario, activo FROM usuarios WHERE id = %s", (usuario_id,))
    if not fila:
        raise ReglaNegocio("El usuario no existe.")
    if not fila[0]["activo"]:
        raise ReglaNegocio("La cuenta ya está desactivada.")
    if es_ultimo_administrador(conn, usuario_id):
        raise ReglaNegocio("Es el único administrador activo: no se puede desactivar.")
    ejecutar(conn, "UPDATE usuarios SET activo = 0 WHERE id = %s", (usuario_id,))
    svc.auditar(conn, actor_id, None, "usuario.desactivar", "usuario", usuario_id, fila[0]["usuario"])
    conn.commit()


def es_ultimo_administrador(conn, usuario_id):
    """True si la cuenta es la única activa que puede administrar usuarios (no se debe quitar)."""
    admins = consultar(
        conn, "SELECT DISTINCT u.id FROM usuarios u JOIN rol_permiso rp ON rp.rol_id = u.rol_id "
              "JOIN permisos p ON p.id = rp.permiso_id WHERE p.codigo = 'usuario.admin' AND u.activo = 1")
    return {a["id"] for a in admins} == {usuario_id}


# ---------------------------------------------------------------------------
# Lectura con filtros y baja definitiva (CRUD completo del administrador)
# ---------------------------------------------------------------------------
# Tablas que guardan historia de un usuario: si alguna lo cita, solo se puede inactivar.
_HISTORIA_USUARIO = ("prestamos", "auditoria", "reservas_recurso")


def buscar_usuarios(conn, texto="", rol_id=None, sede_id=None, estado=""):
    """Lista cuentas filtradas por texto (usuario o nombre), rol, sede y estado (activo/inactivo).

    Cada fila trae `borrable`: 1 si no tiene historia y puede eliminarse definitivamente.
    """
    filtros, params = [], []
    texto = (texto or "").strip()
    if texto:
        filtros.append("(u.usuario LIKE %s OR u.nombre LIKE %s)")
        params += [f"%{texto}%"] * 2
    if rol_id:
        filtros.append("u.rol_id = %s")
        params.append(rol_id)
    if sede_id:
        filtros.append("EXISTS (SELECT 1 FROM usuario_sede x WHERE x.usuario_id = u.id AND x.sede_id = %s)")
        params.append(sede_id)
    if estado in ("activo", "inactivo"):
        filtros.append("u.activo = %s")
        params.append(1 if estado == "activo" else 0)
    sin_historia = " AND ".join(f"NOT EXISTS (SELECT 1 FROM {t} h WHERE h.usuario_id = u.id)"
                                for t in _HISTORIA_USUARIO)
    donde = f"WHERE {' AND '.join(filtros)} " if filtros else ""
    return consultar(
        conn,
        "SELECT u.id, u.usuario, u.nombre, u.activo, u.socio_id, r.id AS rol_id, r.nombre AS rol, "
        " (SELECT STRING_AGG(s.nombre, ', ') FROM usuario_sede us "
        "  JOIN sedes s ON s.id = us.sede_id WHERE us.usuario_id = u.id) AS sedes, "
        " (SELECT STRING_AGG(CAST(us.sede_id AS VARCHAR(10)), ',') FROM usuario_sede us "
        "  WHERE us.usuario_id = u.id) AS sedes_ids, "
        f" CASE WHEN {sin_historia} THEN 1 ELSE 0 END AS borrable "
        f"FROM usuarios u JOIN roles r ON r.id = u.rol_id {donde}ORDER BY u.usuario",
        tuple(params))


def eliminar_usuario(conn, usuario_id, actor_id):
    """Borra definitivamente una cuenta sin historia (nunca usada). Con historia solo se inactiva."""
    fila = consultar(conn, "SELECT usuario FROM usuarios WHERE id = %s", (usuario_id,))
    if not fila:
        raise ReglaNegocio("El usuario no existe.")
    if usuario_id == actor_id:
        raise ReglaNegocio("No puedes eliminar tu propia cuenta.")
    if es_ultimo_administrador(conn, usuario_id):
        raise ReglaNegocio("Es el único administrador activo: no se puede eliminar.")
    for tabla in _HISTORIA_USUARIO:
        if consultar(conn, f"SELECT TOP 1 1 AS x FROM {tabla} WHERE usuario_id = %s", (usuario_id,)):
            raise ReglaNegocio("La cuenta tiene historia (sesiones, préstamos o reservas): "
                               "no se borra, desactívala para conservar la auditoría.")
    ejecutar(conn, "DELETE FROM usuario_sede WHERE usuario_id = %s", (usuario_id,))
    ejecutar(conn, "DELETE FROM usuarios WHERE id = %s", (usuario_id,))
    svc.auditar(conn, actor_id, None, "usuario.eliminar", "usuario", usuario_id, fila[0]["usuario"])
    conn.commit()


def eliminar_rol(conn, rol_id, actor_id):
    """Borra definitivamente un rol propio sin cuentas. Los roles del sistema no se tocan."""
    fila = consultar(conn, "SELECT codigo, nombre FROM roles WHERE id = %s", (rol_id,))
    if not fila:
        raise ReglaNegocio("El rol no existe.")
    rol = fila[0]
    if rol["nombre"] in ROLES_SISTEMA:
        raise ReglaNegocio("Los roles del sistema no se pueden eliminar.")
    cuentas = consultar(conn, "SELECT COUNT(*) AS n FROM usuarios WHERE rol_id = %s", (rol_id,))[0]["n"]
    if cuentas:
        raise ReglaNegocio(f"El rol tiene {cuentas} cuenta(s): reasígnalas o elimínalas antes.")
    ejecutar(conn, "DELETE FROM rol_permiso WHERE rol_id = %s", (rol_id,))
    ejecutar(conn, "DELETE FROM roles WHERE id = %s", (rol_id,))
    svc.auditar(conn, actor_id, None, "rol.eliminar", "rol", rol_id, f"Rol {rol['codigo']} {rol['nombre']}")
    conn.commit()
