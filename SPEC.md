# Biblioteca Final — especificación común (contrato entre agentes)

Sistema de gestión de una **biblioteca universitaria multisede** (todas las carreras) con roles, sedes y usuarios
(estilo sistema de gestión institucional) y un **módulo de IA que recomienda libros**. Todo en Python.
Proyecto de curso (Lenguaje de Programación). El profesor permite IA. Audiencia: lo va a exponer un estudiante,
así que el código debe ser **claro, simple y legible**: nada de sobreingeniería, comentarios solo donde aporten.

Raíz: `/mnt/Datos/Proyecto/biblioteca_final` · Python: `.venv/bin/python` (ya tiene flask, werkzeug, numpy, pandas,
scikit-learn; sentence-transformers se instala en segundo plano: el archivo `data/.pip_done` dirá `PIP_OK` o `PIP_FAIL`).
Base: **SQLite** en `data/biblioteca.db` (esquema EXACTO en `db/schema.sql`, no lo cambies sin avisar en tu resumen).
Datos de origen (scrapeo de Open Library, 4371 títulos): `data/origen/libros.json` (lista de dicts con claves
ol_key, titulo, subtitulo, autores, anio_primera_edicion, editorial, isbn, idioma, materias, paginas, portada_url,
ediciones, materia_busqueda). El proyecto viejo, solo lectura, está en `/mnt/Datos/Proyecto/biblioteca` (no lo modifiques).

## Reglas generales
- Solo librerías ya instaladas (+ sentence-transformers para IA). SQL siempre parametrizado (`?`). Nada de claves en el código.
- Cada agente toca SOLO los archivos que le pertenecen. No toques `db/schema.sql`, `SPEC.md` ni archivos de otros.
- Commits git pequeños y claros, solo con tus rutas: `git add <tus rutas> && git -c user.name=Claudia -c user.email=claudia@local commit -m "..."`.
  Si falla por `index.lock`, espera unos segundos y reintenta.
- Verifica ejecutando de verdad (tests, comandos). Si algo no se pudo hacer, dilo con la salida exacta; nunca inventes resultados.
- Tiempo máximo: ~35 minutos. Prioriza que funcione de punta a punta antes de pulir.
- Todo texto de interfaz y documentación en español. Los datos de demo son SINTÉTICOS y deben decirlo en el README.
- No muestres ni imprimas contraseñas reales; las de demo son `demo1234` y solo viven como hash en la base.

## Dominio
- 3 sedes: `Sede Lima Centro`, `Sede Lima Norte`, `Sede Arequipa`.
- Roles: `Administrador` (todos los permisos), `Bibliotecario` (todo salvo `usuario.admin`, `rol.admin`, `sede.admin`),
  `Consulta` (`catalogo.ver`, `prestamo.ver`, `socio.ver`, `reporte.ver`, `ia.usar`).
- Permisos (códigos): `catalogo.ver`, `catalogo.editar`, `prestamo.ver`, `prestamo.registrar`, `prestamo.devolver`,
  `socio.ver`, `socio.editar`, `usuario.admin`, `rol.admin`, `sede.admin`, `auditoria.ver`, `ia.usar`, `reporte.ver`.
- Usuarios del personal acceden solo a sus sedes (`usuario_sede`). Demo: `admin` (todas las sedes, Administrador),
  `biblio_centro` (Bibliotecario, Lima Centro), `biblio_norte` (Bibliotecario, Lima Norte), `consulta` (Consulta, todas). Clave `demo1234`.
- Socios (lectores): estudiantes y docentes de ~14 carreras (p. ej. Odontología, Ingeniería de Sistemas, Derecho,
  Medicina Humana, Administración, Psicología, Arquitectura, Ingeniería Civil, Contabilidad, Educación, Enfermería,
  Marketing, Ingeniería Industrial, Comunicaciones). Regla de negocio: máximo 3 préstamos activos por socio; plazo 7 días.
- Un ejemplar solo puede estar en un préstamo activo (índice único parcial); al prestar pasa a `prestado`, al devolver a `disponible`.
- Toda operación sensible (login, préstamo, devolución, alta/edición de usuario, cambios de rol) se registra en `auditoria`.

