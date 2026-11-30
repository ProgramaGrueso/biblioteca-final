"""Servicios de la biblioteca: reglas de negocio sobre SQL Server.

Contrato que consumen la web (agente C) y otros módulos: todas las funciones
reciben una conexión pymssql (`conn`) como primer argumento, trabajan con
parámetros `%s`, devuelven filas como `dict` y levantan `ReglaNegocio` con un
mensaje claro en español cuando se rompe una regla del negocio.

El préstamo y la devolución se hacen con los procedimientos almacenados
`dbo.usp_Prestamo_Registrar` y `dbo.usp_Prestamo_Devolver` (db/procedimientos.sql),
que bloquean el ejemplar para evitar préstamos dobles y auditan en la misma
transacción.
"""
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import consultar, ejecutar


class ReglaNegocio(Exception):
    """Error de negocio: el mensaje se puede mostrar tal cual al usuario."""


# Mensajes fijos de los errores lanzados con THROW en los procedimientos.
_MENSAJES_PROC = {
    50001: "El socio no existe o está inactivo.",
    50002: "El ejemplar no existe.",
    50003: "El ejemplar no pertenece a la sede seleccionada.",
    50004: "El ejemplar no está disponible: ya fue prestado o está reservado.",
    50005: "El socio alcanzó el límite de 3 préstamos activos.",
    50010: "El préstamo no existe.",
    50011: "El préstamo ya fue devuelto.",
}


def _mensaje_error(error):
    """Convierte una excepción de pymssql en un mensaje de negocio."""
    args = getattr(error, "args", ())
    codigo = args[0] if args else None
    if isinstance(codigo, int) and codigo in _MENSAJES_PROC:
        return _MENSAJES_PROC[codigo]
    if len(args) > 1:
        mensaje = args[1]
        if isinstance(mensaje, bytes):
            mensaje = mensaje.decode("utf-8", "ignore")
        if mensaje:
            return str(mensaje).strip()
    return f"No se pudo completar la operación: {error}"


def _ejecutar_proc(conn, sql, params):
    """Ejecuta un procedimiento y devuelve su primera fila (o None)."""
    cur = conn.cursor(as_dict=True)
    try:
        cur.execute(sql, params)
        fila = cur.fetchone() if cur.description else None
        conn.commit()
        return fila
    except Exception as error:  # noqa: BLE001  (traducimos cualquier error del motor)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise ReglaNegocio(_mensaje_error(error)) from error
    finally:
        cur.close()


def _auditar(conn, usuario_id, sede_id, accion, entidad=None, entidad_id=None,
             detalle=None):
    """Inserta una fila de auditoría sin hacer commit (uso interno)."""
    ejecutar(
        conn,
        "INSERT INTO auditoria (usuario_id, sede_id, accion, entidad, entidad_id, detalle) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (usuario_id, sede_id, accion, entidad, entidad_id,
         (detalle or "")[:500] if detalle else None),
    )


# ---------------------------------------------------------------------------
# Sesión y seguridad
# ---------------------------------------------------------------------------
def verificar_login(conn, usuario, clave):
    """Valida usuario/clave y devuelve sus datos, permisos y sedes. Audita el intento."""
    filas = consultar(
        conn,
        "SELECT u.id, u.usuario, u.nombre, u.clave_hash, u.rol_id, u.activo, u.socio_id, "
        "r.nombre AS rol FROM usuarios u JOIN roles r ON r.id = u.rol_id "
        "WHERE u.usuario = %s",
        (usuario,),
    )
    fila = filas[0] if filas else None
    if not fila or not fila["activo"] or not check_password_hash(fila["clave_hash"], clave):
        _auditar(conn, fila["id"] if fila else None, None, "login.fallido",
                 "usuario", fila["id"] if fila else None,
                 f"Intento de inicio de sesión fallido: {usuario}")
        conn.commit()
        return None

    permisos = {
        p["codigo"] for p in consultar(
            conn,
            "SELECT p.codigo FROM permisos p "
            "JOIN rol_permiso rp ON rp.permiso_id = p.id "
            "WHERE rp.rol_id = %s ORDER BY p.codigo",
            (fila["rol_id"],),
        )
    }
    sedes = consultar(
        conn,
        "SELECT s.id, s.nombre FROM sedes s "
        "JOIN usuario_sede us ON us.sede_id = s.id "
        "WHERE us.usuario_id = %s AND s.activa = 1 ORDER BY s.nombre",
        (fila["id"],),
    )
    _auditar(conn, fila["id"], None, "login.ok", "usuario", fila["id"],
             f"Inicio de sesión de {fila['usuario']}")
    conn.commit()
    return {
        "id": fila["id"],
        "usuario": fila["usuario"],
        "nombre": fila["nombre"],
        "rol": fila["rol"],
        "rol_id": fila["rol_id"],
        "socio_id": fila["socio_id"],
        "permisos": permisos,
        "sedes": sedes,
    }


