"""Rutas del CRUD de catálogo (libros) y gestión de ejemplares (`catalogo.editar`).

Se registran desde `app/web.py` con `registrar(app, ...)`; siguen el mismo
patrón de `app/web_ext.py` para evitar importaciones circulares.
"""
import logging

from flask import abort, flash, redirect, render_template, request, url_for

from app import servicios as svc
from app import servicios_catalogo as cat
from app.servicios import ReglaNegocio

log = logging.getLogger("biblioteca.web_catalogo")


def registrar(app, requiere, conexion, sede_activa, usuario_actual, destino_seguro):
    def _sede_id():
        sede = sede_activa()
        return sede["id"] if sede else None

    @app.route("/catalogo/nuevo", methods=["GET", "POST"])
    @requiere("catalogo.editar")
    def libro_nuevo():
        areas = svc.areas(conexion())
        if request.method == "POST":
            sede_id = _sede_id()
            usuario_id = usuario_actual()["id"]
            crear_ejemplar = request.form.get("crear_ejemplar") == "1"
            try:
                libro_id = cat.crear_libro(conexion(), request.form, usuario_id, sede_id)
                if crear_ejemplar and sede_id is not None:
                    try:
                        cat.agregar_ejemplar(
                            conexion(),
                            libro_id,
                            sede_id,
                            request.form.get("codigo_ejemplar", ""),
                            usuario_id,
                        )
                        flash("Libro y ejemplar inicial registrados correctamente.", "ok")
                    except ReglaNegocio as exc:
                        conexion().rollback()
                        flash("Libro registrado correctamente.", "ok")
                        flash(f"No se pudo crear el ejemplar inicial: {exc}", "error")
                else:
                    flash("Libro registrado correctamente.", "ok")
                return redirect(url_for("libro", libro_id=libro_id))
            except ReglaNegocio as exc:
                conexion().rollback()
                flash(str(exc), "error")
                return render_template(
                    "libro_form.html",
                    libro=None,
                    valores=request.form,
                    areas=areas,
                    crear_ejemplar=crear_ejemplar,
                )
            except Exception:
                conexion().rollback()
                log.exception("Error al crear libro")
                flash("No se pudo registrar el libro.", "error")
                return render_template(
                    "libro_form.html",
                    libro=None,
                    valores=request.form,
                    areas=areas,
                    crear_ejemplar=crear_ejemplar,
                )
        return render_template(
            "libro_form.html",
            libro=None,
            valores={},
            areas=areas,
            crear_ejemplar=True,
        )

    @app.route("/libro/<int:libro_id>/editar", methods=["GET", "POST"])
    @requiere("catalogo.editar")
    def libro_editar(libro_id):
        datos = svc.libro(conexion(), libro_id)
        if not datos:
            abort(404)
        u = usuario_actual() or {}
        if "sede.admin" not in set(u.get("permisos") or []):
            sede_id = _sede_id()
            from app.db import consultar
            en_sede = sede_id is not None and bool(consultar(
                conexion(),
                "SELECT 1 AS ok FROM ejemplares WHERE libro_id = %s AND sede_id = %s",
                (libro_id, sede_id),
            ))
            if not en_sede:
                abort(403)
        areas = svc.areas(conexion())
        if request.method == "POST":
            try:
                cat.actualizar_libro(
                    conexion(), libro_id, request.form, usuario_actual()["id"], _sede_id()
                )
                flash("Libro actualizado correctamente.", "ok")
                return redirect(url_for("libro", libro_id=libro_id))
            except ReglaNegocio as exc:
                conexion().rollback()
                flash(str(exc), "error")
                return render_template(
                    "libro_form.html", libro=datos, valores=request.form, areas=areas
                )
            except Exception:
                conexion().rollback()
                log.exception("Error al editar libro %s", libro_id)
                flash("No se pudo actualizar el libro.", "error")
                return render_template(
                    "libro_form.html", libro=datos, valores=request.form, areas=areas
                )
        return render_template("libro_form.html", libro=datos, valores=datos, areas=areas)

    @app.route("/libro/<int:libro_id>/ejemplares", methods=["POST"])
    @requiere("catalogo.editar")
    def ejemplar_nuevo(libro_id):
        try:
            cat.agregar_ejemplar(
                conexion(),
                libro_id,
                _sede_id(),
                request.form.get("codigo", ""),
                usuario_actual()["id"],
            )
            flash("Ejemplar agregado correctamente.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al agregar ejemplar al libro %s", libro_id)
            flash("No se pudo agregar el ejemplar.", "error")
        return redirect(
            destino_seguro(request.form.get("volver"), url_for("libro", libro_id=libro_id))
        )

    @app.route("/ejemplares/<int:ejemplar_id>/estado", methods=["POST"])
    @requiere("catalogo.editar")
    def ejemplar_estado(ejemplar_id):
        try:
            cat.cambiar_estado_ejemplar(
                conexion(),
                ejemplar_id,
                request.form.get("estado", ""),
                usuario_actual()["id"],
                _sede_id(),
            )
            flash("Estado del ejemplar actualizado.", "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error al cambiar estado del ejemplar %s", ejemplar_id)
            flash("No se pudo actualizar el estado del ejemplar.", "error")
        return redirect(destino_seguro(request.form.get("volver"), url_for("catalogo")))
