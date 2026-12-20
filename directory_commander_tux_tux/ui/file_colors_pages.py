"""Las páginas de Preferencias de los colores de los nombres (por tipo de archivo, por etiqueta y el estilo propio) y el diálogo del estilo."""
from __future__ import annotations

import html

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QVBoxLayout, QWidget)

from ..core import file_styles, file_tags, file_type_colors
from ..core.i18n import tr
from ..core.listing import CONTENT_TYPES
from . import theme
from .color_button import ColorButton
from .folder_colors_page import swatch
from . import tag_icons

PATTERNS = ""  # en el desplegable del tipo: la regla es de patrones de nombre, no de un grupo


def _side_buttons(page, specs) -> QVBoxLayout:
    column = QVBoxLayout()
    for attribute, text, slot in specs:
        button = QPushButton(text)
        button.clicked.connect(lambda _checked=False, s=slot: s())
        setattr(page, attribute, button)
        column.addWidget(button)
    column.addStretch(1)
    return column


def _moved(items: list, row: int, step: int) -> int | None:
    """Mueve el de esa fila un puesto arriba (-1) o abajo (1). Devuelve dónde quedó, o None si no se pudo."""
    target = row + step
    if not (0 <= row < len(items) and 0 <= target < len(items)):
        return None
    items[row], items[target] = items[target], items[row]
    return target


