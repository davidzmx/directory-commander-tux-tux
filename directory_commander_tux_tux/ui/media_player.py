"""Reproductor de vídeo y audio del visor.

Se importa al abrir el primer archivo multimedia, porque iniciar Qt Multimedia lleva tiempo.
"""
from __future__ import annotations

import math
import weakref

from PySide6.QtCore import QMetaObject, QPointF, QPropertyAnimation, QRect, QRectF, QSize, QSizeF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QActionGroup, QColor, QLinearGradient, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer, QtVideo, QVideoFrame
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (QGraphicsOpacityEffect, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QMenu, QSizePolicy, QSlider,
                               QStackedWidget, QStyle, QToolButton, QVBoxLayout, QWidget)

from ..core import bar_buttons, segments as marks
from ..core.config import VOLUME_BOOST_MAX
from ..core.segments import Segment
from ..core.media_info import VIDEO_EXTENSIONS, read_media_info
from . import theme
from .audio_boost import AudioBoost
from .icons import themed
from ..core.i18n import tr

SEEK_MIN_WIDTH = 50
AREA_KEY_COLOR = "#f59e0b"  # las posiciones de un área que se mueve, en la barra de progreso
FRAME_COVER_MAX_MS = 3000
CROSSFADE_MS = 600  # lo que dura la transición suave entre dos vídeos de una lista  # si el archivo nuevo no da ningún fotograma, la foto del anterior no se queda más
DEFAULT_FRAME_US = 40000
# En estos, el reproductor solo llega a los fotogramas clave: un salto de «un fotograma» movería varios de golpe.
NO_FRAME_STEP_EXTENSIONS = {"ts", "m2ts", "wmv"}
STEP_TIMEOUT_MS = 1500  # si no llega fotograma (final del vídeo), no se queda esperando para siempre
LOOP_CHECK_MS = 15  # repitiendo un segmento: cada cuánto se mira si ya llegó a su fin, que la posición del reproductor llega a saltos


def format_position(milliseconds: int) -> str:
    seconds = max(0, milliseconds) // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def stop_player(player: QMediaPlayer) -> None:
    """Para el reproductor sin tener el GIL. Con el motor FFmpeg, `stop` destruye el audio en su propio hilo, y ese hilo pide el GIL
    mientras tiene un cerrojo de Qt que `stop` también necesita: si el GIL sigue tomado, los dos se esperan para siempre. PySide no
    suelta el GIL en `QMediaPlayer.stop`, pero sí en `invokeMethod`."""
    QMetaObject.invokeMethod(player, "stop", Qt.ConnectionType.DirectConnection)


def frame_index_at(time_us: float, first_frame_us: int, interval_us: float) -> int:
    """Número del fotograma que se ve en ese momento. El pequeño margen es porque los tiempos llegan redondeados."""
    return max(0, math.floor((time_us - first_frame_us) / interval_us + 0.01))


def frame_middle_ms(index: int, first_frame_us: int, interval_us: float) -> int:
    """Milisegundo del centro de un fotograma. El reproductor no sabe avanzar de uno en uno, pero muestra el
    fotograma que contiene la posición pedida; apuntando al centro, el redondeo no cae en el de al lado."""
    return math.floor((first_frame_us + (index + 0.5) * interval_us) / 1000)


class ClickSlider(QSlider):
    """Control dibujado aparte. Pulsar o arrastrar lleva directamente a ese punto."""

    def _go_to(self, event) -> None:
        if self.maximum() > self.minimum():
            # Con el control pulsado, setValue ya emite sliderMoved.
            self.setValue(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), max(0, int(event.position().x())), self.width()))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self._go_to(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._go_to(event)

    def mouseReleaseEvent(self, event) -> None:
        self.setSliderDown(False)


class SeekSlider(ClickSlider):
    """Barra de progreso con el tiempo escrito encima: transcurrido a la izquierda; restante y total a la derecha.
    Los segmentos marcados se ven como tramos entre dos líneas; los que no están elegidos, más tenues."""

    segments: list[Segment] = []
    pending: int | None = None  # el inicio de un segmento que aún no tiene fin
    area_keys: list[int] = []  # los momentos en que se fijó dónde está un área que se mueve con el vídeo
    edgeDragged = Signal(int, str, int)  # segmento, "start" o "end", posición: se está arrastrando ese borde
    EDGE_GRAB = 5  # a cuántos píxeles de un borde se puede agarrar

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.setMouseTracking(True)  # para cambiar el cursor al pasar por un borde
        self._dragging: tuple[int, str] | None = None

    def _area(self) -> QRect:
        return self.rect().adjusted(0, 1, -1, -2)

    def edge_at(self, x: float) -> tuple[int, str] | None:
        """El borde de segmento que hay bajo ese punto, si lo hay: el más cercano."""
        if not self.segments or self.maximum() <= self.minimum():
            return None
        area = self._area()
        found = None
        best = self.EDGE_GRAB + 1
        for index, segment in enumerate(self.segments):
            for edge, value in (("start", segment.start), ("end", segment.end)):
                distance = abs(self._x_of(area, value) - x)
                if distance < best:
                    best, found = distance, (index, edge)
        return found

    def _value_at(self, x: float) -> int:
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), max(0, int(x)), self.width())

    def area_key_at(self, x: float) -> int | None:
        """La posición del área que hay bajo ese punto, si la hay: pulsarla lleva justo a ese momento, para cambiarla."""
        if not self.area_keys or self.maximum() <= self.minimum():
            return None
        area = self._area()
        near = [(abs(self._x_of(area, value) - x), value) for value in self.area_keys]
        distance, value = min(near)
        return value if distance <= self.EDGE_GRAB else None

    def mousePressEvent(self, event) -> None:
        edge = self.edge_at(event.position().x()) if event.button() == Qt.MouseButton.LeftButton else None
        if edge is None:
            key = self.area_key_at(event.position().x()) if event.button() == Qt.MouseButton.LeftButton else None
            if key is None:
                super().mousePressEvent(event)
            else:
                self.setSliderDown(True)
                self.setValue(key)  # con el control pulsado, emite sliderMoved
            return
        self._dragging = edge  # se arrastra el borde, no la posición; pulsarlo sin moverlo no lo cambia

    def mouseMoveEvent(self, event) -> None:
        if self._dragging is not None:
            self.edgeDragged.emit(*self._dragging, self._value_at(event.position().x()))
            return
        if not event.buttons():
            near = self.edge_at(event.position().x()) is not None
            self.setCursor(Qt.CursorShape.SizeHorCursor) if near else self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = None
        super().mouseReleaseEvent(event)

    def _x_of(self, area: QRect, value: int) -> int:
        return area.left() + round(area.width() * (value - self.minimum()) / (self.maximum() - self.minimum()))

    def elapsed_text(self) -> str:
        return format_position(self.value())

    def remaining_text(self) -> str:
        return f"-{format_position(self.maximum() - self.value())} / {format_position(self.maximum())}"

    def sizeHint(self) -> QSize:
        return QSize(120, 22)

    def paintEvent(self, _event) -> None:
        colors = theme.current()
        painter = QPainter(self)
        area = self.rect().adjusted(0, 1, -1, -2)
        painter.fillRect(area, QColor(colors.field))
        if self.maximum() > self.minimum():
            position = self._x_of(area, self.value())
            if not self.segments:
                painter.fillRect(QRect(area.left(), area.top(), position - area.left(), area.height()), QColor(colors.accent))
            else:
                # Con segmentos, lo reproducido se cuenta desde el inicio del segmento en que se está: colorear desde el principio
                # del vídeo no diría nada del bucle.
                inside = False
                for segment in self.segments:
                    start, end = self._x_of(area, segment.start), self._x_of(area, segment.end)
                    line = QColor(colors.text)
                    band = QColor(colors.text)
                    band.setAlpha(45 if segment.chosen else 15)
                    line.setAlpha(255 if segment.chosen else 110)
                    painter.fillRect(QRect(start, area.top(), max(1, end - start), area.height()), band)
                    if segment.start <= self.value() <= segment.end:
                        inside = True
                        painter.fillRect(QRect(start, area.top(), position - start, area.height()), QColor(colors.accent))
                    for x in (start, end - 2):
                        painter.fillRect(QRect(x, area.top() - 1, 3, area.height() + 2), line)
                if not inside:  # fuera de los segmentos, al menos se ve dónde está
                    painter.fillRect(QRect(position - 1, area.top(), 2, area.height()), QColor(colors.accent))
            if self.pending is not None:  # un inicio sin fin: una línea con una muesca hacia la derecha
                x = self._x_of(area, self.pending)
                painter.fillRect(QRect(x, area.top() - 1, 3, area.height() + 2), QColor(colors.accent))
                painter.fillRect(QRect(x, area.top() - 1, 7, 3), QColor(colors.accent))
            if self.area_keys:  # las posiciones del área: rombos pequeños abajo
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor(colors.field), 1))
                painter.setBrush(QColor(AREA_KEY_COLOR))
                half = 4
                for value in self.area_keys:
                    x, y = self._x_of(area, value), area.bottom() - half
                    painter.drawPolygon(QPolygonF([QPointF(x, y - half), QPointF(x + half, y), QPointF(x, y + half), QPointF(x - half, y)]))
                painter.restore()
        painter.setPen(QColor(colors.border))
        painter.drawRect(area)
        painter.setPen(QColor(colors.text))
        inner = area.adjusted(5, 0, -5, 0)
        metrics = self.fontMetrics()
        elapsed, remaining = self.elapsed_text(), self.remaining_text()
        if metrics.horizontalAdvance(elapsed) <= inner.width():  # en poco espacio, lo primero que se quita es lo restante
            painter.drawText(inner, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elapsed)
        if metrics.horizontalAdvance(elapsed) + metrics.horizontalAdvance(remaining) + 8 <= inner.width():
            painter.drawText(inner, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, remaining)


