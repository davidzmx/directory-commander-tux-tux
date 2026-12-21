"""Directory Commander Tux Tux: gestor de archivos de doble panel para Linux y Windows."""

APP_NAME = "Directory Commander Tux Tux"
APP_ID = "directory-commander-tux-tux"
REPO_URL = "https://github.com/davidzmx/directory-commander-tux-tux"
__version__ = "1.2.0"


_QT_MEDIA_DLLS = None  # se guarda: al soltarlo, Windows deja de buscar ahí


def use_ffmpeg_media_backend() -> None:
    """En Windows, sin empaquetar: el complemento de vídeo y audio de Qt (FFmpeg) carga sus DLL (avcodec…) de la carpeta de
    PySide6, y Python no busca en ella ni en el PATH. Sin esto, Qt usa sin avisar el motor de Windows, que lee menos
    formatos y no entrega el audio decodificado (el volumen por encima del 100% no funcionaría). Empaquetado, PyInstaller
    ya lo resuelve. Lo llama el arranque del programa, no la importación: las pruebas siguen con el motor de Windows, como
    hasta ahora (con el de FFmpeg, alguna se cuelga o cae al cerrar el reproductor; está por investigar)."""
    global _QT_MEDIA_DLLS
    if _QT_MEDIA_DLLS is None:
        _QT_MEDIA_DLLS = _qt_media_dlls()


def _qt_media_dlls():
    import os
    import sys

    add_dll_directory = getattr(os, "add_dll_directory", None)  # solo existe en Windows (las pruebas fingen a veces que lo es)
    if sys.platform != "win32" or getattr(sys, "frozen", False) or add_dll_directory is None:
        return None
    from importlib.util import find_spec

    spec = find_spec("PySide6")
    folders = list(spec.submodule_search_locations or []) if spec else []
    try:
        return add_dll_directory(folders[0]) if folders and os.path.isdir(folders[0]) else None
    except OSError:
        return None

