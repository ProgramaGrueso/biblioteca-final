"""Asistente conversacional (RAG) del módulo de IA.

Primero recupera libros del catálogo con el ``Recomendador`` y después pide
a un modelo de lenguaje una respuesta breve en español usando SOLO esos
libros. Si ningún modelo responde, arma una respuesta de plantilla: nunca
se cae la interfaz.

Cadena de modelos (con reemplazo automático):
  1. LLM_BASE_URL + LLM_API_KEY (OpenAI-compatible), si están definidas.
  2. ``opencode run --model deepseek/deepseek-flash``
  3. Claude (``claude -p``, sin herramientas ni sesión guardada).
  4. ``opencode-go/deepseek-v4.1-flash``
  5. ``llm-local/qwen3.8-35b-a3b-128k``
  6. Plantilla determinística.

Un modelo que falla se aparta 3 minutos (se salta sin esperar su timeout) y
luego vuelve a su lugar original en la cadena.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request

MODELOS_OPENCODE = [
    "deepseek/deepseek-flash",
    "opencode-go/deepseek-v4.1-flash",
    "llm-local/qwen3.8-35b-a3b-128k",
]
MODELO_CLAUDE = "claude-haiku"
ENFRIAMIENTO = 180  # segundos que un modelo fallido queda apartado
_APARTADOS = {}  # modelo -> instante (monotonic) en que vuelve a la cadena
ANSI = re.compile(r"\x1b\[[0-9;?()]*[A-Za-z]")


def _limpiar(texto):
    """Quita códigos ANSI y adornos de la salida de la terminal."""
    texto = ANSI.sub("", texto or "")
    lineas = []
    for linea in texto.splitlines():
        limpia = linea.strip()
        if not limpia:
            continue
        if limpia.startswith("> build") or limpia.startswith("$ "):
            continue
        lineas.append(limpia)
    return "\n".join(lineas).strip()


def _texto_de_jsonl(salida):
    """Extrae el texto final del formato --format json de opencode."""
    partes = []
    for linea in salida.splitlines():
        try:
            evento = json.loads(linea)
        except (ValueError, TypeError):
            continue
        if evento.get("type") == "text":
            texto = (evento.get("part") or {}).get("text")
            if texto:
                partes.append(texto)
    return "\n".join(partes).strip()


class Asistente:
    """Responde preguntas sobre el catálogo con recuperación + LLM."""

    def __init__(self, recomendador, timeout_modelo=40, timeout_total=90):
        self.recomendador = recomendador
        self.timeout_modelo = timeout_modelo
        self.timeout_total = timeout_total

    # -- recuperación --------------------------------------------------------
    def _recuperar(self, pregunta, socio_id, sede_id):
        libros = self.recomendador.buscar(pregunta, k=6, sede_id=sede_id)
        vistos = {libro["libro_id"] for libro in libros}
        if socio_id is not None:
            for libro in self.recomendador.para_socio(socio_id, k=4):
                if libro["libro_id"] not in vistos:
                    libros.append(libro)
                    vistos.add(libro["libro_id"])
        return libros[:8]

    # -- modelos -------------------------------------------------------------
    def _prompt(self, pregunta, libros):
        if libros:
            catalogo = "\n".join(
                "- «%s» de %s (motivo: %s)" % (l["titulo"], l["autores"] or "autor no registrado",
                                               l["motivo"])
                for l in libros
            )
            instruccion = (
                "Eres el asistente de una biblioteca universitaria. Responde en español, "
                "en 2 o 3 frases, recomendando SOLO los libros de esta lista. No inventes "
                "títulos ni autores. Menciona los títulos entre comillas.\n\n"
                "Libros recuperados:\n%s\n\nPregunta del usuario: %s" % (catalogo, pregunta)
            )
        else:
            instruccion = (
                "Eres el asistente de una biblioteca universitaria. El catálogo no devolvió "
                "ningún libro para esta pregunta: «%s». Responde en español, en una frase, "
                "diciendo que no encontraste coincidencias y sugiere reformular la búsqueda. "
                "No inventes títulos." % pregunta
            )
        return instruccion

    def _responder_api(self, prompt, restante):
        """Opción OpenAI-compatible si el entorno define LLM_BASE_URL y LLM_API_KEY."""
        base = os.environ.get("LLM_BASE_URL")
        clave = os.environ.get("LLM_API_KEY")
        if not base or not clave:
            return None
        url = base.rstrip("/") + "/chat/completions"
        cuerpo = json.dumps({
            "model": os.environ.get("LLM_MODEL", "gpt-4o-mini"),
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }).encode("utf-8")
        peticion = urllib.request.Request(
            url, data=cuerpo,
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + clave},
            method="POST",
        )
        limite = max(5, min(self.timeout_modelo, restante))
        with urllib.request.urlopen(peticion, timeout=limite) as respuesta:
            datos = json.loads(respuesta.read().decode("utf-8"))
        texto = (datos.get("choices") or [{}])[0].get("message", {}).get("content", "")
        return _limpiar(texto) or None

    def _responder_opencode(self, modelo, prompt, restante):
        limite = max(5, min(self.timeout_modelo, restante))
        proceso = subprocess.run(
            ["opencode", "run", "--model", modelo, "--format", "json", prompt],
            capture_output=True, text=True, timeout=limite, cwd=os.getcwd(),
        )
        if proceso.returncode != 0:
            raise RuntimeError("opencode terminó con código %d: %s" % (
                proceso.returncode, (proceso.stderr or "")[-200:]))
        texto = _texto_de_jsonl(proceso.stdout) or _limpiar(proceso.stdout)
        if not texto:
            raise RuntimeError("respuesta vacía")
        return texto

    def _responder_claude(self, prompt, restante):
        """Último respaldo antes de la plantilla: Claude sin herramientas ni sesión."""
        limite = max(5, min(self.timeout_modelo, restante))
        proceso = subprocess.run(
            ["claude", "-p", "--model", "haiku", "--tools", "",
             "--no-session-persistence", "--disable-slash-commands"],
            input=prompt, capture_output=True, text=True, timeout=limite, cwd="/tmp",
        )
        if proceso.returncode != 0:
            raise RuntimeError("claude terminó con código %d: %s" % (
                proceso.returncode, (proceso.stderr or "")[-200:]))
        texto = _limpiar(proceso.stdout)
        if not texto:
            raise RuntimeError("respuesta vacía")
        return texto

    def _plantilla(self, libros):
        if not libros:
            return ("No encontré libros que coincidan con tu búsqueda en el catálogo. "
                    "Prueba con otras palabras o revisa la ortografía.")
        lineas = ["Estos libros del catálogo pueden servirte:"]
        for libro in libros:
            autor = (" — " + libro["autores"]) if libro["autores"] else ""
            lineas.append("• «%s»%s (%s)." % (libro["titulo"], autor, libro["motivo"]))
        return "\n".join(lineas)

    # -- interfaz ------------------------------------------------------------
    def responder(self, pregunta, socio_id=None, sede_id=None):
        """Devuelve {"texto", "libros", "modelo"} según el contrato del SPEC."""
        pregunta = (pregunta or "").strip()
        libros = self._recuperar(pregunta, socio_id, sede_id) if pregunta else []
        prompt = self._prompt(pregunta, libros)
        inicio = time.monotonic()
        intentos = []

        try:
            texto = self._responder_api(prompt, self.timeout_total)
            if texto:
                return {"texto": texto, "libros": libros, "modelo": "api-openai-compatible"}
        except Exception as exc:
            intentos.append("api: %s" % exc)

        # Cadena: el original, Claude como segundo y luego el resto. Un modelo que
        # falla se aparta ENFRIAMIENTO s segundos y después vuelve a la cabeza.
        cadena = [(m, lambda r, m=m: self._responder_opencode(m, prompt, r))
                  for m in MODELOS_OPENCODE]
        cadena.insert(min(1, len(cadena)),
                      (MODELO_CLAUDE, lambda r: self._responder_claude(prompt, r)))
        ahora = time.monotonic()
        activos = [c for c in cadena if _APARTADOS.get(c[0], 0) <= ahora]
        for nombre, llamar in (activos or cadena):
            restante = self.timeout_total - (time.monotonic() - inicio)
            if restante < 5:
                intentos.append("%s: sin tiempo" % nombre)
                break
            try:
                texto = llamar(restante)
                _APARTADOS.pop(nombre, None)
                return {"texto": texto, "libros": libros, "modelo": nombre}
            except subprocess.TimeoutExpired:
                intentos.append("%s: timeout" % nombre)
                _APARTADOS[nombre] = time.monotonic() + ENFRIAMIENTO
            except Exception as exc:
                intentos.append("%s: %s" % (nombre, str(exc)[:120]))
                _APARTADOS[nombre] = time.monotonic() + ENFRIAMIENTO

        # Nunca falla: plantilla con los libros recuperados.
        print("[ia] Asistente usó la plantilla; intentos: %s" % "; ".join(intentos),
              file=sys.stderr)
        return {"texto": self._plantilla(libros), "libros": libros,
                "modelo": "plantilla"}