class FileTypeColorsPage(QWidget):
    """Las reglas de color por tipo de archivo: cuáles hay, su orden (manda la primera que encaja) y su color en cada tema."""

    def __init__(self, config) -> None:
        super().__init__()
        self._rules = file_type_colors.clean(config.get(file_type_colors.KEY))
        self.enabled = QCheckBox(tr("Colorear el nombre de cada archivo según su tipo"))
        self.enabled.setChecked(config.get(file_type_colors.ON_KEY) is True)
        self.list = QListWidget()
        buttons = _side_buttons(self, (("add_button", tr("Añadir"), self.add), ("remove_button", tr("Quitar"), self.remove),
                                       ("up_button", tr("Subir"), lambda: self.move(-1)), ("down_button", tr("Bajar"), lambda: self.move(1)),
                                       ("defaults_button", tr("Restablecer"), self.restore_defaults)))
        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addLayout(buttons)

        self.kind = QComboBox()
        for key in file_type_colors.GROUPS:
            self.kind.addItem(CONTENT_TYPES[key][0], file_type_colors.GROUP_PREFIX + key)
        self.kind.addItem(tr("Patrones de nombre"), PATTERNS)
        self.patterns = QLineEdit()
        self.patterns.setPlaceholderText(tr("*.pdf; *.py; README*"))
        self.light = ColorButton(tr("Color en el tema claro"), "", "#000000")
        self.dark = ColorButton(tr("Color en el tema oscuro"), "", "#ffffff")
        self.dark_auto = QPushButton(tr("Automático"))
        self.dark_auto.setToolTip(tr("Sin color propio en el tema oscuro: el del tema claro, aclarado lo justo para leerse"))
        self.over_dim = QCheckBox(tr("También si está oculto o lo ignora git"))
        colors = QHBoxLayout()
        for widget in (QLabel(tr("Claro:")), self.light, QLabel(tr("Oscuro:")), self.dark, self.dark_auto):
            colors.addWidget(widget)
        colors.addStretch(1)
        form = QFormLayout()
        form.addRow(tr("Tipo:"), self.kind)
        form.addRow(tr("Patrones:"), self.patterns)
        form.addRow(tr("Color:"), colors)
        form.addRow("", self.over_dim)
        self.editor = QWidget()
        self.editor.setLayout(form)

        hint = QLabel(tr("Solo se colorea el nombre de los archivos; las carpetas conservan su color. Si un archivo encaja en varias reglas, "
                         "manda la primera de la lista. Lo oculto y lo que git ignora siguen atenuados, salvo en las reglas que digan lo "
                         "contrario. Los patrones se separan con «;» y no distinguen mayúsculas. Si el archivo tiene una etiqueta y está "
                         "marcado «Pintar el nombre del color de su etiqueta», manda la etiqueta."))
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.enabled)
        layout.addWidget(QLabel(tr("Reglas, en orden:")))
        layout.addLayout(row, 1)
        layout.addWidget(self.editor)
        layout.addWidget(hint)

        self.list.currentRowChanged.connect(self._show_rule)
        self.kind.currentIndexChanged.connect(self._edited)
        self.patterns.textEdited.connect(self._edited)
        self.light.chosen.connect(self._edited)
        self.dark.chosen.connect(self._edited)
        self.dark_auto.clicked.connect(self._dark_automatic)
        self.over_dim.toggled.connect(self._edited)
        self._loading = False
        self._fill()

    # --- la lista ---
    def _text(self, rule: dict) -> str:
        text = file_type_colors.describe(rule["pattern"])
        return text + ("  " + tr("(también si está oculto)") if rule["over_dim"] else "")

    def _fill(self, row: int = 0) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for rule in self._rules:
            self.list.addItem(QListWidgetItem(swatch(rule["light"]), self._text(rule)))
        self.list.blockSignals(False)
        self.list.setCurrentRow(min(max(row, 0), self.list.count() - 1))
        self._show_rule()

    def _current(self) -> int:
        row = self.list.currentRow()
        return row if 0 <= row < len(self._rules) else -1

    def _show_rule(self, *_args) -> None:
        row = self._current()
        chosen = row >= 0
        for widget in (self.editor, self.remove_button, self.up_button, self.down_button):
            widget.setEnabled(chosen)
        if not chosen:
            return
        rule = self._rules[row]
        self._loading = True
        group = file_type_colors.group_of(rule["pattern"])
        self.kind.setCurrentIndex(self.kind.findData(rule["pattern"] if group else PATTERNS))
        self.patterns.setText("" if group else rule["pattern"].replace(";", "; "))
        self.patterns.setEnabled(not group)
        self.light.set_value(rule["light"])
        self.dark.set_default(file_type_colors.readable(rule["light"], theme.DARK.list_source, theme.DARK.text))  # el automático
        self.dark.set_value(rule["dark"])
        self.dark_auto.setEnabled(bool(rule["dark"]))
        self.over_dim.setChecked(rule["over_dim"])
        self._loading = False

    def _edited(self, *_args) -> None:
        row = self._current()
        if self._loading or row < 0:
            return
        kind = self.kind.currentData()
        self.patterns.setEnabled(kind == PATTERNS)
        pattern = file_type_colors.clean_pattern(kind or self.patterns.text())
        rule = {**self._rules[row], "light": self.light.value or self._rules[row]["light"], "dark": self.dark.value, "over_dim": self.over_dim.isChecked()}
        if pattern:
            rule["pattern"] = pattern
        elif kind == PATTERNS:
            rule["pattern"] = ""  # sin patrones todavía: no se guarda hasta que tenga alguno
        self._rules[row] = rule
        item = self.list.item(row)
        item.setText(self._text(rule) if rule["pattern"] else tr("(sin patrones)"))
        item.setIcon(swatch(rule["light"]))
        self.dark_auto.setEnabled(bool(rule["dark"]))

    def _dark_automatic(self) -> None:
        self.dark.set_value("")
        self._edited()

    # --- botones ---
    def add(self) -> None:
        self._rules.append({"pattern": "", "light": "#8d8d8d", "dark": "", "over_dim": False})
        self._fill(len(self._rules) - 1)
        self.kind.setCurrentIndex(self.kind.findData(PATTERNS))
        self.patterns.setEnabled(True)
        self.patterns.setFocus()

    def remove(self) -> None:
        row = self._current()
        if row >= 0:
            del self._rules[row]
            self._fill(row)

    def move(self, step: int) -> None:
        target = _moved(self._rules, self._current(), step)
        if target is not None:
            self._fill(target)

    def restore_defaults(self) -> None:
        self._rules = file_type_colors.clean(file_type_colors.DEFAULT_RULES)
        self._fill()

    def rules(self) -> list[dict]:
        return file_type_colors.clean(self._rules)

    def apply_to(self, config) -> None:
        config[file_type_colors.ON_KEY] = self.enabled.isChecked()
        config[file_type_colors.KEY] = self.rules()


