"""Rutas operativas: exportación CSV, escáner rápido de ejemplares,
comprobantes imprimibles, notificaciones y administración del índice IA.

Se registran desde ``app/web.py`` mediante ``registrar(app, ...)``.
"""
from __future__ import annotations

import logging
from datetime import date, datetime

from flask import (
    Response, abort, current_app, flash, jsonify, redirect,
    render_template, request, url_for,
)

from app import servicios as svc
from app import servicios_ops as ops
from app.servicios import ReglaNegocio

log = logging.getLogger("biblioteca.web_ops")

_PERMISOS_EXPORT = {
    "vencidos": "moroso.ver",
    "multas": "moroso.ver",
    "auditoria": "auditoria.ver",
}


def _serializar(valor):
    if isinstance(valor, dict):
        return {k: _serializar(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_serializar(v) for v in valor]
    if isinstance(valor, (datetime, date)):
        return valor.isoformat()
    return valor


def registrar(app, requiere, conexion, sede_activa, usuario_actual, destino_seguro):
    def _sede_id():
        sede = sede_activa()
        return sede["id"] if sede else None

    def _tiene(permiso):
        return permiso in set((usuario_actual() or {}).get("permisos") or [])

    # -- Exportación CSV -----------------------------------------------------
    @app.route("/reportes/exportar/<tipo>")
    def exportar_reporte(tipo):
        if not usuario_actual():
            return redirect(url_for("login", next=request.path))
        clave = (tipo or "").strip().lower()
        permiso = _PERMISOS_EXPORT.get(clave)
        if not permiso:
            abort(404)
        if not _tiene(permiso):
            abort(403)
        sede_id = _sede_id()
        if sede_id is None:
            abort(403, description="No tienes una sede activa asignada.")
        try:
            nombre, contenido = ops.exportar_csv(conexion(), clave, sede_id)
        except ReglaNegocio as exc:
            abort(400, description=str(exc))
        svc.auditar(conexion(), usuario_actual()["id"], sede_id, "reporte.exportar", "reporte", None, nombre)
        return Response(
            contenido,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
        )

    # -- Escáner / consulta rápida de ejemplar -------------------------------
    @app.route("/prestamos/rapido")
    @requiere("prestamo.ver")
    def prestamo_rapido():
        codigo = (request.args.get("codigo") or "").strip()
        if not codigo:
            return jsonify({"encontrado": False, "error": "Indica un código de ejemplar."}), 400
        datos = ops.estado_ejemplar_por_codigo(conexion(), codigo, _sede_id())
        if not datos:
            return jsonify({
                "encontrado": False,
                "error": f"No se encontró el ejemplar «{codigo}» en la sede activa.",
            }), 404
        serializado = _serializar(datos)
        return jsonify({"encontrado": True, "ejemplar": serializado, **serializado})

    # -- Comprobantes imprimibles --------------------------------------------
    @app.route("/prestamos/<int:prestamo_id>/comprobante")
    @requiere("prestamo.ver")
    def comprobante_prestamo(prestamo_id):
        datos = ops.datos_comprobante_prestamo(conexion(), prestamo_id, _sede_id())
        if not datos:
            abort(404)
        return render_template("comprobante.html", tipo="prestamo", datos=datos)

    @app.route("/multas/<int:multa_id>/comprobante")
    @requiere("moroso.ver")
    def comprobante_multa(multa_id):
        datos = ops.datos_comprobante_multa(conexion(), multa_id, _sede_id())
        if not datos:
            abort(404)
        return render_template("comprobante.html", tipo="multa", datos=datos)

    # -- Notificaciones ------------------------------------------------------
    @app.route("/notificaciones")
    @requiere("moroso.ver")
    def notificaciones():
        ver_todas = request.args.get("todas") == "1"
        lista = ops.listar_notificaciones(conexion(), _sede_id(), solo_pendientes=not ver_todas)
        pendientes = sum(1 for n in lista if n["estado"] == "pendiente")
        return render_template(
            "notificaciones.html",
            notificaciones=lista,
            ver_todas=ver_todas,
            pendientes=pendientes,
        )

    @app.route("/notificaciones/generar", methods=["POST"])
    @requiere("moroso.ver")
    def notificaciones_generar():
        try:
            creadas = ops.generar_notificaciones(
                conexion(), _sede_id(), (usuario_actual() or {}).get("id")
            )
            if creadas:
                flash(f"Se generaron {creadas} aviso(s) nuevo(s).", "ok")
            else:
                flash("No había nuevos avisos por generar.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al generar notificaciones")
            flash("No se pudieron generar las notificaciones.", "error")
        return redirect(destino_seguro(request.form.get("volver"), url_for("notificaciones")))

    @app.route("/notificaciones/<int:notif_id>/estado", methods=["POST"])
    @requiere("moroso.ver")
    def notificacion_estado(notif_id):
        estado = (request.form.get("estado") or "").strip()
        try:
            ops.marcar_notificacion(
                conexion(), notif_id, estado,
                (usuario_actual() or {}).get("id"), _sede_id(),
            )
            etiqueta = "enviada" if estado == "enviada" else "descartada"
            flash(f"Notificación marcada como {etiqueta}.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al actualizar notificación %s", notif_id)
            flash("No se pudo actualizar la notificación.", "error")
        return redirect(destino_seguro(request.form.get("volver"), url_for("notificaciones")))

    # -- Administración del índice IA ----------------------------------------
    @app.route("/admin/ia")
    @requiere("rol.admin")
    def admin_ia():
        return render_template("admin_ia.html", estado=ops.estado_indice_ia())

    @app.route("/admin/ia/reconstruir", methods=["POST"])
    @requiere("rol.admin")
    def admin_ia_reconstruir():
        svc.auditar(conexion(), usuario_actual()["id"], sede_activa()["id"] if sede_activa() else None,
                    "ia.reconstruir", "indice_ia", None, "Reconstrucción del índice IA")
        iniciado = ops.iniciar_reconstruccion_ia(current_app._get_current_object())
        if iniciado:
            flash("Reconstrucción del índice IA iniciada en segundo plano.", "ok")
        else:
            flash("Ya hay una reconstrucción del índice IA en curso.", "error")
        return redirect(url_for("admin_ia"))
