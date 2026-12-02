"""Si Qt Multimedia se puede cargar, y si no, por qué, dicho de forma que se pueda arreglar.

Desde PySide6 6.12.1, en Linux Qt Multimedia necesita la biblioteca libva del sistema aunque no se use la tarjeta gráfica: sin ella, ni siquiera
se carga. Libva sin el controlador de la tarjeta no acelera nada, y Qt decodifica con el procesador como siempre; por eso basta con instalarla.
El programa arranca igual sin Qt Multimedia, porque solo se carga al reproducir: lo único que falta entonces es el reproductor.
"""
from __future__ import annotations

import re

from ..core.i18n import tr

_LIBRARY = re.compile(r"(lib[\w.+-]*?\.so(?:\.\d+)*)")
_checked: list[str] = []  # el motivo, una vez comprobado: volver a intentarlo no cambiaría nada hasta reiniciar


def explain(exc: BaseException) -> str:
    """El motivo, para el usuario, de que Qt Multimedia no se pueda cargar."""
    found = _LIBRARY.search(str(exc))
    library = found.group(1) if found else ""
    if library.startswith("libva"):
        return tr("Falta la biblioteca libva del sistema ({library}), que Qt necesita para reproducir aunque no se use la tarjeta gráfica. "
                  "En Debian y Ubuntu se instala con: sudo apt install libva2 libva-drm2 libva-x11-2", library=library)
    if library:
        return tr("Falta la biblioteca del sistema {library}, que Qt necesita para reproducir", library=library)
    return tr("Qt Multimedia no se puede cargar: {exc}", exc=exc)


def unavailable_reason() -> str:
    """"" si se puede reproducir; si no, el motivo."""
    if not _checked:
        try:
            import PySide6.QtMultimedia  # noqa: F401
            import PySide6.QtMultimediaWidgets  # noqa: F401
            _checked.append("")
        except ImportError as exc:
            _checked.append(explain(exc))
    return _checked[0]
