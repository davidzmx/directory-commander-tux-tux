"""Las miniaturas de las páginas del visor de PDF, como en Okular: una columna, cada miniatura del ancho del panel, y sobre ella un
recuadro con la parte de la página que se ve en el visor. El recuadro se arrastra para mover la vista, y un clic en otro sitio de una
miniatura lleva la vista ahí.

Se dibujan a mano, no con una lista: así cada miniatura se mide en el mismo cambio de tamaño del panel y nunca queda cortada, y el
recuadro va encima de la imagen. Solo se piden las que se ven, y a la escala del ancho de ahora."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QAbstractScrollArea

from . import theme

MARGIN = 12  # a los lados de la miniatura y arriba
SPACING = 10  # entre el número de una página y la miniatura siguiente
MIN_WIDTH, MAX_WIDTH = 60, 900
SETTLE_MS = 120  # mientras se cambia el ancho del panel se estiran las que hay; al parar, se piden nítidas
MAX_IMAGES = 80  # las dibujadas que se guardan; a 500 px de ancho, cada una ocupa más de un megabyte


class ThumbnailStrip(QAbstractScrollArea):
    def __init__(self, viewer) -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)  # que aparezca y desaparezca cambiaría el ancho útil
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setMouseTracking(True)
        self.thumb_width = MIN_WIDTH
        self.rects: list[QRect] = []  # cada miniatura, en coordenadas del contenido (sin desplazar)
        self.images: dict[int, tuple[float, QImage]] = {}
        self._requested: set[tuple[int, float]] = set()
        self.current = 0
        self._grab: tuple[int, QPointF] | None = None  # al arrastrar el recuadro: su página y dónde se cogió, en puntos
        self._settle = QTimer(self, singleShot=True, interval=SETTLE_MS, timeout=self.viewport().update)
        self.verticalScrollBar().valueChanged.connect(lambda _value: self.viewport().update())

    # ------------------------------------------------------------------ medidas
    def reset(self) -> None:
        """Otro documento: lo dibujado ya no sirve."""
        self.images.clear()
        self._requested.clear()
        self.current = 0
        self.verticalScrollBar().setValue(0)
        self.relayout()

    def label_height(self) -> int:
        return self.fontMetrics().height() + 6

    def relayout(self) -> None:
        self.thumb_width = max(MIN_WIDTH, min(MAX_WIDTH, self.viewport().width() - 2 * MARGIN))
        left = max(MARGIN, (self.viewport().width() - self.thumb_width) // 2)
        self.rects = []
        top = MARGIN
        for width, height in self.viewer.sizes:
            tall = max(1, round(self.thumb_width * height / max(width, 1)))
            self.rects.append(QRect(left, top, self.thumb_width, tall))
            top += tall + self.label_height() + SPACING
        bar = self.verticalScrollBar()
        bar.setRange(0, max(0, top - self.viewport().height()))
        bar.setPageStep(self.viewport().height())
        bar.setSingleStep(40)
        self._requested.clear()  # pedidas a la escala de antes: cuando lleguen no se usarán
        self._settle.start()
        self._keep_in_view(self.current)  # al cambiar las medidas, la página actual no debe quedarse fuera
        self.viewport().update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.relayout()  # aquí mismo, no después: si no, durante un momento quedarían más anchas que el panel

    def scale_for(self, number: int) -> float:
        width, _height = self.viewer.sizes[number]
        return self.thumb_width / max(width, 1) * self.devicePixelRatioF()

    def rect_of(self, number: int) -> QRect:
        """Dónde está la miniatura en el panel, ya desplazado."""
        return self.rects[number].translated(0, -self.verticalScrollBar().value())

    def visible_numbers(self) -> list[int]:
        top = self.verticalScrollBar().value()
        bottom = top + self.viewport().height()
        return [number for number, rect in enumerate(self.rects) if rect.bottom() + self.label_height() >= top and rect.top() <= bottom]

    def page_at(self, point: QPointF) -> int | None:
        for number in self.visible_numbers():
            if QRectF(self.rect_of(number)).contains(point):
                return number
        return None

    def to_page(self, number: int, point: QPointF) -> QPointF:
        """De un punto del panel a puntos de la página, como se ve."""
        rect = self.rect_of(number)
        factor = self.viewer.sizes[number][0] / max(rect.width(), 1)
        return QPointF((point.x() - rect.left()) * factor, (point.y() - rect.top()) * factor)

    def visible_box(self, number: int) -> QRectF | None:
        """La parte de la página que se ve en el visor, sobre su miniatura."""
        part = self.viewer.canvas.visible_part(number)
        if part is None:
            return None
        rect = self.rect_of(number)
        factor = rect.width() / max(self.viewer.sizes[number][0], 1)
        return QRectF(rect.left() + part.left() * factor, rect.top() + part.top() * factor, part.width() * factor, part.height() * factor)

    # ------------------------------------------------------------------ página actual
    def set_current(self, number: int) -> None:
        if number == self.current and self.rects:
            self.viewport().update()
            return
        self.current = number
        self._keep_in_view(number)
        self.viewport().update()

    def _keep_in_view(self, number: int) -> None:
        """Que se vea, sin saltar si ya se ve entera. Mientras se arrastra el recuadro no: movería el panel bajo el ratón."""
        if self._grab is None and 0 <= number < len(self.rects):
            rect = self.rect_of(number)
            bar = self.verticalScrollBar()
            if rect.top() < 0:
                bar.setValue(bar.value() + rect.top() - MARGIN)
            elif rect.bottom() + self.label_height() > self.viewport().height():
                bar.setValue(bar.value() + rect.bottom() + self.label_height() + SPACING - self.viewport().height())

    # ------------------------------------------------------------------ imágenes
    def take_render(self, number: int, scale: float, image: QImage) -> None:
        self._requested.discard((number, scale))
        if number >= len(self.rects) or abs(scale - self.scale_for(number)) > 1e-6:
            return  # de otro ancho: llegó tarde y pisaría la buena
        self.images[number] = (scale, image)
        if len(self.images) > MAX_IMAGES:
            for far in sorted(self.images, key=lambda page: -abs(page - self.current))[:len(self.images) - MAX_IMAGES]:
                del self.images[far]
        self.viewport().update()

    def _request(self, number: int) -> None:
        scale = self.scale_for(number)
        if (number, scale) not in self._requested:
            self._requested.add((number, scale))
            self.viewer.request(number, scale, thumbnail=True)

    # ------------------------------------------------------------------ dibujo
    def paintEvent(self, _event) -> None:
        colors = theme.current()
        painter = QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), QColor(colors.panel))
        settled = not self._settle.isActive()
        accent = QColor(colors.accent)
        for number in self.visible_numbers():
            rect = self.rect_of(number)
            painter.fillRect(rect, QColor("white"))
            cached = self.images.get(number)
            if cached is not None:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(QRectF(rect), cached[1])  # de otro ancho se estira hasta que llega la nítida
            if settled and (cached is None or abs(cached[0] - self.scale_for(number)) > 1e-6):
                self._request(number)
            painter.setPen(QPen(QColor(0, 0, 0, 80)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            box = self.visible_box(number)
            if box is not None:
                fill = QColor(accent)
                fill.setAlpha(60)
                painter.fillRect(box, fill)
                painter.setPen(QPen(accent, 1.5))
                painter.drawRect(box.adjusted(0.75, 0.75, -0.75, -0.75))
            label = QRect(rect.left(), rect.bottom() + 3, rect.width(), self.label_height() - 2)
            if number == self.current:
                painter.fillRect(label, accent)
                painter.setPen(QColor(colors.accent_text))
            else:
                painter.setPen(QColor(colors.text))
            painter.drawText(label, Qt.AlignmentFlag.AlignCenter, str(number + 1))
        painter.end()

    # ------------------------------------------------------------------ ratón
    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        number = self.page_at(event.position())
        if number is None:
            return
        point = self.to_page(number, event.position())
        part = self.viewer.canvas.visible_part(number)
        if part is None or not part.contains(point):
            self.viewer.canvas.center_on(number, point)  # un clic fuera del recuadro lleva la vista ahí
            part = self.viewer.canvas.visible_part(number)
        if part is not None:
            self._grab = (number, point - part.topLeft())
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        point = event.position()
        if self._grab is not None and event.buttons() & Qt.MouseButton.LeftButton:
            number, offset = self._grab
            here = self.page_at(point)
            if here is not None and here != number:  # se ha llevado el recuadro a otra página
                number = here
                self._grab = (number, offset)
            self.viewer.canvas.show_at_top_left(number, self.to_page(number, point) - offset)
            return
        number = self.page_at(point)
        if number is None:
            self.viewport().unsetCursor()
            return
        box = self.visible_box(number)
        inside = box is not None and box.contains(point)
        self.viewport().setCursor(Qt.CursorShape.OpenHandCursor if inside else Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, _event) -> None:
        self._grab = None
        self.viewport().unsetCursor()
