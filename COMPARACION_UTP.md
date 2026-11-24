# Comparación: Tu Biblioteca UTP (Koha) vs. Proyecto Local `biblioteca_final`

> **Fecha:** 2026-11-24 · **Fuente:** scrapeo web estático + lectura de SPEC.md y README.md del proyecto local.

---

## 1. Estructura del catálogo (campos de ficha)

| Campo (Koha) | Tipo | Presente en local? |
|---|---|---|
| Título / Subtítulo | Texto | ✅ (`titulo`, `subtitulo`) |
| Autores | Texto | ✅ (`autores`) |
| Año primera edición | Numérico | ✅ (`anio_primera_edicion`) |
| Editorial | Texto | ✅ (`editorial`) |
| ISBN | Texto | ✅ (`isbn`) |
| Idioma | Texto | ✅ (`idioma`) |
| Materias / Área | Texto/Área | ✅ (`materias`, `area`) |
| Páginas | Numérico | ✅ (`paginas`) |
| Portada | URL | ✅ (`portada_url`) |
| Ediciones | Numérico | ✅ (`ediciones`) |
| **Código de ejemplar** | Texto (copia física) | ✅ (`codigo_ejemplar`) |
| **Estado del ejemplar** | Disponible / Prestado | ✅ |
| **Sede del ejemplar** | Sede | ✅ |
| **Ejemplares por libro** | Lista de copias | ✅ |

> **Nota:** Los datos del proyecto local provienen de Open Library (scrapeado: `data/origen/libros.json`, 4371 títulos → ~7600 ejemplares).

---

## 2. Filtros de búsqueda y sedes

| Filtro (Koha OPAC) | Local |
|---|---|
| Búsqueda por texto (Título, Autor, ISBN, Materia) | ✅ `buscar_libros()` |
| Búsqueda semántica (IA, lenguaje natural) | ✅ `Recomendador.buscar()` |
| Filtro por Área académica | ✅ `area` |
| **Filtro por sede** (Lima Centro, Lima Norte, etc.) | ✅ `sede_id` |
| Estado del ejemplar (disponible/prestado) | ✅ |
| Paginación | ✅ |
| **Ordenar por** (relevancia, título, autor, año) | ✅ |
| **Filtro por carrera** | ✅ |

> **Sedes del real:** 17+ físicas (Lima Centro, Lima Norte, Lima Sur, Ate, SJL, Arequipa, Piura, Ica, Chimbote, Chiclayo, Huancayo, Trujillo, Escuela de Postgrado, Tacna, Pucallpa, Iquitos) + Biblioteca Virtual.
>
> **Sedes del local:** 3 (`Sede Lima Centro`, `Sede Lima Norte`, `Sede Arequipa`).

---

## 3. "Mi cuenta" (panel de usuario)

| Función (Koha) | Local |
|---|---|
| Login Microsoft SSO (Azure AD OpenID Connect) | ❌ (login con hash de clave `demo1234`) |
| Historial de búsqueda | ✅ (sección web) |
| Préstamos activos / Devoluciones | ✅ |
| Reservas (holds) / Préstamo / Devolución | ✅ |
| Renovaciones | ⚠️ (plazo fijo 7 d, sin renovación explícita) |
| Multas / Vencimientos | ⚠️ (resaltados, sin cobro) |
| **Listas públicas de lecturas** | ❌ (10 listas públicas: Humanidades, Enfermería, Nutrición, Obstetricia, etc.) |
| **Mis listas personales** (crear/editar) | ❌ |

---

## 4. Recursos virtuales (bases de datos)

| Recurso (Koha) | Ruta interna | Local |
|---|---|---|
| Bases de datos / Recursos virtuales | `TB-pages.pl?pg=PG_DATABASES` | ❌ (no hay sección) |
| Lectura recreativa | `TB-recreationalreadings.pl` | ❌ |
| Material de aprendizaje | `TB-pages.pl?pg=PG_LEARNING` | ❌ |
| eLibro (revistas digitales, requiere auth) | `/cgi-bin/koha/elibro.php` | ❌ |
| Mcgraw-Hill / Cengage | `mcgraw-hill-link`, `cengage-link` | ❌ |

> Koha integra **eLibro** (revistas) y editoriales Mcgraw-Hill / Cengage, cada una con autenticación por `cardnumber` + `categorycode`.

---

## 5. Reserva de salas grupales, tablets y PCs

| Aspecto (Koha) | Local |
|---|---|
| Enlace a `https://portal.utp.edu.pe/servicios/recursos` | ❌ |
| Login SSO Xpedition para reservar | ❌ |
| Gestión interna (Flask) | ❌ |
| **Repositorio institucional** (`repositorio.utp.edu.pe`) | ❌ |
| **Donación de recursos** (PDF) | ❌ |
| **Preguntas frecuentes** (`PG_QUESTIONS`) | ❌ |
| **Manuales de ayuda** (Genial.ly) | ❌ |
| **Normas de uso** (PDF) | ❌ |

> El "portal.utp.edu.pe/servicios/recursos" es una SPA React con Anubis (CAPTCHA-proof-of-work) y requiere login Xpedition; no se puede acceder sin un navegador real.

---

## 6. Resumen de funciones presentes en UTP que **NO** están en el proyecto local

| # | Función | Estado local |
|---|---|---|
| 1 | Microsoft SSO (Azure AD) | ❌ No implementado |
| 2 | 17+ sedes físicas | ❌ Solo 3 |
| 3 | Listas públicas de lecturas (10+ listas por materia) | ❌ No existe |
| 4 | Reservas de salas, tablets y PCs (vía portal.utp.edu.pe) | ❌ No implementado |
| 5 | Repositorio institucional (repositorio.utp.edu.pe) | ❌ No implementado |
| 6 | Donación de recursos (PDF descargable) | ❌ No implementado |
| 7 | Bases de datos / Recursos virtuales (eLibro, Mcgraw-Hill, Cengage) | ❌ No implementado |
| 8 | Lectura recreativa | ❌ No implementado |
| 9 | Material de aprendizaje | ❌ No implementado |
| 10 | FAQ (Preguntas frecuentes) | ❌ No implementado |
| 11 | Manuales de ayuda (Genial.ly) | ❌ No implementado |
| 12 | Normas de uso (PDF) | ❌ No implementado |
| 13 | Historial de búsqueda | ✅ Sí |
| 14 | Préstamos/Devoluciones | ✅ Sí |
| 15 | IA (búsqueda semántica, RAG, recomendador híbrido) | ✅ Sí (plus: UTP no tiene IA visible en el OPAC) |

---

## 7. Conclusión

El proyecto `biblioteca_final` cubre **el núcleo de gestión** (catálogo, sedes, préstamos, IA) con un diseño limpio de Flask + SQL Server, pero no implementa las **capas de servicio público** que tiene Koha en producción:

- **Autenticación** (Microsoft SSO vs. clave hash)
- **Espacio público** (listas, FAQ, normas, donación)
- **Servicios asociados** (reservas de sala/tablet/PC, repositorio, lectura recreativa, bases de datos)
- **Integraciones externas** (eLibro, Mcgraw-Hill, Cengage)

La IA del proyecto local es un diferenciador notable: el OPAC de Koha no muestra recomendaciones ni búsqueda semántica visible al usuario.
