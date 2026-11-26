"""Portal del lector: cada socio ve solo lo suyo, pide libros y renueva sus préstamos.

Todas las rutas exigen el permiso `mi.cuenta` y trabajan siempre con el socio ligado a la
sesión (`session['usuario']['socio_id']`); nunca aceptan un id de socio desde el navegador.
"""
import logging

from flask import abort, flash, redirect, render_template, request, url_for

from app import servicios_acceso as acceso
from app import servicios_ext as ext
from app.servicios import ReglaNegocio

log = logging.getLogger("biblioteca.web_lector")


def registrar(app, requiere, conexion, sede_activa, usuario_actual, destino_seguro):
    def _socio_id():
        socio_id = (usuario_actual() or {}).get("socio_id")
        if not socio_id:
            abort(403, description="Tu cuenta no está ligada a una ficha de socio.")
        return socio_id

    def _hacer(accion, volver="mi_cuenta"):
        try:
            flash(accion(), "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error en el portal del lector")
            flash("No se pudo completar la operación.", "error")
        return redirect(destino_seguro(request.form.get("volver"), url_for(volver)))

    @app.route("/mi-cuenta")
    @requiere("mi.cuenta")
    def mi_cuenta():
        socio = acceso.socio_de_usuario(conexion(), usuario_actual()["id"])
        if not socio:
            abort(403, description="Tu cuenta no está ligada a una ficha de socio.")
        ext.vencer_reservas(conexion())
        return render_template("mi_cuenta.html", socio=socio,
                               datos=acceso.datos_lector(conexion(), socio["id"]))

    @app.route("/mi-cuenta/pedir", methods=["POST"])
    @requiere("mi.cuenta")
    def mi_pedir_libro():
        def accion():
            try:
                libro_id = int(request.form.get("libro_id", "0"))
            except ValueError:
                raise ReglaNegocio("Libro no válido.")
            r = acceso.pedir_libro(conexion(), libro_id, _socio_id(), usuario_actual()["id"])
            if r["resultado"] == "apartado":
                return (f"Listo: el ejemplar {r['codigo']} quedó apartado para ti hasta el "
                        f"{r['vence']:%d/%m/%Y}. Retíralo en mostrador con tu código de socio.")
            return f"Ese libro está prestado. Entraste a la cola en la posición {r['posicion']}."
        return _hacer(accion, "mi_cuenta")

    @app.route("/mi-cuenta/reservas/<int:reserva_id>/cancelar", methods=["POST"])
    @requiere("mi.cuenta")
    def mi_cancelar_reserva(reserva_id):
        def accion():
            acceso.cancelar_reserva_propia(conexion(), reserva_id, _socio_id(), usuario_actual()["id"])
            return "Reserva cancelada."
        return _hacer(accion)

    @app.route("/mi-cuenta/prestamos/<int:prestamo_id>/renovar", methods=["POST"])
    @requiere("mi.cuenta")
    def mi_renovar(prestamo_id):
        def accion():
            nueva = acceso.renovar_propio(conexion(), prestamo_id, _socio_id(), usuario_actual()["id"])
            return f"Préstamo renovado. Nuevo vencimiento: {nueva:%d/%m/%Y}."
        return _hacer(accion)
