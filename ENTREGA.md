# Auditoría Adversarial — `biblioteca_final`

## 1. Alcance y criterios de aceptación

**Objetivo:** Revisión adversarial integral de la aplicación web, backend, base de datos, módulo de IA y pruebas existentes, buscando vulnerabilidades, bugs funcionales, brechas frente a `SPEC.md`/`README.md` y problemas de UX.

| # | Criterio | Estado | Evidencia |
|---|---|---|---|
| 1 | Auditar backend (`web.py`, `web_ext.py`, `servicios.py`, `servicios_ext.py`), BD (`schema.sql`, `procedimientos.sql`, `extension.sql`), IA (`recomendador.py`, `asistente.py`) y frontend (templates, JS, CSS). | Cumplido | Lectura completa de los módulos y verificación cruzada. |
| 2 | Ejecutar la suite de pruebas existente contra SQL Server real. | Cumplido | 52/52 tests pasaron (`unittest`), evidenciando puntos ciegos de la suite. |
| 3 | Reproducir los hallazgos en runtime sobre una base temporal aislada (`biblioteca_final_test_adv`) sin alterar `biblioteca_final`. | Cumplido | 15/17 ataques/bugs confirmados en ejecución real + verificación de `/catalogo?inteligente=1`. |
| 4 | Clasificar hallazgos por severidad (Crítico, Alto, Medio, Bajo) con archivo/línea exacta. | Cumplido | Secciones 2 a 5 de este documento. |
| 5 | Documentar límites de la auditoría y puntos no verificados. | Cumplido | Sección 7. |

---

## 2. Hallazgos Críticos (rompen seguridad o una funcionalidad principal)

### C1. IDOR masivo entre sedes: el aislamiento multisede solo existe en la UI
- **Dónde:** `app/web.py:539-557`, `app/web_ext.py:82-113, 137-159, 170-176`, `app/servicios_ext.py:80-89, 133-176, 252-268, 303-352`.
- **Qué pasa:** Un bibliotecario asignado **únicamente** a `Sede Lima Centro` (`biblio_centro`) puede modificar y destruir datos de `Sede Lima Norte` o `Sede Arequipa` enviando IDs de otra sede en peticiones `POST`. Ninguna de estas operaciones valida que el recurso/préstamo/multa/reserva pertenezca a `sede_activa()["id"]` ni que el socio pertenezca a la sede:
  - `POST /prestamos/<id>/devolver` devolvió un préstamo de Lima Norte (**confirmado**).
  - `POST /multas/<id>/cobrar` cobró una multa de Lima Norte (**confirmado**; `cobrar_multa` recibe `sede_id` solo para auditoría, no para validar).
  - `POST /reservas/<id>/cancelar` canceló una reserva de libro de Lima Norte (**confirmado**).
  - `POST /recursos/reservas/<id>/cancelar` canceló una reserva de sala de Lima Norte (**confirmado**).
  - `POST /recursos/reservar` reservó `Sala Norte 1` desde `biblio_centro` (**confirmado**).
  - `POST /prestamos/registrar` prestó un ejemplar de Lima Centro a un socio de Lima Norte (**confirmado**).
  - `POST /prestamos/<id>/renovar` tampoco valida `sede_id` en `ext.renovar()` (en la prueba solo falló por existir una reserva en cola sobre ese libro, no por validación de sede).
- **Por qué es grave:** El README y el SPEC venden el aislamiento por sede como pilar del sistema («Cada usuario ve solo las sedes que se le asignan»). En la práctica es seguridad por oscuridad.

### C2. Sesiones congeladas: desactivar un usuario o revocar permisos/sedes no surte efecto
- **Dónde:** `app/web.py:65-105, 412-418, 713-729, 742-756`.
- **Qué pasa:** Al iniciar sesión, `permisos`, `sedes` y estado del usuario se serializan en la cookie de sesión firmada (`session["usuario"]`). En cada request, `@requiere` lee `session["usuario"]` sin consultar la BD.
- **Confirmado en runtime:** `admin` desactivó a `biblio_centro` (`activo = 0`) y `biblio_centro` siguió recibiendo `HTTP 200` en `/panel` y operando con normalidad. Lo mismo ocurre si se le quitan sedes o permisos. (Incluso `admin_roles.html:12` admite que los cambios se aplican "en el siguiente inicio de sesión", lo cual es inaceptable para revocación de cuentas comprometidas o despedidas).

### C3. El Asistente IA está roto en el navegador si NO eliges un socio (pese a decir "opcional")
- **Dónde:** `app/templates/asistente.html:30-32` y `app/static/js/autocompletar.js:26-28, 99`.
- **Qué pasa:** En `asistente.html`, el input `#socio-ia-texto` dice `placeholder="Recomendar para un socio (opcional): escribe su nombre…"` y no tiene atributo `required`, pero lleva `data-autocompletar data-destino="socio-ia"`. Al cargar la página, `autocompletar.js` ejecuta `exigirSeleccion()` (línea 99), que llama a `input.setCustomValidity('Elige un socio de la lista.')` porque el hidden `#socio-ia` está vacío.
- **Impacto:** Al intentar enviar una pregunta normal (clic en "Enviar" o Enter -> `form.requestSubmit()`), la validación nativa HTML5 bloquea el envío con el mensaje *"Elige un socio de la lista."* Un usuario real en navegador **no puede usar el asistente sin seleccionar primero un socio**. (Los tests de `unittest` nunca lo detectaron porque no ejecutan JS en navegador).