class FileTagsPage(QWidget):
    """Las etiquetas que se ofrecen en el clic derecho, con su color y su orden (la primera de un archivo manda en el color)."""

    def __init__(self, config) -> None:
        super().__init__()
        self._tags = file_tags.clean(config.get(file_tags.KEY))
        self.color_names = QCheckBox(tr("Pintar el nombre del archivo del color de su etiqueta"))
        self.color_names.setToolTip(tr("Si lleva varias, el de la primera de esta lista. Manda sobre el color por tipo"))
        self.color_names.setChecked(config.get(file_tags.COLOR_NAMES_KEY) is True)
        self.list = QListWidget()
        buttons = _side_buttons(self, (("add_button", tr("Añadir…"), self.add), ("rename_button", tr("Renombrar…"), self.rename),
                                       ("color_button", tr("Cambiar el color…"), self.change_color),
                                       ("icon_button", tr("Cambiar el icono…"), self.choose_icon), ("remove_button", tr("Quitar"), self.remove),
                                       ("up_button", tr("Subir"), lambda: self.move(-1)), ("down_button", tr("Bajar"), lambda: self.move(1))))
        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addLayout(buttons)
        hint = QLabel(tr("Se ponen y se quitan con el clic derecho en los archivos → Etiquetas, se ven junto al nombre "
                         "con su icono (o un punto de su color si no tiene) y por su nombre en la columna «Etiquetas», y se filtran con el filtro de contenido. En Linux se guardan en el propio archivo "
                         "(el atributo extendido user.xdg.tags), así que viajan con él y las ven otros programas que usan esa convención; "
                         "donde no se puede, como en Windows, en una lista junto a la configuración, que solo sigue al archivo si se copia, "
                         "mueve, renombra o borra con este programa. Renombrar o quitar una etiqueta aquí no la cambia en los archivos que "
                         "ya la llevan: se siguen viendo, en gris."))
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.color_names)
        layout.addWidget(QLabel(tr("Etiquetas, en orden:")))
        layout.addLayout(row, 1)
        layout.addWidget(hint)
        self.list.currentRowChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda _item: self.change_color())
        self._fill()

    def _fill(self, row: int = 0) -> None:
        self.list.clear()
        for tag in self._tags:
            item = QListWidgetItem(tag_icons.tag_icon(tag["icon"], tag["color"]), tag["name"])
            item.setToolTip(tag_icons.label(tag["icon"]))
            self.list.addItem(item)
        self.list.setCurrentRow(min(max(row, 0), self.list.count() - 1))
        self._update_buttons()

    def _current(self) -> int:
        row = self.list.currentRow()
        return row if 0 <= row < len(self._tags) else -1

    def _update_buttons(self, *_args) -> None:
        chosen = self._current() >= 0
        for button in (self.rename_button, self.color_button, self.icon_button, self.remove_button, self.up_button, self.down_button):
            button.setEnabled(chosen)

    def _ask_name(self, title: str, current: str = "") -> str:
        text, accepted = QInputDialog.getText(self, title, tr("Nombre de la etiqueta:"), text=current)
        name = file_tags.clean_name(text) if accepted else ""
        taken = {tag["name"].casefold() for tag in self._tags} - {current.casefold()}
        return "" if name.casefold() in taken else name

    def add(self) -> None:
        name = self._ask_name(tr("Nueva etiqueta"))
        if name:
            used = {tag["color"] for tag in self._tags}
            color = next((color for color in file_tags_palette() if color not in used), file_tags_palette()[0])
            self._tags.append({"name": name, "color": color, "icon": ""})
            self._fill(len(self._tags) - 1)

    def rename(self) -> None:
        row = self._current()
        if row >= 0:
            name = self._ask_name(tr("Renombrar la etiqueta"), self._tags[row]["name"])
            if name:
                self._tags[row] = {**self._tags[row], "name": name}
                self._fill(row)

    def change_color(self) -> None:
        row = self._current()
        if row < 0:
            return
        button = ColorButton(tr("Color de la etiqueta"), self._tags[row]["color"], self._tags[row]["color"])
        button.choose()
        if button.value != self._tags[row]["color"]:
            self._tags[row] = {**self._tags[row], "color": button.value}
            self._fill(row)

    def icon_menu(self) -> QMenu:
        """El punto y los símbolos, cada uno del color de la etiqueta elegida, con el que tiene marcado."""
        row = self._current()
        menu = QMenu(self)
        if row < 0:
            return menu
        tag = self._tags[row]
        for icon in ("", *file_tags.ICONS):
            action = menu.addAction(tag_icons.tag_icon(icon, tag["color"]), tag_icons.label(icon), lambda i=icon: self.set_icon(i))
            action.setCheckable(True)
            action.setChecked(icon == tag["icon"])
            if not icon:
                menu.addSeparator()
        return menu

    def choose_icon(self) -> None:
        if self._current() >= 0:
            self.icon_menu().exec(self.icon_button.mapToGlobal(self.icon_button.rect().bottomLeft()))

    def set_icon(self, icon: str) -> None:
        row = self._current()
        if row >= 0:
            self._tags[row] = {**self._tags[row], "icon": file_tags.clean_icon(icon)}
            self._fill(row)

    def remove(self) -> None:
        row = self._current()
        if row >= 0:
            del self._tags[row]
            self._fill(row)

    def move(self, step: int) -> None:
        target = _moved(self._tags, self._current(), step)
        if target is not None:
            self._fill(target)

    def tags(self) -> list[dict]:
        return file_tags.clean(self._tags)

    def apply_to(self, config) -> None:
        config[file_tags.COLOR_NAMES_KEY] = self.color_names.isChecked()
        config[file_tags.KEY] = self.tags()


