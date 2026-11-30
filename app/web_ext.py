"""Rutas ampliadas: autocompletado de socios, reservas de libros, salas y equipos,
renovaciones, multas y las páginas informativas (recursos virtuales, FAQ, listas de lectura).

Se registran desde `app/web.py` con `registrar(app, ...)`; reciben sus utilidades
(permisos, conexión, sede) por parámetro para no importarse en círculo.
"""
import logging
from datetime import date, datetime

from flask import flash, jsonify, redirect, render_template, request, url_for

from app import servicios as svc
from app import servicios_ext as ext
from app.db import consultar
from app.servicios import ReglaNegocio

log = logging.getLogger("biblioteca.web_ext")

# Enlaces reales y abiertos, más los que menciona la propia biblioteca UTP.
RECURSOS_VIRTUALES = [
    ("Libros electrónicos", [
        ("e-libro", "https://tubiblioteca.utp.edu.pe/", "Plataforma de libros electrónicos con descarga parcial en PDF. Acceso con credenciales institucionales."),
        ("Open Library", "https://openlibrary.org/", "Catálogo abierto de millones de libros; de aquí viene el catálogo de este sistema."),
        ("Project Gutenberg", "https://www.gutenberg.org/", "Más de 70 000 libros clásicos de dominio público."),
    ]),
    ("Revistas y artículos científicos", [
        ("SciELO", "https://scielo.org/", "Biblioteca científica en línea de revistas de acceso abierto de Iberoamérica."),
        ("Redalyc", "https://www.redalyc.org/", "Red de revistas científicas de América Latina, el Caribe, España y Portugal."),
        ("DOAJ", "https://doaj.org/", "Directorio de revistas de acceso abierto revisadas por pares."),
        ("Google Académico", "https://scholar.google.com/", "Buscador de literatura académica."),
    ]),
    ("Tesis y repositorios", [
        ("Repositorio institucional UTP", "https://repositorio.utp.edu.pe/", "Producción académica y científica de la universidad, de acceso abierto."),
        ("RENATI (SUNEDU)", "https://renati.sunedu.gob.pe/", "Registro nacional de trabajos de investigación del Perú."),
    ]),
]

PREGUNTAS = [
    ("¿Quiénes pueden usar la biblioteca?", "Toda la comunidad universitaria: estudiantes, docentes, egresados y personal administrativo."),
    ("¿Cuántos libros puedo llevar y por cuánto tiempo?", f"Hasta 3 préstamos activos a la vez, cada uno por 7 días. Se puede renovar una sola vez por {ext.DIAS_RENOVACION} días más, siempre que el préstamo no esté vencido y nadie tenga reservado el libro."),
    ("¿Qué pasa si devuelvo un libro tarde?", f"Se registra una multa de S/ {ext.MULTA_POR_DIA} por cada día de atraso. Mientras la multa esté pendiente no se pueden pedir más libros."),
    ("¿Cómo reservo un libro que está prestado?", f"Desde la ficha del libro, cuando no hay ejemplares disponibles en la sede. Cada socio puede tener hasta {ext.MAX_RESERVAS_LIBRO} reservas activas. Cuando el libro vuelve se aparta para el primero de la cola durante {ext.DIAS_RETIRO} días."),
    ("¿Cómo reservo una sala, una tablet o una computadora?", "En «Salas y equipos»: eliges el recurso, el día y la hora. Las salas se reservan hasta 2 horas, las tablets hasta 4 horas al día y las computadoras hasta 2 horas al día. Atención de 8:00 a 21:00."),
    ("¿Puedo descargar los libros electrónicos?", "Casi todas las plataformas permiten lectura sin conexión dentro de su propia aplicación, pero no descargar el PDF completo. e-libro permite una descarga parcial en PDF."),
    ("No encuentro un libro en el catálogo, ¿qué hago?", "Pregunta al asistente de IA: busca por significado, no solo por palabras exactas. Si el libro es parte del sílabo, revisa los recursos virtuales."),
]


