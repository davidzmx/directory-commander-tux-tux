"""La lista de reproducción del visor de vídeo: los archivos que se sueltan en ella, en el orden que se quiera, y qué pasa al terminar cada uno."""
from __future__ import annotations

import os
import random

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDockWidget, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QPushButton, QToolButton, QVBoxLayout, QWidget)

from ..core.i18n import N_, tr
from ..core.media_info import is_media_extension
from .icons import themed

MODE_KEY = "video_playlist_mode"
SHUFFLE_KEY = "video_playlist_shuffle"
CROSSFADE_KEY = "video_playlist_crossfade"
DEFAULT_MODE = "repeat_all"
MODES = {
    "repeat_all": N_("Repetir toda la lista"),
    "sequence": N_("Una tras otra y parar"),
    "repeat_one": N_("Repetir el archivo"),
}
PATH_ROLE = Qt.ItemDataRole.UserRole


def playable(path: str) -> bool:
    return os.path.isfile(path) and is_media_extension(os.path.splitext(path)[1].lstrip(".").lower())


def next_index(mode: str, current: int, count: int, shuffle: bool = False, played=(), rng=random) -> int | None:
    """Qué toca al terminar el archivo `current` (-1 si lo que suena no está en la lista). None: se para.
    En aleatorio no se repite ninguno hasta haber pasado por todos (`played`); entonces, si se repite la lista, vuelta a empezar.
    Repetir el archivo no pasa por aquí: el reproductor lo repite solo."""
    if count <= 0:
        return None
    if mode == "repeat_one":
        return current if current >= 0 else 0
    if shuffle:
        left = [index for index in range(count) if index != current and index not in played]
        if not left and mode == "repeat_all":
            left = [index for index in range(count) if index != current] or [current]
        return rng.choice(left) if left else None
    if mode == "repeat_all":
        return (current + 1) % count
    return current + 1 if current + 1 < count else None  # una tras otra: tras el último, se para


