-- SQL Server (T-SQL). Se ejecuta dentro de la base biblioteca_final (la crea scripts/construir_bd.py).
CREATE TABLE sedes (
    id INT IDENTITY(1,1) PRIMARY KEY, nombre NVARCHAR(100) NOT NULL UNIQUE, direccion NVARCHAR(200) NULL,
    activa BIT NOT NULL DEFAULT 1);
CREATE TABLE roles (
    id INT IDENTITY(1,1) PRIMARY KEY, nombre NVARCHAR(50) NOT NULL UNIQUE, descripcion NVARCHAR(200) NULL);
CREATE TABLE permisos (
    id INT IDENTITY(1,1) PRIMARY KEY, codigo NVARCHAR(50) NOT NULL UNIQUE, descripcion NVARCHAR(200) NULL);
CREATE TABLE rol_permiso (
    rol_id INT NOT NULL REFERENCES roles(id), permiso_id INT NOT NULL REFERENCES permisos(id),
    PRIMARY KEY (rol_id, permiso_id));
CREATE TABLE usuarios (
    id INT IDENTITY(1,1) PRIMARY KEY, usuario NVARCHAR(50) NOT NULL UNIQUE, nombre NVARCHAR(100) NOT NULL,
    clave_hash NVARCHAR(255) NOT NULL, rol_id INT NOT NULL REFERENCES roles(id), activo BIT NOT NULL DEFAULT 1,
    creado_en DATETIME2 NOT NULL DEFAULT SYSDATETIME());
CREATE TABLE usuario_sede (
    usuario_id INT NOT NULL REFERENCES usuarios(id), sede_id INT NOT NULL REFERENCES sedes(id),
    PRIMARY KEY (usuario_id, sede_id));

CREATE TABLE libros (
    id INT IDENTITY(1,1) PRIMARY KEY, ol_key NVARCHAR(40) NULL UNIQUE, titulo NVARCHAR(400) NOT NULL,
    subtitulo NVARCHAR(400) NULL, autores NVARCHAR(500) NULL, anio_primera_edicion INT NULL,
    editorial NVARCHAR(300) NULL, isbn NVARCHAR(30) NULL, idioma NVARCHAR(200) NULL, materias NVARCHAR(MAX) NULL,
    paginas INT NULL, portada_url NVARCHAR(300) NULL, ediciones INT NULL, area NVARCHAR(100) NULL);
CREATE TABLE ejemplares (
    id INT IDENTITY(1,1) PRIMARY KEY, libro_id INT NOT NULL REFERENCES libros(id), sede_id INT NOT NULL REFERENCES sedes(id),
    codigo NVARCHAR(30) NOT NULL UNIQUE,
    estado NVARCHAR(20) NOT NULL DEFAULT 'disponible'
        CHECK (estado IN ('disponible','prestado','reservado','en_reparacion','baja')));
CREATE TABLE socios (
    id INT IDENTITY(1,1) PRIMARY KEY, codigo NVARCHAR(20) NOT NULL UNIQUE, nombre NVARCHAR(120) NOT NULL,
    dni NVARCHAR(15) NOT NULL UNIQUE, correo NVARCHAR(120) NULL, carrera NVARCHAR(100) NOT NULL,
    tipo NVARCHAR(12) NOT NULL CHECK (tipo IN ('estudiante','docente')),
    sede_id INT NOT NULL REFERENCES sedes(id), activo BIT NOT NULL DEFAULT 1);
CREATE TABLE prestamos (
    id INT IDENTITY(1,1) PRIMARY KEY, ejemplar_id INT NOT NULL REFERENCES ejemplares(id),
    socio_id INT NOT NULL REFERENCES socios(id), usuario_id INT NULL REFERENCES usuarios(id),
    sede_id INT NOT NULL REFERENCES sedes(id), fecha_prestamo DATE NOT NULL, fecha_vencimiento DATE NOT NULL,
    fecha_devolucion DATE NULL);
CREATE TABLE auditoria (
    id INT IDENTITY(1,1) PRIMARY KEY, usuario_id INT NULL REFERENCES usuarios(id), sede_id INT NULL REFERENCES sedes(id),
    accion NVARCHAR(60) NOT NULL, entidad NVARCHAR(60) NULL, entidad_id INT NULL, detalle NVARCHAR(500) NULL,
    creado_en DATETIME2 NOT NULL DEFAULT SYSDATETIME());

CREATE UNIQUE INDEX ux_prestamo_activo ON prestamos(ejemplar_id) WHERE fecha_devolucion IS NULL;
CREATE INDEX ix_prestamos_socio ON prestamos(socio_id);
CREATE INDEX ix_ejemplares_libro_sede ON ejemplares(libro_id, sede_id);
CREATE INDEX ix_libros_titulo ON libros(titulo);
