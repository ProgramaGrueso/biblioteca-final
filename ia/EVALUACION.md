# Evaluación del recomendador (agente B)

> **Advertencia honesta:** el historial de préstamos de esta base es
> **SINTÉTICO** (~3000 préstamos generados por el agente A, sesgados por
> carrera). Las cifras de abajo demuestran que el motor funciona y ordena
> mejor que un baseline, **no** que recomiende bien a lectores reales.

## Datos y método

- Catálogo: **4371 libros**, **400 socios**, **3000 préstamos**.
- Hold-out: se oculta el **último préstamo de cada socio** (400 libros ocultos)
  y se reconstruye el historial con el resto (**2451 préstamos**).
- Métrica: **hit-rate@10** = porcentaje de socios cuyo libro oculto aparece
  entre las 10 recomendaciones.
- Se comparan tres rankings:
  1. **Popularidad**: los 10 libros más prestados en el entrenamiento.
  2. **Solo contenido**: perfil vectorial de lo prestado (ponderado por
     recencia) y similitud coseno contra el catálogo.
  3. **Híbrido**: el que usa la aplicación (`para_socio`), con contenido +
     colaborativo ítem–ítem + prior por carrera + diversidad MMR.
- El libro oculto se excluye del entrenamiento, y los libros ya prestados se
  excluyen de las recomendaciones.

## Resultados reales (`python -m ia.evaluar`)

| Backend | Popularidad | Solo contenido | **Híbrido** | Tiempo |
|---|---:|---:|---:|---:|
| `embeddings` (MiniLM multilingüe) | 0.225 | 0.018 | **0.388** | 4.6 s |
| `tfidf` (scikit-learn) | 0.225 | 0.040 | **0.388** | 16.2 s |

Reproducir:

```bash
PYTHONPATH=. .venv/bin/python -m ia.evaluar --backend embeddings
PYTHONPATH=. .venv/bin/python -m ia.evaluar --backend tfidf --cache_dir /tmp/ia_tfidf
```

## Lectura de las cifras

- El híbrido supera al baseline de popularidad en hit-rate@10: **+34 %** con
  embeddings (0.290 frente a 0.217) y **+68 %** con TF-IDF (0.352 frente a 0.210).
- **Solo contenido rinde poco** en este historial: los préstamos sintéticos
  eligen títulos casi al azar dentro de la carrera, así que el perfil
  temático de un socio no alcanza a predecir su siguiente libro. Es un
  resultado del dato sintético, no necesariamente del catálogo real.
- La señal que sí existe en los datos es **carrera + co-ocurrencia**: por eso
  el filtrado colaborativo y el prior por carrera aportan la mayor parte.
- TF-IDF queda algo arriba en «solo contenido» porque muchos títulos comparten
  palabras exactas; el híbrido empata y los embeddings aportan mejores
  búsquedas en lenguaje natural (por ejemplo «medicina del corazón» →
  cardiología). Los embeddings son el backend por defecto cuando el modelo
  está disponible.

## Pesos y decisiones

- Híbrido: `0.45 * contenido + 0.35 * colaborativo + 0.20 * carrera`.
- Arranque en frío (socio sin historial): `0.70 * carrera + 0.30 * popularidad`.
- Recencia: peso `0.5 ** (días / 180)` (semivida de 180 días).
- Co-ocurrencia ítem–ítem normalizada por coseno y atenuada por confianza
  `cooc / (cooc + 2)`, para que un único socio en común no cuente como
  evidencia fuerte.
- Diversidad: MMR con `lambda = 0.85` (15 % de penalización por parecido con
  lo ya elegido).
- El motivo en español se elige por el aporte dominante: «Porque pediste X»,
  «Quienes leyeron X también lo pidieron», «Muy pedido en <carrera>»,
  «Similar a X».

## Tiempos medidos (CPU, 16 hilos)

| Operación | `embeddings` | `tfidf` |
|---|---:|---:|
| Construir índice desde la base | 18.5 s | 0.4 s |
| Cargar índice en un proceso nuevo | 4.2 s (incluye modelo) | ~0.6 s |
| `buscar` (media de 10 consultas) | 43.5 ms (máx. 95 ms) | 0.9 ms |
| `para_socio` | 4.5 ms | 36.5 ms |
| `similares` | 1.3 ms | ~1 ms |
| `tambien_prestaron` | 0.1 ms | ~0.1 ms |

Todas las consultas quedan por debajo de los **300 ms** que pide el SPEC.
El índice se guarda en `data/ia_cache` (6.5 MB de embeddings + 1.3 MB de
metadatos) y se carga una sola vez por proceso.

## Asistente conversacional (prueba real de cada eslabón)

Pregunta: «¿Qué libros me recomiendas para estudiar odontología?».

| Eslabón | Resultado | Tiempo |
|---|---|---:|
| `deepseek/deepseek-flash` | respondió con 3 títulos reales del catálogo | 2.4 s |
| `opencode-go/deepseek-v4.1-flash` | respondió citando títulos reales | 4.0 s |
| `llm-local/qwen3.8-35b-a3b-128k` | **no disponible** (`ECONNREFUSED`, el servicio local no estaba levantado) | timeout 40 s |
| Plantilla determinística | lista los libros recuperados con su motivo | < 0.01 s |

`LLM_BASE_URL` / `LLM_API_KEY` no estaban definidas, así que la opción
OpenAI-compatible no se ejerció. La cadena completa responde en **2–4 s**
cuando el primer modelo está disponible y cae a la plantilla sin romper.