### C4. La búsqueda inteligente del catálogo desecha los scores, motivos, año y hace N+1 queries; además ignora el filtro de área
- **Dónde:** `app/web.py:475-480`.
- **Qué pasa:**
  ```python
  recomendaciones = _enriquecer_recomendaciones(...)
  libros = [_libro_por_id(r.get("libro_id")) for r in recomendaciones]
  ```
  Primero enriquece las 20 recomendaciones en 1 sola consulta con `score`, `motivo`, `anio_primera_edicion`, `portada_url` y `disponibles`, e **inmediatamente después descarta ese resultado** y ejecuta 20 consultas individuales `_libro_por_id()` que **no incluyen `score`, `motivo` ni `anio_primera_edicion`**.
- **Confirmado en runtime:** `GET /catalogo?q=anatomia&inteligente=1&area=Derecho` devolvió `HTTP 200` con `tiene_Coincidencia=False`, `tiene_motivo=False` y resultados de Medicina/Anatomía ignorando completamente `area=Derecho`.

---

## 3. Hallazgos Altos (bugs de lógica, seguridad o administración)

### A1. Auto-lockout de administrador
- **Dónde:** `app/web.py:672-688, 742-756`.
- **Qué pasa:** `admin_usuario_estado` impide desactivarse a sí mismo, pero `admin_usuario_rol` **permite que el administrador cambie su propio rol a `Consulta`** (**confirmado**). Igualmente `admin_rol_permisos` permite quitar `rol.admin` y `usuario.admin` al rol `Administrador`, pudiendo dejar el sistema sin ningún administrador capaz de revertirlo.

### A2. Socios inactivos desaparecen del sistema y el KPI del panel miente
- **Dónde:** `app/web.py:193-209, 564` y `app/servicios.py:240-242` vs `app/templates/panel.html:20`.
- **Qué pasa:**
  1. `/socios` llama a `_socios_de_sede(texto=texto)` cuyo parámetro por defecto es `solo_activos=True`. No existe filtro para ver inactivos: en cuanto desactivas un socio, **desaparece de la interfaz** y no se puede reactivar salvo conociendo su URL `/socios/<id>/editar`.
  2. `panel.html:20` etiqueta el KPI como **"Socios activos"**, pero `servicios.resumen_sede()` ejecuta `SELECT COUNT(*) FROM socios WHERE sede_id = %s` **sin `AND activo = 1`**.
- **Confirmado en runtime:** Tras desactivar al único socio de Lima Centro, desapareció de `/socios` (`oculto_en_listado=True`) pero `resumen_sede["socios"]` siguió devolviendo `1`.

### A3. Permiso `catalogo.editar` es un fantasma: no existe CRUD de libros ni ejemplares
- **Dónde:** `SPEC.md:34`, `db/schema.sql`, `app/web.py`, `app/templates/admin_roles.html`.
- **Qué pasa:** El permiso `catalogo.editar` existe en la BD y aparece en la matriz editable de roles, pero **no hay ninguna ruta ni pantalla para crear, editar o dar de baja libros o ejemplares** (ni cambiar un ejemplar a `en_reparacion` o `baja`).
- **Bug latente en `db/schema.sql:21`:** Además, `ol_key NVARCHAR(40) NULL UNIQUE` en SQL Server solo permite **un único valor `NULL`** en toda la tabla. Al insertar un segundo libro sin `ol_key`, SQL Server lanza `Violation of UNIQUE KEY constraint` (error 2627, **confirmado** al sembrar la base temporal).

### A4. Bypass de política de contraseñas y ausencia de rate limiting / auditoría de logout
- **Dónde:** `app/web.py:394-434, 653-658`, `app/servicios.py:273-278`.
- **Qué pasa:**
  - `admin_usuarios.html:21` pone `minlength="8"`, pero ni `web.py` ni `servicios.crear_usuario()` validan longitud mínima. Se confirmó la creación de un usuario con clave `"a"` (1 carácter).
  - `/login` no tiene limitación de intentos (fuerza bruta ilimitada contra `admin` u otros usuarios).
  - `/logout` no registra evento en `auditoria`.
  - No existe opción para que un usuario cambie su propia contraseña ni para que el admin la restablezca.

### A5. Ventanas de condición de carrera (TOCTOU) en `servicios_ext.py`
- **Dónde:** `app/servicios_ext.py:118-129` (`prestar` con reserva) y `app/servicios_ext.py:334-340` (`reservar_recurso`).
- **Qué pasa:**
  - Al prestar un ejemplar apartado (`estado='lista'`), `prestar()` hace `UPDATE ejemplares SET estado='disponible'`, **`conn.commit()`**, y luego llama a `svc.registrar_prestamo()` en una **segunda transacción**. Entre ambos commits otro bibliotecario puede prestar ese ejemplar al socio equivocado, y si `registrar_prestamo` falla después de que otro lo tomó, el `except` pisa el estado a `'reservado'` rompiendo consistencia.
  - `reservar_recurso()` consulta choques con un `SELECT` sin `UPDLOCK, HOLDLOCK` ni restricción en BD antes del `INSERT`. Aunque en una corrida de 2 hilos no se solapó (`ganadores=1`), no existe garantía transaccional a nivel de motor (a diferencia de `usp_Prestamo_Registrar`).

