"""Exportar los segmentos marcados en el visor de vídeo como un vídeo nuevo o como un GIF animado: unidos en un archivo, o uno por segmento."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QProgressDialog, QPushButton, QRadioButton, QSpinBox, QVBoxLayout, QWidget)

from .. import APP_NAME
from ..core import media_info
from ..core.fsops import Cancelled
from ..core.i18n import tr
from ..core.segments import format_length
from ..core.video_clip import (GIF_FPS, GIF_WIDTH, VIDEO_FORMATS, ClipOptions, clip_args, clip_name, color_matrix, export_clip, has_audio,
                               joined_name, segments_args)
from .background import run_bg
from .media_player import format_position


class ClipExportDialog(QDialog):
    """Qué se guarda y dónde. El nombre propuesto va junto al original, con el tramo o el número de segmentos en el nombre."""

    def __init__(self, source: str, ranges: list[tuple[int, int]], oriented: bool, parent=None, area=None, area_path=None) -> None:
        super().__init__(parent)
        self.area = area
        self.area_path = tuple(area_path or ())  # si el área se mueve con el vídeo, sus posiciones
        self.setWindowTitle(tr("Exportar los segmentos") if len(ranges) > 1 else tr("Exportar el segmento"))
        self.source, self.ranges = source, list(ranges)
        total = format_length(sum(end - start for start, end in self.ranges))
        if len(self.ranges) == 1:
            start, end = self.ranges[0]
            summary = QLabel(tr("Desde {start} hasta {end} ({length})", start=format_position(start), end=format_position(end), length=total))
        else:
            summary = QLabel(tr("{count} segmentos, {length} en total", count=len(self.ranges), length=total))
            summary.setToolTip("\n".join(f"{format_position(start)} – {format_position(end)}" for start, end in self.ranges))

        self.format = QComboBox()
        for extension in VIDEO_FORMATS:
            self.format.addItem(tr("Vídeo {format}", format=extension.upper()), extension)
        self.format.addItem(tr("GIF animado"), "gif")
        own = os.path.splitext(source)[1].lstrip(".").lower()
        self.format.setCurrentIndex(max(0, self.format.findData(own if own in VIDEO_FORMATS else "mp4")))

        # Con varios: unidos uno tras otro en un archivo, o cada uno en el suyo.
        self.joined = QRadioButton(tr("Unidos, uno tras otro, en un solo archivo"))
        self.separate = QRadioButton(tr("Un archivo por cada segmento"))
        self.joined.setChecked(True)
        self._how = QButtonGroup(self)
        for button in (self.joined, self.separate):
            self._how.addButton(button)
            button.setVisible(len(self.ranges) > 1)
            button.toggled.connect(self._format_changed)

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
        if area is None:
            area_text = ""
        elif len(self.area_path) > 1:
            area_text = tr("Solo el área seleccionada, que sigue sus {count} posiciones ({width} x {height})", count=len(self.area_path),
                           width=area.width(), height=area.height())
        else:
            area_text = tr("Solo el área seleccionada ({width} x {height})", width=area.width(), height=area.height())
        self.only_area = QCheckBox(area_text)
        self.only_area.setChecked(area is not None)
        self.only_area.setVisible(area is not None)
        self.only_area.toggled.connect(self._update)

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

        form = QFormLayout()
        form.addRow(tr("Segmentos:") if len(self.ranges) > 1 else tr("Segmento:"), summary)
        form.addRow(tr("Formato:"), self.format)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.joined)
        layout.addWidget(self.separate)
        layout.addWidget(self.video_options)
        layout.addWidget(self.gif_options)
        layout.addWidget(self.oriented)
        layout.addWidget(self.only_area)
        layout.addWidget(self.where)
        layout.addLayout(target_row)
        layout.addWidget(buttons)
        self.format.currentIndexChanged.connect(self._format_changed)
        self._format_changed()

    @property
    def extension(self) -> str:
        return self.format.currentData()

    @property
    def one_per_segment(self) -> bool:
        """Cada segmento en su archivo: entonces el destino es una carpeta."""
        return len(self.ranges) > 1 and self.separate.isChecked()

    def _proposal(self) -> str:
        if self.one_per_segment:
            return os.path.dirname(self.source)
        if len(self.ranges) == 1:
            return clip_name(self.source, *self.ranges[0], self.extension)
        return joined_name(self.source, len(self.ranges), self.extension)

    def _format_changed(self, *_args) -> None:
        gif = self.extension == "gif"
        self.video_options.setVisible(not gif)
        self.gif_options.setVisible(gif)
        self.where.setText(tr("Guardar en la carpeta:") if self.one_per_segment else tr("Guardar en:"))
        current = self.target.text()
        if not current or current == self._proposed or self.one_per_segment or os.path.isdir(current):
            self._proposed = self._proposal()  # lo que haya escrito el usuario no se toca, salvo al pasar de carpeta a archivo
            self.target.setText(self._proposed)
        else:
            self.target.setText(os.path.splitext(current)[0] + "." + self.extension)
        self._update()

    def _update(self) -> None:
        # Copiar sin recodificar no puede girar la imagen, ni unir segmentos cortados en el fotograma exacto.
        joining = len(self.ranges) > 1 and not self.one_per_segment
        self.fast.setEnabled(not self.oriented.isChecked() and not joining and not self.only_area.isChecked())
        self.adjustSize()

    def _browse(self) -> None:
        if self.one_per_segment:
            folder = QFileDialog.getExistingDirectory(self, tr("Exportar los segmentos"), self.target.text())
            if folder:
                self.target.setText(os.path.normpath(folder))
            return
        pattern = f"*.{self.extension}"
        target, _filter = QFileDialog.getSaveFileName(self, tr("Exportar el segmento"), self.target.text(), f"{self.format.currentText()} ({pattern})")
        if target:
            self.target.setText(target if target.lower().endswith("." + self.extension) else target + "." + self.extension)

    def _accept(self) -> None:
        target = self.target.text().strip()
        if not target or not os.path.isabs(target):
            QMessageBox.warning(self, APP_NAME, tr("Indica la ruta completa del archivo que se va a crear."))
            return
        if self.one_per_segment:
            if not os.path.isdir(target):
                QMessageBox.warning(self, APP_NAME, tr("No existe la carpeta {folder}", folder=target))
                return
            self.accept()  # cada archivo lleva su tramo en el nombre y no pisa nada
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
                           rotation=rotation if oriented else 0, flip_h=flip_h and oriented, flip_v=flip_v and oriented,
                           crop=(self.area.x(), self.area.y(), self.area.width(), self.area.height()) if self.area is not None and self.only_area.isChecked() else None,
                           crop_path=self.area_path if self.area is not None and self.only_area.isChecked() else ())


class _Offset:
    """El progreso de un archivo de varios, contado sobre el total: el segundo empieza donde acabó el primero."""

    def __init__(self, sink, offset: int, total: int) -> None:
        self._sink, self._offset, self._total = sink, offset, total

    def check(self) -> None:
        self._sink.check()

    @property
    def is_cancelled(self) -> bool:
        return self._sink.is_cancelled

    def report(self, done: int, _total: int, name: str) -> None:
        self._sink.report(self._offset + done, self._total, name)


def export_segments(ffmpeg: str, source: str, target: str, ranges: list[tuple[int, int]], options: ClipOptions,
                    one_per_segment: bool = False, extension: str = "", sink=None) -> list[str]:
    """Lo que hace la exportación, sin interfaz: unidos en `target`, o uno por segmento en la carpeta `target`, con la extensión
    `extension` (de serie, la del original). Devuelve lo creado."""
    ffprobe = media_info.find_tool("ffprobe", os.path.dirname(ffmpeg)) if os.path.isabs(ffmpeg) else None
    if options.kind == "gif":
        options.color_matrix = color_matrix(ffprobe, source)
    total = sum(end - start for start, end in ranges)
    if not one_per_segment:
        audio = len(ranges) == 1 or options.kind == "gif" or options.mute or has_audio(ffprobe, source)
        return [export_clip(segments_args(ffmpeg, source, target, ranges, options, audio), total, sink)]
    created, done = [], 0
    extension = "gif" if options.kind == "gif" else extension or os.path.splitext(source)[1].lstrip(".").lower()
    for start, end in ranges:
        path = clip_name(source, start, end, extension, folder=target)
        step = _Offset(sink, done, total) if sink is not None else None
        created.append(export_clip(clip_args(ffmpeg, source, path, start, end, options), end - start, step))
        done += end - start
    return created


def run_export(parent, ffmpeg: str, source: str, target: str, ranges: list[tuple[int, int]], options: ClipOptions, on_saved,
               one_per_segment: bool = False, extension: str = "") -> None:
    """En segundo plano, con una ventana de progreso que permite cancelar. `on_saved(lista de archivos)` al terminar bien.
    Si se cancela a mitad de varios archivos, los ya terminados se quedan."""
    shown = os.path.basename(target) if not one_per_segment else tr("{count} archivos", count=len(ranges))
    run_with_progress(parent, tr("Exportar los segmentos") if len(ranges) > 1 else tr("Exportar el segmento"),
                      tr("Exportando {basename}…", basename=shown), sum(end - start for start, end in ranges),
                      lambda sink: export_segments(ffmpeg, source, target, ranges, options, one_per_segment, extension, sink),
                      on_saved, tr("No se pudo exportar el segmento: {exc}"))


class Scaled:
    """El progreso en milésimas, sea cual sea el total que dé el trabajo: la ventana de progreso no lo sabe de antemano."""

    def __init__(self, sink, scale: int) -> None:
        self._sink, self._scale = sink, scale

    def check(self) -> None:
        self._sink.check()

    @property
    def is_cancelled(self) -> bool:
        return self._sink.is_cancelled

    def report(self, done: int, total: int, name: str) -> None:
        self._sink.report(done * self._scale // max(1, total), self._scale, name)


def run_with_progress(parent, title: str, label: str, total: int, work, on_done, failure: str) -> None:
    """`work(sink)` en segundo plano, con una ventana de progreso de 0 a `total` que permite cancelar. `on_done(resultado)` al
    terminar bien; si falla, `failure` con {exc}. Cancelar no es un fallo: no se avisa."""
    progress = QProgressDialog(label, tr("Cancelar"), 0, max(1, total), parent)
    progress.setWindowTitle(title)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(0)
    progress.setValue(0)

    def done(result) -> None:
        progress.close()
        on_done(result)

    def failed(exc) -> None:
        progress.close()
        if not isinstance(exc, Cancelled):
            QMessageBox.warning(parent, APP_NAME, failure.format(exc=exc))

    call = run_bg(work, done, failed, lambda value: progress.setValue(min(max(1, total), value[0])) if progress.isVisible() else None)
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
