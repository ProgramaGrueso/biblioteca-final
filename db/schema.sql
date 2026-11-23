PRAGMA foreign_keys = ON;

CREATE TABLE sedes (
    id INTEGER PRIMARY KEY, nombre TEXT NOT NULL UNIQUE, direccion TEXT, activa INTEGER NOT NULL DEFAULT 1);
CREATE TABLE roles (
    id INTEGER PRIMARY KEY, nombre TEXT NOT NULL UNIQUE, descripcion TEXT);
CREATE TABLE permisos (
    id INTEGER PRIMARY KEY, codigo TEXT NOT NULL UNIQUE, descripcion TEXT);
CREATE TABLE rol_permiso (
    rol_id INTEGER NOT NULL REFERENCES roles(id), permiso_id INTEGER NOT NULL REFERENCES permisos(id),
    PRIMARY KEY (rol_id, permiso_id));
CREATE TABLE usuarios (
    id INTEGER PRIMARY KEY, usuario TEXT NOT NULL UNIQUE, nombre TEXT NOT NULL, clave_hash TEXT NOT NULL,
    rol_id INTEGER NOT NULL REFERENCES roles(id), activo INTEGER NOT NULL DEFAULT 1,
    creado_en TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE usuario_sede (
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id), sede_id INTEGER NOT NULL REFERENCES sedes(id),
    PRIMARY KEY (usuario_id, sede_id));

CREATE TABLE libros (
    id INTEGER PRIMARY KEY, ol_key TEXT UNIQUE, titulo TEXT NOT NULL, subtitulo TEXT, autores TEXT,
    anio_primera_edicion INTEGER, editorial TEXT, isbn TEXT, idioma TEXT, materias TEXT, paginas INTEGER,
    portada_url TEXT, ediciones INTEGER, area TEXT);
CREATE TABLE ejemplares (
    id INTEGER PRIMARY KEY, libro_id INTEGER NOT NULL REFERENCES libros(id), sede_id INTEGER NOT NULL REFERENCES sedes(id),
    codigo TEXT NOT NULL UNIQUE,
    estado TEXT NOT NULL DEFAULT 'disponible' CHECK (estado IN ('disponible','prestado','reservado','en_reparacion','baja')));
CREATE TABLE socios (
    id INTEGER PRIMARY KEY, codigo TEXT NOT NULL UNIQUE, nombre TEXT NOT NULL, dni TEXT NOT NULL UNIQUE, correo TEXT,
    carrera TEXT NOT NULL, tipo TEXT NOT NULL CHECK (tipo IN ('estudiante','docente')),
    sede_id INTEGER NOT NULL REFERENCES sedes(id), activo INTEGER NOT NULL DEFAULT 1);
CREATE TABLE prestamos (
    id INTEGER PRIMARY KEY, ejemplar_id INTEGER NOT NULL REFERENCES ejemplares(id), socio_id INTEGER NOT NULL REFERENCES socios(id),
    usuario_id INTEGER REFERENCES usuarios(id), sede_id INTEGER NOT NULL REFERENCES sedes(id),
    fecha_prestamo TEXT NOT NULL, fecha_vencimiento TEXT NOT NULL, fecha_devolucion TEXT);
CREATE TABLE auditoria (
    id INTEGER PRIMARY KEY, usuario_id INTEGER REFERENCES usuarios(id), sede_id INTEGER REFERENCES sedes(id),
    accion TEXT NOT NULL, entidad TEXT, entidad_id INTEGER, detalle TEXT, creado_en TEXT NOT NULL DEFAULT (datetime('now')));

CREATE UNIQUE INDEX ux_prestamo_activo ON prestamos(ejemplar_id) WHERE fecha_devolucion IS NULL;
CREATE INDEX ix_prestamos_socio ON prestamos(socio_id);
CREATE INDEX ix_ejemplares_libro_sede ON ejemplares(libro_id, sede_id);
CREATE INDEX ix_libros_titulo ON libros(titulo);
