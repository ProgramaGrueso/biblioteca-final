"""Módulo público (OPAC sin login), gestión de contraseñas y rate limiting de login.

Se registra desde ``app/web.py`` con ``registrar(app, requiere, conexion, sede_activa,
usuario_actual, destino_seguro)`` para evitar importaciones circulares.
"""
from __future__ import annotations

import logging
import math
import threading
import time

from flask import abort, flash, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from app import servicios as svc
from app.db import consultar, ejecutar

log = logging.getLogger("biblioteca.web_publico")


class RateLimiter:
    """Limitador de intentos fallidos en memoria, seguro para múltiples hilos."""

    def __init__(self, max_intentos: int = 5, ventana_seg: int = 300):
        self.max_intentos = max_intentos
        self.ventana_seg = ventana_seg
        self._lock = threading.Lock()
        self._intentos: dict[str, list[float]] = {}

    def _podar(self, clave: str, ahora: float) -> list[float]:
        limite = ahora - self.ventana_seg
        vigentes = [t for t in self._intentos.get(clave, ()) if t > limite]
        if vigentes:
            self._intentos[clave] = vigentes
        else:
            self._intentos.pop(clave, None)
        return vigentes

    def bloqueado(self, clave: str) -> int:
        """Devuelve segundos restantes de bloqueo si superó el límite, o 0 si puede intentar."""
        if not clave:
            return 0
        ahora = time.monotonic()
        with self._lock:
            vigentes = self._podar(clave, ahora)
            if len(vigentes) < self.max_intentos:
                return 0
            restante = self.ventana_seg - (ahora - vigentes[0])
            return max(1, int(math.ceil(restante)))

    def registrar_fallo(self, clave: str) -> int:
        """Registra un intento fallido y devuelve cuántos intentos lleva en la ventana."""
        if not clave:
            return 0
        ahora = time.monotonic()
        with self._lock:
            vigentes = self._podar(clave, ahora)
            vigentes.append(ahora)
            self._intentos[clave] = vigentes
            return len(vigentes)

    def limpiar(self, clave: str) -> None:
        """Elimina el historial de fallos de la clave (tras un login exitoso)."""
        if not clave:
            return
        with self._lock:
            self._intentos.pop(clave, None)


