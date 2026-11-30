"""Aplicación web Flask de la Biblioteca Universitaria multisede.

Arranque:
    PYTHONPATH=. .venv/bin/python -m app.web --port 8080

La aplicación consume la capa de reglas de negocio de ``app.servicios`` (agente A)
y el recomendador/asistente de ``ia`` (agente B).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from datetime import date, datetime
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

from flask import (
    Flask, abort, flash, g, jsonify, redirect, render_template, request,
    session, url_for,
)

from app import servicios as svc
from app import servicios_acceso as acceso
from app import servicios_ext as ext
from app import servicios_ops as ops
from app import web_catalogo
from app import web_ext
from app import web_lector
from app import web_ops
from app import web_publico
from app.db import conectar, consultar, ejecutar
from app.servicios import ReglaNegocio
from ia.asistente import Asistente
from ia.recomendador import Recomendador

RAIZ = Path(__file__).resolve().parent.parent
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Utilidades de sesión, permisos y conexión
# ---------------------------------------------------------------------------
def _huella_clave(clave_hash: str) -> str:
    return hashlib.sha256((clave_hash or "").encode("utf-8")).hexdigest()[:16]


def _codigo_acceso_esperado() -> str:
    return os.environ.get("LOGIN_ACCESS_CODE", "7337").strip()


def _clave_secreta() -> str:
    """SECRET_KEY desde el entorno o una clave aleatoria persistida en data/."""
    clave = os.environ.get("SECRET_KEY") or os.environ.get("FLASK_SECRET_KEY")
    if clave:
        return clave
    archivo = RAIZ / "data" / ".secret_key"
    if archivo.exists():
        return archivo.read_text(encoding="utf-8").strip()
    clave = secrets.token_hex(32)
    archivo.parent.mkdir(parents=True, exist_ok=True)
    archivo.write_text(clave, encoding="utf-8")
    try:
        archivo.chmod(0o600)
    except OSError:
        pass
    return clave


def _ip_cliente():
    """IP del cliente. Tras el túnel/proxy local se toma la cabecera, solo si el salto directo es loopback."""
    directa = request.remote_addr or ""
    if directa in ("127.0.0.1", "::1"):
        reenviada = (request.headers.get("CF-Connecting-IP")
                     or (request.headers.get("X-Forwarded-For") or "").split(",")[0]).strip()
        if reenviada:
            return reenviada[:45]
    return directa[:45]


def _fijar_origen(conn):
    """Deja ip y navegador en el contexto de sesión SQL: la auditoría los toma por DEFAULT."""
    cur = conn.cursor()
    for clave, valor in (("ip", _ip_cliente()), ("agente", (request.headers.get("User-Agent") or "")[:200])):
        cur.execute("EXEC sp_set_session_context @key = %s, @value = %s", (clave, valor))
    cur.close()


def conexion():
    """Una conexión por petición, cerrada en teardown."""
    if "db" not in g:
        g.db = conectar()
        _fijar_origen(g.db)
    return g.db


def usuario_actual():
    return session.get("usuario")


def permisos_actuales() -> set[str]:
    return set((usuario_actual() or {}).get("permisos") or [])


def tiene(permiso: str) -> bool:
    return permiso in permisos_actuales()


def sedes_del_usuario() -> list[dict]:
    return list((usuario_actual() or {}).get("sedes") or [])


def sede_activa():
    """Sede elegida en la barra superior; siempre una de las sedes del usuario."""
    sedes = sedes_del_usuario()
    if not sedes:
        return None
    elegida = session.get("sede_id")
    for s in sedes:
        if s["id"] == elegida:
            return s
    session["sede_id"] = sedes[0]["id"]
    return sedes[0]


def requiere(permiso):
    """Exige sesión iniciada y el permiso indicado (comprobado en el servidor)."""
    def decorador(vista):
        @wraps(vista)
        def envoltura(*args, **kwargs):
            if not usuario_actual():
                return redirect(url_for("login", next=request.path))
            if permiso not in permisos_actuales():
                abort(403)
            return vista(*args, **kwargs)
        return envoltura
    return decorador


def _auditar(accion, entidad=None, entidad_id=None, detalle=None, confirmar=True):
    """Registra en auditoría. Estricta: si falla, el error sube y la acción no se confirma.

    Para acciones de escritura se llama con confirmar=False ANTES del commit, de modo que acción y
    auditoría se confirman juntas o se revierten juntas.
    """
    u = usuario_actual() or {}
    sede = sede_activa() or {}
    svc.auditar(conexion(), u.get("id"), sede.get("id"), accion, entidad, entidad_id, detalle,
                confirmar=confirmar)


def _auditar_o_registrar(accion, entidad=None, entidad_id=None, detalle=None):
    """Solo para eventos que no cambian datos (logout, acceso denegado): el resultado ya es seguro
    (sesión cerrada, acceso negado) aunque la auditoría falle; el fallo queda en el log."""
    try:
        _auditar(accion, entidad, entidad_id, detalle)
    except Exception:
        conexion().rollback()
        log.exception("No se pudo registrar auditoría: %s", accion)


# ---------------------------------------------------------------------------
# Búsquedas y consultas de la sede activa
# ---------------------------------------------------------------------------
def _buscar_libros(texto="", area="", limite=20, pagina=1, solo_disponibles=False):
    """Catálogo de la sede activa (título, autor, materias o ISBN)."""
    sede = sede_activa()
    if not sede:
        return [], 0
    # Los títulos digitales (url_digital) son de la Biblioteca Virtual: se ven en todas las sedes.
    fisico = "e.sede_id = %s AND e.estado <> 'baja'"
    if solo_disponibles:
        fisico += " AND e.estado = 'disponible'"
    filtros = [f"(({fisico}) OR l.url_digital IS NOT NULL)"]
    params = [sede["id"]]
    texto = (texto or "").strip()
    if texto:
        filtros.append("(l.titulo LIKE %s OR l.autores LIKE %s OR l.materias LIKE %s OR l.isbn LIKE %s)")
        comodin = f"%{texto}%"
        params.extend([comodin] * 4)
    if area:
        filtros.append("l.area = %s")
        params.append(area)
    donde = " AND ".join(filtros)
    fila = consultar(conexion(),
                     f"SELECT COUNT(DISTINCT l.id) AS total FROM libros l "
                     f"LEFT JOIN ejemplares e ON e.libro_id = l.id WHERE {donde}", tuple(params))[0]
    total = fila["total"] or 0
    offset = max(0, (pagina - 1) * limite)
    libros = consultar(
        conexion(),
        "SELECT l.id, l.titulo, l.subtitulo, l.autores, l.anio_primera_edicion, "
        "       l.editorial, l.area, l.portada_url, l.isbn, l.url_digital, "
        "       SUM(CASE WHEN e.estado = 'disponible' AND e.sede_id = %s THEN 1 ELSE 0 END) AS disponibles, "
        "       COUNT(e.id) AS ejemplares "
        "FROM libros l LEFT JOIN ejemplares e ON e.libro_id = l.id "
        f"WHERE {donde} "
        "GROUP BY l.id, l.titulo, l.subtitulo, l.autores, l.anio_primera_edicion, "
        "         l.editorial, l.area, l.portada_url, l.isbn, l.url_digital "
        "ORDER BY l.titulo OFFSET %s ROWS FETCH NEXT %s ROWS ONLY",
        tuple([sede["id"]] + params + [offset, limite]))
    return libros, total


def _areas_disponibles():
    sede = sede_activa()
    if not sede:
        return []
    filas = consultar(conexion(),
                      "SELECT DISTINCT l.area FROM libros l "
                      "LEFT JOIN ejemplares e ON e.libro_id = l.id "
                      "WHERE ((e.sede_id = %s AND e.estado <> 'baja') OR l.url_digital IS NOT NULL) "
                      "AND l.area IS NOT NULL ORDER BY l.area",
                      (sede["id"],))
    return [f["area"] for f in filas]


def _detalle_libro(libro_id):
    sede = sede_activa()
    if not sede:
        return None
    filas = consultar(conexion(),
                      "SELECT l.*, "
                      "  (SELECT COUNT(*) FROM ejemplares e WHERE e.libro_id = l.id AND e.sede_id = %s) AS ejemplares, "
                      "  (SELECT COUNT(*) FROM ejemplares e WHERE e.libro_id = l.id AND e.sede_id = %s AND e.estado = 'disponible') AS disponibles "
                      "FROM libros l WHERE l.id = %s", (sede["id"], sede["id"], libro_id))
    return filas[0] if filas else None


def _ejemplares_libro(libro_id):
    sede = sede_activa()
    if not sede:
        return []
    return consultar(conexion(),
                     "SELECT e.id, e.codigo, e.estado, s.nombre AS sede "
                     "FROM ejemplares e JOIN sedes s ON s.id = e.sede_id "
                     "WHERE e.libro_id = %s AND e.sede_id = %s ORDER BY e.codigo",
                     (libro_id, sede["id"]))


def _socios_de_sede(solo_activos=True, texto=""):
    sede = sede_activa()
    if not sede:
        return []
    filtros = ["s.sede_id = %s"]
    params = [sede["id"]]
    if solo_activos:
        filtros.append("s.activo = 1")
    texto = (texto or "").strip()
    if texto:
        filtros.append("(s.nombre LIKE %s OR s.codigo LIKE %s OR s.dni LIKE %s)")
        params.extend([f"%{texto}%"] * 3)
    return consultar(conexion(),
                     "SELECT s.*, (SELECT COUNT(*) FROM prestamos p WHERE p.socio_id = s.id "
                     "             AND p.fecha_devolucion IS NULL) AS activos "
                     "FROM socios s WHERE " + " AND ".join(filtros) + " ORDER BY s.nombre",
                     tuple(params))


def _resumen_sede():
    sede = sede_activa()
    if not sede:
        return {}
    return svc.resumen_sede(conexion(), sede["id"])


def _prestamos(solo_vencidos=False, limite=100):
    sede = sede_activa()
    if not sede:
        return []
    condicion = "AND p.fecha_vencimiento < CAST(GETDATE() AS DATE)" if solo_vencidos else ""
    return consultar(conexion(),
                     "SELECT p.id, p.fecha_prestamo, p.fecha_vencimiento, p.fecha_devolucion, p.renovaciones, "
                     "       s.nombre AS socio, s.codigo AS socio_codigo, s.carrera, "
                     "       l.titulo, e.codigo AS ejemplar, "
                     "       DATEDIFF(DAY, p.fecha_vencimiento, CAST(GETDATE() AS DATE)) AS dias_atraso "
                     "FROM prestamos p "
                     "JOIN socios s ON s.id = p.socio_id "
                     "JOIN ejemplares e ON e.id = p.ejemplar_id "
                     "JOIN libros l ON l.id = e.libro_id "
                     "WHERE p.sede_id = %s AND p.fecha_devolucion IS NULL " + condicion +
                     " ORDER BY p.fecha_vencimiento, s.nombre",
                     (sede["id"],))[:limite]


def _ultimos_movimientos(limite=8):
    sede = sede_activa()
    if not sede:
        return []
    return consultar(conexion(),
                     "SELECT TOP (%s) p.id, p.fecha_prestamo, p.fecha_devolucion, "
                     "       s.nombre AS socio, l.titulo "
                     "FROM prestamos p JOIN socios s ON s.id=p.socio_id "
                     "JOIN ejemplares e ON e.id=p.ejemplar_id JOIN libros l ON l.id=e.libro_id "
                     "WHERE p.sede_id=%s ORDER BY p.id DESC", (limite, sede["id"]))


# ---------------------------------------------------------------------------
# IA: instancias reutilizadas por proceso
# ---------------------------------------------------------------------------
def _recomendador():
    from flask import current_app
    app = current_app._get_current_object()
    if "recomendador" in app.extensions:
        return app.extensions["recomendador"]
    try:
        instancia = Recomendador()
    except Exception:
        log.exception("No se pudo crear el recomendador")
        instancia = None
    app.extensions["recomendador"] = instancia
    return instancia


def _asistente():
    from flask import current_app
    app = current_app._get_current_object()
    if "asistente" in app.extensions:
        return app.extensions["asistente"]
    rec = _recomendador()
    instancia = None
    if rec is not None:
        try:
            instancia = Asistente(rec)
        except Exception:
            log.exception("No se pudo crear el asistente")
    app.extensions["asistente"] = instancia
    return instancia


def _recomendaciones(metodo, *args, **kwargs):
    rec = _recomendador()
    if rec is None:
        return []
    try:
        return getattr(rec, metodo)(*args, **kwargs) or []
    except Exception:
        log.exception("Recomendador.%s falló", metodo)
        return []


def _enriquecer_recomendaciones(recomendaciones):
    """Añade portada, año, área y disponibilidad a las recomendaciones de la IA."""
    ids = [r.get("libro_id") for r in recomendaciones or [] if r.get("libro_id")]
    if not ids:
        return recomendaciones or []
    sede = sede_activa()
    if not sede:
        return recomendaciones or []
    marcas = ",".join(["%s"] * len(ids))
    filas = consultar(conexion(),
                      f"SELECT l.id, l.titulo, l.autores, l.anio_primera_edicion, l.area, l.portada_url, "
                      f" (SELECT COUNT(*) FROM ejemplares e WHERE e.libro_id=l.id AND e.sede_id=%s "
                      f"  AND e.estado='disponible') AS disponibles "
                      f"FROM libros l WHERE l.id IN ({marcas})",
                      tuple([sede["id"]] + ids))
    mapa = {f["id"]: f for f in filas}
    salida = []
    for recomendacion in recomendaciones:
        datos = dict(recomendacion)
        extra = mapa.get(recomendacion.get("libro_id"), {})
        datos.update({k: v for k, v in extra.items() if k != "id"})
        datos["id"] = recomendacion.get("libro_id")
        salida.append(datos)
    return salida


def _libro_por_id(libro_id):
    sede = sede_activa()
    if not sede:
        return None
    filas = consultar(conexion(),
                      "SELECT l.id, l.titulo, l.autores, l.area, l.portada_url, "
                      " (SELECT COUNT(*) FROM ejemplares e WHERE e.libro_id=l.id AND e.sede_id=%s "
                      "  AND e.estado='disponible') AS disponibles "
                      "FROM libros l WHERE l.id=%s", (sede["id"], libro_id))
    return filas[0] if filas else None


# ---------------------------------------------------------------------------
# Fábrica de la aplicación
# ---------------------------------------------------------------------------
def create_app():
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = _clave_secreta()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    )

    @app.before_request
    def _csrf_y_sede():
        # SIGECQ RT-05: expiración de sesión por inactividad y duración máxima.
        u = session.get("usuario")
        if u and u.get("id"):
            ahora = time.time()
            idle_seg = int(os.environ.get("SESSION_IDLE_MINUTES", "30")) * 60
            max_seg = int(os.environ.get("SESSION_MAX_HOURS", "8")) * 3600
            inicio = session.get("_inicio_ts", ahora)
            ultimo = session.get("_ultimo_ts", ahora)
            if (ahora - ultimo) > idle_seg or (ahora - inicio) > max_seg:
                session.clear()
                flash("Tu sesión expiró por inactividad. Inicia sesión nuevamente.", "error")
                u = None
            else:
                session["_ultimo_ts"] = ahora
        # SIGECQ RT-06: revalidar usuario activo, contraseña vigente, permisos y sedes contra la BD.
        if u and u.get("id"):
            filas = consultar(
                conexion(),
                "SELECT u.id, u.usuario, u.nombre, u.rol_id, u.activo, u.clave_hash, u.socio_id, r.nombre AS rol "
                "FROM usuarios u JOIN roles r ON r.id = u.rol_id WHERE u.id = %s",
                (u["id"],),
            )
            fp_actual = _huella_clave(filas[0]["clave_hash"]) if filas else ""
            fp_sesion = session.get("_clave_fp") or ""
            if not filas or not filas[0]["activo"] or (fp_sesion and not hmac.compare_digest(fp_sesion, fp_actual)):
                session.clear()
            else:
                f = filas[0]
                if not fp_sesion:
                    session["_clave_fp"] = fp_actual
                permisos = sorted(
                    p["codigo"] for p in consultar(
                        conexion(),
                        "SELECT p.codigo FROM permisos p "
                        "JOIN rol_permiso rp ON rp.permiso_id = p.id WHERE rp.rol_id = %s",
                        (f["rol_id"],),
                    )
                )
                sedes = consultar(
                    conexion(),
                    "SELECT s.id, s.nombre FROM sedes s "
                    "JOIN usuario_sede us ON us.sede_id = s.id "
                    "WHERE us.usuario_id = %s AND s.activa = 1 ORDER BY s.nombre",
                    (f["id"],),
                )
                session["usuario"] = {
                    "id": f["id"], "usuario": f["usuario"],
                    "nombre": f["nombre"] or f["usuario"],
                    "rol": f["rol"], "rol_id": f["rol_id"],
                    "socio_id": f["socio_id"],
                    "permisos": permisos,
                    "sedes": [{"id": s["id"], "nombre": s["nombre"]} for s in sedes],
                }
        # Token CSRF por sesión para todos los formularios.
        session.setdefault("_csrf", secrets.token_urlsafe(32))
        if request.method == "POST":
            enviado = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not enviado or enviado != session.get("_csrf"):
                abort(400, description="Token CSRF inválido o ausente.")

    @app.after_request
    def _cabeceras_seguridad(resp):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' https: data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; base-uri 'self'",
        )
        return resp

    @app.teardown_appcontext
    def _cerrar(_exc=None):
        db = g.pop("db", None)
        if db is not None:
            try:
                db.close()
            except Exception:
                pass

    @app.context_processor
    def _inyectar():
        u = usuario_actual()
        sede = sede_activa()
        badges = {"vencidos": 0, "multas": 0, "notificaciones": 0}
        if u and sede:
            try:
                sid = sede["id"]
                if tiene("moroso.ver"):
                    badges["vencidos"] = consultar(
                        conexion(),
                        "SELECT COUNT(*) AS n FROM prestamos WHERE sede_id = %s "
                        "AND fecha_devolucion IS NULL AND fecha_vencimiento < CAST(GETDATE() AS DATE)",
                        (sid,),
                    )[0]["n"]
                if tiene("moroso.ver"):
                    if consultar(conexion(), "SELECT OBJECT_ID('notificaciones', 'U') AS oid")[0]["oid"] is not None:
                        badges["notificaciones"] = consultar(
                            conexion(),
                            "SELECT COUNT(*) AS n FROM notificaciones WHERE sede_id = %s AND estado = 'pendiente'",
                            (sid,),
                        )[0]["n"]
                if tiene("moroso.ver"):
                    badges["multas"] = consultar(
                        conexion(),
                        "SELECT COUNT(*) AS n FROM multas m JOIN prestamos p ON p.id = m.prestamo_id "
                        "WHERE p.sede_id = %s AND m.pagada = 0",
                        (sid,),
                    )[0]["n"]
            except Exception:
                pass
        return {
            "usuario": u,
            "sede_activa": sede,
            "sedes_usuario": sedes_del_usuario(),
            "csrf_token": session.get("_csrf", ""),
            "tiene": tiene,
            "url_inicio": _pagina_inicio,
            "badges": badges,
            "anio_actual": date.today().year,
            "hoy": date.today(),
        }

    @app.template_filter("fecha")
    def _fecha(valor):
        if valor is None:
            return "—"
        if isinstance(valor, (datetime, date)):
            return valor.strftime("%d/%m/%Y")
        return str(valor)[:10]

    @app.template_filter("hora")
    def _hora(valor):
        if isinstance(valor, datetime):
            return valor.strftime("%d/%m/%Y %H:%M")
        return _fecha(valor)

    # -- Autenticación ------------------------------------------------------
    @app.route("/")
    def inicio():
        return redirect(_pagina_inicio() if usuario_actual() else url_for("login"))

    limitador_login = web_publico.RateLimiter(max_intentos=5, ventana_seg=300)
    limitador_ip = web_publico.RateLimiter(max_intentos=10, ventana_seg=300)
    app.extensions["login_rate_limiter"] = limitador_login

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if usuario_actual():
            return redirect(_pagina_inicio())
        error = None
        if request.method == "POST":
            usuario = (request.form.get("usuario") or "").strip()
            clave = request.form.get("clave") or ""
            codigo_acceso = (request.form.get("codigo_acceso") or "").strip()
            ip = request.remote_addr or "local"
            llave = f"{ip}:{usuario.lower()}"
            llave_ip = f"ip:{ip}"
            espera = max(limitador_login.bloqueado(llave), limitador_ip.bloqueado(llave_ip))
            if espera > 0:
                _auditar("login.bloqueado", "usuario", None, f"Rate limit para {usuario} ({espera}s)")
                error = f"Demasiados intentos fallidos. Espera {espera} segundos e intenta nuevamente."
                return render_template("login.html", error=error, next=request.args.get("next", "")), 429
            codigo_valido = hmac.compare_digest(codigo_acceso, _codigo_acceso_esperado())
            datos = None
            if codigo_valido:
                try:
                    datos = svc.verificar_login(conexion(), usuario, clave)
                except ReglaNegocio as exc:
                    error = str(exc)
                except Exception:
                    log.exception("Error de login")
                    error = "No se pudo validar el acceso. Verifica la base de datos."
            else:
                _auditar("login.fallido", "usuario", None, f"Código de verificación inválido para {usuario}")
            if datos:
                limitador_login.limpiar(llave)
                limitador_ip.limpiar(llave_ip)
                hash_fila = consultar(conexion(), "SELECT clave_hash FROM usuarios WHERE id = %s", (datos["id"],))
                clave_fp = _huella_clave(hash_fila[0]["clave_hash"]) if hash_fila else ""
                session.clear()
                session["usuario"] = {
                    "id": datos["id"], "usuario": datos["usuario"],
                    "nombre": datos.get("nombre") or datos["usuario"],
                    "rol": datos.get("rol"), "rol_id": datos.get("rol_id"),
                    "socio_id": datos.get("socio_id"),
                    "permisos": sorted(datos.get("permisos") or []),
                    "sedes": [{"id": s["id"], "nombre": s["nombre"]} for s in (datos.get("sedes") or [])],
                }
                session["_csrf"] = secrets.token_urlsafe(32)
                session["_clave_fp"] = clave_fp
                ahora = time.time()
                session["_inicio_ts"] = ahora
                session["_ultimo_ts"] = ahora
                destino = _destino_seguro(
                    request.args.get("next") or request.form.get("next"),
                    _pagina_inicio(),
                )
                return redirect(destino)
            limitador_login.registrar_fallo(llave)
            limitador_ip.registrar_fallo(llave_ip)
            error = error or "Usuario, contraseña o código de verificación incorrectos."
        return render_template("login.html", error=error, next=request.args.get("next", ""))

    @app.route("/logout", methods=["POST"])
    def logout():
        if not usuario_actual():
            return redirect(url_for("login"))
        u = usuario_actual() or {}
        nombre = u.get("usuario")
        _auditar_o_registrar("logout", "usuario", u.get("id"), f"Cierre de sesión de {nombre}")
        session.clear()
        flash(f"Sesión cerrada ({nombre}).", "ok")
        return redirect(url_for("login"))

    @app.route("/sede", methods=["POST"])
    def cambiar_sede():
        if not usuario_actual():
            return redirect(url_for("login"))
        try:
            sede_id = int(request.form.get("sede_id", "0"))
        except ValueError:
            abort(400)
        if not any(s["id"] == sede_id for s in sedes_del_usuario()):
            abort(403, description="No tienes acceso a esa sede.")
        session["sede_id"] = sede_id
        _auditar("sede.cambiar", "sede", sede_id)
        flash("Sede activa actualizada.", "ok")
        destino = _destino_seguro(request.form.get("volver"), _pagina_inicio())
        return redirect(destino)

    # -- Panel --------------------------------------------------------------
    @app.route("/panel")
    @requiere("reporte.ver")
    def panel():
        sede = sede_activa()
        stats = ops.estadisticas_panel(conexion(), sede["id"]) if sede else {"por_mes": [], "por_area": [], "por_carrera": []}
        morosos = tiene("moroso.ver")
        return render_template("panel.html", resumen=_resumen_sede(),
                               vencidos=_prestamos(solo_vencidos=True, limite=10) if morosos else [],
                               movimientos=_ultimos_movimientos() if tiene("socio.ver") else [], stats=stats)

    # -- Catálogo -----------------------------------------------------------
    @app.route("/catalogo")
    @requiere("catalogo.ver")
    def catalogo():
        texto = request.args.get("q", "").strip()
        area = request.args.get("area", "").strip()
        inteligente = request.args.get("inteligente") == "1" and bool(texto)
        solo_disponibles = request.args.get("disponibles") == "1"
        try:
            pagina = max(1, int(request.args.get("pagina", "1")))
        except ValueError:
            pagina = 1
        limite = 20
        total = 0
        recomendaciones = []
        if inteligente:
            recomendaciones = _enriquecer_recomendaciones(
                _recomendaciones("buscar", texto, k=40 if (area or solo_disponibles) else 20,
                                 sede_id=(sede_activa() or {}).get("id")))
            if area:
                recomendaciones = [r for r in recomendaciones if r.get("area") == area]
            if solo_disponibles:
                recomendaciones = [r for r in recomendaciones if (r.get("disponibles") or 0) > 0]
            recomendaciones = recomendaciones[:20]
            libros = recomendaciones
            total = len(libros)
        else:
            libros, total = _buscar_libros(texto, area, limite, pagina, solo_disponibles=solo_disponibles)
        paginas = max(1, (total + limite - 1) // limite)
        return render_template("catalogo.html", libros=libros, total=total,
                               pagina=pagina, paginas=paginas, texto=texto, area=area,
                               areas=_areas_disponibles(), inteligente=inteligente,
                               solo_disponibles=solo_disponibles,
                               recomendaciones=recomendaciones)

    @app.route("/libro/<int:libro_id>")
    @requiere("catalogo.ver")
    def libro(libro_id):
        datos = _detalle_libro(libro_id)
        if not datos:
            abort(404)
        similares = _enriquecer_recomendaciones(_recomendaciones("similares", libro_id, k=8))
        tambien = _enriquecer_recomendaciones(_recomendaciones("tambien_prestaron", libro_id, k=8))
        sede = sede_activa()
        return render_template("libro.html", libro=datos, ejemplares=_ejemplares_libro(libro_id),
                               similares=similares, tambien=tambien,
                               en_cola=ext.reservas_de_libro(conexion(), libro_id, sede["id"]) if sede else 0,
                               mi_estado=acceso.estado_libro_lector(
                                   conexion(), libro_id, usuario_actual()["socio_id"])
                               if tiene("mi.cuenta") and usuario_actual().get("socio_id") else None)

    # -- Préstamos ----------------------------------------------------------
    @app.route("/prestamos")
    @requiere("prestamo.ver")
    def prestamos():
        activos = _prestamos()
        # La mora es información restringida: sin moroso.ver no se señala ni se cuenta.
        vencidos = ([p for p in activos if (p.get("dias_atraso") or 0) > 0]
                    if tiene("moroso.ver") else [])
        return render_template("prestamos.html", activos=activos, vencidos=vencidos,
                               historial=_historial_reciente())

    @app.route("/prestamos/registrar", methods=["POST"])
    @requiere("prestamo.registrar")
    def prestamo_registrar():
        try:
            codigo = request.form.get("codigo", "").strip()
            if codigo:
                fila = consultar(conexion(), "SELECT id FROM ejemplares WHERE codigo = %s", (codigo,))
                if not fila:
                    raise ReglaNegocio(f"No existe el ejemplar con código {codigo}.")
                ejemplar_id = fila[0]["id"]
            else:
                ejemplar_id = int(request.form.get("ejemplar_id", "0"))
            socio_id = int(request.form.get("socio_id", "0"))
            sede = sede_activa()
            u = usuario_actual()
            if not sede:
                raise ReglaNegocio("No hay una sede activa seleccionada.")
            ext.prestar(conexion(), ejemplar_id, socio_id, u["id"], sede["id"])
            flash("Préstamo registrado correctamente. Plazo: 7 días.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al registrar préstamo")
            flash("No se pudo registrar el préstamo.", "error")
        return redirect(_destino_seguro(request.form.get("volver"), url_for("prestamos")))

    @app.route("/prestamos/<int:prestamo_id>/devolver", methods=["POST"])
    @requiere("prestamo.devolver")
    def prestamo_devolver(prestamo_id):
        try:
            u = usuario_actual()
            sede = sede_activa()
            if not sede:
                raise ReglaNegocio("No hay una sede activa seleccionada.")
            resultado = ext.devolver(conexion(), prestamo_id, u["id"], sede_id=sede["id"])
            flash("Devolución registrada.", "ok")
            if resultado["multa"]:
                flash(f"Devolución con atraso: multa de S/ {resultado['multa']} registrada.", "error")
            if resultado["reserva_para"]:
                flash(f"El ejemplar quedó apartado para {resultado['reserva_para']} (reserva).", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al registrar devolución")
            flash("No se pudo registrar la devolución.", "error")
        return redirect(_destino_seguro(request.form.get("volver"), url_for("prestamos")))

    # -- Socios -------------------------------------------------------------
    @app.route("/socios")
    @requiere("socio.ver")
    def socios():
        texto = request.args.get("q", "").strip()
        ver_inactivos = request.args.get("inactivos") == "1"
        return render_template("socios.html",
                               socios=_socios_de_sede(solo_activos=not ver_inactivos, texto=texto),
                               texto=texto, ver_inactivos=ver_inactivos)

    @app.route("/socios/nuevo", methods=["GET", "POST"])
    @requiere("socio.ver")
    def socio_nuevo():
        if request.method == "POST":
            if not tiene("socio.editar"):
                abort(403)
            return _guardar_socio(None)
        if not tiene("socio.editar"):
            abort(403)
        return render_template("socio_form.html", socio=None)

    @app.route("/socios/<int:socio_id>")
    @requiere("socio.ver")
    def socio_detalle(socio_id):
        socio = _socio(socio_id)
        if not socio:
            abort(404)
        historial = consultar(conexion(),
                              "SELECT p.*, l.titulo, e.codigo AS ejemplar "
                              "FROM prestamos p JOIN ejemplares e ON e.id=p.ejemplar_id "
                              "JOIN libros l ON l.id=e.libro_id "
                              "WHERE p.socio_id=%s ORDER BY p.id DESC", (socio_id,))
        recomendados = _enriquecer_recomendaciones(_recomendaciones("para_socio", socio_id, k=10))
        return render_template("socio_detalle.html", socio=socio, historial=historial,
                               recomendados=recomendados)

    @app.route("/socios/<int:socio_id>/editar", methods=["GET", "POST"])
    @requiere("socio.ver")
    def socio_editar(socio_id):
        if not tiene("socio.editar"):
            abort(403)
        socio = _socio(socio_id)
        if not socio:
            abort(404)
        if request.method == "POST":
            return _guardar_socio(socio_id)
        return render_template("socio_form.html", socio=socio)

    # -- Asistente IA -------------------------------------------------------
    @app.route("/asistente")
    @requiere("ia.usar")
    def asistente():
        return render_template("asistente.html", ia_disponible=_recomendador() is not None)

    @app.route("/api/asistente", methods=["POST"])
    @requiere("ia.usar")
    def api_asistente():
        datos = request.get_json(silent=True) or {}
        pregunta = (datos.get("pregunta") or "").strip()
        if not pregunta:
            return jsonify({"error": "Escribe una pregunta."}), 400
        try:
            socio_id = int(datos["socio_id"]) if datos.get("socio_id") else None
        except (TypeError, ValueError):
            socio_id = None
        if tiene("mi.cuenta") and not tiene("socio.ver"):
            socio_id = (usuario_actual() or {}).get("socio_id")  # nunca el de otro socio
        sede = sede_activa()
        ia = _asistente()
        if ia is None:
            rec = _recomendador()
            if rec is None:
                return jsonify({"texto": "El módulo de IA todavía no está disponible.",
                                "libros": [], "modelo": "no disponible"})
            libros = _enriquecer_recomendaciones(
                _recomendaciones("buscar", pregunta, k=6, sede_id=(sede or {}).get("id")))
            texto = ("Encontré estos títulos relacionados en tu sede. "
                     "El asistente conversacional aún no está instalado, así que te muestro la búsqueda semántica.")
            return jsonify({"texto": texto, "libros": _serializar_libros(libros),
                            "modelo": "recomendador local"})
        try:
            respuesta = ia.responder(pregunta, socio_id=socio_id,
                                     sede_id=(sede or {}).get("id"))
            return jsonify({"texto": respuesta.get("texto", ""),
                            "libros": _serializar_libros(respuesta.get("libros") or []),
                            "modelo": respuesta.get("modelo", "desconocido")})
        except Exception:
            log.exception("Fallo del asistente")
            return jsonify({"texto": "El asistente no pudo responder en este momento. Intenta otra vez.",
                            "libros": [], "modelo": "error"}), 200

    # -- Administración: usuarios ------------------------------------------
    @app.route("/admin/usuarios", methods=["GET", "POST"])
    @requiere("usuario.admin")
    def admin_usuarios():
        form_usuario = {}
        if request.method == "POST":
            usuario = (request.form.get("usuario") or "").strip()
            nombre = (request.form.get("nombre") or "").strip()
            clave = request.form.get("clave") or ""
            rol_raw = request.form.get("rol_id", "0")
            sedes_raw = request.form.getlist("sedes")
            socio_raw = request.form.get("socio_id", "")
            form_usuario = {
                "usuario": usuario, "nombre": nombre,
                "rol_id": int(rol_raw) if rol_raw.isdigit() else 0,
                "sedes": [int(x) for x in sedes_raw if x.isdigit()],
                "socio_id": int(socio_raw) if socio_raw.isdigit() else None,
            }
            try:
                rol_id = form_usuario["rol_id"]
                sedes_ids = form_usuario["sedes"]
                lector = acceso._rol_es_lector(conexion(), rol_id)
                if not usuario or not nombre or not clave or not rol_id or not (sedes_ids or lector):
                    raise ReglaNegocio("Completa usuario, nombre, clave, rol y al menos una sede.")
                acceso.crear_cuenta(conexion(), usuario, nombre, clave, rol_id, sedes_ids,
                                    form_usuario["socio_id"], (usuario_actual() or {}).get("id"))
                flash(f"Usuario «{usuario}» creado.", "ok")
                return redirect(url_for("admin_usuarios"))
            except ReglaNegocio as exc:
                conexion().rollback()
                flash(str(exc), "error")
            except Exception:
                conexion().rollback()
                log.exception("Error al crear usuario")
                flash("No se pudo crear el usuario.", "error")
        def _entero(clave):
            valor = request.args.get(clave, "")
            return int(valor) if valor.isdigit() else None
        filtro = {"q": (request.args.get("q") or "").strip(), "rol": _entero("rol"),
                  "sede": _entero("sede"), "estado": request.args.get("estado", "")}
        return render_template("admin_usuarios.html", filtro=filtro,
                               usuarios=_usuarios(filtro["q"], filtro["rol"], filtro["sede"], filtro["estado"]),
                               roles=_roles(), sedes=_sedes_todas(),
                               roles_lector=_roles_lector(), socios_libres=_socios_sin_cuenta(),
                               form_usuario=form_usuario)

    @app.route("/admin/usuarios/<int:usuario_id>/rol", methods=["POST"])
    @requiere("usuario.admin")
    def admin_usuario_rol(usuario_id):
        if usuario_actual() and usuario_actual()["id"] == usuario_id:
            flash("No puedes cambiar tu propio rol.", "error")
            return redirect(url_for("admin_usuarios"))
        try:
            rol_id = int(request.form.get("rol_id", "0"))
            if not rol_id:
                raise ReglaNegocio("Selecciona un rol.")
            if acceso.es_ultimo_administrador(conexion(), usuario_id):
                raise ReglaNegocio("Es el único administrador activo: no se le puede cambiar el rol.")
            svc.cambiar_rol(conexion(), usuario_id, rol_id, (usuario_actual() or {}).get("id"))
            flash("Rol actualizado.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al cambiar rol")
            flash("No se pudo cambiar el rol.", "error")
        return redirect(url_for("admin_usuarios"))

    @app.route("/admin/usuarios/<int:usuario_id>/sedes", methods=["POST"])
    @requiere("usuario.admin")
    def admin_usuario_sedes(usuario_id):
        sedes_ids = list(dict.fromkeys(int(x) for x in request.form.getlist("sedes") if x.isdigit()))
        if not sedes_ids:
            flash("El usuario debe tener al menos una sede.", "error")
            return redirect(url_for("admin_usuarios"))
        existentes = consultar(
            conexion(),
            "SELECT id FROM sedes WHERE id IN (" + ",".join(["%s"] * len(sedes_ids)) + ")",
            tuple(sedes_ids),
        )
        if len(existentes) != len(sedes_ids):
            flash("Alguna de las sedes seleccionadas no existe.", "error")
            return redirect(url_for("admin_usuarios"))
        cur = conexion().cursor()
        try:
            cur.execute("DELETE FROM usuario_sede WHERE usuario_id=%s", (usuario_id,))
            cur.executemany("INSERT INTO usuario_sede (usuario_id, sede_id) VALUES (%s,%s)",
                            [(usuario_id, sid) for sid in sedes_ids])
            _auditar("usuario.sedes", "usuario", usuario_id, f"sedes={sedes_ids}", confirmar=False)
            conexion().commit()
            flash("Sedes del usuario actualizadas.", "ok")
        except Exception:
            conexion().rollback()
            log.exception("Error al cambiar sedes de usuario")
            flash("No se pudieron actualizar las sedes.", "error")
        finally:
            cur.close()
        return redirect(url_for("admin_usuarios"))

    @app.route("/admin/usuarios/<int:usuario_id>/estado", methods=["POST"])
    @requiere("usuario.admin")
    def admin_usuario_estado(usuario_id):
        if usuario_actual() and usuario_actual()["id"] == usuario_id:
            flash("No puedes desactivar tu propio usuario.", "error")
            return redirect(url_for("admin_usuarios"))
        activo = 1 if request.form.get("activo") == "1" else 0
        if not activo and acceso.es_ultimo_administrador(conexion(), usuario_id):
            flash("Es el único administrador activo: no se puede desactivar.", "error")
            return redirect(url_for("admin_usuarios"))
        try:
            ejecutar(conexion(), "UPDATE usuarios SET activo=%s WHERE id=%s", (activo, usuario_id))
            _auditar("usuario.activar" if activo else "usuario.desactivar", "usuario", usuario_id, confirmar=False)
            conexion().commit()
            flash("Estado del usuario actualizado.", "ok")
        except Exception:
            conexion().rollback()
            log.exception("Error al cambiar estado de usuario")
            flash("No se pudo actualizar el usuario.", "error")
        return redirect(url_for("admin_usuarios"))

    def _admin_accion(accion, mensaje, volver):
        try:
            accion()
            flash(mensaje, "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error de administración")
            flash("No se pudo completar la operación.", "error")
        return redirect(url_for(volver))

    @app.route("/admin/usuarios/<int:usuario_id>/editar", methods=["POST"])
    @requiere("usuario.admin")
    def admin_usuario_editar(usuario_id):
        if (usuario_actual() or {}).get("id") == usuario_id:
            flash("Tu propia cuenta se cambia desde «Cambiar clave»; no puedes editar tu rol aquí.", "error")
            return redirect(url_for("admin_usuarios"))
        f = request.form
        rol = f.get("rol_id", "")
        socio = f.get("socio_id", "")
        return _admin_accion(
            lambda: acceso.editar_cuenta(
                conexion(), usuario_id, f.get("nombre", ""), int(rol) if rol.isdigit() else 0,
                [int(x) for x in f.getlist("sedes") if x.isdigit()],
                int(socio) if socio.isdigit() else None, (usuario_actual() or {}).get("id")),
            "Usuario actualizado.", "admin_usuarios")

    @app.route("/admin/usuarios/<int:usuario_id>/desactivar", methods=["POST"])
    @requiere("usuario.admin")
    def admin_usuario_desactivar(usuario_id):
        """SIGECQ: las cuentas no se borran; se inactivan y su historia queda."""
        if (usuario_actual() or {}).get("id") == usuario_id:
            flash("No puedes desactivar tu propia cuenta.", "error")
            return redirect(url_for("admin_usuarios"))
        return _admin_accion(
            lambda: acceso.desactivar_usuario(conexion(), usuario_id, (usuario_actual() or {}).get("id")),
            "Cuenta desactivada.", "admin_usuarios")

    # -- Administración: roles y permisos ----------------------------------
    @app.route("/admin/roles")
    @requiere("rol.admin")
    def admin_roles():
        roles = consultar(conexion(), "SELECT id, codigo, nombre, descripcion, activo FROM roles ORDER BY nombre")
        permisos = consultar(conexion(), "SELECT id, codigo, descripcion FROM permisos ORDER BY codigo")
        asignados = consultar(conexion(), "SELECT rol_id, permiso_id FROM rol_permiso")
        mapa = {(a["rol_id"], a["permiso_id"]) for a in asignados}
        return render_template("admin_roles.html", roles=roles, permisos=permisos,
                               mapa=mapa, total_usuarios=_contar_usuarios_por_rol())

    @app.route("/admin/roles/<int:rol_id>/permisos", methods=["POST"])
    @requiere("rol.admin")
    def admin_rol_permisos(rol_id):
        try:
            codigos = request.form.getlist("permisos")
            u = usuario_actual() or {}
            if u.get("rol_id") == rol_id and not {"rol.admin", "usuario.admin"}.issubset(set(codigos)):
                raise ReglaNegocio("No puedes quitar 'rol.admin' ni 'usuario.admin' a tu propio rol.")
            svc.set_permisos_rol(conexion(), rol_id, codigos, u.get("id"))
            flash("Permisos del rol actualizados.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al actualizar permisos")
            flash("No se pudieron actualizar los permisos.", "error")
        return redirect(url_for("admin_roles"))

    @app.route("/admin/roles/nuevo", methods=["POST"])
    @requiere("rol.admin")
    def admin_rol_nuevo():
        f = request.form
        return _admin_accion(
            lambda: acceso.crear_rol(conexion(), f.get("codigo", ""), f.get("nombre", ""),
                                     f.get("descripcion", ""), f.getlist("permisos"),
                                     (usuario_actual() or {}).get("id")),
            "Rol creado.", "admin_roles")

    @app.route("/admin/roles/<int:rol_id>/editar", methods=["POST"])
    @requiere("rol.admin")
    def admin_rol_editar(rol_id):
        f = request.form
        return _admin_accion(
            lambda: acceso.actualizar_rol(conexion(), rol_id, f.get("codigo", ""), f.get("nombre", ""),
                                          f.get("descripcion", ""), (usuario_actual() or {}).get("id")),
            "Rol actualizado.", "admin_roles")

    @app.route("/admin/roles/<int:rol_id>/estado", methods=["POST"])
    @requiere("rol.admin")
    def admin_rol_estado(rol_id):
        activo = request.form.get("activo") == "1"
        return _admin_accion(
            lambda: acceso.cambiar_estado_rol(conexion(), rol_id, activo,
                                              (usuario_actual() or {}).get("id")),
            "Rol activado." if activo else "Rol inactivado.", "admin_roles")

    @app.route("/admin/roles/<int:rol_id>/eliminar", methods=["POST"])
    @requiere("rol.admin")
    def admin_rol_eliminar(rol_id):
        return _admin_accion(
            lambda: acceso.eliminar_rol(conexion(), rol_id, (usuario_actual() or {}).get("id")),
            "Rol eliminado.", "admin_roles")

    # -- Administración: sedes ---------------------------------------------
    @app.route("/admin/sedes", methods=["GET", "POST"])
    @requiere("sede.admin")
    def admin_sedes():
        if request.method == "POST":
            try:
                nombre = (request.form.get("nombre") or "").strip()
                direccion = (request.form.get("direccion") or "").strip() or None
                if not nombre:
                    raise ReglaNegocio("El nombre de la sede es obligatorio.")
                ejecutar(conexion(), "INSERT INTO sedes (nombre, direccion, activa) VALUES (%s, %s, 1)",
                         (nombre, direccion))
                _auditar("sede.crear", "sede", None, nombre, confirmar=False)
                conexion().commit()
                flash(f"Sede «{nombre}» creada.", "ok")
            except ReglaNegocio as exc:
                conexion().rollback()
                flash(str(exc), "error")
            except Exception:
                conexion().rollback()
                log.exception("Error al crear sede")
                flash("No se pudo crear la sede (¿nombre repetido?).", "error")
            return redirect(url_for("admin_sedes"))
        return render_template("admin_sedes.html", sedes=_sedes_todas())

    @app.route("/admin/sedes/<int:sede_id>/estado", methods=["POST"])
    @requiere("sede.admin")
    def admin_sede_estado(sede_id):
        activa = 1 if request.form.get("activa") == "1" else 0
        try:
            ejecutar(conexion(), "UPDATE sedes SET activa=%s WHERE id=%s", (activa, sede_id))
            _auditar("sede.activar" if activa else "sede.desactivar", "sede", sede_id, confirmar=False)
            conexion().commit()
            flash("Estado de la sede actualizado.", "ok")
        except Exception:
            conexion().rollback()
            log.exception("Error al cambiar estado de sede")
            flash("No se pudo actualizar la sede.", "error")
        return redirect(url_for("admin_sedes"))

    # -- Auditoría ----------------------------------------------------------
    @app.route("/admin/auditoria")
    @requiere("auditoria.ver")
    def auditoria():
        filtros = ["(a.sede_id = %s OR a.sede_id IS NULL)"]
        sede = sede_activa()
        params = [sede["id"] if sede else None]
        usuario_txt = request.args.get("usuario", "").strip()
        accion = request.args.get("accion", "").strip()
        desde = request.args.get("desde", "").strip()
        hasta = request.args.get("hasta", "").strip()
        ip_txt = request.args.get("ip", "").strip()
        if ip_txt:
            filtros.append("a.ip LIKE %s")
            params.append(f"{ip_txt}%")
        if usuario_txt:
            filtros.append("(u.usuario LIKE %s OR u.nombre LIKE %s)")
            params.extend([f"%{usuario_txt}%"] * 2)
        if accion:
            filtros.append("a.accion LIKE %s")
            params.append(f"%{accion}%")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", desde):
            filtros.append("a.creado_en >= %s")
            params.append(desde)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", hasta):
            filtros.append("a.creado_en < DATEADD(DAY, 1, CAST(%s AS DATE))")
            params.append(hasta)
        try:
            pagina = max(1, int(request.args.get("pagina", "1")))
        except ValueError:
            pagina = 1
        limite = 50
        donde = " AND ".join(filtros)
        total = consultar(conexion(),
                          "SELECT COUNT(*) AS total FROM auditoria a "
                          "LEFT JOIN usuarios u ON u.id=a.usuario_id "
                          f"WHERE {donde}", tuple(params))[0]["total"] or 0
        filas = consultar(conexion(),
                          "SELECT a.*, u.usuario, u.nombre AS usuario_nombre, s.nombre AS sede "
                          "FROM auditoria a LEFT JOIN usuarios u ON u.id=a.usuario_id "
                          "LEFT JOIN sedes s ON s.id=a.sede_id "
                          f"WHERE {donde} ORDER BY a.id DESC "
                          "OFFSET %s ROWS FETCH NEXT %s ROWS ONLY",
                          tuple(params + [(pagina - 1) * limite, limite]))
        return render_template("auditoria.html", filas=filas, total=total, pagina=pagina,
                               paginas=max(1, (total + limite - 1) // limite),
                               filtro_usuario=usuario_txt, accion=accion, desde=desde, hasta=hasta,
                               ip=ip_txt)

    # -- Errores ------------------------------------------------------------
    @app.errorhandler(400)
    def _400(e):
        return render_template("error.html", codigo=400,
                               mensaje=getattr(e, "description", "Solicitud inválida.")), 400

    @app.errorhandler(403)
    def _403(_e):
        if usuario_actual():
            conexion().rollback()
            _auditar_o_registrar("acceso.denegado", "ruta", None, f"{request.method} {request.path}")
        return render_template("error.html", codigo=403,
                               mensaje="No tienes permiso para realizar esta acción."), 403

    @app.errorhandler(404)
    def _404(_e):
        return render_template("error.html", codigo=404,
                               mensaje="La página o el registro no existe."), 404

    @app.errorhandler(500)
    def _500(_e):
        return render_template("error.html", codigo=500,
                               mensaje="Ocurrió un error inesperado. Intenta nuevamente."), 500

    web_ext.registrar(app, requiere, conexion, sede_activa, usuario_actual, _destino_seguro)
    web_catalogo.registrar(app, requiere, conexion, sede_activa, usuario_actual, _destino_seguro)
    web_publico.registrar(app, requiere, conexion, sede_activa, usuario_actual, _destino_seguro)
    web_ops.registrar(app, requiere, conexion, sede_activa, usuario_actual, _destino_seguro)
    web_lector.registrar(app, requiere, conexion, sede_activa, usuario_actual, _destino_seguro)
    return app


def _pagina_inicio():
    """Primera pantalla según lo que el rol puede ver (el lector entra a su portal)."""
    if tiene("reporte.ver"):
        return url_for("panel")
    if tiene("mi.cuenta"):
        return url_for("mi_cuenta")
    if tiene("catalogo.ver"):
        return url_for("catalogo")
    return url_for("login")


def _destino_seguro(destino, por_defecto):
    """Solo permite redirigir a rutas internas (evita redirecciones abiertas)."""
    if not destino or "\\" in destino:
        return por_defecto
    partes = urlsplit(destino)
    if partes.scheme or partes.netloc or not destino.startswith("/") or destino.startswith("//"):
        return por_defecto
    return destino


# ---------------------------------------------------------------------------
# Pequeños auxiliares de administración / socios
# ---------------------------------------------------------------------------
def _historial_reciente():
    sede = sede_activa()
    if not sede:
        return []
    return consultar(conexion(),
                     "SELECT TOP (15) p.id, p.fecha_prestamo, p.fecha_devolucion, s.nombre AS socio, "
                     "l.titulo FROM prestamos p JOIN socios s ON s.id=p.socio_id "
                     "JOIN ejemplares e ON e.id=p.ejemplar_id JOIN libros l ON l.id=e.libro_id "
                     "WHERE p.sede_id=%s ORDER BY p.id DESC", (sede["id"],))


def _socio(socio_id):
    sede = sede_activa()
    if not sede:
        return None
    filas = consultar(conexion(),
                      "SELECT s.*, sd.nombre AS sede FROM socios s JOIN sedes sd ON sd.id=s.sede_id "
                      "WHERE s.id=%s AND s.sede_id=%s", (socio_id, sede["id"]))
    return filas[0] if filas else None


def _guardar_socio(socio_id):
    try:
        datos = {
            "codigo": (request.form.get("codigo") or "").strip(),
            "nombre": (request.form.get("nombre") or "").strip(),
            "dni": (request.form.get("dni") or "").strip(),
            "correo": (request.form.get("correo") or "").strip() or None,
            "carrera": (request.form.get("carrera") or "").strip(),
            "tipo": request.form.get("tipo") or "estudiante",
            "activo": 1 if request.form.get("activo", "1") == "1" else 0,
        }
        if not datos["codigo"] or not datos["nombre"] or not datos["dni"] or not datos["carrera"]:
            raise ReglaNegocio("Código, nombre, DNI y carrera son obligatorios.")
        if datos["tipo"] not in ("estudiante", "docente"):
            raise ReglaNegocio("El tipo de socio debe ser 'estudiante' o 'docente'.")
        if datos["correo"] and "@" not in datos["correo"]:
            raise ReglaNegocio("El correo electrónico no es válido.")
        sede = sede_activa()
        if not sede:
            raise ReglaNegocio("No hay una sede activa seleccionada.")
        if socio_id is None:
            cur = conexion().cursor()
            cur.execute("INSERT INTO socios (codigo, nombre, dni, correo, carrera, tipo, sede_id, activo) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (datos["codigo"], datos["nombre"], datos["dni"], datos["correo"],
                         datos["carrera"], datos["tipo"], sede["id"], datos["activo"]))
            cur.execute("SELECT CAST(SCOPE_IDENTITY() AS INT) AS id")
            nuevo = int(cur.fetchone()[0])
            _auditar("socio.crear", "socio", nuevo, datos["codigo"], confirmar=False)
            conexion().commit()
            flash("Socio registrado.", "ok")
            return redirect(url_for("socio_detalle", socio_id=nuevo))
        ejecutar(conexion(),
                 "UPDATE socios SET codigo=%s, nombre=%s, dni=%s, correo=%s, carrera=%s, tipo=%s, activo=%s "
                 "WHERE id=%s AND sede_id=%s",
                 (datos["codigo"], datos["nombre"], datos["dni"], datos["correo"], datos["carrera"],
                  datos["tipo"], datos["activo"], socio_id, sede["id"]))
        _auditar("socio.editar", "socio", socio_id, datos["codigo"], confirmar=False)
        conexion().commit()
        flash("Socio actualizado.", "ok")
        return redirect(url_for("socio_detalle", socio_id=socio_id))
    except ReglaNegocio as exc:
        conexion().rollback()
        flash(str(exc), "error")
        if socio_id is not None:
            datos["id"] = socio_id
        return render_template("socio_form.html", socio=datos)
    except Exception:
        conexion().rollback()
        log.exception("Error al guardar socio")
        flash("No se pudo guardar el socio (revisa DNI/código duplicados).", "error")
        if socio_id is not None:
            datos["id"] = socio_id
        return render_template("socio_form.html", socio=datos)


def _usuarios(texto="", rol_id=None, sede_id=None, estado=""):
    return acceso.buscar_usuarios(conexion(), texto, rol_id, sede_id, estado)


def _roles_lector():
    """Ids de roles con portal de lector: al elegirlos el alta pide un socio en vez de sedes."""
    return [r["rol_id"] for r in consultar(
        conexion(), "SELECT DISTINCT rp.rol_id FROM rol_permiso rp JOIN permisos p ON p.id = rp.permiso_id "
                    "WHERE p.codigo = 'mi.cuenta'")]


def _socios_sin_cuenta():
    return consultar(
        conexion(), "SELECT s.id, s.codigo, s.nombre, sd.nombre AS sede FROM socios s "
                    "JOIN sedes sd ON sd.id = s.sede_id WHERE s.activo = 1 AND NOT EXISTS "
                    "(SELECT 1 FROM usuarios u WHERE u.socio_id = s.id) ORDER BY s.nombre")


def _roles():
    """Maestro de roles para los selectores: se incluyen los inactivos solo si ya tienen cuentas."""
    return consultar(conexion(), "SELECT id, codigo, nombre, descripcion, activo FROM roles "
                                 "WHERE activo = 1 OR id IN (SELECT rol_id FROM usuarios) ORDER BY nombre")


def _sedes_todas():
    return consultar(conexion(),
                     "SELECT s.id, s.nombre, s.direccion, s.activa, "
                     " (SELECT COUNT(*) FROM ejemplares e WHERE e.sede_id=s.id) AS ejemplares, "
                     " (SELECT COUNT(*) FROM socios so WHERE so.sede_id=s.id) AS socios "
                     "FROM sedes s ORDER BY s.nombre")


def _contar_usuarios_por_rol():
    filas = consultar(conexion(), "SELECT rol_id, COUNT(*) AS n FROM usuarios GROUP BY rol_id")
    return {f["rol_id"]: f["n"] for f in filas}


def _serializar_libros(libros):
    salida = []
    for libro in libros or []:
        limpio = {}
        for clave, valor in libro.items():
            if isinstance(valor, (datetime, date)):
                limpio[clave] = valor.isoformat()
            elif hasattr(valor, "item"):  # numpy scalar
                limpio[clave] = valor.item()
            else:
                limpio[clave] = valor
        salida.append(limpio)
    return salida


def main():
    parser = argparse.ArgumentParser(description="Biblioteca Universitaria — aplicación web")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    app = create_app()
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
