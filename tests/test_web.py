"""Pruebas de la aplicación web con el cliente de Flask y una base temporal.

Crean la base ``biblioteca_final_test_C`` con el script del agente A, prueban
la interfaz contra datos reales y la eliminan al terminar.
"""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
BASE_TEST = "biblioteca_final_test_C"


def _ejecutar_sql_master(consulta):
    from app.db import conectar
    conexion = conectar("master", autocommit=True)
    try:
        cur = conexion.cursor()
        cur.execute(consulta)
        cur.close()
    finally:
        conexion.close()


class TestWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["MSSQL_DB"] = BASE_TEST
        _ejecutar_sql_master(
            f"IF DB_ID('{BASE_TEST}') IS NOT NULL BEGIN "
            f"ALTER DATABASE [{BASE_TEST}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE [{BASE_TEST}]; END")
        entorno = dict(os.environ, MSSQL_DB=BASE_TEST, PYTHONPATH=str(RAIZ))
        resultado = subprocess.run(
            [sys.executable, "scripts/construir_bd.py", "--db", BASE_TEST],
            cwd=RAIZ, env=entorno, capture_output=True, text=True, timeout=900,
        )
        if resultado.returncode != 0:
            raise RuntimeError("No se pudo construir la base de prueba:\n"
                               + resultado.stdout[-2000:] + "\n" + resultado.stderr[-2000:])

        from app.web import create_app
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        from app.db import conectar, consultar
        cls.conn = conectar()
        cls.sedes = {f["nombre"]: f["id"] for f in consultar(cls.conn, "SELECT id, nombre FROM sedes")}
        cls.lima_centro = cls.sedes["Sede Lima Centro"]
        cls.lima_norte = cls.sedes["Sede Lima Norte"]

    @classmethod
    def tearDownClass(cls):
        try:
            cls.conn.close()
        except Exception:
            pass
        _ejecutar_sql_master(
            f"IF DB_ID('{BASE_TEST}') IS NOT NULL BEGIN "
            f"ALTER DATABASE [{BASE_TEST}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE [{BASE_TEST}]; END")

    def setUp(self):
        self.client = self.app.test_client()

    # -- ayudas ---------------------------------------------------------
    def _token(self, ruta="/login"):
        html = self.client.get(ruta).get_data(as_text=True)
        encontrado = re.search(r'name="_csrf" value="([^"]+)"', html)
        self.assertIsNotNone(encontrado, f"No se encontró token CSRF en {ruta}")
        return encontrado.group(1)

    def _login(self, usuario, clave="demo1234", codigo="7337"):
        token = self._token("/login")
        return self.client.post("/login", data={
            "_csrf": token, "usuario": usuario, "clave": clave, "codigo_acceso": codigo,
        })

    def _sesion(self):
        with self.client.session_transaction() as sesion:
            return dict(sesion)

    # -- autenticación --------------------------------------------------
    def test_login_correcto(self):
        respuesta = self._login("admin")
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("/panel", respuesta.headers["Location"])
        panel = self.client.get("/panel")
        self.assertEqual(panel.status_code, 200)
        self.assertIn("Panel general", panel.get_data(as_text=True))

    def test_login_incorrecto(self):
        respuesta = self._login("admin", "clave-mala")
        self.assertEqual(respuesta.status_code, 200)
        html = respuesta.get_data(as_text=True)
        self.assertTrue("incorrectos" in html or "no se pudo validar" in html.lower())

    def test_acceso_denegado_por_permiso(self):
        self._login("consulta")
        self.assertEqual(self.client.get("/catalogo").status_code, 200)
        self.assertEqual(self.client.get("/admin/usuarios").status_code, 403)
        self.assertEqual(self.client.get("/admin/roles").status_code, 403)
        self.assertEqual(self.client.get("/admin/auditoria").status_code, 403)

    def test_sin_sesion_redirige_al_login(self):
        respuesta = self.client.get("/panel")
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("/login", respuesta.headers["Location"])

    # -- aislamiento por sede -------------------------------------------
    def test_aislamiento_por_sede(self):
        self._login("biblio_centro")
        self.client.get("/panel")
        sesion = self._sesion()
        self.assertEqual(sesion["sede_id"], self.lima_centro)
        self.assertEqual([s["id"] for s in sesion["usuario"]["sedes"]], [self.lima_centro])
        panel = self.client.get("/panel").get_data(as_text=True)
        self.assertIn("Sede Lima Centro", panel)
        self.assertNotIn("Sede Lima Norte", panel)

        # No puede cambiarse a una sede que no le pertenece, aunque fuerce el POST.
        token = self._token("/panel")
        salto = self.client.post("/sede", data={
            "_csrf": token, "sede_id": self.lima_norte, "volver": "/panel"})
        self.assertEqual(salto.status_code, 403)
        self.assertEqual(self._sesion()["sede_id"], self.lima_centro)

        # Un libro que solo tiene ejemplares en Lima Norte no aparece en su catálogo.
        from app.db import consultar
        solo_norte = consultar(
            self.conn,
            "SELECT TOP 1 l.id, l.titulo FROM libros l "
            "JOIN ejemplares e ON e.libro_id=l.id "
            "GROUP BY l.id, l.titulo "
            "HAVING SUM(CASE WHEN e.sede_id=%s THEN 1 ELSE 0 END)=0 "
            "   AND SUM(CASE WHEN e.sede_id=%s THEN 1 ELSE 0 END)>0",
            (self.lima_centro, self.lima_norte))
        self.assertTrue(solo_norte, "La base de prueba debería repartir ejemplares por sede")
        html = self.client.get("/catalogo", query_string={"q": solo_norte[0]["titulo"]}).get_data(as_text=True)
        self.assertNotIn(f"/libro/{solo_norte[0]['id']}", html)

    # -- CSRF -----------------------------------------------------------
    def test_csrf_obligatorio(self):
        # Login sin token: 400.
        self.assertEqual(self.client.post("/login", data={
            "usuario": "admin", "clave": "demo1234"}).status_code, 400)
        # Acción autenticada sin token: 400.
        self._login("biblio_centro")
        self.assertEqual(self.client.post("/prestamos/registrar", data={
            "socio_id": 1, "ejemplar_id": 1}).status_code, 400)
        self.assertEqual(self.client.post("/logout").status_code, 400)

    # -- préstamo y devolución por la web -------------------------------
    def test_prestamo_y_devolucion(self):
        from app.db import conectar, consultar
        conexion = conectar()
        try:
            socio = consultar(
                conexion,
                "SELECT TOP 1 s.id FROM socios s WHERE s.sede_id=%s AND s.activo=1 "
                "AND (SELECT COUNT(*) FROM prestamos p WHERE p.socio_id=s.id "
                "     AND p.fecha_devolucion IS NULL) < 3 ORDER BY s.id",
                (self.lima_centro,))
            ejemplar = consultar(
                conexion,
                "SELECT TOP 1 e.id FROM ejemplares e WHERE e.sede_id=%s AND e.estado='disponible' "
                "ORDER BY e.id", (self.lima_centro,))
            self.assertTrue(socio and ejemplar, "La base de prueba necesita socio y ejemplar")
            socio_id, ejemplar_id = socio[0]["id"], ejemplar[0]["id"]

            self._login("biblio_centro")
            token = self._token("/prestamos")
            respuesta = self.client.post("/prestamos/registrar", data={
                "_csrf": token, "socio_id": socio_id, "ejemplar_id": ejemplar_id,
                "volver": "/prestamos"}, follow_redirects=True)
            self.assertEqual(respuesta.status_code, 200)
            self.assertIn("Préstamo registrado", respuesta.get_data(as_text=True))

            prestamo = consultar(
                conexion,
                "SELECT TOP 1 id, fecha_devolucion FROM prestamos "
                "WHERE ejemplar_id=%s AND socio_id=%s ORDER BY id DESC", (ejemplar_id, socio_id))
            self.assertTrue(prestamo and prestamo[0]["fecha_devolucion"] is None)
            estado = consultar(conexion, "SELECT estado FROM ejemplares WHERE id=%s",
                               (ejemplar_id,))[0]["estado"]
            self.assertEqual(estado, "prestado")

            token = self._token("/prestamos")
            respuesta = self.client.post(f"/prestamos/{prestamo[0]['id']}/devolver", data={
                "_csrf": token, "volver": "/prestamos"}, follow_redirects=True)
            self.assertEqual(respuesta.status_code, 200)
            self.assertIn("Devolución registrada", respuesta.get_data(as_text=True))
            estado = consultar(conexion, "SELECT estado FROM ejemplares WHERE id=%s",
                               (ejemplar_id,))[0]["estado"]
            self.assertEqual(estado, "disponible")
        finally:
            conexion.close()

    # -- catálogo y administración -------------------------------------
    def test_admin_crea_usuario_y_edita_sedes(self):
        from app.db import consultar
        self._login("admin")
        rol = consultar(self.conn, "SELECT id FROM roles WHERE nombre=%s", ("Consulta",))[0]["id"]
        token = self._token("/admin/usuarios")
        alta = self.client.post("/admin/usuarios", data={
            "_csrf": token, "usuario": "prueba_web", "nombre": "Usuario de Prueba",
            "clave": "demo1234", "rol_id": rol, "sedes": [str(self.lima_centro)]})
        self.assertEqual(alta.status_code, 302)
        nuevo = consultar(self.conn, "SELECT id FROM usuarios WHERE usuario=%s", ("prueba_web",))[0]["id"]
        token = self._token("/admin/usuarios")
        cambio = self.client.post(f"/admin/usuarios/{nuevo}/sedes", data={
            "_csrf": token, "sedes": [str(self.lima_centro), str(self.lima_norte)]})
        self.assertEqual(cambio.status_code, 302)
        asignadas = consultar(self.conn, "SELECT sede_id FROM usuario_sede WHERE usuario_id=%s", (nuevo,))
        self.assertEqual({f["sede_id"] for f in asignadas}, {self.lima_centro, self.lima_norte})

    def test_catalogo_y_ficha(self):
        self._login("admin")
        catalogo = self.client.get("/catalogo")
        self.assertEqual(catalogo.status_code, 200)
        self.assertIn("Catálogo", catalogo.get_data(as_text=True))
        from app.db import consultar
        with self.client.session_transaction() as sesion:
            sede_id = sesion["sede_id"]
        libro = consultar(
            self.conn,
            "SELECT TOP 1 l.id, l.titulo FROM libros l JOIN ejemplares e ON e.libro_id=l.id "
            "WHERE e.sede_id=%s ORDER BY l.id", (sede_id,))[0]
        ficha = self.client.get(f"/libro/{libro['id']}")
        self.assertEqual(ficha.status_code, 200)
        self.assertIn(libro["titulo"], ficha.get_data(as_text=True))

    def test_pantallas_administracion(self):
        self._login("admin")
        for ruta in ("/admin/usuarios", "/admin/roles", "/admin/sedes", "/admin/auditoria"):
            respuesta = self.client.get(ruta)
            self.assertEqual(respuesta.status_code, 200, ruta)
        token = self._token("/admin/sedes")
        alta = self.client.post("/admin/sedes", data={
            "_csrf": token, "nombre": "Sede Prueba C", "direccion": "Av. Prueba 123"})
        self.assertEqual(alta.status_code, 302)
        from app.db import consultar
        self.assertTrue(consultar(self.conn, "SELECT 1 AS ok FROM sedes WHERE nombre=%s",
                                  ("Sede Prueba C",)))

    # -- ampliación: autocompletado, reservas, recursos, multas e información ----
    def test_autocompletado_de_socios(self):
        self._login("biblio_centro")
        filas = self.client.get("/api/socios/sugerir?q=j").get_json()
        self.assertTrue(filas)
        self.assertLessEqual(len(filas), 8)
        for f in filas:
            self.assertTrue(any(p.startswith("j") for p in f["nombre"].lower().split()), f["nombre"])
        self.assertEqual(self.client.get("/api/socios/sugerir?q=").get_json(), [])
        self.client.post("/logout", data={"_csrf": self._token("/panel")})
        self.assertEqual(self.client.get("/api/socios/sugerir?q=j").status_code, 302)  # exige sesión

    def test_pantallas_nuevas(self):
        self._login("admin")
        for ruta in ("/reservas", "/recursos", "/multas", "/faq", "/listas", "/recursos-virtuales"):
            self.assertEqual(self.client.get(ruta).status_code, 200, ruta)
        html = self.client.get("/prestamos").get_data(as_text=True)
        self.assertIn('data-autocompletar', html)
        self.assertIn('img/logo.png', html)

    def test_consulta_ve_reservas_pero_no_multas_ni_reserva(self):
        self._login("consulta")
        self.assertEqual(self.client.get("/reservas").status_code, 200)
        self.assertEqual(self.client.get("/multas").status_code, 403)
        token = self._token("/reservas")
        r = self.client.post("/recursos/reservar", data={"_csrf": token, "socio_id": 1, "recurso_id": 1,
                                                         "dia": "2030-01-01", "hora": "10:00", "minutos": 60})
        self.assertEqual(r.status_code, 403)

    def test_reservar_sala_desde_la_web(self):
        self._login("biblio_centro")
        from datetime import date, timedelta
        from app.db import consultar
        socio = consultar(self.conn, "SELECT TOP 1 id FROM socios WHERE sede_id = %s AND activo = 1",
                          (self.lima_centro,))[0]["id"]
        sala = consultar(self.conn, "SELECT TOP 1 id FROM recursos WHERE sede_id = %s AND tipo = 'sala'",
                         (self.lima_centro,))[0]["id"]
        dia = (date.today() + timedelta(days=2)).isoformat()
        token = self._token("/recursos")
        r = self.client.post("/recursos/reservar", data={"_csrf": token, "socio_id": socio, "recurso_id": sala,
                                                         "dia": dia, "hora": "10:00", "minutos": 60},
                             follow_redirects=True)
        self.assertIn("Reserva confirmada", r.get_data(as_text=True))
        repetida = self.client.post("/recursos/reservar", data={"_csrf": token, "socio_id": socio,
                                    "recurso_id": sala, "dia": dia, "hora": "10:30", "minutos": 60},
                                    follow_redirects=True)
        self.assertIn("ya está reservada", repetida.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