# ---------------------------------------------------------------------------
# Préstamos
# ---------------------------------------------------------------------------
def registrar_prestamo(conn, ejemplar_id, socio_id, usuario_id, sede_id):
    """Registra un préstamo (plazo 7 días) vía procedimiento almacenado. Devuelve su id."""
    fila = _ejecutar_proc(
        conn,
        "EXEC dbo.usp_Prestamo_Registrar %s, %s, %s, %s",
        (ejemplar_id, socio_id, usuario_id, sede_id),
    )
    if not fila:
        raise ReglaNegocio("No se pudo registrar el préstamo.")
    return int(fila["prestamo_id"])


def registrar_devolucion(conn, prestamo_id, usuario_id):
    """Registra la devolución de un préstamo vía procedimiento almacenado."""
    _ejecutar_proc(
        conn,
        "EXEC dbo.usp_Prestamo_Devolver %s, %s",
        (prestamo_id, usuario_id),
    )


def prestamos_activos(conn, sede_id=None, solo_vencidos=False):
    """Préstamos sin devolver (opcionalmente de una sede y/o ya vencidos)."""
    condiciones = ["p.fecha_devolucion IS NULL"]
    params = []
    if sede_id is not None:
        condiciones.append("p.sede_id = %s")
        params.append(sede_id)
    if solo_vencidos:
        condiciones.append("p.fecha_vencimiento < CAST(GETDATE() AS DATE)")

    filas = consultar(
        conn,
        "SELECT p.id, p.ejemplar_id, e.codigo, l.id AS libro_id, l.titulo, "
        "s.id AS socio_id, s.nombre AS socio, s.dni, s.carrera, "
        "sd.id AS sede_id, sd.nombre AS sede, "
        "p.fecha_prestamo, p.fecha_vencimiento, "
        "DATEDIFF(day, p.fecha_vencimiento, CAST(GETDATE() AS DATE)) AS dias_atraso "
        "FROM prestamos p "
        "JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id "
        "JOIN socios s ON s.id = p.socio_id "
        "JOIN sedes sd ON sd.id = p.sede_id "
        f"WHERE {' AND '.join(condiciones)} "
        "ORDER BY p.fecha_vencimiento, p.id",
        tuple(params),
    )
    for fila in filas:
        fila["dias_atraso"] = max(0, fila["dias_atraso"] or 0)
        fila["vencido"] = fila["dias_atraso"] > 0
    return filas


def ejemplares_de_libro(conn, libro_id, sede_id=None):
    """Ejemplares de un libro con su sede y estado (opcionalmente de una sede)."""
    filtro = " AND e.sede_id = %s" if sede_id is not None else ""
    params = (libro_id, sede_id) if sede_id is not None else (libro_id,)
    return consultar(
        conn,
        "SELECT e.id, e.codigo, e.estado, s.id AS sede_id, s.nombre AS sede, "
        "CASE WHEN p.id IS NULL THEN 0 ELSE 1 END AS en_prestamo "
        "FROM ejemplares e "
        "JOIN sedes s ON s.id = e.sede_id "
        "LEFT JOIN prestamos p ON p.ejemplar_id = e.id AND p.fecha_devolucion IS NULL "
        f"WHERE e.libro_id = %s{filtro} "
        "ORDER BY s.nombre, e.codigo",
        params,
    )


