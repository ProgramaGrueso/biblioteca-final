# Biblioteca Final · Sistema de gestión de biblioteca universitaria con IA

Sistema web para una biblioteca universitaria **multisede**: catálogo de ~4 400 títulos (7 600 ejemplares) de todas las
carreras, socios, préstamos y devoluciones, con **roles y permisos**, **sedes**, **auditoría** y un módulo de
**inteligencia artificial** que busca y recomienda libros. Todo en Python.

## Qué hace

| Módulo | Descripción |
|---|---|
| Acceso | Login con clave cifrada (hash), sesión, CSRF en todos los formularios, permisos verificados en el servidor. |
| Sedes y roles | 3 sedes (Lima Centro, Lima Norte, Arequipa). Cada usuario ve solo las sedes que se le asignan. 5 roles del sistema (Administrador, Encargado de sede, Bibliotecario, Consulta y Lector) más los que cree el administrador, con una matriz de permisos editable. |
| Catálogo | Búsqueda por texto con autocompletado, filtro por área académica, paginación, ficha del libro con ejemplares por sede. Los **libros digitales** (con `url_digital`) forman la Biblioteca Virtual: se ven en todas las sedes con el enlace «Abrir en línea» y no se prestan ni se reservan. |
| Préstamos | Registro por código de ejemplar, tope de 3 préstamos por socio, plazo de 7 días, vencidos resaltados, devolución. Las reglas críticas viven en procedimientos almacenados de SQL Server con bloqueo, así dos bibliotecarios no pueden prestar el mismo ejemplar a la vez. |
| Socios | Alta y edición, ficha con historial y recomendaciones personalizadas. |
| Auditoría | Cada login (también los fallidos), préstamo, devolución, cambio de usuarios, roles y sedes, exportación y acceso denegado queda registrado con usuario, sede, IP y navegador. La tabla es de solo inserción (un disparador de SQL Server rechaza `UPDATE` y `DELETE`) y la fila se escribe en la misma transacción que la acción: si no se puede auditar, la acción no ocurre. Las cuentas nunca se borran, para conservar la atribución. |
| Reservas de libros | Cola por libro y sede (máx. 2 por socio). Al devolver un ejemplar se aparta 3 días para el primero de la cola; si no lo retira, pasa al siguiente. |
| Renovaciones y multas | Una renovación de 7 días por préstamo (no si está vencido o hay cola). Multa de S/ 1 por día de atraso; con multas pendientes no se prestan más libros. |
| Salas y equipos | Reserva de salas grupales (hasta 2 h), tablets (4 h al día) y computadoras (2 h al día), de 8:00 a 21:00, sin solapes. |
| Servicios | Biblioteca virtual (enlaces a libros electrónicos, revistas y repositorios), listas de lectura por área y preguntas frecuentes. |
| Exportar a Excel | `scripts/exportar_excel.py` (usa **pandas** y openpyxl) genera un libro con una hoja por tabla; omite la auditoría y las contraseñas cifradas para poder compartirlo. |
| Autocompletado | Al escribir (por ejemplo «j») se sugieren socios, libros del catálogo o usuarios (administrador) cuyo nombre, título o palabra empieza así, sin importar tildes ni mayúsculas. |
| **IA** | Búsqueda en lenguaje natural, libros similares, «también lo prestaron», recomendaciones por socio y un asistente conversacional. |

## La parte de IA

- **Búsqueda inteligente (semántica):** cada libro (título, autores, materias, área) se convierte en un vector con un modelo de
  embeddings multilingüe (`paraphrase-multilingual-MiniLM-L12-v2`, corre en CPU, sin internet tras la primera descarga). Una consulta como
  «medicina del corazón» encuentra libros de cardiología aunque no compartan palabras. Respaldo automático con TF-IDF.
- **Recomendador híbrido por socio:** combina tres señales: contenido (parecido con lo que el socio ya pidió, con más peso a lo reciente),
  filtrado colaborativo (libros que piden juntos otros socios) y la carrera (qué piden los de su misma carrera, útil cuando no hay historial).
  Excluye lo ya prestado, evita repetir temas (MMR) y explica el motivo («Porque pediste X», «Muy pedido en Odontología»).
- **Asistente conversacional (RAG):** primero recupera libros del catálogo y luego un modelo de lenguaje redacta la respuesta usando solo esos
  libros. Cadena de modelos con respaldo automático: `deepseek/deepseek-flash` → `opencode-go/deepseek-v4.1-flash` → modelo local → plantilla
  sin IA que nunca falla. El campo `modelo` de cada respuesta indica cuál contestó.
- **Evaluación:** `ia/EVALUACION.md` (hit-rate@10 frente a un baseline de popularidad).

> **Aviso:** los socios y el historial de préstamos son **datos de demostración sintéticos**. Las cifras de la evaluación prueban que el
> motor funciona y supera al baseline, no que recomiende bien a lectores reales. El catálogo sí es real (Open Library).

## Cómo ejecutarlo

Requisitos: Linux o Windows con Python 3.11+, Docker y conexión a internet la primera vez (modelo de embeddings y imagen de SQL Server).

