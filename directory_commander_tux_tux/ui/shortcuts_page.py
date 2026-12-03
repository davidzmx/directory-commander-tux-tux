"""La página de las preferencias con los atajos de teclado: cambiar, quitar o añadir los de cada orden, y dar atajo a cualquier otra orden."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QInputDialog, QKeySequenceEdit, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import APP_NAME
from ..core import shortcuts
from ..core.i18n import tr

COMMAND_ROLE = Qt.ItemDataRole.UserRole


def _portable(key: str) -> str:
    """La tecla como la guarda Qt, para comparar «ctrl+x» con «Ctrl+X»."""
    return QKeySequence(key).toString(QKeySequence.SequenceFormat.PortableText)


def shown(keys: list[str]) -> str:
    """Las teclas como se leen en este sistema: en macOS con sus símbolos, en los demás con los nombres traducidos."""
    return ", ".join(QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText) for key in keys)


class ShortcutsPage(QWidget):
    def __init__(self, config, parent=None) -> None:
        super().__init__(parent)
        from .main_window import shortcut_catalog  # aquí: la ventana importa las preferencias
        self.catalog = shortcut_catalog()
        self.defaults = {command: keys for _menu, _label, command, keys in self.catalog}
        self.labels = {command: (tr(menu).replace("&", ""), tr(label)) for menu, label, command, _keys in self.catalog}
        self.keys = shortcuts.effective(self.defaults, shortcuts.normalize(config.get(shortcuts.KEY)))

        intro = QLabel(tr("Elige una orden y pulsa la combinación de teclas. Un atajo de una orden que no está en los menús, "
                          "como la de un botón, se añade con «Otra orden…»."))
        intro.setWordWrap(True)
        self.search = QLineEdit(placeholderText=tr("Buscar por nombre, orden o tecla"), clearButtonEnabled=True)
        self.search.textChanged.connect(self._filter)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels([tr("Nombre"), tr("Atajo"), tr("Orden")])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.currentItemChanged.connect(lambda *_args: self._selection_changed())

        self.editor = QKeySequenceEdit()
        self.editor.setMaximumSequenceLength(1)  # una combinación, no una secuencia de varias: así se escribe y se lee
        self.editor.setClearButtonEnabled(True)
        # Qt pone su propio texto, sin traducir, cada vez que el campo se vacía: se cambia justo después.
        self._field = self.editor.findChild(QLineEdit)
        if self._field is not None:
            self._field.textChanged.connect(lambda text: text or QTimer.singleShot(0, self._placeholder))
        self._placeholder()
        self.assign_button = QPushButton(tr("Asignar"))
        self.assign_button.setToolTip(tr("Esta combinación sustituye a las que tenía la orden"))
        self.assign_button.clicked.connect(lambda: self._assign(replace=True))
        self.add_button = QPushButton(tr("Añadir"))
        self.add_button.setToolTip(tr("Esta combinación se añade a las que ya tenía la orden"))
        self.add_button.clicked.connect(lambda: self._assign(replace=False))
        self.clear_button = QPushButton(tr("Sin atajo"))
        self.clear_button.clicked.connect(self._clear)
        self.default_button = QPushButton(tr("Predeterminado"))
        self.default_button.clicked.connect(self._restore)
        self.own_button = QPushButton(tr("Otra orden…"))
        self.own_button.setToolTip(tr("Dar un atajo a cualquier orden, como las de los botones de la barra"))
        self.own_button.clicked.connect(self._add_own)
        self.remove_own_button = QPushButton(tr("Quitar la orden"))
        self.remove_own_button.clicked.connect(self._remove_own)
        self.reset_button = QPushButton(tr("Restablecer todos"))
        self.reset_button.clicked.connect(self._reset_all)
        self.conflict = QLabel()
        self.conflict.setWordWrap(True)
        self.conflict.setStyleSheet("color: #c0392b;")

        edit_row = QHBoxLayout()
        edit_row.addWidget(QLabel(tr("Atajo:")))
        edit_row.addWidget(self.editor, 1)
        for button in (self.assign_button, self.add_button, self.clear_button, self.default_button):
            edit_row.addWidget(button)
        list_row = QHBoxLayout()
        for button in (self.own_button, self.remove_own_button):
            list_row.addWidget(button)
        list_row.addStretch(1)
        list_row.addWidget(self.reset_button)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.search)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.conflict)
        layout.addLayout(edit_row)
        layout.addLayout(list_row)
        self._fill()

    # ---------------------------------------------------------------- lista
    def _fill(self, select: str | None = None) -> None:
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        own_title = tr("Órdenes propias")
        for command, keys in self.keys.items():
            menu, label = self.labels.get(command, (own_title, command))
            group = groups.get(menu)
            if group is None:
                group = groups[menu] = QTreeWidgetItem(self.tree, [menu])
                group.setFirstColumnSpanned(True)
                font = group.font(0)
                font.setBold(True)
                group.setFont(0, font)
                group.setExpanded(True)
            item = QTreeWidgetItem(group, [label, shown(keys), command])
            item.setData(0, COMMAND_ROLE, command)
            if command in self.defaults and keys != shortcuts.split(self.defaults[command]):
                font = item.font(1)
                font.setBold(True)  # cambiado: se ve de un vistazo
                item.setFont(1, font)
            if command == select:
                self.tree.setCurrentItem(item)
        self._filter(self.search.text())
        self._show_conflicts()
        self._selection_changed()

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(row)
            visible = 0
            for index in range(group.childCount()):
                item = group.child(index)
                hit = not needle or any(needle in item.text(column).casefold() for column in range(3))
                item.setHidden(not hit)
                visible += hit
            group.setHidden(visible == 0)

    def current_command(self) -> str | None:
        item = self.tree.currentItem()
        return item.data(0, COMMAND_ROLE) if item is not None else None

    def _placeholder(self) -> None:
        if self._field is not None:
            self._field.setPlaceholderText(tr("Pulsa la combinación de teclas"))

    def _selection_changed(self) -> None:
        command = self.current_command()
        for button in (self.assign_button, self.add_button, self.clear_button):
            button.setEnabled(command is not None)
        self.default_button.setEnabled(command in self.defaults)
        self.remove_own_button.setEnabled(command is not None and command not in self.defaults)
        self.editor.clear()
        self._placeholder()

    def _show_conflicts(self) -> None:
        found = shortcuts.conflicts(self.keys, lambda a, b: _portable(a) == _portable(b))
        if not found:
            self.conflict.hide()
            return
        lines = [tr("{key}: {commands}", key=shown([key]), commands=", ".join(f"«{self.labels.get(c, ('', c))[1]}»" for c in commands))
                 for key, commands in found.items()]
        self.conflict.setText(tr("Hay atajos repetidos; solo funcionará uno:") + "\n" + "\n".join(lines))
        self.conflict.show()

    # ---------------------------------------------------------------- cambios
    def _assign(self, replace: bool) -> None:
        command = self.current_command()
        key = self.editor.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        if command is None or not key:
            return
        owner = next((other for other, keys in self.keys.items()
                      if other != command and any(_portable(k) == _portable(key) for k in keys)), None)
        if owner is not None:
            name = self.labels.get(owner, ("", owner))[1]
            answer = QMessageBox.question(self, APP_NAME, tr("{key} ya es el atajo de «{name}». ¿Quitárselo y dárselo a esta orden?",
                                                             key=shown([key]), name=name))
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.keys[owner] = [k for k in self.keys[owner] if _portable(k) != _portable(key)]
        current = [] if replace else [k for k in self.keys[command] if _portable(k) != _portable(key)]
        self.keys[command] = current + [key]
        self._fill(command)

    def _clear(self) -> None:
        command = self.current_command()
        if command is not None:
            self.keys[command] = []
            self._fill(command)

    def _restore(self) -> None:
        command = self.current_command()
        if command in self.defaults:
            self.keys[command] = shortcuts.split(self.defaults[command])
            self._fill(command)

    def _add_own(self) -> None:
        command, accepted = QInputDialog.getText(self, tr("Otra orden"), tr("La orden, como en un botón de la barra (por ejemplo, Go C:\\ o Set VIEW=Details):"))
        command = command.strip()
        if not accepted or not command:
            return
        self.keys.setdefault(command, [])
        self._fill(command)
        self.editor.setFocus()

    def _remove_own(self) -> None:
        command = self.current_command()
        if command is not None and command not in self.defaults:
            del self.keys[command]
            self._fill()

    def _reset_all(self) -> None:
        answer = QMessageBox.question(self, APP_NAME, tr("¿Volver a los atajos predeterminados? Se quitan también los de las órdenes propias."))
        if answer == QMessageBox.StandardButton.Yes:
            self.keys = shortcuts.effective(self.defaults, {})
            self._fill()

    def apply_to(self, config) -> None:
        config[shortcuts.KEY] = shortcuts.overrides_for(self.defaults, self.keys)