# ---------------------------------------------------------------------------
# Catálogo y consultas
# ---------------------------------------------------------------------------
def buscar_libros(conn, texto="", sede_id=None, area=None, limite=50, offset=0):
    """Busca libros por título, autor o materias; incluye cuántos ejemplares hay disponibles."""
    patron = f"%{(texto or '').strip()}%"
    limite = max(1, min(int(limite), 200))
    offset = max(0, int(offset))
    return consultar(
        conn,
        "SELECT l.id, l.titulo, l.subtitulo, l.autores, l.anio_primera_edicion, "
        "l.editorial, l.isbn, l.idioma, l.materias, l.paginas, l.portada_url, l.area, "
        "(SELECT COUNT(*) FROM ejemplares e WHERE e.libro_id = l.id) AS ejemplares, "
        "(SELECT COUNT(*) FROM ejemplares e WHERE e.libro_id = l.id "
        "   AND e.estado = 'disponible' AND (%s IS NULL OR e.sede_id = %s)) AS disponibles "
        "FROM libros l "
        "WHERE (l.titulo LIKE %s OR ISNULL(l.autores, '') LIKE %s "
        "       OR ISNULL(l.materias, '') LIKE %s) "
        "  AND (%s IS NULL OR l.area = %s) "
        "ORDER BY l.titulo "
        "OFFSET %s ROWS FETCH NEXT %s ROWS ONLY",
        (sede_id, sede_id, patron, patron, patron, area, area, offset, limite),
    )


def resumen_sede(conn, sede_id=None):
    """Indicadores de una sede (o de todo el sistema si sede_id es None)."""
    filtro = " WHERE sede_id = %s" if sede_id is not None else ""
    params = (sede_id,) if sede_id is not None else ()

    catalogo = consultar(
        conn,
        "SELECT COUNT(DISTINCT libro_id) AS libros, COUNT(*) AS ejemplares, "
        "ISNULL(SUM(CASE WHEN estado = 'disponible' THEN 1 ELSE 0 END), 0) AS disponibles, "
        "ISNULL(SUM(CASE WHEN estado = 'prestado' THEN 1 ELSE 0 END), 0) AS prestados "
        f"FROM ejemplares{filtro}",
        params,
    )[0]
    socios = consultar(
        conn,
        "SELECT COUNT(*) AS n FROM socios WHERE activo = 1"
        + (" AND sede_id = %s" if sede_id is not None else ""),
        params,
    )[0]["n"]
    prestamos = consultar(
        conn,
        "SELECT COUNT(*) AS activos, "
        "ISNULL(SUM(CASE WHEN fecha_vencimiento < CAST(GETDATE() AS DATE) THEN 1 ELSE 0 END), 0) AS vencidos "
        "FROM prestamos WHERE fecha_devolucion IS NULL"
        + (" AND sede_id = %s" if sede_id is not None else ""),
        params,
    )[0]

    return {
        "libros": catalogo["libros"],
        "ejemplares": catalogo["ejemplares"],
        "disponibles": catalogo["disponibles"],
        "prestados": catalogo["prestados"],
        "socios": socios,
        "prestamos_activos": prestamos["activos"],
        "vencidos": prestamos["vencidos"],
    }


def auditar(conn, usuario_id, sede_id, accion, entidad=None, entidad_id=None,
            detalle=None, confirmar=True):
    """Registra una acción en la tabla de auditoría.

    Con confirmar=False la fila queda en la transacción abierta del llamador: se confirma o se
    revierte junto con la acción auditada (sin auditoría no hay acción).
    """
    _auditar(conn, usuario_id, sede_id, accion, entidad, entidad_id, detalle)
    if confirmar:
        conn.commit()


# ---------------------------------------------------------------------------
# Administración
# ---------------------------------------------------------------------------
def crear_usuario(conn, usuario, nombre, clave, rol_id, sedes_ids, actor_id):
    """Crea un usuario del personal con su rol y sedes. Devuelve el id."""
    usuario = (usuario or "").strip()
    nombre = (nombre or "").strip()
    if not usuario or not nombre or not clave:
        raise ReglaNegocio("Usuario, nombre y clave son obligatorios.")
    if len(clave) < 8:
        raise ReglaNegocio("La clave debe tener al menos 8 caracteres.")
    if not consultar(conn, "SELECT 1 AS ok FROM roles WHERE id = %s", (rol_id,)):
        raise ReglaNegocio("El rol seleccionado no existe.")
    sedes_ids = list(dict.fromkeys(sedes_ids or []))
    if not sedes_ids:
        raise ReglaNegocio("Debe asignar al menos una sede al usuario.")

    cur = conn.cursor(as_dict=True)
    try:
        existentes = consultar(
            conn, "SELECT id FROM sedes WHERE id IN ("
                  + ",".join(["%s"] * len(sedes_ids)) + ")", tuple(sedes_ids)
        )
        if len(existentes) != len(sedes_ids):
            raise ReglaNegocio("Alguna de las sedes seleccionadas no existe.")

        cur.execute(
            "INSERT INTO usuarios (usuario, nombre, clave_hash, rol_id) "
            "OUTPUT INSERTED.id VALUES (%s, %s, %s, %s)",
            (usuario, nombre, generate_password_hash(clave), rol_id),
        )
        nuevo_id = cur.fetchone()["id"]
        cur.executemany(
            "INSERT INTO usuario_sede (usuario_id, sede_id) VALUES (%s, %s)",
            [(nuevo_id, s) for s in sedes_ids],
        )
        _auditar(conn, actor_id, None, "usuario.crear", "usuario", nuevo_id,
                 f"Alta del usuario {usuario} (rol {rol_id})")
        conn.commit()
    except ReglaNegocio:
        conn.rollback()
        raise
    except Exception as error:  # noqa: BLE001
        conn.rollback()
        if "UNIQUE" in str(error).upper() or "duplicate" in str(error).lower():
            raise ReglaNegocio("Ya existe un usuario con ese nombre de usuario.") from error
        raise ReglaNegocio(_mensaje_error(error)) from error
    finally:
        cur.close()
    return nuevo_id