class PlaylistWidget(QListWidget):
    """Se puede reordenar arrastrando dentro y se le pueden soltar archivos de fuera: de los paneles o del sistema."""

    filesDropped = Signal(list, int)  # rutas y fila donde se soltaron (-1, al final)
    reordered = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setAcceptDrops(True)

    def _outside(self, event) -> bool:
        return event.source() is not self and event.mimeData().hasUrls()

    def dragEnterEvent(self, event) -> None:
        if self._outside(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if self._outside(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if self._outside(event):
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            target = self.itemAt(event.position().toPoint())
            self.filesDropped.emit(paths, self.row(target) if target is not None else -1)
            event.acceptProposedAction()
            return
        super().dropEvent(event)
        self.reordered.emit()


class PlaylistDock(QDockWidget):
    """Muestra la lista del visor. El visor guarda la lista; aquí solo se enseña y se cambia."""

    playRequested = Signal(int)
    changed = Signal(list)  # la lista nueva, tras añadir, quitar o reordenar

    def __init__(self, config, parent=None) -> None:
        super().__init__(tr("Lista de reproducción"), parent)
        self.setObjectName("playlistDock")
        self.config = config
        self.paths: list[str] = []
        self.current = -1
        self.list = PlaylistWidget()
        self.list.itemActivated.connect(lambda item: self.playRequested.emit(self.list.row(item)))
        self.list.filesDropped.connect(self.add_paths)
        self.list.reordered.connect(self._reordered)
        self.list.installEventFilter(self)
        self.mode = QComboBox()
        for key, label in MODES.items():
            self.mode.addItem(tr(label), key)
        saved = config.get(MODE_KEY, DEFAULT_MODE)
        self.mode.setCurrentIndex(max(0, self.mode.findData(saved if saved in MODES else DEFAULT_MODE)))
        self.mode.currentIndexChanged.connect(lambda _i: config.__setitem__(MODE_KEY, self.mode.currentData()))
        self.shuffle = QToolButton(checkable=True, autoRaise=True)
        self.shuffle.setToolTip(tr("Orden aleatorio"))
        self.shuffle.setChecked(config.get(SHUFFLE_KEY) is True)
        self.shuffle.toggled.connect(lambda on: config.__setitem__(SHUFFLE_KEY, on))
        self.crossfade = QCheckBox(tr("Transición suave entre archivos"))
        self.crossfade.setToolTip(tr("El último fotograma se desvanece sobre el siguiente en lugar de cambiar de golpe"))
        self.crossfade.setChecked(config.get(CROSSFADE_KEY) is True)
        self.crossfade.toggled.connect(lambda on: config.__setitem__(CROSSFADE_KEY, on))
        self.add_button = QPushButton(themed("addtozip"), tr("Añadir…"))
        self.add_button.clicked.connect(self._choose_files)
        self.remove_button = QPushButton(themed("delete"), tr("Quitar"))
        self.remove_button.setToolTip(tr("Quitar los elegidos de la lista (Supr). Los archivos no se tocan"))
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button = QPushButton(tr("Vaciar"))
        self.clear_button.clicked.connect(lambda: self._set_paths([]))
        hint = QLabel(tr("Suelta aquí vídeos o audio para añadirlos; arrástralos dentro para cambiar el orden"))
        hint.setWordWrap(True)
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel(tr("Al terminar:")))
        mode_row.addWidget(self.mode, 1)
        mode_row.addWidget(self.shuffle)
        buttons = QHBoxLayout()
        for button in (self.add_button, self.remove_button, self.clear_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(6, 4, 6, 6)
        column.addLayout(mode_row)
        column.addWidget(self.crossfade)
        column.addWidget(self.list, 1)
        column.addWidget(hint)
        column.addLayout(buttons)
        self.setWidget(content)
        self.apply_icons()

    @property
    def current_mode(self) -> str:
        return self.mode.currentData()

    @property
    def shuffled(self) -> bool:
        return self.shuffle.isChecked()

    def apply_icons(self) -> None:
        self.shuffle.setIcon(themed("shuffle"))
        self.add_button.setIcon(themed("addtozip"))
        self.remove_button.setIcon(themed("delete"))

    def show_list(self, paths: list[str], current: int) -> None:
        """Lo que hay en la lista y cuál suena, en negrita. Cada uno con su botón para quitarlo."""
        self.paths, self.current = list(paths), current
        self.list.clear()
        for row, path in enumerate(paths):
            item = QListWidgetItem()
            item.setData(PATH_ROLE, path)
            item.setToolTip(path)
            self.list.addItem(item)
            line = QWidget()
            row_layout = QHBoxLayout(line)
            row_layout.setContentsMargins(4, 0, 0, 0)
            name = QLabel(os.path.basename(path))
            if row == current:
                font = name.font()
                font.setBold(True)
                name.setFont(font)
            remove = QToolButton(autoRaise=True)
            remove.setIcon(themed("close"))
            remove.setToolTip(tr("Quitar de la lista"))
            remove.clicked.connect(lambda _checked=False, gone=path: self._set_paths([p for p in self.paths if p != gone]))
            row_layout.addWidget(name, 1)
            row_layout.addWidget(remove)
            item.setSizeHint(line.sizeHint())
            self.list.setItemWidget(item, line)
        for button in (self.remove_button, self.clear_button):
            button.setEnabled(bool(paths))

    def add_paths(self, paths: list[str], row: int = -1) -> None:
        """Añade los que se pueden reproducir, sin repetir los que ya están. Lo demás se ignora."""
        new = [os.path.normpath(path) for path in paths if playable(path)]
        new = [path for path in dict.fromkeys(new) if path not in self.paths]
        if not new:
            return
        position = len(self.paths) if row < 0 else row
        self._set_paths(self.paths[:position] + new + self.paths[position:])

    def remove_selected(self) -> None:
        gone = {self.list.row(item) for item in self.list.selectedItems()}
        if gone:
            self._set_paths([path for row, path in enumerate(self.paths) if row not in gone])

    def _reordered(self) -> None:
        self._set_paths([self.list.item(row).data(PATH_ROLE) for row in range(self.list.count())])

    def _set_paths(self, paths: list[str]) -> None:
        self.changed.emit(list(paths))

    def _choose_files(self) -> None:
        start = os.path.dirname(self.paths[self.current]) if 0 <= self.current < len(self.paths) else ""
        chosen, _filter = QFileDialog.getOpenFileNames(self, tr("Añadir a la lista de reproducción"), start)
        self.add_paths(chosen)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.list and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Delete:
            self.remove_selected()
            return True
        return super().eventFilter(watched, event)
