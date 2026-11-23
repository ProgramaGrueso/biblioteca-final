"""Lee .env (sin dependencias) y deja los valores en os.environ."""
import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def cargar_env():
    f = RAIZ / ".env"
    if f.exists():
        for linea in f.read_text(encoding="utf-8").splitlines():
            if "=" in linea and not linea.lstrip().startswith("#"):
                k, v = linea.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


cargar_env()