def cambiar_rol(conn, usuario_id, rol_id, actor_id):
    """Cambia el rol de un usuario y lo audita."""
    filas = consultar(
        conn,
        "SELECT u.usuario, r.nombre AS rol FROM usuarios u "
        "JOIN roles r ON r.id = u.rol_id WHERE u.id = %s",
        (usuario_id,),
    )
    if not filas:
        raise ReglaNegocio("El usuario no existe.")
    nuevo = consultar(conn, "SELECT nombre FROM roles WHERE id = %s", (rol_id,))
    if not nuevo:
        raise ReglaNegocio("El rol seleccionado no existe.")

    ejecutar(conn, "UPDATE usuarios SET rol_id = %s WHERE id = %s", (rol_id, usuario_id))
    _auditar(conn, actor_id, None, "rol.cambiar", "usuario", usuario_id,
             f"{filas[0]['usuario']}: rol {filas[0]['rol']} -> {nuevo[0]['nombre']}")
    conn.commit()


def actualizar_usuario(conn, usuario_id, nombre, rol_id, sedes_ids, activo, actor_id):
    """Actualiza nombre, rol, estado y sedes de un usuario (con auditoría)."""
    if not consultar(conn, "SELECT 1 AS ok FROM usuarios WHERE id = %s", (usuario_id,)):
        raise ReglaNegocio("El usuario no existe.")
    if not consultar(conn, "SELECT 1 AS ok FROM roles WHERE id = %s", (rol_id,)):
        raise ReglaNegocio("El rol seleccionado no existe.")
    sedes_ids = list(dict.fromkeys(sedes_ids or []))
    if not sedes_ids:
        raise ReglaNegocio("Debe asignar al menos una sede al usuario.")

    existentes = consultar(
        conn, "SELECT id FROM sedes WHERE id IN ("
              + ",".join(["%s"] * len(sedes_ids)) + ")", tuple(sedes_ids)
    )
    if len(existentes) != len(sedes_ids):
        raise ReglaNegocio("Alguna de las sedes seleccionadas no existe.")

    ejecutar(
        conn,
        "UPDATE usuarios SET nombre = %s, rol_id = %s, activo = %s WHERE id = %s",
        (nombre, rol_id, 1 if activo else 0, usuario_id),
    )
    ejecutar(conn, "DELETE FROM usuario_sede WHERE usuario_id = %s", (usuario_id,))
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO usuario_sede (usuario_id, sede_id) VALUES (%s, %s)",
        [(usuario_id, s) for s in sedes_ids],
    )
    cur.close()
    _auditar(conn, actor_id, None, "usuario.editar", "usuario", usuario_id,
             f"Datos actualizados: rol {rol_id}, {len(sedes_ids)} sedes, activo={bool(activo)}")
    conn.commit()


def cambiar_estado_usuario(conn, usuario_id, activo, actor_id):
    """Activa o desactiva la cuenta de un usuario."""
    if not consultar(conn, "SELECT 1 AS ok FROM usuarios WHERE id = %s", (usuario_id,)):
        raise ReglaNegocio("El usuario no existe.")
    ejecutar(
        conn, "UPDATE usuarios SET activo = %s WHERE id = %s",
        (1 if activo else 0, usuario_id),
    )
    _auditar(conn, actor_id, None, "usuario.estado", "usuario", usuario_id,
             "Activado" if activo else "Desactivado")
    conn.commit()


