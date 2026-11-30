-- Extensión del esquema: renovaciones, reservas de libros, multas y reserva de salas/equipos.
-- Es idempotente (se puede volver a ejecutar sin borrar nada) y la aplican
-- scripts/construir_bd.py y scripts/migrar_extension.py. Separador: líneas GO.

IF COL_LENGTH('prestamos', 'renovaciones') IS NULL
    ALTER TABLE prestamos ADD renovaciones INT NOT NULL CONSTRAINT df_prestamos_renovaciones DEFAULT 0;
GO

IF OBJECT_ID('reservas', 'U') IS NULL
CREATE TABLE reservas (
    id INT IDENTITY(1,1) PRIMARY KEY,
    libro_id INT NOT NULL REFERENCES libros(id),
    socio_id INT NOT NULL REFERENCES socios(id),
    sede_id INT NOT NULL REFERENCES sedes(id),
    creada_en DATETIME2 NOT NULL DEFAULT SYSDATETIME(),
    -- pendiente: en cola · lista: ya tiene ejemplar apartado · atendida: se prestó
    estado NVARCHAR(12) NOT NULL DEFAULT 'pendiente'
        CHECK (estado IN ('pendiente','lista','atendida','cancelada','vencida')),
    ejemplar_id INT NULL REFERENCES ejemplares(id),
    vence_el DATE NULL);
GO

IF OBJECT_ID('multas', 'U') IS NULL
CREATE TABLE multas (
    id INT IDENTITY(1,1) PRIMARY KEY,
    prestamo_id INT NOT NULL UNIQUE REFERENCES prestamos(id),
    socio_id INT NOT NULL REFERENCES socios(id),
    dias INT NOT NULL, monto DECIMAL(8,2) NOT NULL,
    pagada BIT NOT NULL DEFAULT 0,
    creada_en DATETIME2 NOT NULL DEFAULT SYSDATETIME(),
    pagada_en DATETIME2 NULL);
GO

IF OBJECT_ID('recursos', 'U') IS NULL
CREATE TABLE recursos (
    id INT IDENTITY(1,1) PRIMARY KEY,
    sede_id INT NOT NULL REFERENCES sedes(id),
    tipo NVARCHAR(12) NOT NULL CHECK (tipo IN ('sala','tablet','computadora')),
    nombre NVARCHAR(60) NOT NULL,
    activo BIT NOT NULL DEFAULT 1,
    CONSTRAINT ux_recurso_nombre UNIQUE (sede_id, nombre));
GO

IF OBJECT_ID('reservas_recurso', 'U') IS NULL
CREATE TABLE reservas_recurso (
    id INT IDENTITY(1,1) PRIMARY KEY,
    recurso_id INT NOT NULL REFERENCES recursos(id),
    socio_id INT NOT NULL REFERENCES socios(id),
    usuario_id INT NULL REFERENCES usuarios(id),
    inicio DATETIME2 NOT NULL, fin DATETIME2 NOT NULL,
    estado NVARCHAR(10) NOT NULL DEFAULT 'activa' CHECK (estado IN ('activa','cancelada')),
    creada_en DATETIME2 NOT NULL DEFAULT SYSDATETIME());
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_reservas_recurso')
    CREATE INDEX ix_reservas_recurso ON reservas_recurso(recurso_id, inicio);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_reservas_libro')
    CREATE INDEX ix_reservas_libro ON reservas(libro_id, sede_id, estado);
GO

-- Permitir múltiples libros manuales sin ol_key (reemplaza el UNIQUE sin filtro por índice único filtrado).
DECLARE @uq_ol_key SYSNAME;
SELECT TOP 1 @uq_ol_key = kc.name
FROM sys.key_constraints kc
JOIN sys.index_columns ic
    ON ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id
JOIN sys.columns c
    ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE kc.type = 'UQ'
  AND kc.parent_object_id = OBJECT_ID('dbo.libros')
  AND c.name = 'ol_key';
