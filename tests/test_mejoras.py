"""Pruebas integrales de las 7 mejoras implementadas sobre base temporal.

Uso:
    PYTHONPATH=. .venv/bin/python -m unittest tests.test_mejoras -v
"""
import os
import re
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

BASE_TEST = "biblioteca_final_test_mejoras"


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


class TestMejoras(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import config as _cfg  # noqa: F401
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
                "reserva.ver", "reserva.registrar", "multa.gestionar", "moroso.ver",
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
            cls.u_consulta = svc.crear_usuario(conn, "consulta", "Consulta", "demo1234", cls.roles["Consulta"], [cls.s_centro, cls.s_norte], cls.u_admin)

            ejecutar(conn, "INSERT INTO libros (ol_key, titulo, autores, area) VALUES (%s,%s,%s,%s)",
                     ("/works/OL1", "Cálculo Diferencial", "Stewart", "Matemáticas"))
            cls.l1 = consultar(conn, "SELECT id FROM libros ORDER BY id")[0]["id"]
            ejecutar(conn, "INSERT INTO ejemplares (libro_id, sede_id, codigo, estado) VALUES (%s,%s,%s,'disponible'), (%s,%s,%s,'disponible')",
                     (cls.l1, cls.s_centro, "LC-001-1", cls.l1, cls.s_norte, "LN-001-1"))
            cls.ejs = {e["codigo"]: e["id"] for e in consultar(conn, "SELECT id, codigo FROM ejemplares")}

            cls.soc_centro = svc.crear_socio(conn, "SC01", "Juan Centro", "11111111", "jc@u.pe", "Sistemas", "estudiante", cls.s_centro, cls.u_admin)
            cls.soc_norte = svc.crear_socio(conn, "SN01", "Ana Norte", "22222222", "an@u.pe", "Derecho", "estudiante", cls.s_norte, cls.u_admin)

            # Préstamo vencido en Lima Centro para reportes, comprobante y notificaciones
            cls.p_centro = ext.prestar(conn, cls.ejs["LC-001-1"], cls.soc_centro, cls.u_centro, cls.s_centro)
            ejecutar(conn, "UPDATE prestamos SET fecha_vencimiento = %s WHERE id = %s",
                     (date.today() - timedelta(days=3), cls.p_centro))
            conn.commit()

            # Préstamo devuelto tarde en Norte para multa
            cls.p_norte = ext.prestar(conn, cls.ejs["LN-001-1"], cls.soc_norte, cls.u_admin, cls.s_norte)
            ejecutar(conn, "UPDATE prestamos SET fecha_vencimiento = %s WHERE id = %s",
                     (date.today() - timedelta(days=2), cls.p_norte))
            conn.commit()
            ext.devolver(conn, cls.p_norte, cls.u_admin)
            cls.multa_norte = consultar(conn, "SELECT id FROM multas WHERE prestamo_id = %s", (cls.p_norte,))[0]["id"]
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
        c = self.app.test_client()
        token = _csrf(c.get("/login").get_data(as_text=True))
        r = c.post("/login", data={
            "_csrf": token, "usuario": usuario, "clave": clave, "codigo_acceso": codigo,
        }, follow_redirects=True)
        return c, _csrf(r.get_data(as_text=True))

    # --- 1. CRUD de Catálogo y Ejemplares ---
    def test_01_crud_catalogo_y_ejemplares(self):
        c_cons, _ = self._login("consulta")
        self.assertEqual(c_cons.get("/catalogo/nuevo").status_code, 403)

        c, csrf = self._login("biblio_centro")
        # Crear dos libros manuales SIN ol_key (prueba índice único filtrado)
        r1 = c.post("/catalogo/nuevo", data={
            "_csrf": csrf, "titulo": "Algoritmos Manual 1", "autores": "Cormen",
            "area": "Sistemas", "anio_primera_edicion": "2022", "paginas": "500",
            "crear_ejemplar": "1",
        }, follow_redirects=True)
        self.assertEqual(r1.status_code, 200)
        self.assertIn("Algoritmos Manual 1", r1.get_data(as_text=True))

        r2 = c.post("/catalogo/nuevo", data={
            "_csrf": csrf, "titulo": "Algoritmos Manual 2", "autores": "Sedgewick",
            "area": "Sistemas", "crear_ejemplar": "1",
        }, follow_redirects=True)
        self.assertEqual(r2.status_code, 200)
        self.assertIn("Algoritmos Manual 2", r2.get_data(as_text=True))

        from app.db import conectar, consultar
        cn = conectar(BASE_TEST)
        try:
            libro = consultar(cn, "SELECT id FROM libros WHERE titulo = %s", ("Algoritmos Manual 1",))[0]
            ej = consultar(cn, "SELECT id, estado FROM ejemplares WHERE libro_id = %s", (libro["id"],))[0]
        finally:
            cn.close()

        # Editar libro
        r_ed = c.post(f"/libro/{libro['id']}/editar", data={
            "_csrf": csrf, "titulo": "Algoritmos Manual 1 (2da Ed.)", "autores": "Cormen", "area": "Sistemas",
        }, follow_redirects=True)
        self.assertIn("2da Ed.", r_ed.get_data(as_text=True))

        # Cambiar estado de ejemplar a en_reparacion y luego baja
        r_st = c.post(f"/ejemplares/{ej['id']}/estado", data={
            "_csrf": csrf, "estado": "en_reparacion", "volver": f"/libro/{libro['id']}"
        }, follow_redirects=True)
        self.assertIn("en reparación", r_st.get_data(as_text=True))

        # No permite cambiar estado de un ejemplar prestado
        r_prest = c.post(f"/ejemplares/{self.ejs['LC-001-1']}/estado", data={
            "_csrf": csrf, "estado": "baja", "volver": f"/libro/{self.l1}"
        }, follow_redirects=True)
        self.assertIn("prestado", r_prest.get_data(as_text=True).lower())

    # --- 2. OPAC Público ---
    def test_02_opac_publico_sin_login(self):
        c = self.app.test_client()
        r = c.get("/opac?q=Calculo")
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Catálogo Público", html)
        self.assertNotIn("Juan Centro", html)
        self.assertNotIn("Salir", html)

        rf = c.get(f"/opac/libro/{self.l1}")
        self.assertEqual(rf.status_code, 200)
        self.assertIn("Cálculo Diferencial", rf.get_data(as_text=True))
        self.assertIn("Sede Lima", rf.get_data(as_text=True))

    # --- 3. Reportes CSV y gráficos ---
    def test_03_reportes_csv_y_graficos(self):
        c_admin, _ = self._login("admin")
        rp = c_admin.get("/panel")
        self.assertEqual(rp.status_code, 200)
        self.assertIn("Préstamos por mes", rp.get_data(as_text=True))

        for tipo in ("vencidos", "multas", "auditoria"):
            rc = c_admin.get(f"/reportes/exportar/{tipo}")
            self.assertEqual(rc.status_code, 200, tipo)
            self.assertIn("text/csv", rc.headers["Content-Type"])
            self.assertTrue(rc.get_data(as_text=True).startswith("\ufeff"))

        c_cons, _ = self._login("consulta")
        self.assertEqual(c_cons.get("/reportes/exportar/vencidos").status_code, 403)  # la mora ya no la ve Consulta
        self.assertEqual(c_cons.get("/reportes/exportar/multas").status_code, 403)
        self.assertEqual(c_cons.get("/reportes/exportar/auditoria").status_code, 403)

    # --- 4. Cambio/reseteo de contraseña y rate limiting ---
    def test_04_clave_y_rate_limiting(self):
        # Rate limiting en /login (5 fallos -> 6to devuelve 429)
        c_atk = self.app.test_client()
        token = _csrf(c_atk.get("/login").get_data(as_text=True))
        for _ in range(5):
            r = c_atk.post("/login", data={"_csrf": token, "usuario": "bloqueable", "clave": "mala"})
            self.assertEqual(r.status_code, 200)
        r6 = c_atk.post("/login", data={"_csrf": token, "usuario": "bloqueable", "clave": "mala"})
        self.assertEqual(r6.status_code, 429)

        # Cambio de clave propia y reseteo por admin
        c_cons, csrf_c = self._login("consulta")
        r_chg = c_cons.post("/cuenta/clave", data={
            "_csrf": csrf_c, "clave_actual": "demo1234",
            "clave_nueva": "nueva1234", "clave_confirmar": "nueva1234",
        }, follow_redirects=True)
        self.assertIn("actualizada", r_chg.get_data(as_text=True).lower())

        # Admin la restablece de nuevo a demo1234
        c_adm, csrf_a = self._login("admin")
        r_rst = c_adm.post(f"/admin/usuarios/{self.u_consulta}/clave", data={
            "_csrf": csrf_a, "clave_nueva": "demo1234",
        }, follow_redirects=True)
        self.assertIn("restablecida", r_rst.get_data(as_text=True).lower())

    # --- 5. Escáner rápido y comprobantes imprimibles ---
    def test_05_escaner_y_comprobantes(self):
        c, _ = self._login("biblio_centro")
        r_ok = c.get("/prestamos/rapido?codigo=LC-001-1")
        self.assertEqual(r_ok.status_code, 200)
        d = r_ok.get_json()
        self.assertTrue(d["encontrado"])
        self.assertEqual(d["ejemplar"]["estado"], "prestado")

        # Código de otra sede no aparece
        r_otra = c.get("/prestamos/rapido?codigo=LN-001-1")
        self.assertFalse(r_otra.get_json()["encontrado"])

        # Comprobante de préstamo propio: 200; de otra sede: 404
        self.assertEqual(c.get(f"/prestamos/{self.p_centro}/comprobante").status_code, 200)
        self.assertEqual(c.get(f"/prestamos/{self.p_norte}/comprobante").status_code, 404)
        self.assertEqual(c.get(f"/multas/{self.multa_norte}/comprobante").status_code, 404)

    # --- 6. Admin IA ---
    def test_06_admin_ia(self):
        c_bib, _ = self._login("biblio_centro")
        self.assertEqual(c_bib.get("/admin/ia").status_code, 403)

        c_adm, _ = self._login("admin")
        r = c_adm.get("/admin/ia")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Índice", r.get_data(as_text=True))

    # --- 7. Notificaciones ---
    def test_07_notificaciones(self):
        c, csrf = self._login("biblio_centro")
        r1 = c.post("/notificaciones/generar", data={"_csrf": csrf}, follow_redirects=True)
        self.assertEqual(r1.status_code, 200)
        html = r1.get_data(as_text=True)
        self.assertIn("Préstamo vencido", html)

        # Segunda generación es idempotente (0 nuevos)
        r2 = c.post("/notificaciones/generar", data={"_csrf": csrf}, follow_redirects=True)
        self.assertIn("0", r2.get_data(as_text=True))

        from app.db import conectar, consultar
        cn = conectar(BASE_TEST)
        try:
            nid = consultar(cn, "SELECT TOP 1 id FROM notificaciones WHERE sede_id = %s", (self.s_centro,))[0]["id"]
        finally:
            cn.close()

        r_env = c.post(f"/notificaciones/{nid}/estado", data={"_csrf": csrf, "estado": "enviada"}, follow_redirects=True)
        self.assertEqual(r_env.status_code, 200)


if __name__ == "__main__":
    unittest.main()