def crear_socio(conn, codigo, nombre, dni, correo, carrera, tipo, sede_id, actor_id):
    """Da de alta un socio (estudiante o docente). Devuelve su id."""
    if tipo not in ("estudiante", "docente"):
        raise ReglaNegocio("El tipo de socio debe ser 'estudiante' o 'docente'.")
    if not consultar(conn, "SELECT 1 AS ok FROM sedes WHERE id = %s", (sede_id,)):
        raise ReglaNegocio("La sede seleccionada no existe.")
    cur = conn.cursor(as_dict=True)
    try:
        cur.execute(
            "INSERT INTO socios (codigo, nombre, dni, correo, carrera, tipo, sede_id) "
            "OUTPUT INSERTED.id VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (codigo, nombre, dni, correo, carrera, tipo, sede_id),
        )
        socio_id = cur.fetchone()["id"]
        _auditar(conn, actor_id, sede_id, "socio.crear", "socio", socio_id,
                 f"Alta del socio {nombre} ({codigo})")
        conn.commit()
    except Exception as error:  # noqa: BLE001
        conn.rollback()
        if "UNIQUE" in str(error).upper():
            raise ReglaNegocio("Ya existe un socio con ese código o DNI.") from error
        raise ReglaNegocio(_mensaje_error(error)) from error
    finally:
        cur.close()
    return socio_id


def actualizar_socio(conn, socio_id, nombre, correo, carrera, tipo, sede_id, activo,
                     actor_id):
    """Actualiza los datos de un socio."""
    if not consultar(conn, "SELECT 1 AS ok FROM socios WHERE id = %s", (socio_id,)):
        raise ReglaNegocio("El socio no existe.")
    if tipo not in ("estudiante", "docente"):
        raise ReglaNegocio("El tipo de socio debe ser 'estudiante' o 'docente'.")
    if not consultar(conn, "SELECT 1 AS ok FROM sedes WHERE id = %s", (sede_id,)):
        raise ReglaNegocio("La sede seleccionada no existe.")
    ejecutar(
        conn,
        "UPDATE socios SET nombre = %s, correo = %s, carrera = %s, tipo = %s, "
        "sede_id = %s, activo = %s WHERE id = %s",
        (nombre, correo, carrera, tipo, sede_id, 1 if activo else 0, socio_id),
    )
    _auditar(conn, actor_id, sede_id, "socio.editar", "socio", socio_id,
             f"Datos actualizados del socio {nombre}")
    conn.commit()


def listar_auditoria(conn, usuario_id=None, accion=None, desde=None, hasta=None,
                     limite=200):
    """Últimos movimientos de auditoría, con filtros opcionales."""
    condiciones, params = [], []
    if usuario_id is not None:
        condiciones.append("a.usuario_id = %s")
        params.append(usuario_id)
    if accion:
        condiciones.append("a.accion = %s")
        params.append(accion)
    if desde:
        condiciones.append("a.creado_en >= %s")
        params.append(desde)
    if hasta:
        condiciones.append("a.creado_en < DATEADD(day, 1, %s)")
        params.append(hasta)
    where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
    limite = max(1, min(int(limite), 1000))
    return consultar(
        conn,
        "SELECT TOP (%d) a.id, a.creado_en, a.accion, a.entidad, a.entidad_id, "
        "a.detalle, u.usuario, sd.nombre AS sede "
        "FROM auditoria a "
        "LEFT JOIN usuarios u ON u.id = a.usuario_id "
        "LEFT JOIN sedes sd ON sd.id = a.sede_id"
        "%s ORDER BY a.id DESC" % (limite, where),
        tuple(params),
    )


def set_permisos_rol(conn, rol_id, codigos, actor_id):
    """Reemplaza la lista de permisos de un rol (matriz editable)."""
    rol = consultar(conn, "SELECT nombre FROM roles WHERE id = %s", (rol_id,))
    if not rol:
        raise ReglaNegocio("El rol no existe.")
    codigos = list(dict.fromkeys(codigos or []))

    ids = []
    if codigos:
        filas = consultar(
            conn,
            "SELECT id, codigo FROM permisos WHERE codigo IN ("
            + ",".join(["%s"] * len(codigos)) + ")",
            tuple(codigos),
        )
        ids = [f["id"] for f in filas]
        faltan = sorted(set(codigos) - {f["codigo"] for f in filas})
        if faltan:
            raise ReglaNegocio("Permisos desconocidos: " + ", ".join(faltan))

    ejecutar(conn, "DELETE FROM rol_permiso WHERE rol_id = %s", (rol_id,))
    if ids:
        cur = conn.cursor()
        cur.executemany(
            "INSERT INTO rol_permiso (rol_id, permiso_id) VALUES (%s, %s)",
            [(rol_id, permiso_id) for permiso_id in ids],
        )
        cur.close()
    _auditar(conn, actor_id, None, "permisos.cambiar", "rol", rol_id,
             f"Rol {rol[0]['nombre']}: {len(ids)} permisos")
    conn.commit()


