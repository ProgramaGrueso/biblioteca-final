"""Pruebas de scripts/exportar_excel.py (la parte pura, sin base de datos)."""
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from scripts.exportar_excel import a_hoja  # noqa: E402


class TestExportarExcel(unittest.TestCase):
    def test_quita_caracteres_de_control_que_excel_rechaza(self):
        df = a_hoja([{"titulo": "K4\x08onemann"}], ["titulo"])
        self.assertEqual(df.loc[0, "titulo"], "K4onemann")

    def test_codigos_quedan_como_texto_y_los_numeros_como_numeros(self):
        df = a_hoja([{"dni": "01234567", "paginas": 300}], ["dni", "paginas"])
        self.assertEqual(df.loc[0, "dni"], "01234567")
        self.assertEqual(int(df.loc[0, "paginas"]), 300)

    def test_sin_filas_conserva_las_columnas(self):
        self.assertEqual(list(a_hoja([], ["id", "titulo"]).columns), ["id", "titulo"])


if __name__ == "__main__":
    unittest.main()
