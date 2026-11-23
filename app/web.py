"""Aplicación web Flask de la Biblioteca Universitaria multisede.

Arranque:
    PYTHONPATH=. .venv/bin/python -m app.web --port 8080

La aplicación consume la capa de reglas de negocio de ``app.servicios`` (agente A)
y el recomendador/asistente de ``ia`` (agente B). Si esos módulos todavía no
existen, se degrada con mensajes claros en pantalla en lugar de fallar.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import secrets
from datetime import date, datetime
from functools import wraps
from pathlib import Path

from flask import (
    Flask, abort, flash, g, jsonify, redirect, render_template, request,
    session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import conectar, consultar, ejecutar

# Los agentes A y B pueden no haber terminado cuando se escribe esta app.
# El import se protege para que la web siga funcionando y avise en pantalla.
try:
    from app import servicios as svc
    from app.servicios import ReglaNegocio
except Exception:  # pragma: no cover - depende del estado de otros agentes
    svc = None

    class ReglaNegocio(Exception):
        """Error de regla de negocio cuando la capa de servicios aún no existe."""

try:
    from ia.recomendador import Recomendador
except Exception:  # pragma: no cover
    Recomendador = None

try:
    from ia.asistente import Asistente
except Exception:  # pragma: no cover
    Asistente = None

RAIZ = Path(__file__).resolve().parent.parent
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Utilidades de sesión, permisos y conexión
# ---------------------------------------------------------------------------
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


def conexion():
    """Una conexión por petición, cerrada en teardown."""
    if "db" not in g:
        g.db = conectar()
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


def _auditar(accion, entidad=None, entidad_id=None, detalle=None):
    """Registra en auditoría; usa el servicio de A y degrada a SQL directo."""
    u = usuario_actual() or {}
    sede = sede_activa() or {}
    try:
        if svc is not None and hasattr(svc, "auditar"):
            svc.auditar(conexion(), u.get("id"), sede.get("id"), accion,
                        entidad, entidad_id, detalle)
        else:
            ejecutar(conexion(),
                     "INSERT INTO auditoria (usuario_id, sede_id, accion, entidad, entidad_id, detalle) "
                     "VALUES (%s, %s, %s, %s, %s, %s)",
                     (u.get("id"), sede.get("id"), accion, entidad, entidad_id, detalle))
            conexion().commit()
    except Exception:  # la auditoría nunca debe tumbar la operación principal
        log.exception("No se pudo registrar auditoría: %s", accion)


# ---------------------------------------------------------------------------
# Búsquedas y consultas de la sede activa
# ---------------------------------------------------------------------------
def _buscar_libros(texto="", area="", limite=20, pagina=1):
    """Catálogo de la sede activa (título, autor, materias o ISBN)."""
    sede = sede_activa()
    if not sede:
        return [], 0
    filtros = ["e.sede_id = %s", "e.estado <> 'baja'"]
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
                     f"JOIN ejemplares e ON e.libro_id = l.id WHERE {donde}", tuple(params))[0]
    total = fila["total"] or 0
    offset = max(0, (pagina - 1) * limite)
    libros = consultar(
        conexion(),
        "SELECT l.id, l.titulo, l.subtitulo, l.autores, l.anio_primera_edicion, "
        "       l.editorial, l.area, l.portada_url, l.isbn, "
        "       SUM(CASE WHEN e.estado = 'disponible' THEN 1 ELSE 0 END) AS disponibles, "
        "       COUNT(e.id) AS ejemplares "
        "FROM libros l JOIN ejemplares e ON e.libro_id = l.id "
        f"WHERE {donde} "
        "GROUP BY l.id, l.titulo, l.subtitulo, l.autores, l.anio_primera_edicion, "
        "         l.editorial, l.area, l.portada_url, l.isbn "
        "ORDER BY l.titulo OFFSET %s ROWS FETCH NEXT %s ROWS ONLY",
        tuple(params + [offset, limite]))
    return libros, total


def _areas_disponibles():
    sede = sede_activa()
    if not sede:
        return []
    filas = consultar(conexion(),
                      "SELECT DISTINCT l.area FROM libros l "
                      "JOIN ejemplares e ON e.libro_id = l.id "
                      "WHERE e.sede_id = %s AND e.estado <> 'baja' AND l.area IS NOT NULL ORDER BY l.area",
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
    try:
        if svc is not None and hasattr(svc, "resumen_sede"):
            return svc.resumen_sede(conexion(), sede["id"])
    except Exception:
        log.exception("resumen_sede falló; se usa consulta directa")
    sid = sede["id"]
    r = consultar(conexion(),
                  "SELECT "
                  " (SELECT COUNT(DISTINCT e.libro_id) FROM ejemplares e WHERE e.sede_id=%s AND e.estado<>'baja') AS libros,"
                  " (SELECT COUNT(*) FROM ejemplares e WHERE e.sede_id=%s AND e.estado<>'baja') AS ejemplares,"
                  " (SELECT COUNT(*) FROM ejemplares e WHERE e.sede_id=%s AND e.estado='disponible') AS disponibles,"
                  " (SELECT COUNT(*) FROM ejemplares e WHERE e.sede_id=%s AND e.estado='prestado') AS prestados,"
                  " (SELECT COUNT(*) FROM socios s WHERE s.sede_id=%s AND s.activo=1) AS socios,"
                  " (SELECT COUNT(*) FROM prestamos p WHERE p.sede_id=%s AND p.fecha_devolucion IS NULL) AS prestamos_activos,"
                  " (SELECT COUNT(*) FROM prestamos p WHERE p.sede_id=%s AND p.fecha_devolucion IS NULL "
                  "   AND p.fecha_vencimiento < CAST(GETDATE() AS DATE)) AS vencidos",
                  (sid, sid, sid, sid, sid, sid, sid))
    return r[0] if r else {}


def _prestamos(solo_vencidos=False, limite=100):
    sede = sede_activa()
    if not sede:
        return []
    condicion = "AND p.fecha_vencimiento < CAST(GETDATE() AS DATE)" if solo_vencidos else ""
    return consultar(conexion(),
                     "SELECT p.id, p.fecha_prestamo, p.fecha_vencimiento, p.fecha_devolucion, "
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
    instancia = None
    if Recomendador is not None:
        try:
            instancia = Recomendador()
        except TypeError:
            try:
                instancia = Recomendador(db_path=os.environ.get("MSSQL_DB", "data/biblioteca.db"))
            except Exception:
                log.exception("No se pudo crear el recomendador")
        except Exception:
            log.exception("No se pudo crear el recomendador")
    app.extensions["recomendador"] = instancia
    return instancia


def _asistente():
    from flask import current_app
    app = current_app._get_current_object()
    if "asistente" in app.extensions:
        return app.extensions["asistente"]
    instancia = None
    rec = _recomendador()
    if Asistente is not None and rec is not None:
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
        SESSION_COOKIE_SECURE=False,  # local/HTTP; poner True detrás de HTTPS
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    )

    @app.before_request
    def _csrf_y_sede():
        # Token CSRF por sesión para todos los formularios.
        session.setdefault("_csrf", secrets.token_urlsafe(32))
        if request.method == "POST":
            enviado = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not enviado or enviado != session.get("_csrf"):
                abort(400, description="Token CSRF inválido o ausente.")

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
        return {
            "usuario": usuario_actual(),
            "sede_activa": sede_activa(),
            "sedes_usuario": sedes_del_usuario(),
            "csrf_token": session.get("_csrf", ""),
            "tiene": tiene,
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
        return redirect(url_for("panel") if usuario_actual() else url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if usuario_actual():
            return redirect(url_for("panel"))
        error = None
        if request.method == "POST":
            usuario = (request.form.get("usuario") or "").strip()
            clave = request.form.get("clave") or ""
            datos = None
            try:
                if svc is not None and hasattr(svc, "verificar_login"):
                    datos = svc.verificar_login(conexion(), usuario, clave)
                else:
                    datos = _login_sql(conexion(), usuario, clave)
            except ReglaNegocio as exc:
                error = str(exc)
            except Exception:
                log.exception("Error de login")
                error = "No se pudo validar el acceso. Verifica la base de datos."
            if datos:
                session.clear()
                session["usuario"] = {
                    "id": datos["id"], "usuario": datos["usuario"],
                    "nombre": datos.get("nombre") or datos["usuario"],
                    "rol": datos.get("rol"), "rol_id": datos.get("rol_id"),
                    "permisos": sorted(datos.get("permisos") or []),
                    "sedes": [{"id": s["id"], "nombre": s["nombre"]} for s in (datos.get("sedes") or [])],
                }
                session["_csrf"] = secrets.token_urlsafe(32)
                destino = request.args.get("next") or request.form.get("next") or ""
                if not destino.startswith("/") or destino.startswith("//"):
                    destino = url_for("panel")
                return redirect(destino)
            error = error or "Usuario o contraseña incorrectos."
        return render_template("login.html", error=error, next=request.args.get("next", ""))

    @app.route("/logout", methods=["POST"])
    def logout():
        if not usuario_actual():
            return redirect(url_for("login"))
        nombre = (usuario_actual() or {}).get("usuario")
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
        flash("Sede activa actualizada.", "ok")
        destino = request.form.get("volver") or url_for("panel")
        if not destino.startswith("/") or destino.startswith("//"):
            destino = url_for("panel")
        return redirect(destino)

    # -- Panel --------------------------------------------------------------
    @app.route("/panel")
    @requiere("reporte.ver")
    def panel():
        return render_template("panel.html", resumen=_resumen_sede(),
                               vencidos=_prestamos(solo_vencidos=True, limite=10),
                               movimientos=_ultimos_movimientos())

    # -- Catálogo -----------------------------------------------------------
    @app.route("/catalogo")
    @requiere("catalogo.ver")
    def catalogo():
        texto = request.args.get("q", "").strip()
        area = request.args.get("area", "").strip()
        inteligente = request.args.get("inteligente") == "1" and bool(texto)
        try:
            pagina = max(1, int(request.args.get("pagina", "1")))
        except ValueError:
            pagina = 1
        limite = 20
        total = 0
        recomendaciones = []
        if inteligente:
            recomendaciones = _enriquecer_recomendaciones(
                _recomendaciones("buscar", texto, k=20, sede_id=(sede_activa() or {}).get("id")))
            libros = [_libro_por_id(r.get("libro_id")) for r in recomendaciones]
            libros = [l for l in libros if l]
            total = len(libros)
        else:
            libros, total = _buscar_libros(texto, area, limite, pagina)
        paginas = max(1, (total + limite - 1) // limite)
        return render_template("catalogo.html", libros=libros, total=total,
                               pagina=pagina, paginas=paginas, texto=texto, area=area,
                               areas=_areas_disponibles(), inteligente=inteligente,
                               recomendaciones=recomendaciones)

    @app.route("/libro/<int:libro_id>")
    @requiere("catalogo.ver")
    def libro(libro_id):
        datos = _detalle_libro(libro_id)
        if not datos:
            abort(404)
        similares = _enriquecer_recomendaciones(_recomendaciones("similares", libro_id, k=8))
        tambien = _enriquecer_recomendaciones(_recomendaciones("tambien_prestaron", libro_id, k=8))
        return render_template("libro.html", libro=datos, ejemplares=_ejemplares_libro(libro_id),
                               similares=similares, tambien=tambien,
                               socios=_socios_de_sede() if tiene("prestamo.registrar") else [])

    # -- Préstamos ----------------------------------------------------------
    @app.route("/prestamos")
    @requiere("prestamo.ver")
    def prestamos():
        activos = _prestamos()
        vencidos = [p for p in activos if (p.get("dias_atraso") or 0) > 0]
        return render_template("prestamos.html", activos=activos, vencidos=vencidos,
                               socios=_socios_de_sede() if tiene("prestamo.registrar") else [],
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
            if svc is not None and hasattr(svc, "registrar_prestamo"):
                svc.registrar_prestamo(conexion(), ejemplar_id, socio_id, u["id"], sede["id"])
            else:
                _prestamo_sql(conexion(), ejemplar_id, socio_id, u["id"], sede["id"])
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
            if svc is not None and hasattr(svc, "registrar_devolucion"):
                svc.registrar_devolucion(conexion(), prestamo_id, u["id"])
            else:
                _devolucion_sql(conexion(), prestamo_id, u["id"])
            flash("Devolución registrada. El ejemplar vuelve a estar disponible.", "ok")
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
        return render_template("socios.html", socios=_socios_de_sede(texto=texto), texto=texto)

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
        return render_template("asistente.html", ia_disponible=_recomendador() is not None,
                               socios=_socios_de_sede())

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
        if request.method == "POST":
            try:
                usuario = (request.form.get("usuario") or "").strip()
                nombre = (request.form.get("nombre") or "").strip()
                clave = request.form.get("clave") or ""
                rol_id = int(request.form.get("rol_id", "0"))
                sedes_ids = [int(x) for x in request.form.getlist("sedes") if x.isdigit()]
                if not usuario or not nombre or not clave or not rol_id or not sedes_ids:
                    raise ReglaNegocio("Completa usuario, nombre, clave, rol y al menos una sede.")
                if svc is not None and hasattr(svc, "crear_usuario"):
                    svc.crear_usuario(conexion(), usuario, nombre, clave, rol_id, sedes_ids,
                                      (usuario_actual() or {}).get("id"))
                else:
                    _crear_usuario_sql(usuario, nombre, clave, rol_id, sedes_ids)
                flash(f"Usuario «{usuario}» creado.", "ok")
            except ReglaNegocio as exc:
                conexion().rollback()
                flash(str(exc), "error")
            except Exception:
                conexion().rollback()
                log.exception("Error al crear usuario")
                flash("No se pudo crear el usuario.", "error")
            return redirect(url_for("admin_usuarios"))
        return render_template("admin_usuarios.html", usuarios=_usuarios(),
                               roles=_roles(), sedes=_sedes_todas())

    @app.route("/admin/usuarios/<int:usuario_id>/rol", methods=["POST"])
    @requiere("usuario.admin")
    def admin_usuario_rol(usuario_id):
        try:
            rol_id = int(request.form.get("rol_id", "0"))
            if not rol_id:
                raise ReglaNegocio("Selecciona un rol.")
            if svc is not None and hasattr(svc, "cambiar_rol"):
                svc.cambiar_rol(conexion(), usuario_id, rol_id, (usuario_actual() or {}).get("id"))
            else:
                ejecutar(conexion(), "UPDATE usuarios SET rol_id=%s WHERE id=%s", (rol_id, usuario_id))
                conexion().commit()
                _auditar("cambio_rol", "usuario", usuario_id, f"rol_id={rol_id}")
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
        sedes_ids = [int(x) for x in request.form.getlist("sedes") if x.isdigit()]
        if not sedes_ids:
            flash("El usuario debe tener al menos una sede.", "error")
            return redirect(url_for("admin_usuarios"))
        cur = conexion().cursor()
        try:
            cur.execute("DELETE FROM usuario_sede WHERE usuario_id=%s", (usuario_id,))
            cur.executemany("INSERT INTO usuario_sede (usuario_id, sede_id) VALUES (%s,%s)",
                            [(usuario_id, sid) for sid in sedes_ids])
            conexion().commit()
            _auditar("usuario_sedes", "usuario", usuario_id, f"sedes={sedes_ids}")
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
        try:
            ejecutar(conexion(), "UPDATE usuarios SET activo=%s WHERE id=%s", (activo, usuario_id))
            conexion().commit()
            _auditar("usuario_activado" if activo else "usuario_desactivado", "usuario", usuario_id)
            flash("Estado del usuario actualizado.", "ok")
        except Exception:
            conexion().rollback()
            log.exception("Error al cambiar estado de usuario")
            flash("No se pudo actualizar el usuario.", "error")
        return redirect(url_for("admin_usuarios"))

    # -- Administración: roles y permisos ----------------------------------
    @app.route("/admin/roles")
    @requiere("rol.admin")
    def admin_roles():
        roles = _roles()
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
            if svc is not None and hasattr(svc, "set_permisos_rol"):
                svc.set_permisos_rol(conexion(), rol_id, codigos, (usuario_actual() or {}).get("id"))
            else:
                _set_permisos_sql(rol_id, codigos)
            flash("Permisos del rol actualizados.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al actualizar permisos")
            flash("No se pudieron actualizar los permisos.", "error")
        return redirect(url_for("admin_roles"))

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
                conexion().commit()
                _auditar("sede_creada", "sede", None, nombre)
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
            conexion().commit()
            _auditar("sede_activada" if activa else "sede_desactivada", "sede", sede_id)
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
                               usuario=usuario_txt, accion=accion, desde=desde, hasta=hasta)

    # -- Errores ------------------------------------------------------------
    @app.errorhandler(400)
    def _400(e):
        return render_template("error.html", codigo=400,
                               mensaje=getattr(e, "description", "Solicitud inválida.")), 400

    @app.errorhandler(403)
    def _403(_e):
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

    return app


# ---------------------------------------------------------------------------
# Alternativas SQL mínimas (solo si app/servicios.py aún no está disponible)
# ---------------------------------------------------------------------------
def _login_sql(conn, usuario, clave):
    filas = consultar(conn,
                      "SELECT u.id, u.usuario, u.nombre, u.clave_hash, u.activo, "
                      "r.id AS rol_id, r.nombre AS rol "
                      "FROM usuarios u JOIN roles r ON r.id=u.rol_id WHERE u.usuario=%s",
                      (usuario,))
    if not filas or not filas[0]["activo"] or not check_password_hash(filas[0]["clave_hash"], clave):
        return None
    u = filas[0]
    permisos = {p["codigo"] for p in consultar(
        conn, "SELECT p.codigo FROM permisos p JOIN rol_permiso rp ON rp.permiso_id=p.id "
              "WHERE rp.rol_id=%s", (u["rol_id"],))}
    sedes = consultar(conn,
                      "SELECT s.id, s.nombre FROM sedes s JOIN usuario_sede us ON us.sede_id=s.id "
                      "WHERE us.usuario_id=%s AND s.activa=1 ORDER BY s.nombre", (u["id"],))
    return {"id": u["id"], "usuario": u["usuario"], "nombre": u["nombre"], "rol": u["rol"],
            "rol_id": u["rol_id"], "permisos": permisos, "sedes": sedes}



def _destino_seguro(destino, por_defecto):
    """Solo permite redirigir a rutas internas (evita redirecciones abiertas)."""
    if destino and destino.startswith("/") and not destino.startswith("//"):
        return destino
    return por_defecto


def _prestamo_sql(conn, ejemplar_id, socio_id, usuario_id, sede_id):
    """Reglas mínimas si A no está listo. La versión definitiva usa procedimientos."""
    socio = consultar(conn, "SELECT * FROM socios WHERE id=%s", (socio_id,))
    if not socio or not socio[0]["activo"]:
        raise ReglaNegocio("El socio no existe o está inactivo.")
    if socio[0]["sede_id"] != sede_id:
        raise ReglaNegocio("El socio pertenece a otra sede.")
    ejemplar = consultar(conn, "SELECT * FROM ejemplares WHERE id=%s", (ejemplar_id,))
    if not ejemplar or ejemplar[0]["sede_id"] != sede_id:
        raise ReglaNegocio("El ejemplar no pertenece a la sede activa.")
    if ejemplar[0]["estado"] != "disponible":
        raise ReglaNegocio("El ejemplar no está disponible.")
    activos = consultar(conn, "SELECT COUNT(*) AS n FROM prestamos "
                              "WHERE socio_id=%s AND fecha_devolucion IS NULL", (socio_id,))[0]["n"]
    if activos >= 3:
        raise ReglaNegocio("El socio ya tiene 3 préstamos activos (máximo permitido).")
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO prestamos (ejemplar_id, socio_id, usuario_id, sede_id, "
                    "fecha_prestamo, fecha_vencimiento) VALUES (%s,%s,%s,%s,"
                    "CAST(GETDATE() AS DATE), DATEADD(DAY, 7, CAST(GETDATE() AS DATE)))",
                    (ejemplar_id, socio_id, usuario_id, sede_id))
        cur.execute("UPDATE ejemplares SET estado='prestado' WHERE id=%s", (ejemplar_id,))
        cur.execute("INSERT INTO auditoria (usuario_id, sede_id, accion, entidad, entidad_id, detalle) "
                    "VALUES (%s,%s,'prestamo','ejemplar',%s,%s)",
                    (usuario_id, sede_id, ejemplar_id, f"socio_id={socio_id}"))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _devolucion_sql(conn, prestamo_id, usuario_id):
    filas = consultar(conn, "SELECT * FROM prestamos WHERE id=%s", (prestamo_id,))
    if not filas or filas[0]["fecha_devolucion"] is not None:
        raise ReglaNegocio("El préstamo no existe o ya fue devuelto.")
    p = filas[0]
    cur = conn.cursor()
    try:
        cur.execute("UPDATE prestamos SET fecha_devolucion=CAST(GETDATE() AS DATE) WHERE id=%s", (prestamo_id,))
        cur.execute("UPDATE ejemplares SET estado='disponible' WHERE id=%s", (p["ejemplar_id"],))
        cur.execute("INSERT INTO auditoria (usuario_id, sede_id, accion, entidad, entidad_id, detalle) "
                    "VALUES (%s,%s,'devolucion','prestamo',%s,%s)",
                    (usuario_id, p["sede_id"], prestamo_id, f"ejemplar_id={p['ejemplar_id']}"))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _crear_usuario_sql(usuario, nombre, clave, rol_id, sedes_ids):
    cur = conexion().cursor()
    try:
        cur.execute("INSERT INTO usuarios (usuario, nombre, clave_hash, rol_id, activo) "
                    "VALUES (%s,%s,%s,%s,1)",
                    (usuario, nombre, generate_password_hash(clave), rol_id))
        cur.execute("SELECT CAST(SCOPE_IDENTITY() AS INT) AS id")
        nuevo = int(cur.fetchone()[0])
        for sid in sedes_ids:
            cur.execute("INSERT INTO usuario_sede (usuario_id, sede_id) VALUES (%s,%s)", (nuevo, sid))
        conexion().commit()
        _auditar("usuario_creado", "usuario", nuevo, usuario)
    except Exception:
        conexion().rollback()
        raise


def _set_permisos_sql(rol_id, codigos):
    cur = conexion().cursor()
    try:
        cur.execute("DELETE FROM rol_permiso WHERE rol_id=%s", (rol_id,))
        for codigo in codigos:
            cur.execute("INSERT INTO rol_permiso (rol_id, permiso_id) "
                        "SELECT %s, id FROM permisos WHERE codigo=%s", (rol_id, codigo))
        conexion().commit()
        _auditar("rol_permisos", "rol", rol_id, ", ".join(sorted(codigos)))
    except Exception:
        conexion().rollback()
        raise


# ---------------------------------------------------------------------------
# Pequeños auxiliares de administración / socios
# ---------------------------------------------------------------------------
def _ejemplares_disponibles():
    sede = sede_activa()
    if not sede:
        return []
    return consultar(conexion(),
                     "SELECT e.id, e.codigo, l.titulo FROM ejemplares e "
                     "JOIN libros l ON l.id=e.libro_id "
                     "WHERE e.sede_id=%s AND e.estado='disponible' ORDER BY l.titulo, e.codigo",
                     (sede["id"],))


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
        sede = sede_activa()
        if socio_id is None:
            cur = conexion().cursor()
            cur.execute("INSERT INTO socios (codigo, nombre, dni, correo, carrera, tipo, sede_id, activo) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (datos["codigo"], datos["nombre"], datos["dni"], datos["correo"],
                         datos["carrera"], datos["tipo"], sede["id"], datos["activo"]))
            cur.execute("SELECT CAST(SCOPE_IDENTITY() AS INT) AS id")
            nuevo = int(cur.fetchone()[0])
            conexion().commit()
            _auditar("socio_creado", "socio", nuevo, datos["codigo"])
            flash("Socio registrado.", "ok")
            return redirect(url_for("socio_detalle", socio_id=nuevo))
        ejecutar(conexion(),
                 "UPDATE socios SET codigo=%s, nombre=%s, dni=%s, correo=%s, carrera=%s, tipo=%s, activo=%s "
                 "WHERE id=%s AND sede_id=%s",
                 (datos["codigo"], datos["nombre"], datos["dni"], datos["correo"], datos["carrera"],
                  datos["tipo"], datos["activo"], socio_id, sede["id"]))
        conexion().commit()
        _auditar("socio_editado", "socio", socio_id, datos["codigo"])
        flash("Socio actualizado.", "ok")
        return redirect(url_for("socio_detalle", socio_id=socio_id))
    except ReglaNegocio as exc:
        conexion().rollback()
        flash(str(exc), "error")
        return redirect(request.url)
    except Exception:
        conexion().rollback()
        log.exception("Error al guardar socio")
        flash("No se pudo guardar el socio (revisa DNI/código duplicados).", "error")
        return redirect(request.url)


def _usuarios():
    return consultar(conexion(),
                     "SELECT u.id, u.usuario, u.nombre, u.activo, r.id AS rol_id, r.nombre AS rol, "
                     " (SELECT STRING_AGG(s.nombre, ', ') FROM usuario_sede us "
                     "  JOIN sedes s ON s.id=us.sede_id WHERE us.usuario_id=u.id) AS sedes, "
                     " (SELECT STRING_AGG(CAST(us.sede_id AS VARCHAR(10)), ',') FROM usuario_sede us "
                     "  WHERE us.usuario_id=u.id) AS sedes_ids "
                     "FROM usuarios u JOIN roles r ON r.id=u.rol_id ORDER BY u.usuario")


def _roles():
    return consultar(conexion(), "SELECT id, nombre, descripcion FROM roles ORDER BY nombre")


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