### A6. Cabeceras de seguridad HTTP ausentes y `_destino_seguro` permisivo con `\`
- **Dónde:** `app/web.py:421, 449, 867-871`.
- **Confirmado en runtime:**
  - Faltan `X-Frame-Options`, `X-Content-Type-Options`, `Content-Security-Policy` y `Referrer-Policy` en todas las respuestas.
  - `POST /login` con `next=/\evil.com` redirige a `Location: /%5Cevil.com` (aunque Flask URL-encodeó `\`, `_destino_seguro` no usa `urllib.parse.urlsplit` para verificar `scheme == '' and netloc == ''`, dejando una validación frágil).
  - `SESSION_COOKIE_SECURE` está hardcoded a `False` sin leer variable de entorno (`web.py:341`).

---

## 4. Hallazgos Medios (bugs de UI, permisos mal anidados, errores engañosos)

### M1. Páginas de error (404/400/500) sin sesión renderizan el layout de usuario autenticado
- **Dónde:** `app/templates/error.html:1`, `app/templates/base.html:12-97`.
- **Confirmado en runtime:** `GET /no-existe-esta-ruta` sin cookie devuelve `HTTP 404` renderizando el sidebar completo, el selector **"Sede activa"**, el botón **"Salir"** y un botón **"Volver al panel"** para un usuario anónimo.

### M2. Permisos mal anidados en templates (UI bloquea acciones permitidas por el servidor)
- **Dónde:**
  - `app/templates/prestamos.html:63-76`: el botón **Renovar** (que requiere `prestamo.registrar`) está dentro de `{% if tiene('prestamo.devolver') %}`. Un rol con `prestamo.registrar` sin `prestamo.devolver` no ve el botón.
  - `app/templates/libro.html:47-95`: el formulario **Reservar este libro** (que requiere `reserva.registrar`) está dentro de `{% if tiene('prestamo.registrar') %}`. Un rol con `reserva.registrar` sin `prestamo.registrar` nunca puede reservar.

### M3. Errores de validación y duplicados mal manejados en backend
- **Dónde:**
  - `app/web.py:693-702` (`admin_usuario_sedes`): no deduplica `sedes_ids` ni verifica existencia; enviar `sedes=2&sedes=2` dispara `IntegrityError` (PK violation 2627) y muestra un error genérico (**confirmado**).
  - `app/web.py:906-941` (`_guardar_socio`): no valida `tipo in ('estudiante', 'docente')`, ni formato de DNI/correo. Enviar `tipo=invalido` rompe el `CHECK` constraint de SQL Server (error 547) y muestra el mensaje engañoso *"No se pudo guardar el socio (revisa DNI/código duplicados)."* (**confirmado**). Además no usa `svc.crear_socio` / `svc.actualizar_socio` que ya existían en `servicios.py` (código duplicado y nombres de acción de auditoría inconsistentes: `socio_creado` en `web.py` vs `socio.crear` en `servicios.py`).

### M4. Límites silenciosos y falta de paginación en vistas operativas
- **Dónde:** `app/web.py:219-235` (`_prestamos`), `app/web.py:193-210` (`_socios_de_sede`), `app/servicios_ext.py:67-77` (`listar_multas`).
- **Qué pasa:**
  - `_prestamos()` trae **todos** los préstamos activos de SQL Server y recorta en Python con `[:100]`, sin paginación ni aviso de truncamiento. Si una sede supera 100 préstamos activos, el resto desaparece de la pantalla y tampoco aparece en la sección "Vencidos" (porque se calcula filtrando esos primeros 100).
  - `/socios` y `/multas` no tienen paginación: cargan toda la tabla en memoria y HTML.

### M5. Flujos incompletos de UX en operación diaria
- **Reservas listas (`app/templates/reservas.html`):** Cuando una reserva está *"Lista para retirar"*, no hay un botón directo para concretar el préstamo; el bibliotecario debe copiar el código del ejemplar, ir a `/prestamos`, buscar al socio y teclear el código.
- **Asistente IA (`app/static/js/asistente.js:63`):** Si el servidor devuelve `400` (CSRF expirado) o `500` (HTML de `error.html`), `await resp.json()` lanza `SyntaxError` y muestra un mensaje genérico sin distinguir sesión/CSRF expirado. Tampoco hay persistencia de historial ni botón para limpiar la conversación.
- **Índice de IA estático (`ia/recomendador.py`):** No hay botón ni endpoint de administración para reconstruir el índice cuando se registran nuevos préstamos o libros; `Recomendador._POR_PROCESO` mantiene el caché en memoria indefinidamente hasta reiniciar el servidor.
- **Servidor HTTP (`app/web.py:993`):** Arranca con `app.run(...)` (servidor de desarrollo Werkzeug), no apto para producción/concurrencia real, y una consulta lenta al asistente IA (hasta 90s de timeout) puede saturar hilos.

---

## 5. Hallazgos Bajos / Deuda técnica

1. **Inconsistencia de nombres de acciones en `auditoria`:** `servicios.py` usa notación con punto (`usuario.crear`, `rol.cambiar`, `prestamo.registrar`, `multa.cobrar`), mientras `web.py` usa guion bajo (`usuario_sedes`, `usuario_desactivado`, `sede_creada`, `socio_creado`). Esto dificulta filtrar en `/admin/auditoria`.
2. **Código muerto en `app/servicios.py`:** `buscar_libros`, `prestamos_activos`, `ejemplares_de_libro`, `crear_socio`, `actualizar_socio`, `actualizar_usuario`, `cambiar_estado_usuario`, `listar_auditoria`, `listar_usuarios` están implementadas en `servicios.py` pero `web.py` reimplementa sus propias queries SQL directas en lugar de consumir la capa de servicios.
3. **Sedes inactivas editables en `admin_usuarios.html:59-61`:** Al editar sedes de un usuario no se marca si una sede está `(inactiva)` (a diferencia del formulario de creación en línea 34).
4. **Sin reportes exportables (CSV/PDF) ni gestión de recursos (salas/tablets/PCs):** Existe el permiso `reporte.ver` pero solo muestra el panel KPI sin exportación; tampoco hay UI para dar de alta/baja salas o equipos (`recursos`).
5. **Sin confirmación en acciones destructivas/irreversibles:** Desactivar usuario, desactivar sede, cancelar reserva o registrar pago de multa se ejecutan con un solo clic sin confirmación.

---

## 6. Comandos ejecutados y salidas reales

### 6.1 Suite de pruebas existente
```bash
docker start bibliotecafinal-sql && \
PYTHONPATH=. .venv/bin/python -m unittest tests.test_servicios tests.test_ia tests.test_web tests.test_extension -v
```
**Resultado:** `Ran 52 tests in 20.211s — OK` (exit code 0).

### 6.2 Batería adversarial en base temporal (`biblioteca_final_test_adv`) + verificación de catálogo IA
```bash
PYTHONPATH=/mnt/Datos/Proyecto/biblioteca_final .venv/bin/python \
  /home/juang/.gemini/antigravity/brain/f2e031ca-73c0-49c0-8e5a-e6d15c6954f1/scratch/auditoria_adversarial.py
```
**Salida real resumida:**
```text
[OK] IDOR-1: Renovar préstamo de otra sede: status=200, renovado=False (bloqueado solo por cola de reserva, no por sede)
[VULNERABLE/BUG] IDOR-2: Devolver préstamo de otra sede: status=200, devuelto=True
[VULNERABLE/BUG] IDOR-3: Cobrar multa de otra sede: status=200, cobrada=True
[VULNERABLE/BUG] IDOR-4: Cancelar reserva de libro de otra sede: status=200, cancelada=True
[VULNERABLE/BUG] IDOR-5: Cancelar reserva de sala de otra sede: status=200, cancelada=True
[VULNERABLE/BUG] IDOR-6: Reservar sala de otra sede: status=200, reservada=True
[VULNERABLE/BUG] IDOR-7: Prestar ejemplar a socio de otra sede: status=200, prestado=True
[VULNERABLE/BUG] AUTH-1: Usuario desactivado sigue operando con sesión activa: GET /panel tras desactivar usuario devolvió HTTP 200
[VULNERABLE/BUG] VAL-1: Crear usuario con clave de 1 carácter: respuesta incluye 'creado'=True
[VULNERABLE/BUG] BUG-1: Sedes duplicadas rompen admin_usuario_sedes (PK violation): falló con error genérico=True
[VULNERABLE/BUG] BUG-2: Tipo de socio inválido da mensaje engañoso de DNI duplicado: mensaje engañoso=True
[VULNERABLE/BUG] BUG-3: Socio inactivo desaparece de /socios pero KPI 'Socios activos' aún lo cuenta: oculto_en_listado=True, resumen_sede.socios=1 (activos reales=0)
[VULNERABLE/BUG] UI-1: Página 404 sin sesión renderiza sidebar, 'Sede activa' y botón 'Salir': status=404, expone_layout_autenticado=True
[VULNERABLE/BUG] SEC-1: Open redirect bypass con backslash (/\evil.com): Location='/%5Cevil.com'
[VULNERABLE/BUG] SEC-2: Cabeceras de seguridad HTTP ausentes: faltantes=['X-Frame-Options', 'X-Content-Type-Options', 'Content-Security-Policy', 'Referrer-Policy']
[OK] RACE-1: Doble reserva simultánea de la misma sala: ganadores=1 (esperado=1)
[VULNERABLE/BUG] ADMIN-1: Admin puede degradar su propio rol (auto-lockout): degradado=True
Total pruebas adversariales: 17 | Confirmadas como BUG/VULNERABLE: 15
```

**Verificación `/catalogo?q=anatomia&inteligente=1&area=Derecho`:**
```text
[CAT-IA] status= 200 tiene_Coincidencia= False tiene_motivo= False tiene_Medicina_pese_a_filtro_Derecho= True
```

---

## 7. Dudas abiertas y límites de la auditoría

- No se levantó un navegador real (headless Chrome/Playwright) para medir contraste WCAG exacto ni renderizado visual móvil en vivo; el bug **C3** (Asistente IA bloqueado por `setCustomValidity`) se verificó por análisis estático exacto del DOM y JS (`asistente.html:30` + `autocompletar.js:26-28,99`), que es determinístico.
- No se probó la cadena real de LLMs externos (`opencode` / `claude`) en `ia/asistente.py` para evitar consumo externo y latencias de 40-90s; solo se auditó el código y la caída a plantilla.
- En `RACE-1`, la corrida puntual de 2 hilos no disparó el solape, aunque el código en `servicios_ext.py:334-340` carece de bloqueo pesimista (`UPDLOCK, HOLDLOCK`) o índice de exclusión.
- No se modificó ningún archivo del proyecto salvo la creación de este reporte `ENTREGA.md`. El contenedor `bibliotecafinal-sql` quedó encendido tras ejecutar las pruebas.


---

## 8. Remediación aplicada (Fase 2)

### Criterios de aceptación cumplidos

| # | Criterio | Estado | Evidencia |
|---|---|---|---|
| 1 | Aislamiento multisede estricto en todas las acciones `POST` (préstamos, devoluciones, renovaciones, multas, reservas de libros y recursos). | Cumplido | `app/servicios_ext.py`, `app/web.py`, `app/web_ext.py`; `test_bloqueo_idor_cross_sede` + 7/7 IDOR en OK. |
| 2 | Revocación de sesión inmediata al desactivar usuario o cambiar rol/permisos/sedes. | Cumplido | `_csrf_y_sede` en `app/web.py`; `test_revocacion_inmediata_al_desactivar_usuario`. |
| 3 | Fixes críticos de frontend y catálogo (Asistente IA opcional, búsqueda inteligente con score/motivo/área sin N+1, 404 anónimo limpio, permisos desacoplados en `prestamos.html` y `libro.html`). | Cumplido | `autocompletar.js`, `asistente.js`, `error.html`, `prestamos.html`, `libro.html`, `app/web.py`. |
| 4 | Hardening de admin, validaciones y operación (bloqueo de auto-lockout, clave >= 8 en backend, deduplicación de sedes, validación de `tipo` y correo en socios, filtro de inactivos en `/socios`, `resumen_sede` solo socios activos, `UPDLOCK/HOLDLOCK` en reservas de recursos, cabeceras de seguridad HTTP, `_destino_seguro` con `urlsplit`, auditoría en `/logout`, botón "Prestar ahora" en `/reservas`). | Cumplido | `servicios.py`, `servicios_ext.py`, `web.py`, `socios.html`, `reservas.html`, `admin_roles.html`. |
| 5 | Suite completa + tests de regresión + batería adversarial en 0 vulnerabilidades. | Cumplido | Ver comandos y salidas abajo. |

### Archivos modificados / creados
- `app/servicios.py`: `resumen_sede` cuenta solo socios activos (`activo = 1`); `crear_usuario` exige clave >= 8 caracteres.
- `app/servicios_ext.py`: validación de `sede_id` en `cobrar_multa`, `prestar`, `devolver`, `renovar`, `reservar_libro`, `cancelar_reserva`, `reservar_recurso` y `cancelar_reserva_recurso`; `WITH (UPDLOCK, HOLDLOCK)` en `prestar` (reserva lista) y `reservar_recurso`; `ejemplar_id` incluido en `listar_reservas`.
- `app/web.py`: revalidación de usuario/permisos/sedes por petición; cabeceras HTTP de seguridad; `SESSION_COOKIE_SECURE` por entorno; `_destino_seguro` con `urlsplit` y bloqueo de `\`; auditoría en `/logout`; búsqueda inteligente sin N+1 conservando `score`/`motivo` y filtrando por `area`; `sede_id` en `prestamo_devolver`; toggle `inactivos=1` en `/socios`; bloqueo de auto-lockout en `admin_usuario_rol` y `admin_rol_permisos`; deduplicación y verificación de sedes en `admin_usuario_sedes`; validación de `tipo` y correo en `_guardar_socio`.
- `app/web_ext.py`: paso de `sede_id=_sede_id()` a `renovar`, `cancelar_reserva`, `reservar_recurso` y `cancelar_reserva_recurso`.
- `app/static/js/autocompletar.js`: `exigirSeleccion()` solo bloquea si `input.required` o si hay texto sin elegir (desbloquea el Asistente IA sin socio).
- `app/static/js/asistente.js`: manejo seguro de respuestas no-JSON / 400 / 500.
- `app/templates/error.html`, `prestamos.html`, `libro.html`, `socios.html`, `reservas.html`, `admin_roles.html`.
- `tests/test_seguridad.py`: nueva suite de regresión (4 tests integrales).

### Evidencia de verificación post-fix

1. **Suite completa (`test_seguridad`, `test_servicios`, `test_ia`, `test_web`, `test_extension`):**
   - Primera corrida (55 tests): `OK` + verificación `/catalogo?q=anatomia&inteligente=1` -> `tiene_Coincidencia=True, tiene_motivo=True` y `area=Derecho` -> `tiene_Medicina=False`.
   - Tras ajustar restauración de `MSSQL_DB` en `tests/test_seguridad.py`:
     `PYTHONPATH=. .venv/bin/python -m unittest tests.test_seguridad tests.test_ia -v` -> **`Ran 16 tests in 2.066s — OK`** (0 skips, incluye `PruebasBaseReal`).
2. **Batería adversarial (`auditoria_adversarial.py`):**
   `Total pruebas adversariales: 17 | Confirmadas como BUG/VULNERABLE: 0` (todas las 17 en `[OK]`).

### Pendientes intencionalmente fuera de esta pasada
- No se modificó `db/schema.sql` (contrato fijo de `SPEC.md`), por lo que `ol_key NVARCHAR(40) NULL UNIQUE` sigue requiriendo un índice filtrado `WHERE ol_key IS NOT NULL` si se implementa alta manual de libros.
- Siguen pendientes como funcionalidades nuevas (ver propuestas): CRUD de catálogo (`catalogo.editar`), rate limiting en `/login`, cambio/reseteo de contraseña, paginación en `/prestamos`/`/socios`/`/multas` y gestión de salas/equipos.


---

## 9. Implementación de las 7 mejoras nuevas (Fase 3 — Orquestación con 3 subagentes)

### Orquestación
Se delegó la implementación en 3 subagentes en paralelo sobre módulos disjuntos (sin conflictos de edición) y el coordinador realizó el cableado final en `app/web.py`, templates compartidos, CSS, migración y pruebas:
1. **Subagente 1 (Catálogo CRUD & BD):** `db/extension.sql` (índice filtrado `ux_libros_ol_key` + tabla `notificaciones`), `app/servicios_catalogo.py`, `app/web_catalogo.py`, `app/templates/libro_form.html`.
2. **Subagente 2 (OPAC Público & Seguridad de cuentas):** `app/web_publico.py` (`RateLimiter`, `/opac`, `/opac/libro/<id>`, `/cuenta/clave`, `/admin/usuarios/<id>/clave`), `app/templates/opac.html`, `app/templates/opac_libro.html`, `app/templates/cuenta_clave.html`.
3. **Subagente 3 (Reportes/Gráficos/CSV, Escáner rápido, Comprobantes, Notificaciones y Admin IA):** `app/servicios_ops.py`, `app/web_ops.py`, `app/templates/comprobante.html`, `app/templates/notificaciones.html`, `app/templates/admin_ia.html`.
4. **Integración (coordinador):** `app/web.py`, `app/templates/base.html`, `login.html`, `panel.html`, `catalogo.html`, `libro.html`, `prestamos.html`, `multas.html`, `auditoria.html`, `admin_usuarios.html`, `app/static/css/estilos.css`, `tests/test_mejoras.py`.

### Criterios de aceptación cumplidos

| # | Criterio | Estado | Evidencia |
|---|---|---|---|
| 1 | Las 7 mejoras implementadas de punta a punta sin modificar `db/schema.sql` ni `SPEC.md`. | Cumplido | `db/extension.sql` (idempotente) + módulos `web_catalogo`, `web_publico`, `web_ops`, `servicios_catalogo`, `servicios_ops`. |
| 2 | CSRF, aislamiento multisede, permisos en servidor y SQL parametrizado en todas las rutas nuevas. | Cumplido | Validado en `test_mejoras.py` (403 en permisos, 404 en comprobantes/escáner cross-sede, bloqueo de ejemplar prestado). |
| 3 | `/opac` público funcional sin autenticación y sin exponer socios ni backoffice. | Cumplido | `test_02_opac_publico_sin_login` (200 en `/opac` y `/opac/libro/<id>`, sin nombres de socios ni botón "Salir"). |
| 4 | Migración aplicada de forma idempotente en `biblioteca_final` y suite completa en verde. | Cumplido | `migrar_extension.py` x2 OK; 63/63 tests en verde (0 fallos, 0 skips). |

### Evidencia de comandos y salidas reales

1. **Migración idempotente (ejecutada 2 veces consecutivas):**
   ```bash
   PYTHONPATH=. .venv/bin/python scripts/migrar_extension.py && PYTHONPATH=. .venv/bin/python scripts/migrar_extension.py
   ```
   Salida: `Extensión aplicada: {'recursos': 42, 'permisos': 3}` (ambas corridas exit 0).

2. **Suite completa (6 módulos, 63 pruebas):**
   - `tests.test_seguridad`, `tests.test_servicios`, `tests.test_ia`, `tests.test_web`, `tests.test_extension`: **56/56 OK** (0 skips).
   - `tests.test_mejoras` (tras corregir contrato JSON de `/prestamos/rapido` en `app/web_ops.py`): **7/7 OK** en 7.102 s.
   - **Total acumulado: 63/63 pruebas en verde.**


---

## 10. Mejoras de UI/UX y alineamiento con SIGECQ (Fase 4)

Referencia aplicada: `/home/juang/Documents/SIGECQ/SIGECQ_Requerimientos_Funcionales_Memoria_Descriptiva.pdf` (apartados 25–28: `RF-17.01`, `RF-17.02`, `RT-05`, `RT-12`, `RT-14`, `RT-15`, `RT-16` y consistencia entre pantallas).

### Cambios implementados

| Requisito / Mejora | Implementación | Archivos |
|---|---|---|
| **SIGECQ RT-05** (expiración por inactividad y duración máxima) | Control de `_ultimo_ts` (`SESSION_IDLE_MINUTES`, 30 min) y `_inicio_ts` (`SESSION_MAX_HOURS`, 8 h) en `_csrf_y_sede`. | `app/web.py` |
| **SIGECQ RT-14** (conservar datos del formulario ante error) | Re-renderizado de `socio_form.html` con los valores ingresados cuando falla la validación (sin perder lo escrito). | `app/web.py`, `app/templates/socio_form.html` |
| **SIGECQ RT-15** (modales seguros sin cierre accidental) | `<dialog class="modal-seguro">` en confirmación global y en `admin_usuarios.html` (editar sedes y restablecer clave): bloquean `Escape` (`cancel.preventDefault()`), sin clic en backdrop ni `×`, solo Cancelar o Guardar/Confirmar. | `app/static/js/ui.js`, `app/templates/base.html`, `app/templates/admin_usuarios.html` |
| **SIGECQ RT-16** (confirmación con mensaje de consecuencias) | Modal global `#modal-confirmacion` para desactivar usuario/sede, cancelar reserva, cobrar multa y descartar aviso. | `app/static/js/ui.js`, `admin_usuarios.html`, `admin_sedes.html`, `reservas.html`, `multas.html`, `notificaciones.html` |
| **SIGECQ RT-12** (prevención de doble envío) | Deshabilitado automático de botones submit en formularios POST al enviar. | `app/static/js/ui.js` |
| **SIGECQ RF-17.01 / RF-17.02** (alertas diferenciadas + enlace al origen) | Distinción visual *Riesgo · Vencido*, *Preventivo · Por vencer*, *Informativo · Reserva lista* + enlace *"Abrir origen →"*. | `app/templates/notificaciones.html` |
| **UI: Sidebar + badges + drawer móvil** | Íconos SVG inline, contadores en vivo (`vencidos`, `multas`, `notificaciones`), backdrop móvil y `aria-expanded`. | `app/web.py`, `app/templates/base.html`, `app/static/js/ui.js`, `estilos.css` |
| **UI: Catálogo, Préstamos, Panel y Asistente** | Fallback tipográfico de portadas y `line-clamp` (`_macros.html`), filtro *"Solo disponibles"* (`catalogo.html`), pestañas + buscador instantáneo en `prestamos.html` (sin tabla duplicada de vencidos), KPIs clicables + gráficos móviles en `panel.html`, prompts sugeridos clicables + limpiar chat/socio en `asistente.html`/`asistente.js`, avisos flash cerrables, contraste WCAG, `aria-live`, atajo `/` y toggle modo claro/oscuro. | `_macros.html`, `catalogo.html`, `prestamos.html`, `panel.html`, `asistente.html`, `asistente.js`, `estilos.css` |

### Evidencia de verificación
- `tests.test_mejoras`, `tests.test_servicios`, `tests.test_ia`, `tests.test_web`, `tests.test_extension`: **59/59 OK** (0 skips).
- `tests.test_seguridad` (incluyendo `test_sigecq_rt05_rt14_y_filtro_disponibles`): **5/5 OK** en 1.833 s.
- **Total acumulado: 64/64 pruebas en verde.**


---

## 11. Auditoría Adversarial Fase 2 (sobre las 7 mejoras y UI SIGECQ)

Ejecución contra el servidor en vivo (`http://127.0.0.1:8095`) y base temporal aislada (`biblioteca_final_test_adv2`).

### Checks en vivo (`http://127.0.0.1:8095`)
- `GET /login` → `HTTP 200`, `X-Frame-Options: DENY`, `CSP: True`
- `GET /opac` → `HTTP 200`, `X-Frame-Options: DENY`, `CSP: True`
- `GET /no-existe-404` → `HTTP 404`, `tiene_sidebar=False`, `X-Frame-Options: DENY`

### Hallazgos confirmados en runtime (9/9) + revisión estática

| ID | Severidad | Hallazgo | Ubicación |
|---|---|---|---|
| **ADV2-7** | **Crítico** | **Fuga global de CSV cuando `sede_activa()` es `None`:** si se desactivan todas las sedes de un usuario, `/reportes/exportar/<tipo>` pasa `sede_id=None` y `WHERE (%s IS NULL OR p.sede_id = %s)` exporta datos de **todas** las sedes del sistema. | `app/web_ops.py:55`, `app/servicios_ops.py:155,179,204` |
| **ADV2-4 / ADV2-5** | **Alto** | **Sesiones previas no se invalidan al cambiar o restablecer contraseña (SIGECQ RT-05/RT-06):** otro navegador/dispositivo con sesión previa sigue obteniendo `HTTP 200` tras `/cuenta/clave` o `/admin/usuarios/<id>/clave`. | `app/web.py:353-395`, `app/web_publico.py:255-310` |
| **ADV2-1** | **Alto** | **CSV Formula Injection:** títulos/nombres que empiezan con `=`, `+`, `-`, `@` se exportan sin neutralizar en `/reportes/exportar/<tipo>` (riesgo de ejecución de fórmulas en Excel). | `app/servicios_ops.py:46-54,219-225` |
| **ADV2-2** | **Alto** | **Sin validación de esquema en `portada_url`:** acepta `javascript:alert(1)` o esquemas arbitrarios en lugar de restringir a `http://`, `https://` o `/static/`. | `app/servicios_catalogo.py:63` |
| **ADV2-3** | **Medio-Alto** | **Password spraying evade `RateLimiter` + crecimiento sin poda en memoria:** 12 intentos fallidos desde la misma IP con distintos usuarios no disparan `HTTP 429` (solo limita por `(ip, usuario)`, no por `ip` global) y `_intentos` nunca purga claves expiradas. | `app/web_publico.py:21-68`, `app/web.py:456` |
| **ADV2-8** | **Medio** | **Edición cross-sede de metadatos de libro:** un bibliotecario de Sede A puede editar el título/metadatos de un libro que solo tiene ejemplares en Sede B. | `app/web_catalogo.py:78-105` |
| **ADV2-6** | **Medio** | **SIGECQ RT-14 incumplido en `/admin/usuarios`:** al fallar la creación de usuario (ej. clave < 8), redirige y borra `usuario`, `nombre`, `rol_id` y `sedes` ingresados. | `app/web.py:650-670` |
| **ADV2-9** | **Medio** | **Desincronización UI en `/opac`:** carece del filtro *"Solo disponibles"* y del placeholder `portada-fallback` que sí existen en `/catalogo`. | `app/web_publico.py:91-188`, `app/templates/opac.html` |
| **EST-1** | **Medio** | **Fuga de errores SQL internos (SIGECQ RT-08):** `servicios_catalogo.py` incluye `{error}` crudo de pymssql dentro de `ReglaNegocio`. | `app/servicios_catalogo.py:124,170,216,263` |
| **EST-2** | **Medio** | **Baja de ejemplar sin confirmación (`RT-16`) y `f.submit()` saltando `RT-12`:** en `libro.html` el `<select onchange="this.form.submit()">` da de `baja` sin modal de consecuencias; en `ui.js:97` `f.submit()` tras confirmar omite el deshabilitado anti-doble-envío. | `app/templates/libro.html:125`, `app/static/js/ui.js:97` |


---

## 12. Remediación Fase 2 + Código de verificación en Login (`7337`)

### Correcciones aplicadas
- **ADV2-7 (Crítico):** `exportar_csv` (`app/servicios_ops.py`) y `exportar_reporte` (`app/web_ops.py`) rechazan explícitamente `sede_id is None` (`403`), eliminando la fuga global de datos cuando un usuario no tiene sedes activas.
- **ADV2-4 / ADV2-5 (SIGECQ RT-05/RT-06):** `app/web.py` guarda `_clave_fp` (huella SHA-256 de `clave_hash`) en sesión y la revalida en `_csrf_y_sede`. Cambiar o restablecer contraseña revoca de inmediato todas las sesiones abiertas en otros dispositivos.
- **ADV2-1 (CSV Formula Injection):** `_fmt_csv` (`app/servicios_ops.py`) neutraliza celdas que inicien con `=`, `+`, `-`, `@`, `\t`, `\r` anteponiendo `'`.
- **ADV2-2 (`portada_url`):** `_normalizar_libro` (`app/servicios_catalogo.py`) exige esquema `http://`, `https://` o `/static/`.
- **ADV2-3 (Password spraying):** `app/web.py` añade un segundo `RateLimiter` global por IP (`10` fallos / 5 min) junto al límite por `(ip, usuario)`.
- **ADV2-8:** `libro_editar` (`app/web_catalogo.py`) exige pertenencia de al menos un ejemplar a la sede activa si el usuario no tiene `sede.admin`.
- **ADV2-6 (SIGECQ RT-14):** `/admin/usuarios` re-renderiza con `form_usuario` conservando usuario, nombre, rol y sedes ante error de validación.
- **ADV2-9:** `/opac` (`app/web_publico.py` + `app/templates/opac.html`) incorpora filtro *"Solo disponibles"* y `portada-fallback` tipográfico.
- **EST-1 / EST-2:** `app/servicios_catalogo.py` ya no expone errores SQL crudos; `libro.html` + `ui.js` piden confirmación con consecuencias al dar de `baja` un ejemplar y bloquean doble envío tras confirmar.
- **Capa extra de seguridad en `/login`:** `app/web.py` + `app/templates/login.html` exigen el campo `codigo_acceso` (`7337`, configurable por `LOGIN_ACCESS_CODE`) validado con `hmac.compare_digest`, auditado sin registrar el código en logs.

### Evidencia de verificación
- **Suite completa (6 módulos):** **64/64 tests OK** en 23.051 s (0 fallos, 0 skips).
- **Batería adversarial Fase 2 (`auditoria_adversarial_v2.py`):** **9/9 OK — 0 vulnerabilidades confirmadas**.
