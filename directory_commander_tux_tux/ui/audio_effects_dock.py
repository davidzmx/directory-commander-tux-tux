"""El panel de efectos del editor de audio, y la ventana que reproduce el resultado antes de guardarlo.

Los efectos no cambian el archivo: se aplican al exportar o al convertir, siempre en el mismo orden (ver `core.audio_effects`)."""
from __future__ import annotations

import atexit
import os

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDockWidget, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from ..core.audio_effects import LOUDNESS_TARGETS, MAX_GAIN_DB, MAX_TEMPO, MIN_TEMPO, Effects
from ..core.i18n import tr
from .icons import themed
from .media_player import ClickSlider, format_position, stop_player

MAX_FADE_S = 60.0
MAX_PAD_S = 60.0
REMOVE_RETRY_MS = 200
REMOVE_TRIES = 50  # diez segundos


def _spin(minimum: float, maximum: float, step: float, suffix: str, decimals: int = 1) -> QDoubleSpinBox:
    """El rango antes que el valor: con los argumentos con nombre, el orden en que se aplican no está garantizado."""
    spin = QDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setSingleStep(step)
    spin.setDecimals(decimals)
    spin.setSuffix(suffix)
    spin.setKeyboardTracking(False)  # al escribir «12», que no cuente el «1» como un cambio
    return spin


class EffectsDock(QDockWidget):
    changed = Signal()
    listenRequested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(tr("Efectos"), parent)
        self.setObjectName("effectsDock")
        self._filling = False
        self.gain = _spin(-MAX_GAIN_DB, MAX_GAIN_DB, 0.5, " dB")
        self.gain.setToolTip(tr("Sube o baja el volumen. Más de 0 dB puede saturar los picos: para subirlo sin saturar, normaliza"))
        self.normalize = QCheckBox(tr("Normalizar a"))
        self.normalize.setToolTip(tr("Iguala la sonoridad percibida a un nivel estándar, midiendo antes todo el audio: tarda el doble"))
        self.target = QComboBox()
        for value, label in LOUDNESS_TARGETS:
            self.target.addItem(tr(label), value)
        self.fade_in = _spin(0, MAX_FADE_S, 0.5, " s")
        self.fade_out = _spin(0, MAX_FADE_S, 0.5, " s")
        self.trim = QCheckBox(tr("Quitar el silencio del principio y del final"))
        self.tempo = _spin(MIN_TEMPO, MAX_TEMPO, 0.05, "x", 2)
        self.tempo.setValue(1.0)
        self.tempo.setToolTip(tr("Más rápido o más lento sin cambiar el tono"))
        self.reverse = QCheckBox(tr("Al revés"))
        self.reverse.setToolTip(tr("Guarda todo el audio en la memoria mientras lo invierte: en uno de horas, mucha"))
        self.pad_start = _spin(0, MAX_PAD_S, 0.5, " s")
        self.pad_end = _spin(0, MAX_PAD_S, 0.5, " s")
        normalize_row = QHBoxLayout()
        normalize_row.setContentsMargins(0, 0, 0, 0)
        normalize_row.addWidget(self.normalize)
        normalize_row.addWidget(self.target, 1)
        pads = QHBoxLayout()
        pads.setContentsMargins(0, 0, 0, 0)
        pads.addWidget(QLabel(tr("antes")))
        pads.addWidget(self.pad_start)
        pads.addWidget(QLabel(tr("después")))
        pads.addWidget(self.pad_end)
        form = QFormLayout()
        form.addRow(tr("Volumen:"), self.gain)
        form.addRow(normalize_row)
        form.addRow(tr("Entrada en fundido:"), self.fade_in)
        form.addRow(tr("Salida en fundido:"), self.fade_out)
        form.addRow(tr("Velocidad:"), self.tempo)
        form.addRow(tr("Añadir silencio:"), pads)
        form.addRow(self.trim)
        form.addRow(self.reverse)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.listen = QPushButton(themed("mediaplay"), tr("Escuchar el resultado"))
        self.listen.setToolTip(tr("Prepara el resultado con los efectos, de los segmentos elegidos o de todo el audio, y lo reproduce"))
        self.listen.clicked.connect(self.listenRequested.emit)
        self.reset = QPushButton(tr("Quitar los efectos"))
        self.reset.clicked.connect(lambda: self.set_value(Effects(), notify=True))
        buttons = QHBoxLayout()
        buttons.addWidget(self.listen)
        buttons.addWidget(self.reset)
        buttons.addStretch(1)
        hint = QLabel(tr("No cambian el archivo: se aplican al exportar."))
        hint.setWordWrap(True)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(8, 6, 8, 8)
        column.addLayout(form)
        column.addWidget(self.summary)
        column.addLayout(buttons)
        column.addWidget(hint)
        column.addStretch(1)
        self.setWidget(content)
        for spin in (self.gain, self.fade_in, self.fade_out, self.tempo, self.pad_start, self.pad_end):
            spin.valueChanged.connect(self._changed)
        for check in (self.normalize, self.trim, self.reverse):
            check.toggled.connect(self._changed)
        self.target.currentIndexChanged.connect(self._changed)
        self._update()

    def value(self) -> Effects:
        return Effects(gain_db=round(self.gain.value(), 1), normalize=self.target.currentData() if self.normalize.isChecked() else None,
                       fade_in_ms=round(self.fade_in.value() * 1000), fade_out_ms=round(self.fade_out.value() * 1000),
                       trim_silence=self.trim.isChecked(), tempo=round(self.tempo.value(), 2), reverse=self.reverse.isChecked(),
                       pad_start_ms=round(self.pad_start.value() * 1000), pad_end_ms=round(self.pad_end.value() * 1000))

    def set_value(self, effects: Effects, notify: bool = False) -> None:
        """Pone los controles como `effects`. Sin `notify`, como al deshacer, no cuenta como un cambio nuevo."""
        self._filling = True
        try:
            self.gain.setValue(effects.gain_db)
            self.normalize.setChecked(effects.normalize is not None)
            if effects.normalize is not None:
                index = self.target.findData(effects.normalize)
                self.target.setCurrentIndex(max(0, index))
            self.fade_in.setValue(effects.fade_in_ms / 1000)
            self.fade_out.setValue(effects.fade_out_ms / 1000)
            self.trim.setChecked(effects.trim_silence)
            self.tempo.setValue(effects.tempo)
            self.reverse.setChecked(effects.reverse)
            self.pad_start.setValue(effects.pad_start_ms / 1000)
            self.pad_end.setValue(effects.pad_end_ms / 1000)
        finally:
            self._filling = False
        self._update()
        if notify:
            self.changed.emit()

    def _changed(self, *_args) -> None:
        self._update()
        if not self._filling:
            self.changed.emit()

    def _update(self) -> None:
        effects = self.value()
        self.target.setEnabled(self.normalize.isChecked())
        self.summary.setText(tr("Se aplicará: {summary}", summary=effects.summary()) if effects.active else tr("Sin efectos"))
        self.reset.setEnabled(effects.active)

    def apply_icons(self) -> None:
        self.listen.setIcon(themed("mediaplay"))


