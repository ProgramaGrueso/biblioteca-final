"""Servicios ampliados: reservas de libros, renovaciones, multas, salas y equipos,
y sugerencias de socios para el autocompletado.

Misma convención que `app/servicios.py`: primer argumento `conn` (pymssql), SQL con
parámetros `%s`, filas como `dict` y `ReglaNegocio` con mensajes en español.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal

from app import servicios as svc
from app.db import consultar, ejecutar
from app.servicios import ReglaNegocio

MULTA_POR_DIA = Decimal("1.00")     # soles por día de atraso
MAX_RENOVACIONES = 1
DIAS_RENOVACION = 7
MAX_RESERVAS_LIBRO = 2              # reservas de libros activas por socio
MAX_PRESTAMOS = 3                   # préstamos activos + reservas activas por socio
DIAS_RETIRO = 3                     # días que se guarda el ejemplar apartado

HORA_APERTURA, HORA_CIERRE = 8, 21
# tipo -> (máximo por reserva en horas, máximo por socio y día en horas)
LIMITES_RECURSO = {"sala": (2, 2), "tablet": (4, 4), "computadora": (2, 2)}
NOMBRE_TIPO = {"sala": "Sala grupal", "tablet": "Tablet", "computadora": "Computadora"}


def _hoy():
    return date.today()


# ---------------------------------------------------------------------------
# Autocompletado de socios
# ---------------------------------------------------------------------------
def _escapar_like(texto):
    return texto.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]")


def sugerir_libros(conn, texto, sede_id=None, limite=8):
    """Títulos (o autores) cuya palabra empieza por `texto`, de la sede o digitales. Sin tildes ni mayúsculas."""
    texto = (texto or "").strip()
    if not texto:
        return []
    t = _escapar_like(texto)
    cotejo = "COLLATE Latin1_General_CI_AI"
    return consultar(
        conn,
        f"SELECT TOP (%s) l.id, l.titulo, l.autores, l.area, l.url_digital "
        f"FROM libros l WHERE (l.titulo {cotejo} LIKE %s OR l.titulo {cotejo} LIKE %s "
        f"OR ISNULL(l.autores, '') {cotejo} LIKE %s) "
        f"AND (l.url_digital IS NOT NULL OR %s IS NULL OR EXISTS (SELECT 1 FROM ejemplares e "
        f"WHERE e.libro_id = l.id AND e.sede_id = %s AND e.estado <> 'baja')) "
        f"ORDER BY CASE WHEN l.titulo {cotejo} LIKE %s THEN 0 ELSE 1 END, l.titulo",
        (limite, t + "%", "% " + t + "%", "% " + t + "%", sede_id, sede_id, t + "%"),
    )


def sugerir_socios(conn, texto, sede_id=None, limite=8):
    """Socios activos cuyo nombre (o alguna palabra del nombre) empieza por `texto`.

    Ignora mayúsculas y tildes: «j» sugiere José y Juan; «jo» solo José.
    También acepta el inicio del código. Los que empiezan por el texto van primero.
    """
    texto = (texto or "").strip()
    if not texto:
        return []
    t = _escapar_like(texto)
    cotejo = "COLLATE Latin1_General_CI_AI"
    return consultar(
        conn,
        f"SELECT TOP (%s) s.id, s.codigo, s.nombre, s.carrera "
        f"FROM socios s WHERE s.activo = 1 AND (%s IS NULL OR s.sede_id = %s) "
        f"AND (s.nombre {cotejo} LIKE %s OR s.nombre {cotejo} LIKE %s OR s.codigo LIKE %s) "
        f"ORDER BY CASE WHEN s.nombre {cotejo} LIKE %s THEN 0 ELSE 1 END, s.nombre",
        (limite, sede_id, sede_id, t + "%", "% " + t + "%", t + "%", t + "%"),
    )


# ---------------------------------------------------------------------------
# Multas
# ---------------------------------------------------------------------------
def multas_pendientes_socio(conn, socio_id):
    fila = consultar(conn, "SELECT COUNT(*) AS n, COALESCE(SUM(monto), 0) AS total "
                           "FROM multas WHERE socio_id = %s AND pagada = 0", (socio_id,))[0]
    return fila["n"], fila["total"]


def listar_multas(conn, sede_id, solo_pendientes=True):
    return consultar(
        conn,
        "SELECT m.id, m.dias, m.monto, m.pagada, m.creada_en, m.pagada_en, "
        "s.id AS socio_id, s.nombre AS socio, s.codigo, l.titulo "
        "FROM multas m JOIN socios s ON s.id = m.socio_id "
        "JOIN prestamos p ON p.id = m.prestamo_id "
        "JOIN ejemplares e ON e.id = p.ejemplar_id JOIN libros l ON l.id = e.libro_id "
        "WHERE p.sede_id = %s AND (%s = 0 OR m.pagada = 0) ORDER BY m.pagada, m.creada_en DESC",
        (sede_id, 1 if solo_pendientes else 0),
    )


def cobrar_multa(conn, multa_id, usuario_id, sede_id):
    filas = consultar(
        conn,
        "SELECT m.id, m.pagada, m.monto, p.sede_id "
        "FROM multas m JOIN prestamos p ON p.id = m.prestamo_id WHERE m.id = %s",
        (multa_id,),
    )
    if not filas:
        raise ReglaNegocio("La multa no existe.")
    if sede_id is not None and filas[0]["sede_id"] != sede_id:
        raise ReglaNegocio("La multa no pertenece a la sede activa.")
    if filas[0]["pagada"]:
        raise ReglaNegocio("Esa multa ya fue pagada.")
    ejecutar(conn, "UPDATE multas SET pagada = 1, pagada_en = SYSDATETIME() WHERE id = %s", (multa_id,))
    svc.auditar(conn, usuario_id, filas[0]["sede_id"], "multa.cobrar", "multa", multa_id,
                f"Multa de S/ {filas[0]['monto']} cobrada")


def _generar_multa(conn, prestamo):
    """Si el préstamo se devolvió tarde, registra la multa (S/ 1 por día)."""
    dias = (_hoy() - prestamo["fecha_vencimiento"]).days
    if dias <= 0:
        return None
    monto = MULTA_POR_DIA * dias
    ejecutar(conn, "INSERT INTO multas (prestamo_id, socio_id, dias, monto) VALUES (%s, %s, %s, %s)",
             (prestamo["id"], prestamo["socio_id"], dias, monto))
    conn.commit()
    return monto


# ---------------------------------------------------------------------------
# Préstamo, devolución y renovación (envuelven a los de servicios.py)
# ---------------------------------------------------------------------------
def prestar(conn, ejemplar_id, socio_id, usuario_id, sede_id):
    """Presta un ejemplar. Bloquea al socio con multas y respeta ejemplares apartados."""
    socio = consultar(conn, "SELECT id, sede_id, activo FROM socios WHERE id = %s", (socio_id,))
    if not socio or not socio[0]["activo"]:
        raise ReglaNegocio("El socio no existe o está inactivo.")
    if sede_id is not None and socio[0]["sede_id"] != sede_id:
        raise ReglaNegocio("El socio no pertenece a la sede seleccionada.")
    n, total = multas_pendientes_socio(conn, socio_id)
    if n:
        raise ReglaNegocio(f"El socio tiene {n} multa(s) pendiente(s) por S/ {total}. "
                           "Debe pagarlas antes de pedir otro libro.")
    apartado = consultar(
        conn, "SELECT r.id, r.socio_id FROM reservas r WITH (UPDLOCK, HOLDLOCK) "
              "WHERE r.ejemplar_id = %s AND r.estado = 'lista'", (ejemplar_id,))
    if apartado:
        if apartado[0]["socio_id"] != socio_id:
            conn.rollback()
            raise ReglaNegocio("Ese ejemplar está apartado para otro socio con reserva.")
        # Es su reserva: se libera el ejemplar solo si sigue reservado y se presta.
        liberadas = ejecutar(
            conn,
            "UPDATE ejemplares SET estado = 'disponible' WHERE id = %s AND estado = 'reservado'",
            (ejemplar_id,),
        )
        if liberadas != 1:
            conn.rollback()
            raise ReglaNegocio("El ejemplar ya no está reservado.")
        conn.commit()
        try:
            prestamo_id = svc.registrar_prestamo(conn, ejemplar_id, socio_id, usuario_id, sede_id)
        except ReglaNegocio:
            ejecutar(
                conn,
                "UPDATE ejemplares SET estado = 'reservado' WHERE id = %s AND estado = 'disponible'",
                (ejemplar_id,),
            )
            conn.commit()
            raise
        ejecutar(conn, "UPDATE reservas SET estado = 'atendida' WHERE id = %s", (apartado[0]["id"],))
        conn.commit()
        return prestamo_id
    return svc.registrar_prestamo(conn, ejemplar_id, socio_id, usuario_id, sede_id)


def devolver(conn, prestamo_id, usuario_id, sede_id=None):
    """Registra la devolución, cobra multa si hubo atraso y aparta el ejemplar al primero en cola.

    Devuelve un dict con `multa` (monto o None) y `reserva_para` (nombre del socio o None).
    """
    filas = consultar(
        conn, "SELECT p.id, p.socio_id, p.fecha_vencimiento, p.sede_id, e.id AS ejemplar_id, "
              "e.libro_id FROM prestamos p JOIN ejemplares e ON e.id = p.ejemplar_id "
              "WHERE p.id = %s", (prestamo_id,))
    if not filas:
        raise ReglaNegocio("El préstamo no existe.")
    prestamo = filas[0]
    if sede_id is not None and prestamo["sede_id"] != sede_id:
        raise ReglaNegocio("El préstamo no pertenece a la sede activa.")
    svc.registrar_devolucion(conn, prestamo_id, usuario_id)
    multa = _generar_multa(conn, prestamo)
    siguiente = _apartar_a_siguiente(conn, prestamo["ejemplar_id"], prestamo["libro_id"],
                                     prestamo["sede_id"])
    return {"multa": multa, "reserva_para": siguiente}


def renovar(conn, prestamo_id, usuario_id, sede_id=None):
    """Extiende 7 días el plazo, una sola vez, si no está vencido ni hay reservas en cola."""
    filas = consultar(
        conn, "SELECT p.id, p.fecha_vencimiento, p.fecha_devolucion, p.renovaciones, p.sede_id, "
              "p.socio_id, e.libro_id FROM prestamos p JOIN ejemplares e ON e.id = p.ejemplar_id "
              "WHERE p.id = %s", (prestamo_id,))
    if not filas:
        raise ReglaNegocio("El préstamo no existe.")
    p = filas[0]
    if sede_id is not None and p["sede_id"] != sede_id:
        raise ReglaNegocio("El préstamo no pertenece a la sede activa.")
    if p["fecha_devolucion"] is not None:
        raise ReglaNegocio("El préstamo ya fue devuelto.")
    if p["fecha_vencimiento"] < _hoy():
        raise ReglaNegocio("El préstamo está vencido: debe devolverse, no renovarse.")
    if p["renovaciones"] >= MAX_RENOVACIONES:
        raise ReglaNegocio("Este préstamo ya fue renovado una vez.")
    en_cola = consultar(conn, "SELECT COUNT(*) AS n FROM reservas WHERE libro_id = %s AND sede_id = %s "
                              "AND estado IN ('pendiente','lista')", (p["libro_id"], p["sede_id"]))[0]["n"]
    if en_cola:
        raise ReglaNegocio("No se puede renovar: otro socio tiene reservado este libro.")
    nueva = p["fecha_vencimiento"] + timedelta(days=DIAS_RENOVACION)
    if ejecutar(conn, "UPDATE prestamos SET fecha_vencimiento = %s, renovaciones = renovaciones + 1 "
                      "WHERE id = %s AND fecha_devolucion IS NULL AND renovaciones < %s",
                (nueva, prestamo_id, MAX_RENOVACIONES)) != 1:
        conn.rollback()
        raise ReglaNegocio("El préstamo cambió mientras se renovaba: revisa su estado e inténtalo de nuevo.")
    svc.auditar(conn, usuario_id, p["sede_id"], "prestamo.renovar", "prestamo", prestamo_id,
                f"Nuevo vencimiento {nueva:%d/%m/%Y}")
    return nueva


# ---------------------------------------------------------------------------
# Reservas de libros
# ---------------------------------------------------------------------------
def _apartar_a_siguiente(conn, ejemplar_id, libro_id, sede_id):
    """Si hay cola para el libro en la sede, aparta el ejemplar al primero. Devuelve su nombre."""
    cola = consultar(
        conn, "SELECT TOP 1 r.id, s.nombre FROM reservas r WITH (UPDLOCK, READPAST) "
              "JOIN socios s ON s.id = r.socio_id "
              "WHERE r.libro_id = %s AND r.sede_id = %s AND r.estado = 'pendiente' "
              "ORDER BY r.creada_en, r.id", (libro_id, sede_id))
    if not cola:
        return None
    cur = conn.cursor()
    cur.execute("UPDATE ejemplares SET estado = 'reservado' WHERE id = %s AND estado = 'disponible'",
                (ejemplar_id,))
    if cur.rowcount != 1:
        conn.rollback()
        cur.close()
        return None
    cur.execute("UPDATE reservas SET estado = 'lista', ejemplar_id = %s, vence_el = %s "
                "WHERE id = %s AND estado = 'pendiente'",
                (ejemplar_id, _hoy() + timedelta(days=DIAS_RETIRO), cola[0]["id"]))
    if cur.rowcount != 1:
        conn.rollback()
        cur.close()
        return None
    conn.commit()
    cur.close()
    return cola[0]["nombre"]


def vencer_reservas(conn):
    """Las reservas listas que no se retiraron a tiempo vencen y el ejemplar pasa al siguiente."""
    vencidas = consultar(
        conn, "SELECT r.id, r.libro_id, r.sede_id, r.ejemplar_id FROM reservas r "
              "WHERE r.estado = 'lista' AND r.vence_el < %s", (_hoy(),))
    for r in vencidas:
        ejecutar(conn, "UPDATE reservas SET estado = 'vencida' WHERE id = %s", (r["id"],))
        ejecutar(conn, "UPDATE ejemplares SET estado = 'disponible' WHERE id = %s AND estado = 'reservado'",
                 (r["ejemplar_id"],))
        conn.commit()
        _apartar_a_siguiente(conn, r["ejemplar_id"], r["libro_id"], r["sede_id"])
    return len(vencidas)


def reservar_libro(conn, libro_id, socio_id, sede_id, usuario_id):
    """Pone al socio en la cola de un libro sin ejemplares disponibles en la sede."""
    socio = consultar(conn, "SELECT id, sede_id FROM socios WHERE id = %s AND activo = 1", (socio_id,))
    if not socio:
        raise ReglaNegocio("El socio no existe o está inactivo.")
    if sede_id is not None and socio[0]["sede_id"] != sede_id:
        raise ReglaNegocio("El socio no pertenece a la sede activa.")
    n_multas, total = multas_pendientes_socio(conn, socio_id)
    if n_multas:
        raise ReglaNegocio(f"El socio tiene {n_multas} multa(s) pendiente(s) por S/ {total}. "
                           "Debe pagarlas antes de reservar otro libro.")
    disponibles = consultar(
        conn, "SELECT COUNT(*) AS n FROM ejemplares WHERE libro_id = %s AND sede_id = %s "
              "AND estado = 'disponible'", (libro_id, sede_id))[0]["n"]
    if disponibles:
        raise ReglaNegocio("Hay ejemplares disponibles en esta sede: se puede prestar directamente.")
    if not consultar(conn, "SELECT 1 AS x FROM ejemplares WHERE libro_id = %s AND sede_id = %s "
                           "AND estado IN ('prestado','reservado')", (libro_id, sede_id)):
        raise ReglaNegocio("Esta sede no tiene ejemplares en circulación de este libro.")
    if consultar(conn, "SELECT 1 AS x FROM reservas WHERE libro_id = %s AND socio_id = %s "
                       "AND estado IN ('pendiente','lista')", (libro_id, socio_id)):
        raise ReglaNegocio("El socio ya tiene una reserva activa de este libro.")
    if consultar(conn, "SELECT 1 AS x FROM prestamos p JOIN ejemplares e ON e.id = p.ejemplar_id "
                       "WHERE e.libro_id = %s AND p.socio_id = %s AND p.fecha_devolucion IS NULL",
                 (libro_id, socio_id)):
        raise ReglaNegocio("El socio ya tiene este libro en préstamo.")
    activas = consultar(conn, "SELECT COUNT(*) AS n FROM reservas WHERE socio_id = %s "
                              "AND estado IN ('pendiente','lista')", (socio_id,))[0]["n"]
    prestamos_activos = consultar(conn, "SELECT COUNT(*) AS n FROM prestamos WHERE socio_id = %s "
                                        "AND fecha_devolucion IS NULL", (socio_id,))[0]["n"]
    if prestamos_activos + activas >= MAX_PRESTAMOS:
        raise ReglaNegocio(f"El socio llegó al máximo de {MAX_PRESTAMOS} libros entre préstamos y reservas.")
    if activas >= MAX_RESERVAS_LIBRO:
        raise ReglaNegocio(f"El socio ya tiene {MAX_RESERVAS_LIBRO} reservas activas (máximo).")
    ejecutar(conn, "INSERT INTO reservas (libro_id, socio_id, sede_id) VALUES (%s, %s, %s)",
             (libro_id, socio_id, sede_id))
    fila = consultar(conn, "SELECT MAX(id) AS id FROM reservas WHERE socio_id = %s", (socio_id,))[0]
    posicion = consultar(
        conn, "SELECT COUNT(*) AS n FROM reservas WHERE libro_id = %s AND sede_id = %s "
              "AND estado = 'pendiente'", (libro_id, sede_id))[0]["n"]
    svc.auditar(conn, usuario_id, sede_id, "reserva.crear", "reserva", fila["id"],
                f"Libro {libro_id} para socio {socio_id}")
    return posicion


def cancelar_reserva(conn, reserva_id, usuario_id, sede_id=None):
    filas = consultar(conn, "SELECT id, estado, libro_id, sede_id, ejemplar_id FROM reservas WHERE id = %s",
                      (reserva_id,))
    if not filas:
        raise ReglaNegocio("La reserva no existe.")
    r = filas[0]
    if sede_id is not None and r["sede_id"] != sede_id:
        raise ReglaNegocio("La reserva no pertenece a la sede activa.")
    if r["estado"] not in ("pendiente", "lista"):
        raise ReglaNegocio("Esa reserva ya no está activa.")
    ejecutar(conn, "UPDATE reservas SET estado = 'cancelada' WHERE id = %s", (reserva_id,))
    if r["estado"] == "lista":
        ejecutar(conn, "UPDATE ejemplares SET estado = 'disponible' WHERE id = %s AND estado = 'reservado'",
                 (r["ejemplar_id"],))
    conn.commit()
    if r["estado"] == "lista":
        _apartar_a_siguiente(conn, r["ejemplar_id"], r["libro_id"], r["sede_id"])
    svc.auditar(conn, usuario_id, r["sede_id"], "reserva.cancelar", "reserva", reserva_id, None)


def listar_reservas(conn, sede_id):
    return consultar(
        conn, "SELECT r.id, r.estado, r.creada_en, r.vence_el, l.id AS libro_id, l.titulo, "
              "s.id AS socio_id, s.nombre AS socio, s.codigo, r.ejemplar_id, e.codigo AS ejemplar "
              "FROM reservas r JOIN libros l ON l.id = r.libro_id JOIN socios s ON s.id = r.socio_id "
              "LEFT JOIN ejemplares e ON e.id = r.ejemplar_id "
              "WHERE r.sede_id = %s AND r.estado IN ('pendiente','lista') "
              "ORDER BY r.estado DESC, r.creada_en", (sede_id,))


def reservas_de_libro(conn, libro_id, sede_id):
    return consultar(conn, "SELECT COUNT(*) AS n FROM reservas WHERE libro_id = %s AND sede_id = %s "
                           "AND estado IN ('pendiente','lista')", (libro_id, sede_id))[0]["n"]


# ---------------------------------------------------------------------------
# Salas, tablets y computadoras
# ---------------------------------------------------------------------------
def listar_recursos(conn, sede_id, tipo=None):
    return consultar(conn, "SELECT id, tipo, nombre FROM recursos WHERE sede_id = %s AND activo = 1 "
                           "AND (%s IS NULL OR tipo = %s) ORDER BY tipo, nombre", (sede_id, tipo, tipo))


def reservas_del_dia(conn, sede_id, dia):
    siguiente = dia + timedelta(days=1)
    return consultar(
        conn, "SELECT rr.id, rr.inicio, rr.fin, r.id AS recurso_id, r.tipo, r.nombre AS recurso, "
              "s.nombre AS socio, s.codigo FROM reservas_recurso rr "
              "JOIN recursos r ON r.id = rr.recurso_id JOIN socios s ON s.id = rr.socio_id "
              "WHERE r.sede_id = %s AND rr.estado = 'activa' AND rr.inicio >= %s AND rr.inicio < %s "
              "ORDER BY r.tipo, r.nombre, rr.inicio", (sede_id, dia, siguiente))


def reservar_recurso(conn, recurso_id, socio_id, inicio, minutos, usuario_id, sede_id=None):
    """Reserva una sala/tablet/PC. `inicio` es datetime; `minutos` múltiplo de 30."""
    recurso = consultar(
        conn,
        "SELECT id, tipo, nombre, sede_id FROM recursos WITH (UPDLOCK, HOLDLOCK) "
        "WHERE id = %s AND activo = 1",
        (recurso_id,),
    )
    if not recurso:
        raise ReglaNegocio("El recurso no existe.")
    recurso = recurso[0]
    if sede_id is not None and recurso["sede_id"] != sede_id:
        raise ReglaNegocio("El recurso no pertenece a la sede activa.")
    socio = consultar(conn, "SELECT id, sede_id FROM socios WHERE id = %s AND activo = 1", (socio_id,))
    if not socio:
        raise ReglaNegocio("El socio no existe o está inactivo.")
    if sede_id is not None and socio[0]["sede_id"] != sede_id:
        raise ReglaNegocio("El socio no pertenece a la sede activa.")
    if minutos <= 0 or minutos % 30:
        raise ReglaNegocio("La duración debe ser de 30, 60, 90 minutos…")
    fin = inicio + timedelta(minutes=minutos)
    if inicio < datetime.now() - timedelta(minutes=5):
        raise ReglaNegocio("La hora de inicio ya pasó.")
    if inicio.hour < HORA_APERTURA or (fin.date() != inicio.date()) or \
            fin > inicio.replace(hour=HORA_CIERRE, minute=0, second=0, microsecond=0):
        raise ReglaNegocio(f"El horario de atención es de {HORA_APERTURA}:00 a {HORA_CIERRE}:00.")

    max_reserva, max_dia = LIMITES_RECURSO[recurso["tipo"]]
    nombre = NOMBRE_TIPO[recurso["tipo"]].lower()
    if minutos > max_reserva * 60:
        raise ReglaNegocio(f"Una reserva de {nombre} dura como máximo {max_reserva} horas.")
    dia = inicio.replace(hour=0, minute=0, second=0, microsecond=0)
    usado = consultar(
        conn, "SELECT COALESCE(SUM(DATEDIFF(minute, rr.inicio, rr.fin)), 0) AS m FROM reservas_recurso rr "
              "JOIN recursos r ON r.id = rr.recurso_id WHERE rr.socio_id = %s AND rr.estado = 'activa' "
              "AND r.tipo = %s AND rr.inicio >= %s AND rr.inicio < %s",
        (socio_id, recurso["tipo"], dia, dia + timedelta(days=1)))[0]["m"]
    if usado + minutos > max_dia * 60:
        raise ReglaNegocio(f"El socio ya usó {usado // 60} h {usado % 60} min de {nombre} ese día "
                           f"(máximo {max_dia} horas por día).")
    choque = consultar(
        conn,
        "SELECT 1 AS x FROM reservas_recurso WITH (UPDLOCK, HOLDLOCK) "
        "WHERE recurso_id = %s AND estado = 'activa' AND inicio < %s AND fin > %s",
        (recurso_id, fin, inicio),
    )
    if choque:
        raise ReglaNegocio(f"{recurso['nombre']} ya está reservada en ese horario.")
    ejecutar(conn, "INSERT INTO reservas_recurso (recurso_id, socio_id, usuario_id, inicio, fin) "
                   "VALUES (%s, %s, %s, %s, %s)", (recurso_id, socio_id, usuario_id, inicio, fin))
    svc.auditar(conn, usuario_id, recurso["sede_id"], "recurso.reservar", "recurso", recurso_id,
                f"{recurso['nombre']} {inicio:%d/%m %H:%M}-{fin:%H:%M} socio {socio_id}")
    return fin


def cancelar_reserva_recurso(conn, reserva_id, usuario_id, sede_id=None):
    filas = consultar(conn, "SELECT rr.id, rr.estado, r.sede_id FROM reservas_recurso rr "
                            "JOIN recursos r ON r.id = rr.recurso_id WHERE rr.id = %s", (reserva_id,))
    if not filas or filas[0]["estado"] != "activa":
        raise ReglaNegocio("La reserva no existe o ya fue cancelada.")
    if sede_id is not None and filas[0]["sede_id"] != sede_id:
        raise ReglaNegocio("La reserva no pertenece a la sede activa.")
    ejecutar(conn, "UPDATE reservas_recurso SET estado = 'cancelada' WHERE id = %s", (reserva_id,))
    svc.auditar(conn, usuario_id, filas[0]["sede_id"], "recurso.cancelar", "recurso", reserva_id, None)


# ---------------------------------------------------------------------------
# Listas de lectura por área
# ---------------------------------------------------------------------------
def lecturas_por_area(conn, area, limite=12):
    """Los libros más prestados del área (lo que más leen los socios)."""
    return consultar(
        conn, "SELECT TOP (%s) l.id, l.titulo, l.autores, l.portada_url, COUNT(p.id) AS veces "
              "FROM libros l JOIN ejemplares e ON e.libro_id = l.id "
              "LEFT JOIN prestamos p ON p.ejemplar_id = e.id "
              "WHERE l.area = %s GROUP BY l.id, l.titulo, l.autores, l.portada_url "
              "ORDER BY COUNT(p.id) DESC, l.titulo", (limite, area))
