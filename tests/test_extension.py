"""Pruebas de la extensión: autocompletado, multas, renovaciones, reservas y recursos.

Uso:  PYTHONPATH=. .venv/bin/python -m unittest tests.test_extension -v
Crea la base temporal `biblioteca_final_test_x`, la borra al terminar y no toca la principal.
"""
import os
import subprocess
import sys
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app import servicios_ext as ext  # noqa: E402
from app.db import conectar, consultar, ejecutar  # noqa: E402
from app.servicios import ReglaNegocio  # noqa: E402

BASE = "biblioteca_final_test_x"


def _borrar_base():
    with conectar("master", autocommit=True) as conn:
        cur = conn.cursor()
        cur.execute(f"IF DB_ID(N'{BASE}') IS NOT NULL BEGIN "
                    f"ALTER DATABASE [{BASE}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
                    f"DROP DATABASE [{BASE}]; END")
        cur.close()


class TestExtension(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _borrar_base()
        r = subprocess.run([sys.executable, "scripts/construir_bd.py", "--db", BASE], cwd=str(RAIZ),
                           env=dict(os.environ, PYTHONPATH=str(RAIZ)), capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stdout + r.stderr)
        cls.conn = conectar(BASE)
        cls.admin = consultar(cls.conn, "SELECT id FROM usuarios WHERE usuario = 'admin'")[0]["id"]
        cls.sede = consultar(cls.conn, "SELECT id FROM sedes ORDER BY id")[0]["id"]
        socios = consultar(cls.conn, "SELECT id FROM socios WHERE sede_id = %s AND activo = 1 ORDER BY id",
                           (cls.sede,))
        cls.socios = [s["id"] for s in socios]
        cls.siguiente_libro = 0

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        _borrar_base()

    def setUp(self):
        self.conn = self.__class__.conn
        self.conn.rollback()

    # -- utilidades --------------------------------------------------------------
    def libro_con_un_ejemplar(self):
        """Un libro nuevo con exactamente un ejemplar disponible en la sede de prueba."""
        TestExtension.siguiente_libro += 1
        n = TestExtension.siguiente_libro
        ejecutar(self.conn, "INSERT INTO libros (ol_key, titulo, area) VALUES (%s, %s, 'Prueba')",
                 (f"TEST{n}", f"Libro de prueba {n}"))
        libro_id = consultar(self.conn, "SELECT MAX(id) AS id FROM libros")[0]["id"]
        ejecutar(self.conn, "INSERT INTO ejemplares (libro_id, sede_id, codigo) VALUES (%s, %s, %s)",
                 (libro_id, self.sede, f"T-{libro_id}-1"))
        self.conn.commit()
        ej = consultar(self.conn, "SELECT id FROM ejemplares WHERE libro_id = %s", (libro_id,))[0]["id"]
        return libro_id, ej

    def prestar(self, ejemplar, socio):
        return ext.prestar(self.conn, ejemplar, socio, self.admin, self.sede)

    def estado(self, ejemplar):
        return consultar(self.conn, "SELECT estado FROM ejemplares WHERE id = %s", (ejemplar,))[0]["estado"]

    def vencer_prestamo(self, prestamo_id, dias):
        ejecutar(self.conn, "UPDATE prestamos SET fecha_vencimiento = %s WHERE id = %s",
                 (date.today() - timedelta(days=dias), prestamo_id))
        self.conn.commit()

    # -- autocompletado -------------------------------------------------------------
    def test_sugerencias_por_inicial(self):
        filas = ext.sugerir_socios(self.conn, "j", self.sede)
        self.assertTrue(filas)
        for f in filas:
            palabras = f["nombre"].lower().split()
            self.assertTrue(any(p.startswith("j") for p in palabras), f["nombre"])
        # los que empiezan por J van antes que los que solo tienen un apellido con J
        primeros = [f["nombre"].lower().startswith("j") for f in filas]
        self.assertEqual(primeros, sorted(primeros, reverse=True))

    def test_sugerencias_sin_tildes_y_acotadas(self):
        con_tilde = ext.sugerir_socios(self.conn, "jose", self.sede)
        self.assertTrue(any("José" in f["nombre"] for f in con_tilde))
        self.assertLessEqual(len(ext.sugerir_socios(self.conn, "a", self.sede)), 8)
        self.assertEqual(ext.sugerir_socios(self.conn, "", self.sede), [])
        self.assertEqual(ext.sugerir_socios(self.conn, "%", self.sede), [])  # el comodín no se interpreta

    # -- multas ------------------------------------------------------------------------
    def test_multa_por_atraso_y_bloqueo(self):
        _, ej = self.libro_con_un_ejemplar()
        otro_libro, otro_ej = self.libro_con_un_ejemplar()
        socio = self.socios[10]
        pid = self.prestar(ej, socio)
        self.vencer_prestamo(pid, 3)
        r = ext.devolver(self.conn, pid, self.admin)
        self.assertEqual(r["multa"], Decimal("3.00"))
        with self.assertRaisesRegex(ReglaNegocio, "multa"):
            self.prestar(otro_ej, socio)
        multa = ext.listar_multas(self.conn, self.sede)[0]
        ext.cobrar_multa(self.conn, multa["id"], self.admin, self.sede)
        self.assertEqual(ext.multas_pendientes_socio(self.conn, socio)[0], 0)
        self.prestar(otro_ej, socio)  # ya puede pedir libros
        with self.assertRaisesRegex(ReglaNegocio, "ya fue pagada"):
            ext.cobrar_multa(self.conn, multa["id"], self.admin, self.sede)

    def test_devolucion_a_tiempo_no_multa(self):
        _, ej = self.libro_con_un_ejemplar()
        pid = self.prestar(ej, self.socios[11])
        self.assertIsNone(ext.devolver(self.conn, pid, self.admin)["multa"])

    # -- renovaciones -------------------------------------------------------------------
    def test_renovacion_una_sola_vez(self):
        _, ej = self.libro_con_un_ejemplar()
        pid = self.prestar(ej, self.socios[12])
        antes = consultar(self.conn, "SELECT fecha_vencimiento FROM prestamos WHERE id = %s", (pid,))[0]
        nueva = ext.renovar(self.conn, pid, self.admin)
        self.assertEqual(nueva, antes["fecha_vencimiento"] + timedelta(days=7))
        with self.assertRaisesRegex(ReglaNegocio, "renovado una vez"):
            ext.renovar(self.conn, pid, self.admin)

    def test_no_renueva_vencido_ni_con_cola(self):
        libro, ej = self.libro_con_un_ejemplar()
        pid = self.prestar(ej, self.socios[13])
        ext.reservar_libro(self.conn, libro, self.socios[14], self.sede, self.admin)
        with self.assertRaisesRegex(ReglaNegocio, "reservado"):
            ext.renovar(self.conn, pid, self.admin)
        self.vencer_prestamo(pid, 2)
        with self.assertRaisesRegex(ReglaNegocio, "vencido"):
            ext.renovar(self.conn, pid, self.admin)

    # -- reservas de libros ----------------------------------------------------------------
    def test_reserva_flujo_completo(self):
        libro, ej = self.libro_con_un_ejemplar()
        a, b = self.socios[15], self.socios[16]
        with self.assertRaisesRegex(ReglaNegocio, "disponibles"):
            ext.reservar_libro(self.conn, libro, a, self.sede, self.admin)  # hay ejemplar libre
        pid = self.prestar(ej, a)
        self.assertEqual(ext.reservar_libro(self.conn, libro, b, self.sede, self.admin), 1)
        with self.assertRaisesRegex(ReglaNegocio, "ya tiene"):
            ext.reservar_libro(self.conn, libro, b, self.sede, self.admin)
        r = ext.devolver(self.conn, pid, self.admin)
        self.assertTrue(r["reserva_para"])
        self.assertEqual(self.estado(ej), "reservado")
        with self.assertRaisesRegex(ReglaNegocio, "apartado"):
            self.prestar(ej, self.socios[17])               # otro socio no puede llevárselo
        self.prestar(ej, b)                                  # el de la reserva, sí
        self.assertEqual(self.estado(ej), "prestado")
        estado = consultar(self.conn, "SELECT estado FROM reservas WHERE libro_id = %s", (libro,))[0]["estado"]
        self.assertEqual(estado, "atendida")

    def test_reserva_vence_y_pasa_al_siguiente(self):
        libro, ej = self.libro_con_un_ejemplar()
        a, b, c = self.socios[18], self.socios[19], self.socios[20]
        pid = self.prestar(ej, a)
        ext.reservar_libro(self.conn, libro, b, self.sede, self.admin)
        ext.reservar_libro(self.conn, libro, c, self.sede, self.admin)
        ext.devolver(self.conn, pid, self.admin)             # queda lista para b
        ejecutar(self.conn, "UPDATE reservas SET vence_el = %s WHERE estado = 'lista' AND libro_id = %s",
                 (date.today() - timedelta(days=1), libro))
        self.conn.commit()
        self.assertEqual(ext.vencer_reservas(self.conn), 1)
        estados = [f["estado"] for f in consultar(
            self.conn, "SELECT estado FROM reservas WHERE libro_id = %s ORDER BY id", (libro,))]
        self.assertEqual(estados, ["vencida", "lista"])      # b venció, c recibe el ejemplar
        self.assertEqual(self.estado(ej), "reservado")

    def test_cancelar_reserva_lista_libera_ejemplar(self):
        libro, ej = self.libro_con_un_ejemplar()
        pid = self.prestar(ej, self.socios[21])
        ext.reservar_libro(self.conn, libro, self.socios[22], self.sede, self.admin)
        ext.devolver(self.conn, pid, self.admin)
        reserva = consultar(self.conn, "SELECT id FROM reservas WHERE libro_id = %s", (libro,))[0]["id"]
        ext.cancelar_reserva(self.conn, reserva, self.admin)
        self.assertEqual(self.estado(ej), "disponible")

    def test_maximo_de_reservas_por_socio(self):
        socio = self.socios[23]
        for _ in range(ext.MAX_RESERVAS_LIBRO):
            libro, ej = self.libro_con_un_ejemplar()
            self.prestar(ej, self.socios[24])
            ext.reservar_libro(self.conn, libro, socio, self.sede, self.admin)
        libro, ej = self.libro_con_un_ejemplar()
        self.prestar(ej, self.socios[25])
        with self.assertRaisesRegex(ReglaNegocio, "máximo"):
            ext.reservar_libro(self.conn, libro, socio, self.sede, self.admin)

    # -- salas, tablets y computadoras ----------------------------------------------------------
    def recurso(self, tipo):
        return ext.listar_recursos(self.conn, self.sede, tipo)[0]["id"]

    def manana(self, hora, minuto=0):
        d = date.today() + timedelta(days=1)
        return datetime(d.year, d.month, d.day, hora, minuto)

    def test_sala_limites_y_solape(self):
        sala = self.recurso("sala")
        ext.reservar_recurso(self.conn, sala, self.socios[30], self.manana(10), 120, self.admin)
        with self.assertRaisesRegex(ReglaNegocio, "ya está reservada"):
            ext.reservar_recurso(self.conn, sala, self.socios[31], self.manana(11), 60, self.admin)
        ext.reservar_recurso(self.conn, sala, self.socios[31], self.manana(12), 60, self.admin)  # contigua: ok
        with self.assertRaisesRegex(ReglaNegocio, "máximo 2 horas"):
            ext.reservar_recurso(self.conn, sala, self.socios[32], self.manana(15), 180, self.admin)

    def test_horario_de_atencion(self):
        pc = self.recurso("computadora")
        with self.assertRaisesRegex(ReglaNegocio, "horario"):
            ext.reservar_recurso(self.conn, pc, self.socios[33], self.manana(7), 60, self.admin)
        with self.assertRaisesRegex(ReglaNegocio, "horario"):
            ext.reservar_recurso(self.conn, pc, self.socios[33], self.manana(20, 30), 60, self.admin)
        with self.assertRaisesRegex(ReglaNegocio, "30, 60"):
            ext.reservar_recurso(self.conn, pc, self.socios[33], self.manana(10), 45, self.admin)

    def test_tope_diario_por_socio(self):
        pc1, pc2 = [r["id"] for r in ext.listar_recursos(self.conn, self.sede, "computadora")[:2]]
        ext.reservar_recurso(self.conn, pc1, self.socios[34], self.manana(9), 120, self.admin)
        with self.assertRaisesRegex(ReglaNegocio, "máximo 2 horas por día"):
            ext.reservar_recurso(self.conn, pc2, self.socios[34], self.manana(14), 30, self.admin)
        tablets = ext.listar_recursos(self.conn, self.sede, "tablet")
        ext.reservar_recurso(self.conn, tablets[0]["id"], self.socios[35], self.manana(9), 240, self.admin)
        with self.assertRaisesRegex(ReglaNegocio, "máximo 4 horas por día"):
            ext.reservar_recurso(self.conn, tablets[1]["id"], self.socios[35], self.manana(15), 30, self.admin)

    def test_cancelar_reserva_de_recurso_libera_el_horario(self):
        sala = self.recurso("sala")
        ext.reservar_recurso(self.conn, sala, self.socios[36], self.manana(16), 60, self.admin)
        reserva = ext.reservas_del_dia(self.conn, self.sede, self.manana(0).date())
        rid = [r for r in reserva if r["recurso_id"] == sala and r["inicio"].hour == 16][0]["id"]
        ext.cancelar_reserva_recurso(self.conn, rid, self.admin)
        ext.reservar_recurso(self.conn, sala, self.socios[37], self.manana(16), 60, self.admin)

    def test_listas_de_lectura(self):
        area = consultar(self.conn, "SELECT TOP 1 area FROM libros WHERE area IS NOT NULL")[0]["area"]
        libros = ext.lecturas_por_area(self.conn, area, limite=5)
        self.assertTrue(libros)
        veces = [l["veces"] for l in libros]
        self.assertEqual(veces, sorted(veces, reverse=True))


if __name__ == "__main__":
    unittest.main()
