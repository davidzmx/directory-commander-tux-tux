"""Exportar el segmento marcado en el visor de vídeo como un vídeo nuevo o como un GIF animado."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QProgressDialog, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from .. import APP_NAME
from ..core import media_info
from ..core.fsops import Cancelled
from ..core.i18n import tr
from ..core.video_clip import GIF_FPS, GIF_WIDTH, VIDEO_FORMATS, ClipOptions, clip_args, clip_name, color_matrix, export_clip
from .background import run_bg
from .media_player import format_position


class ClipExportDialog(QDialog):
    """Qué se guarda y dónde. El nombre propuesto va junto al original, con el tramo en el nombre."""

    def __init__(self, source: str, start_ms: int, end_ms: int, oriented: bool, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Exportar el segmento"))
        self.source, self.start_ms, self.end_ms = source, start_ms, end_ms
        seconds = (end_ms - start_ms) / 1000
        summary = QLabel(tr("Desde {start} hasta {end} ({seconds:.1f} s)", start=format_position(start_ms), end=format_position(end_ms), seconds=seconds))

        self.format = QComboBox()
        for extension in VIDEO_FORMATS:
            self.format.addItem(tr("Vídeo {format}", format=extension.upper()), extension)
        self.format.addItem(tr("GIF animado"), "gif")
        own = os.path.splitext(source)[1].lstrip(".").lower()
        self.format.setCurrentIndex(max(0, self.format.findData(own if own in VIDEO_FORMATS else "mp4")))

        self.fast = QCheckBox(tr("Copiar sin recodificar: mucho más rápido, pero el corte cae en el fotograma clave más cercano"))
        self.mute = QCheckBox(tr("Sin sonido"))
        self.fps = _spin(1, 60, GIF_FPS, " fps")
        self.gif_width = _spin(0, 7680, GIF_WIDTH, " px", step=10)
        self.gif_width.setSpecialValueText(tr("El del vídeo"))
        self.per_frame = QCheckBox(tr("Colores de cada fotograma: más fiel, aunque lo que está quieto puede temblar un poco"))
        self.per_frame.setChecked(True)
        self.per_frame.setToolTip(tr("Un GIF solo tiene 256 colores. Con una sola paleta para todo, los degradados salen en bandas"))
        self.oriented = QCheckBox(tr("Con el giro y el volteo con que se está viendo"))
        self.oriented.setChecked(oriented)
        self.oriented.setVisible(oriented)
        self.oriented.toggled.connect(self._update)

        self.video_options = QWidget()
        video_form = QVBoxLayout(self.video_options)
        video_form.setContentsMargins(0, 0, 0, 0)
        video_form.addWidget(self.fast)
        video_form.addWidget(self.mute)
        self.gif_options = QWidget()
        gif_form = QFormLayout(self.gif_options)
        gif_form.setContentsMargins(0, 0, 0, 0)
        gif_form.addRow(tr("Fotogramas por segundo:"), self.fps)
        gif_form.addRow(tr("Ancho:"), self.gif_width)
        gif_form.addRow(self.per_frame)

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

        form = QFormLayout()
        form.addRow(tr("Segmento:"), summary)
        form.addRow(tr("Formato:"), self.format)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.video_options)
        layout.addWidget(self.gif_options)
        layout.addWidget(self.oriented)
        layout.addWidget(QLabel(tr("Guardar en:")))
        layout.addLayout(target_row)
        layout.addWidget(buttons)
        self.format.currentIndexChanged.connect(self._format_changed)
        self._format_changed()

    @property
    def extension(self) -> str:
        return self.format.currentData()

    def _format_changed(self) -> None:
        gif = self.extension == "gif"
        self.video_options.setVisible(not gif)
        self.gif_options.setVisible(gif)
        current = self.target.text()
        if not current or current == self._proposed:  # lo que haya escrito el usuario no se toca
            self._proposed = clip_name(self.source, self.start_ms, self.end_ms, self.extension)
            self.target.setText(self._proposed)
        else:
            self.target.setText(os.path.splitext(current)[0] + "." + self.extension)
        self._update()

    def _update(self) -> None:
        # Copiar sin recodificar no puede girar la imagen.
        self.fast.setEnabled(not self.oriented.isChecked())
        self.adjustSize()

    def _browse(self) -> None:
        pattern = f"*.{self.extension}"
        target, _filter = QFileDialog.getSaveFileName(self, tr("Exportar el segmento"), self.target.text(), f"{self.format.currentText()} ({pattern})")
        if target:
            self.target.setText(target if target.lower().endswith("." + self.extension) else target + "." + self.extension)

    def _accept(self) -> None:
        target = self.target.text().strip()
        if not target or not os.path.isabs(target):
            QMessageBox.warning(self, APP_NAME, tr("Indica la ruta completa del archivo que se va a crear."))
            return
        if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(self.source)):
            QMessageBox.warning(self, APP_NAME, tr("El segmento no puede guardarse sobre el propio vídeo."))
            return
        if not os.path.isdir(os.path.dirname(target)):
            QMessageBox.warning(self, APP_NAME, tr("No existe la carpeta {folder}", folder=os.path.dirname(target)))
            return
        if os.path.exists(target) and target != self._proposed:
            answer = QMessageBox.question(self, APP_NAME, tr("{basename} ya existe. ¿Reemplazarlo?", basename=os.path.basename(target)))
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.accept()

    def options(self, rotation: int, flip_h: bool, flip_v: bool) -> ClipOptions:
        oriented = self.oriented.isChecked()
        return ClipOptions(kind="gif" if self.extension == "gif" else "video", fast=self.fast.isEnabled() and self.fast.isChecked(),
                           mute=self.mute.isChecked(), fps=self.fps.value(), width=self.gif_width.value(), palette_per_frame=self.per_frame.isChecked(),
                           rotation=rotation if oriented else 0, flip_h=flip_h and oriented, flip_v=flip_v and oriented)


def run_export(parent, ffmpeg: str, source: str, target: str, start_ms: int, end_ms: int, options: ClipOptions, on_saved) -> None:
    """En segundo plano, con una ventana de progreso que permite cancelar. `on_saved(target)` al terminar bien."""
    duration = end_ms - start_ms
    progress = QProgressDialog(tr("Exportando {basename}…", basename=os.path.basename(target)), tr("Cancelar"), 0, duration, parent)
    progress.setWindowTitle(tr("Exportar el segmento"))
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(0)
    progress.setValue(0)
    ffprobe = media_info.find_tool("ffprobe", os.path.dirname(ffmpeg)) if os.path.isabs(ffmpeg) else None

    def work(sink):
        if options.kind == "gif":
            options.color_matrix = color_matrix(ffprobe, source)
        return export_clip(clip_args(ffmpeg, source, target, start_ms, end_ms, options), duration, sink)

    def done(path: str) -> None:
        progress.close()
        on_saved(path)

    def failed(exc) -> None:
        progress.close()
        if not isinstance(exc, Cancelled):
            QMessageBox.warning(parent, APP_NAME, tr("No se pudo exportar el segmento: {exc}", exc=exc))

    call = run_bg(work, done, failed,
                  lambda value: progress.setValue(min(duration, value[0])) if progress.isVisible() else None)
    progress.canceled.connect(call.cancel)
    parent._clip_export = (call, progress)  # que no se destruyan mientras trabaja


def _spin(minimum: int, maximum: int, value: int, suffix: str, step: int = 1) -> QSpinBox:
    """El rango antes que el valor: con los argumentos con nombre, el orden en que se aplican no está garantizado."""
    spin = QSpinBox()
    spin.setRange(minimum, maximum)
    spin.setSingleStep(step)
    spin.setSuffix(suffix)
    spin.setValue(value)
    return spin


def find_ffmpeg(config) -> str | None:
    return media_info.find_tool("ffmpeg", config.get("ffmpeg_dir", ""))