NORMAL_VOLUME = 100
BOOST_MAX_DEFAULT = 200  # por encima de 100 el audio pasa por AudioBoost: ganancia con limitador
VOLUME_WIDTH = 46  # hasta 200; por encima, el control se alarga para que lo normal no quede en unos pocos píxeles


_players: "weakref.WeakSet[MediaPlayer]" = weakref.WeakSet()  # los abiertos: el botón del refuerzo cambia todos a la vez


def volume_limit(config, allowed: bool | None = None) -> int:
    """El máximo del control: 100 si no se permite pasar de ahí (lo de serie) o el elegido en Preferencias.
    Con `allowed`, como si la opción estuviera así."""
    if not (config.get("viewer_volume_boost") is True if allowed is None else allowed):
        return NORMAL_VOLUME
    try:
        top = int(config.get("viewer_volume_max", BOOST_MAX_DEFAULT))
    except (TypeError, ValueError):
        top = BOOST_MAX_DEFAULT
    return max(VOLUME_BOOST_MAX[0], min(VOLUME_BOOST_MAX[1], top))


def volume_gain(value: int) -> float:
    """El oído no percibe el volumen de forma lineal: con la curva, el centro del control suena a medio volumen.
    Por encima de 100 sigue la misma curva: 150 es ×2,25 y 200, ×4."""
    return (max(0, value) / NORMAL_VOLUME) ** 2


class VolumeSlider(ClickSlider):
    """Volumen en forma de cuña, que crece hacia la derecha, con el porcentaje escrito encima. Lo que pasa de 100 va en un
    degradado de verde a rojo, tras una marca; hay otra cada 100 (200, 300). Un clic en una marca deja el volumen en ella."""

    MARK_GRAB = 3  # a cuántos píxeles de una marca el clic cuenta como suyo
    BOOST_COLORS = ("#4caf50", "#e6c229", "#d62f2f")  # el degradado de lo que pasa de 100, como en los reproductores conocidos

    def _x_of(self, value: int) -> float:
        span = max(1, self.maximum() - self.minimum())
        return (self.width() - 1.0) * (value - self.minimum()) / span

    def marks(self) -> list[int]:
        return list(range(NORMAL_VOLUME, self.maximum(), NORMAL_VOLUME)) if self.maximum() > NORMAL_VOLUME else []

    def mark_x(self) -> float | None:
        return self._x_of(NORMAL_VOLUME) if self.marks() else None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            x = event.position().x()
            near = [mark for mark in self.marks() if abs(x - self._x_of(mark)) <= self.MARK_GRAB]
            if near:
                self.setSliderDown(True)  # arrastrando desde ahí, sigue como siempre
                self.setValue(min(near, key=lambda mark: abs(x - self._x_of(mark))))
                return
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        colors = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        width, height = self.width() - 1.0, self.height() - 3.0
        wedge = QPolygonF([QPointF(0, height), QPointF(width, height), QPointF(width, 1)])
        painter.setBrush(QColor(colors.border))
        painter.drawPolygon(wedge)
        level, normal = self._x_of(self.value()), min(width, self._x_of(NORMAL_VOLUME))
        painter.setClipRect(QRectF(0, 0, min(level, normal), self.height()))
        painter.setBrush(QColor(colors.accent))
        painter.drawPolygon(wedge)
        if level > normal:
            gradient = QLinearGradient(normal, 0, width, 0)
            for stop, color in zip((0.0, 0.5, 1.0), self.BOOST_COLORS):
                gradient.setColorAt(stop, QColor(color))
            painter.setClipRect(QRectF(normal, 0, level - normal + 0.5, self.height()))
            painter.setBrush(gradient)
            painter.drawPolygon(wedge)
        painter.setClipping(False)
        painter.setPen(QPen(QColor(colors.text), 1))
        for mark in self.marks():
            x = round(self._x_of(mark))
            painter.drawLine(x, 0, x, self.height())
        font = painter.font()
        font.setPixelSize(max(8, round(self.height() * 0.42)))
        painter.setFont(font)
        painter.drawText(QRectF(1, 0, width * 0.75, self.height() * 0.55), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                         f"{self.value()}%")