## Interfaz del módulo de IA (la implementa el agente B, la consume el agente C)
Archivo `ia/recomendador.py`, clase `Recomendador`:
```python
Recomendador(db_path="data/biblioteca.db", backend="auto", cache_dir="data/ia_cache")
  .construir()                      # (re)calcula e guarda el índice en cache_dir
  .backend                          # "embeddings" o "tfidf" (el que quedó activo)
  .buscar(texto, k=10, sede_id=None)      # búsqueda semántica en lenguaje natural
  .similares(libro_id, k=8)               # libros parecidos por contenido
  .tambien_prestaron(libro_id, k=8)       # filtrado colaborativo con el historial de préstamos
  .para_socio(socio_id, k=10)             # recomendación personalizada (híbrida)
# Todos devuelven list[dict] con claves: libro_id, titulo, autores, score (float 0-1), motivo (str corto en español)
```
Si `sede_id` se da, solo libros con al menos un ejemplar en esa sede. Debe ser rápido (< 300 ms por consulta tras cargar) y
cargarse una sola vez por proceso. CLI: `python -m ia.recomendador construir|buscar "texto"|libro ID|socio ID`.
Un `Recomendador` debe poder usarse desde Flask sin reconstruir el índice en cada petición.

## Reparto
- **Agente A — datos y reglas** (`scripts/construir_bd.py`, `scripts/datos_demo.py`, `app/db.py`, `app/servicios.py`,
  `tests/test_servicios.py`): construye `data/biblioteca.db` desde schema.sql + libros.json (ejemplares repartidos en las 3 sedes,
  columna `area` derivada de `materias`), siembra roles/permisos/sedes/usuarios/socios y un **historial de préstamos sintético**
  (~3000 préstamos, sesgado por carrera para que la IA tenga señal real), y expone la capa de reglas de negocio (servicios).
- **Agente B — IA** (`ia/`, `tests/test_ia.py`, `ia/EVALUACION.md`).
- **Agente C — aplicación web Flask** (`app/web.py` y paquete `app/web/…` si lo necesitas, `app/templates/`, `app/static/`, `tests/test_web.py`).
  Consume `app/servicios.py` (A) y `ia/recomendador.py` (B). Si alguno aún no existe cuando lo necesites, codifica contra la
  interfaz documentada aquí y degrada con elegancia (try/except al importar); el integrador (Claudia) cierra las costuras.

### Contrato de `app/db.py` y `app/servicios.py` (A lo implementa, C lo consume)
```python
# app/db.py
def conectar(db_path=None) -> sqlite3.Connection   # row_factory=sqlite3.Row, foreign_keys=ON; ruta por defecto data/biblioteca.db
# app/servicios.py  (todas reciben `conn` como primer argumento y levantan ReglaNegocio(str) con mensaje en español)
class ReglaNegocio(Exception)
verificar_login(conn, usuario, clave) -> dict | None        # {id,usuario,nombre,rol,rol_id,permisos:set[str],sedes:[{id,nombre}]}
registrar_prestamo(conn, ejemplar_id, socio_id, usuario_id, sede_id) -> int   # valida estado, tope de 3, socio activo, sede del ejemplar; audita
registrar_devolucion(conn, prestamo_id, usuario_id) -> None  # valida que esté activo; audita; deja ejemplar disponible
prestamos_activos(conn, sede_id=None, solo_vencidos=False) -> list[Row]
ejemplares_de_libro(conn, libro_id, sede_id=None) -> list[Row]
buscar_libros(conn, texto="", sede_id=None, area=None, limite=50, offset=0) -> list[Row]   # búsqueda textual simple
resumen_sede(conn, sede_id=None) -> dict   # {libros, ejemplares, disponibles, prestados, socios, prestamos_activos, vencidos}
auditar(conn, usuario_id, sede_id, accion, entidad=None, entidad_id=None, detalle=None) -> None
crear_usuario(conn, usuario, nombre, clave, rol_id, sedes_ids, actor_id) -> int   # clave con werkzeug.security.generate_password_hash
cambiar_rol(conn, usuario_id, rol_id, actor_id) -> None
set_permisos_rol(conn, rol_id, codigos, actor_id) -> None
```
