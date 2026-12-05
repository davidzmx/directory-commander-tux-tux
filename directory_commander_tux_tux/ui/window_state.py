"""Entrar y salir de pantalla completa sin saltos. En Windows, una ventana maximizada que sale de pantalla completa pasa
primero por su tamaño normal y después se maximiza: se ve un instante pequeña. Qt guarda ese tamaño normal al entrar; si
mientras tanto el tamaño normal es el de la ventana maximizada, el paso intermedio no se nota. Al salir se devuelve el de verdad,
para que al dejar de maximizarla vuelva a su tamaño."""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QWidget

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Placement(ctypes.Structure):
        _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                    ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT), ("rcNormalPosition", wintypes.RECT)]

    class _MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    _MONITOR_DEFAULTTONEAREST = 2


def _placement(hwnd: int):
    placement = _Placement()
    placement.length = ctypes.sizeof(placement)
    return placement if ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(placement)) else None


def _set_normal(hwnd: int, rect) -> None:
    placement = _placement(hwnd)
    if placement is not None:
        placement.rcNormalPosition = rect
        ctypes.windll.user32.SetWindowPlacement(hwnd, ctypes.byref(placement))


def _hold_maximized_size(window: QWidget) -> None:
    """Hasta salir de pantalla completa, el tamaño normal de la ventana es el que tiene maximizada."""
    user32 = ctypes.windll.user32
    hwnd = int(window.winId())
    placement = _placement(hwnd)
    if placement is None:
        return
    normal = placement.rcNormalPosition
    window._normal_placement = wintypes.RECT(normal.left, normal.top, normal.right, normal.bottom)
    info = _MonitorInfo()
    info.cbSize = ctypes.sizeof(info)
    maximized = wintypes.RECT()
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST), ctypes.byref(info)) \
            or not user32.GetWindowRect(hwnd, ctypes.byref(maximized)):
        return
    left, top = info.rcWork.left, info.rcWork.top  # el tamaño normal se cuenta desde el área de trabajo, no desde la pantalla
    _set_normal(hwnd, wintypes.RECT(maximized.left - left, maximized.top - top, maximized.right - left, maximized.bottom - top))


def enter_fullscreen(window: QWidget) -> bool:
    """Pasa a pantalla completa. Devuelve si estaba maximizada, para volver así."""
    maximized = window.isMaximized()
    if maximized and sys.platform == "win32":
        try:
            _hold_maximized_size(window)
        except (OSError, AttributeError, ValueError):
            pass  # sin el truco, solo se ve el salto
    window.showFullScreen()
    return maximized


def leave_fullscreen(window: QWidget, was_maximized: bool) -> None:
    if not was_maximized:
        window.showNormal()
        return
    window.showMaximized()
    saved = getattr(window, "_normal_placement", None)
    if saved is not None and sys.platform == "win32":
        window._normal_placement = None
        try:
            _set_normal(int(window.winId()), saved)  # ya maximizada: al dejar de estarlo, vuelve a su tamaño de antes
        except (OSError, AttributeError, ValueError):
            pass