def registrar(app, requiere, conexion, sede_activa, usuario_actual, destino_seguro):
    def _sede_id():
        sede = sede_activa()
        return sede["id"] if sede else None

    def _hacer(accion, defecto, endpoint, **vista):
        """Ejecuta `accion` y avisa; revierte la transacción si algo falla."""
        try:
            flash(accion(), "ok")
        except ReglaNegocio as exc:
            conexion().rollback()
            flash(str(exc), "error")
        except Exception:
            conexion().rollback()
            log.exception("Error en %s", endpoint)
            flash("No se pudo completar la operación.", "error")
        return redirect(destino_seguro(request.form.get("volver"), url_for(defecto, **vista)))

    def _entero(nombre):
        try:
            return int(request.form.get(nombre, "0"))
        except ValueError:
            return 0

    # -- Autocompletado de socios -------------------------------------------
    @app.route("/api/socios/sugerir")
    @requiere("socio.ver")
    def api_socios_sugerir():
        filas = ext.sugerir_socios(conexion(), request.args.get("q", ""), _sede_id())
        return jsonify([{"id": f["id"], "codigo": f["codigo"], "nombre": f["nombre"],
                         "carrera": f["carrera"]} for f in filas])

    @app.route("/api/libros/sugerir")
    @requiere("catalogo.ver")
    def api_libros_sugerir():
        filas = ext.sugerir_libros(conexion(), request.args.get("q", ""), _sede_id())
        return jsonify([{"id": f["id"], "principal": f["titulo"],
                         "detalle": " · ".join(x for x in (f["autores"], f["area"],
                                                           "Digital" if f["url_digital"] else None) if x),
                         "url": url_for("libro", libro_id=f["id"])} for f in filas])

    @app.route("/api/usuarios/sugerir")
    @requiere("usuario.admin")
    def api_usuarios_sugerir():
        from app import servicios_acceso as acceso
        filas = acceso.sugerir_usuarios(conexion(), request.args.get("q", ""))
        return jsonify([{"id": f["id"], "principal": f["usuario"],
                         "detalle": f"{f['nombre']} · {f['rol']}"} for f in filas])

    # -- Renovaciones ---------------------------------------------------------
    @app.route("/prestamos/<int:prestamo_id>/renovar", methods=["POST"])
    @requiere("prestamo.registrar")
    def prestamo_renovar(prestamo_id):
        def accion():
            nueva = ext.renovar(conexion(), prestamo_id, usuario_actual()["id"], sede_id=_sede_id())
            return f"Préstamo renovado. Nuevo vencimiento: {nueva:%d/%m/%Y}."
        return _hacer(accion, "prestamos", "prestamo_renovar")

    # -- Reservas de libros -----------------------------------------------------
    @app.route("/reservas")
    @requiere("reserva.ver")
    def reservas():
        ext.vencer_reservas(conexion())
        return render_template("reservas.html", reservas=ext.listar_reservas(conexion(), _sede_id()))

    @app.route("/reservas/libro", methods=["POST"])
    @requiere("reserva.registrar")
    def reserva_libro():
        def accion():
            posicion = ext.reservar_libro(conexion(), _entero("libro_id"), _entero("socio_id"),
                                          _sede_id(), usuario_actual()["id"])
            return f"Reserva registrada. Posición en la cola: {posicion}."
        return _hacer(accion, "reservas", "reserva_libro")

    @app.route("/reservas/<int:reserva_id>/cancelar", methods=["POST"])
    @requiere("reserva.registrar")
    def reserva_cancelar(reserva_id):
        def accion():
            ext.cancelar_reserva(conexion(), reserva_id, usuario_actual()["id"], sede_id=_sede_id())
            return "Reserva cancelada."
        return _hacer(accion, "reservas", "reserva_cancelar")

    # -- Salas, tablets y computadoras ---------------------------------------------
    @app.route("/recursos")
    @requiere("reserva.ver")
    def recursos():
        try:
            dia = date.fromisoformat(request.args.get("dia", ""))
        except ValueError:
            dia = date.today()
        sede = _sede_id()
        recursos_sede = ext.listar_recursos(conexion(), sede)
        por_recurso = {}
        for r in ext.reservas_del_dia(conexion(), sede, dia):
            por_recurso.setdefault(r["recurso_id"], []).append(r)
        grupos = []
        for tipo in ("sala", "tablet", "computadora"):
            items = [dict(r, reservas=por_recurso.get(r["id"], [])) for r in recursos_sede if r["tipo"] == tipo]
            grupos.append({"tipo": tipo, "titulo": {"sala": "Salas grupales", "tablet": "Tablets",
                                                    "computadora": "Computadoras"}[tipo],
                           "limite": ext.LIMITES_RECURSO[tipo], "recursos": items})
        horas = [f"{h:02d}:{m:02d}" for h in range(ext.HORA_APERTURA, ext.HORA_CIERRE) for m in (0, 30)]
        return render_template("recursos.html", grupos=grupos, dia=dia, horas=horas,
                               recursos=recursos_sede)

    @app.route("/recursos/reservar", methods=["POST"])
    @requiere("reserva.registrar")
    def recurso_reservar():
        dia = request.form.get("dia", "")

        def accion():
            try:
                inicio = datetime.strptime(f"{dia} {request.form.get('hora', '')}", "%Y-%m-%d %H:%M")
            except ValueError:
                raise ReglaNegocio("Indica un día y una hora válidos.")
            fin = ext.reservar_recurso(conexion(), _entero("recurso_id"), _entero("socio_id"), inicio,
                                       _entero("minutos"), usuario_actual()["id"], sede_id=_sede_id())
            return f"Reserva confirmada de {inicio:%H:%M} a {fin:%H:%M}."
        return _hacer(accion, "recursos", "recurso_reservar", dia=dia)

    @app.route("/recursos/reservas/<int:reserva_id>/cancelar", methods=["POST"])
    @requiere("reserva.registrar")
    def recurso_cancelar(reserva_id):
        def accion():
            ext.cancelar_reserva_recurso(conexion(), reserva_id, usuario_actual()["id"], sede_id=_sede_id())
            return "Reserva cancelada."
        return _hacer(accion, "recursos", "recurso_cancelar", dia=request.form.get("dia", ""))

    # -- Multas -------------------------------------------------------------------
    @app.route("/multas")
    @requiere("moroso.ver")
    def multas():
        ver_todas = request.args.get("todas") == "1"
        lista = ext.listar_multas(conexion(), _sede_id(), solo_pendientes=not ver_todas)
        total = sum(m["monto"] for m in lista if not m["pagada"])
        return render_template("multas.html", multas=lista, total=total, ver_todas=ver_todas,
                               por_dia=ext.MULTA_POR_DIA)

    @app.route("/multas/<int:multa_id>/cobrar", methods=["POST"])
    @requiere("multa.gestionar")
    def multa_cobrar(multa_id):
        def accion():
            ext.cobrar_multa(conexion(), multa_id, usuario_actual()["id"], _sede_id())
            return "Multa cobrada."
        return _hacer(accion, "multas", "multa_cobrar")

    # -- Páginas informativas ---------------------------------------------------------
    @app.route("/recursos-virtuales")
    @requiere("catalogo.ver")
    def recursos_virtuales():
        return render_template("recursos_virtuales.html", secciones=RECURSOS_VIRTUALES)

    @app.route("/faq")
    @requiere("catalogo.ver")
    def faq():
        return render_template("faq.html", preguntas=PREGUNTAS)

    @app.route("/listas")
    @requiere("catalogo.ver")
    def listas():
        areas = [a["area"] for a in consultar(
            conexion(), "SELECT DISTINCT area FROM libros WHERE area IS NOT NULL ORDER BY area")]
        area = request.args.get("area") or (areas[0] if areas else "")
        libros = ext.lecturas_por_area(conexion(), area) if area in areas else []
        return render_template("listas.html", areas=areas, area=area, libros=libros)
