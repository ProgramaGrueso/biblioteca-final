"""Módulo de inteligencia artificial de Biblioteca Final.

Contiene el recomendador híbrido (`Recomendador`) y el asistente
conversacional (`Asistente`). Solo depende de librerías ya instaladas en
el proyecto (numpy, pandas, scikit-learn, sentence-transformers).
"""

__all__ = ["Recomendador"]


def __getattr__(nombre):
    # Import perezoso: evita cargar el índice al hacer ``import ia``.
    if nombre == "Recomendador":
        from .recomendador import Recomendador

        return Recomendador
    raise AttributeError(nombre)
