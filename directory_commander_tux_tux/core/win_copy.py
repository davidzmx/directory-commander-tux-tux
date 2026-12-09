"""Copiar un archivo en Windows con CopyFileExW, la función del propio sistema, que es la que usan los exploradores.
Lee y escribe a la vez y con bloques grandes: entre dos discos distintos va bastante más rápida que leer un trozo y
después escribirlo. Avisa del avance con una función a la que se llama entre bloques, que puede pausar, omitir o cancelar."""
from __future__ import annotations

import sys
import time

PROGRESS_CONTINUE, PROGRESS_CANCEL = 0, 1
ERROR_REQUEST_ABORTED = 1235
PAUSE_POLL_S = 0.1

available = sys.platform == "win32"

if available:
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ROUTINE = ctypes.WINFUNCTYPE(wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_longlong,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.LPVOID)
    _kernel32.CopyFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, _ROUTINE, wintypes.LPVOID, ctypes.POINTER(wintypes.BOOL),
                                      wintypes.DWORD]
    _kernel32.CopyFileExW.restype = wintypes.BOOL


class Stopped(Exception):
    """La copia se paró desde la función de avance: `reason` dice por qué («cancel» u «skip»)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def copy_file(src: str, dest: str, progress, paused=lambda: False, stop=lambda: "") -> None:
    """Copia `src` en `dest` (lo sobrescribe si existe). `progress(nuevos)` recibe los bytes copiados desde la última vez;
    mientras `paused()` sea verdad, la copia espera; si `stop()` devuelve «cancel» o «skip», se para, Windows borra lo
    copiado a medias y se lanza `Stopped`. Un error del sistema, como `OSError`."""
    done = [0]
    stopped = [""]
    failure: list[BaseException] = []

    def routine(_total, transferred, *_rest) -> int:
        try:
            while paused() and not stop():
                time.sleep(PAUSE_POLL_S)  # en el hilo de la copia: Windows espera a que la función vuelva
            reason = stop()
            if reason:
                stopped[0] = reason
                return PROGRESS_CANCEL
            if transferred > done[0]:
                progress(transferred - done[0])
                done[0] = transferred
            return PROGRESS_CONTINUE
        except BaseException as exc:  # una excepción no puede atravesar la llamada de Windows: se guarda y se cancela
            failure.append(exc)
            return PROGRESS_CANCEL

    callback = _ROUTINE(routine)
    if not _kernel32.CopyFileExW(src, dest, callback, None, None, 0):
        code = ctypes.get_last_error()
        if failure:
            raise failure[0]
        if stopped[0] or code == ERROR_REQUEST_ABORTED:
            raise Stopped(stopped[0] or "cancel")
        raise ctypes.WinError(code)