# ---------------------------------------------------------------------------
# Consultas de apoyo para la interfaz (además del contrato del SPEC)
# ---------------------------------------------------------------------------
def sedes(conn):
    return consultar(conn, "SELECT id, nombre FROM sedes WHERE activa = 1 ORDER BY nombre")


def roles(conn):
    return consultar(conn, "SELECT id, nombre, descripcion FROM roles ORDER BY nombre")


def permisos(conn):
    return consultar(conn, "SELECT id, codigo, descripcion FROM permisos ORDER BY codigo")


def permisos_de_rol(conn, rol_id):
    return consultar(
        conn,
        "SELECT p.codigo FROM permisos p JOIN rol_permiso rp ON rp.permiso_id = p.id "
        "WHERE rp.rol_id = %s ORDER BY p.codigo",
        (rol_id,),
    )


def areas(conn):
    return [f["area"] for f in consultar(
        conn, "SELECT DISTINCT area FROM libros WHERE area IS NOT NULL ORDER BY area"
    )]


def libro(conn, libro_id):
    filas = consultar(conn, "SELECT * FROM libros WHERE id = %s", (libro_id,))
    return filas[0] if filas else None


def buscar_socios(conn, texto="", sede_id=None, limite=100):
    """Busca socios por nombre, código, DNI o carrera."""
    patron = f"%{(texto or '').strip()}%"
    return consultar(
        conn,
        "SELECT TOP (%s) s.id, s.codigo, s.nombre, s.dni, s.correo, s.carrera, "
        "s.tipo, s.sede_id, sd.nombre AS sede, s.activo, "
        "(SELECT COUNT(*) FROM prestamos p WHERE p.socio_id = s.id "
        "   AND p.fecha_devolucion IS NULL) AS prestamos_activos "
        "FROM socios s JOIN sedes sd ON sd.id = s.sede_id "
        "WHERE (s.nombre LIKE %s OR s.codigo LIKE %s OR s.dni LIKE %s OR s.carrera LIKE %s) "
        "  AND (%s IS NULL OR s.sede_id = %s) "
        "ORDER BY s.nombre",
        (limite, patron, patron, patron, patron, sede_id, sede_id),
    )


def socio(conn, socio_id):
    filas = consultar(
        conn,
        "SELECT s.*, sd.nombre AS sede FROM socios s "
        "JOIN sedes sd ON sd.id = s.sede_id WHERE s.id = %s",
        (socio_id,),
    )
    return filas[0] if filas else None


def historial_socio(conn, socio_id, limite=100):
    """Préstamos (devueltos y activos) de un socio, del más reciente al más antiguo."""
    return consultar(
        conn,
        "SELECT TOP (%s) p.id, p.fecha_prestamo, p.fecha_vencimiento, p.fecha_devolucion, "
        "e.codigo, l.id AS libro_id, l.titulo, sd.nombre AS sede, "
        "CASE WHEN p.fecha_devolucion IS NULL THEN 1 ELSE 0 END AS activo "
        "FROM prestamos p "
        "JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id "
        "JOIN sedes sd ON sd.id = p.sede_id "
        "WHERE p.socio_id = %s "
        "ORDER BY p.fecha_prestamo DESC, p.id DESC",
        (limite, socio_id),
    )


def listar_usuarios(conn):
    """Usuarios del personal con rol, estado y sedes asignadas."""
    filas = consultar(
        conn,
        "SELECT u.id, u.usuario, u.nombre, u.activo, r.id AS rol_id, r.nombre AS rol "
        "FROM usuarios u JOIN roles r ON r.id = u.rol_id ORDER BY u.usuario",
    )
    for fila in filas:
        fila["sedes"] = consultar(
            conn,
            "SELECT s.nombre FROM sedes s JOIN usuario_sede us ON us.sede_id = s.id "
            "WHERE us.usuario_id = %s ORDER BY s.nombre",
            (fila["id"],),
        )
    return filas
