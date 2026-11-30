"""Servicios del CRUD de catálogo (libros) y gestión de ejemplares.

Todas las funciones reciben una conexión pymssql (`conn`), validan reglas de
negocio levantando `ReglaNegocio`, registran auditoría y confirman la transacción.
"""
import logging

from app.db import consultar, ejecutar
from app.servicios import ReglaNegocio, auditar

log = logging.getLogger("biblioteca.servicios_catalogo")
ESTADOS_EJEMPLAR_EDITABLES = ("disponible", "en_reparacion", "baja")


def _texto_opcional(datos, clave, max_len=None):
    valor = (datos.get(clave) or "").strip()
    if not valor:
        return None
    if max_len is not None and len(valor) > max_len:
        return valor[:max_len]
    return valor


def _entero_opcional(datos, clave, etiqueta, minimo=None, maximo=None):
    bruto = datos.get(clave)
    if bruto is None or str(bruto).strip() == "":
        return None
    try:
        valor = int(str(bruto).strip())
    except ValueError as exc:
        raise ReglaNegocio(f"{etiqueta} debe ser un número entero.") from exc
    if minimo is not None and valor < minimo:
        if maximo is not None:
            raise ReglaNegocio(f"{etiqueta} debe estar entre {minimo} y {maximo}.")
        raise ReglaNegocio(f"{etiqueta} debe ser mayor o igual a {minimo}.")
    if maximo is not None and valor > maximo:
        if minimo is not None:
            raise ReglaNegocio(f"{etiqueta} debe estar entre {minimo} y {maximo}.")
        raise ReglaNegocio(f"{etiqueta} debe ser menor o igual a {maximo}.")
    return valor


def _normalizar_libro(datos):
    datos = datos or {}
    titulo = (datos.get("titulo") or "").strip()
    if not titulo:
        raise ReglaNegocio("El título del libro es obligatorio.")
    if len(titulo) > 400:
        raise ReglaNegocio("El título no puede superar los 400 caracteres.")

    anio = _entero_opcional(
        datos, "anio_primera_edicion", "El año de primera edición", minimo=1400, maximo=2100
    )
    paginas = _entero_opcional(datos, "paginas", "El número de páginas", minimo=1)

    portada_url = _texto_opcional(datos, "portada_url", 300)
    if portada_url and not portada_url.startswith(("http://", "https://", "/static/")):
        raise ReglaNegocio("La URL de portada debe iniciar con http://, https:// o /static/.")

    url_digital = _texto_opcional(datos, "url_digital", 500)
    if url_digital and not url_digital.startswith(("http://", "https://")):
        raise ReglaNegocio("El enlace digital debe iniciar con http:// o https://.")

    return {
        "titulo": titulo,
        "subtitulo": _texto_opcional(datos, "subtitulo", 400),
        "autores": _texto_opcional(datos, "autores", 500),
        "anio_primera_edicion": anio,
        "editorial": _texto_opcional(datos, "editorial", 300),
        "isbn": _texto_opcional(datos, "isbn", 30),
        "idioma": _texto_opcional(datos, "idioma", 200),
        "materias": _texto_opcional(datos, "materias"),
        "paginas": paginas,
        "portada_url": portada_url,
        "area": _texto_opcional(datos, "area", 100),
        "url_digital": url_digital,
    }


def _generar_codigo_ejemplar(conn, sede_id, libro_id):
    prefijo = f"S{sede_id}-{libro_id:05d}-"
    existentes = {
        f["codigo"]
        for f in consultar(
            conn,
            "SELECT codigo FROM ejemplares WHERE codigo LIKE %s",
            (f"{prefijo}%",),
        )
    }
    n = len(existentes) + 1
    while f"{prefijo}{n}" in existentes:
        n += 1
    return f"{prefijo}{n}"[:30]


def crear_libro(conn, datos, usuario_id, sede_id):
    """Crea un libro en el catálogo y devuelve su id."""
    campos = _normalizar_libro(datos)
    cur = conn.cursor(as_dict=True)
    try:
        cur.execute(
            "INSERT INTO libros (titulo, subtitulo, autores, anio_primera_edicion, "
            "editorial, isbn, idioma, materias, paginas, portada_url, area, url_digital) "
            "OUTPUT INSERTED.id "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                campos["titulo"],
                campos["subtitulo"],
                campos["autores"],
                campos["anio_primera_edicion"],
                campos["editorial"],
                campos["isbn"],
                campos["idioma"],
                campos["materias"],
                campos["paginas"],
                campos["portada_url"],
                campos["area"],
                campos["url_digital"],
            ),
        )
        libro_id = int(cur.fetchone()["id"])
        auditar(
            conn,
            usuario_id,
            sede_id,
            "libro.crear",
            "libro",
            libro_id,
            f"Alta de libro: {campos['titulo']}",
        )
        return libro_id
    except ReglaNegocio:
        conn.rollback()
        raise
    except Exception as error:  # noqa: BLE001
        conn.rollback()
        log.exception("Error interno al crear libro")
        raise ReglaNegocio("No se pudo crear el libro. Verifica los datos ingresados.") from error
    finally:
        cur.close()


