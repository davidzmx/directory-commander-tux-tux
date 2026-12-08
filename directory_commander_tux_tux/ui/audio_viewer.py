"""Editor de audio en ventana propia: la forma de onda, los controles del reproductor, los segmentos y las etiquetas del archivo.

Se importa al abrir el primer audio, porque iniciar Qt Multimedia lleva tiempo.
"""
from __future__ import annotations

import os
import tempfile

from PySide6.QtCore import QByteArray, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QFont, QPixmap
from PySide6.QtWidgets import (QDockWidget, QFormLayout, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QStackedWidget,
                               QToolBar, QVBoxLayout, QWidget)
from PySide6.QtMultimedia import QMediaPlayer

from .. import APP_NAME
from ..core import audio_edit, audio_formats, bar_buttons, segments as marks, waveform
from ..core.audio_effects import Effects
from ..core.fsops import Cancelled
from ..core.i18n import N_, tr
from ..core.listing import format_size
from ..core.media_info import codec_name, read_media_info
from . import theme
from .background import run_bg
from .audio_effects_dock import EffectsDock, PreviewPlayer
from .audio_export import AudioExportDialog, ConvertDialog, JoinDialog, SilenceDialog
from .clip_export import Scaled, find_ffmpeg, run_with_progress
from .icons import app_icon, themed
from .media_player import MediaPlayer, format_position
from .open_external import open_externally
from .playlist import PlaylistWindow
from .video_viewer import SegmentsDock
from .waveform_view import WaveformPanel

SEEK_STEP_MS = 5000
LONG_SEEK_MS = 30000
COVER_SIZE = 64
ZOOM_STEP = 2.0
GEOMETRY_KEY = "audio_viewer_geometry"
TAGS = (("title", N_("Título")), ("artist", N_("Artista")), ("album", N_("Álbum")), ("year", N_("Año")), ("track", N_("Pista")), ("genre", N_("Género")),
        ("comment", N_("Comentario")))
SEGMENT_MENU = ("segment_start", "segment_end", None, "split", "detect_tracks", None, "segment_start_here", "segment_end_here", None,
                "segment_loop", "segment_prev", "segment_next", None, "segment_remove", "segment_clear", None, "segment_list", None, "export",
                "remove_segments")
SEGMENT_ACTIONS = ("segment_loop", "segment_prev", "segment_next", "segment_start_here", "segment_end_here", "segment_remove", "segment_clear",
                   "remove_segments")
HISTORY_SETTLE_MS = 400  # cambios seguidos más cerca que esto, como al girar la rueda sobre un control, se deshacen de una vez
HISTORY_SIZE = 200
TOOLBAR = ("previous", "next", None, "segment_start", "segment_end", "segment_loop", "segment_list", "export", None, "zoom_in", "zoom_out", "zoom_fit",
           None, "undo", "redo", None, "effects", "playlist", "tags")


def waveform_cache_dir() -> str:
    return waveform.CACHE_FOLDER or os.path.join(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation), "waveforms")


def format_details(info) -> str:
    """Códec · 44,1 kHz · estéreo · 192 kb/s: lo que se sepa."""
    if info is None:
        return ""
    parts = []
    if info.audio_codec:
        parts.append(codec_name(info.audio_codec))
    if info.sample_rate:
        parts.append(tr("{rate} kHz", rate=f"{info.sample_rate / 1000:g}"))
    if info.channels:
        parts.append({1: tr("mono"), 2: tr("estéreo")}.get(info.channels, tr("{count} canales", count=info.channels)))
    if info.bitrate:
        parts.append(tr("{rate} kb/s", rate=round(info.bitrate / 1000)))
    return " · ".join(parts)


