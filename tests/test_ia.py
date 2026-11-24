"""Pruebas del módulo de IA (agente B).

Las pruebas unitarias usan una base SQLite temporal: no dependen de SQL Server
ni de descargar modelos. La prueba de integración se salta sola si la base
real aún no tiene datos.
"""

import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from ia.asistente import Asistente
from ia.recomendador import Recomendador


def _crear_base(ruta):
    con = sqlite3.connect(ruta)
    con.executescript("""
        CREATE TABLE libros (
            id INTEGER PRIMARY KEY, titulo TEXT, subtitulo TEXT, autores TEXT,
            materias TEXT, area TEXT);
        CREATE TABLE ejemplares (
            id INTEGER PRIMARY KEY, libro_id INTEGER, sede_id INTEGER, estado TEXT);
        CREATE TABLE socios (
            id INTEGER PRIMARY KEY, carrera TEXT, sede_id INTEGER);
        CREATE TABLE prestamos (
            id INTEGER PRIMARY KEY, ejemplar_id INTEGER, socio_id INTEGER,
            fecha_prestamo TEXT);
    """)
    libros = [
        (1, "Anatomía dental aplicada", None, "Ana Pérez",
         "Odontología; Dientes; Anatomía", "Odontología"),
        (2, "Endodoncia paso a paso", None, "Luis Gómez",
         "Odontología; Endodoncia", "Odontología"),
        (3, "Ortodoncia contemporánea", None, "Marta Ruiz",
         "Odontología; Ortodoncia", "Odontología"),
        (4, "Periodoncia clínica", None, "José Díaz",
         "Odontología; Encías", "Odontología"),
        (5, "Derecho penal general", None, "Carlos Lara",
         "Derecho; Derecho penal", "Derecho"),
        (6, "Teoría del delito", None, "Rosa Vega",
         "Derecho; Delito; Derecho penal", "Derecho"),
        (7, "Contratos modernos", None, "Elena Paz",
         "Derecho; Contratos", "Derecho"),
        (8, "Cálculo diferencial", None, "Pedro Sol",
         "Matemáticas; Cálculo", "Ciencias"),
    ]
    con.executemany("INSERT INTO libros VALUES (?,?,?,?,?,?)", libros)
    # Libro 8 solo está en la sede 2; los demás en ambas sedes.
    ejemplares = []
    siguiente = 1
    for libro_id in range(1, 8):
        for sede in (1, 2):
            ejemplares.append((siguiente, libro_id, sede, "disponible"))
            siguiente += 1
    ejemplares.append((siguiente, 8, 2, "disponible"))
    con.executemany("INSERT INTO ejemplares VALUES (?,?,?,?)", ejemplares)

    socios = [(1, "Odontología", 1), (2, "Odontología", 1),
              (3, "Derecho", 1), (4, "Derecho", 1)]
    con.executemany("INSERT INTO socios VALUES (?,?,?)", socios)

    # Socio 1 y 2 comparten el libro 1; el socio 3 solo lee derecho.
    prestamos = [
        (1, 1, 1, "2026-09-01"), (2, 3, 1, "2026-10-01"),
        (3, 1, 2, "2026-09-15"), (4, 5, 2, "2026-10-10"),
        (5, 5, 3, "2026-09-20"), (6, 6, 3, "2026-10-20"),
    ]
    con.executemany("INSERT INTO prestamos VALUES (?,?,?,?)", prestamos)
    con.commit()
    con.close()