```bash
# 1. Entorno
python -m venv .venv && .venv/bin/pip install -r requirements.txt pymssql

# 2. Archivo .env con los datos de SQL Server (no se sube al repositorio)
#    MSSQL_HOST=127.0.0.1  MSSQL_PORT=1433  MSSQL_USER=sa  MSSQL_PASSWORD=<tu clave>  MSSQL_DB=biblioteca_final

# 3. SQL Server en Docker (usa la misma clave del .env)
docker run -d --name bibliotecafinal-sql -p 127.0.0.1:1433:1433 -e ACCEPT_EULA=Y \
  -e MSSQL_PID=Developer -e MSSQL_SA_PASSWORD='<tu clave>' mcr.microsoft.com/mssql/server:2022-latest

# 4. Base de datos y datos de demostración
PYTHONPATH=. .venv/bin/python scripts/construir_bd.py
PYTHONPATH=. .venv/bin/python scripts/datos_demo.py
# Si ya tienes una base creada antes de esta versión, aplica las tablas nuevas sin borrar nada:
PYTHONPATH=. .venv/bin/python scripts/migrar_extension.py
# Biblioteca Virtual: carga 10 textos abiertos de OpenStax como libros digitales (idempotente)
PYTHONPATH=. .venv/bin/python scripts/cargar_digitales.py
# Opcional: exportar la base a Excel (una hoja por tabla)
PYTHONPATH=. .venv/bin/python scripts/exportar_excel.py --salida base_de_datos_biblioteca.xlsx

# 5. Índice de IA (la primera vez descarga el modelo, ~20 s de cálculo)
PYTHONPATH=. .venv/bin/python -m ia.recomendador construir

# 6. Aplicación
PYTHONPATH=. .venv/bin/python -m app.web --port 8095      # http://127.0.0.1:8095
```

Si el contenedor ya existe: `docker start bibliotecafinal-sql` o el atajo `scripts/iniciar.sh`.

**Roles y cuentas de prueba** (clave `demo1234` y el código de verificación del login; `PYTHONPATH=. .venv/bin/python scripts/migrar_acceso.py --cuentas` las crea o repara sin tocar las claves ya cambiadas):

| Rol | Cuentas | Qué ve y qué hace |
|---|---|---|
| Administrador | `admin` | Todo: usuarios, roles, sedes, auditoría, morosos y multas de todas las sedes. |
| Encargado de sede | `encargado_centro`, `encargado_norte`, `encargado_aqp` | Opera su sede y es el único, con el administrador, que ve morosos, vencidos, multas y avisos de cobranza. |
| Bibliotecario | `biblio_centro`, `biblio_norte` | Mostrador: catálogo, préstamos, devoluciones, socios y reservas. No ve morosos ni multas. |
| Consulta | `consulta` | Catálogo, estadísticas generales y asistente de IA. Sin datos de socios ni préstamos. |
| Lector | `lector_centro`, `lector_norte`, `lector_aqp` | Portal «Mi cuenta»: sus datos, sus préstamos, reservas y multas; pide libros (se le aparta un ejemplar o entra a la cola) y renueva. Solo ve lo suyo. |

Los roles se editan en *Roles y permisos* (alta con código único ROL_XX, edición de código, nombre y descripción, y cambio de permisos). El administrador tiene CRUD completo: busca usuarios por texto, rol, sede y estado; crea, edita e inactiva/reactiva. Las cuentas nunca se borran (se inactivan, A/I) para que la auditoría siempre pueda atribuir cada acción; solo se eliminan roles propios sin cuentas; los 5 roles del sistema siempre están activos y no cambian de código ni de nombre y las cuentas en *Usuarios* (alta, editar, restablecer clave y desactivar). Una cuenta de lector se liga a un socio y toma su sede. El permiso `moroso.ver` controla la mora y `mi.cuenta` el portal del lector. Toda la información del socio se filtra en el servidor, no solo en la pantalla.

## Pruebas

```bash
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests      # 91 pruebas
```

Las pruebas usan bases temporales y no tocan la base principal. Incluyen una prueba de concurrencia real (dos hilos prestando el mismo ejemplar: solo uno gana).

## Estructura

```
app/web.py            rutas Flask, sesión, CSRF, permisos
app/servicios.py      reglas de negocio (invocan los procedimientos almacenados)
app/db.py, config.py  conexión a SQL Server (datos desde .env)
app/templates, static pantallas y estilos
db/schema.sql         tablas · db/procedimientos.sql: usp_Prestamo_Registrar / usp_Prestamo_Devolver
ia/recomendador.py    búsqueda semántica, similares, colaborativo y recomendación híbrida
ia/asistente.py       asistente RAG con cadena de modelos
scripts/              construir_bd.py (esquema + catálogo + socios), datos_demo.py (historial sintético)
data/origen/          catálogo scrapeado de Open Library (libros.json)
SPEC.md               especificación y contratos entre módulos
```

## Tecnologías

Python · Flask · SQL Server 2022 (Docker) con pymssql · NumPy · pandas · scikit-learn · sentence-transformers · opencode (acceso a modelos de lenguaje).
