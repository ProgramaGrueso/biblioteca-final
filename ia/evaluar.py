"""Evaluación hold-out del recomendador (agente B).

Oculta el último préstamo de cada socio, reconstruye el historial sin él y
mide hit-rate@10 (¿el libro oculto aparece entre los 10 primeros?) para:
  * popularidad global (baseline tonto),
  * solo contenido (perfil de lo prestado),
  * híbrido (contenido + colaborativo + carrera + MMR).

Uso: PYTHONPATH=. .venv/bin/python -m ia.evaluar [--backend tfidf]

El historial de la base es SINTÉTICO: las cifras sirven para comprobar que
el motor ordena mejor que la popularidad, no para afirmar calidad real.
"""

from __future__ import annotations

import argparse
import time

import numpy as np

from ia.recomendador import Recomendador


def _dividir(meta):
    """Devuelve (entrenamiento, prueba) ocultando el préstamo más reciente por socio."""
    por_socio = {}
    for socio_id, libro_id, fecha in meta["prestamos"]:
        actual = por_socio.get(socio_id)
        if actual is None or (fecha or "") >= (actual[2] or ""):
            por_socio[socio_id] = (socio_id, libro_id, fecha)
    prueba = {socio_id: libro_id for socio_id, libro_id, _ in por_socio.values()}
    omitidos = set(prueba.items())
    entrenamiento = [p for p in meta["prestamos"] if (p[0], p[1]) not in omitidos]
    return entrenamiento, prueba


def _top_popularidad(estado, excluir, k=10):
    scores = estado["pop_global"].copy()
    for idx in excluir:
        scores[idx] = -1
    return [int(i) for i in np.argsort(scores)[::-1][:k]]


def _top_contenido(estado, backend, leidos, pesos, excluir, k=10):
    if not leidos:
        return []
    indices = [estado["pos"][l] for l in leidos if l in estado["pos"]]
    if not indices:
        return []
    vector = np.array([pesos.get(l, 0.1) for l in leidos if l in estado["pos"]],
                      dtype=np.float32)
    if backend == "embeddings":
        perfil = estado["matriz"][indices].T @ vector
        norma = float(np.linalg.norm(perfil))
        perfil = perfil / norma if norma else perfil
        scores = estado["matriz"] @ perfil
    else:
        perfil = estado["matriz"][indices].multiply(vector.reshape(-1, 1)).sum(axis=0)
        perfil = np.asarray(perfil).ravel()
        norma = float(np.linalg.norm(perfil))
        perfil = perfil / norma if norma else perfil
        scores = np.asarray(estado["matriz"] @ perfil).ravel()
    scores = np.asarray(scores).ravel().copy()
    for idx in excluir:
        scores[idx] = -1
    return [int(i) for i in np.argsort(scores)[::-1][:k]]


def evaluar(backend="embeddings", cache_dir="data/ia_cache"):
    rec = Recomendador(backend=backend, cache_dir=cache_dir)
    with open(rec._rutas()["meta"], encoding="utf-8") as fh:
        import json

        meta = json.load(fh)
    entrenamiento, prueba = _dividir(meta)
    meta_train = dict(meta)
    meta_train["prestamos"] = entrenamiento
    estado_train = rec._armar_estado(
        meta_train, rec.backend, rec._estado["matriz"],
        vectorizador=rec._estado["vectorizador"], modelo=rec._estado["modelo"],
    )

    socios = sorted(prueba)
    aciertos = {"popularidad": 0, "contenido": 0, "hibrido": 0}
    inicio = time.perf_counter()

    for socio_id in socios:
        objetivo = prueba[socio_id]
        idx_objetivo = estado_train["pos"].get(objetivo)
        leidos = list(dict.fromkeys(estado_train["por_socio"].get(socio_id, [])))
        excluir = [estado_train["pos"][l] for l in leidos if l in estado_train["pos"]]

        if idx_objetivo is not None:
            if idx_objetivo in _top_popularidad(estado_train, excluir):
                aciertos["popularidad"] += 1
            if idx_objetivo in _top_contenido(estado_train, rec.backend, leidos,
                                              estado_train["pesos_socio"].get(socio_id, {}),
                                              excluir):
                aciertos["contenido"] += 1

        # Híbrido real: usa la misma función que la aplicación.
        estado_original = rec._estado
        rec._estado = estado_train
        try:
            recomendados = rec.para_socio(socio_id, k=10)
        finally:
            rec._estado = estado_original
        if objetivo in [r["libro_id"] for r in recomendados]:
            aciertos["hibrido"] += 1

    segundos = time.perf_counter() - inicio
    total = len(socios)
    return {
        "backend": rec.backend,
        "socios": total,
        "prestamos_entrenamiento": len(entrenamiento),
        "popularidad": aciertos["popularidad"] / total if total else 0.0,
        "contenido": aciertos["contenido"] / total if total else 0.0,
        "hibrido": aciertos["hibrido"] / total if total else 0.0,
        "segundos": segundos,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="embeddings",
                        choices=["embeddings", "tfidf"])
    parser.add_argument("--cache_dir", default="data/ia_cache")
    args = parser.parse_args()
    resultado = evaluar(args.backend, args.cache_dir)
    print("Evaluación hold-out @10")
    print("  backend:              %s" % resultado["backend"])
    print("  socios evaluados:     %d" % resultado["socios"])
    print("  préstamos de train:   %d" % resultado["prestamos_entrenamiento"])
    print("  hit-rate popularidad: %.3f" % resultado["popularidad"])
    print("  hit-rate contenido:   %.3f" % resultado["contenido"])
    print("  hit-rate híbrido:     %.3f" % resultado["hibrido"])
    print("  tiempo:               %.1f s" % resultado["segundos"])


if __name__ == "__main__":
    main()
