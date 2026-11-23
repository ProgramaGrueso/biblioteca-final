-- Procedimientos almacenados de la biblioteca (SQL Server / T-SQL).
-- Reglas críticas: préstamo y devolución se ejecutan dentro de una transacción,
-- con bloqueo (UPDLOCK, HOLDLOCK) para que dos bibliotecarios no presten el mismo
-- ejemplar a la vez, y con auditoría en la misma transacción.
-- Se instalan con CREATE OR ALTER: se pueden volver a cargar sin borrar nada.

CREATE OR ALTER PROCEDURE dbo.usp_Prestamo_Registrar
    @ejemplar_id INT,
    @socio_id    INT,
    @usuario_id  INT,
    @sede_id     INT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @prestamo_id INT;
    DECLARE @hoy DATE = CAST(GETDATE() AS DATE);

    BEGIN TRY
        BEGIN TRANSACTION;

        -- 1) El socio debe existir y estar activo.
        IF NOT EXISTS (SELECT 1 FROM socios WHERE id = @socio_id AND activo = 1)
            THROW 50001, N'El socio no existe o está inactivo.', 1;

        -- 2) Bloqueamos el ejemplar hasta terminar la transacción: si otro
        --    bibliotecario intenta prestarlo a la vez, esperará y verá el estado real.
        DECLARE @estado NVARCHAR(20), @sede_ejemplar INT;
        SELECT @estado = estado, @sede_ejemplar = sede_id
          FROM ejemplares WITH (UPDLOCK, HOLDLOCK)
         WHERE id = @ejemplar_id;

        IF @estado IS NULL
            THROW 50002, N'El ejemplar no existe.', 1;
        IF @sede_ejemplar <> @sede_id
            THROW 50003, N'El ejemplar no pertenece a la sede seleccionada.', 1;
        IF @estado <> N'disponible'
            THROW 50004, N'El ejemplar no está disponible: ya fue prestado o está reservado.', 1;

        -- 3) Tope de 3 préstamos activos por socio.
        IF (SELECT COUNT(*) FROM prestamos WITH (UPDLOCK, HOLDLOCK)
             WHERE socio_id = @socio_id AND fecha_devolucion IS NULL) >= 3
            THROW 50005, N'El socio alcanzó el límite de 3 préstamos activos.', 1;

        -- 4) Registramos el préstamo (plazo de 7 días) y actualizamos el ejemplar.
        INSERT INTO prestamos (ejemplar_id, socio_id, usuario_id, sede_id,
                               fecha_prestamo, fecha_vencimiento)
        VALUES (@ejemplar_id, @socio_id, @usuario_id, @sede_id,
                @hoy, DATEADD(day, 7, @hoy));

        SET @prestamo_id = SCOPE_IDENTITY();

        UPDATE ejemplares SET estado = N'prestado' WHERE id = @ejemplar_id;

        -- 5) Auditoría en la misma transacción.
        INSERT INTO auditoria (usuario_id, sede_id, accion, entidad, entidad_id, detalle)
        VALUES (@usuario_id, @sede_id, N'prestamo.registrar', N'prestamo', @prestamo_id,
                N'Ejemplar ' + CONVERT(NVARCHAR(20), @ejemplar_id)
                + N' prestado al socio ' + CONVERT(NVARCHAR(20), @socio_id));

        COMMIT TRANSACTION;

        SELECT @prestamo_id AS prestamo_id;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH
END
GO

CREATE OR ALTER PROCEDURE dbo.usp_Prestamo_Devolver
    @prestamo_id INT,
    @usuario_id  INT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @ejemplar_id INT, @socio_id INT, @sede_id INT, @ya_devuelto DATE;
    DECLARE @hoy DATE = CAST(GETDATE() AS DATE);

    BEGIN TRY
        BEGIN TRANSACTION;

        -- Bloqueamos el préstamo para que una devolución doble no se duplique.
        SELECT @ejemplar_id = ejemplar_id,
               @socio_id    = socio_id,
               @sede_id     = sede_id,
               @ya_devuelto = fecha_devolucion
          FROM prestamos WITH (UPDLOCK, HOLDLOCK)
         WHERE id = @prestamo_id;

        IF @ejemplar_id IS NULL
            THROW 50010, N'El préstamo no existe.', 1;
        IF @ya_devuelto IS NOT NULL
            THROW 50011, N'El préstamo ya fue devuelto.', 1;

        UPDATE prestamos SET fecha_devolucion = @hoy WHERE id = @prestamo_id;
        UPDATE ejemplares SET estado = N'disponible' WHERE id = @ejemplar_id;

        INSERT INTO auditoria (usuario_id, sede_id, accion, entidad, entidad_id, detalle)
        VALUES (@usuario_id, @sede_id, N'prestamo.devolver', N'prestamo', @prestamo_id,
                N'Devolución del ejemplar ' + CONVERT(NVARCHAR(20), @ejemplar_id)
                + N' del socio ' + CONVERT(NVARCHAR(20), @socio_id));

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH
END
GO
