"""Pruebas de la capa de servicios contra una base temporal.

Uso:
    PYTHONPATH=. .venv/bin/python -m unittest tests.test_servicios -v

Crea la base `biblioteca_final_test_a` desde cero, ejecuta las pruebas y la
borra al final (nunca toca la base principal).
"""
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app import servicios  # noqa: E402
from app.db import conectar, consultar  # noqa: E402

BASE_PRUEBA = "biblioteca_final_test_a"


def crear_base_temporal():
    entorno = dict(os.environ, PYTHONPATH=str(RAIZ))
    proceso = subprocess.run(
        [sys.executable, "scripts/construir_bd.py", "--db", BASE_PRUEBA],
        cwd=str(RAIZ), env=entorno, capture_output=True, text=True,
    )
    if proceso.returncode != 0:
        raise RuntimeError(proceso.stdout + proceso.stderr)


def borrar_base_temporal():
    with conectar("master", autocommit=True) as conn:
        cur = conn.cursor()
        cur.execute(
            f"IF DB_ID(N'{BASE_PRUEBA}') IS NOT NULL BEGIN "
            f"ALTER DATABASE [{BASE_PRUEBA}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE [{BASE_PRUEBA}]; END"
        )
        cur.close()


class TestServicios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        crear_base_temporal()
        cls.conn = conectar(BASE_PRUEBA)
        cls.admin_id = consultar(
            cls.conn, "SELECT id FROM usuarios WHERE usuario = 'admin'"
        )[0]["id"]
        filas = consultar(cls.conn, "SELECT id, sede_id FROM ejemplares ORDER BY id")
        cls.ejemplares = {1: [], 2: [], 3: []}
        for fila in filas:
            cls.ejemplares[fila["sede_id"]].append(fila["id"])
        for lista in cls.ejemplares.values():
            lista.reverse()  # pop() saca ids bajos, más fácil de leer
        cls.secuencia = 0

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        borrar_base_temporal()

    def setUp(self):
        self.conn = conectar(BASE_PRUEBA)

    def tearDown(self):
        self.conn.close()

    # --- utilidades -------------------------------------------------------
    def nuevo_socio(self, sede_id):
        TestServicios.secuencia += 1
        n = TestServicios.secuencia
        cur = self.conn.cursor(as_dict=True)
        cur.execute(
            "INSERT INTO socios (codigo, nombre, dni, correo, carrera, tipo, sede_id) "
            "OUTPUT INSERTED.id VALUES (%s, %s, %s, %s, %s, 'estudiante', %s)",
            (f"T-{n:04d}", f"Alumno de Prueba {n}", str(70000000 + n),
             f"prueba{n}@demo.pe", "Ingeniería de Sistemas", sede_id),
        )
        socio_id = cur.fetchone()["id"]
        cur.close()
        self.conn.commit()
        return socio_id

    def nuevo_ejemplar(self, sede_id):
        return TestServicios.ejemplares[sede_id].pop()

    # --- login ------------------------------------------------------------
    def test_login_ok(self):
        datos = servicios.verificar_login(self.conn, "admin", "demo1234")
        self.assertIsNotNone(datos)
        self.assertEqual(datos["usuario"], "admin")
        self.assertEqual(datos["rol"], "Administrador")
        self.assertIn("usuario.admin", datos["permisos"])
        self.assertEqual(len(datos["sedes"]), 3)
        ultimo = consultar(
            self.conn,
            "SELECT TOP 1 accion FROM auditoria ORDER BY id DESC",
        )[0]
        self.assertEqual(ultimo["accion"], "login.ok")

    def test_login_fallido(self):
        self.assertIsNone(servicios.verificar_login(self.conn, "admin", "clave-mala"))
        self.assertIsNone(servicios.verificar_login(self.conn, "no-existe", "demo1234"))
        filas = consultar(
            self.conn,
            "SELECT TOP 1 accion, detalle FROM auditoria WHERE accion = 'login.fallido' "
            "ORDER BY id DESC",
        )
        self.assertTrue(filas)
        self.assertIn("no-existe", filas[0]["detalle"])

    # --- préstamos --------------------------------------------------------
    def test_prestamo_ok(self):
        socio_id = self.nuevo_socio(1)
        ejemplar_id = self.nuevo_ejemplar(1)
        prestamo_id = servicios.registrar_prestamo(
            self.conn, ejemplar_id, socio_id, self.admin_id, 1
        )
        self.assertIsInstance(prestamo_id, int)

        ejemplar = consultar(
            self.conn, "SELECT estado FROM ejemplares WHERE id = %s", (ejemplar_id,)
        )[0]
        self.assertEqual(ejemplar["estado"], "prestado")

        activos = servicios.prestamos_activos(self.conn, sede_id=1)
        self.assertIn(prestamo_id, [p["id"] for p in activos])

        auditoria = consultar(
            self.conn,
            "SELECT COUNT(*) AS n FROM auditoria WHERE accion = 'prestamo.registrar' "
            "AND entidad_id = %s",
            (prestamo_id,),
        )[0]["n"]
        self.assertEqual(auditoria, 1)

    def test_tope_tres_prestamos(self):
        socio_id = self.nuevo_socio(2)
        for _ in range(3):
            servicios.registrar_prestamo(
                self.conn, self.nuevo_ejemplar(2), socio_id, self.admin_id, 2
            )
        with self.assertRaises(servicios.ReglaNegocio) as contexto:
            servicios.registrar_prestamo(
                self.conn, self.nuevo_ejemplar(2), socio_id, self.admin_id, 2
            )
        self.assertIn("3 préstamos", str(contexto.exception))

    def test_ejemplar_ya_prestado(self):
        ejemplar_id = self.nuevo_ejemplar(3)
        socio_1 = self.nuevo_socio(3)
        socio_2 = self.nuevo_socio(3)
        servicios.registrar_prestamo(self.conn, ejemplar_id, socio_1, self.admin_id, 3)
        with self.assertRaises(servicios.ReglaNegocio) as contexto:
            servicios.registrar_prestamo(self.conn, ejemplar_id, socio_2, self.admin_id, 3)
        self.assertIn("no está disponible", str(contexto.exception))

    def test_ejemplar_de_otra_sede(self):
        ejemplar_id = self.nuevo_ejemplar(1)
        socio_id = self.nuevo_socio(1)
        with self.assertRaises(servicios.ReglaNegocio) as contexto:
            servicios.registrar_prestamo(self.conn, ejemplar_id, socio_id, self.admin_id, 2)
        self.assertIn("sede", str(contexto.exception).lower())

    def test_devolucion_doble(self):
        socio_id = self.nuevo_socio(1)
        ejemplar_id = self.nuevo_ejemplar(1)
        prestamo_id = servicios.registrar_prestamo(
            self.conn, ejemplar_id, socio_id, self.admin_id, 1
        )
        servicios.registrar_devolucion(self.conn, prestamo_id, self.admin_id)

        estado = consultar(
            self.conn, "SELECT estado FROM ejemplares WHERE id = %s", (ejemplar_id,)
        )[0]["estado"]
        self.assertEqual(estado, "disponible")
        activos = servicios.prestamos_activos(self.conn, sede_id=1)
        self.assertNotIn(prestamo_id, [p["id"] for p in activos])
        self.assertEqual(
            consultar(
                self.conn,
                "SELECT COUNT(*) AS n FROM prestamos "
                "WHERE ejemplar_id = %s AND fecha_devolucion IS NULL",
                (ejemplar_id,),
            )[0]["n"],
            0,
        )

        with self.assertRaises(servicios.ReglaNegocio) as contexto:
            servicios.registrar_devolucion(self.conn, prestamo_id, self.admin_id)
        self.assertIn("ya fue devuelto", str(contexto.exception))

    def test_concurrencia_mismo_ejemplar(self):
        """Dos hilos prestan el mismo ejemplar a la vez: solo uno debe ganar."""
        ejemplar_id = self.nuevo_ejemplar(1)
        socio_1 = self.nuevo_socio(1)
        socio_2 = self.nuevo_socio(1)
        barrera = threading.Barrier(2)
        resultados = []
        bloqueo = threading.Lock()

        def prestar(socio_id):
            conn = conectar(BASE_PRUEBA)
            try:
                barrera.wait(timeout=10)
                prestamo_id = servicios.registrar_prestamo(
                    conn, ejemplar_id, socio_id, self.admin_id, 1
                )
                with bloqueo:
                    resultados.append(("ok", prestamo_id))
            except servicios.ReglaNegocio as error:
                with bloqueo:
                    resultados.append(("regla", str(error)))
            except Exception as error:  # noqa: BLE001
                with bloqueo:
                    resultados.append(("error", repr(error)))
            finally:
                conn.close()

        hilos = [threading.Thread(target=prestar, args=(s,)) for s in (socio_1, socio_2)]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(timeout=30)

        exitos = [r for r in resultados if r[0] == "ok"]
        fallos = [r for r in resultados if r[0] == "regla"]
        self.assertEqual(len(exitos), 1, resultados)
        self.assertEqual(len(fallos), 1, resultados)
        self.assertIn("no está disponible", fallos[0][1])

        activos = consultar(
            self.conn,
            "SELECT COUNT(*) AS n FROM prestamos "
            "WHERE ejemplar_id = %s AND fecha_devolucion IS NULL",
            (ejemplar_id,),
        )[0]["n"]
        self.assertEqual(activos, 1)

    # --- catálogo y resumen ----------------------------------------------
    def test_buscar_libros_y_resumen(self):
        libros = servicios.buscar_libros(self.conn, "enfermer", limite=20)
        self.assertTrue(libros)
        self.assertTrue(all("disponibles" in libro for libro in libros))

        resumen = servicios.resumen_sede(self.conn, sede_id=1)
        self.assertGreater(resumen["libros"], 0)
        self.assertGreater(resumen["ejemplares"], 0)
        self.assertEqual(
            resumen["ejemplares"],
            resumen["disponibles"] + resumen["prestados"],
        )
        self.assertLessEqual(resumen["vencidos"], resumen["prestamos_activos"])

    # --- administración ---------------------------------------------------
    def test_crear_usuario_cambiar_rol_y_permisos(self):
        rol_biblio = consultar(
            self.conn, "SELECT id FROM roles WHERE nombre = 'Bibliotecario'"
        )[0]["id"]
        rol_consulta = consultar(
            self.conn, "SELECT id FROM roles WHERE nombre = 'Consulta'"
        )[0]["id"]

        usuario_id = servicios.crear_usuario(
            self.conn, "tester_a", "Usuario de Prueba", "clave123",
            rol_biblio, [1, 2], self.admin_id,
        )
        datos = servicios.verificar_login(self.conn, "tester_a", "clave123")
        self.assertEqual(datos["rol"], "Bibliotecario")
        self.assertEqual(len(datos["permisos"]), 11)  # Bibliotecario: mostrador sin auditoría, multas ni morosos (ver migrar_acceso)
        self.assertEqual(len(datos["sedes"]), 2)

        with self.assertRaises(servicios.ReglaNegocio):
            servicios.crear_usuario(
                self.conn, "tester_a", "Duplicado", "clave123",
                rol_biblio, [1], self.admin_id,
            )

        servicios.cambiar_rol(self.conn, usuario_id, rol_consulta, self.admin_id)
        datos = servicios.verificar_login(self.conn, "tester_a", "clave123")
        self.assertEqual(datos["rol"], "Consulta")

        original = [f["codigo"] for f in servicios.permisos_de_rol(self.conn, rol_consulta)]
        servicios.set_permisos_rol(
            self.conn, rol_consulta, ["catalogo.ver", "ia.usar"], self.admin_id
        )
        nuevos = [f["codigo"] for f in servicios.permisos_de_rol(self.conn, rol_consulta)]
        self.assertEqual(nuevos, ["catalogo.ver", "ia.usar"])
        servicios.set_permisos_rol(self.conn, rol_consulta, original, self.admin_id)

    def test_socios_usuarios_y_auditoria(self):
        socio_id = servicios.crear_socio(
            self.conn, "T-9001", "Socio de Prueba", "79999991",
            "socio9001@demo.pe", "Derecho", "docente", 2, self.admin_id,
        )
        with self.assertRaises(servicios.ReglaNegocio):
            servicios.crear_socio(
                self.conn, "T-9001", "Otro Socio", "79999992",
                "otro@demo.pe", "Derecho", "estudiante", 2, self.admin_id,
            )
        servicios.actualizar_socio(
            self.conn, socio_id, "Socio Actualizado", "nuevo@demo.pe",
            "Medicina Humana", "estudiante", 3, True, self.admin_id,
        )
        socio = servicios.socio(self.conn, socio_id)
        self.assertEqual(socio["carrera"], "Medicina Humana")
        self.assertEqual(socio["sede_id"], 3)

        movimientos = servicios.listar_auditoria(self.conn, accion="socio.crear")
        self.assertTrue(any(m["entidad_id"] == socio_id for m in movimientos))

        rol_biblio = consultar(
            self.conn, "SELECT id FROM roles WHERE nombre = 'Bibliotecario'"
        )[0]["id"]
        usuario_id = servicios.crear_usuario(
            self.conn, "tester_b", "Otro Usuario", "clave123",
            rol_biblio, [1], self.admin_id,
        )
        servicios.actualizar_usuario(
            self.conn, usuario_id, "Otro Usuario Editado", rol_biblio,
            [2, 3], True, self.admin_id,
        )
        datos = servicios.verificar_login(self.conn, "tester_b", "clave123")
        self.assertEqual(len(datos["sedes"]), 2)

        servicios.cambiar_estado_usuario(self.conn, usuario_id, False, self.admin_id)
        self.assertIsNone(servicios.verificar_login(self.conn, "tester_b", "clave123"))


if __name__ == "__main__":
    unittest.main()