def actualizar_libro(conn, libro_id, datos, usuario_id, sede_id):
    """Actualiza los metadatos de un libro existente."""
    if not consultar(conn, "SELECT 1 AS ok FROM libros WHERE id = %s", (libro_id,)):
        raise ReglaNegocio("El libro no existe.")
    campos = _normalizar_libro(datos)
    try:
        ejecutar(
            conn,
            "UPDATE libros SET titulo = %s, subtitulo = %s, autores = %s, "
            "anio_primera_edicion = %s, editorial = %s, isbn = %s, idioma = %s, "
            "materias = %s, paginas = %s, portada_url = %s, area = %s, url_digital = %s "
            "WHERE id = %s",
            (
                campos["titulo"],
                campos["subtitulo"],
                campos["autores"],
                campos["anio_primera_edicion"],
                campos["editorial"],
                campos["isbn"],
                campos["idioma"],
                campos["materias"],
                campos["paginas"],
                campos["portada_url"],
                campos["area"],
                campos["url_digital"],
                libro_id,
            ),
        )
        auditar(
            conn,
            usuario_id,
            sede_id,
            "libro.editar",
            "libro",
            libro_id,
            f"Actualización de libro: {campos['titulo']}",
        )
    except ReglaNegocio:
        conn.rollback()
        raise
    except Exception as error:  # noqa: BLE001
        conn.rollback()
        log.exception("Error interno al actualizar libro %s", libro_id)
        raise ReglaNegocio("No se pudo actualizar el libro. Verifica los datos ingresados.") from error


def agregar_ejemplar(conn, libro_id, sede_id, codigo, usuario_id):
    """Agrega un ejemplar disponible de un libro en una sede y devuelve su id."""
    if not sede_id:
        raise ReglaNegocio("Debe seleccionar una sede activa.")
    if not consultar(conn, "SELECT 1 AS ok FROM sedes WHERE id = %s", (sede_id,)):
        raise ReglaNegocio("La sede seleccionada no existe.")
    if not consultar(conn, "SELECT 1 AS ok FROM libros WHERE id = %s", (libro_id,)):
        raise ReglaNegocio("El libro no existe.")

    codigo = (codigo or "").strip()
    if not codigo:
        codigo = _generar_codigo_ejemplar(conn, sede_id, libro_id)
    elif len(codigo) > 30:
        raise ReglaNegocio("El código del ejemplar no puede superar los 30 caracteres.")
    elif consultar(conn, "SELECT 1 AS ok FROM ejemplares WHERE codigo = %s", (codigo,)):
        raise ReglaNegocio(f"Ya existe un ejemplar con el código '{codigo}'.")

    cur = conn.cursor(as_dict=True)
    try:
        cur.execute(
            "INSERT INTO ejemplares (libro_id, sede_id, codigo, estado) "
            "OUTPUT INSERTED.id VALUES (%s, %s, %s, 'disponible')",
            (libro_id, sede_id, codigo),
        )
        ejemplar_id = int(cur.fetchone()["id"])
        auditar(
            conn,
            usuario_id,
            sede_id,
            "ejemplar.crear",
            "ejemplar",
            ejemplar_id,
            f"Alta de ejemplar {codigo} (libro #{libro_id})",
        )
        return ejemplar_id
    except ReglaNegocio:
        conn.rollback()
        raise
    except Exception as error:  # noqa: BLE001
        conn.rollback()
        texto_err = str(error)
        if "UNIQUE" in texto_err.upper() or "duplicate" in texto_err.lower():
            raise ReglaNegocio(f"Ya existe un ejemplar con el código '{codigo}'.") from error
        log.exception("Error interno al agregar ejemplar")
        raise ReglaNegocio("No se pudo agregar el ejemplar.") from error
    finally:
        cur.close()


def cambiar_estado_ejemplar(conn, ejemplar_id, nuevo_estado, usuario_id, sede_id):
    """Cambia el estado de un ejemplar entre disponible, en_reparacion y baja."""
    nuevo_estado = (nuevo_estado or "").strip()
    if nuevo_estado not in ESTADOS_EJEMPLAR_EDITABLES:
        raise ReglaNegocio(
            "Estado no válido. Los estados permitidos son: disponible, en_reparacion o baja."
        )
    filas = consultar(
        conn,
        "SELECT id, libro_id, sede_id, codigo, estado FROM ejemplares WHERE id = %s",
        (ejemplar_id,),
    )
    if not filas:
        raise ReglaNegocio("El ejemplar no existe.")
    ejemplar = filas[0]
    if sede_id is None or ejemplar["sede_id"] != sede_id:
        raise ReglaNegocio("El ejemplar no pertenece a la sede seleccionada.")
    if ejemplar["estado"] in ("prestado", "reservado"):
        raise ReglaNegocio(
            f"No se puede modificar un ejemplar en estado '{ejemplar['estado']}'."
        )

    try:
        ejecutar(
            conn,
            "UPDATE ejemplares SET estado = %s WHERE id = %s",
            (nuevo_estado, ejemplar_id),
        )
        auditar(
            conn,
            usuario_id,
            sede_id,
            "ejemplar.estado",
            "ejemplar",
            ejemplar_id,
            f"Ejemplar {ejemplar['codigo']}: {ejemplar['estado']} -> {nuevo_estado}",
        )
        if nuevo_estado == "disponible":
            # Si hay cola de reservas para el libro, el ejemplar reparado se aparta al primero.
            conn.commit()
            from app import servicios_ext as ext
            ext._apartar_a_siguiente(conn, ejemplar_id, ejemplar["libro_id"], sede_id)
    except ReglaNegocio:
        conn.rollback()
        raise
    except Exception as error:  # noqa: BLE001
        conn.rollback()
        log.exception("Error interno al actualizar estado de ejemplar %s", ejemplar_id)
        raise ReglaNegocio("No se pudo actualizar el estado del ejemplar.") from error
