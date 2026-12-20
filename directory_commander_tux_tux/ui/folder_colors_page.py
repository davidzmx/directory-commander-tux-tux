"""La página de las preferencias con los colores de las carpetas: cuáles tienen, cambiarlos y quitarlos."""
from __future__ import annotations

from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QCheckBox, QColorDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from ..core import folder_colors
from ..core.i18n import tr


def swatch(color: str | None) -> QIcon:
    """Un cuadrito de ese color, para menús y listas. Sin color, un icono vacío."""
    if not color:
        return QIcon()
    image = QPixmap(16, 16)
    image.fill(QColor(color))
    return QIcon(image)


class FolderColorsPage(QWidget):
    """Las carpetas con color. Se añaden desde el clic derecho de la carpeta («Color de esta carpeta»)."""

    def __init__(self, config) -> None:
        super().__init__()
        self._rules = folder_colors.clean(config.get(folder_colors.KEY))
        self.tint_icons = QCheckBox(tr("Teñir también el icono de la carpeta"))
        self.tint_icons.setToolTip(tr("Solo el de la carpeta que tiene el color, no el de sus subcarpetas: en la lista, en el árbol y en su pestaña"))
        self.tint_icons.setChecked(config.get(folder_colors.ICONS_KEY) is not False)
        self.list = QListWidget()
        self.change_button = QPushButton(tr("Cambiar el color…"))
        self.change_button.clicked.connect(self.change)
        self.remove_button = QPushButton(tr("Quitar"))
        self.remove_button.clicked.connect(self.remove)
        self.subfolders = QCheckBox(tr("También sus subcarpetas"))
        self.subfolders.toggled.connect(self._subfolders_toggled)
        buttons = QVBoxLayout()
        for widget in (self.change_button, self.remove_button, self.subfolders):
            buttons.addWidget(widget)
        buttons.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addLayout(buttons)
        hint = QLabel(tr("Una carpeta con color lleva una raya de ese color en su pestaña y una franja bajo la barra de su panel; el marco "
                         "del panel sigue indicando el origen y el destino. Para darle color a una carpeta: clic derecho en el panel → "
                         "Color de esta carpeta. Si varias reglas valen, manda la de la carpeta más cercana. Con la opción de arriba, su icono "
                         "también va de ese color, conservando las sombras del tema de iconos; el de sus subcarpetas no, para que destaque."))
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tint_icons)
        layout.addWidget(QLabel(tr("Carpetas con color:")))
        layout.addLayout(row, 1)
        layout.addWidget(hint)
        self.list.currentRowChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda _item: self.change())
        self._fill()

    def _fill(self, row: int = 0) -> None:
        self.list.clear()
        for rule in self._rules:
            text = rule["path"] + ("" if rule["subfolders"] else "  " + tr("(solo esta carpeta)"))
            self.list.addItem(QListWidgetItem(swatch(rule["color"]), text))
        self.list.setCurrentRow(min(row, self.list.count() - 1))
        self._update_buttons()

    def _update_buttons(self, *_args) -> None:
        row = self.list.currentRow()
        chosen = 0 <= row < len(self._rules)
        for widget in (self.change_button, self.remove_button, self.subfolders):
            widget.setEnabled(chosen)
        self.subfolders.blockSignals(True)
        self.subfolders.setChecked(self._rules[row]["subfolders"] if chosen else False)
        self.subfolders.blockSignals(False)

    def change(self) -> None:
        row = self.list.currentRow()
        if not 0 <= row < len(self._rules):
            return
        chosen = QColorDialog.getColor(QColor(self._rules[row]["color"]), self, tr("Color de la carpeta"))
        if chosen.isValid():
            self._rules[row] = {**self._rules[row], "color": chosen.name()}
            self._fill(row)

    def remove(self) -> None:
        row = self.list.currentRow()
        if 0 <= row < len(self._rules):
            del self._rules[row]
            self._fill(row)

    def _subfolders_toggled(self, on: bool) -> None:
        row = self.list.currentRow()
        if 0 <= row < len(self._rules):
            self._rules[row] = {**self._rules[row], "subfolders": on}
            self._fill(row)

    def apply_to(self, config) -> None:
        config[folder_colors.KEY] = folder_colors.clean(self._rules)
        config[folder_colors.ICONS_KEY] = self.tint_icons.isChecked()
