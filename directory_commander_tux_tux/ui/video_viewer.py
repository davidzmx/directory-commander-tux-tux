"""Visor de vídeo en ventana propia: los controles del visor lateral, fotograma a fotograma y guardar un fotograma como PNG.

Se importa al abrir el primer vídeo, porque iniciar Qt Multimedia lleva tiempo.
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QByteArray, QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QIcon, QPainter, QPen, QPixmap, QTransform
from PySide6.QtMultimedia import QMediaPlayer, QtVideo, QVideoFrame
from PySide6.QtWidgets import (QApplication, QDockWidget, QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QStackedWidget, QToolBar,
                               QToolButton, QVBoxLayout, QWidget, QWidgetAction)

from .. import APP_NAME
from ..core import ai_metadata, area_path, bar_buttons, segments as marks
from ..core.listing import format_size
from . import image_ops, theme
from .ai_prompt_dock import AIPromptDock
from .open_external import open_externally
from .background import run_bg
from .clip_export import ClipExportDialog, find_ffmpeg, run_export
from .crop_overlay import CropOverlay
from .window_state import enter_fullscreen, leave_fullscreen
from .icons import app_icon, themed
from .media_player import MediaPlayer, format_position
from .playlist import PlaylistDock, next_index
from .shell_menu import tidy_separators
from ..core.i18n import N_, tr

SEEK_STEP_MS = 5000
PIN_KEY = "video_fullscreen_controls_pinned"
# Proporciones del área, en grupos: sin grupo, «Libre» (sin proporción) y el cuadrado; después las horizontales y las verticales.
ASPECT_GROUPS = (
    ("", (("free", N_("Libre"), None), ("1:1", N_("Cuadrado"), 1.0))),
    (N_("Horizontal"), (("16:9", N_("Panorámico"), 16 / 9), ("21:9", N_("Ultrapanorámico"), 21 / 9), ("4:3", N_("Clásico"), 4 / 3),
                        ("3:2", N_("Estándar"), 3 / 2), ("5:4", N_("Paisaje"), 5 / 4))),
    (N_("Vertical"), (("9:16", N_("Historia de redes sociales"), 9 / 16), ("4:5", N_("Publicación de redes sociales"), 4 / 5),
                      ("3:4", N_("Tradicional"), 3 / 4), ("2:3", N_("Retrato"), 2 / 3), ("10:16", N_("Retrato alargado"), 10 / 16))),
)
ASPECTS = tuple(aspect for _title, group in ASPECT_GROUPS for aspect in group)


def aspect_icon(aspect: float | None, color: str) -> QIcon:
    """Un rectángulo con la forma de la proporción; sin proporción, un cuadrado de trazos."""
    side, ratio = 16, 2  # dibujado al doble, para que se vea nítido en pantallas con escala
    pixmap = QPixmap(side * ratio, side * ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.5 * ratio)
    if aspect is None:
        pen.setStyle(Qt.PenStyle.DashLine)
        aspect = 1.0
    painter.setPen(pen)
    room = (side - 2) * ratio
    width, height = (room, room / aspect) if aspect >= 1 else (room * aspect, room)
    painter.drawRoundedRect(QRectF((side * ratio - width) / 2, (side * ratio - height) / 2, width, height), ratio, ratio)
    painter.end()
    return QIcon(pixmap)
CONTROLS_EDGE_PX = 90  # en pantalla completa, los controles aparecen al acercar el ratón a esta distancia del borde de abajo
CONTROLS_HIDE_S = 0.35  # y se ocultan este tiempo después de alejarlo
CONTROLS_CHECK_MS = 80
# Sin texto aunque los demás lo lleven: se entienden por el icono, y con texto los del segmento ocupaban media barra.
ICON_ONLY = {"previous", "next", "segment_start", "segment_end", "segment_loop", "export_segment", "segment_list", "playlist", "area"}
SEGMENT_MENU = ("segment_start", "segment_end", None, "segment_start_here", "segment_end_here", None, "segment_loop", "segment_prev", "segment_next", None, "segment_remove",
                "segment_clear", None, "segment_list", "export_segment")
SEGMENT_ACTIONS = ("segment_loop", "segment_prev", "segment_next", "segment_start_here", "segment_end_here", "segment_remove", "segment_clear",
                   "export_segment")  # solo con segmentos


def _tenths(milliseconds: int) -> str:
    """Hasta las décimas: un segmento se marca fotograma a fotograma, y los segundos se quedan cortos."""
    return f"{format_position(milliseconds)}.{milliseconds % 1000 // 100}"


class VideoAreaOverlay(CropOverlay):
    """La selección de un área, sobre el vídeo. Se guarda en píxeles del vídeo tal como se ve (girado o volteado)."""

    def __init__(self, video) -> None:
        super().__init__(video.viewport())
        self.video = video

    def image_on_screen(self) -> QRectF:
        rect = self.video.sceneRect()
        if rect.isEmpty():
            return QRectF()
        return QRectF(self.video.mapFromScene(rect).boundingRect())


class SegmentsDock(QDockWidget):
    """La lista de los segmentos marcados. La casilla elige cuáles se repiten y se exportan; doble clic va a su inicio."""

    def __init__(self, media: MediaPlayer, parent=None) -> None:
        super().__init__(tr("Segmentos"), parent)
        self.setObjectName("segmentsDock")
        self.media = media
        self._filling = False
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list.itemChanged.connect(self._item_changed)
        self.list.itemActivated.connect(lambda item: media.player.setPosition(media.segments[self.list.row(item)].start))
        self.list.installEventFilter(self)
        self.remove_button = QPushButton(themed("delete"), tr("Quitar"))
        self.remove_button.setToolTip(tr("Quitar los segmentos seleccionados en la lista (Supr)"))
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button = QPushButton(tr("Quitar todos"))
        self.clear_button.clicked.connect(media.clear_segments)
        self.export_button = QPushButton(themed("exportclip"), tr("Exportar…"))
        # Corregir un segmento: su inicio o su fin, a la posición del vídeo. Antes se puede afinar fotograma a fotograma.
        self.start_here_button = QPushButton(themed("segmentstart"), tr("Inicio aquí"))
        self.start_here_button.setToolTip(tr("El inicio del segmento elegido en la lista pasa a la posición del vídeo (Alt+I)"))
        self.start_here_button.clicked.connect(lambda: media.edge_here("start", self._chosen_row()))
        self.end_here_button = QPushButton(themed("segmentend"), tr("Fin aquí"))
        self.end_here_button.setToolTip(tr("El fin del segmento elegido en la lista pasa a la posición del vídeo (Alt+O)"))
        self.end_here_button.clicked.connect(lambda: media.edge_here("end", self._chosen_row()))
        self.list.currentRowChanged.connect(lambda _row: self._update_edge_buttons())
        self.total = QLabel()
        edges = QHBoxLayout()
        edges.setContentsMargins(0, 0, 0, 0)
        edges.addWidget(self.start_here_button)
        edges.addWidget(self.end_here_button)
        edges.addStretch(1)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        for button in (self.remove_button, self.clear_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(self.export_button)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(6, 4, 6, 6)
        column.addWidget(self.list, 1)
        column.addWidget(self.total)
        column.addLayout(edges)
        column.addLayout(buttons)
        self.setWidget(content)
        media.segmentChanged.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        segments = self.media.segments
        self._filling = True
        try:
            while self.list.count() > len(segments):
                self.list.takeItem(self.list.count() - 1)
            for row, segment in enumerate(segments):
                item = self.list.item(row)
                if item is None:
                    item = QListWidgetItem()
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    self.list.addItem(item)
                item.setText(f"{row + 1}.  {_tenths(segment.start)} – {_tenths(segment.end)}   ({marks.format_length(segment.duration)})")
                item.setCheckState(Qt.CheckState.Checked if segment.chosen else Qt.CheckState.Unchecked)
        finally:
            self._filling = False
        chosen = marks.chosen(segments)
        self.total.setText(tr("{chosen} de {count} elegidos · {length}", chosen=len(chosen), count=len(segments),
                              length=marks.format_length(sum(end - start for start, end in chosen))) if segments else
                           tr("Marca el inicio con I y el fin con O; puedes marcar varios"))
        for button in (self.remove_button, self.clear_button):
            button.setEnabled(bool(segments))
        self._update_edge_buttons()
        self.export_button.setEnabled(bool(chosen))

    def show_current(self, position: int) -> None:
        """Marca en la lista el segmento que se está viendo, sin quitarle el foco a nadie."""
        index = marks.at(self.media.segments, position)
        if index is not None and self.list.currentRow() != index and not self.list.hasFocus():
            self.list.setCurrentRow(index)

    def _item_changed(self, item: QListWidgetItem) -> None:
        if not self._filling:
            self.media.set_segment_chosen(self.list.row(item), item.checkState() == Qt.CheckState.Checked)

    def _chosen_row(self) -> int | None:
        """El segmento elegido en la lista; sin ninguno, el que toque según la posición del vídeo."""
        row = self.list.currentRow()
        return row if 0 <= row < len(self.media.segments) and self.list.item(row).isSelected() else None

    def _update_edge_buttons(self) -> None:
        for button in (self.start_here_button, self.end_here_button):
            button.setEnabled(bool(self.media.segments))

    def remove_selected(self) -> None:
        for row in sorted((self.list.row(item) for item in self.list.selectedItems()), reverse=True):
            self.media.remove_segment(row)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.list and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Delete:
            self.remove_selected()
            return True
        return super().eventFilter(watched, event)


class VideoViewer(QMainWindow):
    """Un clic en el vídeo o Espacio reproduce o pausa; ← → un fotograma, Mayús + ← → cinco segundos, Re Pág y Av Pág cambian de vídeo,
    F pantalla completa, Esc cerrar. I y O marcan el inicio y el fin de un segmento; se pueden marcar varios. Los elegidos se repiten
    en bucle, uno tras otro (B lo activa o no), y se pueden guardar unidos o cada uno por su lado, como vídeo o GIF.

    `host` y `origin` son como en el visor de imágenes."""

    def __init__(self, config, paths: list[str], start: int = 0, parent=None, host=None, origin=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setWindowIcon(app_icon())
        self.host = host
        self.origin = origin
        self.paths = paths
        self.index = max(0, min(start, len(paths) - 1))
        self._was_maximized = False
        self.config = config
        self._apply_initial_geometry()
        self._double_click = False

        self.media = MediaPlayer(config, windowed=True)
        self.media.failed.connect(self._failed)
        if host is not None:
            self.media.customizeRequested.connect(lambda: host.customize_bars(bar_buttons.VIDEO_CONTROLS, self))
        self.media.player.positionChanged.connect(self._position_changed)
        self.media.video.videoSink().videoFrameChanged.connect(self._frame_changed)
        self.media.player.metaDataChanged.connect(self._show_format)
        self.media.orientationChanged.connect(self._on_orientation_changed)
        self.media.segmentChanged.connect(self._segment_changed)
        self.media.repeat_button.toggled.connect(lambda c: self.actions_by_key["repeat"].setChecked(c) if "repeat" in self.actions_by_key else None)
        self.media.mute_button.toggled.connect(lambda c: self.actions_by_key["mute"].setChecked(c) if "mute" in self.actions_by_key else None)
        self.media.video.installEventFilter(self)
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
        self.stack = QStackedWidget()
        self.stack.addWidget(self.media)
        self.stack.addWidget(self.failure_page)
        self.setCentralWidget(self.stack)

        self.prompt_dock = AIPromptDock(self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.prompt_dock)
        self.resizeDocks([self.prompt_dock], [420], Qt.Orientation.Horizontal)
        self.prompt_dock.hide()
        self.prompt_dock.visibilityChanged.connect(self._on_prompt_dock_visibility_changed)
        self.segments_dock = SegmentsDock(self.media, self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.segments_dock)
        self.segments_dock.hide()
        self._segments_dock_offered = False  # se abre sola la primera vez que hay más de un segmento; luego, como la deje el usuario
        self.segments_dock.export_button.clicked.connect(lambda: self.export_segment())
        # La lista de reproducción: mientras está activa, es la lista del visor (Re Pág y Av Pág la recorren).
        self.playlist_dock = PlaylistDock(config, self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.playlist_dock)
        self.playlist_dock.hide()
        self.playlist_dock.playRequested.connect(self.go_to_index)
        self.playlist_dock.changed.connect(self._playlist_changed)
        self.playlist_dock.mode.currentIndexChanged.connect(lambda _index: self._apply_playlist_mode())
        self.playlist_dock.visibilityChanged.connect(self._playlist_dock_visibility)
        self._folder_paths: list[str] | None = None  # la lista de la carpeta, guardada mientras se usa la de reproducción
        self.media.finished.connect(self._media_finished)
        # En pantalla completa, los controles se ocultan y vuelven al acercar el ratón abajo, salvo si se fijan.
        self._controls_timer = QTimer(self, interval=CONTROLS_CHECK_MS)
        self._controls_timer.timeout.connect(self._check_controls)
        self._controls_seen = 0.0
        self.media.pin_button.setChecked(bool(config.get(PIN_KEY, False)))
        self.media.pinToggled.connect(self._pin_controls)
        # Un área del vídeo, para exportar solo esa parte o guardar ese trozo del fotograma.
        self.area = VideoAreaOverlay(self.media.video)
        self.area.hide()
        self.area.selectionChanged.connect(self._area_changed)
        # Si el área se mueve con el vídeo: dónde está en algunos momentos (milisegundo, x, y); entre ellos va en línea recta.
        self.area_keys: list[area_path.Key] = []
        self._area_size: tuple[int, int] | None = None
        self._placing_area = False  # la mueve el vídeo, no el usuario
        self.media.video.videoSink().videoFrameChanged.connect(lambda _frame: self._follow_area())

        self.actions_by_key: dict[str, QAction] = {}
        self._icons: dict[str, str] = {}
        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_status_bar()
        self.load_current()

    def _apply_initial_geometry(self) -> None:
        mode = self.config.get("viewer_window_mode", "remember")
        if mode == "remember":
            geom = self.config.get("viewer_geometry", "")
            if geom:
                self.restoreGeometry(QByteArray.fromHex(geom.encode()))
                return
        w = int(self.config.get("viewer_default_width", 1040))
        h = int(self.config.get("viewer_default_height", 720))
        self.resize(w, h)

    # ---------------------------------------------------------------- interfaz
    def _action(self, key: str, label: str, icon: str, slot, shortcut: str = "", checkable: bool = False) -> None:
        action = QAction(themed(icon), label, self)
        action.triggered.connect(lambda _checked=False: slot())
        if shortcut:
            action.setShortcut(shortcut)
            action.setToolTip(f"{label} ({shortcut})")
        action.setCheckable(checkable)
        self.addAction(action)  # así los atajos siguen activos en pantalla completa, con las barras ocultas
        self.actions_by_key[key] = action
        if icon:
            self._icons[key] = icon

    def _build_actions(self) -> None:
        add = self._action
        media = self.media
        add("previous", tr("Vídeo anterior"), "goback", lambda: self.step(-1), "PgUp")
        add("next", tr("Vídeo siguiente"), "goforward", lambda: self.step(1), "PgDown")
        add("play", tr("Reproducir o pausar"), "mediaplay", media.toggle_play, "Space")
        add("stop", tr("Detener"), "mediastop", media.stop)
        add("frame_back", tr("Fotograma anterior"), "framestepback", lambda: media.step_frame(-1), "Left")
        add("frame_forward", tr("Fotograma siguiente"), "framestepforward", lambda: media.step_frame(1), "Right")
        add("seek_back", tr("Retroceder 5 segundos"), "", lambda: self.seek_by(-SEEK_STEP_MS), "Shift+Left")
        add("seek_forward", tr("Avanzar 5 segundos"), "", lambda: self.seek_by(SEEK_STEP_MS), "Shift+Right")
        add("rotate_right", tr("Girar a la derecha"), "rotateright", lambda: media.rotate(90), "R")
        add("rotate_left", tr("Girar a la izquierda"), "rotateleft", lambda: media.rotate(-90), "L")
        add("flip_h", tr("Voltear horizontalmente"), "fliph", media.toggle_flip_horizontal, "H", checkable=True)
        add("flip_v", tr("Voltear verticalmente"), "flipv", media.toggle_flip_vertical, "V", checkable=True)
        add("reset_orientation", tr("Restablecer orientación"), "", media.reset_orientation, "0")
        add("repeat", tr("Repetir"), "mediarepeat", media.toggle_repeat, checkable=True)
        add("mute", tr("Silenciar"), "mediamuted", media.toggle_mute, "M", checkable=True)
        add("save_frame", tr("Guardar fotograma…"), "saveframe", self.save_frame_or_area, "Ctrl+S")
        add("save_area", tr("Guardar área seleccionada…"), "savecrop", lambda: self.save_frame(area_only=True), "Ctrl+Shift+S")
        add("area", tr("Seleccionar un área"), "crop", lambda: self.set_area_active(not self.area.isVisible()), "A", True)
        add("area_clear", tr("Quitar el área"), "", lambda: self.set_area_active(False))
        add("area_motion", tr("Mover el área con el vídeo"), "", lambda: self.set_area_motion(not self.area_keys), "K", True)
        add("area_key_remove", tr("Quitar la posición del área de este momento"), "", self.remove_area_key, "Shift+K")
        self.area_menu = QMenu(tr("Proporción y movimiento del área"), self)
        self._aspect_group = QActionGroup(self.area_menu)
        self._aspect_actions: list[tuple[QAction, float | None]] = []
        for title, group in ASPECT_GROUPS:
            if title:
                self.area_menu.addAction(self._menu_heading(tr(title)))
            for key, label, value in group:
                text = tr(label) if key == "free" else f"{key}   {tr(label)}"
                choice = self.area_menu.addAction(text, lambda v=value: self.set_area_aspect(v))
                choice.setCheckable(True)
                choice.setChecked(key == "free")
                self._aspect_group.addAction(choice)
                self._aspect_actions.append((choice, value))
        self.area_menu.addAction(self._menu_heading(tr("Movimiento")))
        self.area_menu.addAction(self.actions_by_key["area_motion"])
        self.area_menu.addAction(self.actions_by_key["area_key_remove"])
        # Con un área elegida, el botón de guardar el fotograma despliega las dos opciones: entero o solo el área.
        self.save_menu = QMenu(self)
        self._save_whole = self.save_menu.addAction(tr("Guardar el fotograma completo…"), self.save_frame)
        self._save_part = self.save_menu.addAction(tr("Guardar área seleccionada…"), lambda: self.save_frame(area_only=True))
        self._menu_icons()
        add("segment_start", tr("Marcar el inicio del segmento"), "segmentstart", media.mark_segment_start, "I")
        add("segment_end", tr("Marcar el fin del segmento"), "segmentend", media.mark_segment_end, "O")
        add("segment_loop", tr("Repetir los segmentos"), "segmentloop", lambda: media.set_loop_segment(not media.loop_segment), "B", True)
        add("segment_prev", tr("Segmento anterior"), "", lambda: media.go_to_segment(-1), "[")
        add("segment_next", tr("Segmento siguiente"), "", lambda: media.go_to_segment(1), "]")
        add("segment_start_here", tr("Mover aquí el inicio del segmento"), "segmentstart", lambda: media.edge_here("start", self.segments_dock._chosen_row()), "Alt+I")
        add("segment_end_here", tr("Mover aquí el fin del segmento"), "segmentend", lambda: media.edge_here("end", self.segments_dock._chosen_row()), "Alt+O")
        add("segment_remove", tr("Quitar el segmento actual"), "", media.remove_current_segment, "Shift+I")
        add("segment_clear", tr("Quitar todos los segmentos"), "", media.clear_segments)
        add("segment_list", tr("Lista de segmentos"), "segmentlist", self.toggle_segments_dock, checkable=True)
        add("export_segment", tr("Exportar los segmentos…"), "exportclip", self.export_segment, "Ctrl+E")
        add("ai_prompt", tr("Info de IA"), "comment", self.toggle_prompt_panel, checkable=True)
        add("fullscreen", tr("Pantalla completa"), "fullscreen", self.toggle_fullscreen, "F11", True)
        add("pin_controls", tr("Fijar los controles en pantalla completa"), "pin", lambda: self.media.pin_button.click(), checkable=True)
        add("actual_size", tr("Ver a tamaño real"), "zoomactual", self.show_actual_size, "Ctrl+1")
        add("playlist", tr("Lista de reproducción"), "playlist", self.toggle_playlist, "Ctrl+L", True)
        add("reveal", tr("Mostrar en el panel"), "folder", self.reveal_current)
        add("open_system", tr("Abrir con la aplicación del sistema"), "", self.open_with_system)
        add("close", tr("Cerrar"), "", self.close)
        self.actions_by_key["reveal"].setEnabled(self.host is not None)
        self.actions_by_key["save_frame"].setEnabled(False)
        self.actions_by_key["save_area"].setEnabled(False)
        self.actions_by_key["area_clear"].setEnabled(False)
        self.actions_by_key["area_motion"].setEnabled(False)
        self.actions_by_key["area_key_remove"].setEnabled(False)
        self.actions_by_key["ai_prompt"].setEnabled(False)
        self.actions_by_key["ai_prompt"].setVisible(False)
        for key in SEGMENT_ACTIONS:
            self.actions_by_key[key].setEnabled(False)  # hasta que haya un segmento
        self.actions_by_key["repeat"].setChecked(media.repeat_button.isChecked())
        self.actions_by_key["mute"].setChecked(media.mute_button.isChecked())

    def _populate_speed_menu(self, menu: QMenu) -> None:
        group = QActionGroup(menu)
        group.setExclusive(True)
        current = self.media.playback_rate
        for rate in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0):
            label = f"{rate:g}x ({tr('Normal')})" if rate == 1.0 else f"{rate:g}x"
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(abs(current - rate) < 0.01)
            group.addAction(act)
            act.triggered.connect(lambda _=False, r=rate: self.media.set_playback_rate(r))

    def build_video_context_menu(self) -> QMenu:
        menu = QMenu(self)
        by_key = self.actions_by_key
        menu.addAction(by_key["play"])
        menu.addAction(by_key["stop"])
        menu.addSeparator()
        menu.addAction(by_key["frame_back"])
        menu.addAction(by_key["frame_forward"])
        menu.addSeparator()
        menu.addAction(by_key["seek_back"])
        menu.addAction(by_key["seek_forward"])
        menu.addSeparator()
        speed_menu = menu.addMenu(tr("Velocidad de reproducción"))
        self._populate_speed_menu(speed_menu)
        menu.addSeparator()
        menu.addAction(by_key["rotate_right"])
        menu.addAction(by_key["rotate_left"])
        menu.addAction(by_key["flip_h"])
        menu.addAction(by_key["flip_v"])
        menu.addAction(by_key["reset_orientation"])
        menu.addSeparator()
        menu.addAction(by_key["repeat"])
        menu.addAction(by_key["mute"])
        menu.addSeparator()
        segment_menu = menu.addMenu(themed("segmentloop"), tr("Segmentos"))
        for key in SEGMENT_MENU:
            segment_menu.addSeparator() if key is None else segment_menu.addAction(by_key[key])
        menu.addSeparator()
        menu.addAction(by_key["save_frame"])
        menu.addAction(by_key["area"])
        menu.addMenu(self.area_menu)
        if self.current_area() is not None:
            menu.addAction(by_key["area_motion"])
            menu.addAction(by_key["save_area"])
            menu.addAction(by_key["area_clear"])
        menu.addSeparator()
        menu.addAction(by_key["playlist"])
        menu.addAction(by_key["actual_size"])
        menu.addAction(by_key["fullscreen"])
        menu.addAction(by_key["pin_controls"])
        return menu

    def _show_video_context_menu(self, pos: QPoint) -> None:
        menu = self.build_video_context_menu()
        menu.exec(pos)

    def _build_menus(self) -> None:
        by_key = self.actions_by_key
        bar = self.menuBar()
        for title, keys in ((tr("&Archivo"), ("save_frame", "save_area", "export_segment", None, "open_system", "reveal", None, "close")),
                            (tr("&Reproducción"), ("play", "stop", None, "frame_back", "frame_forward", None,
                                                   "seek_back", "seek_forward", None, "speed", None,
                                                   "rotate_right", "rotate_left", "flip_h", "flip_v", "reset_orientation", None,
                                                   "repeat", "mute")),
                            (tr("&Segmentos"), SEGMENT_MENU),
                            (tr("&Ver"), ("previous", "next", None, "playlist", None, "area", "area_menu", "area_motion", "area_key_remove", "area_clear", None, "actual_size", "fullscreen",
                                          "pin_controls", None, "ai_prompt"))):
            menu = bar.addMenu(title)
            for key in keys:
                if key is None:
                    menu.addSeparator()
                elif key == "speed":
                    speed_menu = menu.addMenu(tr("Velocidad de reproducción"))
                    self._populate_speed_menu(speed_menu)
                elif key == "area_menu":
                    menu.addMenu(self.area_menu)
                else:
                    menu.addAction(by_key[key])

    def _build_toolbar(self) -> None:
        self.toolbar = QToolBar(tr("Visor de vídeo"))
        self.toolbar.setMovable(False)
        self.toolbar.installEventFilter(self)
        self.addToolBar(self.toolbar)
        self.apply_bar_buttons()

    def createPopupMenu(self) -> QMenu:
        """Clic derecho en la barra."""
        menu = QMenu(self)
        cfg = getattr(self.host, "config", self.config)
        show_text = cfg.get("viewer_button_text", True)
        text_act = menu.addAction(tr("Mostrar texto en los botones"))
        text_act.setCheckable(True)
        text_act.setChecked(show_text)
        text_act.toggled.connect(self._toggle_button_text)
        menu.addSeparator()
        customize = menu.addAction(themed("prefs"), tr("Personalizar…"), lambda: self.host.customize_bars(bar_buttons.VIDEO_VIEWER, self))
        customize.setEnabled(self.host is not None)
        return menu

    def _toggle_button_text(self, checked: bool) -> None:
        cfg = getattr(self.host, "config", self.config)
        cfg["viewer_button_text"] = checked
        self.apply_bar_buttons()

    def apply_bar_buttons(self) -> None:
        """Pone en la barra los botones elegidos en las preferencias. Lo que se quite sigue en los menús y con su atajo."""
        by_key = self.actions_by_key
        config = getattr(self.host, "config", self.config)
        show_text = config.get("viewer_button_text", True)
        removed = bar_buttons.hidden(config, bar_buttons.VIDEO_VIEWER)
        self.toolbar.clear()
        keys = list(bar_buttons.arranged(config, bar_buttons.VIDEO_VIEWER))
        if "ai_prompt" in keys and "reveal" in keys:
            keys.remove("ai_prompt")
            keys.insert(keys.index("reveal"), "ai_prompt")
        for key in keys:
            if key == bar_buttons.SEPARATOR:
                self.toolbar.addSeparator()
            elif key not in removed:
                self.toolbar.addAction(by_key[key])
                button = self.toolbar.widgetForAction(by_key[key])
                if isinstance(button, QToolButton):
                    if show_text and key not in ICON_ONLY:
                        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                    else:
                        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        tidy_separators(self.toolbar)
        self._attach_button_menus()
        self.media.apply_bar_buttons()
        ext = self.toolbar.findChild(QToolButton, "qt_toolbar_ext_button")
        if ext is not None:
            ext.installEventFilter(self)

    def _show_toolbar_overflow_menu(self, ext_btn: QWidget) -> None:
        menu = QMenu(self)
        for action in self.toolbar.actions():
            w = self.toolbar.widgetForAction(action)
            if w is not None and not w.isVisible() and action.isVisible():
                if action.isSeparator():
                    menu.addSeparator()
                else:
                    menu.addAction(action)
        if menu.actions():
            pt = ext_btn.mapToGlobal(QPoint(0, ext_btn.height()))
            menu.exec(pt)

    def _toolbar_overflow_event(self, watched, event) -> bool:
        """El botón » de la barra, cuando no caben todos: una lista con los que faltan, como en el visor de imágenes,
        en lugar de la fila de más que pone Qt."""
        kind = event.type()
        toolbar = getattr(self, "toolbar", None)
        if toolbar is not None and watched is toolbar:
            if kind == QEvent.Type.ChildAdded and hasattr(event, "child"):
                child = event.child()
                if getattr(child, "objectName", lambda: "")() == "qt_toolbar_ext_button":
                    child.installEventFilter(self)
        elif getattr(watched, "objectName", lambda: "")() == "qt_toolbar_ext_button":
            if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                self._show_toolbar_overflow_menu(watched)
                return True
            if kind == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._show_toolbar_overflow_menu(watched)
                return True
        return False

    def _build_status_bar(self) -> None:
        self.status_labels: dict[str, QLabel] = {}
        bar = self.statusBar()
        bar.setSizeGripEnabled(True)
        bar.setStyleSheet("QStatusBar::item { border: none; }")  # los separadores ya son propios
        for position, key in enumerate(("name", "position", "format", "size", "time", "segment", "area", "ai")):
            if position:
                line = QFrame()
                line.setFrameShape(QFrame.Shape.VLine)
                line.setStyleSheet(f"color: {theme.current().border};")
                bar.addWidget(line)
            label = QLabel()
            label.setContentsMargins(4, 0, 4, 0)
            label.setTextFormat(Qt.TextFormat.RichText if key == "ai" else Qt.TextFormat.PlainText)
            bar.addWidget(label)
            self.status_labels[key] = label
        self.status_labels["ai"].setCursor(Qt.CursorShape.PointingHandCursor)
        self.status_labels["ai"].mousePressEvent = lambda _e: self.toggle_prompt_panel() if self.actions_by_key["ai_prompt"].isEnabled() else None
        resolution = self.status_labels["format"]
        resolution.setCursor(Qt.CursorShape.PointingHandCursor)
        resolution.setToolTip(tr("Ver el vídeo a su tamaño real: la ventana se ajusta a su resolución, o se maximiza si no cabe (Ctrl+1)"))
        resolution.mousePressEvent = lambda _e: self.show_actual_size()

    def _on_prompt_dock_visibility_changed(self, visible: bool) -> None:
        if "ai_prompt" in self.actions_by_key:
            self.actions_by_key["ai_prompt"].setChecked(visible)

    def toggle_prompt_panel(self) -> None:
        visible = not self.prompt_dock.isVisible()
        self.prompt_dock.setVisible(visible)
        if visible:
            self.resizeDocks([self.prompt_dock], [420], Qt.Orientation.Horizontal)
        cfg = getattr(self.host, "config", self.config)
        cfg["viewer_ai_prompt_open"] = visible
        if self.host is not None and hasattr(self.host, "config"):
            self.host.config["viewer_ai_prompt_open"] = visible
            if hasattr(self.host.config, "save"):
                try:
                    self.host.config.save()
                except OSError:
                    pass
        elif hasattr(cfg, "save"):
            try:
                cfg.save()
            except OSError:
                pass

    def apply_icons(self) -> None:
        for key, icon in self._icons.items():
            self.actions_by_key[key].setIcon(themed(icon))
        self.media.apply_icons()
        self.segments_dock.remove_button.setIcon(themed("delete"))
        self.playlist_dock.apply_icons()
        self._menu_icons()

    def _menu_icons(self) -> None:
        color = theme.current().text
        for choice, value in self._aspect_actions:
            choice.setIcon(aspect_icon(value, color))
        self._save_whole.setIcon(themed("saveframe"))
        self._save_part.setIcon(themed("savecrop"))
        self.segments_dock.export_button.setIcon(themed("exportclip"))

    # ---------------------------------------------------------------- archivo
    @property
    def current_path(self) -> str:
        """Lo que se está viendo. Puede no estar en la lista de reproducción: si se quitó de ella o se vació, sigue sonando."""
        return self.paths[self.index] if 0 <= self.index < len(self.paths) else getattr(self, "_now_playing", "")

    def load_current(self) -> None:
        path = self.current_path
        self.setWindowTitle(f"{path} — {APP_NAME}")
        self.stack.setCurrentWidget(self.media)
        labels = self.status_labels
        labels["name"].setText(os.path.basename(path))
        labels["position"].setText(f"{self.index + 1}/{len(self.paths)}")
        for key in ("format", "time", "ai"):
            if key in labels:
                labels[key].setText("")
        try:
            labels["size"].setText(format_size(os.path.getsize(path)))
        except OSError:
            labels["size"].setText("")

        ext = os.path.splitext(path)[1].lstrip(".").lower()
        gen = ai_metadata.read_generation(path, ext)
        has_prompt = gen is not None and bool(gen.prompt)
        has_workflow = gen is not None and bool(gen.workflow)
        has_tool = gen is not None and bool(gen.tool)
        has_ai = gen is not None and (has_prompt or has_workflow or has_tool)
        self.actions_by_key["ai_prompt"].setVisible(has_ai)
        self.actions_by_key["ai_prompt"].setEnabled(has_ai)
        if "ai" in labels:
            if has_ai:
                badges = []
                if has_prompt:
                    badges.append('<span style="background-color: #8e44ad; color: #ffffff; font-weight: bold; border-radius: 3px; padding: 1px 4px; font-size: 11px;">P</span>')
                if has_workflow:
                    badges.append('<span style="background-color: #16a085; color: #ffffff; font-weight: bold; border-radius: 3px; padding: 1px 4px; font-size: 11px;">W</span>')
                if not badges and has_tool:
                    badges.append(f'<span style="background-color: #2980b9; color: #ffffff; font-weight: bold; border-radius: 3px; padding: 1px 4px; font-size: 11px;">{tr("IA")}</span>')
                labels["ai"].setText("&nbsp;".join(badges))
                tip = gen.prompt if gen.prompt else (gen.tool or tr("IA"))
                tip += f"\n{tr('Haz clic para ver/copiar la información de IA')}"
                labels["ai"].setToolTip(tip)
            else:
                labels["ai"].setText("")
        self.prompt_dock.set_generation(gen, path)
        cfg = getattr(self.host, "config", self.config)
        if has_ai and bool(cfg.get("viewer_ai_prompt_open", False)):
            if not self.prompt_dock.isVisible():
                self.prompt_dock.show()
                self.resizeDocks([self.prompt_dock], [420], Qt.Orientation.Horizontal)
        elif self.prompt_dock.isVisible():
            self.prompt_dock.hide()

        self.actions_by_key["save_frame"].setEnabled(False)
        if self.area.isVisible():
            self.set_area_active(False)  # el área era del vídeo anterior
        self._apply_playlist_mode()  # antes de cargar: si es «repetir el archivo», ya se repite
        changing = self.playlist_active() and getattr(self, "_now_playing", "") not in ("", path)
        self._now_playing = path
        # De un vídeo a otro de la lista, sin pasar por negro; con la transición suave, uno se desvanece sobre el otro.
        self.media.load(path, True, keep_frame=changing, fade=changing and self.playlist_dock.crossfade.isChecked())
        if self.playlist_active():
            self.playlist_dock.show_list(self.paths, self.index)
        for key in ("frame_back", "frame_forward"):
            self.actions_by_key[key].setEnabled(self.media.can_step_frames)
        if self.host is not None:
            self.host.viewer_image_changed(self.origin, path)

    def step(self, delta: int) -> None:
        if len(self.paths) > 1:
            self.index = (self.index + delta) % len(self.paths)
            self.load_current()

    def go_to_index(self, index: int) -> None:
        if 0 <= index < len(self.paths):
            self.index = index
            self.load_current()

    # ---------------------------------------------------------------- lista de reproducción
    def playlist_active(self) -> bool:
        return self._folder_paths is not None

    def toggle_playlist(self) -> None:
        if self.playlist_active():
            self.playlist_dock.hide()  # al ocultarse se desactiva
        else:
            self._start_playlist()
        self.actions_by_key["playlist"].setChecked(self.playlist_active())

    def _start_playlist(self) -> None:
        """Empieza con lo que se está viendo; lo demás se suelta en ella."""
        current = self.current_path
        self._folder_paths = list(self.paths)
        self._shuffle_played: set[str] = set()
        self.paths, self.index = ([current] if current else []), 0
        self.playlist_dock.show_list(self.paths, self.index)
        self.playlist_dock.show()
        self._apply_playlist_mode()
        self._show_position()

    def _stop_playlist(self) -> None:
        """Vuelve a la lista de la carpeta, sin cortar lo que se está viendo."""
        current, folder = self.current_path, self._folder_paths or []
        self._folder_paths = None
        self.paths = folder if current in folder or not current else [current] + folder
        self.index = self.paths.index(current) if current in self.paths else 0
        self._apply_playlist_mode()
        self.actions_by_key["playlist"].setChecked(False)
        self._show_position()

    def _playlist_dock_visibility(self, visible: bool) -> None:
        if not visible and self.playlist_active() and not self.isMinimized() and not getattr(self, "_closing", False):
            self._stop_playlist()

    def _playlist_changed(self, paths: list[str]) -> None:
        """Lo que suena sigue sonando, también si se quita de la lista o se vacía: al terminar, sigue la lista."""
        if not self.playlist_active():
            return
        current = self.current_path
        self.paths = paths
        self.index = paths.index(current) if current in paths else -1
        self.playlist_dock.show_list(self.paths, self.index)
        self._show_position()

    def _show_position(self) -> None:
        self.status_labels["position"].setText(f"{self.index + 1 if self.index >= 0 else '–'}/{len(self.paths)}")

    def _apply_playlist_mode(self) -> None:
        self.media.loops_override = (self.playlist_dock.current_mode == "repeat_one") if self.playlist_active() else None
        self.media._apply_repeat()

    def _media_finished(self) -> None:
        if not self.playlist_active():
            return
        dock = self.playlist_dock
        if self.current_path:
            self._shuffle_played.add(self.current_path)
        played = {index for index, path in enumerate(self.paths) if path in self._shuffle_played}
        following = next_index(dock.current_mode, self.index, len(self.paths), dock.shuffled, played)
        if following is None or following == self.index:
            return
        if self.paths[following] in self._shuffle_played:  # en aleatorio ya sonaron todos: vuelta a empezar
            self._shuffle_played.clear()
        self.go_to_index(following)

    # ---------------------------------------------------------------- tamaño real
    def video_size(self) -> QSize | None:
        """El tamaño del vídeo tal como se ve: girado 90° o 270°, ancho y alto se cambian."""
        frame = self.media.current_frame()
        if not frame.isValid():
            return None
        width, height = frame.width(), frame.height()
        rotated = frame.rotation() in (QtVideo.Rotation.Clockwise90, QtVideo.Rotation.Clockwise270)
        if rotated != (self.media.rotation in (90, 270)):
            width, height = height, width
        return QSize(width, height)

    def show_actual_size(self) -> None:
        """La ventana, a la medida para ver el vídeo a su resolución. Si no cabe en la pantalla, maximizada."""
        size = self.video_size()
        if size is None:
            return
        if self.isFullScreen():
            self.toggle_fullscreen()
        if self.isMaximized():
            self.showNormal()
        shown = self.media.video.size()
        target = self.size() + (size - shown)  # lo demás (barras, controles, paneles) se queda como está
        frame = self.frameGeometry().size() - self.geometry().size()  # el marco y la barra de título de la ventana
        area = (self.screen() or self.windowHandle().screen()).availableGeometry()
        if target.width() + frame.width() > area.width() or target.height() + frame.height() > area.height():
            self.showMaximized()
            return
        self.resize(target)
        place = self.frameGeometry()
        place.moveLeft(min(max(area.left(), place.left()), area.right() - place.width()))  # que no se salga de la pantalla
        place.moveTop(min(max(area.top(), place.top()), area.bottom() - place.height()))
        self.move(place.topLeft())

    # ---------------------------------------------------------------- controles en pantalla completa
    def _pin_controls(self, pinned: bool) -> None:
        self.config[PIN_KEY] = pinned
        self.actions_by_key["pin_controls"].setChecked(pinned)
        self._check_controls()

    def _check_controls(self) -> None:
        """Mientras está en pantalla completa: los controles se ven cerca del borde de abajo, o siempre si están fijados."""
        controls = self.media.controls
        if not self.isFullScreen():
            self._controls_timer.stop()
            controls.show()
            return
        position = self.media.mapFromGlobal(QCursor.pos())
        near = 0 <= position.x() <= self.media.width() and self.media.height() - CONTROLS_EDGE_PX <= position.y() <= self.media.height()
        busy = self.media.seek.isSliderDown() or QApplication.activePopupWidget() is not None
        now = time.monotonic()
        if self.media.pin_button.isChecked() or near or busy:
            self._controls_seen = now
            controls.show()
            controls.raise_()
        elif controls.isVisible() and now - self._controls_seen > CONTROLS_HIDE_S:
            controls.hide()

    def _failed(self, message: str) -> None:
        self.media.clear()
        self.actions_by_key["save_frame"].setEnabled(False)
        if "ai" in self.status_labels:
            self.status_labels["ai"].setText("")
        self.actions_by_key["ai_prompt"].setEnabled(False)
        self.prompt_dock.set_generation(None)
        self.message.setText(tr("No se pudo reproducir {basename}\n{message}", basename=os.path.basename(self.current_path), message=message))
        self.stack.setCurrentWidget(self.failure_page)

    # ---------------------------------------------------------------- estado
    def _frame_changed(self, frame: QVideoFrame) -> None:
        self.actions_by_key["save_frame"].setEnabled(frame.isValid())
        self._show_format()

    # ---------------------------------------------------------------- área
    def current_area(self) -> QRect | None:
        """El área elegida, en píxeles del vídeo tal como se ve, o None."""
        return QRect(self.area.selection) if self.area.isVisible() and not self.area.selection.isEmpty() else None

    def set_area_active(self, active: bool) -> None:
        size = self.video_size() if active else None
        if active and size is None:
            active = False  # sin fotograma no hay sobre qué elegir
        if active:
            if self.area.image_size != size:
                self.area.image_size = size
                self.area.selection = QRect()
                self._set_area_keys([])  # eran de otro tamaño u orientación
            self.area.setGeometry(self.media.video.viewport().rect())
            self.area.show()
            self.area.raise_()
            if self.area.selection.isEmpty() and self.area.aspect is not None:
                self.area.set_selection(self.area.fitted(self.area.aspect))
        else:
            self._set_area_keys([])
            self.area.hide()
            self.area.set_selection(QRect())
        self.actions_by_key["area"].setChecked(active)
        self._area_changed()

    def set_area_aspect(self, aspect: float | None) -> None:
        """Con una proporción, la selección se ajusta a ella (o se crea, centrada y lo más grande posible)."""
        self.area.aspect = aspect
        if not self.area.isVisible():
            self.set_area_active(True)
        if aspect is not None and self.area.isVisible():
            self.area.set_selection(self.area.fitted(aspect))

    # ---------------------------------------------------------------- área que se mueve
    def _now_ms(self) -> int:
        return max(0, self.media.player.position())

    def _key_tolerance(self) -> int:
        """Medio fotograma: dos posiciones más cerca que eso son la misma."""
        return max(1, round(self.media.frame_interval_us() / 2000))

    def set_area_motion(self, on: bool) -> None:
        """Al activarlo, donde está ahora el área es su primera posición. Después, moverla en otro momento añade otra."""
        if on and not self.area.isVisible():
            self.set_area_active(True)
        area = self.current_area()
        if on and area is not None:
            self._area_size = (area.width(), area.height())
            self._set_area_keys([(self._now_ms(), area.x(), area.y())])
        else:
            self._set_area_keys([])

    def remove_area_key(self) -> None:
        self._set_area_keys(area_path.remove_key(self.area_keys, self._now_ms(), self._key_tolerance()))
        self._follow_area()

    def _set_area_keys(self, keys: list) -> None:
        self.area_keys = list(keys)
        self.actions_by_key["area_motion"].setChecked(bool(keys))
        self.actions_by_key["area_key_remove"].setEnabled(bool(keys))
        self.media.seek.area_keys = [key[0] for key in keys]
        self.media.seek.update()
        self._show_area_status()

    def _follow_area(self) -> None:
        """Con el área en movimiento, se coloca donde toca en el momento que se ve. No mientras se arrastra."""
        if not self.area_keys or not self.area.isVisible() or self.area._grabbed or self._area_size is None:
            return
        x, y = area_path.position_at(self.area_keys, self._now_ms())
        place = QRect(x, y, *self._area_size)
        if place != self.area.selection:
            self._placing_area = True
            try:
                self.area.set_selection(place)
            finally:
                self._placing_area = False

    def _record_area_move(self, area: QRect) -> None:
        """El usuario ha movido o cambiado el área: si cambia de tamaño, cambia en todas las posiciones; si se mueve, queda
        fijada ahí en este momento."""
        size = (area.width(), area.height())
        keys = self.area_keys
        if self._area_size is not None and size != self._area_size:
            frame = self.area.image_size
            keys = area_path.resized(keys, self._area_size, size, (frame.width(), frame.height()))
        self._area_size = size
        now = self._now_ms()
        if area_path.position_at(keys, now) != (area.x(), area.y()):
            keys = area_path.set_key(keys, now, area.x(), area.y(), self._key_tolerance())
        if keys != self.area_keys:
            self._set_area_keys(keys)

    def _show_area_status(self) -> None:
        area = self.current_area()
        text = tr("Área: {width} x {height}", width=area.width(), height=area.height()) if area is not None else ""
        if area is not None and self.area_keys:
            text += tr(" · {count} posiciones", count=len(self.area_keys)) if len(self.area_keys) != 1 else tr(" · 1 posición")
        self.status_labels["area"].setText(text)

    def _area_changed(self) -> None:
        area = self.current_area()
        if area is not None and self.area_keys and not self._placing_area:
            self._record_area_move(area)
        for key in ("save_area", "area_clear"):
            self.actions_by_key[key].setEnabled(area is not None or (key == "area_clear" and self.area.isVisible()))
        self.actions_by_key["area_motion"].setEnabled(area is not None)
        self._show_area_status()
        self._attach_button_menus()
        self.actions_by_key["export_segment"].setEnabled(bool(marks.chosen(self.media.segments)) or area is not None)

    def _on_orientation_changed(self) -> None:
        if "flip_h" in self.actions_by_key:
            self.actions_by_key["flip_h"].setChecked(self.media.is_flipped_horizontal)
        if "flip_v" in self.actions_by_key:
            self.actions_by_key["flip_v"].setChecked(self.media.is_flipped_vertical)
        self._show_format()
        if self.area.isVisible() and self.area.image_size != self.video_size():
            self.set_area_active(True)  # girado: el área de antes ya no señala lo mismo

    def _show_format(self) -> None:
        frame = self.media.current_frame()
        if not frame.isValid():
            return
        rate = 1000000 / self.media.frame_interval_us()
        speed = tr(" · {rate:.4g} fps", rate=rate)
        width, height = frame.width(), frame.height()
        # El giro, del fotograma: el de los metadatos (`QMediaMetaData.Key.Orientation`) es un tipo que PySide6 no sabe convertir y lanza una excepción.
        rot = frame.rotation() in (QtVideo.Rotation.Clockwise90, QtVideo.Rotation.Clockwise270)
        if rot != (self.media.rotation in (90, 270)):
            width, height = height, width
        self.status_labels["format"].setText(f"{width} x {height}{speed}")

    def _position_changed(self, position: int) -> None:
        self.status_labels["time"].setText(format_position(position))  # hasta los segundos: los milisegundos cambiaban sin parar
        if self.segments_dock.isVisible():
            self.segments_dock.show_current(position)

    def seek_by(self, milliseconds: int) -> None:
        player = self.media.player
        if self.media.has_source:
            # Sin llegar al final exacto: pedirlo detendría el vídeo y lo llevaría al principio.
            player.setPosition(max(0, min(player.position() + milliseconds, player.duration() - 1)))

    # ---------------------------------------------------------------- segmentos
    def toggle_segments_dock(self) -> None:
        self.segments_dock.setVisible(not self.segments_dock.isVisible())
        self.actions_by_key["segment_list"].setChecked(self.segments_dock.isVisible())

    def _segment_changed(self) -> None:
        segments, by_key = self.media.segments, self.actions_by_key
        chosen = marks.chosen(segments)
        for key in SEGMENT_ACTIONS:
            by_key[key].setEnabled(bool(segments))
        by_key["segment_remove"].setEnabled(bool(segments) or self.media.pending_start is not None)
        by_key["segment_loop"].setEnabled(bool(chosen))
        by_key["export_segment"].setEnabled(bool(chosen) or self.current_area() is not None)
        by_key["segment_loop"].setChecked(self.media.loop_segment)
        if len(segments) > 1 and not self._segments_dock_offered:
            self._segments_dock_offered = True
            self.segments_dock.show()
        by_key["segment_list"].setChecked(self.segments_dock.isVisible())
        label = self.status_labels["segment"]
        loop = "⟲ " if self.media.loop_segment else ""
        if not segments:
            pending = self.media.pending_start
            label.setText("" if pending is None else f"A {_tenths(pending)} – B …")
            label.setToolTip("" if pending is None else tr("Inicio marcado: marca el fin con O"))
            return
        if len(segments) == 1:
            segment = segments[0]
            label.setText(loop + f"A {_tenths(segment.start)} – B {_tenths(segment.end)} ({marks.format_length(segment.duration)})")
        else:
            length = marks.format_length(sum(end - start for start, end in chosen))
            label.setText(loop + tr("{chosen} de {count} segmentos · {length}", chosen=len(chosen), count=len(segments), length=length))
        label.setToolTip(tr("Los segmentos elegidos se repiten en bucle, uno tras otro") if self.media.loop_segment
                         else tr("Segmentos marcados, sin repetir"))

    def export_segment(self) -> None:
        """Guarda los segmentos elegidos como un vídeo nuevo o un GIF: unidos, o cada uno en su archivo. Lo hace FFmpeg, en segundo plano."""
        ranges = marks.chosen(self.media.segments)
        if not ranges and self.current_area() is not None and self.media.player.duration() > 0:
            ranges = [(0, self.media.player.duration())]  # sin segmentos, el vídeo entero, solo con el área
        if not ranges or not self.current_path:
            return
        ffmpeg = find_ffmpeg(getattr(self.host, "config", self.config))
        if ffmpeg is None:
            QMessageBox.information(self, APP_NAME, tr("Para exportar el segmento hace falta FFmpeg.\nPuedes indicar su carpeta en Preferencias › General › Programas."))
            return
        self.media.player.pause()
        media = self.media
        oriented = bool(media.rotation or media.is_flipped_horizontal or media.is_flipped_vertical)
        dialog = ClipExportDialog(self.current_path, ranges, oriented, self, area=self.current_area(),
                                  area_path=self.area_keys if len(self.area_keys) > 1 else None)
        if dialog.exec() != ClipExportDialog.DialogCode.Accepted:
            return
        options = dialog.options(media.rotation, media.is_flipped_horizontal, media.is_flipped_vertical)
        run_export(self, ffmpeg, self.current_path, dialog.target.text().strip(), ranges, options, self._segments_saved,
                   dialog.one_per_segment, dialog.extension)

    def _segments_saved(self, paths: list[str]) -> None:
        if len(paths) == 1:
            message = tr("Segmento guardado: {basename}", basename=os.path.basename(paths[0]))
        else:
            message = tr("{count} archivos guardados en {folder}", count=len(paths), folder=os.path.dirname(paths[0]) if paths else "")
        self.statusBar().showMessage(message, 8000)

    # ---------------------------------------------------------------- guardar
    def save_frame_or_area(self) -> None:
        """Con un área elegida, se puede guardar el fotograma entero o solo el área."""
        if self.current_area() is None:
            self.save_frame()
            return
        button = self.toolbar.widgetForAction(self.actions_by_key["save_frame"])
        if isinstance(button, QToolButton) and button.isVisible() and button.underMouse() and button.menu() is not None:
            button.showMenu()  # desde el botón, debajo de él, como su flecha
        else:
            self.save_menu.exec(QCursor.pos())

    def _menu_heading(self, text: str) -> QWidgetAction:
        """Un título de grupo en un menú: no se puede elegir."""
        label = QLabel(text)
        label.setStyleSheet(f"color: {theme.current().dim}; font-weight: bold; padding: 6px 10px 2px 10px;")
        heading = QWidgetAction(self)
        heading.setDefaultWidget(label)
        heading.setEnabled(False)
        return heading

    def _attach_button_menus(self) -> None:
        """Las flechas de los botones de la barra: las proporciones en el del área y, con un área elegida, las dos formas de
        guardar en el del fotograma. Solo en los botones: en los menús siguen siendo órdenes que se pueden elegir."""
        for key, menu in (("area", self.area_menu), ("save_frame", self.save_menu if self.current_area() is not None else None)):
            button = self.toolbar.widgetForAction(self.actions_by_key[key])
            if not isinstance(button, QToolButton) or button.menu() is menu:
                continue
            button.setMenu(menu)
            button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup if menu is not None else QToolButton.ToolButtonPopupMode.DelayedPopup)

    def save_frame(self, area_only: bool = False) -> None:
        """Guarda el fotograma que se ve, a la resolución del vídeo, como una imagen PNG. Con `area_only`, solo el área elegida."""
        area = self.current_area() if area_only else None
        if area_only and area is None:
            return
        player = self.media.player
        if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            player.pause()
        frame = self.media.current_frame()
        if not frame.isValid():
            return
        image = frame.toImage()
        if image.isNull():
            QMessageBox.warning(self, APP_NAME, tr("No se pudo leer el fotograma"))
            return
        t = QTransform()
        if self.media.is_flipped_horizontal:
            t.scale(-1, 1)
        if self.media.is_flipped_vertical:
            t.scale(1, -1)
        if self.media.rotation:
            t.rotate(self.media.rotation)
        if not t.isIdentity():
            image = image.transformed(t, Qt.TransformationMode.SmoothTransformation)
        if area is not None:
            image = image.copy(area)  # el área se eligió sobre el vídeo tal como se ve: girado, si lo está
        target, _filter = QFileDialog.getSaveFileName(self, tr("Guardar fotograma como PNG"),
                                                      image_ops.frame_name(self.current_path, player.position()), tr("Imagen PNG (*.png)"))
        if not target:
            return
        if not target.lower().endswith(".png"):
            target += ".png"
        run_bg(lambda _sink: image_ops.save_frame(image, target),
               lambda _result: self.statusBar().showMessage(tr("Fotograma guardado: {basename}", basename=os.path.basename(target)), 5000),
               lambda exc: QMessageBox.warning(self, APP_NAME, tr("No se pudo guardar el fotograma: {exc}", exc=exc)))

    def open_with_system(self) -> None:
        if self.current_path:
            self.media.player.pause()
            open_externally(self.current_path)

    def reveal_current(self) -> None:
        if self.host is not None and self.current_path:
            self.host.viewer_reveal(self.current_path)

    # ---------------------------------------------------------------- ventana
    def toggle_fullscreen(self) -> None:
        entering = not self.isFullScreen()
        for bar in (self.menuBar(), self.toolbar, self.statusBar()):  # los controles del vídeo se quedan
            bar.setVisible(not entering)
        if entering:
            self._was_maximized = enter_fullscreen(self)
        else:
            leave_fullscreen(self, self._was_maximized)  # maximizada, vuelve maximizada sin pasar por su tamaño normal
        self.actions_by_key["fullscreen"].setChecked(entering)
        self.media.pin_allowed = entering  # la chincheta solo se ve en pantalla completa
        self.media.set_floating_controls(entering)
        if entering:  # se ven un momento al entrar, para saber que están, y luego se ocultan
            self._controls_seen = time.monotonic() + 0.6
            self._controls_timer.start()
        else:
            self._controls_timer.stop()
            self.media.controls.show()

    def eventFilter(self, watched, event) -> bool:
        if self._toolbar_overflow_event(watched, event):
            return True
        video = getattr(self.media, "video", None)
        is_video = watched is video or (video is not None and watched is getattr(video, "viewport", lambda: None)())
        if is_video and event.type() == QEvent.Type.Resize and watched is video.viewport():
            self.area.setGeometry(video.viewport().rect())
        if is_video:
            if event.type() == QEvent.Type.ContextMenu:
                pos = event.globalPos() if hasattr(event, "globalPos") else self.cursor().pos()
                self._show_video_context_menu(pos)
                return True
            if event.type() in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick):
                if event.button() == Qt.MouseButton.LeftButton:
                    self._video_clicked(event.type() == QEvent.Type.MouseButtonDblClick)
                    return True
        return super().eventFilter(watched, event)

    def _video_clicked(self, double: bool) -> None:
        """Un clic reproduce o pausa al momento. El doble clic empieza por un clic ya atendido: se deshace y
        cambia a pantalla completa; al soltar el segundo no hay nada más que hacer."""
        if double:
            self._double_click = True
            self.media.toggle_play()
            self.toggle_fullscreen()
        elif self._double_click:
            self._double_click = False
        else:
            self.media.toggle_play()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_F:
            self.toggle_fullscreen()
        elif key == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self.toggle_fullscreen()
            else:
                self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self._closing = True
        if hasattr(self, "media"):
            self.media.clear()  # deja de sonar y suelta el archivo
        if self.config.get("viewer_window_mode", "remember") == "remember":
            if not self.isFullScreen() and not self.isMinimized():
                geom_str = bytes(self.saveGeometry().toHex()).decode()
                self.config["viewer_geometry"] = geom_str
                if self.host is not None and hasattr(self.host, "config"):
                    self.host.config["viewer_geometry"] = geom_str
        if self.host is not None and hasattr(self.host, "config") and hasattr(self.host.config, "save"):
            try:
                self.host.config.save()
            except OSError:
                pass
        elif hasattr(self.config, "save"):
            try:
                self.config.save()
            except OSError:
                pass
        super().closeEvent(event)
