"""La forma de onda del editor de audio: dónde se está, los segmentos y una regla de tiempos, con zoom.

Un clic va a ese momento. Arrastrar marca un segmento, y arrastrar el borde de uno lo corrige. Ctrl + rueda acerca o aleja
alrededor del ratón; la rueda sola, ya de cerca, se desplaza."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QScrollBar, QSizePolicy, QVBoxLayout, QWidget

from ..core import segments as marks
from ..core.i18n import tr
from . import theme
from .media_player import format_position

RULER_HEIGHT = 18
EDGE_GRAB_PX = 5  # a esta distancia de un borde, se arrastra el borde
DRAG_START_PX = 4  # menos que esto es un clic, no un segmento
ZOOM_STEP = 1.25
MIN_VIEW_MS = 200  # lo más cerca que se puede ver: 0,2 segundos en todo el ancho
FOLLOW_MARGIN = 0.1  # al seguir lo que suena, la vista salta para que quede a esta fracción del borde izquierdo
TICK_STEPS_MS = (10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000, 900000, 1800000, 3600000)
MIN_TICK_PX = 70  # entre dos marcas de la regla, al menos esto: que quepa el tiempo


class WaveformView(QWidget):
    seekRequested = Signal(int)
    segmentDrawn = Signal(int, int)
    edgeDragged = Signal(int, str, int)  # segmento, "start" o "end", milisegundo
    viewChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # el teclado es de la ventana: Espacio, I, O…
        self.waveform = None
        self.message = ""  # en lugar de la forma: que se está calculando, o por qué no la hay
        self.duration = 0
        self.position = 0
        self.segments: list[marks.Segment] = []
        self.pending: int | None = None
        self.view_start = 0.0
        self.view_length = 0.0  # 0: todo el audio
        self._press: QPointF | None = None
        self._drawing: tuple[int, int] | None = None  # el segmento que se está arrastrando, aún sin soltar
        self._edge: tuple[int, str] | None = None
        self._cache: QPixmap | None = None
        self._cache_key = None
        self.gain = 1.0  # el volumen de los efectos: la onda se dibuja como sonará, recortada arriba si satura
        self.fades: tuple[int, int, int, int] | None = None  # inicio, entrada en fundido, fin y salida, en el audio original

    def sizeHint(self) -> QSize:
        return QSize(640, 200)

    # ---------------------------------------------------------------- datos
    def set_waveform(self, waveform, message: str = "") -> None:
        self.waveform, self.message = waveform, message
        self._cache = None
        self.update()

    def set_duration(self, duration: int) -> None:
        self.duration = max(0, duration)
        self.view_start, self.view_length = 0.0, 0.0
        self._view_changed()

    def set_position(self, position: int, follow: bool = False) -> None:
        self.position = position
        if follow and self.view_length:
            start, length = self.visible_range()
            if not start <= position <= start + length:
                self.set_view(position - length * FOLLOW_MARGIN, length)
                return
        self.update()

    def set_effects(self, gain: float, fades: tuple[int, int, int, int] | None) -> None:
        if (gain, fades) != (self.gain, self.fades):
            self.gain, self.fades = gain, fades
            self._cache = None
            self.update()

    def set_segments(self, segments, pending: int | None) -> None:
        self.segments, self.pending = list(segments), pending
        self.update()

    # ---------------------------------------------------------------- vista
    @property
    def total(self) -> int:
        """Lo que mide el audio: lo que dice el reproductor o, si aún no lo dice, lo que mide la forma."""
        return self.duration or (self.waveform.duration_ms if self.waveform is not None else 0)

    def visible_range(self) -> tuple[float, float]:
        total = max(1, self.total)
        length = self.view_length if 0 < self.view_length < total else total
        return max(0.0, min(self.view_start, total - length)), length

    def set_view(self, start: float, length: float) -> None:
        total = self.total
        if total <= 0:
            return
        length = max(min(MIN_VIEW_MS, total), min(length, total))
        self.view_length = 0.0 if length >= total else length
        self.view_start = max(0.0, min(start, total - length))
        self._view_changed()

    def zoom(self, factor: float, around: float | None = None) -> None:
        """Acerca (factor > 1) o aleja, dejando quieto el momento `around`; sin él, el centro."""
        start, length = self.visible_range()
        if around is None:
            around = start + length / 2
        new_length = length / factor
        self.set_view(around - (around - start) * new_length / length, new_length)

    def zoom_fit(self) -> None:
        self.set_view(0, self.total)

    @property
    def zoomed(self) -> bool:
        return bool(self.view_length)

    def _view_changed(self) -> None:
        self._cache = None
        self.update()
        self.viewChanged.emit()

    def _wave_rect(self) -> QRect:
        return self.rect().adjusted(0, RULER_HEIGHT, 0, 0)

    def ms_at(self, x: float) -> int:
        start, length = self.visible_range()
        width = max(1, self.width())
        return int(round(max(0.0, min(self.total, start + x * length / width))))

    def x_of(self, ms: float) -> float:
        start, length = self.visible_range()
        return (ms - start) * self.width() / max(1.0, length)

    # ---------------------------------------------------------------- dibujo
    def _wave_pixmap(self, colors) -> QPixmap:
        rect = self._wave_rect()
        ratio = self.devicePixelRatioF()
        key = (id(self.waveform), self.visible_range(), rect.size(), ratio, colors.name, self.gain)
        if self._cache is not None and self._cache_key == key:
            return self._cache
        pixmap = QPixmap(max(1, int(rect.width() * ratio)), max(1, int(rect.height() * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        middle = rect.height() / 2
        painter.setPen(QPen(QColor(colors.border), 1))
        painter.drawLine(QPointF(0, middle), QPointF(rect.width(), middle))
        if self.waveform is not None:
            start, length = self.visible_range()
            columns = int(rect.width() * ratio)
            scale = (middle - 2) / 32768 * self.gain
            limit = middle - 2
            painter.setPen(QPen(QColor(colors.accent), 1 / ratio))
            for column, (low, high) in enumerate(self.waveform.columns(start, start + length, columns)):
                if low == high == 0:
                    continue
                x = column / ratio
                top, bottom = max(-limit, min(limit, high * scale)), max(-limit, min(limit, low * scale))
                painter.drawLine(QPointF(x, middle - top), QPointF(x, middle - bottom + 1 / ratio))
        painter.end()
        self._cache, self._cache_key = pixmap, key
        return pixmap

    def paintEvent(self, _event) -> None:
        colors = theme.current()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(colors.field))
        wave = self._wave_rect()
        self._paint_ruler(painter, colors)
        painter.drawPixmap(wave.topLeft(), self._wave_pixmap(colors))
        if self.waveform is None and self.message:
            painter.setPen(QColor(colors.dim))
            painter.drawText(wave.adjusted(12, 0, -12, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.message)
        self._paint_segments(painter, colors, wave)
        self._paint_fades(painter, colors, wave)
        if self.total:
            x = self.x_of(self.position)
            painter.fillRect(QRectF(x - 1, 0, 2, self.height()), QColor(colors.text))
        painter.setPen(QColor(colors.border))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def _paint_ruler(self, painter: QPainter, colors) -> None:
        painter.fillRect(QRect(0, 0, self.width(), RULER_HEIGHT), QColor(colors.panel))
        if not self.total:
            return
        start, length = self.visible_range()
        per_px = length / max(1, self.width())
        step = next((s for s in TICK_STEPS_MS if s / per_px >= MIN_TICK_PX), TICK_STEPS_MS[-1])
        painter.setPen(QColor(colors.dim))
        tick = int(start // step) * step
        while tick <= start + length:
            x = self.x_of(tick)
            painter.drawLine(QPointF(x, RULER_HEIGHT - 5), QPointF(x, RULER_HEIGHT))
            painter.drawText(QRectF(x + 3, 0, MIN_TICK_PX, RULER_HEIGHT - 2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             _tick_text(tick, step))
            tick += step

    def _paint_segments(self, painter: QPainter, colors, wave: QRect) -> None:
        shown = list(self.segments)
        if self._drawing is not None:
            shown.append(marks.Segment(*self._drawing))
        for segment in shown:
            left, right = self.x_of(segment.start), self.x_of(segment.end)
            band = QColor(colors.text)
            band.setAlpha(40 if segment.chosen else 14)
            painter.fillRect(QRectF(left, wave.top(), max(1.0, right - left), wave.height()), band)
            line = QColor(colors.text)
            line.setAlpha(230 if segment.chosen else 100)
            for x in (left, right - 2):
                painter.fillRect(QRectF(x, wave.top(), 2, wave.height()), line)
        if self.pending is not None:  # un inicio sin fin: una línea con una muesca hacia la derecha, como en la barra
            x = self.x_of(self.pending)
            accent = QColor(colors.text)
            painter.fillRect(QRectF(x, wave.top(), 2, wave.height()), accent)
            path = QPainterPath(QPointF(x, wave.top()))
            path.lineTo(x + 8, wave.top())
            path.lineTo(x, wave.top() + 8)
            painter.fillPath(path, accent)

    def _paint_fades(self, painter: QPainter, colors, wave: QRect) -> None:
        """Lo que el fundido apaga, sombreado: un triángulo que va de nada a todo el volumen, con su borde."""
        if self.fades is None:
            return
        start, fade_in, end, fade_out = self.fades
        shade = QColor(colors.field)  # la onda queda apagada donde el fundido la apaga
        shade.setAlpha(170)
        edge = QPen(QColor(colors.text), 1.5)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for begin, finish, rising in ((start, start + fade_in, True), (end - fade_out, end, False)):
            if finish - begin <= 0:
                continue
            left, right = self.x_of(begin), self.x_of(finish)
            top, bottom = wave.top(), wave.bottom()
            shaded = QPainterPath(QPointF(left, top))
            if rising:
                shaded.lineTo(right, top)
                shaded.lineTo(left, bottom)
            else:
                shaded.lineTo(right, top)
                shaded.lineTo(right, bottom)
            shaded.closeSubpath()
            painter.fillPath(shaded, shade)
            painter.setPen(edge)
            painter.drawLine(QPointF(left, bottom if rising else top), QPointF(right, top if rising else bottom))
        painter.restore()

    # ---------------------------------------------------------------- ratón
    def _edge_at(self, x: float) -> tuple[int, str] | None:
        best = None
        for index, segment in enumerate(self.segments):
            for edge, ms in (("start", segment.start), ("end", segment.end)):
                distance = abs(self.x_of(ms) - x)
                if distance <= EDGE_GRAB_PX and (best is None or distance < best[0]):
                    best = (distance, index, edge)
        return (best[1], best[2]) if best else None

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self.total:
            return super().mousePressEvent(event)
        self._press = event.position()
        self._edge = self._edge_at(event.position().x())

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        if self._press is None:
            self.setCursor(Qt.CursorShape.SizeHorCursor if self._edge_at(x) else Qt.CursorShape.IBeamCursor)
            return
        if self._edge is not None:
            self.edgeDragged.emit(self._edge[0], self._edge[1], self.ms_at(x))
            return
        if self._drawing is not None or abs(x - self._press.x()) >= DRAG_START_PX:
            first, second = self.ms_at(self._press.x()), self.ms_at(x)
            self._drawing = (min(first, second), max(first, second))
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._press is None:
            return super().mouseReleaseEvent(event)
        drawn, edge = self._drawing, self._edge
        self._press = self._drawing = self._edge = None
        if drawn is not None:
            if drawn[1] - drawn[0] >= marks.MIN_SEGMENT_MS:
                self.segmentDrawn.emit(*drawn)
            self.update()
        elif edge is None:
            self.seekRequested.emit(self.ms_at(event.position().x()))

    def wheelEvent(self, event) -> None:
        steps = event.angleDelta().y() / 120 or event.angleDelta().x() / 120
        if not steps or not self.total:
            return super().wheelEvent(event)
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(ZOOM_STEP ** steps, self.ms_at(event.position().x()))
        elif self.zoomed:
            start, length = self.visible_range()
            self.set_view(start - steps * length / 8, length)
        else:
            return super().wheelEvent(event)
        event.accept()

    def leaveEvent(self, event) -> None:
        self.unsetCursor()
        super().leaveEvent(event)


def _tick_text(ms: int, step: int) -> str:
    """Con marcas de menos de un segundo, las décimas o las centésimas; si no, como en los controles."""
    if step >= 1000:
        return format_position(ms)
    seconds, rest = divmod(ms, 1000)
    whole = format_position(seconds * 1000)
    return f"{whole}.{rest // 10:02d}" if step < 100 else f"{whole}.{rest // 100}"


class WaveformPanel(QWidget):
    """La forma de onda y, debajo, la barra para desplazarse cuando se ve de cerca."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.view = WaveformView()
        self.scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.scroll.setToolTip(tr("Desplazarse por el audio"))
        self.scroll.valueChanged.connect(self._scrolled)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.scroll)
        self._syncing = False
        self.view.viewChanged.connect(self._sync_scroll)
        self._sync_scroll()

    def _sync_scroll(self) -> None:
        start, length = self.view.visible_range()
        self._syncing = True
        try:
            self.scroll.setRange(0, max(0, int(self.view.total - length)) if self.view.zoomed else 0)
            self.scroll.setPageStep(max(1, int(length)))
            self.scroll.setSingleStep(max(1, int(length / 10)))
            self.scroll.setValue(int(start))
        finally:
            self._syncing = False
        self.scroll.setVisible(self.view.zoomed)

    def _scrolled(self, value: int) -> None:
        if not self._syncing:
            self.view.set_view(value, self.view.visible_range()[1])
