"""Exportar desde el editor de audio: los segmentos elegidos o todo menos ellos, unidos o cada uno en su archivo, y buscar las pistas
por los silencios. Lo hace FFmpeg; siempre es un archivo nuevo."""
from __future__ import annotations

import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QRadioButton, QSpinBox, QVBoxLayout,
                               QWidget)

from .. import APP_NAME
from ..core import audio_edit, audio_formats
from ..core.audio_effects import Effects
from ..core.media_info import AUDIO_EXTENSIONS
from ..core.i18n import tr
from ..core.segments import format_length
from ..core.video_clip import clip_name, joined_name


def _length(ranges: list[tuple[int, int]]) -> str:
    return format_length(sum(end - start for start, end in ranges))


class AudioExportDialog(QDialog):
    """Qué se guarda, cómo y dónde, en qué formato y si con los efectos. Con `remove`, empieza ofreciendo quitar los segmentos en lugar de
    guardarlos. Sin segmentos elegidos, se guarda el audio entero."""

    def __init__(self, source: str, chosen: list[tuple[int, int]], duration: int, parent=None, remove: bool = False,
                 effects: Effects | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Exportar el audio"))
        self.whole = not chosen
        self.source, self.chosen, self.duration = source, list(chosen) or [(0, duration)], duration
        self.rest = [] if self.whole else audio_edit.complement(self.chosen, duration)

        self.keep = QRadioButton(tr("Todo el audio ({length})", length=_length(self.chosen)) if self.whole else
                                 tr("Los segmentos elegidos ({count}, {length})", count=len(self.chosen), length=_length(self.chosen)))
        self.remove = QRadioButton(tr("Todo menos ellos: quitarlos del audio ({length})", length=_length(self.rest)))
        self.remove.setEnabled(bool(self.rest))
        self.remove.setVisible(not self.whole)
        (self.remove if remove and self.rest else self.keep).setChecked(True)
        self._what = QButtonGroup(self)
        self.joined = QRadioButton(tr("Unidos, uno tras otro, en un solo archivo"))
        self.separate = QRadioButton(tr("Cada uno en su archivo, numerados como pistas"))
        self.joined.setChecked(True)
        self._how = QButtonGroup(self)
        for group, buttons in ((self._what, (self.keep, self.remove)), (self._how, (self.joined, self.separate))):
            for button in buttons:
                group.addButton(button)
                button.toggled.connect(self._changed)
        self.picker = FormatPicker(source)
        self.picker.changed.connect(self._changed)
        self.apply_effects = QCheckBox(tr("Aplicar los efectos: {summary}", summary=effects.summary()) if effects is not None else "")
        self.apply_effects.setChecked(effects is not None)
        self.apply_effects.setVisible(effects is not None)
        self.apply_effects.toggled.connect(self._changed)
        self.fast = QCheckBox(tr("Copiar sin recodificar: más rápido y sin perder calidad, aunque en MP3 o AAC el corte cae a unas centésimas"))
        self.fast_note = QLabel(tr("Para unir varios trozos hay que recodificar; en WAV o FLAC no se pierde nada."))
        self.fast_note.setWordWrap(True)
        self.where = QLabel()
        self.target = QLineEdit()
        self._proposed = ""
        browse = QPushButton(tr("Examinar…"))
        browse.clicked.connect(self._browse)
        target_row = QHBoxLayout()
        target_row.addWidget(self.target, 1)
        target_row.addWidget(browse)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Exportar"))
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr("Qué se guarda:")))
        layout.addWidget(self.keep)
        layout.addWidget(self.remove)
        layout.addWidget(QLabel(tr("Cómo:")))
        layout.addWidget(self.joined)
        layout.addWidget(self.separate)
        layout.addWidget(self.picker)
        layout.addWidget(self.apply_effects)
        layout.addWidget(self.fast)
        layout.addWidget(self.fast_note)
        layout.addWidget(self.where)
        layout.addLayout(target_row)
        layout.addWidget(buttons)
        self._changed()

    @property
    def ranges(self) -> list[tuple[int, int]]:
        """Los trozos que se guardan."""
        return self.rest if self.remove.isChecked() else self.chosen

    @property
    def one_per_file(self) -> bool:
        """Cada trozo en su archivo: entonces el destino es una carpeta."""
        return len(self.ranges) > 1 and self.separate.isChecked()

    @property
    def extension(self) -> str:
        return self.picker.extension

    @property
    def copy(self) -> bool:
        return self.fast.isEnabled() and self.fast.isChecked()

    def _proposal(self) -> str:
        if self.one_per_file:
            return os.path.dirname(self.source)
        if self.remove.isChecked():
            return audio_edit.without_name(self.source, self.extension, os.path.dirname(self.source))
        if self.whole:
            return audio_formats.converted_name(self.source, self.extension, os.path.dirname(self.source))
        if len(self.ranges) == 1:
            return clip_name(self.source, *self.ranges[0], self.extension)
        return joined_name(self.source, len(self.ranges), self.extension)

    def _changed(self, *_args) -> None:
        several = len(self.ranges) > 1
        for button in (self.joined, self.separate):
            button.setEnabled(several)
        joining = several and not self.one_per_file
        # Copiar tal cual solo vale para cortar: ni une, ni cambia el formato, ni aplica efectos.
        self.fast.setEnabled(not joining and not self.whole and self.picker.value().same_as(self.source) and not self.apply_effects.isChecked())
        self.fast_note.setVisible(joining)
        self.where.setText(tr("Guardar en la carpeta:") if self.one_per_file else tr("Guardar en:"))
        current = self.target.text()
        if not current or current == self._proposed or self.one_per_file or os.path.isdir(current):
            self._proposed = self._proposal()  # lo que haya escrito el usuario no se toca, salvo al pasar de carpeta a archivo
            self.target.setText(self._proposed)
        elif not current.lower().endswith("." + self.extension):
            self.target.setText(os.path.splitext(current)[0] + "." + self.extension)  # otro formato: otra extensión

    @property
    def apply_effects_chosen(self) -> bool:
        return self.apply_effects.isChecked()

    def _browse(self) -> None:
        if self.one_per_file:
            folder = QFileDialog.getExistingDirectory(self, tr("Exportar el audio"), self.target.text())
            if folder:
                self.target.setText(os.path.normpath(folder))
            return
        pattern = f"*.{self.extension}"
        target, _filter = QFileDialog.getSaveFileName(self, tr("Exportar el audio"), self.target.text(), f"{self.extension.upper()} ({pattern})")
        if target:
            self.target.setText(target if target.lower().endswith("." + self.extension) else target + "." + self.extension)

    def _accept(self) -> None:
        target = self.target.text().strip()
        if not target or not os.path.isabs(target):
            QMessageBox.warning(self, APP_NAME, tr("Indica la ruta completa del archivo que se va a crear."))
            return
        if self.one_per_file:
            if not os.path.isdir(target):
                QMessageBox.warning(self, APP_NAME, tr("No existe la carpeta {folder}", folder=target))
                return
            self.accept()  # cada archivo lleva su número y no pisa nada
            return
        if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(self.source)):
            QMessageBox.warning(self, APP_NAME, tr("No se puede guardar sobre el propio audio: se guarda siempre en un archivo nuevo."))
            return
        if not os.path.isdir(os.path.dirname(target)):
            QMessageBox.warning(self, APP_NAME, tr("No existe la carpeta {folder}", folder=os.path.dirname(target)))
            return
        if os.path.exists(target) and target != self._proposed:
            answer = QMessageBox.question(self, APP_NAME, tr("{basename} ya existe. ¿Reemplazarlo?", basename=os.path.basename(target)))
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.accept()