class PreviewPlayer(QDialog):
    """Reproduce el resultado preparado, en una ventana aparte: el editor sigue con el original. Al cerrarla se borra el archivo."""

    def __init__(self, path: str, title: str, config, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr("Resultado: {name}", name=title))
        self.path = path
        self.audio = QAudioOutput(self)
        self.audio.setVolume((max(0, min(100, int(config.get("viewer_volume", 80)))) / 100) ** 2)
        self.audio.setMuted(bool(config.get("viewer_muted", False)))
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.play_button = QPushButton()
        self.play_button.clicked.connect(self.toggle)
        self.seek = ClickSlider(Qt.Orientation.Horizontal)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.time = QLabel("0:00")
        row = QHBoxLayout()
        row.addWidget(self.play_button)
        row.addWidget(self.seek, 1)
        row.addWidget(self.time)
        close = QPushButton(tr("Cerrar"))
        close.clicked.connect(self.close)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr("Así quedará con los efectos. El archivo no se guarda: es solo para escucharlo.")))
        layout.addLayout(row)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.player.durationChanged.connect(lambda duration: self.seek.setRange(0, duration))
        self.player.positionChanged.connect(self._position)
        self.player.playbackStateChanged.connect(lambda _state: self._icons())
        self.resize(460, self.sizeHint().height())
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.play()
        self._icons()

    def _position(self, position: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.setValue(position)
        if self.player is not None:
            self.time.setText(f"{format_position(position)} / {format_position(self.player.duration())}")

    def toggle(self) -> None:
        if self.player is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _icons(self) -> None:
        playing = self.player is not None and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.play_button.setIcon(themed("mediapause" if playing else "mediaplay"))

    def closeEvent(self, event) -> None:
        # En Windows el reproductor tiene el archivo abierto, y lo suelta un poco después de pedírselo. Se destruye ya, sin esperar a la
        # ventana, y el archivo se borra en cuanto se pueda.
        player, self.player = self.player, None
        if player is not None:
            stop_player(player)
            player.setSource(QUrl())
            player.setParent(None)
            del player  # sin padre, Python es su dueño: se destruye aquí mismo
        remove_when_free(self.path)
        super().closeEvent(event)


def remove_when_free(path: str, tries: int = REMOVE_TRIES) -> None:
    """Borra un archivo que puede seguir abierto un momento. Lo reintenta y, si no lo logra, lo borra al salir del programa."""
    try:
        os.remove(path)
        return
    except FileNotFoundError:
        return
    except OSError:
        if tries <= 0:
            atexit.register(_remove_quietly, path)
            return
    QTimer.singleShot(REMOVE_RETRY_MS, lambda: remove_when_free(path, tries - 1))


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
