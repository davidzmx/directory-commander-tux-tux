"""Lo común al zoom de los paneles y del árbol de carpetas: la rueda con Ctrl y la letra más grande."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication


def zoomed_font(steps: int) -> QFont:
    """La letra de la aplicación, `steps` puntos más grande (o más pequeña). Sin pasos, la de siempre, heredada."""
    if not steps:
        return QFont()
    font = QFont(QApplication.font())
    if font.pointSizeF() > 0:
        font.setPointSizeF(max(6.0, font.pointSizeF() + steps))
    else:
        font.setPixelSize(max(8, font.pixelSize() + round(steps * 4 / 3)))
    return font


def wheel_step(widget, event) -> int | None:
    """Con Ctrl, el paso de zoom de ese giro de la rueda: 1, -1, o 0 mientras un panel táctil no ha girado lo de un «clic» (120).
    Sin Ctrl, None: es un desplazamiento normal."""
    if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
        return None
    event.accept()
    widget._zoom_turn = getattr(widget, "_zoom_turn", 0) + event.angleDelta().y()
    if abs(widget._zoom_turn) < 120:
        return 0
    step = 1 if widget._zoom_turn > 0 else -1
    widget._zoom_turn = 0
    return step