IF @uq_ol_key IS NOT NULL
BEGIN
    DECLARE @sql_drop NVARCHAR(MAX) = N'ALTER TABLE dbo.libros DROP CONSTRAINT ' + QUOTENAME(@uq_ol_key);
    EXEC sp_executesql @sql_drop;
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'ux_libros_ol_key' AND object_id = OBJECT_ID('dbo.libros')
)
    CREATE UNIQUE INDEX ux_libros_ol_key ON libros(ol_key) WHERE ol_key IS NOT NULL;
GO

IF OBJECT_ID('notificaciones', 'U') IS NULL
CREATE TABLE notificaciones (
    id INT IDENTITY(1,1) PRIMARY KEY,
    sede_id INT NOT NULL REFERENCES sedes(id),
    socio_id INT NOT NULL REFERENCES socios(id),
    tipo NVARCHAR(30) NOT NULL CHECK (tipo IN ('vencimiento_proximo','prestamo_vencido','reserva_lista')),
    asunto NVARCHAR(160) NOT NULL,
    mensaje NVARCHAR(600) NOT NULL,
    estado NVARCHAR(15) NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente','enviada','descartada')),
    referencia_id INT NULL,
    creada_en DATETIME2 NOT NULL DEFAULT SYSDATETIME(),
    enviada_en DATETIME2 NULL);
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'ix_notificaciones_sede_estado' AND object_id = OBJECT_ID('dbo.notificaciones')
)
    CREATE INDEX ix_notificaciones_sede_estado ON notificaciones(sede_id, estado, creada_en DESC);
GO

GO

-- Acceso por roles: una cuenta de lector se liga a su ficha de socio.
IF COL_LENGTH('usuarios', 'socio_id') IS NULL
    ALTER TABLE usuarios ADD socio_id INT NULL REFERENCES socios(id);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ux_usuarios_socio')
    EXEC('CREATE UNIQUE INDEX ux_usuarios_socio ON usuarios(socio_id) WHERE socio_id IS NOT NULL');
GO


GO

-- SIGECQ: los roles son un maestro con código único y estado A/I; nunca se borran.
IF COL_LENGTH('roles', 'codigo') IS NULL ALTER TABLE roles ADD codigo NVARCHAR(20) NULL;
GO

IF COL_LENGTH('roles', 'activo') IS NULL
    ALTER TABLE roles ADD activo BIT NOT NULL CONSTRAINT df_roles_activo DEFAULT 1 WITH VALUES;
GO

-- Libros digitales: si url_digital tiene valor, el título es de la Biblioteca Virtual (sin ejemplares físicos).
IF COL_LENGTH('libros', 'url_digital') IS NULL
    ALTER TABLE libros ADD url_digital NVARCHAR(500) NULL;
GO

-- Auditoría: desde dónde se hizo cada acción. La conexión web fija ip y agente con
-- sp_set_session_context y estos DEFAULT los toman solos, también en los procedimientos almacenados.
IF COL_LENGTH('auditoria', 'ip') IS NULL
    ALTER TABLE auditoria ADD ip NVARCHAR(45) NULL
        CONSTRAINT df_auditoria_ip DEFAULT CAST(SESSION_CONTEXT(N'ip') AS NVARCHAR(45));
GO
IF COL_LENGTH('auditoria', 'agente') IS NULL
    ALTER TABLE auditoria ADD agente NVARCHAR(200) NULL
        CONSTRAINT df_auditoria_agente DEFAULT CAST(SESSION_CONTEXT(N'agente') AS NVARCHAR(200));
GO

-- Auditoría de solo inserción: ninguna aplicación ni cuenta de la app puede editar o borrar filas.
IF OBJECT_ID('tr_auditoria_solo_insertar', 'TR') IS NULL
EXEC('CREATE TRIGGER tr_auditoria_solo_insertar ON auditoria INSTEAD OF UPDATE, DELETE AS
BEGIN
    THROW 50001, N''La auditoría es de solo inserción: no se modifica ni se borra.'', 1;
END');
GO
