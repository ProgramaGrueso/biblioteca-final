"""Recomendador de libros para Biblioteca Final (agente B).

Dos formas de medir "parecido":
  * ``embeddings``: vectores semánticos multilingües (sentence-transformers).
  * ``tfidf``: bolsa de palabras (scikit-learn), respaldo si el modelo no
    se puede descargar o cargar.

La recomendación personalizada es híbrida:
  contenido (lo que el socio ya pidió) + filtrado colaborativo ítem-ítem
  (co-ocurrencia de préstamos) + popularidad por carrera, con diversidad
  ligera (MMR). Todo se explica en el campo ``motivo``.

El catálogo y el historial viven en SQL Server y se leen con ``app.db``.
El índice se guarda en ``data/ia_cache`` y se carga una sola vez por proceso.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import pickle
import re
import sqlite3
import sys
import unicodedata

import numpy as np

CACHE_POR_DEFECTO = "data/ia_cache"
MODELO_EMBEDDINGS = "paraphrase-multilingual-MiniLM-L12-v2"

# Pesos de la recomendación híbrida (se renormalizan si falta una señal).
PESO_CONTENIDO = 0.45
PESO_COLABORATIVO = 0.35
PESO_CARRERA = 0.20
# Arranque en frío (socio sin historial): manda la carrera y la popularidad.
PESO_CARRERA_FRIO = 0.70
PESO_POPULARIDAD_FRIO = 0.30
# Diversidad MMR: 1.0 = solo relevancia, valores menores mezclan temas.
LAMBDA_MMR = 0.85
# Semivida (días) del peso por recencia de los préstamos.
SEMIVIDA_DIAS = 180.0

# Palabras que no aportan al vector de una pregunta conversacional.
# Se quitan solo en el backend de embeddings; TF-IDF ya las pondera por IDF.
_PALABRAS_VACIAS = {
    "libro", "libros", "recomiendas", "recomiendame", "recomienda", "sugiere",
    "sugiereme", "busco", "buscar", "necesito", "quiero", "dame", "muestrame",
    "estudiar", "estudio", "aprender", "sobre", "para", "de", "del", "la", "el",
    "los", "las", "un", "una", "unos", "unas", "que", "cual", "cuales", "como",
    "me", "mi", "mis", "te", "tu", "tus", "se", "en", "con", "por", "al", "y",
    "o", "a", "es", "son", "hay", "tengo", "puedes", "podrias", "algo", "algun",
}


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def _normalizar_texto(texto):
    """Minúsculas y sin tildes, para comparar títulos en los motivos."""
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", str(texto))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(texto.lower().split())


def _texto_libro(fila):
    """Texto que representa al libro: título + subtítulo + autores + materias + área."""
    partes = [
        fila.get("titulo"),
        fila.get("subtitulo"),
        fila.get("autores"),
        fila.get("materias"),
        fila.get("area"),
    ]
    return " . ".join(str(p).strip() for p in partes if p and str(p).strip())


def _consulta_semantica(texto):
    """Reduce la pregunta a sus palabras con contenido antes de vectorizarla."""
    palabras = re.findall(r"[^\W\d_]+", texto or "", flags=re.UNICODE)
    utiles = [p for p in palabras
              if len(p) > 2 and _normalizar_texto(p) not in _PALABRAS_VACIAS]
    return " ".join(utiles) if utiles else (texto or "")


def _a_fecha(valor):
    """Convierte date/datetime/str a ``date`` (o None)."""
    if valor is None:
        return None
    if isinstance(valor, _dt.datetime):
        return valor.date()
    if isinstance(valor, _dt.date):
        return valor
    try:
        return _dt.date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None


def _pesos_recencia(fechas):
    """Peso 1.0 para el préstamo más reciente y decae con semivida de 180 días."""
    validas = [f for f in fechas if f is not None]
    if not validas:
        return np.zeros(len(fechas), dtype=np.float32)
    referencia = max(validas)
    pesos = np.zeros(len(fechas), dtype=np.float32)
    for i, fecha in enumerate(fechas):
        if fecha is not None:
            dias = (referencia - fecha).days
            pesos[i] = 0.5 ** (max(dias, 0) / SEMIVIDA_DIAS)
    return pesos


def _normalizar_filas(matriz):
    """Normaliza cada fila a norma 1 (coseno). Acepta matrices dispersas."""
    from sklearn.preprocessing import normalize

    return normalize(matriz, norm="l2", copy=False)


def _normalizar_01(scores):
    """Lleva un vector de puntajes a [0, 1] para la salida del contrato."""
    scores = np.asarray(scores, dtype=np.float32)
    if scores.size == 0:
        return scores
    tope = float(scores.max())
    if tope <= 0:
        return np.zeros_like(scores)
    return np.clip(scores / tope, 0.0, 1.0)


# ---------------------------------------------------------------------------
# Lectura de datos (SQL Server en producción, SQLite en las pruebas)
# ---------------------------------------------------------------------------
def _es_sqlite(db_path):
    return bool(db_path) and str(db_path).endswith(".db") and os.path.exists(str(db_path))


def _leer_sqlite(ruta):
    con = sqlite3.connect(str(ruta))
    con.row_factory = sqlite3.Row
    try:
        libros = [dict(f) for f in con.execute(
            "SELECT id, titulo, subtitulo, autores, materias, area FROM libros")]
        ejemplares = [dict(f) for f in con.execute(
            "SELECT libro_id, sede_id FROM ejemplares WHERE estado <> 'baja'")]
        socios = [dict(f) for f in con.execute(
            "SELECT id, carrera, sede_id FROM socios")]
        prestamos = [dict(f) for f in con.execute(
            "SELECT p.socio_id, e.libro_id, p.fecha_prestamo "
            "FROM prestamos p JOIN ejemplares e ON e.id = p.ejemplar_id")]
    finally:
        con.close()
    return libros, ejemplares, socios, prestamos


def _leer_sql_server():
    from app import db as appdb  # se importa aquí para no exigir la base en pruebas

    con = appdb.conectar()
    try:
        libros = appdb.consultar(
            con, "SELECT id, titulo, subtitulo, autores, materias, area FROM libros")
        ejemplares = appdb.consultar(
            con, "SELECT libro_id, sede_id FROM ejemplares WHERE estado <> 'baja'")
        socios = appdb.consultar(
            con, "SELECT id, carrera, sede_id FROM socios")
        prestamos = appdb.consultar(
            con,
            "SELECT p.socio_id, e.libro_id, p.fecha_prestamo "
            "FROM prestamos p JOIN ejemplares e ON e.id = p.ejemplar_id")
    finally:
        con.close()
    return libros, ejemplares, socios, prestamos


def _leer_respaldo_json():
    """Catálogo de origen sin base: permite construir el índice antes de que A siembre la BD."""
    ruta = "data/origen/libros.json"
    if not os.path.exists(ruta):
        raise RuntimeError(
            "No hay base de datos disponible y tampoco %s para construir el índice." % ruta)
    with open(ruta, encoding="utf-8") as fh:
        crudos = json.load(fh)
    libros = []
    for i, fila in enumerate(crudos, start=1):
        area = fila.get("area") or fila.get("materia_busqueda") or ""
        libros.append({
            "id": i,
            "titulo": fila.get("titulo") or "Sin título",
            "subtitulo": fila.get("subtitulo"),
            "autores": fila.get("autores"),
            # En el respaldo el área se aproxima con la materia buscada.
            "materias": fila.get("materias"),
            "area": str(area).strip().capitalize() or None,
        })
    print("[ia] Aviso: sin base de datos; uso %s (sin sedes ni historial)." % ruta,
          file=sys.stderr)
    return libros, [], [], []


def _cargar_filas(db_path):
    """Devuelve (libros, ejemplares, socios, prestamos) de la fuente disponible."""
    if _es_sqlite(db_path):
        return _leer_sqlite(db_path)
    try:
        return _leer_sql_server()
    except Exception as exc:  # base aún no sembrada por el agente A
        if os.environ.get("IA_PERMITIR_RESPALDO") == "1":
            print("[ia] SQL Server no responde (%s); uso el catálogo de respaldo." % exc,
                  file=sys.stderr)
            return _leer_respaldo_json()
        raise RuntimeError(
            "No pude leer la base de datos (¿está corriendo el contenedor y existe "
            "biblioteca_final?). Detalle: %s" % exc) from exc


# ---------------------------------------------------------------------------
# Recomendador
# ---------------------------------------------------------------------------
class Recomendador:
    """Recomendador híbrido con backend ``embeddings`` o ``tfidf``.

    ``db_path`` se conserva por contrato. Si apunta a un ``.db`` se usa SQLite
    (pruebas); en cualquier otro caso se lee SQL Server con ``app.db``.
    """

    _POR_PROCESO = {}  # índices ya cargados: (cache, db, backend) -> estado

    def __init__(self, db_path="data/biblioteca.db", backend="auto", cache_dir=CACHE_POR_DEFECTO):
        self.db_path = db_path
        self.cache_dir = str(cache_dir)
        self.backend = None
        self._estado = None
        clave = (os.path.abspath(self.cache_dir), os.path.abspath(str(db_path)), backend)
        if clave in self._POR_PROCESO:
            self._estado = self._POR_PROCESO[clave]
            self.backend = self._estado["backend"]
            return
        self._cargar_o_construir(backend)
        self._POR_PROCESO[clave] = self._estado

    # -- construcción / carga ------------------------------------------------
    def _rutas(self):
        base = self.cache_dir
        return {
            "meta": os.path.join(base, "indice_meta.json"),
            "tfidf": os.path.join(base, "indice_tfidf.pkl"),
            "emb": os.path.join(base, "indice_embeddings.npy"),
        }

    def _cargar_o_construir(self, backend):
        rutas = self._rutas()
        if backend == "auto":
            if os.path.exists(rutas["meta"]):
                with open(rutas["meta"], encoding="utf-8") as fh:
                    meta = json.load(fh)
                guardado = meta.get("backend")
                if guardado == "embeddings" and os.path.exists(rutas["emb"]):
                    self._cargar("embeddings")
                    return
                if guardado == "tfidf" and os.path.exists(rutas["tfidf"]):
                    self._cargar("tfidf")
                    return
            self.construir("auto")
            return
        if backend in ("embeddings", "tfidf"):
            self._cargar(backend)  # si falta caché, _cargar llama a construir
            return
        raise ValueError("backend debe ser 'auto', 'embeddings' o 'tfidf'")

    def _cargar(self, backend):
        rutas = self._rutas()
        meta_ok = os.path.exists(rutas["meta"])
        if backend == "embeddings":
            if meta_ok and os.path.exists(rutas["emb"]):
                with open(rutas["meta"], encoding="utf-8") as fh:
                    meta = json.load(fh)
                try:
                    modelo = self._cargar_modelo()
                except Exception as exc:  # sin modelo local no se pueden vectorizar consultas
                    print("[ia] Embeddings no disponibles al cargar (%s); construyo TF-IDF."
                          % exc, file=sys.stderr)
                    self.construir("tfidf")
                    return
                self._estado = self._armar_estado(meta, backend, np.load(rutas["emb"]),
                                                  modelo=modelo)
                self.backend = "embeddings"
                return
            self.construir("embeddings")
            return
        if meta_ok and os.path.exists(rutas["tfidf"]):
            with open(rutas["meta"], encoding="utf-8") as fh:
                meta = json.load(fh)
            with open(rutas["tfidf"], "rb") as fh:
                vectorizador, matriz = pickle.load(fh)
            self._estado = self._armar_estado(meta, backend, matriz,
                                              vectorizador=vectorizador)
            self.backend = "tfidf"
            return
        self.construir("tfidf")

    def construir(self, backend=None):
        """(Re)calcula el índice de contenido y el historial, y los guarda."""
        backend = backend or self.backend or "auto"
        os.makedirs(self.cache_dir, exist_ok=True)
        libros, ejemplares, socios, prestamos = _cargar_filas(self.db_path)

        if not libros:
            raise RuntimeError("El catálogo está vacío: no hay nada que indexar.")

        # Sedes con al menos un ejemplar de cada libro (para filtrar por sede).
        sedes_por_libro = {}
        for fila in ejemplares:
            sedes_por_libro.setdefault(int(fila["libro_id"]), set()).add(int(fila["sede_id"]))

        registros = []
        for fila in libros:
            texto = _texto_libro(fila)
            registros.append({
                "id": int(fila["id"]),
                "titulo": (fila.get("titulo") or "Sin título").strip(),
                "autores": (fila.get("autores") or "").strip(),
                "area": (fila.get("area") or "").strip(),
                "texto": texto,
                "sedes": sorted(sedes_por_libro.get(int(fila["id"]), ())),
            })

        usados = "tfidf"
        vectorizador = None
        matriz = None
        modelo = None
        if backend in ("auto", "embeddings"):
            try:
                modelo = self._cargar_modelo()
                matriz = self._matriz_embeddings([r["texto"] for r in registros], modelo)
                usados = "embeddings"
            except Exception as exc:
                print("[ia] Embeddings no disponibles (%s); uso TF-IDF." % exc,
                      file=sys.stderr)

        if usados == "tfidf":
            from sklearn.feature_extraction.text import TfidfVectorizer

            vectorizador = TfidfVectorizer(
                lowercase=True, strip_accents="unicode", ngram_range=(1, 2),
                min_df=1, sublinear_tf=True, max_features=200000,
            )
            matriz = vectorizador.fit_transform([r["texto"] for r in registros])
            matriz = _normalizar_filas(matriz)

        meta = {
            "backend": usados,
            "modelo": MODELO_EMBEDDINGS if usados == "embeddings" else "tfidf",
            "creado": _dt.datetime.now().isoformat(timespec="seconds"),
            "libros": registros,
            "socios": [{"id": int(s["id"]), "carrera": (s.get("carrera") or "").strip()}
                       for s in socios],
            "prestamos": [[int(p["socio_id"]), int(p["libro_id"]),
                           str(_a_fecha(p.get("fecha_prestamo")) or "")]
                          for p in prestamos],
        }
        rutas = self._rutas()
        with open(rutas["meta"], "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False)
        if usados == "embeddings":
            np.save(rutas["emb"], matriz)
            if os.path.exists(rutas["tfidf"]):
                os.remove(rutas["tfidf"])
        else:
            with open(rutas["tfidf"], "wb") as fh:
                pickle.dump((vectorizador, matriz), fh, protocol=4)
            if os.path.exists(rutas["emb"]):
                os.remove(rutas["emb"])

        self._estado = self._armar_estado(meta, usados, matriz,
                                          vectorizador=vectorizador, modelo=modelo)
        self.backend = usados
        return self

    @staticmethod
    def _cargar_modelo():
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(MODELO_EMBEDDINGS, device="cpu")

    def _matriz_embeddings(self, textos, modelo=None):
        modelo = modelo or self._cargar_modelo()
        matriz = modelo.encode(textos, batch_size=64, show_progress_bar=False,
                               normalize_embeddings=True, convert_to_numpy=True)
        return np.asarray(matriz, dtype=np.float32)

    def _armar_estado(self, meta, backend, matriz, vectorizador=None, modelo=None):
        """Prepara estructuras de consulta (historial, co-ocurrencia y popularidad)."""
        libros = meta["libros"]
        pos = {libro["id"]: i for i, libro in enumerate(libros)}
        n = len(libros)

        socios = {int(s["id"]): s for s in meta.get("socios", [])}
        prestamos = []
        fechas = []
        for socio_id, libro_id, fecha in meta.get("prestamos", []):
            if int(libro_id) not in pos:
                continue
            prestamos.append((int(socio_id), int(libro_id)))
            fechas.append(_a_fecha(fecha) if fecha else None)
        pesos = _pesos_recencia(fechas)

        # Matriz socio x libro con el peso de recencia acumulado.
        filas, cols, vals = [], [], []
        acumulado = {}
        for (socio_id, libro_id), peso in zip(prestamos, pesos):
            clave = (socio_id, libro_id)
            acumulado[clave] = acumulado.get(clave, 0.0) + float(peso)
        for (socio_id, libro_id), peso in acumulado.items():
            filas.append(socio_id)
            cols.append(pos[libro_id])
            vals.append(peso)
        matriz_socios = None
        if filas:
            from scipy.sparse import csr_matrix

            socios_orden = {s: i for i, s in enumerate(sorted({f for f, _ in acumulado}))}
            filas = [socios_orden[f] for f in filas]
            matriz_socios = csr_matrix((vals, (filas, cols)), shape=(len(socios_orden), n),
                                        dtype=np.float32)

        # Co-ocurrencia ítem-ítem normalizada (coseno): base del filtrado colaborativo.
        item_sim = None
        if matriz_socios is not None:
            from scipy.sparse import diags

            coocurrencia = matriz_socios.T @ matriz_socios
            item_sim = coocurrencia.astype(np.float32)
            norma = np.sqrt(np.asarray(item_sim.diagonal(), dtype=np.float32))
            inv = np.divide(1.0, norma, out=np.zeros_like(norma), where=norma > 0)
            item_sim = diags(inv) @ item_sim @ diags(inv)
            # Confianza: un solo socio en común no basta. cooc/(cooc+2) baja el peso
            # de las coincidencias aisladas y deja subir las repetidas.
            confianza = coocurrencia.astype(np.float32).copy()
            confianza.data = confianza.data / (confianza.data + 2.0)
            item_sim = item_sim.multiply(confianza)
            item_sim.setdiag(0)
            item_sim.eliminate_zeros()
            item_sim = item_sim.tocsr()

        # Popularidad global y por carrera (con recencia).
        pop_global = np.zeros(n, dtype=np.float32)
        pop_carrera = {}
        for (socio_id, libro_id), peso in zip(prestamos, pesos):
            idx = pos[libro_id]
            pop_global[idx] += peso
            carrera = socios.get(socio_id, {}).get("carrera") or ""
            if carrera:
                pop_carrera.setdefault(carrera, np.zeros(n, dtype=np.float32))[idx] += peso
        if pop_global.max() > 0:
            pop_global /= float(pop_global.max())
        for carrera, vector in pop_carrera.items():
            if vector.max() > 0:
                pop_carrera[carrera] = vector / float(vector.max())

        # Préstamos por socio (para excluir lo ya leído) y peso de cada lectura.
        por_socio = {}
        pesos_socio = {}
        for (socio_id, libro_id), peso in zip(prestamos, pesos):
            por_socio.setdefault(socio_id, []).append(libro_id)
            lecturas = pesos_socio.setdefault(socio_id, {})
            lecturas[libro_id] = max(lecturas.get(libro_id, 0.0), float(peso))
        # Se normaliza por socio: su lectura más reciente pesa 1.
        for socio_id, lecturas in pesos_socio.items():
            tope = max(lecturas.values()) if lecturas else 0.0
            if tope > 0:
                pesos_socio[socio_id] = {k: v / tope for k, v in lecturas.items()}

        return {
            "backend": backend,
            "libros": libros,
            "pos": pos,
            "matriz": matriz,
            "vectorizador": vectorizador,
            "modelo": modelo,
            "item_sim": item_sim,
            "pop_global": pop_global,
            "pop_carrera": pop_carrera,
            "por_socio": por_socio,
            "pesos_socio": pesos_socio,
            "carrera_socio": {sid: s.get("carrera") or "" for sid, s in socios.items()},
            "n": n,
        }

    # -- consultas -----------------------------------------------------------
    def _vector_texto(self, texto):
        """Vector de consulta con el mismo espacio del índice."""
        estado = self._estado
        if self.backend == "embeddings":
            consulta = _consulta_semantica(texto)
            vector = estado["modelo"].encode([consulta], normalize_embeddings=True,
                                             convert_to_numpy=True, show_progress_bar=False)
            return np.asarray(vector[0], dtype=np.float32)
        return estado["vectorizador"].transform([texto])

    def _similitud_texto(self, texto):
        """Similitud coseno de la consulta contra todos los libros."""
        estado = self._estado
        if self.backend == "embeddings":
            return estado["matriz"] @ self._vector_texto(texto)
        vector = self._vector_texto(texto)
        return np.asarray((estado["matriz"] @ vector.T).todense()).ravel()

    def _resultado(self, idx, score, motivo):
        libro = self._estado["libros"][int(idx)]
        return {
            "libro_id": libro["id"],
            "titulo": libro["titulo"],
            "autores": libro["autores"],
            "score": round(float(score), 4),
            "motivo": motivo,
        }

    def buscar(self, texto, k=10, sede_id=None):
        """Búsqueda semántica en lenguaje natural."""
        texto = (texto or "").strip()
        if not texto:
            return []
        estado = self._estado
        scores = self._similitud_texto(texto)

        candidatos = np.arange(estado["n"])
        if sede_id is not None:
            sede_id = int(sede_id)
            candidatos = np.array(
                [i for i, libro in enumerate(estado["libros"])
                 if sede_id in libro["sedes"]], dtype=int)
            if candidatos.size == 0:
                return []
        orden = candidatos[np.argsort(scores[candidatos])[::-1][:max(int(k), 1)]]
        normalizados = _normalizar_01(scores)
        salida = []
        for idx in orden:
            if scores[idx] <= 0:
                continue
            salida.append(self._resultado(idx, normalizados[idx],
                                          "Coincide con tu búsqueda"))
        return salida

    def similares(self, libro_id, k=8):
        """Libros parecidos por contenido (sin el propio libro)."""
        estado = self._estado
        idx = estado["pos"].get(int(libro_id))
        if idx is None:
            return []
        scores = np.asarray((estado["matriz"] @ estado["matriz"][idx].T).todense()).ravel() \
            if self.backend == "tfidf" else estado["matriz"] @ estado["matriz"][idx]
        scores = np.asarray(scores).ravel()
        scores[idx] = -1.0
        orden = np.argsort(scores)[::-1][:max(int(k), 1)]
        base = estado["libros"][idx]["titulo"]
        normalizados = _normalizar_01(scores)
        return [self._resultado(i, normalizados[i], "Similar a «%s»" % base)
                for i in orden if scores[i] > 0]

    def tambien_prestaron(self, libro_id, k=8):
        """Filtrado colaborativo: quiénes pidieron este libro también pidieron..."""
        estado = self._estado
        idx = estado["pos"].get(int(libro_id))
        if idx is None or estado["item_sim"] is None:
            return []
        fila = np.asarray(estado["item_sim"][idx].todense()).ravel()
        fila[idx] = -1.0
        orden = np.argsort(fila)[::-1][:max(int(k), 1)]
        base = estado["libros"][idx]["titulo"]
        normalizados = _normalizar_01(fila)
        return [self._resultado(i, normalizados[i],
                                "Quienes pidieron «%s» también lo pidieron" % base)
                for i in orden if fila[i] > 0]

    def para_socio(self, socio_id, k=10):
        """Recomendación híbrida: contenido + colaborativo + carrera, con MMR."""
        estado = self._estado
        socio_id = int(socio_id)
        n = estado["n"]
        leidos = list(dict.fromkeys(estado["por_socio"].get(socio_id, [])))
        carrera = estado["carrera_socio"].get(socio_id, "")

        puntaje = np.zeros(n, dtype=np.float32)
        hay_contenido = hay_colaborativo = False

        if leidos:
            lecturas = estado["pesos_socio"].get(socio_id, {})
            indices = [estado["pos"][lid] for lid in leidos if lid in estado["pos"]]
            if indices:
                # Cada préstamo reciente pesa más (peso por socio, 0.1 mínimo).
                pesos = np.array([max(lecturas.get(estado["libros"][i]["id"], 0.1), 0.1)
                                  for i in indices], dtype=np.float32)
                if self.backend == "embeddings":
                    perfil = estado["matriz"][indices].T @ pesos
                    perfil = perfil / max(float(np.linalg.norm(perfil)), 1e-9)
                    contenido = estado["matriz"] @ perfil
                else:
                    perfil = estado["matriz"][indices].multiply(
                        pesos.reshape(-1, 1)).sum(axis=0)
                    perfil = np.asarray(perfil).ravel()
                    norma = float(np.linalg.norm(perfil))
                    if norma:
                        perfil = perfil / norma
                    contenido = np.asarray(estado["matriz"] @ perfil).ravel()
                contenido = np.clip(np.asarray(contenido).ravel(), 0, None)
                if contenido.max() > 0:
                    contenido = contenido / float(contenido.max())
                    hay_contenido = True
                    puntaje += PESO_CONTENIDO * contenido

                if estado["item_sim"] is not None:
                    colab = np.zeros(n, dtype=np.float32)
                    for i, idx in enumerate(indices):
                        fila = np.asarray(estado["item_sim"][idx].todense()).ravel()
                        colab += pesos[i] * fila
                    if colab.max() > 0:
                        colab = colab / float(colab.max())
                        hay_colaborativo = True
                        puntaje += PESO_COLABORATIVO * colab

        carrera_pop = estado["pop_carrera"].get(carrera)
        if carrera_pop is not None:
            puntaje += PESO_CARRERA * carrera_pop

        # Arranque en frío: sin historial ni co-ocurrencias manda carrera + popularidad.
        if not hay_contenido and not hay_colaborativo:
            puntaje = np.zeros(n, dtype=np.float32)
            if carrera_pop is not None:
                puntaje += PESO_CARRERA_FRIO * carrera_pop
            puntaje += PESO_POPULARIDAD_FRIO * estado["pop_global"]

        # Fuera lo que el socio ya pidió.
        for libro_id in leidos:
            idx = estado["pos"].get(libro_id)
            if idx is not None:
                puntaje[idx] = -1.0

        candidatos = np.argsort(puntaje)[::-1]
        candidatos = [int(i) for i in candidatos if puntaje[i] > 0][:max(int(k) * 6, 40)]
        if not candidatos:
            # Catálogo sin historial: devuelve los primeros títulos como último recurso.
            return [self._resultado(i, 1.0 - i / max(n, 1), "Popular en la biblioteca")
                    for i in range(min(int(k), n))]

        # MMR: relevancia menos 15 % de parecido con lo ya elegido (diversidad ligera).
        elegidos = []
        disponibles = list(candidatos)
        sim_cache = {}
        while disponibles and len(elegidos) < int(k):
            mejor, mejor_valor = None, -1e9
            for idx in disponibles:
                if elegidos:
                    if idx not in sim_cache:
                        fila = estado["matriz"][idx]
                        if self.backend == "tfidf":
                            sims = np.asarray(
                                (fila @ estado["matriz"][elegidos].T).todense()).ravel()
                        else:
                            sims = estado["matriz"][elegidos] @ fila
                        sim_cache[idx] = float(np.max(sims))
                    penalidad = sim_cache[idx]
                else:
                    penalidad = 0.0
                valor = LAMBDA_MMR * float(puntaje[idx]) - (1 - LAMBDA_MMR) * penalidad
                if valor > mejor_valor:
                    mejor, mejor_valor = idx, valor
            elegidos.append(mejor)
            disponibles.remove(mejor)

        normalizados = _normalizar_01(puntaje)
        elegidos.sort(key=lambda i: float(puntaje[i]), reverse=True)
        return [self._resultado(idx, normalizados[idx], self._motivo_hibrido(idx, leidos, carrera))
                for idx in elegidos]

    def _motivo_hibrido(self, idx, leidos, carrera):
        """Explica el aporte dominante de la recomendación."""
        estado = self._estado
        if not leidos:
            pop_carrera = estado["pop_carrera"].get(carrera)
            if carrera and pop_carrera is not None and pop_carrera[idx] > 0:
                return "Muy pedido en %s" % carrera
            return "Popular en la biblioteca"

        # Se compara el peso de cada señal mirando los vecinos que la explican.
        mejor_contenido, mejor_titulo = -1.0, None
        for libro_id in leidos:
            otro = estado["pos"].get(libro_id)
            if otro is None:
                continue
            if self.backend == "embeddings":
                sim = float(estado["matriz"][idx] @ estado["matriz"][otro])
            else:
                sim = float((estado["matriz"][idx] @ estado["matriz"][otro].T)
                            .toarray().ravel()[0])
            if sim > mejor_contenido:
                mejor_contenido, mejor_titulo = sim, estado["libros"][otro]["titulo"]

        mejor_colab, mejor_colab_titulo = -1.0, None
        if estado["item_sim"] is not None:
            fila = np.asarray(estado["item_sim"][idx].todense()).ravel()
            for libro_id in leidos:
                otro = estado["pos"].get(libro_id)
                if otro is not None and fila[otro] > mejor_colab:
                    mejor_colab = fila[otro]
                    mejor_colab_titulo = estado["libros"][otro]["titulo"]

        pop_carrera = estado["pop_carrera"].get(carrera)
        peso_carrera = float(pop_carrera[idx]) if pop_carrera is not None else 0.0
        aportes = [
            (PESO_CONTENIDO * mejor_contenido, "contenido"),
            (PESO_COLABORATIVO * max(mejor_colab, 0.0), "colaborativo"),
            (PESO_CARRERA * peso_carrera, "carrera"),
        ]
        _, dominante = max(aportes)

        if dominante == "contenido" and mejor_titulo:
            return "Porque pediste «%s»" % mejor_titulo
        if dominante == "colaborativo" and mejor_colab_titulo:
            return "Quienes leyeron «%s» también lo pidieron" % mejor_colab_titulo
        if carrera and peso_carrera > 0:
            return "Muy pedido en %s" % carrera
        if mejor_titulo:
            return "Similar a «%s»" % mejor_titulo
        return "Popular en la biblioteca"


# ---------------------------------------------------------------------------
# CLI: python -m ia.recomendador construir|buscar "texto"|libro ID|socio ID
# ---------------------------------------------------------------------------
def _imprimir(filas):
    if not filas:
        print("(sin resultados)")
        return
    for i, fila in enumerate(filas, start=1):
        print("%2d. [%4d] %-55.55s %5.2f  %s" % (
            i, fila["libro_id"], fila["titulo"], fila["score"], fila["motivo"]))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print('Uso: python -m ia.recomendador construir|buscar "texto"|libro ID|socio ID')
        return 0
    orden = argv[0]
    rec = Recomendador()
    if orden == "construir":
        import time
        inicio = time.perf_counter()
        rec.construir()
        print("Índice construido con backend '%s' en %.1f s (%d libros, caché %s)." % (
            rec.backend, time.perf_counter() - inicio,
            len(rec._estado["libros"]), rec.cache_dir))
        return 0
    if orden == "buscar":
        texto = " ".join(argv[1:])
        _imprimir(rec.buscar(texto, k=10))
        return 0
    if orden in ("libro", "socio") and len(argv) >= 2:
        try:
            ident = int(argv[1])
        except ValueError:
            print("El id debe ser un número entero.")
            return 2
        if orden == "libro":
            print("Libros similares al libro %d:" % ident)
            _imprimir(rec.similares(ident, k=8))
            print("\nQuienes pidieron ese libro también pidieron:")
            _imprimir(rec.tambien_prestaron(ident, k=8))
        else:
            print("Recomendaciones para el socio %d:" % ident)
            _imprimir(rec.para_socio(ident, k=10))
        return 0
    print('Comando no reconocido. Uso: python -m ia.recomendador construir|buscar "texto"|libro ID|socio ID')
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