def registrar(app, requiere, conexion, sede_activa, usuario_actual, destino_seguro):
    """Registra rutas de OPAC público y gestión de contraseñas en ``app``."""

    def _auditar(accion, entidad=None, entidad_id=None, detalle=None):
        u = usuario_actual() or {}
        sede = sede_activa() or {}
        try:
            svc.auditar(
                conexion(),
                u.get("id"),
                sede.get("id"),
                accion,
                entidad,
                entidad_id,
                detalle,
            )
        except Exception:
            log.exception("No se pudo registrar auditoría: %s", accion)

    # -- OPAC público (sin login) -------------------------------------------
    @app.route("/opac")
    def opac():
        texto = (request.args.get("q") or "").strip()
        area = (request.args.get("area") or "").strip()
        sede_raw = (request.args.get("sede_id") or "").strip()
        solo_disponibles = request.args.get("disponibles") == "1"
        try:
            pagina = max(1, int(request.args.get("pagina", "1")))
        except ValueError:
            pagina = 1

        sedes = consultar(
            conexion(),
            "SELECT id, nombre FROM sedes WHERE activa = 1 ORDER BY nombre",
        )
        sedes_por_id = {s["id"]: s for s in sedes}
        sede_id = None
        if sede_raw.isdigit():
            candidato = int(sede_raw)
            if candidato in sedes_por_id:
                sede_id = candidato

        areas = [
            f["area"]
            for f in consultar(
                conexion(),
                "SELECT DISTINCT l.area "
                "FROM libros l "
                "JOIN ejemplares e ON e.libro_id = l.id "
                "JOIN sedes s ON s.id = e.sede_id "
                "WHERE s.activa = 1 AND e.estado <> 'baja' AND l.area IS NOT NULL "
                "ORDER BY l.area",
            )
        ]

        filtros = ["s.activa = 1", "e.estado <> 'baja'"]
        if solo_disponibles:
            filtros.append("e.estado = 'disponible'")
        params: list = []
        if sede_id is not None:
            filtros.append("e.sede_id = %s")
            params.append(sede_id)
        if texto:
            filtros.append(
                "(l.titulo LIKE %s OR l.autores LIKE %s OR l.materias LIKE %s OR l.isbn LIKE %s)"
            )
            comodin = f"%{texto}%"
            params.extend([comodin] * 4)
        if area:
            filtros.append("l.area = %s")
            params.append(area)

        donde = " AND ".join(filtros)
        limite = 20
        total = (
            consultar(
                conexion(),
                "SELECT COUNT(DISTINCT l.id) AS total "
                "FROM libros l "
                "JOIN ejemplares e ON e.libro_id = l.id "
                "JOIN sedes s ON s.id = e.sede_id "
                f"WHERE {donde}",
                tuple(params),
            )[0]["total"]
            or 0
        )
        paginas = max(1, (total + limite - 1) // limite)
        if pagina > paginas:
            pagina = paginas
        offset = max(0, (pagina - 1) * limite)

        libros = consultar(
            conexion(),
            "SELECT l.id, l.titulo, l.subtitulo, l.autores, l.anio_primera_edicion, "
            "       l.editorial, l.area, l.portada_url, l.isbn, "
            "       SUM(CASE WHEN e.estado = 'disponible' THEN 1 ELSE 0 END) AS disponibles, "
            "       COUNT(e.id) AS ejemplares "
            "FROM libros l "
            "JOIN ejemplares e ON e.libro_id = l.id "
            "JOIN sedes s ON s.id = e.sede_id "
            f"WHERE {donde} "
            "GROUP BY l.id, l.titulo, l.subtitulo, l.autores, l.anio_primera_edicion, "
            "         l.editorial, l.area, l.portada_url, l.isbn "
            "ORDER BY l.titulo "
            "OFFSET %s ROWS FETCH NEXT %s ROWS ONLY",
            tuple(params + [offset, limite]),
        )

        return render_template(
            "opac.html",
            libros=libros,
            total=total,
            pagina=pagina,
            paginas=paginas,
            texto=texto,
            area=area,
            areas=areas,
            sedes=sedes,
            sede_id=sede_id,
            sede_seleccionada=sedes_por_id.get(sede_id) if sede_id is not None else None,
            solo_disponibles=solo_disponibles,
        )

    @app.route("/opac/libro/<int:libro_id>")
    def opac_libro(libro_id):
        filas = consultar(
            conexion(),
            "SELECT id, titulo, subtitulo, autores, anio_primera_edicion, "
            "       editorial, area, portada_url, isbn, idioma, paginas, materias "
            "FROM libros WHERE id = %s",
            (libro_id,),
        )
        if not filas:
            abort(404)
        libro = filas[0]

        disponibilidad = consultar(
            conexion(),
            "SELECT s.nombre AS sede, "
            "       SUM(CASE WHEN e.estado = 'disponible' THEN 1 ELSE 0 END) AS disponibles, "
            "       COUNT(e.id) AS total "
            "FROM ejemplares e "
            "JOIN sedes s ON s.id = e.sede_id "
            "WHERE e.libro_id = %s AND s.activa = 1 AND e.estado <> 'baja' "
            "GROUP BY s.id, s.nombre "
            "ORDER BY s.nombre",
            (libro_id,),
        )
        disponibles_total = sum(d["disponibles"] for d in disponibilidad)
        ejemplares_total = sum(d["total"] for d in disponibilidad)

        return render_template(
            "opac_libro.html",
            libro=libro,
            disponibilidad=disponibilidad,
            disponibles_total=disponibles_total,
            ejemplares_total=ejemplares_total,
        )

    # -- Gestión de contraseñas ---------------------------------------------
    @app.route("/cuenta/clave", methods=["GET", "POST"])
    def cuenta_clave():
        u = usuario_actual()
        if not u:
            return redirect(url_for("login", next=request.path))

        if request.method == "POST":
            clave_actual = request.form.get("clave_actual") or ""
            clave_nueva = request.form.get("clave_nueva") or ""
            clave_confirmar = request.form.get("clave_confirmar") or ""

            filas = consultar(
                conexion(),
                "SELECT id, usuario, clave_hash FROM usuarios WHERE id = %s AND activo = 1",
                (u["id"],),
            )
            if not filas or not check_password_hash(filas[0]["clave_hash"], clave_actual):
                flash("La contraseña actual es incorrecta.", "error")
                return redirect(url_for("cuenta_clave"))

            if len(clave_nueva) < 8:
                flash("La nueva contraseña debe tener al menos 8 caracteres.", "error")
                return redirect(url_for("cuenta_clave"))

            if clave_nueva != clave_confirmar:
                flash("La confirmación no coincide con la nueva contraseña.", "error")
                return redirect(url_for("cuenta_clave"))

            try:
                nuevo_hash = generate_password_hash(clave_nueva)
                ejecutar(
                    conexion(),
                    "UPDATE usuarios SET clave_hash = %s WHERE id = %s",
                    (nuevo_hash, u["id"]),
                )
                conexion().commit()
                import hashlib
                from flask import session
                session["_clave_fp"] = hashlib.sha256(nuevo_hash.encode("utf-8")).hexdigest()[:16]
                _auditar(
                    "usuario.clave_cambiar",
                    "usuario",
                    u["id"],
                    f"Cambio de contraseña de {filas[0]['usuario']}",
                )
                flash("Contraseña actualizada correctamente.", "ok")
            except Exception:
                conexion().rollback()
                log.exception("Error al cambiar contraseña del usuario %s", u["id"])
                flash("No se pudo actualizar la contraseña.", "error")
            return redirect(url_for("cuenta_clave"))

        return render_template("cuenta_clave.html")

    @app.route("/admin/usuarios/<int:usuario_id>/clave", methods=["POST"])
    @requiere("usuario.admin")
    def admin_usuario_clave(usuario_id):
        clave_nueva = request.form.get("clave_nueva") or request.form.get("clave") or ""
        if len(clave_nueva) < 8:
            flash("La nueva contraseña debe tener al menos 8 caracteres.", "error")
            return redirect(url_for("admin_usuarios"))

        filas = consultar(
            conexion(),
            "SELECT id, usuario FROM usuarios WHERE id = %s",
            (usuario_id,),
        )
        if not filas:
            flash("El usuario indicado no existe.", "error")
            return redirect(url_for("admin_usuarios"))

        objetivo = filas[0]
        try:
            nuevo_hash = generate_password_hash(clave_nueva)
            ejecutar(
                conexion(),
                "UPDATE usuarios SET clave_hash = %s WHERE id = %s",
                (nuevo_hash, usuario_id),
            )
            conexion().commit()
            _auditar(
                "usuario.clave_reset",
                "usuario",
                usuario_id,
                f"Restablecimiento de contraseña de {objetivo['usuario']}",
            )
            flash(f"Contraseña de «{objetivo['usuario']}» restablecida.", "ok")
        except Exception:
            conexion().rollback()
            log.exception("Error al restablecer contraseña del usuario %s", usuario_id)
            flash("No se pudo restablecer la contraseña.", "error")
        return redirect(url_for("admin_usuarios"))