class TagsDock(QDockWidget):
    """Las etiquetas del archivo y su carátula, como las da el propio archivo."""

    def __init__(self, parent=None) -> None:
        super().__init__(tr("Etiquetas"), parent)
        self.setObjectName("tagsDock")
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(8, 6, 8, 8)
        self.cover = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.cover.setMinimumHeight(0)
        column.addWidget(self.cover)
        form = QFormLayout()
        self.values: dict[str, QLabel] = {}
        for key, label in TAGS:
            value = QLabel()
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(tr(label) + ":", value)
            self.values[key] = value
        self.details = QLabel()
        self.details.setWordWrap(True)
        form.addRow(tr("Formato:"), self.details)
        column.addLayout(form)
        column.addStretch(1)
        self.setWidget(content)

    def show_info(self, info) -> None:
        for key, value in self.values.items():
            value.setText(str(getattr(info, key, "") or "") if info is not None else "")
        self.details.setText(format_details(info))
        pixmap = QPixmap()
        if info is not None and info.cover and pixmap.loadFromData(info.cover):
            self.cover.setPixmap(pixmap.scaled(220, 220, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            self.cover.clear()


class AudioViewer(PlaylistWindow, QMainWindow):
    """Espacio reproduce o pausa; ← → cinco segundos, Ctrl + ← → treinta, Re Pág y Av Pág cambian de archivo, Esc cierra.
    Un clic en la forma de onda va a ese momento y arrastrar marca un segmento; también I y O. Ctrl + rueda o + y − acercan y alejan.

    `host` y `origin` son como en el visor de imágenes."""

    def __init__(self, config, paths: list[str], start: int = 0, parent=None, host=None, origin=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowIcon(app_icon())
        self.config = config
        self.host = host
        self.origin = origin
        self.paths = paths
        self.index = max(0, min(start, len(paths) - 1))
        self.info = None
        self._wave_call = None
        self._info_call = None
        self._apply_initial_geometry()

        self.media = MediaPlayer(config, windowed=True, audio=True)
        self.media.pages.hide()  # la imagen del archivo es la forma de onda
        self.media.failed.connect(self._failed)
        if host is not None:
            self.media.customizeRequested.connect(lambda: host.customize_bars(bar_buttons.VIDEO_CONTROLS, self))
        self.media.player.positionChanged.connect(self._position_changed)
        self.media.player.durationChanged.connect(lambda duration: self.wave.view.set_duration(duration))
        self.media.segmentChanged.connect(self._segment_changed)
        self.media.repeat_button.toggled.connect(lambda checked: self.actions_by_key["repeat"].setChecked(checked))
        self.media.mute_button.toggled.connect(lambda checked: self.actions_by_key["mute"].setChecked(checked))

        self.wave = WaveformPanel()
        view = self.wave.view
        view.seekRequested.connect(self._seek_to)
        view.segmentDrawn.connect(self.media.add_segment)
        view.edgeDragged.connect(self.media._edge_dragged)
        view.viewChanged.connect(self._update_zoom_actions)

        self.cover = QLabel()
        self.cover.setFixedSize(COVER_SIZE, COVER_SIZE)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = QLabel()
        font = QFont(self.title.font())
        font.setPointSizeF(font.pointSizeF() * 1.3)
        font.setBold(True)
        self.title.setFont(font)
        self.subtitle = QLabel()
        self.details = QLabel()
        for label in (self.title, self.subtitle, self.details):
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(self.title)
        texts.addWidget(self.subtitle)
        texts.addWidget(self.details)
        texts.addStretch(1)
        header = QHBoxLayout()
        header.setContentsMargins(8, 8, 8, 4)
        header.addWidget(self.cover)
        header.addLayout(texts, 1)

        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        column.addLayout(header)
        wave_box = QHBoxLayout()
        wave_box.setContentsMargins(8, 0, 8, 0)
        wave_box.addWidget(self.wave)
        column.addLayout(wave_box, 1)
        column.addWidget(self.media)

        self.message = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setMargin(20)
        self.open_system_button = QPushButton(tr("Abrir con la aplicación del sistema"))
        self.open_system_button.clicked.connect(self.open_with_system)
        self.failure_page = QWidget()
        failure_layout = QVBoxLayout(self.failure_page)
        failure_layout.addStretch(1)
        failure_layout.addWidget(self.message)
        failure_layout.addWidget(self.open_system_button, 0, Qt.AlignmentFlag.AlignHCenter)
        failure_layout.addStretch(1)
        self.player_page = page
        self.stack = QStackedWidget()
        self.stack.addWidget(page)
        self.stack.addWidget(self.failure_page)
        self.setCentralWidget(self.stack)

        self.segments_dock = SegmentsDock(self.media, self)
        self.segments_dock.export_button.clicked.connect(lambda: self.export_segments())
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.segments_dock)
        self.segments_dock.hide()
        self.segments_dock.visibilityChanged.connect(lambda visible: self.actions_by_key["segment_list"].setChecked(visible))
        self.tags_dock = TagsDock(self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.tags_dock)
        self.tags_dock.hide()
        self.tags_dock.visibilityChanged.connect(lambda visible: self.actions_by_key["tags"].setChecked(visible))
        self.effects_dock = EffectsDock(self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.effects_dock)
        self.effects_dock.hide()
        self.effects_dock.visibilityChanged.connect(lambda visible: self.actions_by_key["effects"].setChecked(visible))
        self.effects_dock.changed.connect(self._effects_changed)
        self.effects_dock.listenRequested.connect(self.listen_result)
        # Deshacer: cada estado es (efectos, segmentos). Un cambio se anota cuando se asienta, no a cada paso de la rueda.
        self._history: list[tuple[dict, tuple]] = []
        self._history_index = -1
        self._restoring = False
        self._history_timer = QTimer(self, singleShot=True, interval=HISTORY_SETTLE_MS, timeout=self._record_history)
        self._setup_playlist(config)
        self.playlist_dock.crossfade.hide()  # es para pasar de un vídeo a otro sin fotograma negro
        self.join_button = QPushButton(tr("Unir…"))
        self.join_button.setToolTip(tr("Une los archivos de la lista, en este orden, en uno nuevo"))
        self.join_button.clicked.connect(lambda: self.join_playlist())
        self.join_button.setEnabled(False)
        self.playlist_dock.button_row.addWidget(self.join_button)
        for signal in (self.playlist_dock.changed, self.playlist_dock.visibilityChanged):
            signal.connect(lambda *_args: QTimer.singleShot(0, self._update_join))

        self.actions_by_key: dict[str, QAction] = {}
        self._icons: dict[str, str] = {}
        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_status_bar()
        self.apply_icons()
        self.load_current()

    def _apply_initial_geometry(self) -> None:
        geometry = self.config.get(GEOMETRY_KEY, "")
        if not geometry or not self.restoreGeometry(QByteArray.fromHex(geometry.encode())):
            self.resize(960, 560)

    # ---------------------------------------------------------------- interfaz
    def _action(self, key: str, label: str, icon: str, slot, shortcut: str = "", checkable: bool = False) -> None:
        action = QAction(themed(icon), label, self)
        action.triggered.connect(lambda _checked=False: slot())
        if shortcut:
            action.setShortcut(shortcut)
            action.setToolTip(f"{label} ({action.shortcut().toString()})")
        action.setCheckable(checkable)
        self.addAction(action)
        self.actions_by_key[key] = action
        if icon:
            self._icons[key] = icon

    def _build_actions(self) -> None:
        add = self._action
        media = self.media
        view = self.wave.view
        add("previous", tr("Audio anterior"), "goback", lambda: self.step(-1), "PgUp")
        add("next", tr("Audio siguiente"), "goforward", lambda: self.step(1), "PgDown")
        add("play", tr("Reproducir o pausar"), "mediaplay", media.toggle_play, "Space")
        add("stop", tr("Detener"), "mediastop", media.stop)
        add("seek_back", tr("Retroceder 5 segundos"), "", lambda: self.seek_by(-SEEK_STEP_MS), "Left")
        add("seek_forward", tr("Avanzar 5 segundos"), "", lambda: self.seek_by(SEEK_STEP_MS), "Right")
        add("long_back", tr("Retroceder 30 segundos"), "", lambda: self.seek_by(-LONG_SEEK_MS), "Ctrl+Left")
        add("long_forward", tr("Avanzar 30 segundos"), "", lambda: self.seek_by(LONG_SEEK_MS), "Ctrl+Right")
        add("go_start", tr("Ir al principio"), "", lambda: self._seek_to(0), "Home")
        add("go_end", tr("Ir al final"), "", lambda: self._seek_to(max(0, media.player.duration() - 1)), "End")
        add("repeat", tr("Repetir"), "mediarepeat", media.toggle_repeat, checkable=True)
        add("mute", tr("Silenciar"), "mediamuted", media.toggle_mute, "M", checkable=True)
        add("segment_start", tr("Marcar el inicio del segmento"), "segmentstart", media.mark_segment_start, "I")
        add("segment_end", tr("Marcar el fin del segmento"), "segmentend", media.mark_segment_end, "O")
        add("segment_loop", tr("Repetir los segmentos"), "segmentloop", lambda: media.set_loop_segment(not media.loop_segment), "B", True)
        add("segment_prev", tr("Segmento anterior"), "", lambda: media.go_to_segment(-1), "[")
        add("segment_next", tr("Segmento siguiente"), "", lambda: media.go_to_segment(1), "]")
        add("segment_start_here", tr("Mover aquí el inicio del segmento"), "segmentstart",
            lambda: media.edge_here("start", self.segments_dock._chosen_row()), "Alt+I")
        add("segment_end_here", tr("Mover aquí el fin del segmento"), "segmentend",
            lambda: media.edge_here("end", self.segments_dock._chosen_row()), "Alt+O")
        add("segment_remove", tr("Quitar el segmento actual"), "", media.remove_current_segment, "Shift+I")
        add("segment_clear", tr("Quitar todos los segmentos"), "", media.clear_segments)
        add("segment_list", tr("Lista de segmentos"), "segmentlist", self.toggle_segments_dock, checkable=True)
        add("split", tr("Dividir aquí"), "", self.split_here, "S")
        add("detect_tracks", tr("Detectar las pistas por los silencios…"), "", self.detect_tracks, "Ctrl+D")
        add("export", tr("Exportar…"), "exportclip", self.export_segments, "Ctrl+E")
        add("remove_segments", tr("Quitar los segmentos del audio…"), "", lambda: self.export_segments(remove=True), "Ctrl+Shift+E")
        add("convert", tr("Convertir a otro formato…"), "", self.convert_current)
        add("join", tr("Unir la lista de reproducción en un archivo…"), "", self.join_playlist, "Ctrl+J")
        add("effects", tr("Efectos"), "effects", lambda: self.effects_dock.setVisible(not self.effects_dock.isVisible()), "F", True)
        add("listen", tr("Escuchar el resultado"), "", self.listen_result, "Ctrl+P")
        add("undo", tr("Deshacer"), "undo", self.undo, "Ctrl+Z")
        add("redo", tr("Rehacer"), "redo", self.redo, "Ctrl+Shift+Z")
        self.actions_by_key["redo"].setShortcuts(["Ctrl+Shift+Z", "Ctrl+Y"])
        add("zoom_in", tr("Acercar"), "zoomin", lambda: view.zoom(ZOOM_STEP, self._zoom_center()), "+")
        add("zoom_out", tr("Alejar"), "zoomout", lambda: view.zoom(1 / ZOOM_STEP, self._zoom_center()), "-")
        add("zoom_fit", tr("Ver todo el audio"), "zoomfit", view.zoom_fit, "0")
        add("playlist", tr("Lista de reproducción"), "playlist", self.toggle_playlist, "Ctrl+L", True)
        add("tags", tr("Etiquetas"), "properties", lambda: self.tags_dock.setVisible(not self.tags_dock.isVisible()), "Ctrl+T", True)
        add("reveal", tr("Mostrar en el panel"), "folder", self.reveal_current)
        add("open_system", tr("Abrir con la aplicación del sistema"), "", self.open_with_system)
        add("close", tr("Cerrar"), "", self.close, "Esc")
        self.actions_by_key["reveal"].setEnabled(self.host is not None)
        # «+» se escribe con Mayús en muchos teclados, y en el numérico es otra tecla: las dos cuentan.
        self.actions_by_key["zoom_in"].setShortcuts(["+", "=", "Ctrl++"])
        self.actions_by_key["zoom_out"].setShortcuts(["-", "Ctrl+-"])
        for key in SEGMENT_ACTIONS:
            self.actions_by_key[key].setEnabled(False)  # hasta que haya un segmento
        self.actions_by_key["repeat"].setChecked(media.repeat_button.isChecked())
        self.actions_by_key["mute"].setChecked(media.mute_button.isChecked())
        self._update_zoom_actions()
        self.actions_by_key["join"].setEnabled(False)  # hasta que haya una lista de reproducción con dos o más

    def _speed_menu(self, menu: QMenu) -> None:
        group = QActionGroup(menu)
        for rate in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            choice = menu.addAction(f"{rate:g}x ({tr('Normal')})" if rate == 1.0 else f"{rate:g}x", lambda r=rate: self.media.set_playback_rate(r))
            choice.setCheckable(True)
            group.addAction(choice)
        menu.aboutToShow.connect(lambda: [choice.setChecked(abs(float(choice.text().split("x")[0]) - self.media.playback_rate) < 0.01)
                                          for choice in group.actions()])

    def _build_menus(self) -> None:
        by_key = self.actions_by_key
        bar = self.menuBar()
        for title, keys in ((tr("&Archivo"), ("export", "remove_segments", "convert", "join", None, "open_system", "reveal", None, "close")),
                            (tr("&Editar"), ("undo", "redo", None, "effects", "listen")),
                            (tr("&Reproducción"), ("play", "stop", None, "seek_back", "seek_forward", "long_back", "long_forward", "go_start",
                                                   "go_end", None, "speed", None, "repeat", "mute")),
                            (tr("&Segmentos"), SEGMENT_MENU),
                            (tr("&Ver"), ("previous", "next", None, "zoom_in", "zoom_out", "zoom_fit", None, "playlist", "tags"))):
            menu = bar.addMenu(title)
            for key in keys:
                if key is None:
                    menu.addSeparator()
                elif key == "speed":
                    self._speed_menu(menu.addMenu(tr("Velocidad de reproducción")))
                else:
                    menu.addAction(by_key[key])

    def _build_toolbar(self) -> None:
        self.toolbar = QToolBar(tr("Editor de audio"))
        self.toolbar.setObjectName("audioToolbar")
        self.toolbar.setMovable(False)
        self.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        for key in TOOLBAR:
            if key is None:
                self.toolbar.addSeparator()
            else:
                self.toolbar.addAction(self.actions_by_key[key])
        self.addToolBar(self.toolbar)

    def createPopupMenu(self) -> QMenu:
        return None  # la barra no se oculta: sin ella no habría forma de volver a verla

    def _build_status_bar(self) -> None:
        self.status_labels: dict[str, QLabel] = {}
        bar = self.statusBar()
        bar.setStyleSheet("QStatusBar::item { border: none; }")
        for position, key in enumerate(("name", "position", "format", "size", "time", "segment")):
            if position:
                line = QFrame()
                line.setFrameShape(QFrame.Shape.VLine)
                line.setStyleSheet(f"color: {theme.current().border};")
                bar.addWidget(line)
            label = QLabel()
            label.setContentsMargins(4, 0, 4, 0)
            bar.addWidget(label)
            self.status_labels[key] = label

    def apply_icons(self) -> None:
        for key, icon in self._icons.items():
            self.actions_by_key[key].setIcon(themed(icon))
        self.media.apply_icons()
        self.segments_dock.remove_button.setIcon(themed("delete"))
        self.segments_dock.export_button.setIcon(themed("exportclip"))
        self.effects_dock.apply_icons()
        self.playlist_dock.apply_icons()
        self.wave.view.update()

    def apply_bar_buttons(self) -> None:
        self.media.apply_bar_buttons()

    # ---------------------------------------------------------------- archivo
    def load_current(self) -> None:
        path = self.current_path
        self.setWindowTitle(f"{path} — {APP_NAME}")
        self.stack.setCurrentWidget(self.player_page)
        labels = self.status_labels
        labels["name"].setText(os.path.basename(path))
        self._show_position()
        for key in ("format", "time", "segment"):
            labels[key].setText("")
        try:
            labels["size"].setText(format_size(os.path.getsize(path)))
        except OSError:
            labels["size"].setText("")
        self._apply_playlist_mode()
        self._now_playing = path
        self.media.load(path, True)
        if self.playlist_active():
            self.playlist_dock.show_list(self.paths, self.index)
        self.wave.view.set_duration(0)
        self._history, self._history_index = [], -1  # lo que se hizo era del archivo anterior
        self._record_history()
        self._show_info(None)
        self._read_info(path)
        self._read_waveform(path)
        if self.host is not None:
            self.host.viewer_image_changed(self.origin, path)

    def _read_info(self, path: str) -> None:
        """Las etiquetas: leerlas puede necesitar ffprobe, que tarda, así que en segundo plano."""
        if self._info_call is not None:
            self._info_call.sink.cancel()
        ffmpeg_dir = self.config.get("ffmpeg_dir", "")
        self._info_call = run_bg(lambda _sink: read_media_info(path, ffmpeg_dir),
                                 on_done=lambda info: self._show_info(info) if path == self.current_path else None,
                                 on_error=lambda _exc: None)

    def _show_info(self, info) -> None:
        self.info = info
        path = self.current_path
        title = getattr(info, "title", "") or os.path.splitext(os.path.basename(path))[0]
        self.title.setText(title)
        self.subtitle.setText(" — ".join(part for part in (getattr(info, "artist", ""), getattr(info, "album", "")) if part))
        details = format_details(info)
        self.details.setText(details)
        self.status_labels["format"].setText(details)
        pixmap = QPixmap()
        if info is not None and info.cover and pixmap.loadFromData(info.cover):
            self.cover.setPixmap(pixmap.scaled(COVER_SIZE, COVER_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))
        else:
            self.cover.setPixmap(themed("openaudio").pixmap(COVER_SIZE // 2, COVER_SIZE // 2))
        self.tags_dock.show_info(info)

    def _read_waveform(self, path: str) -> None:
        if self._wave_call is not None:
            self._wave_call.sink.cancel()
            self._wave_call = None
        ffmpeg = find_ffmpeg(self.config)
        if ffmpeg is None:
            self.wave.view.set_waveform(None, tr("Sin FFmpeg no se puede dibujar la forma de onda; el audio se oye igual. "
                                                 "Su carpeta se elige en Preferencias → General → Programas."))
            return
        self.wave.view.set_waveform(None, tr("Calculando la forma de onda…"))
        folder = waveform_cache_dir()
        duration = int(getattr(self.info, "duration", 0) * 1000)

        def progress(state) -> None:
            done, total, _name = state
            if path == self.current_path and total:
                self.wave.view.set_waveform(None, tr("Calculando la forma de onda… {percent} %", percent=done * 100 // total))

        def done(result) -> None:
            if path == self.current_path:
                self.wave.view.set_waveform(result)

        def failed(exc) -> None:
            if path == self.current_path and not isinstance(exc, Cancelled):
                self.wave.view.set_waveform(None, str(exc))

        self._wave_call = run_bg(lambda sink: waveform.waveform_of(ffmpeg, path, folder, duration, sink),
                                 on_done=done, on_error=failed, on_progress=progress)

    def _failed(self, message: str) -> None:
        self.media.clear()
        self.message.setText(tr("No se pudo reproducir {basename}\n{message}", basename=os.path.basename(self.current_path), message=message))
        self.stack.setCurrentWidget(self.failure_page)

    # ---------------------------------------------------------------- reproducción
    def _position_changed(self, position: int) -> None:
        playing = self.media.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.wave.view.set_position(position, follow=playing)
        self.status_labels["time"].setText(format_position(position))
        if self.segments_dock.isVisible():
            self.segments_dock.show_current(position)

    def _seek_to(self, position: int) -> None:
        if self.media.has_source:
            self.media.player.setPosition(position)
            self.wave.view.set_position(position)

    def seek_by(self, milliseconds: int) -> None:
        player = self.media.player
        if self.media.has_source:
            # Sin llegar al final exacto: pedirlo lo detendría y lo llevaría al principio.
            self._seek_to(max(0, min(player.position() + milliseconds, player.duration() - 1)))

    def _zoom_center(self) -> int:
        """Se acerca hacia lo que suena si se ve; si no, hacia el centro de lo que se ve."""
        start, length = self.wave.view.visible_range()
        position = self.media.player.position()
        return position if start <= position <= start + length else int(start + length / 2)

    def _update_zoom_actions(self) -> None:
        if hasattr(self, "actions_by_key") and "zoom_fit" in self.actions_by_key:
            zoomed = self.wave.view.zoomed
            self.actions_by_key["zoom_fit"].setEnabled(zoomed)
            self.actions_by_key["zoom_out"].setEnabled(zoomed)

    # ---------------------------------------------------------------- segmentos
    def toggle_segments_dock(self) -> None:
        self.segments_dock.setVisible(not self.segments_dock.isVisible())

    def _segment_changed(self) -> None:
        segments, by_key = self.media.segments, self.actions_by_key
        self.wave.view.set_segments(segments, self.media.pending_start)
        chosen = marks.chosen(segments)
        for key in SEGMENT_ACTIONS:
            by_key[key].setEnabled(bool(segments))
        by_key["segment_remove"].setEnabled(bool(segments) or self.media.pending_start is not None)
        by_key["segment_loop"].setEnabled(bool(chosen))
        by_key["remove_segments"].setEnabled(bool(chosen))
        self._effects_changed(record=False)
        self._history_timer.start()
        by_key["segment_loop"].setChecked(self.media.loop_segment)
        self.status_labels["segment"].setText(
            tr("{count} segmentos · {length}", count=len(chosen), length=marks.format_length(sum(end - start for start, end in chosen)))
            if chosen else "")

    def split_here(self) -> None:
        if not self.media.split_segment_here():
            self.statusBar().showMessage(tr("Para dividir, ponte dentro de un segmento, no justo en su borde"), 5000)

    # ---------------------------------------------------------------- exportar
    def _ffmpeg(self, what: str) -> str | None:
        ffmpeg = find_ffmpeg(self.config)
        if ffmpeg is None:
            QMessageBox.information(self, APP_NAME, tr("Para {what} hace falta FFmpeg.\nPuedes indicar su carpeta en Preferencias › General › Programas.",
                                                       what=what))
        return ffmpeg

    def export_segments(self, remove: bool = False) -> None:
        """Guarda los segmentos elegidos, o todo menos ellos, en un archivo nuevo: unidos, o cada uno en el suyo. Sin segmentos, el audio
        entero: para guardarlo con los efectos o en otro formato."""
        chosen = marks.chosen(self.media.segments)
        duration = self.media.player.duration()
        if not self.current_path or duration <= 0 or (remove and not chosen):
            return
        ffmpeg = self._ffmpeg(tr("exportar"))
        if ffmpeg is None:
            return
        self.media.player.pause()
        effects = self.effects_dock.value()
        dialog = AudioExportDialog(self.current_path, chosen, duration, self, remove=remove, effects=effects if effects.active else None)
        if dialog.exec() != AudioExportDialog.DialogCode.Accepted:
            return
        source, target, ranges = self.current_path, dialog.target.text().strip(), dialog.ranges
        one_per_file, fast, fmt = dialog.one_per_file, dialog.copy, dialog.picker.value()
        applied = effects if dialog.apply_effects_chosen else None
        kbps = audio_formats.bitrate_kbps(getattr(self.info, "bitrate", 0))
        rate = getattr(self.info, "sample_rate", 0)
        shown = tr("{count} archivos", count=len(ranges)) if one_per_file else os.path.basename(target)
        run_with_progress(self, tr("Exportar el audio"), tr("Exportando {basename}…", basename=shown), 1000,
                          lambda sink: audio_edit.export(ffmpeg, source, target, ranges, one_per_file, fast, kbps, Scaled(sink, 1000), fmt,
                                                         applied, rate),
                          self._saved, tr("No se pudo exportar el audio: {exc}"))

    def _saved(self, paths: list[str]) -> None:
        if len(paths) == 1:
            message = tr("Guardado: {basename}", basename=os.path.basename(paths[0]))
        else:
            message = tr("{count} archivos guardados en {folder}", count=len(paths), folder=os.path.dirname(paths[0]) if paths else "")
        self.statusBar().showMessage(message, 8000)

    def detect_tracks(self) -> None:
        """Marca como segmentos lo que suena entre los silencios, para revisarlo y exportarlo pista a pista."""
        duration = self.media.player.duration()
        if not self.current_path or duration <= 0:
            return
        ffmpeg = self._ffmpeg(tr("buscar los silencios"))
        if ffmpeg is None:
            return
        dialog = SilenceDialog(self)
        if dialog.exec() != SilenceDialog.DialogCode.Accepted:
            return
        noise, silence, track = dialog.values
        path = self.current_path

        def found(silences: list[tuple[int, int]]) -> None:
            if path != self.current_path:
                return
            tracks = audio_edit.tracks_between(silences, duration, track)
            if not tracks:
                QMessageBox.information(self, APP_NAME, tr("No se encontraron silencios que separen pistas. Prueba con un umbral más alto "
                                                           "(por ejemplo, −30 dB) o un silencio más corto."))
                return
            if self.media.segments:
                answer = QMessageBox.question(self, APP_NAME, tr("Se encontraron {count} pistas. Sustituyen a los {old} segmentos marcados. ¿Seguir?",
                                                                 count=len(tracks), old=len(self.media.segments)))
                if answer != QMessageBox.StandardButton.Yes:
                    return
            self.media.replace_segments([marks.Segment(start, end) for start, end in tracks])
            self.segments_dock.show()
            self.statusBar().showMessage(tr("{count} pistas marcadas como segmentos", count=len(tracks)), 8000)

        run_with_progress(self, tr("Detectar las pistas por los silencios"), tr("Buscando los silencios…"), duration,
                          lambda sink: audio_edit.detect_silences(ffmpeg, path, duration, noise, silence, sink),
                          found, tr("No se pudieron buscar los silencios: {exc}"))

    def convert_current(self) -> None:
        """El archivo entero en otro formato, con los efectos si los hay."""
        if not self.current_path:
            return
        ffmpeg = self._ffmpeg(tr("convertir"))
        if ffmpeg is None:
            return
        self.media.player.pause()
        dialog = ConvertDialog([self.current_path], self.config, self)
        effects = self.effects_dock.value()
        if effects.active:
            dialog.apply_effects.setVisible(True)
            dialog.apply_effects.setText(tr("Aplicar los efectos: {summary}", summary=effects.summary()))
            dialog.apply_effects.setChecked(True)
        if dialog.exec() != ConvertDialog.DialogCode.Accepted:
            return
        source, fmt, folder = self.current_path, dialog.picker.value(), dialog.target_folder
        applied = effects if effects.active and dialog.apply_effects.isChecked() else None

        def converted(result) -> None:
            created, failed = result
            if failed:
                QMessageBox.warning(self, APP_NAME, tr("No se pudo convertir: {exc}", exc=failed[0][1]))
            else:
                self._saved(created)

        run_with_progress(self, tr("Convertir el audio"), tr("Convirtiendo {basename}…", basename=os.path.basename(source)), 1000,
                          lambda sink: audio_edit.convert(ffmpeg, [source], folder, fmt, applied, Scaled(sink, 1000)), converted,
                          tr("No se pudo convertir: {exc}"))

    def _update_join(self) -> None:
        if hasattr(self, "actions_by_key"):
            ready = self.playlist_active() and len(self.paths) >= 2
            self.actions_by_key["join"].setEnabled(ready)
            self.join_button.setEnabled(ready)

    def join_playlist(self) -> None:
        """Une los archivos de la lista de reproducción, en su orden, en uno nuevo: con el formato que se elija y, si se quiere, los efectos
        aplicados al resultado entero."""
        if not self.playlist_active() or len(self.paths) < 2:
            QMessageBox.information(self, APP_NAME, tr("Para unir, abre la lista de reproducción (Ctrl+L) y pon en ella al menos dos archivos, "
                                                       "en el orden en que quieras unirlos."))
            return
        ffmpeg = self._ffmpeg(tr("unir"))
        if ffmpeg is None:
            return
        self.media.player.pause()
        effects = self.effects_dock.value()
        dialog = JoinDialog(self.paths, self, effects if effects.active else None)
        if dialog.exec() != JoinDialog.DialogCode.Accepted:
            return
        sources, target, fmt = list(self.paths), dialog.target.text().strip(), dialog.picker.value()
        applied = effects if dialog.apply_effects.isChecked() else None
        run_with_progress(self, tr("Unir la lista en un archivo"), tr("Uniendo {count} archivos…", count=len(sources)), 1000,
                          lambda sink: [audio_edit.join(ffmpeg, sources, target, fmt, applied, Scaled(sink, 1000))],
                          self._saved, tr("No se pudieron unir: {exc}"))

    # ---------------------------------------------------------------- efectos
    def _effects_changed(self, record: bool = True) -> None:
        """La forma de onda enseña el volumen y los fundidos donde caerán: al principio y al final de lo que se exportaría."""
        effects = self.effects_dock.value()
        chosen = marks.chosen(self.media.segments)
        duration = self.media.player.duration()
        start, end = (chosen[0][0], chosen[-1][1]) if chosen else (0, duration)
        view = self.wave.view
        view.set_effects(10 ** (effects.gain_db / 20), (start, round(effects.fade_in_ms * effects.tempo), end,
                                                         round(effects.fade_out_ms * effects.tempo)) if end > start else None)
        self.actions_by_key["listen"].setEnabled(self.media.has_source)
        if record:
            self._history_timer.start()

    def listen_result(self) -> None:
        """Prepara con FFmpeg el resultado (los segmentos elegidos o todo el audio, con los efectos) en un archivo temporal y lo reproduce
        en una ventana aparte, sin tocar el editor."""
        duration = self.media.player.duration()
        if not self.current_path or duration <= 0:
            return
        ffmpeg = self._ffmpeg(tr("escuchar el resultado"))
        if ffmpeg is None:
            return
        self.media.player.pause()
        ranges = marks.chosen(self.media.segments) or [(0, duration)]
        handle, target = tempfile.mkstemp(prefix="dctt-resultado-", suffix=".flac")
        os.close(handle)
        source, effects, rate = self.current_path, self.effects_dock.value(), getattr(self.info, "sample_rate", 0)
        title = os.path.basename(source)

        def ready(paths: list[str]) -> None:
            preview = PreviewPlayer(paths[0], title, self.config, self)
            preview.show()
            self._preview = preview

        def failed_cleanup(*_args) -> None:
            try:
                os.remove(target)
            except OSError:
                pass

        run_with_progress(self, tr("Escuchar el resultado"), tr("Preparando el resultado…"), 1000,
                          lambda sink: _or_cleanup(lambda: audio_edit.export(ffmpeg, source, target, ranges, False, False,
                                                                              audio_formats.DEFAULT_KBPS, Scaled(sink, 1000),
                                                                              audio_formats.AudioFormat("flac"), effects, rate), failed_cleanup),
                          ready, tr("No se pudo preparar el resultado: {exc}"))

    # ---------------------------------------------------------------- deshacer
    def _state(self) -> tuple[dict, tuple]:
        return self.effects_dock.value().to_dict(), tuple((s.start, s.end, s.chosen) for s in self.media.segments)

    def _record_history(self) -> None:
        if self._restoring:
            return
        state = self._state()
        if 0 <= self._history_index < len(self._history) and self._history[self._history_index] == state:
            self._update_history_actions()
            return
        self._history = self._history[:self._history_index + 1] + [state]
        self._history = self._history[-HISTORY_SIZE:]
        self._history_index = len(self._history) - 1
        self._update_history_actions()

    def _restore(self, index: int) -> None:
        self._history_timer.stop()
        self._history_index = index
        effects, segments = self._history[index]
        self._restoring = True
        try:
            self.effects_dock.set_value(Effects.from_dict(effects))
            self.media.replace_segments([marks.Segment(start, end, chosen) for start, end, chosen in segments])
            self._effects_changed(record=False)
        finally:
            self._restoring = False
        self._history_timer.stop()  # lo que acaba de restaurarse no es un cambio nuevo
        self._update_history_actions()

    def undo(self) -> None:
        self._history_timer.stop()
        self._record_history()  # un cambio que aún no se había asentado también se deshace
        if self._history_index > 0:
            self._restore(self._history_index - 1)

    def redo(self) -> None:
        if self._history_index + 1 < len(self._history):
            self._restore(self._history_index + 1)

    def _update_history_actions(self) -> None:
        if "undo" in getattr(self, "actions_by_key", {}):
            self.actions_by_key["undo"].setEnabled(self._history_index > 0)
            self.actions_by_key["redo"].setEnabled(self._history_index + 1 < len(self._history))

    # ---------------------------------------------------------------- ventana
    def open_with_system(self) -> None:
        if self.current_path:
            self.media.player.pause()
            open_externally(self.current_path)

    def reveal_current(self) -> None:
        if self.host is not None and self.current_path:
            self.host.viewer_reveal(self.current_path)

    def closeEvent(self, event) -> None:
        self._closing = True
        for call in (self._wave_call, self._info_call):
            if call is not None:
                call.sink.cancel()
        self.media.clear()  # deja de sonar y suelta el archivo
        if not self.isMinimized():
            self.config[GEOMETRY_KEY] = bytes(self.saveGeometry().toHex()).decode()
        if hasattr(self.config, "save"):
            try:
                self.config.save()
            except OSError:
                pass
        super().closeEvent(event)


def _or_cleanup(work, cleanup):
    """Hace `work()`; si falla o se cancela, `cleanup()` antes de seguir con el error."""
    try:
        return work()
    except BaseException:
        cleanup()
        raise

