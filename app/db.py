"""Conexión a SQL Server con pymssql. Los datos de conexión salen de .env (nunca del código)."""
import os

import pymssql

from app import config  # noqa: F401  (carga .env)


def conectar(db=None, autocommit=False):
    """Conexión a la base (por defecto MSSQL_DB). Usa db='master' para crear/borrar bases."""
    return pymssql.connect(
        server=os.environ["MSSQL_HOST"], port=os.environ.get("MSSQL_PORT", "1433"),
        user=os.environ["MSSQL_USER"], password=os.environ["MSSQL_PASSWORD"],
        database=db or os.environ["MSSQL_DB"], autocommit=autocommit, charset="UTF-8",
    )


def consultar(conn, sql, params=()):
    """SELECT -> lista de dict. Parámetros con %s."""
    cur = conn.cursor(as_dict=True)
    cur.execute(sql, params)
    filas = cur.fetchall()
    cur.close()
    return filas


def ejecutar(conn, sql, params=()):
    """INSERT/UPDATE/DELETE sin commit. Devuelve filas afectadas."""
    cur = conn.cursor()
    cur.execute(sql, params)
    n = cur.rowcount
    cur.close()
    return n
