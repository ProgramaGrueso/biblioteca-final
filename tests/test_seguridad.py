"""Pruebas de regresión de seguridad, aislamiento multisede y validaciones.

Uso:
    PYTHONPATH=. .venv/bin/python -m unittest tests.test_seguridad -v
"""
import os
import re
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

BASE_TEST = "biblioteca_final_test_sec"


def _sql_master(sql):
    from app.db import conectar
    conn = conectar("master", autocommit=True)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        cur.close()
    finally:
        conn.close()


def _csrf(html):
    m = re.search(r'name="_csrf"\s+value="([^"]+)"', html)
    return m.group(1) if m else ""


class TestSeguridadYRegresion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import config as _cfg  # noqa: F401  (asegura carga de .env)
        cls._db_anterior = os.environ.get("MSSQL_DB")
        os.environ["MSSQL_DB"] = BASE_TEST
        _sql_master(
            f"IF DB_ID('{BASE_TEST}') IS NOT NULL BEGIN "
            f"ALTER DATABASE [{BASE_TEST}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE [{BASE_TEST}]; END"
        )
        _sql_master(f"CREATE DATABASE [{BASE_TEST}]")

        from app.db import conectar, consultar, ejecutar
        from app import servicios as svc
        from app import servicios_ext as ext
        from app.web import create_app

        conn = conectar(BASE_TEST, autocommit=True)
        try:
            for ruta in ("db/schema.sql", "db/procedimientos.sql", "db/extension.sql"):
                contenido = (RAIZ / ruta).read_text(encoding="utf-8")
                for bloque in re.split(r"(?im)^\s*GO\s*$", contenido):
                    if bloque.strip():
                        cur = conn.cursor()
                        cur.execute(bloque)
                        cur.close()
        finally:
            conn.close()

        conn = conectar(BASE_TEST)
        try:
            ejecutar(conn, "INSERT INTO sedes (nombre, direccion) VALUES (%s,%s), (%s,%s)",
                     ("Sede Lima Centro", "Av. Centro", "Sede Lima Norte", "Av. Norte"))
            sedes = {s["nombre"]: s["id"] for s in consultar(conn, "SELECT id, nombre FROM sedes")}
            cls.s_centro = sedes["Sede Lima Centro"]
            cls.s_norte = sedes["Sede Lima Norte"]

            ejecutar(conn, "INSERT INTO roles (nombre, descripcion) VALUES ('Administrador','Todo'),('Bibliotecario','Op'),('Consulta','Ver')")
            cls.roles = {r["nombre"]: r["id"] for r in consultar(conn, "SELECT id, nombre FROM roles")}

            codigos = [
                "catalogo.ver", "catalogo.editar", "prestamo.ver", "prestamo.registrar",
                "prestamo.devolver", "socio.ver", "socio.editar", "usuario.admin",
                "rol.admin", "sede.admin", "auditoria.ver", "ia.usar", "reporte.ver",
                "reserva.ver", "reserva.registrar", "multa.gestionar",
            ]
            for c in codigos:
                ejecutar(conn, "INSERT INTO permisos (codigo, descripcion) VALUES (%s, %s)", (c, c))
            conn.commit()

            svc.set_permisos_rol(conn, cls.roles["Administrador"], codigos, None)
            svc.set_permisos_rol(conn, cls.roles["Bibliotecario"],
                                 [c for c in codigos if c not in ("usuario.admin", "rol.admin", "sede.admin")], None)
            svc.set_permisos_rol(conn, cls.roles["Consulta"],
                                 ["catalogo.ver", "prestamo.ver", "socio.ver", "reporte.ver", "ia.usar", "reserva.ver"], None)

            cls.u_admin = svc.crear_usuario(conn, "admin", "Admin", "demo1234", cls.roles["Administrador"], [cls.s_centro, cls.s_norte], None)
            cls.u_centro = svc.crear_usuario(conn, "biblio_centro", "Biblio Centro", "demo1234", cls.roles["Bibliotecario"], [cls.s_centro], cls.u_admin)
            cls.u_norte = svc.crear_usuario(conn, "biblio_norte", "Biblio Norte", "demo1234", cls.roles["Bibliotecario"], [cls.s_norte], cls.u_admin)

            ejecutar(conn, "INSERT INTO libros (ol_key, titulo, autores, area) VALUES (%s,%s,%s,%s), (%s,%s,%s,%s)",
                     ("/works/OL1", "Anatomía Clínica", "Moore", "Medicina", "/works/OL2", "Derecho Civil", "Rubio", "Derecho"))
            libros = consultar(conn, "SELECT id FROM libros ORDER BY id")
            cls.l1, cls.l2 = libros[0]["id"], libros[1]["id"]

            ejecutar(conn, "INSERT INTO ejemplares (libro_id, sede_id, codigo, estado) VALUES (%s,%s,%s,'disponible'), (%s,%s,%s,'disponible'), (%s,%s,%s,'disponible')",
                     (cls.l1, cls.s_centro, "LC-001-1", cls.l1, cls.s_norte, "LN-001-1", cls.l2, cls.s_norte, "LN-002-1"))
            cls.ejs = {e["codigo"]: e["id"] for e in consultar(conn, "SELECT id, codigo FROM ejemplares")}

            cls.soc_centro = svc.crear_socio(conn, "SC01", "Juan Centro", "11111111", "jc@u.pe", "Medicina", "estudiante", cls.s_centro, cls.u_admin)
            cls.soc_norte = svc.crear_socio(conn, "SN01", "Ana Norte", "22222222", "an@u.pe", "Derecho", "estudiante", cls.s_norte, cls.u_admin)
            cls.soc_norte2 = svc.crear_socio(conn, "SN02", "Luis Norte", "33333333", "ln@u.pe", "Derecho", "estudiante", cls.s_norte, cls.u_admin)

            ejecutar(conn, "INSERT INTO recursos (sede_id, tipo, nombre) VALUES (%s,'sala','Sala Centro 1'), (%s,'sala','Sala Norte 1')",
                     (cls.s_centro, cls.s_norte))
            cls.recs = {r["nombre"]: r["id"] for r in consultar(conn, "SELECT id, nombre FROM recursos")}
            conn.commit()

            cls.p_norte = ext.prestar(conn, cls.ejs["LN-001-1"], cls.soc_norte, cls.u_norte, cls.s_norte)
            p_m = ext.prestar(conn, cls.ejs["LN-002-1"], cls.soc_norte, cls.u_norte, cls.s_norte)
            ejecutar(conn, "UPDATE prestamos SET fecha_vencimiento = %s WHERE id = %s",
                     (date.today() - timedelta(days=4), p_m))
            conn.commit()
            ext.devolver(conn, p_m, cls.u_norte)
            cls.multa_norte = consultar(conn, "SELECT id FROM multas WHERE prestamo_id = %s", (p_m,))[0]["id"]

            ext.reservar_libro(conn, cls.l1, cls.soc_norte2, cls.s_norte, cls.u_norte)
            cls.res_libro_norte = consultar(conn, "SELECT id FROM reservas WHERE sede_id = %s", (cls.s_norte,))[0]["id"]

            manana = datetime.combine(date.today() + timedelta(days=1), datetime.min.time()).replace(hour=10)
            ext.reservar_recurso(conn, cls.recs["Sala Norte 1"], cls.soc_norte2, manana, 60, cls.u_norte)
            cls.res_sala_norte = consultar(conn, "SELECT id FROM reservas_recurso WHERE recurso_id = %s", (cls.recs["Sala Norte 1"],))[0]["id"]
        finally:
            conn.close()

        cls.app = create_app()
        cls.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        if cls._db_anterior is not None:
            os.environ["MSSQL_DB"] = cls._db_anterior
        else:
            os.environ.pop("MSSQL_DB", None)
        _sql_master(
            f"IF DB_ID('{BASE_TEST}') IS NOT NULL BEGIN "
            f"ALTER DATABASE [{BASE_TEST}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE [{BASE_TEST}]; END"
        )

    def _login(self, usuario, clave="demo1234", codigo="7337"):
        client = self.app.test_client()
        token = _csrf(client.get("/login").get_data(as_text=True))
        resp = client.post("/login", data={
            "_csrf": token, "usuario": usuario, "clave": clave, "codigo_acceso": codigo,
        }, follow_redirects=True)
        return client, _csrf(resp.get_data(as_text=True))

    def test_bloqueo_idor_cross_sede(self):
        c, csrf = self._login("biblio_centro")
        manana_str = (date.today() + timedelta(days=1)).isoformat()

        r = c.post(f"/prestamos/{self.p_norte}/renovar", data={"_csrf": csrf}, follow_redirects=True)
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())

        r = c.post(f"/prestamos/{self.p_norte}/devolver", data={"_csrf": csrf}, follow_redirects=True)
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())

        r = c.post(f"/multas/{self.multa_norte}/cobrar", data={"_csrf": csrf}, follow_redirects=True)
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())

        r = c.post(f"/reservas/{self.res_libro_norte}/cancelar", data={"_csrf": csrf}, follow_redirects=True)
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())

        r = c.post(f"/recursos/reservas/{self.res_sala_norte}/cancelar", data={"_csrf": csrf}, follow_redirects=True)
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())

        r = c.post("/recursos/reservar", data={
            "_csrf": csrf, "recurso_id": self.recs["Sala Norte 1"],
            "socio_id": self.soc_centro, "dia": manana_str, "hora": "14:00", "minutos": "60"
        }, follow_redirects=True)
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())

        r = c.post("/prestamos/registrar", data={
            "_csrf": csrf, "ejemplar_id": self.ejs["LC-001-1"], "socio_id": self.soc_norte2
        }, follow_redirects=True)
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())

    def test_revocacion_inmediata_al_desactivar_usuario(self):
        c_centro, _ = self._login("biblio_centro")
        self.assertEqual(c_centro.get("/panel").status_code, 200)

        c_admin, csrf_admin = self._login("admin")
        c_admin.post(f"/admin/usuarios/{self.u_centro}/estado",
                     data={"_csrf": csrf_admin, "activo": "0"}, follow_redirects=True)
        try:
            r = c_centro.get("/panel")
            self.assertEqual(r.status_code, 302)
            self.assertIn("/login", r.headers["Location"])
        finally:
            c_admin.post(f"/admin/usuarios/{self.u_centro}/estado",
                         data={"_csrf": csrf_admin, "activo": "1"}, follow_redirects=True)

    def test_validaciones_admin_y_socios(self):
        c_admin, csrf = self._login("admin")

        # Clave corta rechazada en backend
        r = c_admin.post("/admin/usuarios", data={
            "_csrf": csrf, "usuario": "shortpw", "nombre": "Short",
            "clave": "123", "rol_id": self.roles["Consulta"], "sedes": [str(self.s_centro)]
        }, follow_redirects=True)
        self.assertIn("al menos 8 caracteres", r.get_data(as_text=True))

        # Auto-degradación de rol bloqueada
        r = c_admin.post(f"/admin/usuarios/{self.u_admin}/rol", data={
            "_csrf": csrf, "rol_id": self.roles["Consulta"]
        }, follow_redirects=True)
        self.assertIn("No puedes cambiar tu propio rol", r.get_data(as_text=True))

        # Sedes duplicadas deduplicadas sin error
        r = c_admin.post(f"/admin/usuarios/{self.u_norte}/sedes", data={
            "_csrf": csrf, "sedes": [str(self.s_norte), str(self.s_norte)]
        }, follow_redirects=True)
        self.assertIn("Sedes del usuario actualizadas", r.get_data(as_text=True))

        # Tipo de socio inválido da mensaje claro
        r = c_admin.post("/socios/nuevo", data={
            "_csrf": csrf, "codigo": "S999", "nombre": "Test", "dni": "99999999",
            "carrera": "Sistemas", "tipo": "invalido"
        }, follow_redirects=True)
        self.assertIn("estudiante", r.get_data(as_text=True))

    def test_error_404_anonimo_open_redirect_y_cabeceras(self):
        c = self.app.test_client()
        r404 = c.get("/ruta-inexistente")
        html404 = r404.get_data(as_text=True)
        self.assertEqual(r404.status_code, 404)
        self.assertNotIn("Sede activa", html404)
        self.assertIn("Iniciar sesión", html404)

        for hdr in ("X-Frame-Options", "X-Content-Type-Options", "Content-Security-Policy", "Referrer-Policy"):
            self.assertIn(hdr, r404.headers)

        token = _csrf(c.get("/login").get_data(as_text=True))
        r_login = c.post("/login", data={
            "_csrf": token, "usuario": "admin", "clave": "demo1234",
            "codigo_acceso": "7337", "next": "/\\evil.com"
        }, follow_redirects=False)
        self.assertNotIn("evil.com", r_login.headers.get("Location", ""))
        self.assertIn("/panel", r_login.headers.get("Location", ""))

        # Código de verificación obligatorio (7337)
        c_bad = self.app.test_client()
        t_bad = _csrf(c_bad.get("/login").get_data(as_text=True))
        r_bad = c_bad.post("/login", data={
            "_csrf": t_bad, "usuario": "admin", "clave": "demo1234", "codigo_acceso": "0000"
        }, follow_redirects=False)
        self.assertEqual(r_bad.status_code, 200)
        self.assertIn("incorrectos", r_bad.get_data(as_text=True).lower())

    def test_sigecq_rt05_rt14_y_filtro_disponibles(self):
        # SIGECQ RT-05: expiración por inactividad cierra la sesión
        c, csrf = self._login("admin")
        with c.session_transaction() as sess:
            sess["_ultimo_ts"] = 1.0  # muy antiguo
        r_exp = c.get("/panel")
        self.assertEqual(r_exp.status_code, 302)
        self.assertIn("/login", r_exp.headers["Location"])

        # SIGECQ RT-14: error de validación conserva los valores del formulario
        c2, csrf2 = self._login("admin")
        r_err = c2.post("/socios/nuevo", data={
            "_csrf": csrf2, "codigo": "S888", "nombre": "Maria Conservada",
            "dni": "88888888", "carrera": "Arquitectura", "tipo": "invalido"
        })
        html_err = r_err.get_data(as_text=True)
        self.assertEqual(r_err.status_code, 200)
        self.assertIn("Maria Conservada", html_err)
        self.assertIn("88888888", html_err)

        # Filtro solo disponibles y modal seguro en base.html
        r_cat = c2.get("/catalogo?disponibles=1")
        html_cat = r_cat.get_data(as_text=True)
        self.assertEqual(r_cat.status_code, 200)
        self.assertIn("modal-confirmacion", html_cat)
        self.assertIn("Solo disponibles", html_cat)


if __name__ == "__main__":
    unittest.main()