class PruebasRecomendador(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ruta_db = os.path.join(cls.tmp.name, "prueba.db")
        _crear_base(cls.ruta_db)
        cls.cache = os.path.join(cls.tmp.name, "cache")
        cls.rec = Recomendador(db_path=cls.ruta_db, backend="tfidf", cache_dir=cls.cache)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _claves(self, filas):
        self.assertTrue(filas)
        for fila in filas:
            self.assertEqual(set(fila), {"libro_id", "titulo", "autores", "score", "motivo"})
            self.assertGreaterEqual(fila["score"], 0.0)
            self.assertLessEqual(fila["score"], 1.0)
            self.assertTrue(fila["motivo"])

    def test_backend_tfidf(self):
        self.assertEqual(self.rec.backend, "tfidf")

    def test_buscar_odontologia(self):
        filas = self.rec.buscar("odontologia", k=4)
        self._claves(filas)
        self.assertTrue(any("dental" in f["titulo"].lower() for f in filas))
        self.assertTrue(all(f["libro_id"] in (1, 2, 3, 4) for f in filas))

    def test_buscar_filtra_por_sede(self):
        # El libro 8 solo existe en la sede 2.
        filas = self.rec.buscar("calculo diferencial", k=8, sede_id=1)
        self.assertNotIn(8, [f["libro_id"] for f in filas])
        filas = self.rec.buscar("calculo diferencial", k=8, sede_id=2)
        self.assertIn(8, [f["libro_id"] for f in filas])

    def test_similares_no_se_incluye(self):
        filas = self.rec.similares(1, k=3)
        self._claves(filas)
        self.assertNotIn(1, [f["libro_id"] for f in filas])
        self.assertTrue(filas[0]["motivo"].startswith("Similar a"))

    def test_tambien_prestaron(self):
        filas = self.rec.tambien_prestaron(1, k=4)
        self._claves(filas)
        # El libro 2 lo pidió el mismo socio que el libro 1.
        self.assertIn(2, [f["libro_id"] for f in filas])
        self.assertIn("también", filas[0]["motivo"])

    def test_para_socio_excluye_leidos(self):
        filas = self.rec.para_socio(1, k=4)
        self._claves(filas)
        self.assertNotIn(1, [f["libro_id"] for f in filas])
        self.assertNotIn(2, [f["libro_id"] for f in filas])
        self.assertTrue(all(f["motivo"] for f in filas))

    def test_arranque_en_frio_usa_carrera(self):
        filas = self.rec.para_socio(4, k=3)
        self._claves(filas)
        self.assertTrue(any("Derecho" in f["motivo"] for f in filas))

    def test_cache_se_recarga(self):
        otro = Recomendador(db_path=self.ruta_db, backend="tfidf", cache_dir=self.cache)
        self.assertEqual(otro.backend, "tfidf")
        self.assertEqual(len(otro.buscar("endodoncia", k=1)), 1)
        self.assertTrue(os.path.exists(os.path.join(self.cache, "indice_meta.json")))
        with open(os.path.join(self.cache, "indice_meta.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        self.assertEqual(len(meta["libros"]), 8)

    def test_libro_inexistente(self):
        self.assertEqual(self.rec.similares(999, k=3), [])
        self.assertEqual(self.rec.tambien_prestaron(999, k=3), [])

    def test_asistente_cae_a_plantilla(self):
        asistente = Asistente(self.rec)
        with mock.patch.object(Asistente, "_responder_opencode",
                               side_effect=RuntimeError("sin modelo")), \
             mock.patch.object(Asistente, "_responder_claude",
                               side_effect=RuntimeError("sin modelo")):
            respuesta = asistente.responder("odontologia", socio_id=1)
        self.assertEqual(set(respuesta), {"texto", "libros", "modelo"})
        self.assertEqual(respuesta["modelo"], "plantilla")
        self.assertTrue(respuesta["libros"])
        self.assertIn("Estos libros", respuesta["texto"])

    def test_rotacion_y_regreso_al_original(self):
        from ia import asistente as mod
        mod._APARTADOS.clear()
        asi = Asistente(self.rec)
        llamadas = []

        def opencode(_self, modelo, prompt, restante):
            llamadas.append(modelo)
            if modelo == mod.MODELOS_OPENCODE[0] and not self.original_ok:
                raise RuntimeError("caido")
            return "respuesta " + modelo

        self.original_ok = False
        with mock.patch.object(Asistente, "_responder_opencode", opencode), \
             mock.patch.object(Asistente, "_responder_claude", return_value="claude"):
            r1 = asi.responder("odontologia")      # falla el original, responde Claude
            llamadas.clear()
            r2 = asi.responder("odontologia")      # original apartado: ni se intenta
            self.assertEqual((r1["modelo"], r2["modelo"]), (mod.MODELO_CLAUDE,) * 2)
            self.assertEqual(llamadas, [])
            self.original_ok = True
            mod._APARTADOS[mod.MODELOS_OPENCODE[0]] -= mod.ENFRIAMIENTO + 1  # pasan 3 min
            r3 = asi.responder("odontologia")
        self.assertEqual(r3["modelo"], mod.MODELOS_OPENCODE[0])
        mod._APARTADOS.clear()


class PruebasBaseReal(unittest.TestCase):
    """Integración opcional con la base sembrada por el agente A."""

    @classmethod
    def setUpClass(cls):
        if not os.path.exists("data/agentes/A_base.ok"):
            raise unittest.SkipTest("La base real aún no está lista (A_base.ok).")
        try:
            from app import db

            con = db.conectar()
            filas = db.consultar(con, "SELECT COUNT(*) AS n FROM libros")
            con.close()
        except Exception as exc:  # sin SQL Server
            raise unittest.SkipTest("SQL Server no disponible: %s" % exc)
        if not filas or filas[0]["n"] == 0:
            raise unittest.SkipTest("La base real está vacía.")
        cls.rec = Recomendador(backend="tfidf", cache_dir="/tmp/ia_cache_test_b")

    @classmethod
    def tearDownClass(cls):
        cls.rec = None

    def test_contrato_sobre_base_real(self):
        self.assertEqual(self.rec.backend, "tfidf")
        filas = self.rec.buscar("derecho penal", k=5)
        self.assertTrue(filas)
        self.assertEqual(set(filas[0]), {"libro_id", "titulo", "autores", "score", "motivo"})
        self.assertLessEqual(filas[0]["score"], 1.0)


if __name__ == "__main__":
    unittest.main()