class SmoothVideoItem(QGraphicsVideoItem):
    """El vídeo, reducido con buena calidad. Qt lo dibuja escalado tomando cuatro píxeles vecinos por cada punto de la pantalla:
    al ampliar se ve bien, pero al reducir mucho (un vídeo de 1080 en una ventana pequeña) las líneas finas y los bordes se ven
    en escalera. Aquí, si se reduce, el fotograma se pasa antes al tamaño de la pantalla promediando todos sus píxeles, como
    en el visor de imágenes; cuesta menos de un milisegundo con un vídeo de 1080 y unos dos con uno 4K."""

    held: QVideoFrame | None = None  # el último fotograma que se vio

    def forget_frame(self) -> None:
        self.held = None
        self.update()

    def paint(self, painter: QPainter, option, widget=None) -> None:
        frame = self.videoSink().videoFrame()
        if frame.isValid():
            self.held = frame
        elif self.held is not None:
            # Al terminar un vídeo o cambiar de archivo, Qt vacía la imagen (se vería negra) hasta el primer fotograma del
            # siguiente. Mientras tanto se sigue viendo el último.
            frame = self.held
        if not frame.isValid() or frame.rotation() != QtVideo.Rotation.None_ or frame.mirrored():
            super().paint(painter, option, widget)  # girado o reflejado en el propio archivo: lo resuelve Qt
            return
        image = frame.toImage()
        if image.isNull():
            super().paint(painter, option, widget)
            return
        target = self.boundingRect()
        device = painter.deviceTransform()
        scale = abs(device.m11() * device.m22() - device.m12() * device.m21()) ** 0.5  # cuánto se amplía o reduce en la pantalla
        scale *= target.width() / max(1, image.width())
        if 0 < scale < 1:
            image = image.scaled(max(1, round(image.width() * scale)), max(1, round(image.height() * scale)),
                                 Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)  # ampliar o el ajuste fino que queda: suave
        painter.drawImage(target, image)
        painter.restore()


