"""Un círculo de rayas que gira mientras algo trabaja en segundo plano."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

STROKES = 12
STEP_MS = 80


class Spinner(QWidget):
    """Invisible mientras está parado, pero ocupa su sitio: lo que tiene al lado no se mueve al empezar o acabar."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._step = 0
        self._timer = QTimer(self)
        self._timer.setInterval(STEP_MS)
        self._timer.timeout.connect(self._advance)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        side = self.fontMetrics().height()
        return QSize(side, side)

    @property
    def spinning(self) -> bool:
        return self._timer.isActive()

    def start(self) -> None:
        if not self._timer.isActive():
            self._step = 0
            self._timer.start()
            self.update()

    def stop(self) -> None:
        self._timer.stop()
        self.update()

    def _advance(self) -> None:
        self._step = (self._step + 1) % STROKES
        self.update()

    def paintEvent(self, _event) -> None:
        if not self._timer.isActive():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height())
        painter.translate(self.width() / 2, self.height() / 2)
        color = QColor(self.palette().color(self.foregroundRole()))
        pen = QPen(color, max(1.5, side / 9), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        outer, inner = side / 2 - pen.widthF(), side / 4
        for index in range(STROKES):
            # La raya de delante, entera; las de detrás, cada vez más transparentes.
            color.setAlphaF(0.15 + 0.85 * ((index - self._step) % STROKES) / (STROKES - 1))
            pen.setColor(color)
            painter.setPen(pen)
            painter.save()
            painter.rotate(index * 360 / STROKES)
            painter.drawLine(0, int(-inner), 0, int(-outer))
            painter.restore()