def file_tags_palette() -> tuple[str, ...]:
    """Los colores que se proponen a una etiqueta nueva: los mismos que los de las carpetas, para que todo use una sola paleta."""
    from ..core import folder_colors

    return folder_colors.PALETTE


def style_swatch(style: str) -> QIcon:
    """Para menús y listas: con fondo, una «A» de su color sobre su fondo; si no, el cuadrito de su color (ajustado al tema)."""
    found, t = file_styles.parts(style), theme.current()
    if not found["background"]:
        if not (found["faded"] or found["color"]):
            return QIcon()
        return swatch(t.dim if found["faded"] else file_type_colors.readable(found["color"], t.panel, t.text))
    icon = QIcon()
    for size in (16, 24, 32):
        image = QPixmap(size, size)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(found["background"]))
        painter.drawRoundedRect(QRectF(0, 0, size, size), size / 6, size / 6)
        font = QFont(painter.font())
        font.setBold(True)
        font.setPixelSize(round(size * 0.7))
        painter.setFont(font)
        painter.setPen(QColor(found["color"] or file_styles.text_on(found["background"])))
        painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, "A")
        painter.end()
        icon.addPixmap(image)
    return icon


class StyleDialog(QDialog):
    """El estilo propio a medida: color (o ninguno), fondo detrás del nombre (o ninguno) y negrita, cursiva, subrayado, tachado o
    atenuado, con una muestra."""

    def __init__(self, style: str = "", parent=None, on_save=None) -> None:
        """`on_save(nombre, estilo)`: con él, un botón para guardarlo con nombre y que salga en el menú."""
        super().__init__(parent)
        self.setWindowTitle(tr("Estilo del nombre"))
        self._on_save = on_save
        found = file_styles.parts(style)
        self.use_color = QCheckBox(tr("Color:"))
        self.use_color.setChecked(bool(found["color"]))
        self.color = ColorButton(tr("Color del nombre"), found["color"], file_styles.COLORS[0][0])
        self.use_background = QCheckBox(tr("Fondo:"))
        self.use_background.setChecked(bool(found["background"]))
        self.use_background.setToolTip(tr("Solo detrás del nombre. Con fondo, los colores se usan tal cual, sin ajustarlos al tema; "
                                          "sin color de letra, negro o blanco, el que se lea"))
        self.background = ColorButton(tr("Fondo del nombre"), found["background"], "#ffd43b")
        self.flags = {}
        for flag, label in (("bold", tr("Negrita")), ("italic", tr("Cursiva")), ("underline", tr("Subrayado")), ("strike", tr("Tachado")),
                            ("faded", tr("Atenuado"))):
            box = QCheckBox(label)
            box.setChecked(found[flag])
            box.toggled.connect(self._update_sample)
            self.flags[flag] = box
        self.sample = QLabel(tr("nombre-de-ejemplo.txt"))
        self.use_color.toggled.connect(self._update_sample)
        self.color.chosen.connect(lambda: (self.use_color.setChecked(True), self._update_sample()))
        self.use_background.toggled.connect(self._update_sample)
        self.background.chosen.connect(lambda: (self.use_background.setChecked(True), self._update_sample()))
        colors = QHBoxLayout()
        colors.addWidget(self.use_color)
        colors.addWidget(self.color)
        colors.addSpacing(16)
        colors.addWidget(self.use_background)
        colors.addWidget(self.background)
        colors.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.save_button = None
        if on_save is not None:
            self.save_button = buttons.addButton(tr("Guardar como estilo…"), QDialogButtonBox.ButtonRole.ActionRole)
            self.save_button.clicked.connect(lambda _checked=False: self.save_as())
        layout = QVBoxLayout(self)
        layout.addLayout(colors)
        for box in self.flags.values():
            layout.addWidget(box)
        layout.addWidget(self.sample)
        layout.addWidget(buttons)
        self._update_sample()

    def save_as(self) -> str:
        """Pide un nombre y lo guarda. Devuelve el nombre, o "" si no se guardó."""
        if self._on_save is None or not self.style():
            return ""
        text, accepted = QInputDialog.getText(self, tr("Guardar como estilo"), tr("Nombre del estilo:"))
        name = file_styles.clean_name(text) if accepted else ""
        if name:
            self._on_save(name, self.style())
        return name

    def style(self) -> str:
        return file_styles.clean({"color": self.color.value or self.color.default if self.use_color.isChecked() else "",
                                  "background": self.background.value or self.background.default if self.use_background.isChecked() else "",
                                  **{flag: box.isChecked() for flag, box in self.flags.items()}})

    def _update_sample(self, *_args) -> None:
        found = file_styles.parts(self.style())
        font = self.sample.font()
        font.setBold(found["bold"])
        font.setItalic(found["italic"])
        font.setUnderline(found["underline"])
        font.setStrikeOut(found["strike"])
        self.sample.setFont(font)
        t = theme.current()
        name = html.escape(tr("nombre-de-ejemplo.txt"))
        if found["background"]:  # como en la lista: el fondo solo detrás del nombre y los colores tal cual
            color = found["color"] or file_styles.text_on(found["background"])
            self.sample.setText(f'<span style="background-color: {found["background"]}; color: {color};">&nbsp;{name}&nbsp;</span>')
        else:
            color = t.dim if found["faded"] else file_type_colors.readable(found["color"], t.list_source, t.text) if found["color"] else t.text
            self.sample.setText(f'<span style="color: {color};">{name}</span>')
        self.sample.setStyleSheet(f"QLabel {{ background: {t.list_source}; padding: 6px; }}")