class SilenceDialog(QDialog):
    """Cuánto de bajo y de largo tiene que ser un silencio para separar dos pistas."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Detectar las pistas por los silencios"))
        self.noise = QSpinBox()
        self.noise.setRange(-90, -10)
        self.noise.setSuffix(" dB")
        self.noise.setValue(audio_edit.SILENCE_DB)
        self.noise.setToolTip(tr("Más bajo que esto cuenta como silencio. Con ruido de fondo, súbelo (por ejemplo, −30 dB)"))
        self.silence = _seconds(0.1, 30, audio_edit.SILENCE_MIN_MS / 1000)
        self.silence.setToolTip(tr("Un silencio más corto es una pausa dentro de la pista"))
        self.track = _seconds(0, 3600, audio_edit.TRACK_MIN_MS / 1000)
        self.track.setToolTip(tr("Un trozo con sonido más corto no se cuenta como pista: un golpe o un ruido entre dos silencios"))
        form = QFormLayout()
        form.addRow(tr("Silencio por debajo de:"), self.noise)
        form.addRow(tr("Que dure al menos:"), self.silence)
        form.addRow(tr("Pistas de al menos:"), self.track)
        hint = QLabel(tr("Las pistas quedan marcadas como segmentos: revísalas, corrige sus bordes y expórtalas cada una en su archivo."))
        hint.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Detectar"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addWidget(buttons)

    @property
    def values(self) -> tuple[int, int, int]:
        """Umbral en dB, silencio mínimo y pista mínima en milisegundos."""
        return self.noise.value(), round(self.silence.value() * 1000), round(self.track.value() * 1000)


def _seconds(minimum: float, maximum: float, value: float) -> QDoubleSpinBox:
    """El rango antes que el valor: con los argumentos con nombre, el orden en que se aplican no está garantizado."""
    spin = QDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setDecimals(1)
    spin.setSingleStep(0.1)
    spin.setSuffix(" s")
    spin.setValue(value)
    return spin


class FormatPicker(QWidget):
    """El formato y su calidad, la frecuencia y los canales. Con `source`, la primera opción es «como el original»."""

    changed = Signal()

    def __init__(self, source: str = "", parent=None) -> None:
        super().__init__(parent)
        self.source = source
        self.format = QComboBox()
        if source:
            self.format.addItem(tr("{format}, como el original", format=audio_formats._extension(source).upper()), "")
        for extension, label in audio_formats.FORMATS.items():
            self.format.addItem(tr(label), extension)
        self.mode = QComboBox()  # en MP3: tasa fija o variable
        self.mode.addItem(tr("Tasa fija"), "cbr")
        self.mode.addItem(tr("Tasa variable"), "vbr")
        self.kbps = QComboBox()
        for rate in audio_formats.BITRATES:
            self.kbps.addItem(tr("{rate} kb/s", rate=rate), rate)
        self.vbr = QComboBox()
        for level, label in audio_formats.VBR_LEVELS:
            self.vbr.addItem(tr(label), level)
        self.bits = QComboBox()
        self.bits.addItem(tr("16 bits (como un CD)"), 16)
        self.bits.addItem(tr("24 bits"), 24)
        self.rate = QComboBox()
        self.rate.addItem(tr("Como el original"), 0)
        for rate in audio_formats.SAMPLE_RATES:
            self.rate.addItem(tr("{rate} kHz", rate=f"{rate / 1000:g}"), rate)
        self.channels = QComboBox()
        self.channels.addItem(tr("Como el original"), 0)
        self.channels.addItem(tr("Mono"), 1)
        self.channels.addItem(tr("Estéreo"), 2)
        self.quality_label = QLabel(tr("Calidad:"))
        quality = QHBoxLayout()
        quality.setContentsMargins(0, 0, 0, 0)
        for widget in (self.mode, self.kbps, self.vbr, self.bits):
            quality.addWidget(widget)
        quality.addStretch(1)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow(tr("Formato:"), self.format)
        form.addRow(self.quality_label, quality)
        form.addRow(tr("Frecuencia:"), self.rate)
        form.addRow(tr("Canales:"), self.channels)
        self.kbps.setCurrentIndex(self.kbps.findData(audio_formats.DEFAULT_KBPS))
        for box in (self.format, self.mode, self.kbps, self.vbr, self.bits, self.rate, self.channels):
            box.currentIndexChanged.connect(self._changed)
        self._changed()

    @property
    def extension(self) -> str:
        """La extensión del resultado: la del original si se deja como está."""
        return self.format.currentData() or audio_formats._extension(self.source)

    def _changed(self, *_args) -> None:
        chosen = self.format.currentData()
        lossy = chosen in ("mp3", "m4a", "ogg", "opus")
        self.mode.setVisible(chosen == "mp3")
        variable = chosen == "mp3" and self.mode.currentData() == "vbr"
        self.kbps.setVisible(lossy and not variable)
        self.vbr.setVisible(variable)
        self.bits.setVisible(chosen == "wav")
        self.quality_label.setVisible(lossy or chosen == "wav")
        self.changed.emit()

    def value(self) -> audio_formats.AudioFormat:
        chosen = self.format.currentData()
        variable = chosen == "mp3" and self.mode.currentData() == "vbr"
        lossy = chosen in ("mp3", "m4a", "ogg", "opus")
        return audio_formats.AudioFormat(extension=chosen, kbps=self.kbps.currentData() if lossy and not variable else 0,
                                         vbr=self.vbr.currentData() if variable else None,
                                         bits=self.bits.currentData() if chosen == "wav" else 16,
                                         sample_rate=self.rate.currentData(), channels=self.channels.currentData())

    def set_value(self, fmt: audio_formats.AudioFormat) -> None:
        index = self.format.findData(fmt.extension)
        if index >= 0:
            self.format.setCurrentIndex(index)
        self.mode.setCurrentIndex(1 if fmt.vbr is not None else 0)
        for box, value in ((self.kbps, fmt.kbps), (self.vbr, fmt.vbr), (self.bits, fmt.bits), (self.rate, fmt.sample_rate),
                           (self.channels, fmt.channels)):
            index = box.findData(value)
            if index >= 0:
                box.setCurrentIndex(index)


CONVERT_KEY = "audio_convert_format"


class ConvertDialog(QDialog):
    """Convertir uno o varios archivos enteros, o sacar el audio de vídeos. Recuerda el último formato elegido."""

    def __init__(self, sources: list[str], config, parent=None) -> None:
        super().__init__(parent)
        self.sources, self.config = list(sources), config
        videos = all(audio_formats._extension(path) not in AUDIO_EXTENSIONS for path in self.sources)
        self.setWindowTitle(tr("Guardar el audio") if videos else tr("Convertir el audio"))
        names = ", ".join(os.path.basename(path) for path in self.sources[:3]) + ("…" if len(self.sources) > 3 else "")
        summary = QLabel(tr("{count} archivos: {names}", count=len(self.sources), names=names) if len(self.sources) > 1 else names)
        summary.setWordWrap(True)
        self.picker = FormatPicker()
        saved = config.get(CONVERT_KEY) if config is not None else None
        self.picker.set_value(audio_formats.AudioFormat.from_dict(saved) if saved else audio_formats.AudioFormat("mp3", kbps=audio_formats.DEFAULT_KBPS))
        self.beside = QRadioButton(tr("Junto a cada original"))
        self.elsewhere = QRadioButton(tr("En la carpeta:"))
        self.beside.setChecked(True)
        self.folder = QLineEdit(os.path.dirname(self.sources[0]) if self.sources else "")
        browse = QPushButton(tr("Examinar…"))
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.elsewhere)
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)
        self.elsewhere.toggled.connect(lambda checked: self.folder.setEnabled(checked))
        self.folder.setEnabled(False)
        self.apply_effects = QCheckBox()
        self.apply_effects.setVisible(False)  # el editor la muestra cuando hay efectos
        note = QLabel(tr("Siempre se crea un archivo nuevo: el original no se toca. Las etiquetas y la carátula se copian si el formato las admite."))
        note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Convertir"))
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(summary)
        layout.addWidget(self.picker)
        layout.addWidget(QLabel(tr("Dónde:")))
        layout.addWidget(self.beside)
        layout.addLayout(folder_row)
        layout.addWidget(self.apply_effects)
        layout.addWidget(note)
        layout.addWidget(buttons)

    @property
    def target_folder(self) -> str | None:
        """None: junto a cada original."""
        return self.folder.text().strip() if self.elsewhere.isChecked() else None

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, self.windowTitle(), self.folder.text())
        if folder:
            self.folder.setText(os.path.normpath(folder))
            self.elsewhere.setChecked(True)

    def _accept(self) -> None:
        folder = self.target_folder
        if folder is not None and not os.path.isdir(folder):
            QMessageBox.warning(self, APP_NAME, tr("No existe la carpeta {folder}", folder=folder))
            return
        if self.config is not None:
            self.config[CONVERT_KEY] = self.picker.value().to_dict()
        self.accept()


class JoinDialog(QDialog):
    """Unir los archivos de la lista de reproducción, en su orden, en uno nuevo."""

    def __init__(self, sources: list[str], parent=None, effects: Effects | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Unir la lista en un archivo"))
        self.sources = list(sources)
        self.setMinimumWidth(560)  # que se lea la ruta del archivo que se crea
        listing = QListWidget()
        for number, path in enumerate(self.sources, 1):
            listing.addItem(f"{number}.  {os.path.basename(path)}")
        listing.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        listing.setMaximumHeight(160)
        order = QLabel(tr("En el orden de la lista de reproducción: para cambiarlo, arrástralos en ella."))
        order.setWordWrap(True)
        self.picker = FormatPicker(self.sources[0])
        self.picker.changed.connect(self._changed)
        self.apply_effects = QCheckBox(tr("Aplicar los efectos: {summary}", summary=effects.summary()) if effects is not None else "")
        self.apply_effects.setChecked(effects is not None)
        self.apply_effects.setVisible(effects is not None)
        note = QLabel(tr("Las etiquetas y la carátula son las del primero. Los que tengan otra frecuencia o canales se igualan al unirlos."))
        note.setWordWrap(True)
        self.target = QLineEdit()
        self._proposed = ""
        browse = QPushButton(tr("Examinar…"))
        browse.clicked.connect(self._browse)
        target_row = QHBoxLayout()
        target_row.addWidget(self.target, 1)
        target_row.addWidget(browse)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Unir"))
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr("{count} archivos:", count=len(self.sources))))
        layout.addWidget(listing)
        layout.addWidget(order)
        layout.addWidget(self.picker)
        layout.addWidget(self.apply_effects)
        layout.addWidget(note)
        layout.addWidget(QLabel(tr("Guardar en:")))
        layout.addLayout(target_row)
        layout.addWidget(buttons)
        self._changed()

    @property
    def extension(self) -> str:
        return self.picker.extension

    def _changed(self, *_args) -> None:
        current = self.target.text()
        if not current or current == self._proposed:
            self._proposed = audio_edit.joined_list_name(self.sources, self.extension)
            self.target.setText(self._proposed)
        elif not current.lower().endswith("." + self.extension):
            self.target.setText(os.path.splitext(current)[0] + "." + self.extension)

    def _browse(self) -> None:
        pattern = f"*.{self.extension}"
        target, _filter = QFileDialog.getSaveFileName(self, self.windowTitle(), self.target.text(), f"{self.extension.upper()} ({pattern})")
        if target:
            self.target.setText(target if target.lower().endswith("." + self.extension) else target + "." + self.extension)

    def _accept(self) -> None:
        target = self.target.text().strip()
        if not target or not os.path.isabs(target):
            QMessageBox.warning(self, APP_NAME, tr("Indica la ruta completa del archivo que se va a crear."))
            return
        if os.path.normcase(os.path.abspath(target)) in {os.path.normcase(os.path.abspath(path)) for path in self.sources}:
            QMessageBox.warning(self, APP_NAME, tr("No se puede guardar sobre uno de los archivos que se unen."))
            return
        if not os.path.isdir(os.path.dirname(target)):
            QMessageBox.warning(self, APP_NAME, tr("No existe la carpeta {folder}", folder=os.path.dirname(target)))
            return
        if os.path.exists(target) and target != self._proposed:
            answer = QMessageBox.question(self, APP_NAME, tr("{basename} ya existe. ¿Reemplazarlo?", basename=os.path.basename(target)))
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.accept()
