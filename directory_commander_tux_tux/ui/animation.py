"""Imágenes animadas, como GIF o WebP: se leen todos los fotogramas en segundo plano y se reproducen con sus tiempos.

Con todos en memoria se puede pausar, avanzar o retroceder de uno en uno y saltar a cualquiera con la barra."""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QToolButton, QWidget

from ..core.i18n import tr
from .icons import themed

FRAME_BUDGET = 1024 * 1024 * 1024  # fotogramas ya descomprimidos: lo que no quepa no se reproduce
MIN_DELAY_MS = 20  # menos que esto lo tratan los navegadores como «sin tiempo», y lo dibujan a 100 ms
DEFAULT_DELAY_MS = 100


@dataclass
class Frames:
    images: list[QImage] = field(default_factory=list)
    delays: list[int] = field(default_factory=list)
    complete: bool = True  # False: no cabían todos y se quedan los primeros


def is_animated(reader: QImageReader) -> bool:
    """Si tiene más de un fotograma. Se pregunta antes de leer: después, el lector ya ha avanzado."""
    return reader.supportsAnimation() and reader.imageCount() != 1


def read_frames(reader: QImageReader, check=lambda: None, budget: int = FRAME_BUDGET) -> Frames:
    """Lee todos los fotogramas, ya compuestos sobre el lienzo. `check` se llama antes de cada uno y puede lanzar una excepción para detener la lectura."""
    frames, used = Frames(), 0
    while True:
        check()
        image = reader.read()
        if image.isNull():
            return frames
        used += image.sizeInBytes()
        if used > budget and frames.images:
            frames.complete = False
            return frames
        delay = reader.nextImageDelay()
        frames.images.append(image)
        frames.delays.append(delay if delay >= MIN_DELAY_MS else DEFAULT_DELAY_MS)


class AnimationPlayer(QObject):
    """Qué fotograma toca y cuándo. Quien lo muestra escucha `frameChanged`."""

    frameChanged = Signal(int)
    stateChanged = Signal(bool)  # True: reproduciendo

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.frames: Frames | None = None
        self.index = 0
        self._playing = False
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(lambda: self.seek(self.index + 1))

    @property
    def count(self) -> int:
        return len(self.frames.images) if self.frames is not None else 0

    @property
    def playing(self) -> bool:
        return self._playing

    def image(self) -> QImage | None:
        return self.frames.images[self.index] if self.count else None

    def set_frames(self, frames: Frames, play: bool = True) -> None:
        self.frames, self.index = frames, 0
        self.frameChanged.emit(0)
        self.play() if play else self.pause()

    def clear(self) -> None:
        self.pause()
        self.frames, self.index = None, 0

    def play(self) -> None:
        if self.count > 1:
            self._playing = True
            self._timer.start(self.frames.delays[self.index])
            self.stateChanged.emit(True)

    def pause(self) -> None:
        self._timer.stop()
        if self._playing:
            self._playing = False
            self.stateChanged.emit(False)

    def toggle(self) -> None:
        self.pause() if self._playing else self.play()

    def step(self, delta: int) -> None:
        """Fotograma a fotograma: deja la animación en pausa, como al buscar un instante concreto."""
        self.pause()
        self.seek(self.index + delta)

    def seek(self, index: int) -> None:
        if not self.count:
            return
        self.index = index % self.count  # del último se vuelve al primero, en los dos sentidos
        self.frameChanged.emit(self.index)
        if self._playing:
            self._timer.start(self.frames.delays[self.index])


class AnimationBar(QWidget):
    """Reproducir o pausar, fotograma anterior y siguiente, y una barra para ir a cualquiera."""

    def __init__(self, player: AnimationPlayer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.player = player
        self.play_button = QToolButton(autoRaise=True)
        self.back_button = QToolButton(autoRaise=True)
        self.forward_button = QToolButton(autoRaise=True)
        self.back_button.setToolTip(tr("Fotograma anterior"))
        self.forward_button.setToolTip(tr("Fotograma siguiente"))
        self.play_button.clicked.connect(player.toggle)
        self.back_button.clicked.connect(lambda: player.step(-1))
        self.forward_button.clicked.connect(lambda: player.step(1))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # las flechas siguen cambiando de imagen
        self.slider.setPageStep(1)
        self.slider.valueChanged.connect(self._slider_moved)
        self.slider.sliderPressed.connect(player.pause)  # al arrastrar se ve el fotograma que se busca, sin que avance solo
        self.position = QLabel()
        self.position.setMinimumWidth(self.position.fontMetrics().horizontalAdvance("0000 / 0000"))
        self.position.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 2, 6, 2)
        row.setSpacing(2)
        for widget in (self.back_button, self.play_button, self.forward_button):
            row.addWidget(widget)
        row.addWidget(self.slider, 1)
        row.addWidget(self.position)
        player.frameChanged.connect(self._show_frame)
        player.stateChanged.connect(lambda _playing: self.apply_icons())
        self.apply_icons()
        self.hide()

    def apply_icons(self) -> None:
        playing = self.player.playing
        self.play_button.setIcon(themed("mediapause" if playing else "mediaplay"))
        self.play_button.setToolTip(tr("Pausar la animación") if playing else tr("Reproducir la animación"))
        self.back_button.setIcon(themed("framestepback"))
        self.forward_button.setIcon(themed("framestepforward"))

    def _show_frame(self, index: int) -> None:
        count = self.player.count
        self.slider.blockSignals(True)  # si no, moverla desde aquí volvería a pedir el mismo fotograma
        self.slider.setRange(0, max(0, count - 1))
        self.slider.setValue(index)
        self.slider.blockSignals(False)
        self.position.setText(f"{index + 1} / {count}")
        self.setToolTip("" if self.player.frames is None or self.player.frames.complete
                        else tr("La animación no cabe entera en memoria: solo se reproducen sus primeros {count} fotogramas", count=count))

    def _slider_moved(self, value: int) -> None:
        if value != self.player.index:
            self.player.seek(value)
