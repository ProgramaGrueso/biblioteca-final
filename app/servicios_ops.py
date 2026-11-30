"""Servicios operativos: estadísticas del panel, exportación CSV, escáner rápido,
comprobantes imprimibles, notificaciones y administración del índice IA.

Sigue la misma convención que ``app/servicios.py`` y ``app/servicios_ext.py``:
recibe una conexión pymssql (``conn``), usa parámetros ``%s`` y lanza
``ReglaNegocio`` con mensajes claros en español ante entradas inválidas.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import smtplib
import threading
from datetime import date, datetime
from email.message import EmailMessage

from app.db import consultar, ejecutar
from app.servicios import ReglaNegocio, auditar

log = logging.getLogger("biblioteca.servicios_ops")

_DDL_NOTIFICACIONES = """
IF OBJECT_ID('notificaciones', 'U') IS NULL
CREATE TABLE notificaciones (
    id INT IDENTITY(1,1) PRIMARY KEY,
    sede_id INT NOT NULL REFERENCES sedes(id),
    socio_id INT NOT NULL REFERENCES socios(id),
    tipo NVARCHAR(30) NOT NULL CHECK (tipo IN ('vencimiento_proximo','prestamo_vencido','reserva_lista')),
    asunto NVARCHAR(160) NOT NULL DEFAULT '',
    mensaje NVARCHAR(600) NOT NULL,
    estado NVARCHAR(15) NOT NULL DEFAULT 'pendiente'
        CHECK (estado IN ('pendiente','enviada','descartada')),
    referencia_id INT NULL,
    creada_en DATETIME2 NOT NULL DEFAULT SYSDATETIME(),
    enviada_en DATETIME2 NULL
)
"""

_IA_LOCK = threading.Lock()
_IA_EN_CURSO = False
_IA_ULTIMO_ERROR: str | None = None


def _fmt_csv(valor):
    if valor is None:
        return ""
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(valor, date):
        return valor.strftime("%Y-%m-%d")
    texto = str(valor)
    # Neutraliza CSV Formula Injection (Excel/Calc) en celdas que inician con operadores.
    if texto and texto[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + texto
    return texto


def _asegurar_notificaciones(conn):
    """Crea la tabla ``notificaciones`` si aún no existe en la base."""
    fila = consultar(conn, "SELECT OBJECT_ID('notificaciones', 'U') AS oid")[0]
    if fila["oid"] is None:
        ejecutar(conn, _DDL_NOTIFICACIONES)
        conn.commit()


# ---------------------------------------------------------------------------
# Estadísticas para gráficos del panel
# ---------------------------------------------------------------------------
def estadisticas_panel(conn, sede_id):
    """Devuelve series agregadas para los gráficos del panel de la sede."""
    por_mes_desc = consultar(
        conn,
        "SELECT TOP (6) CONVERT(VARCHAR(7), p.fecha_prestamo, 120) AS mes, "
        "COUNT(*) AS total "
        "FROM prestamos p "
        "WHERE (%s IS NULL OR p.sede_id = %s) "
        "GROUP BY CONVERT(VARCHAR(7), p.fecha_prestamo, 120) "
        "ORDER BY mes DESC",
        (sede_id, sede_id),
    )
    por_mes = [
        {"mes": f["mes"], "total": int(f["total"])}
        for f in reversed(por_mes_desc)
    ]

    por_area_filas = consultar(
        conn,
        "SELECT TOP (6) "
        "COALESCE(NULLIF(LTRIM(RTRIM(l.area)), ''), 'Sin área') AS area, "
        "COUNT(*) AS total "
        "FROM prestamos p "
        "JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id "
        "WHERE (%s IS NULL OR p.sede_id = %s) "
        "GROUP BY COALESCE(NULLIF(LTRIM(RTRIM(l.area)), ''), 'Sin área') "
        "ORDER BY COUNT(*) DESC, area ASC",
        (sede_id, sede_id),
    )
    por_area = [
        {"area": f["area"], "total": int(f["total"])}
        for f in por_area_filas
    ]

    por_carrera_filas = consultar(
        conn,
        "SELECT TOP (6) "
        "COALESCE(NULLIF(LTRIM(RTRIM(s.carrera)), ''), 'Sin carrera') AS carrera, "
        "COUNT(*) AS total "
        "FROM prestamos p "
        "JOIN socios s ON s.id = p.socio_id "
        "WHERE (%s IS NULL OR p.sede_id = %s) "
        "GROUP BY COALESCE(NULLIF(LTRIM(RTRIM(s.carrera)), ''), 'Sin carrera') "
        "ORDER BY COUNT(*) DESC, carrera ASC",
        (sede_id, sede_id),
    )
    por_carrera = [
        {"carrera": f["carrera"], "total": int(f["total"])}
        for f in por_carrera_filas
    ]

    return {
        "por_mes": por_mes,
        "por_area": por_area,
        "por_carrera": por_carrera,
    }


# ---------------------------------------------------------------------------
# Exportación CSV (con BOM UTF-8 para Excel)
# ---------------------------------------------------------------------------
def exportar_csv(conn, tipo, sede_id):
    """Genera ``(nombre_archivo, contenido_csv_str)`` con BOM UTF-8."""
    if sede_id is None:
        raise ReglaNegocio("No hay una sede activa asignada para exportar.")
    tipo = (tipo or "").strip().lower()
    hoy_str = date.today().isoformat()

    if tipo == "vencidos":
        nombre = f"prestamos_vencidos_{hoy_str}.csv"
        cabeceras = [
            "ID", "Código socio", "Socio", "DNI", "Correo", "Carrera",
            "Ejemplar", "Libro", "Fecha préstamo", "Fecha vencimiento", "Días atraso",
        ]
        filas = consultar(
            conn,
            "SELECT p.id, s.codigo AS socio_codigo, s.nombre AS socio, s.dni, "
            "s.correo, s.carrera, e.codigo AS ejemplar, l.titulo, "
            "p.fecha_prestamo, p.fecha_vencimiento, "
            "DATEDIFF(DAY, p.fecha_vencimiento, CAST(GETDATE() AS DATE)) AS dias_atraso "
            "FROM prestamos p "
            "JOIN socios s ON s.id = p.socio_id "
            "JOIN ejemplares e ON e.id = p.ejemplar_id "
            "JOIN libros l ON l.id = e.libro_id "
            "WHERE p.fecha_devolucion IS NULL "
            "  AND p.fecha_vencimiento < CAST(GETDATE() AS DATE) "
            "  AND (%s IS NULL OR p.sede_id = %s) "
            "ORDER BY p.fecha_vencimiento, p.id",
            (sede_id, sede_id),
        )
        registros = [
            [
                f["id"], f["socio_codigo"], f["socio"], f["dni"], f["correo"],
                f["carrera"], f["ejemplar"], f["titulo"], f["fecha_prestamo"],
                f["fecha_vencimiento"], max(0, f["dias_atraso"] or 0),
            ]
            for f in filas
        ]
    elif tipo == "multas":
        nombre = f"multas_{hoy_str}.csv"
        cabeceras = [
            "ID", "Código socio", "Socio", "DNI", "Libro",
            "Días atraso", "Monto (S/)", "Estado", "Creada", "Pagada",
        ]
        filas = consultar(
            conn,
            "SELECT m.id, s.codigo AS socio_codigo, s.nombre AS socio, s.dni, "
            "l.titulo, m.dias, m.monto, m.pagada, m.creada_en, m.pagada_en "
            "FROM multas m "
            "JOIN socios s ON s.id = m.socio_id "
            "JOIN prestamos p ON p.id = m.prestamo_id "
            "JOIN ejemplares e ON e.id = p.ejemplar_id "
            "JOIN libros l ON l.id = e.libro_id "
            "WHERE (%s IS NULL OR p.sede_id = %s) "
            "ORDER BY m.pagada, m.creada_en DESC, m.id DESC",
            (sede_id, sede_id),
        )
        registros = [
            [
                f["id"], f["socio_codigo"], f["socio"], f["dni"], f["titulo"],
                f["dias"], f["monto"], "Pagada" if f["pagada"] else "Pendiente",
                f["creada_en"], f["pagada_en"],
            ]
            for f in filas
        ]
    elif tipo == "auditoria":
        nombre = f"auditoria_{hoy_str}.csv"
        cabeceras = [
            "ID", "Fecha", "Usuario", "Nombre", "Sede",
            "Acción", "Entidad", "Entidad ID", "Detalle", "IP", "Navegador",
        ]
        filas = consultar(
            conn,
            "SELECT TOP (500) a.id, a.creado_en, u.usuario, u.nombre AS usuario_nombre, "
            "sd.nombre AS sede, a.accion, a.entidad, a.entidad_id, a.detalle, a.ip, a.agente "
            "FROM auditoria a "
            "LEFT JOIN usuarios u ON u.id = a.usuario_id "
            "LEFT JOIN sedes sd ON sd.id = a.sede_id "
            "WHERE (%s IS NULL OR a.sede_id = %s OR a.sede_id IS NULL) "
            "ORDER BY a.id DESC",
            (sede_id, sede_id),
        )
        registros = [
            [
                f["id"], f["creado_en"], f["usuario"], f["usuario_nombre"],
                f["sede"] or "Global", f["accion"], f["entidad"],
                f["entidad_id"], f["detalle"], f["ip"], f["agente"],
            ]
            for f in filas
        ]
    else:
        raise ReglaNegocio(f"Tipo de reporte no soportado: {tipo or '(vacío)'}.")

    buf = io.StringIO()
    buf.write("\ufeff")
    escritor = csv.writer(buf, lineterminator="\r\n")
    escritor.writerow(cabeceras)
    for fila in registros:
        escritor.writerow([_fmt_csv(v) for v in fila])
    return nombre, buf.getvalue()


# ---------------------------------------------------------------------------
# Escáner / búsqueda rápida por código de ejemplar
# ---------------------------------------------------------------------------
def estado_ejemplar_por_codigo(conn, codigo, sede_id):
    """Busca un ejemplar de la sede por código y devuelve su estado y préstamo activo."""
    codigo = (codigo or "").strip()
    if not codigo or sede_id is None:
        return None
    filas = consultar(
        conn,
        "SELECT e.id AS ejemplar_id, e.codigo, e.estado, e.sede_id, sd.nombre AS sede, "
        "l.id AS libro_id, l.titulo, l.autores, l.area, l.isbn, "
        "p.id AS prestamo_id, p.fecha_prestamo, p.fecha_vencimiento, "
        "s.id AS socio_id, s.nombre AS socio, s.codigo AS socio_codigo, "
        "DATEDIFF(DAY, p.fecha_vencimiento, CAST(GETDATE() AS DATE)) AS dias_atraso "
        "FROM ejemplares e "
        "JOIN libros l ON l.id = e.libro_id "
        "JOIN sedes sd ON sd.id = e.sede_id "
        "LEFT JOIN prestamos p ON p.ejemplar_id = e.id AND p.fecha_devolucion IS NULL "
        "LEFT JOIN socios s ON s.id = p.socio_id "
        "WHERE e.codigo = %s AND e.sede_id = %s",
        (codigo, sede_id),
    )
    if not filas:
        return None
    f = filas[0]
    dias_atraso = max(0, f["dias_atraso"] or 0) if f["prestamo_id"] else 0
    prestamo = None
    if f["prestamo_id"] is not None:
        prestamo = {
            "prestamo_id": f["prestamo_id"],
            "socio_id": f["socio_id"],
            "socio": f["socio"],
            "socio_codigo": f["socio_codigo"],
            "fecha_prestamo": f["fecha_prestamo"],
            "fecha_vencimiento": f["fecha_vencimiento"],
            "dias_atraso": dias_atraso,
        }
    return {
        "ejemplar_id": f["ejemplar_id"],
        "codigo": f["codigo"],
        "estado": f["estado"],
        "sede_id": f["sede_id"],
        "sede": f["sede"],
        "libro_id": f["libro_id"],
        "titulo": f["titulo"],
        "autores": f["autores"] or "",
        "area": f["area"] or "",
        "isbn": f["isbn"] or "",
        "prestamo": prestamo,
        "prestamo_id": f["prestamo_id"],
        "socio": f["socio"],
        "socio_codigo": f["socio_codigo"],
        "fecha_vencimiento": f["fecha_vencimiento"],
        "dias_atraso": dias_atraso,
    }


# ---------------------------------------------------------------------------
# Comprobantes imprimibles
# ---------------------------------------------------------------------------
def datos_comprobante_prestamo(conn, prestamo_id, sede_id):
    """Datos completos del comprobante de préstamo, validando ``p.sede_id == sede_id``."""
    if sede_id is None:
        return None
    filas = consultar(
        conn,
        "SELECT p.id, p.fecha_prestamo, p.fecha_vencimiento, p.fecha_devolucion, "
        "p.renovaciones, p.sede_id, "
        "e.codigo AS ejemplar_codigo, l.id AS libro_id, l.titulo, l.autores, l.isbn, "
        "s.id AS socio_id, s.nombre AS socio, s.codigo AS socio_codigo, s.dni, "
        "s.carrera, s.correo, "
        "sd.nombre AS sede, sd.direccion AS sede_direccion, "
        "u.nombre AS atendido_por "
        "FROM prestamos p "
        "JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id "
        "JOIN socios s ON s.id = p.socio_id "
        "JOIN sedes sd ON sd.id = p.sede_id "
        "LEFT JOIN usuarios u ON u.id = p.usuario_id "
        "WHERE p.id = %s AND p.sede_id = %s",
        (prestamo_id, sede_id),
    )
    return filas[0] if filas else None


def datos_comprobante_multa(conn, multa_id, sede_id):
    """Datos completos del comprobante de multa, validando ``p.sede_id == sede_id``."""
    if sede_id is None:
        return None
    filas = consultar(
        conn,
        "SELECT m.id, m.prestamo_id, m.dias, m.monto, m.pagada, m.creada_en, m.pagada_en, "
        "p.fecha_prestamo, p.fecha_vencimiento, p.fecha_devolucion, p.sede_id, "
        "e.codigo AS ejemplar_codigo, l.id AS libro_id, l.titulo, l.autores, "
        "s.id AS socio_id, s.nombre AS socio, s.codigo AS socio_codigo, s.dni, "
        "s.carrera, s.correo, "
        "sd.nombre AS sede, sd.direccion AS sede_direccion "
        "FROM multas m "
        "JOIN prestamos p ON p.id = m.prestamo_id "
        "JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id "
        "JOIN socios s ON s.id = m.socio_id "
        "JOIN sedes sd ON sd.id = p.sede_id "
        "WHERE m.id = %s AND p.sede_id = %s",
        (multa_id, sede_id),
    )
    return filas[0] if filas else None


# ---------------------------------------------------------------------------
# Notificaciones
# ---------------------------------------------------------------------------
def _insertar_si_no_pendiente(conn, sede_id, socio_id, tipo, referencia_id, asunto, mensaje):
    existe = consultar(
        conn,
        "SELECT 1 AS ok FROM notificaciones "
        "WHERE tipo = %s AND referencia_id = %s AND estado = 'pendiente'",
        (tipo, referencia_id),
    )
    if existe:
        return 0
    ejecutar(
        conn,
        "INSERT INTO notificaciones (sede_id, socio_id, tipo, asunto, mensaje, estado, referencia_id) "
        "VALUES (%s, %s, %s, %s, %s, 'pendiente', %s)",
        (sede_id, socio_id, tipo, asunto[:160], mensaje[:600], referencia_id),
    )
    return 1


def generar_notificaciones(conn, sede_id, usuario_id):
    """Genera avisos idempotentes para vencidos, por vencer (<=2 días) y reservas listas."""
    if sede_id is None:
        raise ReglaNegocio("No hay una sede activa seleccionada.")
    _asegurar_notificaciones(conn)
    creadas = 0

    vencidos = consultar(
        conn,
        "SELECT p.id, p.socio_id, p.fecha_vencimiento, e.codigo AS ejemplar, l.titulo, "
        "DATEDIFF(DAY, p.fecha_vencimiento, CAST(GETDATE() AS DATE)) AS dias "
        "FROM prestamos p "
        "JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id "
        "WHERE p.sede_id = %s AND p.fecha_devolucion IS NULL "
        "  AND p.fecha_vencimiento < CAST(GETDATE() AS DATE)",
        (sede_id,),
    )
    for f in vencidos:
        dias = max(1, f["dias"] or 1)
        vence = f["fecha_vencimiento"].strftime("%d/%m/%Y") if f["fecha_vencimiento"] else "—"
        msg = (
            f"Préstamo vencido hace {dias} día(s): «{f['titulo']}» "
            f"(ejemplar {f['ejemplar']}). Venció el {vence}."
        )
        creadas += _insertar_si_no_pendiente(
            conn, sede_id, f["socio_id"], "prestamo_vencido", f["id"],
            "Préstamo vencido", msg,
        )

    por_vencer = consultar(
        conn,
        "SELECT p.id, p.socio_id, p.fecha_vencimiento, e.codigo AS ejemplar, l.titulo "
        "FROM prestamos p "
        "JOIN ejemplares e ON e.id = p.ejemplar_id "
        "JOIN libros l ON l.id = e.libro_id "
        "WHERE p.sede_id = %s AND p.fecha_devolucion IS NULL "
        "  AND p.fecha_vencimiento >= CAST(GETDATE() AS DATE) "
        "  AND p.fecha_vencimiento <= DATEADD(DAY, 2, CAST(GETDATE() AS DATE))",
        (sede_id,),
    )
    for f in por_vencer:
        vence = f["fecha_vencimiento"].strftime("%d/%m/%Y") if f["fecha_vencimiento"] else "—"
        msg = (
            f"Préstamo próximo a vencer el {vence}: «{f['titulo']}» "
            f"(ejemplar {f['ejemplar']})."
        )
        creadas += _insertar_si_no_pendiente(
            conn, sede_id, f["socio_id"], "vencimiento_proximo", f["id"],
            "Préstamo próximo a vencer", msg,
        )

    reservas_listas = consultar(
        conn,
        "SELECT r.id, r.socio_id, r.vence_el, l.titulo, e.codigo AS ejemplar "
        "FROM reservas r "
        "JOIN libros l ON l.id = r.libro_id "
        "LEFT JOIN ejemplares e ON e.id = r.ejemplar_id "
        "WHERE r.sede_id = %s AND r.estado = 'lista'",
        (sede_id,),
    )
    for f in reservas_listas:
        vence = f["vence_el"].strftime("%d/%m/%Y") if f["vence_el"] else "pronto"
        ej = f" (ejemplar {f['ejemplar']})" if f.get("ejemplar") else ""
        msg = (
            f"Tu reserva de «{f['titulo']}»{ej} está lista para recoger. "
            f"Disponible hasta el {vence}."
        )
        creadas += _insertar_si_no_pendiente(
            conn, sede_id, f["socio_id"], "reserva_lista", f["id"],
            "Reserva lista para retiro", msg,
        )

    auditar(
        conn, usuario_id, sede_id, "notificaciones.generar", "notificacion", None,
        f"{creadas} aviso(s) generado(s)",
    )
    return creadas


def listar_notificaciones(conn, sede_id, solo_pendientes=True):
    """Lista las notificaciones de la sede junto con los datos del socio."""
    if sede_id is None:
        return []
    _asegurar_notificaciones(conn)
    return consultar(
        conn,
        "SELECT n.id, n.sede_id, n.socio_id, n.tipo, n.referencia_id, n.mensaje, "
        "n.estado, n.creada_en, n.enviada_en, "
        "s.nombre AS socio, s.codigo, s.correo "
        "FROM notificaciones n "
        "JOIN socios s ON s.id = n.socio_id "
        "WHERE n.sede_id = %s AND (%s = 0 OR n.estado = 'pendiente') "
        "ORDER BY CASE WHEN n.estado = 'pendiente' THEN 0 ELSE 1 END, "
        "n.creada_en DESC, n.id DESC",
        (sede_id, 1 if solo_pendientes else 0),
    )


def _intentar_enviar_correo(destinatario, asunto, cuerpo):
    """Envía correo vía SMTP si están configurados SMTP_HOST y SMTP_FROM. Nunca lanza."""
    host = (os.environ.get("SMTP_HOST") or "").strip()
    remitente = (os.environ.get("SMTP_FROM") or "").strip()
    if not host or not remitente or not destinatario:
        return False
    puerto = int(os.environ.get("SMTP_PORT", "587"))
    usuario = os.environ.get("SMTP_USER") or ""
    clave = os.environ.get("SMTP_PASSWORD") or ""
    usar_tls = os.environ.get("SMTP_TLS", "1") != "0"

    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = remitente
    msg["To"] = destinatario
    msg.set_content(cuerpo)

    try:
        with smtplib.SMTP(host, puerto, timeout=10) as smtp:
            if usar_tls:
                try:
                    smtp.starttls()
                except smtplib.SMTPException:
                    pass
            if usuario and clave:
                smtp.login(usuario, clave)
            smtp.send_message(msg)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("No se pudo enviar correo a %s vía %s:%s: %s", destinatario, host, puerto, exc)
        return False


def marcar_notificacion(conn, notif_id, estado, usuario_id, sede_id):
    """Marca una notificación como 'enviada' o 'descartada' validando la sede."""
    if estado not in ("enviada", "descartada"):
        raise ReglaNegocio("El estado debe ser 'enviada' o 'descartada'.")
    _asegurar_notificaciones(conn)
    filas = consultar(
        conn,
        "SELECT n.id, n.sede_id, n.tipo, n.mensaje, n.estado, "
        "s.nombre AS socio, s.correo "
        "FROM notificaciones n "
        "JOIN socios s ON s.id = n.socio_id "
        "WHERE n.id = %s",
        (notif_id,),
    )
    if not filas:
        raise ReglaNegocio("La notificación no existe.")
    fila = filas[0]
    if sede_id is not None and fila["sede_id"] != sede_id:
        raise ReglaNegocio("La notificación no pertenece a la sede activa.")

    if estado == "enviada":
        ejecutar(
            conn,
            "UPDATE notificaciones SET estado = 'enviada', enviada_en = SYSDATETIME() "
            "WHERE id = %s",
            (notif_id,),
        )
        correo = (fila.get("correo") or "").strip()
        if correo:
            asunto = "Aviso de Biblioteca Universitaria"
            cuerpo = f"Hola {fila['socio']},\n\n{fila['mensaje']}\n\nBiblioteca Universitaria"
            _intentar_enviar_correo(correo, asunto, cuerpo)
    else:
        ejecutar(
            conn,
            "UPDATE notificaciones SET estado = 'descartada' WHERE id = %s",
            (notif_id,),
        )

    auditar(
        conn, usuario_id, fila["sede_id"], "notificacion.estado", "notificacion",
        notif_id, f"Notificación marcada como {estado}",
    )


# ---------------------------------------------------------------------------
# Estado y reconstrucción del índice IA
# ---------------------------------------------------------------------------
def estado_indice_ia(cache_dir="data/ia_cache"):
    """Lee el estado del índice IA en disco junto con el estado de reconstrucción."""
    meta_path = os.path.join(str(cache_dir), "indice_meta.json")
    info = {
        "existe": False,
        "backend": None,
        "modelo": None,
        "creado": None,
        "total_libros": 0,
        "total_prestamos": 0,
    }
    if os.path.exists(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
            info.update({
                "existe": True,
                "backend": meta.get("backend"),
                "modelo": meta.get("modelo"),
                "creado": meta.get("creado"),
                "total_libros": len(meta.get("libros") or []),
                "total_prestamos": len(meta.get("prestamos") or []),
            })
        except Exception as exc:  # noqa: BLE001
            log.warning("No se pudo leer %s: %s", meta_path, exc)

    with _IA_LOCK:
        info["en_curso"] = _IA_EN_CURSO
        info["ultimo_error"] = _IA_ULTIMO_ERROR
    return info


def iniciar_reconstruccion_ia(app):
    """Lanza la reconstrucción del índice IA en segundo plano; False si ya corre."""
    global _IA_EN_CURSO, _IA_ULTIMO_ERROR

    with _IA_LOCK:
        if _IA_EN_CURSO:
            return False
        _IA_EN_CURSO = True
        _IA_ULTIMO_ERROR = None

    def _tarea():
        global _IA_EN_CURSO, _IA_ULTIMO_ERROR
        try:
            from ia.recomendador import Recomendador

            Recomendador._POR_PROCESO.clear()
            rec = Recomendador()
            rec.construir()
            Recomendador._POR_PROCESO.clear()
            clave = (
                os.path.abspath(rec.cache_dir),
                os.path.abspath(str(rec.db_path)),
                "auto",
            )
            Recomendador._POR_PROCESO[clave] = rec._estado
            app.extensions["recomendador"] = rec
            app.extensions.pop("asistente", None)
        except Exception as exc:  # noqa: BLE001
            log.exception("Error al reconstruir índice IA")
            with _IA_LOCK:
                _IA_ULTIMO_ERROR = str(exc)
        finally:
            with _IA_LOCK:
                _IA_EN_CURSO = False

    hilo = threading.Thread(target=_tarea, name="reconstruir-indice-ia", daemon=True)
    hilo.start()
    return True
