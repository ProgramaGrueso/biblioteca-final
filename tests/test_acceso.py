"""Pruebas del modelo de acceso por roles: morosos restringidos, portal del lector,
alcance por sede y CRUD de roles y cuentas. Usan el esquema real y `migrar_acceso`.

Uso:
    PYTHONPATH=. .venv/bin/python -m unittest tests.test_acceso -v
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

BASE_TEST = "biblioteca_final_test_acceso"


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


class TestAcceso(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import config as _cfg  # noqa: F401
        cls._db_anterior = os.environ.get("MSSQL_DB")
        os.environ["MSSQL_DB"] = BASE_TEST
        _sql_master(f"IF DB_ID('{BASE_TEST}') IS NOT NULL BEGIN "
                    f"ALTER DATABASE [{BASE_TEST}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
                    f"DROP DATABASE [{BASE_TEST}]; END")
        _sql_master(f"CREATE DATABASE [{BASE_TEST}]")

        from app import servicios as svc
        from app import servicios_ext as ext
        from app.db import conectar, consultar, ejecutar
        from app.web import create_app
        from scripts import migrar_acceso, migrar_extension
        from scripts.construir_bd import PERMISOS

        conn = conectar(BASE_TEST, autocommit=True)
        try:
            for ruta in ("db/schema.sql", "db/procedimientos.sql"):
                for bloque in re.split(r"(?im)^\s*GO\s*$", (RAIZ / ruta).read_text(encoding="utf-8")):
                    if bloque.strip():
                        cur = conn.cursor()
                        cur.execute(bloque)
                        cur.close()
        finally:
            conn.close()

        conn = conectar(BASE_TEST)
        try:
            ejecutar(conn, "INSERT INTO sedes (nombre, direccion) VALUES ('Sede Lima Centro','a'),"
                           "('Sede Lima Norte','b'),('Sede Arequipa','c')")
            conn.commit()
            for codigo, desc in PERMISOS:
                ejecutar(conn, "INSERT INTO permisos (codigo, descripcion) VALUES (%s, %s)", (codigo, desc))
            conn.commit()
            migrar_extension.aplicar(conn)
            migrar_acceso.aplicar(conn)

            ejecutar(conn, "INSERT INTO libros (ol_key, titulo, autores, area) VALUES "
                           "('/w/1','Anatomía Clínica','Moore','Medicina'),"
                           "('/w/2','Derecho Civil','Rubio','Derecho'),"
                           "('/w/3','Química General','Chang','Ciencias')")
            cls.l1, cls.l2, cls.l3 = [r["id"] for r in consultar(conn, "SELECT id FROM libros ORDER BY id")]
            sedes = [s["id"] for s in consultar(conn, "SELECT id FROM sedes ORDER BY id")]
            cls.s_centro, cls.s_norte, cls.s_aqp = sedes
            # l1: 2 ejemplares en centro; l2: 1 en centro; l3: 1 en centro que se presta (queda sin stock)
            filas = [(cls.l1, cls.s_centro, "LC-1-1"), (cls.l1, cls.s_centro, "LC-1-2"),
                     (cls.l2, cls.s_centro, "LC-2-1"), (cls.l3, cls.s_centro, "LC-3-1"),
                     (cls.l1, cls.s_norte, "LN-1-1"), (cls.l2, cls.s_norte, "LN-2-1"),
                     (cls.l1, cls.s_aqp, "AQ-1-1")]
            for libro, sede, codigo in filas:
                ejecutar(conn, "INSERT INTO ejemplares (libro_id, sede_id, codigo) VALUES (%s,%s,%s)",
                         (libro, sede, codigo))
            conn.commit()
            cls.ej = {e["codigo"]: e["id"] for e in consultar(conn, "SELECT id, codigo FROM ejemplares")}

            admin = None
            for i, sede in enumerate(sedes, 1):
                for k in range(1, 4):
                    ejecutar(conn, "INSERT INTO socios (codigo, nombre, dni, correo, carrera, tipo, sede_id) "
                                   "VALUES (%s,%s,%s,%s,'Medicina','estudiante',%s)",
                             (f"S{i}{k}", f"Socio {i}{k}", f"{i}{k}000000", f"s{i}{k}@u.pe", sede))
            conn.commit()

            cls.cuentas = migrar_acceso.cuentas_prueba(conn)
            cls.u = {u["usuario"]: u for u in consultar(
                conn, "SELECT id, usuario, socio_id FROM usuarios")}
            cls.u_admin = cls.u["admin"]["id"]
            cls.socio_centro = cls.u["lector_centro"]["socio_id"]
            cls.socio_norte = cls.u["lector_norte"]["socio_id"]
            otros = consultar(conn, "SELECT id FROM socios WHERE sede_id = %s AND id <> %s ORDER BY id",
                              (cls.s_centro, cls.socio_centro))
            cls.otro_centro, cls.otro_centro2 = otros[0]["id"], otros[1]["id"]
            otro_norte = consultar(conn, "SELECT TOP 1 id FROM socios WHERE sede_id = %s AND id <> %s",
                                   (cls.s_norte, cls.socio_norte))[0]["id"]

            # Moroso en Centro: préstamo vencido de otro socio.
            cls.p_vencido = ext.prestar(conn, cls.ej["LC-2-1"], cls.otro_centro, cls.u["biblio_centro"]["id"], cls.s_centro)
            ejecutar(conn, "UPDATE prestamos SET fecha_vencimiento = %s WHERE id = %s",
                     (date.today() - timedelta(days=5), cls.p_vencido))
            # Multa en Norte (no debe verla el encargado del Centro).
            p_norte = ext.prestar(conn, cls.ej["LN-2-1"], otro_norte, cls.u["biblio_norte"]["id"], cls.s_norte)
            ejecutar(conn, "UPDATE prestamos SET fecha_vencimiento = %s WHERE id = %s",
                     (date.today() - timedelta(days=3), p_norte))
            conn.commit()
            ext.devolver(conn, p_norte, cls.u["biblio_norte"]["id"])
            cls.multa_norte = consultar(conn, "SELECT id FROM multas WHERE prestamo_id = %s", (p_norte,))[0]["id"]
            # Libro sin stock en el Centro: l3 prestado a otro socio.
            cls.p_l3 = ext.prestar(conn, cls.ej["LC-3-1"], cls.otro_centro2, cls.u["biblio_centro"]["id"], cls.s_centro)
            conn.commit()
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
        _sql_master(f"IF DB_ID('{BASE_TEST}') IS NOT NULL BEGIN "
                    f"ALTER DATABASE [{BASE_TEST}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
                    f"DROP DATABASE [{BASE_TEST}]; END")

    def _login(self, usuario, clave="demo1234"):
        c = self.app.test_client()
        token = _csrf(c.get("/login").get_data(as_text=True))
        resp = c.post("/login", data={"_csrf": token, "usuario": usuario, "clave": clave,
                                      "codigo_acceso": "7337"}, follow_redirects=True)
        return c, _csrf(resp.get_data(as_text=True)), resp

    def _post(self, c, csrf, url, **datos):
        datos["_csrf"] = csrf
        return c.post(url, data=datos, follow_redirects=True)

    # ------------------------------------------------------------------ morosos
    def test_morosos_solo_administrador_y_encargado(self):
        urls = ["/multas", "/notificaciones", "/reportes/exportar/vencidos", "/reportes/exportar/multas"]
        permitidos = {"admin": 200, "encargado_centro": 200, "biblio_centro": 403,
                      "consulta": 403, "lector_centro": 403}
        for usuario, esperado in permitidos.items():
            c, _, _ = self._login(usuario)
            for url in urls:
                self.assertEqual(c.get(url).status_code, esperado, f"{usuario} {url}")

    def test_panel_y_prestamos_no_muestran_mora_sin_permiso(self):
        for usuario in ("biblio_centro", "consulta"):
            c, _, _ = self._login(usuario)
            html = c.get("/panel").get_data(as_text=True)
            self.assertNotIn("Préstamos vencidos", html, usuario)
            self.assertNotIn("Exportar vencidos", html, usuario)
        c, _, _ = self._login("biblio_centro")
        html = c.get("/prestamos").get_data(as_text=True)
        self.assertNotIn("Vencidos (", html)
        self.assertNotIn("fila-vencida", html)
        c, _, _ = self._login("encargado_centro")
        self.assertIn("Vencidos (", c.get("/prestamos").get_data(as_text=True))
        self.assertIn("Préstamos vencidos", c.get("/panel").get_data(as_text=True))

    def test_panel_de_consulta_no_muestra_nombres_de_socios(self):
        c, _, _ = self._login("consulta")
        html = c.get("/panel").get_data(as_text=True)
        self.assertNotIn("Últimos movimientos", html)
        self.assertNotIn("Socio 1", html)
        c, _, _ = self._login("biblio_centro")
        self.assertIn("Últimos movimientos", c.get("/panel").get_data(as_text=True))

    def test_consulta_no_ve_prestamos_ni_socios(self):
        c, _, _ = self._login("consulta")
        for url in ("/prestamos", "/socios", "/reservas"):
            self.assertEqual(c.get(url).status_code, 403, url)
        self.assertEqual(c.get("/catalogo").status_code, 200)

    def test_encargado_solo_ve_multas_de_su_sede_y_cobra(self):
        c, csrf, _ = self._login("encargado_centro")
        self.assertNotIn(str(self.multa_norte), re.findall(r"/multas/(\d+)/", c.get("/multas").get_data(as_text=True)))
        r = self._post(c, csrf, f"/multas/{self.multa_norte}/cobrar")
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())
        c2, csrf2, _ = self._login("encargado_norte")
        self.assertIn(str(self.multa_norte), re.findall(r"/multas/(\d+)/", c2.get("/multas").get_data(as_text=True)))
        r = self._post(c2, csrf2, f"/multas/{self.multa_norte}/cobrar")
        self.assertIn("Multa cobrada", r.get_data(as_text=True))

    def test_administracion_solo_administrador(self):
        for usuario, esperado in (("admin", 200), ("encargado_centro", 403), ("biblio_centro", 403),
                                  ("lector_centro", 403)):
            c, _, _ = self._login(usuario)
            for url in ("/admin/usuarios", "/admin/roles", "/admin/sedes", "/admin/auditoria"):
                self.assertEqual(c.get(url).status_code, esperado, f"{usuario} {url}")

    # ------------------------------------------------------------------- lector
    def test_lector_entra_a_su_portal_y_no_ve_zona_de_personal(self):
        c, _, resp = self._login("lector_centro")
        html = resp.get_data(as_text=True)
        self.assertIn("/mi-cuenta", resp.request.path if hasattr(resp, "request") else "/mi-cuenta")
        self.assertEqual(c.get("/mi-cuenta").status_code, 200)
        self.assertIn("S1", c.get("/mi-cuenta").get_data(as_text=True))  # su código de socio
        for url in ("/panel", "/socios", "/prestamos", "/reservas", "/multas", "/notificaciones",
                    f"/socios/{self.otro_centro}", "/libros/nuevo", "/admin/usuarios"):
            self.assertIn(c.get(url).status_code, (403, 404), url)
        self.assertEqual(c.get("/catalogo").status_code, 200)
        self.assertNotIn("Panel general", html)

    def test_lector_pide_libro_disponible_y_queda_apartado(self):
        c, csrf, _ = self._login("lector_centro")
        r = self._post(c, csrf, "/mi-cuenta/pedir", libro_id=self.l1)
        self.assertIn("quedó apartado", r.get_data(as_text=True))
        r = self._post(c, csrf, "/mi-cuenta/pedir", libro_id=self.l1)
        self.assertIn("Ya tienes una reserva activa", r.get_data(as_text=True))
        html = c.get("/mi-cuenta").get_data(as_text=True)
        self.assertIn("Anatomía Clínica", html)

    def test_lector_sin_stock_entra_a_la_cola(self):
        c, csrf, _ = self._login("lector_norte")
        # El lector del Norte pide l3, que no existe en su sede: no hay ejemplares en circulación.
        r = self._post(c, csrf, "/mi-cuenta/pedir", libro_id=self.l3)
        self.assertIn("no tiene ejemplares", r.get_data(as_text=True).lower())
        c2, csrf2, _ = self._login("lector_centro")
        r = self._post(c2, csrf2, "/mi-cuenta/pedir", libro_id=self.l3)
        self.assertIn("cola", r.get_data(as_text=True).lower())

    def test_lector_no_toca_lo_de_otros(self):
        c, csrf, _ = self._login("lector_centro")
        r = self._post(c, csrf, f"/mi-cuenta/prestamos/{self.p_vencido}/renovar")
        self.assertIn("no es tuyo", r.get_data(as_text=True))
        c3, csrf3, _ = self._login("lector_aqp")
        c_n, csrf_n, _ = self._login("lector_norte")
        self._post(c_n, csrf_n, "/mi-cuenta/pedir", libro_id=self.l1)
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            ajena = consultar(conn, "SELECT TOP 1 id FROM reservas WHERE socio_id = %s ORDER BY id DESC",
                              (self.socio_norte,))[0]["id"]
        finally:
            conn.close()
        r = self._post(c, csrf, f"/mi-cuenta/reservas/{ajena}/cancelar")
        self.assertIn("no es tuya", r.get_data(as_text=True))

    def test_lector_solo_pide_libros_de_su_sede_y_ve_la_biblioteca_virtual(self):
        from app.db import conectar, consultar, ejecutar
        conn = conectar(BASE_TEST)
        try:
            ejecutar(conn, "INSERT INTO libros (ol_key, titulo, autores, area) VALUES ('/w/9','Solo Arequipa','X','Medicina')")
            solo = consultar(conn, "SELECT id FROM libros WHERE ol_key = '/w/9'")[0]["id"]
            ejecutar(conn, "INSERT INTO ejemplares (libro_id, sede_id, codigo) VALUES (%s,%s,'AQ-9-1')", (solo, self.s_aqp))
            conn.commit()
        finally:
            conn.close()
        c, csrf, _ = self._login("lector_centro")
        self._post(c, csrf, "/mi-cuenta/pedir", libro_id=solo)
        conn = conectar(BASE_TEST)
        try:
            self.assertFalse(consultar(conn, "SELECT 1 AS x FROM reservas WHERE libro_id = %s", (solo,)))
            self.assertEqual(consultar(conn, "SELECT estado FROM ejemplares WHERE codigo = 'AQ-9-1'")[0]["estado"], "disponible")
        finally:
            conn.close()
        # El socio de Centro tampoco puede sacarlo en el mostrador de Arequipa.
        cb, csrfb, _ = self._login("biblio_centro")
        r = self._post(cb, csrfb, "/prestamos/registrar", ejemplar_id=self.ej["LC-1-1"], socio_id=self.u["lector_norte"]["socio_id"])
        self.assertIn("no pertenece a la sede", r.get_data(as_text=True).lower())
        # La biblioteca virtual es de todos.
        for usuario in ("lector_centro", "lector_norte", "lector_aqp"):
            cl, _, _ = self._login(usuario)
            self.assertEqual(cl.get("/recursos-virtuales").status_code, 200, usuario)

    def test_libro_digital_se_ve_en_todas_las_sedes_y_no_se_presta(self):
        from app.db import conectar, consultar, ejecutar
        conn = conectar(BASE_TEST)
        try:
            ejecutar(conn, "INSERT INTO libros (titulo, autores, area, url_digital) "
                           "VALUES ('Texto Digital Abierto','OpenStax','Medicina','https://openstax.org/x')")
            conn.commit()
            lid = consultar(conn, "SELECT id FROM libros WHERE titulo = 'Texto Digital Abierto'")[0]["id"]
        finally:
            conn.close()
        for usuario in ("lector_centro", "lector_aqp", "admin"):
            c, csrf, _ = self._login(usuario)
            html = c.get("/catalogo?q=Texto+Digital").get_data(as_text=True)
            self.assertIn("Texto Digital Abierto", html, usuario)
            self.assertIn("Digital", html, usuario)
            ficha = c.get(f"/libro/{lid}").get_data(as_text=True)
            self.assertIn("Abrir en línea", ficha, usuario)
            self.assertNotIn("Pedir este libro", ficha, usuario)
            self.assertNotIn("Prestar este libro", ficha, usuario)
        # Un enlace digital debe ser http(s).
        from app import servicios_catalogo as cat
        from app.servicios import ReglaNegocio
        conn = conectar(BASE_TEST)
        try:
            with self.assertRaises(ReglaNegocio):
                cat.crear_libro(conn, {"titulo": "Mal enlace", "url_digital": "javascript:alert(1)"}, None, None)
        finally:
            conn.close()

    def test_admin_busca_usuarios_por_texto_rol_sede_y_estado(self):
        from app import servicios_acceso as acceso
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            nombres = lambda **kw: {u["usuario"] for u in acceso.buscar_usuarios(conn, **kw)}
            self.assertEqual(nombres(texto="biblio"), {"biblio_centro", "biblio_norte"})
            self.assertEqual(nombres(texto="biblio", sede_id=self.s_norte), {"biblio_norte"})
            rol = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Consulta'")[0]["id"]
            solo_consulta = nombres(rol_id=rol)
            self.assertIn("consulta", solo_consulta)
            self.assertNotIn("admin", solo_consulta)
            self.assertEqual(nombres(texto="biblio", estado="inactivo"), set())
            self.assertIn("admin", nombres(estado="activo"))
        finally:
            conn.close()
        c, _, _ = self._login("admin")
        html = c.get("/admin/usuarios?q=biblio_norte").get_data(as_text=True)
        self.assertIn("1 resultado", html)
        self.assertNotIn("encargado_centro</strong>", html)
        cb, _, _ = self._login("biblio_centro")
        self.assertEqual(cb.get("/admin/usuarios").status_code, 403)

    def test_cuentas_no_se_borran_y_roles_propios_vacios_si(self):
        from app import servicios_acceso as acceso
        from app.db import conectar, consultar, ejecutar
        from app.servicios import ReglaNegocio
        conn = conectar(BASE_TEST)
        try:
            rol = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Consulta'")[0]["id"]
            acceso.crear_cuenta(conn, "temporal_x", "Temporal X", "clave1234", rol, [self.s_centro], None, self.u_admin)
            uid = consultar(conn, "SELECT id FROM usuarios WHERE usuario = 'temporal_x'")[0]["id"]
            # Las cuentas no se borran nunca: no existe operación de eliminación.
            self.assertFalse(hasattr(acceso, "eliminar_usuario"))
            acceso.desactivar_usuario(conn, uid, self.u_admin)
            self.assertEqual(consultar(conn, "SELECT activo FROM usuarios WHERE id = %s", (uid,))[0]["activo"], False)
            # Roles: el del sistema y el que tiene cuentas se protegen; uno propio vacío se borra.
            with self.assertRaises(ReglaNegocio):
                acceso.eliminar_rol(conn, rol, self.u_admin)
            acceso.crear_rol(conn, "ROL_77", "Practicante", "temporal", ["catalogo.ver"], self.u_admin)
            rid = consultar(conn, "SELECT id FROM roles WHERE codigo = 'ROL_77'")[0]["id"]
            acceso.crear_cuenta(conn, "practi_1", "Practicante 1", "clave1234", rid, [self.s_centro], None, self.u_admin)
            with self.assertRaises(ReglaNegocio):
                acceso.eliminar_rol(conn, rid, self.u_admin)
            acceso.desactivar_usuario(conn, consultar(conn, "SELECT id FROM usuarios WHERE usuario = 'practi_1'")[0]["id"], self.u_admin)
            with self.assertRaises(ReglaNegocio):  # inactiva pero sigue siendo del rol: el rol no se borra
                acceso.eliminar_rol(conn, rid, self.u_admin)
            ejecutar(conn, "UPDATE usuarios SET rol_id = %s WHERE usuario = 'practi_1'", (rol,))
            conn.commit()
            acceso.eliminar_rol(conn, rid, self.u_admin)
            self.assertFalse(consultar(conn, "SELECT 1 AS x FROM roles WHERE id = %s", (rid,)))
        finally:
            conn.close()

    def test_autocompletado_de_libros_y_usuarios(self):
        c, _, _ = self._login("admin")
        r = c.get("/api/libros/sugerir?q=anat")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["principal"] for x in r.get_json()], ["Anatomía Clínica"])
        self.assertTrue(r.get_json()[0]["url"].startswith("/libro/"))
        # Solo libros de la sede activa (Química General tiene ejemplar en Centro, Derecho también).
        self.assertEqual(c.get("/api/libros/sugerir?q=").get_json(), [])
        self.assertEqual(c.get("/api/libros/sugerir?q=%25").get_json(), [])  # el comodín se escapa
        u = c.get("/api/usuarios/sugerir?q=biblio").get_json()
        self.assertEqual({x["principal"] for x in u}, {"biblio_centro", "biblio_norte"})
        cb, _, _ = self._login("biblio_centro")
        self.assertEqual(cb.get("/api/usuarios/sugerir?q=a").status_code, 403)
        self.assertEqual(cb.get("/api/libros/sugerir?q=anat").status_code, 200)

    def _login_desde(self, usuario, ip, agente, cabeceras=None):
        c = self.app.test_client()
        h = {"User-Agent": agente, **(cabeceras or {})}
        base = {"REMOTE_ADDR": ip}
        token = _csrf(c.get("/login", headers=h, environ_base=base).get_data(as_text=True))
        c.post("/login", data={"_csrf": token, "usuario": usuario, "clave": "demo1234", "codigo_acceso": "7337"},
               headers=h, environ_base=base)
        return c, h, base

    def _ultima(self, accion, usuario):
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            return consultar(conn, "SELECT TOP 1 a.* FROM auditoria a JOIN usuarios u ON u.id = a.usuario_id "
                                   "WHERE a.accion = %s AND u.usuario = %s ORDER BY a.id DESC", (accion, usuario))[0]
        finally:
            conn.close()

    def test_auditoria_guarda_ip_y_navegador_y_no_se_confia_en_cabeceras_externas(self):
        self._login_desde("consulta", "10.1.2.3", "NavegadorPrueba/1.0")
        fila = self._ultima("login.ok", "consulta")
        self.assertEqual((fila["ip"], fila["agente"]), ("10.1.2.3", "NavegadorPrueba/1.0"))
        # Una IP externa no puede falsear la cabecera; desde el túnel local (loopback) sí se respeta.
        self._login_desde("consulta", "10.9.9.9", "X", {"CF-Connecting-IP": "6.6.6.6"})
        self.assertEqual(self._ultima("login.ok", "consulta")["ip"], "10.9.9.9")
        self._login_desde("consulta", "127.0.0.1", "X", {"CF-Connecting-IP": "8.8.4.4"})
        self.assertEqual(self._ultima("login.ok", "consulta")["ip"], "8.8.4.4")

    def test_auditoria_es_solo_insercion(self):
        from app.db import conectar, consultar, ejecutar
        conn = conectar(BASE_TEST)
        try:
            self.assertTrue(consultar(conn, "SELECT TOP 1 id FROM auditoria"))
            for sql in ("UPDATE auditoria SET detalle = 'x'", "DELETE FROM auditoria"):
                with self.assertRaises(Exception) as cm:
                    ejecutar(conn, sql)
                conn.rollback()
                self.assertIn("50001", str(cm.exception))  # THROW del disparador
        finally:
            conn.close()

    def test_auditoria_registra_accesos_denegados_cambios_de_sede_y_exportaciones(self):
        c, _, _ = self._login("biblio_centro")
        self.assertEqual(c.get("/admin/usuarios").status_code, 403)
        fila = self._ultima("acceso.denegado", "biblio_centro")
        self.assertIn("/admin/usuarios", fila["detalle"])
        ca, csrf, _ = self._login("admin")
        self._post(ca, csrf, "/sede", sede_id=self.s_norte)
        self.assertEqual(self._ultima("sede.cambiar", "admin")["entidad_id"], self.s_norte)
        ca.get("/reportes/exportar/auditoria")
        self.assertEqual(self._ultima("reporte.exportar", "admin")["entidad"], "reporte")
        # La pantalla muestra el origen y filtra por IP.
        html = ca.get("/admin/auditoria?ip=127.0").get_data(as_text=True)
        self.assertIn("Origen", html)

    def test_accion_y_auditoria_son_atomicas_si_la_auditoria_falla_no_hay_accion(self):
        from unittest import mock
        from app import servicios as svc
        from app import servicios_acceso as acceso
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            rol = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Consulta'")[0]["id"]
            acceso.crear_cuenta(conn, "atomica_x", "Atómica X", "clave1234", rol, [self.s_centro], None, self.u_admin)
            uid = consultar(conn, "SELECT id FROM usuarios WHERE usuario = 'atomica_x'")[0]["id"]
        finally:
            conn.close()
        original = svc.auditar

        def falla(conn, usuario_id, sede_id, accion, *a, **k):
            if accion == "usuario.desactivar":
                raise RuntimeError("auditoría caída")
            return original(conn, usuario_id, sede_id, accion, *a, **k)

        def estado():
            c = conectar(BASE_TEST)
            try:
                return (consultar(c, "SELECT activo FROM usuarios WHERE id = %s", (uid,))[0]["activo"],
                        len(consultar(c, "SELECT 1 AS x FROM auditoria WHERE accion = 'usuario.desactivar' "
                                         "AND entidad_id = %s", (uid,))))
            finally:
                c.close()

        c, csrf, _ = self._login("admin")
        with mock.patch.object(svc, "auditar", falla):
            r = self._post(c, csrf, f"/admin/usuarios/{uid}/estado", activo="0")
        self.assertIn("No se pudo actualizar", r.get_data(as_text=True))
        self.assertEqual(estado(), (True, 0))      # sin auditoría, la acción no ocurrió
        self._post(c, csrf, f"/admin/usuarios/{uid}/estado", activo="0")
        self.assertEqual(estado(), (False, 1))     # con auditoría, ambas quedaron

    def test_lector_con_multa_no_puede_pedir(self):
        from app import servicios_ext as ext
        from app.db import conectar, consultar, ejecutar
        conn = conectar(BASE_TEST)
        try:
            ejecutar(conn, "INSERT INTO prestamos (ejemplar_id, socio_id, sede_id, fecha_prestamo, "
                           "fecha_vencimiento, fecha_devolucion) VALUES (%s,%s,%s,%s,%s,%s)",
                     (self.ej["AQ-1-1"], self.u["lector_aqp"]["socio_id"], self.s_aqp,
                      date.today() - timedelta(days=20), date.today() - timedelta(days=13),
                      date.today() - timedelta(days=8)))
            pid = consultar(conn, "SELECT MAX(id) AS id FROM prestamos")[0]["id"]
            ejecutar(conn, "INSERT INTO multas (prestamo_id, socio_id, dias, monto) VALUES (%s,%s,5,5)",
                     (pid, self.u["lector_aqp"]["socio_id"]))
            conn.commit()
        finally:
            conn.close()
        c, csrf, _ = self._login("lector_aqp")
        r = self._post(c, csrf, "/mi-cuenta/pedir", libro_id=self.l1)
        self.assertIn("multa(s) pendiente(s)", r.get_data(as_text=True))
        self.assertIn("S/", c.get("/mi-cuenta").get_data(as_text=True))  # ve su propia multa

    # --------------------------------------------------------------- roles (CRUD)
    def test_crud_de_roles_al_estilo_sigecq(self):
        c, csrf, _ = self._login("admin")
        r = self._post(c, csrf, "/admin/roles/nuevo", codigo="ROL_AUD", nombre="Auditor externo",
                       descripcion="Solo lectura", permisos=["catalogo.ver", "reporte.ver"])
        self.assertIn("Rol creado", r.get_data(as_text=True))
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            rid = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Auditor externo'")[0]["id"]
            codigo = consultar(conn, "SELECT codigo FROM roles WHERE id = %s", (rid,))[0]["codigo"]
            sistema = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Lector'")[0]["id"]
        finally:
            conn.close()
        self.assertEqual(codigo, "ROL_AUD")
        # Código y nombre únicos; formato del código.
        r = self._post(c, csrf, "/admin/roles/nuevo", codigo="ROL_AUD", nombre="Otro", descripcion="", permisos=[])
        self.assertIn("ese código", r.get_data(as_text=True))
        r = self._post(c, csrf, "/admin/roles/nuevo", codigo="ROL_X2", nombre="Auditor externo", descripcion="", permisos=[])
        self.assertIn("ese nombre", r.get_data(as_text=True))
        r = self._post(c, csrf, "/admin/roles/nuevo", codigo="a!", nombre="Raro", descripcion="", permisos=[])
        self.assertIn("entre 3 y 20 caracteres", r.get_data(as_text=True))
        r = self._post(c, csrf, "/admin/roles/nuevo", codigo="ROL_MAL", nombre="Mal permiso",
                       descripcion="", permisos=["permiso.inexistente"])
        self.assertIn("Permisos inexistentes", r.get_data(as_text=True))
        # Edición de código y nombre.
        r = self._post(c, csrf, f"/admin/roles/{rid}/editar", codigo="ROL_AUD2", nombre="Auditor",
                       descripcion="Lectura")
        self.assertIn("Rol actualizado", r.get_data(as_text=True))
        # Los roles del sistema no cambian de nombre ni de código.
        r = self._post(c, csrf, f"/admin/roles/{sistema}/editar", codigo="ROL_99", nombre="Otro", descripcion="")
        self.assertIn("no se pueden renombrar", r.get_data(as_text=True))
        # SIGECQ: no se borra, se inactiva. Con cuentas activas no se puede inactivar.
        self._post(c, csrf, "/admin/usuarios", usuario="aud1", nombre="Aud Uno", clave="clave1234",
                   rol_id=rid, sedes=[self.s_centro])
        r = self._post(c, csrf, f"/admin/roles/{rid}/estado", activo="0")
        self.assertIn("cuenta(s) activas", r.get_data(as_text=True))
        uid = [u for u in self._usuarios() if u["usuario"] == "aud1"][0]["id"]
        self._post(c, csrf, f"/admin/usuarios/{uid}/desactivar")
        r = self._post(c, csrf, f"/admin/roles/{rid}/estado", activo="0")
        self.assertIn("Rol inactivado", r.get_data(as_text=True))
        conn = conectar(BASE_TEST)
        try:
            self.assertFalse(consultar(conn, "SELECT activo FROM roles WHERE id = %s", (rid,))[0]["activo"])
        finally:
            conn.close()
        # Un rol inactivo no se puede asignar.
        r = self._post(c, csrf, "/admin/usuarios", usuario="aud2", nombre="Aud Dos", clave="clave1234",
                       rol_id=rid, sedes=[self.s_centro])
        self.assertIn("rol está inactivo", r.get_data(as_text=True))
        # Se reactiva y vuelve a estar disponible.
        r = self._post(c, csrf, f"/admin/roles/{rid}/estado", activo="1")
        self.assertIn("Rol activado", r.get_data(as_text=True))
        r = self._post(c, csrf, f"/admin/roles/{sistema}/estado", activo="0")
        self.assertIn("no se pueden inactivar", r.get_data(as_text=True))
        # Nada se borró: el rol y sus permisos siguen en la base.
        conn = conectar(BASE_TEST)
        try:
            self.assertTrue(consultar(conn, "SELECT 1 AS x FROM roles WHERE id = %s", (rid,)))
        finally:
            conn.close()

    def _usuarios(self):
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            return consultar(conn, "SELECT id, usuario, activo, socio_id FROM usuarios")
        finally:
            conn.close()

    # ------------------------------------------------------------- cuentas (CRUD)
    def test_crud_de_cuentas_y_lector_con_socio(self):
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            rol_lector = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Lector'")[0]["id"]
            socio_libre = consultar(
                conn, "SELECT TOP 1 id, sede_id FROM socios WHERE sede_id = %s AND NOT EXISTS "
                      "(SELECT 1 FROM usuarios u WHERE u.socio_id = socios.id)", (self.s_norte,))[0]
        finally:
            conn.close()
        c, csrf, _ = self._login("admin")
        r = self._post(c, csrf, "/admin/usuarios", usuario="lector_x", nombre="Lector X",
                       clave="clave1234", rol_id=rol_lector)
        self.assertIn("debe estar ligado a un socio", r.get_data(as_text=True))
        r = self._post(c, csrf, "/admin/usuarios", usuario="lector_x", nombre="Lector X",
                       clave="clave1234", rol_id=rol_lector, socio_id=socio_libre["id"])
        self.assertIn("creado", r.get_data(as_text=True))
        nuevo = [u for u in self._usuarios() if u["usuario"] == "lector_x"][0]
        self.assertEqual(nuevo["socio_id"], socio_libre["id"])
        # Un socio solo tiene una cuenta.
        r = self._post(c, csrf, "/admin/usuarios", usuario="lector_y", nombre="Lector Y",
                       clave="clave1234", rol_id=rol_lector, socio_id=socio_libre["id"])
        self.assertIn("ya tiene una cuenta", r.get_data(as_text=True))
        # Restablecer clave y entrar con la nueva.
        r = self._post(c, csrf, f"/admin/usuarios/{nuevo['id']}/clave", clave="corta")
        self.assertIn("al menos 8", r.get_data(as_text=True))
        self._post(c, csrf, f"/admin/usuarios/{nuevo['id']}/clave", clave="nueva-clave-99")
        c2, _, resp = self._login("lector_x", "nueva-clave-99")
        self.assertEqual(c2.get("/mi-cuenta").status_code, 200)
        _, _, vieja = self._login("lector_x", "clave1234")
        self.assertIn("incorrectos", vieja.get_data(as_text=True))
        # SIGECQ: la cuenta no se borra; se desactiva y su historia queda.
        r = self._post(c, csrf, f"/admin/usuarios/{nuevo['id']}/desactivar")
        self.assertIn("Cuenta desactivada", r.get_data(as_text=True))
        self.assertEqual([u for u in self._usuarios() if u["usuario"] == "lector_x"][0]["activo"], False)

    def test_no_se_puede_dejar_sin_administrador(self):
        from app.db import conectar, consultar
        c, csrf, _ = self._login("admin")
        r = self._post(c, csrf, f"/admin/usuarios/{self.u_admin}/desactivar")
        self.assertIn("propia cuenta", r.get_data(as_text=True))
        # La ruta de eliminación no existe: las cuentas solo se inactivan.
        self.assertEqual(c.post(f"/admin/usuarios/{self.u_admin}/eliminar",
                                data={"_csrf": csrf}).status_code, 404)
        # Con un segundo administrador se prueba la regla del último.
        conn = conectar(BASE_TEST)
        try:
            rol_admin = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Administrador'")[0]["id"]
            rol_biblio = consultar(conn, "SELECT id FROM roles WHERE nombre = 'Bibliotecario'")[0]["id"]
        finally:
            conn.close()
        self._post(c, csrf, "/admin/usuarios", usuario="admin2", nombre="Admin Dos", clave="clave1234",
                   rol_id=rol_admin, sedes=[self.s_centro])
        a2 = [u for u in self._usuarios() if u["usuario"] == "admin2"][0]["id"]
        # admin2 baja a Bibliotecario: admin queda como único administrador.
        r = self._post(c, csrf, f"/admin/usuarios/{a2}/rol", rol_id=rol_biblio)
        self.assertIn("actualizado", r.get_data(as_text=True).lower())
        r = self._post(c, csrf, f"/admin/usuarios/{self.u_admin}/rol", rol_id=rol_biblio)
        self.assertIn("propio rol", r.get_data(as_text=True))
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            rol_actual = consultar(conn, "SELECT r.nombre AS rol FROM usuarios u JOIN roles r "
                                         "ON r.id = u.rol_id WHERE u.id = %s", (self.u_admin,))[0]["rol"]
        finally:
            conn.close()
        self.assertEqual(rol_actual, "Administrador")
        r = self._post(c, csrf, f"/admin/usuarios/{a2}/estado", activo="0")
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            fila = consultar(conn, "SELECT u.activo, r.nombre AS rol FROM usuarios u JOIN roles r "
                                   "ON r.id = u.rol_id WHERE u.id = %s", (a2,))[0]
        finally:
            conn.close()
        self.assertFalse(fila["activo"])
        self.assertEqual(fila["rol"], "Bibliotecario")

    def test_permisos_por_rol_son_los_esperados(self):
        from app.db import conectar, consultar
        conn = conectar(BASE_TEST)
        try:
            filas = consultar(conn, "SELECT r.nombre AS rol, p.codigo FROM rol_permiso rp "
                                    "JOIN roles r ON r.id = rp.rol_id JOIN permisos p ON p.id = rp.permiso_id")
        finally:
            conn.close()
        por_rol = {}
        for f in filas:
            por_rol.setdefault(f["rol"], set()).add(f["codigo"])
        for rol in ("Bibliotecario", "Consulta", "Lector"):
            self.assertNotIn("moroso.ver", por_rol[rol], rol)
            self.assertNotIn("multa.gestionar", por_rol[rol], rol)
        for rol in ("Administrador", "Encargado de sede"):
            self.assertIn("moroso.ver", por_rol[rol], rol)
        self.assertEqual(por_rol["Lector"], {"catalogo.ver", "ia.usar", "mi.cuenta"})
        self.assertNotIn("usuario.admin", por_rol["Encargado de sede"])
        self.assertNotIn("mi.cuenta", por_rol["Bibliotecario"])


if __name__ == "__main__":
    unittest.main()