class FileStylesPage(QWidget):
    """Lo general del estilo propio de cada archivo. Los estilos se ponen desde el clic derecho."""

    def __init__(self, config) -> None:
        super().__init__()
        self.whole_row = QCheckBox(tr("En la vista de detalles, aplicar el estilo a toda la fila y no solo al nombre"))
        self.whole_row.setChecked(config.get(file_styles.WHOLE_ROW_KEY) is True)
        hint = QLabel(tr("Clic derecho en uno o varios archivos o carpetas → Estilo: una combinación lista (negrita roja, cursiva, "
                         "atenuado, blanco sobre rojo…), solo un color (conserva la negrita y lo demás), uno a medida, con un fondo detrás del nombre si quieres, o quitarlo; "
                         "los guardados aquí salen los primeros. El estilo propio manda sobre "
                         "el color de la etiqueta y el del tipo; lo que no fija, como una negrita sin color, deja ver el de debajo. Los colores "
                         "se ajustan a cada tema para que se lean, salvo los de un estilo con fondo, que se usan tal cual. En Linux se guarda en el propio archivo (un atributo extendido) y viaja "
                         "con él; donde no se puede, como en Windows, en una lista junto a la configuración, que solo sigue al archivo si se "
                         "copia, mueve, renombra o borra con este programa. El filtro de contenido tiene «Con estilo propio»."))
        hint.setWordWrap(True)
        self._saved = file_styles.clean_saved(config.get(file_styles.SAVED_KEY))
        self.list = QListWidget()
        buttons = _side_buttons(self, (("add_button", tr("Añadir…"), self.add), ("edit_button", tr("Editar…"), self.edit),
                                       ("rename_button", tr("Renombrar…"), self.rename), ("remove_button", tr("Quitar"), self.remove),
                                       ("up_button", tr("Subir"), lambda: self.move(-1)), ("down_button", tr("Bajar"), lambda: self.move(1))))
        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addLayout(buttons)
        layout = QVBoxLayout(self)
        layout.addWidget(self.whole_row)
        layout.addWidget(QLabel(tr("Estilos guardados (salen los primeros en el menú «Estilo»):")))
        layout.addLayout(row, 1)
        layout.addWidget(hint)
        self.list.currentRowChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda _item: self.edit())
        self._fill()

    def _fill(self, row: int = 0) -> None:
        self.list.clear()
        t = theme.current()
        for item in self._saved:
            found = file_styles.parts(item["style"])
            entry = QListWidgetItem(item["name"])
            font = entry.font()
            font.setBold(found["bold"])
            font.setItalic(found["italic"])
            font.setUnderline(found["underline"])
            font.setStrikeOut(found["strike"])
            entry.setFont(font)
            entry.setIcon(style_swatch(item["style"]))
            self.list.addItem(entry)
        self.list.setCurrentRow(min(max(row, 0), self.list.count() - 1))
        self._update_buttons()

    def _current(self) -> int:
        row = self.list.currentRow()
        return row if 0 <= row < len(self._saved) else -1

    def _update_buttons(self, *_args) -> None:
        chosen = self._current() >= 0
        for button in (self.edit_button, self.rename_button, self.remove_button, self.up_button, self.down_button):
            button.setEnabled(chosen)

    def _ask_name(self, title: str, current: str = "") -> str:
        text, accepted = QInputDialog.getText(self, title, tr("Nombre del estilo:"), text=current)
        name = file_styles.clean_name(text) if accepted else ""
        taken = {item["name"].casefold() for item in self._saved} - {current.casefold()}
        return "" if name.casefold() in taken else name

    def add(self) -> None:
        dialog = StyleDialog("bold", self)
        if not dialog.exec() or not dialog.style():
            return
        name = self._ask_name(tr("Nuevo estilo"))
        if name:
            self._saved.append({"name": name, "style": dialog.style()})
            self._fill(len(self._saved) - 1)

    def edit(self) -> None:
        row = self._current()
        if row < 0:
            return
        dialog = StyleDialog(self._saved[row]["style"], self)
        if dialog.exec() and dialog.style():
            self._saved[row] = {**self._saved[row], "style": dialog.style()}
            self._fill(row)

    def rename(self) -> None:
        row = self._current()
        if row >= 0:
            name = self._ask_name(tr("Renombrar el estilo"), self._saved[row]["name"])
            if name:
                self._saved[row] = {**self._saved[row], "name": name}
                self._fill(row)

    def remove(self) -> None:
        row = self._current()
        if row >= 0:
            del self._saved[row]
            self._fill(row)

    def move(self, step: int) -> None:
        target = _moved(self._saved, self._current(), step)
        if target is not None:
            self._fill(target)

    def apply_to(self, config) -> None:
        config[file_styles.WHOLE_ROW_KEY] = self.whole_row.isChecked()
        config[file_styles.SAVED_KEY] = file_styles.clean_saved(self._saved)