class TransformableVideoWidget(QGraphicsView):
    """Superficie de vídeo que permite rotación continua en múltiplos de 90° y volteo horizontal y vertical."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.video_item = SmoothVideoItem()
        self.scene_.addItem(self.video_item)
        self.setStyleSheet("background: black; border: none;")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.rotation: int = 0
        self.flip_h: bool = False
        self.flip_v: bool = False
        self._frame_size = QSizeF(0, 0)
        self.videoSink().videoFrameChanged.connect(self._on_frame)
        self.video_item.nativeSizeChanged.connect(self._on_native_size)

    def videoSink(self):
        return self.video_item.videoSink()

    def _on_native_size(self, size: QSizeF) -> None:
        if size.isValid() and not size.isEmpty():
            self._frame_size = size
            self._update_transform()

    def _on_frame(self, frame: QVideoFrame) -> None:
        if frame.isValid():
            size = QSizeF(frame.width(), frame.height())
            if self._frame_size != size:
                self._frame_size = size
                self._update_transform()

    def set_rotation(self, angle: int) -> None:
        self.rotation = angle % 360
        self._update_transform()

    def rotate_by(self, delta: int) -> None:
        self.set_rotation(self.rotation + delta)

    def set_flip_horizontal(self, flip: bool) -> None:
        self.flip_h = flip
        self._update_transform()

    def toggle_flip_horizontal(self) -> None:
        self.set_flip_horizontal(not self.flip_h)

    def set_flip_vertical(self, flip: bool) -> None:
        self.flip_v = flip
        self._update_transform()

    def toggle_flip_vertical(self) -> None:
        self.set_flip_vertical(not self.flip_v)

    def reset_transform(self) -> None:
        self.rotation = 0
        self.flip_h = False
        self.flip_v = False
        self._update_transform()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_transform()

    def _update_transform(self) -> None:
        size = self._frame_size
        if not size.isValid() or size.isEmpty():
            size = self.video_item.nativeSize()
        if not size.isValid() or size.isEmpty():
            return
        w, h = size.width(), size.height()
        self.video_item.setPos(0, 0)
        self.video_item.setSize(size)
        self.video_item.setTransformOriginPoint(w / 2.0, h / 2.0)

        t = QTransform()
        sx = -1.0 if self.flip_h else 1.0
        sy = -1.0 if self.flip_v else 1.0
        t.scale(sx, sy)
        t.rotate(self.rotation)
        self.video_item.setTransform(t)

        rect = self.video_item.mapToScene(self.video_item.boundingRect()).boundingRect()
        self.setSceneRect(rect)
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)

    def installEventFilter(self, filter_obj) -> None:
        super().installEventFilter(filter_obj)
        self.viewport().installEventFilter(filter_obj)

    def removeEventFilter(self, filter_obj) -> None:
        super().removeEventFilter(filter_obj)
        self.viewport().removeEventFilter(filter_obj)


class MediaPlayer(QWidget):
    failed = Signal(str)
    customizeRequested = Signal()  # clic derecho en los controles → Personalizar…
    playbackRateChanged = Signal(float)
    orientationChanged = Signal()
    segmentChanged = Signal()
    finished = Signal()  # llegó al final sin repetir: la lista de reproducción decide qué viene después
    pinToggled = Signal(bool)  # fijar los controles en pantalla completa

    def __init__(self, config, parent=None, windowed: bool = False, audio: bool = False) -> None:
        """`windowed` es el reproductor de la ventana de vídeo: con fotograma a fotograma y siempre reproduciendo
        al abrir, así que sin Auto; el ajuste de repetir es aparte y empieza activado. Con `audio`, el del editor de audio:
        sin fotogramas ni pantalla completa, y su propio ajuste de repetir, que empieza desactivado."""
        super().__init__(parent)
        self.config = config
        self.windowed = windowed
        self.audio_only = audio
        self.path: str | None = None
        self._resume_at = 0
        self._cover: QPixmap | None = None
        self._steps_left = 0
        self._step_index: int | None = None  # fotograma al que se está saltando; None si no hay salto en curso
        self._first_frame_us: int | None = None  # no siempre es 0: algunos vídeos empiezan un poco después
        self._seen_interval = 0
        self._file_rate: float | None = None
        self._playback_rate: float = 1.0
        self._step_timer = QTimer(self, singleShot=True, interval=STEP_TIMEOUT_MS)
        self._step_timer.timeout.connect(self._finish_steps)
        # Segmentos entre dos marcas, en milisegundos. Los elegidos pueden repetirse en bucle, uno tras otro.
        self.segments: list[Segment] = []
        self.pending_start: int | None = None
        self.loop_segment = False
        self.loops_override: bool | None = None  # con la lista de reproducción, ella decide si se repite; None: el botón Repetir
        self._loop_timer = QTimer(self, interval=LOOP_CHECK_MS)
        self._loop_timer.timeout.connect(lambda: self._keep_in_segment(self.player.position()))

        self.audio = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.boost = AudioBoost(self.player, self.audio, self)
        self._boost_unavailable = False  # el motor de vídeo no entrega el audio decodificado: no se pasa de 100
        self.boost.unsupported.connect(self._boost_not_supported)
        self.video = TransformableVideoWidget()
        self.player.setVideoOutput(self.video.video_item)

        self.cover = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.cover.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.caption = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.caption.setWordWrap(True)
        policy = self.caption.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.caption.setSizePolicy(policy)
        self.audio_page = QWidget()
        audio_layout = QVBoxLayout(self.audio_page)
        audio_layout.addWidget(self.cover, 1)
        audio_layout.addWidget(self.caption)
        # Mientras llega el primer fotograma: el widget de vídeo seguiría mostrando el último del archivo anterior.
        self.waiting_page = QWidget()
        self.waiting_page.setStyleSheet("background: black;")
        self._waiting_frame = False
        self.video.videoSink().videoFrameChanged.connect(self._frame_arrived)
        # Al cambiar de archivo, Qt vacía el vídeo (un fotograma vacío, que se ve negro) hasta que llega el primero del nuevo:
        # una décima de segundo en negro. Al pasar de uno a otro en una lista, una foto del último lo tapa mientras tanto.
        self.frame_cover = QLabel(self.video.viewport())
        self.frame_cover.setScaledContents(True)
        self.frame_cover.hide()
        # Transición suave: la foto del anterior se desvanece sobre el nuevo en lugar de desaparecer de golpe.
        self._cover_fade = QGraphicsOpacityEffect(self.frame_cover)
        self._cover_fade.setOpacity(1.0)
        self.frame_cover.setGraphicsEffect(self._cover_fade)
        self._fade_animation = QPropertyAnimation(self._cover_fade, b"opacity", self)
        self._fade_animation.setDuration(CROSSFADE_MS)
        self._fade_animation.setStartValue(1.0)
        self._fade_animation.setEndValue(0.0)
        self._fade_animation.finished.connect(self.drop_frame_cover)
        self._fade_next = False
        self._cover_timer = QTimer(self, singleShot=True, interval=FRAME_COVER_MAX_MS, timeout=self.drop_frame_cover)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.video)
        self.pages.addWidget(self.audio_page)
        self.pages.addWidget(self.waiting_page)

        self.seek = SeekSlider(Qt.Orientation.Horizontal)
        self.seek.setToolTip(tr("Posición"))
        self.seek.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.seek.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.seek.edgeDragged.connect(self._edge_dragged)
        self.play_button = self._button(tr("Reproducir o pausar"), self.toggle_play)
        self.stop_button = self._button(tr("Detener y volver al principio"), self.stop)
        self.repeat_button = self._button(tr("Repetir"), self._set_repeat)
        self.repeat_button.setCheckable(True)
        self.speed_button = QToolButton()
        self.speed_button.setAutoRaise(True)
        self.speed_button.setText(f"{self._playback_rate:g}x")
        self.speed_button.setToolTip(tr("Velocidad de reproducción"))
        self.speed_button.setIconSize(QSize(16, 16))
        self.speed_button.setFixedSize(38, 22)
        self.speed_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.speed_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.speed_button.setMenu(self.create_speed_menu(self.speed_button))
        self.back_button = self.forward_button = None
        if windowed and not audio:
            self.back_button = self._button(tr("Fotograma anterior (←)"), lambda: self.step_frame(-1))
            self.forward_button = self._button(tr("Fotograma siguiente (→)"), lambda: self.step_frame(1))
            self.back_button.setAutoRepeat(True)
            self.forward_button.setAutoRepeat(True)
        self.pin_button = None
        self.pin_allowed = False  # la chincheta solo tiene sentido en pantalla completa
        self._floating = False  # en pantalla completa, los controles van encima del vídeo y no le quitan sitio
        if windowed and not audio:
            self.pin_button = self._button(tr("Fijar los controles en pantalla completa: no se ocultan"), lambda checked: self.pinToggled.emit(checked))
            self.pin_button.setCheckable(True)
        self.auto_button = None
        if not windowed:
            self.auto_button = self._button(tr("Reproducir automáticamente al seleccionar un archivo"), self._set_autoplay)
            self.auto_button.setText("Auto")
            self.auto_button.setCheckable(True)
            self.auto_button.setFixedSize(38, 22)
        self.mute_button = self._button(tr("Silenciar"), self._set_muted)
        self.mute_button.setCheckable(True)
        self.boost_button = self._button(tr("Volumen por encima del 100 %"), self._set_boost_allowed)
        self.boost_button.setCheckable(True)
        _players.add(self)
        self.volume = VolumeSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, NORMAL_VOLUME)
        self.volume.setFixedSize(VOLUME_WIDTH, 22)
        self.volume.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.volume.setToolTip(tr("Volumen"))
        self.volume.valueChanged.connect(self._set_volume)

        # Los controles no fijan el ancho mínimo del visor: en poco espacio se ocultan los menos necesarios.
        self.controls = QWidget()
        self.controls.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.controls.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.controls.customContextMenuRequested.connect(lambda position: self.build_controls_menu().exec(self.controls.mapToGlobal(position)))
        controls = QHBoxLayout(self.controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(2)
        self._arrange_controls()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 4)
        layout.setSpacing(2)
        layout.addWidget(self.pages, 1)
        layout.addWidget(self.controls)

        self.player.positionChanged.connect(self._position_changed)
        self.player.durationChanged.connect(self._duration_changed)
        self.player.playbackStateChanged.connect(lambda _state: self.apply_icons())
        self.player.playbackStateChanged.connect(lambda _state: self._update_loop_timer())
        self.player.mediaStatusChanged.connect(self._status_changed)
        self.player.hasVideoChanged.connect(self._show_page)
        self.player.metaDataChanged.connect(self._metadata_changed)
        self.player.errorOccurred.connect(lambda _error, message: self.failed.emit(message))
        self.player.errorOccurred.connect(lambda *_args: self.drop_frame_cover())
        self.apply_icons()

    def build_controls_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction(themed("prefs"), tr("Personalizar…"), self.customizeRequested.emit)
        return menu

    def _button(self, tooltip: str, slot) -> QToolButton:
        button = QToolButton()
        button.setAutoRaise(True)
        button.setToolTip(tooltip)
        button.setIconSize(QSize(16, 16))
        button.setFixedSize(24, 22)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # el teclado debe seguir en la lista de archivos
        button.clicked.connect(slot)
        return button

    # ---------------------------------------------------------------- archivo
    def load(self, path: str, play: bool | None = None, keep_frame: bool = False, fade: bool = False) -> None:
        """Abre un archivo y, según `play` o, sin él, según el ajuste Auto, empieza a reproducirlo.
        Con `keep_frame`, como al pasar de un vídeo a otro en una lista, se sigue viendo el último fotograma hasta que llega
        el primero del nuevo, en lugar de un fondo negro."""
        self._load_settings()
        self._keep_frame = keep_frame
        self._fade_next = keep_frame and fade  # con `fade`, el último fotograma se desvanece sobre el nuevo
        self.path = path
        self._resume_at = 0
        self._reset_display()
        self._show_step_availability()
        extension = path.rsplit(".", 1)[-1].lower()
        self.pages.setCurrentWidget(self.video if extension in VIDEO_EXTENSIONS else self.audio_page)
        self._open(play=bool(self.config.get("viewer_autoplay", True)) if play is None else play)

    @property
    def can_step_frames(self) -> bool:
        return bool(self.path) and self.path.rsplit(".", 1)[-1].lower() not in NO_FRAME_STEP_EXTENSIONS

    def _show_step_availability(self) -> None:
        if self.back_button is None:
            return
        for button, label in ((self.back_button, tr("Fotograma anterior (←)")), (self.forward_button, tr("Fotograma siguiente (→)"))):
            button.setEnabled(self.can_step_frames)
            button.setToolTip(label if self.can_step_frames else tr("Este formato no permite ir de fotograma en fotograma"))

    def _open(self, play: bool) -> None:
        if self.pages.currentWidget() is self.video and not getattr(self, "_keep_frame", False):
            self.pages.setCurrentWidget(self.waiting_page)
        self._waiting_frame = self.pages.currentWidget() is self.waiting_page
        if getattr(self, "_keep_frame", False) and self.pages.currentWidget() is self.video and self.video.video_item.held is not None:
            self._cover_last_frame()
        self._switching = True  # mientras cambia de archivo, Qt dice un instante que no hay vídeo
        try:
            self.player.setSource(QUrl.fromLocalFile(self.path))
        finally:
            self._switching = False
        if play:
            self.player.play()
        else:
            self.player.pause()  # carga el archivo y muestra el primer fotograma

    def clear(self) -> None:
        self.path = None
        self._resume_at = 0
        self._unload()

    def release(self) -> None:
        """Suelta el archivo para que se pueda modificar: en Windows queda bloqueado mientras está abierto.
        El botón de reproducir lo vuelve a abrir en el mismo punto."""
        if self.has_source:
            self._resume_at = self.player.position()
            self._unload()

    def _unload(self) -> None:
        self._finish_steps()
        stop_player(self.player)
        self.player.setSource(QUrl())
        self.drop_frame_cover()
        self.video.video_item.forget_frame()  # cerrado: no hay último fotograma que mantener
        self.video.videoSink().setVideoFrame(QVideoFrame())

    def _cover_last_frame(self) -> None:
        viewport = self.video.viewport()
        self.frame_cover.setPixmap(viewport.grab())  # antes de cambiar de archivo: todavía se ve el último fotograma
        self.frame_cover.setGeometry(viewport.rect())
        self._fade_animation.stop()
        self._cover_fade.setOpacity(1.0)
        self.frame_cover.show()
        self.frame_cover.raise_()
        self._cover_timer.start()

    def _new_frame_shown(self) -> None:
        """Ya llega el vídeo nuevo: la foto del anterior se quita, de golpe o desvaneciéndose."""
        if self.frame_cover.isHidden() or self._fade_animation.state() == QPropertyAnimation.State.Running:
            return
        if self._fade_next:
            self._cover_timer.stop()
            self._fade_animation.start()
        else:
            self.drop_frame_cover()

    def drop_frame_cover(self) -> None:
        self._cover_timer.stop()
        self._fade_animation.stop()
        if not self.frame_cover.isHidden():
            self.frame_cover.hide()
            self.frame_cover.clear()
        self._cover_fade.setOpacity(1.0)

    def _frame_arrived(self, frame: QVideoFrame) -> None:
        if not frame.isValid():
            return
        self._new_frame_shown()  # ya se ve el nuevo: se pinta a la vez que desaparece la foto, sin nada en medio
        if self._waiting_frame and self.has_source:
            self._waiting_frame = False
            self.pages.setCurrentWidget(self.video)
        if self._first_frame_us is None and not self._resume_at:
            self._first_frame_us = frame.startTime()
        self._seen_interval = max(self._seen_interval, frame.endTime() - frame.startTime())
        if self._step_index is not None:
            self._next_step()

    @property
    def has_source(self) -> bool:
        return not self.player.source().isEmpty()

    def stop(self) -> None:
        self._resume_at = 0
        if self.has_source:
            stop_player(self.player)

    def toggle_play(self) -> None:
        if not self.has_source:
            if self.path:
                self._open(play=True)
        elif self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    # ---------------------------------------------------------------- fotograma a fotograma
    def current_frame(self) -> QVideoFrame:
        return self.video.videoSink().videoFrame()

    def frame_interval_us(self) -> float:
        """Lo que dura un fotograma. Qt no da la velocidad de todos los formatos: entonces se lee del archivo y,
        si tampoco está ahí, se usa lo que duran los fotogramas vistos."""
        rate = self.player.metaData().value(QMediaMetaData.Key.VideoFrameRate)
        if not isinstance(rate, (int, float)) or rate <= 0:
            if self._file_rate is None and self.path:
                info = read_media_info(self.path, self.config.get("ffmpeg_dir", ""))
                self._file_rate = info.frame_rate if info is not None else 0.0
            rate = self._file_rate or 0.0
        return 1000000 / rate if rate > 0 else self._seen_interval or DEFAULT_FRAME_US

    def step_frame(self, delta: int) -> None:
        """Pausa y salta `delta` fotogramas. Cada salto espera al fotograma anterior: las pulsaciones rápidas se acumulan."""
        if not self.can_step_frames:
            return
        if not self.has_source:
            if self.path:
                self._open(play=False)
            return
        self.player.pause()
        self._steps_left += delta
        if self._step_index is None:
            self._next_step()

    def _next_step(self) -> None:
        frame = self.current_frame()
        if not self._steps_left or not frame.isValid():
            self._finish_steps()
            return
        first = self._first_frame_us or 0
        interval = self.frame_interval_us()
        index = self._step_index
        if index is None:
            index = frame_index_at(max(self.player.position() * 1000, frame.startTime()), first, interval)
        forward = self._steps_left > 0
        index += 1 if forward else -1
        target = frame_middle_ms(index, first, interval)
        # Pedir el final detendría el vídeo y lo llevaría al principio.
        if index < 0 or (forward and target >= self.player.duration()):
            self._finish_steps()
            return
        self._steps_left += -1 if forward else 1
        self._step_index = index
        self._step_timer.start()
        self.player.setPosition(target)

    def _finish_steps(self) -> None:
        self._step_timer.stop()
        self._steps_left = 0
        self._step_index = None

    # ---------------------------------------------------------------- ajustes
    def _load_settings(self) -> None:
        if self.auto_button is not None:
            self.auto_button.setChecked(bool(self.config.get("viewer_autoplay", True)))
        self.repeat_button.setChecked(bool(self.config.get(self._repeat_setting, self.windowed and not self.audio_only)))
        self._apply_repeat()
        self.mute_button.setChecked(bool(self.config.get("viewer_muted", False)))
        self.audio.setMuted(self.mute_button.isChecked())
        self._apply_volume_range()
        self.volume.setValue(max(0, min(self.volume.maximum(), int(self.config.get("viewer_volume", 80)))))
        self._apply_volume()
        self.apply_icons()

    def _set_autoplay(self, checked: bool) -> None:
        self.config["viewer_autoplay"] = checked

    @property
    def _repeat_setting(self) -> str:
        if self.audio_only:
            return "audio_window_repeat"
        return "video_window_repeat" if self.windowed else "viewer_repeat"

    def _set_repeat(self, checked: bool) -> None:
        self.config[self._repeat_setting] = checked
        self._apply_repeat()

    def _apply_repeat(self) -> None:
        repeat = self.repeat_button.isChecked() if self.loops_override is None else self.loops_override
        loops = QMediaPlayer.Loops.Infinite if repeat else QMediaPlayer.Loops.Once
        self.player.setLoops(loops.value if hasattr(loops, "value") else loops)

    def _set_muted(self, checked: bool) -> None:
        self.config["viewer_muted"] = checked
        self.audio.setMuted(checked)
        self.boost.set_muted(checked)
        self.apply_icons()

    def _set_volume(self, value: int) -> None:
        self.config["viewer_volume"] = value
        self._apply_volume()

    def _set_boost_allowed(self, checked: bool) -> None:
        """El botón junto al de silencio: lo mismo que la opción de Preferencias, para todos los reproductores abiertos."""
        self.config["viewer_volume_boost"] = checked
        for player in list(_players):
            if player.config is not self.config:
                continue
            try:
                player._apply_volume_range()
                player._apply_volume()
            except RuntimeError:  # la ventana ya se cerró y Qt la destruyó
                _players.discard(player)

    def _apply_volume_range(self) -> None:
        """Lo elegido en Preferencias: sin permitir pasar del 100, el control acaba ahí, como antes."""
        top = volume_limit(self.config)
        allowed = self.config.get("viewer_volume_boost") is True
        self.boost_button.setChecked(allowed)
        top_allowed = volume_limit(self.config, allowed=True)
        self.boost_button.setToolTip(tr("Volumen por encima del 100 %: desactivado") if not allowed else
                                     tr("Volumen por encima del 100 %: hasta el {percent} %", percent=top_allowed))
        self.volume.setFixedWidth(VOLUME_WIDTH + max(0, round((top - BOOST_MAX_DEFAULT) * 0.12)))
        self.volume.setMaximum(top)  # si el volumen pasaba del nuevo máximo, baja a él y se guarda
        self.volume.update()

    def _apply_volume(self) -> None:
        """Hasta 100, el volumen de Qt. Por encima, si se puede, el audio pasa por la ganancia con limitador."""
        if not hasattr(self, "volume"):
            return  # aún se está montando: se aplica al cargar los ajustes
        value = self.volume.value()
        gain = volume_gain(value)
        boosted = value > NORMAL_VOLUME and self._playback_rate == 1.0 and not self._boost_unavailable
        if boosted:
            self.boost.set_gain(gain)
            self.boost.set_muted(self.audio.isMuted())
            self.boost.activate()
            self.audio.setVolume(0.0)  # sigue conectada, callada: lo que se oye sale por el refuerzo
        else:
            self.boost.deactivate()
            self.audio.setVolume(min(1.0, gain))
        tip = tr("Volumen: {percent} %", percent=value)
        if self.volume.maximum() > NORMAL_VOLUME:
            tip += "\n" + tr("Un clic en la marca vuelve al 100 %")
        if value > NORMAL_VOLUME and not boosted:
            tip += "\n" + (tr("Este sistema no deja pasar del 100 %: el motor de vídeo no entrega el audio") if self._boost_unavailable
                           else tr("Por encima del 100 %, solo a velocidad normal"))
        self.volume.setToolTip(tip)

    def _boost_not_supported(self) -> None:
        self._boost_unavailable = True
        self._apply_volume()

    def apply_icons(self) -> None:
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.play_button.setIcon(themed("mediapause" if playing else "mediaplay"))
        self.stop_button.setIcon(themed("mediastop"))
        self.repeat_button.setIcon(themed("mediarepeat"))
        if self.pin_button is not None:
            self.pin_button.setIcon(themed("pin"))
        if self.back_button is not None:
            self.back_button.setIcon(themed("framestepback"))
            self.forward_button.setIcon(themed("framestepforward"))
        self.mute_button.setIcon(themed("mediamuted" if self.audio.isMuted() else "mediavolume"))
        self.boost_button.setIcon(themed("mediaboost"))

    @property
    def playback_rate(self) -> float:
        return self._playback_rate

    def set_playback_rate(self, rate: float) -> None:
        self._playback_rate = rate
        self.player.setPlaybackRate(rate)
        self._apply_volume()  # por encima de 100 solo a velocidad normal
        if hasattr(self, "speed_button") and self.speed_button is not None:
            self.speed_button.setText(f"{rate:g}x")
            self.speed_button.setMenu(self.create_speed_menu(self.speed_button))
        self.playbackRateChanged.emit(rate)

    def create_speed_menu(self, parent: QWidget | None = None) -> QMenu:
        menu = QMenu(parent or self)
        group = QActionGroup(menu)
        group.setExclusive(True)
        for rate in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0):
            label = f"{rate:g}x ({tr('Normal')})" if rate == 1.0 else f"{rate:g}x"
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(abs(self._playback_rate - rate) < 0.01)
            group.addAction(action)
            action.triggered.connect(lambda _=False, r=rate: self.set_playback_rate(r))
        return menu

    @property
    def rotation(self) -> int:
        return self.video.rotation

    @property
    def is_flipped_horizontal(self) -> bool:
        return self.video.flip_h

    @property
    def is_flipped_vertical(self) -> bool:
        return self.video.flip_v

    def rotate(self, delta: int) -> None:
        self.video.rotate_by(delta)
        self.orientationChanged.emit()

    def set_flip_horizontal(self, flip: bool) -> None:
        self.video.set_flip_horizontal(flip)
        self.orientationChanged.emit()

    def set_flip_vertical(self, flip: bool) -> None:
        self.video.set_flip_vertical(flip)
        self.orientationChanged.emit()

    def toggle_flip_horizontal(self) -> None:
        self.video.toggle_flip_horizontal()
        self.orientationChanged.emit()

    def toggle_flip_vertical(self) -> None:
        self.video.toggle_flip_vertical()
        self.orientationChanged.emit()

    def reset_orientation(self) -> None:
        self.video.reset_transform()
        self.orientationChanged.emit()

    def toggle_repeat(self) -> None:
        self.repeat_button.setChecked(not self.repeat_button.isChecked())
        self._set_repeat(self.repeat_button.isChecked())

    def toggle_mute(self) -> None:
        self.mute_button.setChecked(not self.mute_button.isChecked())
        self._set_muted(self.mute_button.isChecked())

    # ---------------------------------------------------------------- estado
    def _reset_display(self) -> None:
        self._finish_steps()
        self._first_frame_us = None
        self._seen_interval = 0
        self._file_rate = None
        self._cover = None
        self.cover.clear()
        self.caption.clear()
        self.seek.setRange(0, 0)
        self.clear_segments()  # eran del archivo anterior
        self.video.reset_transform()
        self.orientationChanged.emit()

    def _fit_controls(self) -> None:
        """Muestra, por orden de utilidad, los controles que caben junto a la barra de progreso.
        Reproducir no se oculta nunca."""
        available = self.controls.width()  # se lee antes: mostrar un control reactiva el diseño de los contenedores
        spacing = self.controls.layout().spacing()
        removed = bar_buttons.hidden(self.config, bar_buttons.VIDEO_CONTROLS if self.windowed else bar_buttons.PLAYER_CONTROLS)
        used = SEEK_MIN_WIDTH
        for key, widget in (("play", self.play_button), ("stop", self.stop_button), ("frame_back", self.back_button),
                            ("frame_forward", self.forward_button), ("speed", self.speed_button), ("repeat", self.repeat_button),
                            ("mute", self.mute_button), ("auto", self.auto_button), ("volume", self.volume), ("boost", self.boost_button),
                            ("pin", self.pin_button)):
            if widget is None:
                continue
            if key in removed or (key == "pin" and not self.pin_allowed):
                widget.setVisible(False)
                continue
            used += min(widget.sizeHint().width(), widget.maximumWidth()) + spacing
            widget.setVisible(key == "play" or used <= available)

    def set_floating_controls(self, floating: bool) -> None:
        """En pantalla completa, los controles flotan sobre la parte de abajo del vídeo: mostrarlos u ocultarlos no lo cambia de tamaño."""
        if floating == self._floating:
            return
        self._floating = floating
        layout = self.layout()
        if floating:
            layout.removeWidget(self.controls)
            self.controls.setAutoFillBackground(True)
            self.controls.setStyleSheet("QWidget#floatingControls { background: rgba(0, 0, 0, 170); }")
            self.controls.setObjectName("floatingControls")
            self._place_controls()
            self.controls.raise_()
        else:
            self.controls.setStyleSheet("")
            self.controls.setObjectName("")
            self.controls.setAutoFillBackground(False)
            layout.addWidget(self.controls)
        self._fit_controls()

    def _place_controls(self) -> None:
        if self._floating:
            height = self.controls.sizeHint().height() + 8
            self.controls.setGeometry(0, self.height() - height, self.width(), height)

    def _arrange_controls(self) -> None:
        """Coloca los controles en el orden elegido. La barra de progreso se lleva el espacio que sobre."""
        widgets = {"play": self.play_button, "stop": self.stop_button, "repeat": self.repeat_button, "speed": self.speed_button,
                   "frame_back": self.back_button, "frame_forward": self.forward_button, "auto": self.auto_button,
                   "mute": self.mute_button, "boost": self.boost_button, "volume": self.volume, "pin": self.pin_button}
        layout = self.controls.layout()
        while layout.count():
            layout.takeAt(0)
        for key in bar_buttons.arranged(self.config, bar_buttons.VIDEO_CONTROLS if self.windowed else bar_buttons.PLAYER_CONTROLS):
            if key == bar_buttons.SEEK:
                layout.addWidget(self.seek, 1)
            elif widgets.get(key) is not None:
                layout.addWidget(widgets[key])

    def apply_bar_buttons(self) -> None:
        self._apply_volume_range()
        self._apply_volume()
        self._arrange_controls()
        self._fit_controls()

    def _position_changed(self, position: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.setValue(position)
        self._keep_in_segment(position)

    # ---------------------------------------------------------------- segmentos
    def _segments_changed(self) -> None:
        if not marks.chosen(self.segments):
            self.loop_segment = False
        self.seek.segments = list(self.segments)
        self.seek.pending = self.pending_start
        self.seek.update()
        self._update_loop_timer()
        self.segmentChanged.emit()

    def set_segments(self, ranges) -> None:
        """Los segmentos, de una vez: pares (inicio, fin) en cualquier orden. Sin ninguno, se quitan todos."""
        result: list[Segment] = []
        for start, end in ranges:
            result = marks.add(result, start, end)
        self.segments, self.pending_start = result, None
        self._segments_changed()

    def clear_segments(self) -> None:
        self.set_segments([])

    def replace_segments(self, segments: list[Segment]) -> None:
        """Los segmentos tal cual, sin unir los que se tocan: las pistas que se dividen o se detectan por los silencios."""
        self.segments, self.pending_start = [Segment(s.start, s.end, s.chosen) for s in segments], None
        self._segments_changed()

    def split_segment_here(self) -> bool:
        """Divide en dos el segmento en que se está; sin segmentos, el audio entero. Dice si se pudo."""
        split = marks.split(self.segments, self.player.position(), self.player.duration())
        if len(split) == len(self.segments):
            return False
        self.replace_segments(split)
        return True

    def add_segment(self, start: int, end: int) -> None:
        """Un segmento de una vez, como al arrastrar sobre la forma de onda. Si pisa a otro, se unen."""
        self.segments, self.pending_start = marks.add(self.segments, start, end), None
        self._segments_changed()

    def mark_segment_start(self) -> None:
        """Empieza un segmento donde se está. Se cierra con el fin; mientras, se ve su inicio en la barra."""
        self.pending_start = self.player.position()
        self._segments_changed()

    def mark_segment_end(self) -> None:
        """Cierra el segmento donde se está. Sin inicio marcado, empieza tras el segmento anterior o al principio del vídeo."""
        position = self.player.position()
        start = self.pending_start if self.pending_start is not None and self.pending_start != position else marks.start_before(self.segments, position)
        before = len(self.segments)
        self.segments = marks.add(self.segments, start, position)
        self.pending_start = None
        added = marks.at(self.segments, min(start, position))
        if added is not None and (len(self.segments) != before or self.segments[added].chosen):
            self.loop_segment = True
            if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self.player.setPosition(self.segments[added].start)  # se oye el bucle en cuanto se cierra
        self._segments_changed()

    def move_segment_edge(self, index: int, edge: str, position: int) -> None:
        """Corrige el inicio o el fin de un segmento. No pisa a sus vecinos ni lo deja más corto que un fotograma."""
        moved = marks.move_edge(self.segments, index, edge, position, self.player.duration() or None, together=self.audio_only)
        if [(s.start, s.end) for s in moved] != [(s.start, s.end) for s in self.segments]:
            self.segments = moved
            self._segments_changed()

    def _edge_dragged(self, index: int, edge: str, position: int) -> None:
        """Al arrastrar un borde en la barra, el vídeo enseña ese fotograma: así se coloca donde hace falta."""
        self.move_segment_edge(index, edge, position)
        if 0 <= index < len(self.segments):
            segment = self.segments[index]
            self.player.setPosition(segment.start if edge == "start" else max(segment.start, segment.end - 1))

    def edge_here(self, edge: str, index: int | None = None) -> None:
        """El inicio o el fin de un segmento, a la posición actual. Sin `index`, el segmento en que se está; fuera de todos,
        el siguiente para el inicio y el anterior para el fin."""
        position = self.player.position()
        if index is None:
            index = marks.edge_target(self.segments, position, edge)
        if index is not None:
            self.move_segment_edge(index, edge, position)

    def remove_segment(self, index: int) -> None:
        if 0 <= index < len(self.segments):
            del self.segments[index]
            self._segments_changed()

    def remove_current_segment(self) -> None:
        """El segmento en que se está; si no se está en ninguno, el último que se pasó."""
        position = self.player.position()
        index = marks.at(self.segments, position)
        if index is None:
            index = max((i for i, segment in enumerate(self.segments) if segment.end <= position), default=None)
        if index is not None:
            self.remove_segment(index)
        elif self.pending_start is not None:
            self.pending_start = None
            self._segments_changed()

    def set_segment_chosen(self, index: int, chosen: bool) -> None:
        if 0 <= index < len(self.segments) and self.segments[index].chosen != chosen:
            self.segments[index].chosen = chosen
            self._segments_changed()

    def go_to_segment(self, delta: int) -> None:
        """Al inicio del segmento siguiente o anterior al que se está, dando la vuelta."""
        if not self.segments:
            return
        position = self.player.position()
        current = marks.at(self.segments, position)
        if current is None:
            following = next((i for i, segment in enumerate(self.segments) if segment.start > position), len(self.segments))
            current = following - 1 if delta > 0 else following
        self.player.setPosition(self.segments[(current + delta) % len(self.segments)].start)

    def set_loop_segment(self, loop: bool) -> None:
        self.loop_segment = loop and bool(marks.chosen(self.segments))
        self._update_loop_timer()
        self.segmentChanged.emit()
        jump = marks.next_jump(self.segments, self.player.position()) if self.loop_segment else None
        if jump is not None:
            self.player.setPosition(jump)

    def _update_loop_timer(self) -> None:
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if playing and self.loop_segment and self.segments:
            self._loop_timer.start()
        else:
            self._loop_timer.stop()

    def _keep_in_segment(self, position: int) -> None:
        if self.loop_segment and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            jump = marks.next_jump(self.segments, position)
            if jump is not None:
                self.player.setPosition(jump)

    def _duration_changed(self, duration: int) -> None:
        self.seek.setRange(0, duration)

    def _status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.loop_segment and marks.chosen(self.segments):
            self.player.setPosition(marks.chosen(self.segments)[0][0])  # un segmento que llega hasta el final: el vídeo se detendría
            self.player.play()
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.finished.emit()
        if self._resume_at and status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            self.player.setPosition(self._resume_at)
            self._resume_at = 0
        if status == QMediaPlayer.MediaStatus.LoadedMedia and not self.player.hasVideo():
            self._show_page(False)  # cargado y de verdad sin vídeo: es audio
        if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            if self._playback_rate != 1.0:
                self.player.setPlaybackRate(self._playback_rate)

    def _show_page(self, has_video: bool) -> None:
        loading = getattr(self, "_switching", False) or self.player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia
        if not has_video and loading:
            return  # al cambiar de archivo Qt avisa un instante de que no hay vídeo: sería un destello; se decide al cargar
        if not has_video:
            self._waiting_frame = False
            self.drop_frame_cover()
            self.pages.setCurrentWidget(self.audio_page)
        elif not self._waiting_frame:
            self.pages.setCurrentWidget(self.video)

    def _metadata_changed(self) -> None:
        meta = self.player.metaData()
        parts = [meta.stringValue(key) for key in (QMediaMetaData.Key.Title, QMediaMetaData.Key.ContributingArtist,
                                                   QMediaMetaData.Key.AlbumTitle)]
        self.caption.setText("\n".join(part for part in parts if part))
        image = meta.value(QMediaMetaData.Key.CoverArtImage) or meta.value(QMediaMetaData.Key.ThumbnailImage)
        self._cover = QPixmap.fromImage(image) if image is not None and not image.isNull() else None
        self._fit_cover()

    def _fit_cover(self) -> None:
        if self._cover is not None:
            self.cover.setPixmap(self._cover.scaled(self.cover.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_cover()
        self._place_controls()
        self._fit_controls()
