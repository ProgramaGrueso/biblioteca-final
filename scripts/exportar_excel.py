#!/usr/bin/env python3
"""Exporta la base a un libro de Excel (una hoja por tabla) usando pandas.

Uso:  PYTHONPATH=. .venv/bin/python scripts/exportar_excel.py [--salida base.xlsx]

Omite a propósito `auditoria` (guarda IP y navegador de quien entró) y la columna
`clave_hash` (contraseñas cifradas), para poder compartir el archivo.
"""
import argparse
import re
import sys
from pathlib import Path

import pandas as pd

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app.db import conectar, consultar  # noqa: E402

TABLAS_OMITIDAS = {"auditoria"}
COLUMNAS_OMITIDAS = {"clave_hash"}
# Códigos que parecen números pero deben conservar ceros y formato.
COLUMNAS_TEXTO = ("isbn", "dni", "codigo", "telefono")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # Excel no admite estos caracteres


def a_hoja(filas, columnas):
    """Lista de diccionarios -> DataFrame listo para Excel: sin caracteres de control y con números."""
    df = pd.DataFrame(filas, columns=columnas)
    for col in df.columns:
        if not pd.api.types.is_numeric_dtype(df[col]):   # pandas 3: las cadenas ya no son dtype object
            df[col] = df[col].map(lambda v: _CONTROL.sub("", v) if isinstance(v, str) else v)
        if col.lower().startswith(COLUMNAS_TEXTO):
            df[col] = df[col].map(lambda v: None if v is None else str(v))
    return df


def exportar(conn, destino):
    tablas = [t["name"] for t in consultar(conn, "SELECT name FROM sys.tables ORDER BY name")]
    resumen = {}
    with pd.ExcelWriter(destino, engine="openpyxl") as libro:
        for tabla in tablas:
            if tabla in TABLAS_OMITIDAS:
                continue
            columnas = [c["name"] for c in consultar(
                conn, "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(%s) ORDER BY column_id", (tabla,))
                if c["name"] not in COLUMNAS_OMITIDAS]
            filas = consultar(conn, f"SELECT {', '.join(columnas)} FROM {tabla}")
            df = a_hoja(filas, columnas)
            df.to_excel(libro, sheet_name=tabla[:31], index=False)
            hoja = libro.sheets[tabla[:31]]
            hoja.freeze_panes = "A2"
            hoja.auto_filter.ref = hoja.dimensions
            resumen[tabla] = len(df)
    return resumen


def main():
    parser = argparse.ArgumentParser(description="Exporta la base de la biblioteca a Excel.")
    parser.add_argument("--salida", default="base_de_datos_biblioteca.xlsx")
    args = parser.parse_args()
    conn = conectar()
    try:
        resumen = exportar(conn, args.salida)
    finally:
        conn.close()
    print(f"Escrito {args.salida}: {len(resumen)} hojas, {sum(resumen.values())} filas")
    for tabla, n in resumen.items():
        print(f"  {tabla}: {n}")


if __name__ == "__main__":
    main()
