"""La barra de tareas de Windows: que una ventana secundaria tenga su propio botón (y su miniatura al pasar el ratón por el
icono del programa) y el avance de una copia pintado en verde sobre el icono, como hacen los exploradores. Con la interfaz
ITaskbarList3 del sistema. En otros sistemas no hace nada."""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QWidget

NONE, INDETERMINATE, NORMAL, ERROR, PAUSED = 0x0, 0x1, 0x2, 0x4, 0x8  # TBPF_*: sin barra, en marcha sin saber cuánto, verde, roja, amarilla
_SCALE = 1000

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        def __init__(self, text: str) -> None:
            super().__init__()
            ctypes.oledll.ole32.CLSIDFromString(text, ctypes.byref(self))

    _CLSID_TASKBAR_LIST = "{56FDF344-FD6D-11d0-958A-006097C9A090}"
    _IID_TASKBAR_LIST3 = "{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF}"
    _CLSCTX_INPROC_SERVER = 0x1
    _GWL_EXSTYLE = -20
    _WS_EX_APPWINDOW = 0x00040000
    # El orden de las funciones de la interfaz: IUnknown (3), ITaskbarList (5), ITaskbarList2 (1), ITaskbarList3…
    _HR_INIT, _SET_PROGRESS_VALUE, _SET_PROGRESS_STATE = 3, 9, 10

_list = None  # la interfaz, creada la primera vez que hace falta


def _taskbar():
    global _list
    if _list is None:
        pointer = ctypes.c_void_p()
        ctypes.oledll.ole32.CoCreateInstance(ctypes.byref(_GUID(_CLSID_TASKBAR_LIST)), None, _CLSCTX_INPROC_SERVER,
                                             ctypes.byref(_GUID(_IID_TASKBAR_LIST3)), ctypes.byref(pointer))
        _call(pointer, _HR_INIT)
        _list = pointer
    return _list


def _call(pointer, index: int, *args, argtypes=()) -> int:
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    function = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(table[index])
    return function(pointer, *args)


def own_button(window: QWidget) -> None:
    """Que la ventana tenga su botón en la barra de tareas aunque dependa de otra. Antes de mostrarla: Windows lee el estilo al
    mostrar la ventana."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(window.winId())
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style | _WS_EX_APPWINDOW)
    except (OSError, AttributeError, ValueError):
        pass


def set_progress(window: QWidget, done: int, total: int, state: int = NORMAL) -> None:
    """El avance sobre el botón de la ventana: `done` de `total`, en verde (o amarillo en pausa, rojo con error)."""
    if sys.platform != "win32":
        return
    try:
        hwnd = wintypes.HWND(int(window.winId()))
        taskbar = _taskbar()
        _call(taskbar, _SET_PROGRESS_STATE, hwnd, state, argtypes=(wintypes.HWND, ctypes.c_int))
        if state not in (NONE, INDETERMINATE) and total > 0:
            share = max(0, min(_SCALE, round(done * _SCALE / total)))
            _call(taskbar, _SET_PROGRESS_VALUE, hwnd, share, _SCALE, argtypes=(wintypes.HWND, ctypes.c_ulonglong, ctypes.c_ulonglong))
    except (OSError, AttributeError, ValueError):
        pass  # sin barra de tareas (en un servidor, por ejemplo) no se pinta nada


def clear_progress(window: QWidget) -> None:
    set_progress(window, 0, 0, NONE)
