"""Un panel de archivos: barra propia, lista en varias vistas, filtro y estado."""
from __future__ import annotations

import fnmatch
from contextlib import contextmanager
import os
import sys
import time
from pathlib import PurePath

import shiboken6
from PySide6.QtCore import (QEvent, QFileSystemWatcher, QItemSelection, QItemSelectionModel, QModelIndex, QObject,
                            QPersistentModelIndex, QPoint, QPointF, QRect, QRectF, QSize, QStandardPaths, Qt, QTimer, Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSlider, QApplication, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListView, QMenu, QRubberBand, QSizePolicy, QStackedLayout, QStackedWidget, QStyle,
                               QStyleOptionViewItem, QStyledItemDelegate, QTableView, QToolButton, QToolTip, QVBoxLayout,
                               QWidget)

from ..core import archive, folder_formats, fsops, git_tools, qbittorrent, remote, view_zoom
from ..core.config import THUMB_SIZES
from ..core.bar_buttons import PATH
from ..core.drives import list_drives
from ..core.listing import COMPUTER_LABEL, COMPUTER_PATH, FOLDER_SORT_COLUMNS, folder_sort_column, format_size, has_computer_view, is_results, list_dir, location_label, results_name, sort_entries
from ..core.platform_utils import home_dir, root_of
from . import theme
from . import drive_watch
from .background import run_bg
from .drag_drop import DropDecider, accept_drop, show_operation, start_drag
from .hover_card import HoverCard
from .icons import pixmap, themed
from . import tag_icons
from .zoom import wheel_step, zoomed_font
from .model import COLUMNS, EntryRole, FileModel, GenerationRole, GitRole, StyleBackgroundRole, TagsRole, TorrentRole, folder_icon, torrent_text
from ..core.i18n import N_, tr

COLUMN_INDEX = {key: index for index, (key, _label) in enumerate(COLUMNS)}
FOLDER_BAND_HEIGHT = 4  # la franja del color de la carpeta, bajo la barra del panel
INDENT = 14
CHEVRON = 15
NAME_PADDING = 32    # márgenes e icono de 16 px
DISK_FULL = 0.9
GROUP_ROW_EXTRA = 12
MIN_DRIVE_NAME_WIDTH = 190
MIN_BREADCRUMB_WIDTH = 60
MIN_NAME_COLUMN = 120
ANCHOR_STEPS = 5000  # al volver a leer la carpeta, cuánto se puede mover la vista para que siga viéndose lo mismo
SINGLE_PASS_ROWS = 30_000  # hasta aquí, la lista se recoloca de una vez; con más, por lotes para no bloquear la ventana
MARKS_LAYOUT_MS = 400  # las marcas llegan de una en una: la lista se recoloca, como mucho, una vez en este tiempo


def first_visible(view) -> tuple[QModelIndex, QPoint]:
    """El primer elemento que se ve y su sitio en la vista."""
    area = view.viewport().rect()
    index = view.indexAt(QPoint(2, 2))
    if not index.isValid() and view.model() is not None:  # entre iconos hay huecos: el primero que asome
        model = view.model()
        index = next((model.index(row, 0) for row in range(model.rowCount()) if view.visualRect(model.index(row, 0)).intersects(area)), QModelIndex())
    return index, view.visualRect(index).topLeft() if index.isValid() else QPoint()


def keep_at(view, index: QModelIndex, place: QPoint, axes=("x", "y")) -> None:
    """Desplaza la vista hasta que `index` vuelva a estar en `place`. Desplazando por elementos, cada paso es uno; por píxeles, basta uno."""
    for axis in axes:
        bar = view.horizontalScrollBar() if axis == "x" else view.verticalScrollBar()
        per_item = (view.horizontalScrollMode() if axis == "x" else view.verticalScrollMode()) == QAbstractItemView.ScrollMode.ScrollPerItem
        for _ in range(ANCHOR_STEPS):
            rect = view.visualRect(index)
            delta = getattr(rect.topLeft(), axis)() - getattr(place, axis)()
            extent = rect.width() if axis == "x" else rect.height()
            if not rect.isValid() or abs(delta) < (max(1, extent // 2) if per_item else 1):
                break
            before = bar.value()
            bar.setValue(before + ((1 if delta > 0 else -1) if per_item else delta))
            if bar.value() == before:
                break
MAX_FOLDER_VIEWS = 2000
PROMPT_MARK_COLOR = "#8e44ad"
WORKFLOW_MARK_COLOR = "#16a085"
AI_MARK_COLOR = "#2980b9"
LONG_MARKS_FROM = 120  # en miniaturas desde este tamaño, «Prompt» y «Workflow»; en las más pequeñas y en la lista, «P» y «W»
DRIVE_COLUMN_WIDTHS = {"filesystem": 130, "type": 190, "used": 150, "free": 92}  # en el orden en que se ocultan
SIZE_COLUMN_WIDTH = 72
CHECKBOX_WIDTH = 20


def paint_find_match(painter, view, option, text: str, text_rect: QRect, margin: int) -> None:
    """Resalta en el nombre lo que se está buscando. Se dibuja encima del texto ya pintado, de nuevo y con su fondo, porque Qt pinta el texto de una vez."""
    needle = view.find_text
    if not needle or needle not in text.lower():
        return
    metrics = option.fontMetrics
    room = text_rect.width() - 2 * margin
    left = text_rect.left() + margin
    shown = text
    if metrics.horizontalAdvance(text) > room:
        wrapped = option.features & QStyleOptionViewItem.ViewItemFeature.WrapText
        shown = "" if wrapped else metrics.elidedText(text, option.textElideMode, room)
    position = shown.lower().find(needle)
    if position < 0:  # la coincidencia no está a la vista, o el texto ocupa varias líneas: se marca debajo, para que no parezca que este no coincide
        painter.fillRect(QRect(left, text_rect.bottom() - 1, room, 2), QColor(theme.FIND_MATCH))
        return
    text = shown
    width = metrics.horizontalAdvance(text)
    if option.displayAlignment & Qt.AlignmentFlag.AlignHCenter:
        left += (room - width) // 2
    left += metrics.horizontalAdvance(text[:position])
    found = text[position:position + len(needle)]
    height = metrics.height()
    area = QRect(left, text_rect.center().y() - height // 2, metrics.horizontalAdvance(found), height)
    painter.save()
    painter.setClipRect(text_rect, Qt.ClipOperation.IntersectClip)
    painter.fillRect(area, QColor(theme.FIND_MATCH))
    painter.setPen(QColor(theme.FIND_MATCH_TEXT))
    painter.setFont(option.font)
    painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, found)
    painter.restore()


MARKER_WHOLE_ICON = 48  # hasta este tamaño la marca ocupa todo el icono; en las miniaturas, solo su esquina, para que se siga viendo la imagen


def marker_rect(icon: QRect) -> QRect:
    """La marca para seleccionar en el modo de un clic: el icono entero o, en las miniaturas, su esquina de arriba a la izquierda."""
    if icon.width() <= MARKER_WHOLE_ICON:
        return QRect(icon)
    size = max(24, icon.width() // 4)
    return QRect(icon.left(), icon.top(), size, size)


def paint_select_marker(painter, view, index, icon: QRect) -> None:
    """Un + para añadir el archivo a la selección, o un − para quitarlo. Solo en el modo de un clic y sobre el archivo que está bajo el ratón."""
    if not view.single_click or view.hover_row != index.row():
        return
    rect = QRectF(marker_rect(icon)).adjusted(0.5, 0.5, -0.5, -0.5)
    selected = view.selectionModel().isRowSelected(index.row(), QModelIndex()) if view.selectionModel() else False
    colors = theme.current()
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(colors.accent).darker(130), 1))
    painter.setBrush(QColor(colors.accent))
    radius = max(2.0, rect.width() / 7)
    painter.drawRoundedRect(rect, radius, radius)
    painter.setPen(QPen(QColor("#ffffff"), max(1.6, rect.width() / 7), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    middle, reach = rect.center(), rect.width() * 0.28
    painter.drawLine(QPointF(middle.x() - reach, middle.y()), QPointF(middle.x() + reach, middle.y()))
    if not selected:
        painter.drawLine(QPointF(middle.x(), middle.y() - reach), QPointF(middle.x(), middle.y() + reach))
    painter.restore()


def stem_length(name: str) -> int:
    """Lo que se selecciona al renombrar: el nombre sin su extensión. Uno que empieza por punto, como «.gitignore», es todo nombre."""
    dot = name.rfind(".")
    return dot if dot > 0 else len(name)


EDITOR_PADDING = 16  # a la derecha del nombre que se escribe: sitio para el cursor y la siguiente letra
MIN_EDITOR_WIDTH = 60


def fit_name_editor(editor, left: int, top: int, height: int) -> None:
    """El nombre se escribe tras el icono, que sigue a la vista, en un recuadro de su ancho que crece al escribir,
    no en toda la columna."""
    editor.setProperty("place", (left, top, height))

    def fit() -> None:
        if not shiboken6.isValid(editor) or editor.parentWidget() is None:
            return
        x, y, tall = editor.property("place")
        room = max(editor.parentWidget().width() - x - 2, MIN_EDITOR_WIDTH)
        editor.setGeometry(x, y, min(max(editor.fontMetrics().horizontalAdvance(editor.text()) + EDITOR_PADDING, MIN_EDITOR_WIDTH), room), tall)

    if not editor.property("fits"):
        editor.setProperty("fits", True)
        editor.textChanged.connect(fit)
    fit()


def keep_typed_text(delegate, editor, index) -> None:
    """Qt vuelve a poner el nombre en el editor cada vez que cambia algo de la fila, como una marca que acaba de leerse:
    borraría lo que el usuario está escribiendo. Solo se pone al abrirlo."""
    if editor.property("filled"):
        return
    QStyledItemDelegate.setEditorData(delegate, editor, index)
    editor.setProperty("filled", True)


def reserved_badges(index) -> list[tuple[str, str]]:
    """Las marcas para las que se deja sitio en la lista: las de git que tiene y, si puede tener marcas de IA, las que se muestran,
    las tenga ya leídas o no. Así, al llegar, no ensanchan su columna ni hacen recolocar la lista."""
    model, entry = index.model(), index.data(EntryRole)
    if entry is None or not getattr(model, "may_have_generation_marks", lambda _entry: False)(entry):
        return row_badges(index)
    kinds = model.generation_kinds
    return (generation_badges((kinds != "workflow", kinds != "prompt", ""))
            + git_badges(index.data(GitRole))
            + torrent_badges(index.data(TorrentRole))
            + tag_badges(index.data(TagsRole)))


def generation_badges(marks, long: bool = False) -> list[tuple[str, str]]:
    """Las marcas de una imagen o un vídeo generado con IA: una si lleva el prompt y otra si lleva el flujo (workflow), o IA si no tiene ninguno."""
    if not marks:
        return []
    has_prompt, workflow = marks[0], marks[1]
    tool = marks[2] if len(marks) > 2 else ""
    badges = [(tr("Prompt") if long else "P", PROMPT_MARK_COLOR)] if has_prompt else []
    if workflow:
        badges.append((tr("Workflow") if long else "W", WORKFLOW_MARK_COLOR))
    if not badges and tool:
        badges.append((tr("IA") if long else "IA", AI_MARK_COLOR))
    return badges


def _badge_font(base: QFont, pixels: int) -> QFont:
    font = QFont(base)
    font.setBold(True)
    font.setPixelSize(max(8, pixels))
    return font


def _badge_widths(badges, font: QFont) -> list[int]:
    metrics = QFontMetrics(font)
    dot, symbol = _dot_size(metrics.height()), _symbol_size(metrics.height())
    return [(symbol if text[1:] else dot) if is_tag_mark(text) else metrics.horizontalAdvance(text) + 6 for text, _color in badges]


def _dot_size(height: float) -> int:
    """El punto de una etiqueta: algo menor que la altura de las otras marcas."""
    return max(6, round(height * 0.7))


def _symbol_size(height: float) -> int:
    """El símbolo de una etiqueta: algo mayor que el punto, para que se reconozca."""
    return max(8, round(height * 0.9))


TAG_MARK = "\x00"  # el texto de la marca de una etiqueta: esto y su símbolo («\x00star»), o solo esto para el punto


def is_tag_mark(text: str) -> bool:
    return not text or text.startswith(TAG_MARK)


def paint_badges(painter, badges, font: QFont, left: float, top: float, height: float) -> list[QRectF]:
    """Las pinta en fila y devuelve dónde quedó cada una, para su descripción emergente."""
    places = []
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setFont(font)
    for (text, color), width in zip(badges, _badge_widths(badges, font)):
        rect = QRectF(left, top, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        if is_tag_mark(text):  # una etiqueta: su símbolo o un punto de su color, con un borde fino para que se vea sobre cualquier fondo
            dot = QRectF(left, top + (height - width) / 2, width, width)
            if text[1:]:
                tag_icons.paint(painter, dot, text[1:], color)
            else:
                painter.setPen(QPen(QColor(0, 0, 0, 70), 1))
                painter.drawEllipse(dot.adjusted(0.5, 0.5, -0.5, -0.5))
            places.append(dot)
            left += width + 2
            continue
        painter.drawRoundedRect(rect, 3, 3)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        places.append(rect)
        left += width + 2
    painter.restore()
    return places


# Estado de git: modificado, añadido, renombrado, borrado, nuevo sin seguimiento y en conflicto. Lo ignorado no lleva marca: se ve más tenue.
GIT_MARKS = {"M": ("M", "#d9822b"), "A": ("A", "#2ea043"), "R": ("R", "#3b82c4"), "D": ("D", "#cf222e"), "?": ("U", "#3fa36b"), "U": ("C", "#cf222e")}


def git_badges(state) -> list[tuple[str, str]]:
    """La de un archivo, con su letra; la de una carpeta con cambios dentro, un punto del color del más importante."""
    if not state or state[0] not in GIT_MARKS:
        return []
    letter, color = GIT_MARKS[state[0]]
    return [("•" if state[1] else letter, color)]


TORRENT_DONE_COLOR = "#2ea043"
TORRENT_DOWN_COLOR = "#3b82c4"


def torrent_badges(status, long: bool = False) -> list[tuple[str, str]]:
    """Marca de qBittorrent: verde si está completado, azul si está en descarga."""
    if status is None:
        return []
    if status.completed:
        return [(tr("Completo") if long else "✓", TORRENT_DONE_COLOR)]
    pct = int(round(max(0.0, min(1.0, status.progress)) * 100))
    return [(f"{pct}%" if long else "↓", TORRENT_DOWN_COLOR)]


MAX_TAG_MARKS = 3  # las que se ven; las demás, en una marca «+N»
MORE_TAGS_COLOR = "#8d8d8d"


def tag_badges(tags) -> list[tuple[str, str]]:
    """Una marca por etiqueta, de su color: su símbolo o, si no tiene, un punto. Pasadas las tres primeras, «+N»."""
    tags = tuple(tags or ())
    badges = [(TAG_MARK + (tag[2] if len(tag) > 2 else ""), tag[1]) for tag in tags[:MAX_TAG_MARKS]]
    if len(tags) > MAX_TAG_MARKS:
        badges.append((f"+{len(tags) - MAX_TAG_MARKS}", MORE_TAGS_COLOR))
    return badges


def row_badges(index) -> list[tuple[str, str]]:
    """Las marcas cortas de una fila: las de IA, git y qBittorrent, y las etiquetas."""
    return (generation_badges(index.data(GenerationRole)) + git_badges(index.data(GitRole)) + torrent_badges(index.data(TorrentRole))
            + tag_badges(index.data(TagsRole)))


_GIT_MEANINGS = {"M": N_("Modificado"), "A": N_("Añadido"), "R": N_("Renombrado"), "D": N_("Borrado"), "?": N_("Sin seguimiento: nuevo, git aún no lo guarda"),
                 "U": N_("En conflicto: hay que resolverlo antes del commit")}


def badge_meanings(index) -> list[str]:
    """Qué significa cada marca de la fila, en el mismo orden en que se pintan."""
    marks = index.data(GenerationRole)
    found = [""] * len(generation_badges(marks))
    state = index.data(GitRole)
    if state and state[0] in _GIT_MEANINGS:
        meaning = tr(_GIT_MEANINGS[state[0]])
        found.append(tr("Git: hay cambios dentro. El más importante: {meaning}", meaning=meaning) if state[1] else tr("Git: {meaning}", meaning=meaning))
    t_state = index.data(TorrentRole)
    if t_state is not None:
        found.append(torrent_text(t_state))
    tags = tuple(index.data(TagsRole) or ())
    found.extend(tr("Etiqueta: {name}", name=tag[0]) for tag in tags[:MAX_TAG_MARKS])
    if len(tags) > MAX_TAG_MARKS:
        found.append(tr("También: {names}", names=", ".join(tag[0] for tag in tags[MAX_TAG_MARKS:])))
    return found


def remember_badges(view, index, places: list[QRectF]) -> None:
    """Dónde quedaron las marcas de esa fila, para decir qué significan al pasar el ratón por encima."""
    spots = view.__dict__.setdefault("badge_spots", {})
    if places:
        spots[index.row()] = list(zip(places, badge_meanings(index)))
    else:
        spots.pop(index.row(), None)


def badge_at(view, row: int, point) -> tuple[str, QRect]:
    """Qué significa la marca que hay en ese punto y dónde está; nada si no hay ninguna."""
    return next(((meaning, place.toAlignedRect()) for place, meaning in view.__dict__.get("badge_spots", {}).get(row, ())
                 if meaning and place.contains(QPointF(point))), ("", QRect()))


def badge_meaning_at(view, row: int, point) -> str:
    return badge_at(view, row, point)[0]


def paint_generation_mark(painter, index, icon: QRect) -> list[QRectF]:
    """Las marcas de IA en la esquina de arriba a la derecha, git abajo a la izquierda, qBittorrent abajo a la derecha y las etiquetas
    arriba a la izquierda."""
    font = _badge_font(painter.font(), min(12, icon.height() // 8))
    height = QFontMetrics(font).height() + 1
    places = []
    badges = generation_badges(index.data(GenerationRole), icon.width() >= LONG_MARKS_FROM)
    if badges:
        widths = _badge_widths(badges, font)
        places += paint_badges(painter, badges, font, icon.right() - 1 - sum(widths) - 2 * (len(widths) - 1), icon.top() + 1, height)
    git = git_badges(index.data(GitRole))
    if git:
        places += paint_badges(painter, git, font, icon.left() + 1, icon.bottom() - height, height)
    torrent = torrent_badges(index.data(TorrentRole), icon.width() >= LONG_MARKS_FROM)
    if torrent:
        widths = _badge_widths(torrent, font)
        places += paint_badges(painter, torrent, font, icon.right() - 1 - sum(widths) - 2 * (len(widths) - 1), icon.bottom() - height, height)
    tags = tag_badges(index.data(TagsRole))
    if tags:
        places += paint_badges(painter, tags, font, icon.left() + 2, icon.top() + 2, height)
    return places


def inline_marks_width(badges, font: QFont) -> int:
    """Lo que ocupan las marcas detrás del nombre, en la lista y en detalles, con su separación."""
    if not badges:
        return 0
    widths = _badge_widths(badges, _badge_font(font, QFontMetrics(font).height() - 4))
    return sum(widths) + 2 * (len(widths) - 1) + 6


def paint_inline_marks(painter, badges, font: QFont, left: int, cell: QRect) -> list[QRectF]:
    if not badges:
        return []
    badge_font = _badge_font(font, QFontMetrics(font).height() - 4)
    height = QFontMetrics(badge_font).height()
    return paint_badges(painter, badges, badge_font, left + 4, cell.center().y() - height / 2 + 0.5, height)


def paint_pill(painter, color: QColor, left: float, center_y: float, width: float, height: float) -> QRectF:
    """El fondo del estilo propio: un rectángulo de bordes redondeados, algo más ancho que el texto, como un subrayador."""
    pill = QRectF(left - 3, center_y - height / 2, width + 6, height)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawRoundedRect(pill, 3, 3)
    painter.restore()
    return pill


def paint_name_background(painter, view, delegate, option, index, selected: bool) -> QRectF | None:
    """Pinta el fondo del estilo propio justo detrás del nombre, donde lo va a escribir el estilo. Seleccionado no: se vería
    la selección por debajo y no se sabría qué está seleccionado. Tampoco mientras se renombra."""
    color = index.data(StyleBackgroundRole)
    entry = index.data(EntryRole)
    if color is None or entry is None or selected or getattr(delegate, "_is_editing", lambda _index: False)(index):
        return None
    filled = QStyleOptionViewItem(option)
    delegate.initStyleOption(filled, index)
    style = view.style()
    rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, filled, view)
    margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, filled, view) + 1
    room = rect.width() - 2 * margin
    if room <= 0:
        return None
    metrics = filled.fontMetrics
    advance = metrics.horizontalAdvance(entry.display_name)
    if filled.decorationPosition == QStyleOptionViewItem.Position.Top:  # iconos y miniaturas: debajo del icono, centrado, quizá en varias líneas
        lines = max(1, min(-(-advance // room), rect.height() // max(1, metrics.lineSpacing())))
        width = min(advance, room)
        height = lines * metrics.lineSpacing() + 2
        return paint_pill(painter, color, rect.center().x() - width / 2 + 0.5, rect.top() + height / 2, width, height)
    return paint_pill(painter, color, rect.left() + margin, rect.center().y() + 0.5, min(advance, room), metrics.height() + 2)


def text_end(view, delegate, option, index) -> int:
    """Dónde acaba el nombre pintado por el estilo, recortado o no."""
    filled = QStyleOptionViewItem(option)
    delegate.initStyleOption(filled, index)
    style = view.style()
    rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, filled, view)
    margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, filled, view) + 1
    entry = index.data(EntryRole)
    text = entry.display_name if entry else filled.text
    return rect.left() + margin + min(filled.fontMetrics.horizontalAdvance(text), max(0, rect.width() - 2 * margin))


def paint_style_option_match(painter, view, delegate, option, index) -> None:
    """Para los delegados que pintan con Qt: el nombre va donde el estilo dice."""
    if not view.find_text or getattr(delegate, "_is_editing", lambda _idx: False)(index):
        return
    filled = QStyleOptionViewItem(option)
    delegate.initStyleOption(filled, index)
    style = view.style()
    text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, filled, view)
    margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, filled, view) + 1
    paint_find_match(painter, view, filled, filled.text, text_rect, margin)


def paint_level(painter, view, rect: QRect, entry) -> None:
    """Fondo de los elementos de una carpeta desplegada. La sangría no cambia."""
    if view.level_colors and entry is not None and entry.depth > 0:
        painter.fillRect(rect, theme.level_color(view.pane_role, entry.depth))


def selection_color_for(role: str) -> QColor:
    t = theme.current()
    return QColor(t.sel_dest if role == "dest" else t.sel_other if role == "other" else t.sel_source)


def paint_full_name(painter: QPainter, view, box: QRect, name: str) -> None:
    """El nombre entero de un elemento seleccionado, sobre lo que haya a su derecha, con el color de la selección."""
    margin = view.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, view) + 1
    painter.fillRect(box, view.selection_color())
    painter.setPen(QColor(theme.current().sel_text))
    shown = view.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, box.width() - 2 * margin)  # al borde de la lista, sí se recorta
    painter.drawText(box.adjusted(margin, 0, -margin, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown)


def overflow_box(view, text: QRect, cell: QRect, name: str, metrics) -> QRect | None:
    """Lo que ocuparía el nombre entero si no cabe en `text`: desde donde empieza hasta donde acaba, sin pasar del borde de la lista."""
    margin = view.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, view) + 1
    width = metrics.horizontalAdvance(name)
    if width <= text.width() - 2 * margin:
        return None
    right = min(view.viewport().rect().right(), text.left() + width + 3 * margin)
    return QRect(text.left(), cell.top(), right - text.left() + 1, cell.height())


class CellDelegate(QStyledItemDelegate):
    """Columnas distintas del nombre: solo se marcan como seleccionadas con la selección de fila completa."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._selected_now = False

    def paint(self, painter, option, index) -> None:
        view = self.parent()
        paint_level(painter, view, option.rect, index.data(EntryRole))
        selected = bool(option.state & QStyle.StateFlag.State_Selected) and view.full_row
        if selected:
            painter.fillRect(option.rect, view.selection_color())
        if COLUMNS[index.column()][0] == "used":
            self._paint_usage(painter, option.rect, index.data(EntryRole))
            return
        plain = option.__class__(option)
        plain.state &= ~(QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected)
        self._selected_now = selected
        super().paint(painter, plain, index)
        self._selected_now = False

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        if self._selected_now:
            option.palette.setColor(QPalette.ColorRole.Text, QColor(theme.current().sel_text))

    @staticmethod
    def _paint_usage(painter, cell: QRect, entry) -> None:
        """Barra de ocupación de una unidad. Se vuelve roja con poco espacio libre."""
        fraction = entry.used_fraction if entry is not None else None
        if fraction is None:
            return
        t = theme.current()
        bar = cell.adjusted(4, 3, -6, -3)
        painter.fillRect(bar, QColor(t.border))
        painter.fillRect(bar.left(), bar.top(), int(bar.width() * fraction), bar.height(),
                         QColor(t.meter_low if fraction >= DISK_FULL else t.meter_ok))


class NameDelegate(QStyledItemDelegate):
    """Dibuja la sangría, la flecha de las carpetas desplegables y la selección en el nombre."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._selected_now = False
        self._editing_index = QPersistentModelIndex()

    def _is_editing(self, index: QModelIndex) -> bool:
        return self._editing_index.isValid() and self._editing_index == index

    def _offset(self, entry) -> int:
        return (entry.depth * INDENT if entry else 0) + CHEVRON

    def name_rect(self, cell: QRect, entry, metrics, checkable: bool) -> QRect:
        """Lo que ocupa el archivo en la fila: casilla, icono y nombre, no el resto de la columna."""
        left = cell.left() + self._offset(entry)
        icon_extra = self.parent().iconSize().width() - 16 if self.parent() is not None else 0  # NAME_PADDING cuenta con un icono de 16
        width = NAME_PADDING + icon_extra + (CHECKBOX_WIDTH if checkable else 0) + metrics.horizontalAdvance(entry.display_name)
        return QRect(left, cell.top(), min(width, cell.right() - left + 1), cell.height())

    def paint(self, painter, option, index) -> None:
        entry = index.data(EntryRole)
        if index.column() != 0 or entry is None:
            super().paint(painter, option, index)
            return
        if entry.is_group:
            self._paint_group(painter, option.rect, entry.name, option.font)
            return
        paint_level(painter, self.parent(), option.rect, entry)
        offset = self._offset(entry)
        model = index.model()
        if model.can_unfold(entry):
            name = "chevron-down" if model.is_expanded(entry.path) else "chevron-right"
            target = QRect(option.rect.left() + offset - CHEVRON + 1, option.rect.center().y() - 6, 12, 12)
            painter.drawPixmap(target, pixmap(name, 12))
        view = self.parent()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        area = option.rect if view.full_row else self.name_rect(option.rect, entry, option.fontMetrics, model.check_mode)
        if selected:
            painter.fillRect(area, view.selection_color())
        elif view.hover_row == index.row():
            painter.fillRect(area, QColor(theme.current().hover))
        marks = row_badges(index)
        shifted = option.__class__(option)
        shifted.rect = option.rect.adjusted(offset, 0, -inline_marks_width(marks, option.font), 0)  # el nombre se recorta antes que las marcas
        shifted.state &= ~(QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected)
        paint_name_background(painter, view, self, shifted, index, selected)
        self._selected_now = selected
        super().paint(painter, shifted, index)
        self._selected_now = False
        remember_badges(view, index, paint_inline_marks(painter, marks, option.font, text_end(view, self, shifted, index), option.rect) if marks else [])
        paint_style_option_match(painter, view, self, shifted, index)
        paint_select_marker(painter, view, index, self.icon_rect(view, shifted, index))

    def icon_rect(self, view, option, index) -> QRect:
        filled = QStyleOptionViewItem(option)
        self.initStyleOption(filled, index)
        return view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, filled, view)

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        if self._selected_now:
            option.palette.setColor(QPalette.ColorRole.Text, QColor(theme.current().sel_text))
        if self._is_editing(index):
            option.text = ""

    @staticmethod
    def _paint_group(painter, cell: QRect, title: str, font) -> None:
        """Título de un grupo: texto seguido de una línea hasta el final de la fila."""
        t = theme.current()
        painter.save()
        heading = QFont(font)
        heading.setPointSizeF(font.pointSizeF() + 1.5)
        painter.setFont(heading)
        painter.setPen(QColor(t.group_text))
        text_rect = cell.adjusted(8, 0, -8, 0)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        width = painter.fontMetrics().horizontalAdvance(title)
        painter.setPen(QColor(t.accent))
        y = cell.center().y()
        painter.drawLine(text_rect.left() + width + 8, y, cell.right() - 4, y)
        painter.restore()

    def editorEvent(self, event, model, option, index) -> bool:
        # Las casillas se dibujan desplazadas: el clic debe medirse en el mismo sitio.
        shifted = option.__class__(option)
        shifted.rect = option.rect.adjusted(self._offset(index.data(EntryRole)), 0, 0, 0)
        return super().editorEvent(event, model, shifted, index)

    def createEditor(self, parent, option, index):
        self._editing_index = QPersistentModelIndex(index)
        editor = super().createEditor(parent, option, index)
        if editor is not None:
            editor.destroyed.connect(self._editor_destroyed)
            editor.setPalette(QApplication.palette())  # la tabla tiene el color de selección transparente
        return editor

    def _editor_destroyed(self) -> None:
        self._editing_index = QPersistentModelIndex()

    def destroyEditor(self, editor, index) -> None:
        self._editing_index = QPersistentModelIndex()
        super().destroyEditor(editor, index)

    def setEditorData(self, editor, index) -> None:
        keep_typed_text(self, editor, index)

    def updateEditorGeometry(self, editor, option, index) -> None:
        super().updateEditorGeometry(editor, option, index)
        view = self.parent()
        shifted = QStyleOptionViewItem(option)
        self.initStyleOption(shifted, index)
        shifted.rect = option.rect.adjusted(self._offset(index.data(EntryRole)), 0, 0, 0)  # como se dibuja: tras la sangría y la flecha
        text = view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, shifted, view)
        place = editor.geometry()
        fit_name_editor(editor, text.left() - 3, place.top(), place.height())  # el texto del recuadro, donde estaba el nombre


class TileDelegate(QStyledItemDelegate):
    """Vista de mosaicos: icono grande con nombre, tipo y tamaño."""

    def _icon_size(self) -> int:
        view = self.parent()
        return view.iconSize().width() if view is not None else 48

    def sizeHint(self, option, index) -> QSize:
        size = self._icon_size()
        return QSize(214 + size, max(54, size + 6))

    def paint(self, painter, option, index) -> None:
        entry = index.data(EntryRole)
        if entry is None:
            return
        self.initStyleOption(option, index)
        style = option.widget.style() if option.widget else None
        if style:
            style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, option, painter, option.widget)
        icon_rect = self.icon_rect(option.rect, self._icon_size())
        option.icon.paint(painter, icon_rect)
        text_rect = option.rect.adjusted(icon_rect.width() + 10, 6, -4, -4)
        details = entry.type_label if entry.is_dir else f"{entry.type_label} · {format_size(entry.effective_size)}"
        painter.save()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        t = theme.current()
        own = index.data(Qt.ItemDataRole.ForegroundRole)  # el de su etiqueta o su tipo, o el atenuado de lo oculto
        painter.setPen(QColor(t.sel_text) if selected else QColor(own) if own is not None else QColor(t.dir_text if entry.is_dir else t.text))
        mode = option.widget.textElideMode() if option.widget is not None else Qt.TextElideMode.ElideMiddle
        painter.setFont(option.font)  # la del estilo propio, si tiene: negrita, cursiva, subrayado o tachado
        elided = QFontMetrics(option.font).elidedText(entry.display_name, mode, text_rect.width())
        background = index.data(StyleBackgroundRole)
        if background is not None and not selected:
            line = QFontMetrics(option.font).height()
            paint_pill(painter, background, text_rect.left(), text_rect.top() + line / 2, QFontMetrics(option.font).horizontalAdvance(elided), line + 2)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, elided)
        painter.setFont(option.widget.font() if option.widget is not None else QFont())
        painter.setPen(QColor(t.sel_text if selected else t.dim))
        painter.drawText(text_rect.adjusted(0, option.fontMetrics.height() + 2, 0, 0),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, details)
        painter.restore()
        name_line = QRect(text_rect.left(), text_rect.top(), text_rect.width(), option.fontMetrics.height())
        plain = QStyleOptionViewItem(option)
        plain.displayAlignment = Qt.AlignmentFlag.AlignLeft
        paint_find_match(painter, self.parent(), plain, entry.display_name, name_line, 0)
        paint_select_marker(painter, self.parent(), index, icon_rect)
        remember_badges(self.parent(), index, paint_generation_mark(painter, index, icon_rect))

    @staticmethod
    def icon_rect(cell: QRect, size: int = 48) -> QRect:
        return QRect(cell.left() + 4, cell.top() + max(4, (cell.height() - size) // 2), size, size)


_MAX_REMEMBERED_SIZES = 200_000


class ItemDelegate(QStyledItemDelegate):
    """Lista e iconos: el archivo ocupa su icono y su nombre, no toda la celda.
    En la lista, además, sangría y flecha de las carpetas desplegables, como en detalles."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._sizes: dict[tuple, QSize] = {}
        self._editing_index = QPersistentModelIndex()

    def _is_editing(self, index: QModelIndex) -> bool:
        return self._editing_index.isValid() and self._editing_index == index

    def createEditor(self, parent, option, index):
        self._editing_index = QPersistentModelIndex(index)
        editor = super().createEditor(parent, option, index)
        if editor is not None:
            editor.destroyed.connect(self._editor_destroyed)
        return editor

    def _editor_destroyed(self) -> None:
        self._editing_index = QPersistentModelIndex()

    def destroyEditor(self, editor, index) -> None:
        self._editing_index = QPersistentModelIndex()
        super().destroyEditor(editor, index)

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        if self._is_editing(index):
            option.text = ""

    def setEditorData(self, editor, index) -> None:
        keep_typed_text(self, editor, index)

    def updateEditorGeometry(self, editor, option, index) -> None:
        """En la lista y con iconos pequeños, el nombre va a la derecha del icono: se escribe ahí. Con el nombre debajo, como Qt lo pone."""
        super().updateEditorGeometry(editor, option, index)
        view = self.parent()
        if view.viewMode() != QListView.ViewMode.ListMode:
            return
        icon = self.icon_rect(QStyleOptionViewItem(option), index)
        fit_name_editor(editor, icon.right() + 3, option.rect.top(), option.rect.height())

    def _indent(self, index: QModelIndex) -> int:
        if not self.parent().list_mode:
            return 0
        entry = index.data(EntryRole)
        return (entry.depth * INDENT if entry else 0) + CHEVRON

    def sizeHint(self, option, index) -> QSize:
        """En la lista, Qt pregunta por todos los archivos cada vez que recoloca, también en las pestañas que no se ven, y al cambiar de tema lo hace muchas veces.
        Lo que mide depende solo de estos datos, así que basta con medir cada nombre una vez."""
        view = self.parent()
        if not view.list_mode:
            return super().sizeHint(option, index)
        entry = index.data(EntryRole)
        metrics = option.fontMetrics
        limit = view.name_limit * metrics.averageCharWidth() if view.name_limit and not view.name_width else 0
        marks = tuple(reserved_badges(index))
        icon_size = view.iconSize().width()
        key = (entry.display_name, entry.depth, index.model().check_mode, metrics.height(), metrics.averageCharWidth(), limit, view.name_width, marks, icon_size) if entry else None
        size = self._sizes.get(key) if key else None
        if size is None:
            adv = metrics.horizontalAdvance(entry.display_name) if entry else 0
            check_w = (CHECKBOX_WIDTH + 2) if index.model().check_mode else 0
            width = adv + 18 + icon_size + check_w
            if limit:
                # Un nombre larguísimo no ensancha toda su columna: se recorta por el medio, con «…», y entero se ve al pasar el ratón.
                deco_w = option.decorationSize.width() if option.decorationSize.isValid() else 16
                width = min(width, limit + deco_w + 12)
            size = QSize(width + self._indent(index) + inline_marks_width(marks, option.font), metrics.height() + 3 if icon_size <= 16 else max(metrics.height() + 3, icon_size + 4))  # sin zoom, tan justa como su texto
            if view.name_width:  # el ancho del nombre elegido a mano en detalles: el de cada columna, como mucho
                size.setWidth(min(size.width(), view.name_width))
            if key:
                if len(self._sizes) >= _MAX_REMEMBERED_SIZES:
                    self._sizes.clear()
                self._sizes[key] = size
        return size

    def content_rect(self, option: QStyleOptionViewItem, index: QModelIndex) -> QRect:
        view = self.parent()
        self.initStyleOption(option, index)
        option.rect = option.rect.adjusted(self._indent(index), 0, 0, 0)
        style = view.style()
        icon = style.subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, option, view)
        text = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, view)
        if option.decorationPosition == QStyleOptionViewItem.Position.Top:
            return icon.united(text)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, option, view) + 1
        entry = index.data(EntryRole)
        name = entry.display_name if entry else option.text
        width = min(option.fontMetrics.horizontalAdvance(name) + 2 * margin + 3, text.width())
        return QRect(option.rect.left(), option.rect.top(), text.left() - option.rect.left() + width, option.rect.height())

    def icon_rect(self, option: QStyleOptionViewItem, index: QModelIndex) -> QRect:
        view = self.parent()
        self.initStyleOption(option, index)
        option.rect = option.rect.adjusted(self._indent(index), 0, 0, 0)
        return view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, option, view)

    def paint(self, painter, option, index) -> None:
        view = self.parent()
        narrow = QStyleOptionViewItem(option)
        # Qt marca la celda entera bajo el ratón: solo debe resaltarse si está sobre el archivo.
        narrow.state &= ~QStyle.StateFlag.State_MouseOver
        if view.hover_row == index.row():
            narrow.state |= QStyle.StateFlag.State_MouseOver
        model = index.model()
        entry = index.data(EntryRole)
        if view.list_mode:
            paint_level(painter, view, option.rect, entry)
        if view.list_mode and entry is not None and model.can_unfold(entry):
            name = "chevron-down" if model.is_expanded(entry.path) else "chevron-right"
            left = option.rect.left() + entry.depth * INDENT + 1
            painter.drawPixmap(QRect(left, option.rect.center().y() - 6, 12, 12), pixmap(name, 12))
        in_rows = view.viewMode() != QListView.ViewMode.IconMode
        marks = row_badges(index)
        reserve = inline_marks_width(marks, option.font) if in_rows else 0
        room = QStyleOptionViewItem(option)
        room.rect = option.rect.adjusted(0, 0, -reserve, 0)  # el nombre se recorta antes que las marcas
        if not view.full_row and in_rows:
            narrow.rect = self.content_rect(QStyleOptionViewItem(room), index)
        elif view.full_row and view.list_mode:
            narrow.rect = room.rect.adjusted(self._indent(index), 0, 0, 0)
        paint_name_background(painter, view, self, narrow, index, bool(option.state & QStyle.StateFlag.State_Selected))
        super().paint(painter, narrow, index)
        paint_style_option_match(painter, view, self, narrow, index)
        if view.single_click and view.hover_row == index.row():
            paint_select_marker(painter, view, index, self.icon_rect(QStyleOptionViewItem(option), index))
        if marks and in_rows:
            remember_badges(view, index, paint_inline_marks(painter, marks, option.font, self.content_rect(QStyleOptionViewItem(room), index).right(), option.rect))
        elif not in_rows and marks:
            icon = self.icon_rect(QStyleOptionViewItem(option), index)
            remember_badges(view, index, paint_generation_mark(painter, index, _drawn_icon(index, icon)))
        else:
            remember_badges(view, index, [])  # ya no tiene marcas: que no quede la descripción de las que tuvo


def _drawn_icon(index: QModelIndex, area: QRect) -> QRect:
    """Lo que ocupa de verdad la miniatura dentro de su hueco: una foto apaisada no llega arriba del todo."""
    icon = index.data(Qt.ItemDataRole.DecorationRole)
    if not isinstance(icon, QIcon) or icon.isNull():
        return area
    size = icon.actualSize(area.size())
    return QRect(area.left() + (area.width() - size.width()) // 2, area.top() + (area.height() - size.height()) // 2, size.width(), size.height())


class _DropMixin:
    """Arrastrar y soltar entre carpetas, paneles y otras aplicaciones. Sobre el nombre de una carpeta va a ella;
    en otro sitio, a la carpeta del panel. En la misma unidad mueve y a otra copia; Mayús obliga a mover y Ctrl a copiar."""

    drop_handler = None
    find_text = ""  # lo que se está buscando, en minúsculas: se resalta en los nombres

    def _setup_drag(self) -> None:
        # QListView lo desactiva cada vez que cambia de modo o de movimiento: hay que repetirlo después.
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self._decider = DropDecider()

    def startDrag(self, _actions) -> None:
        indexes = self.selectedIndexes()
        if indexes:
            start_drag(self, self.model().mimeData(indexes), indexes[0].data(Qt.ItemDataRole.DecorationRole) or QIcon())

    def content_offset(self) -> QPoint:
        return QPoint(self.horizontalOffset(), self.verticalOffset())

    def _drop_target_at(self, position: QPoint):
        """El elemento bajo ese punto: una carpeta o un archivo ejecutable."""
        index = self.name_index_at(position)
        entry = index.data(EntryRole) if index.isValid() else None
        return (index, entry) if entry is not None and (entry.is_dir or fsops.is_executable_target(entry.path)) else (QModelIndex(), None)

    _drop_folder_at = _drop_target_at

    def _drop_destination(self, entry) -> str:
        return entry.path if entry is not None else self.model().path

    def dragEnterEvent(self, event) -> None:
        if self._decider.enter(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if not self._decider.paths:
            self._decider.begin(event)
        index, entry = self._drop_target_at(event.position().toPoint())
        self.set_hover_row(index.row() if index.isValid() else -1)
        show_operation(event, self._decider.operation(event, self._drop_destination(entry)))

    def dragLeaveEvent(self, event) -> None:
        self.set_hover_row(-1)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.set_hover_row(-1)
        self._decider.begin(event)
        _index, entry = self._drop_target_at(event.position().toPoint())
        operation = self._decider.operation(event, self._drop_destination(entry))
        ask = self._decider.take_right_button()
        if operation is None or not self.drop_handler:
            event.ignore()
            return
        accept_drop(event)
        paths, target = self._decider.paths, entry.path if entry is not None else None
        # Después de contestar: la copia puede preguntar qué hacer con lo que ya existe, y mientras tanto
        # el programa desde el que se arrastra seguiría bloqueado.
        QTimer.singleShot(0, lambda: self.drop_handler(paths, target, operation == "move", ask))


def zoom_wheel(view, event) -> bool:
    """Ctrl + rueda: amplía o reduce los iconos de la vista del panel (ver `zoom.wheel_step`). Devuelve si lo ha atendido."""
    step = wheel_step(view, event)
    if step is None:
        return False
    parent = view.parent()
    while step and parent is not None and not hasattr(parent, "commandRequested"):
        parent = parent.parent()
    if step and parent is not None:
        parent.commandRequested.emit(parent, "Set ZOOM=In" if step > 0 else "Set ZOOM=Out")
    return True


class DetailsView(_DropMixin, QTableView):
    def wheelEvent(self, event) -> None:
        """Ctrl + rueda del ratón: amplía o reduce los iconos, y las filas con ellos."""
        if not zoom_wheel(self, event):
            super().wheelEvent(event)

    def set_icon_size(self, size: int) -> None:
        self.setIconSize(QSize(size, size))
        self.verticalHeader().setDefaultSectionSize(max(self.fontMetrics().height() + 5, size + 4))

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.hover_row = -1
        self.full_row = False
        self.single_click = False
        self.level_colors = True
        self.pane_role = "single"
        self._name_delegate = NameDelegate(self)
        self.setItemDelegate(CellDelegate(self))
        # QTableView rellena la fila seleccionada con este color antes de llamar a los delegados,
        # que son los que dibujan la selección. La hoja de estilos no llega a ese relleno.
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Highlight, QColor(0, 0, 0, 0))
        self.setPalette(palette)
        self._setup_drag()
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setSortingEnabled(True)
        self.setIconSize(QSize(16, 16))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setItemDelegateForColumn(0, self._name_delegate)
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 5)
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setStretchLastSection(False)
        header.setSectionsMovable(True)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def name_rect(self, index: QModelIndex) -> QRect:
        name_index = index.siblingAtColumn(0)
        return self._name_delegate.name_rect(self.visualRect(name_index), name_index.data(EntryRole), self.fontMetrics(),
                                             self.model().check_mode)

    def marker_at(self, index: QModelIndex, position: QPoint) -> bool:
        """Si ese punto cae en la marca para seleccionar ese archivo."""
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        name_index = index.siblingAtColumn(0)
        option.rect = self.visualRect(name_index).adjusted(self._name_delegate._offset(name_index.data(EntryRole)), 0, 0, 0)
        return marker_rect(self._name_delegate.icon_rect(self, option, name_index)).contains(position)

    def selection_color(self) -> QColor:
        return selection_color_for(self.pane_role)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        self._paint_full_names()

    def full_name_box(self, row: int) -> QRect | None:
        """Donde va el nombre entero de una fila que no cabe en su columna: desde donde empieza, por encima de las columnas
        de al lado, hasta el borde de la lista. None si cabe, o si el nombre no se ve."""
        model = self.model()
        entry = model.entry(row) if model is not None else None
        index = model.index(row, 0) if entry is not None else QModelIndex()
        cell = self.visualRect(index)
        if entry is None or entry.is_group or not cell.isValid() or self.isColumnHidden(0):
            return None
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = cell.adjusted(self._name_delegate._offset(entry), 0, -inline_marks_width(row_badges(index), option.font), 0)
        self._name_delegate.initStyleOption(option, index)
        text = self.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, self)
        return overflow_box(self, text, cell, entry.display_name, option.fontMetrics)

    def _paint_full_names(self) -> None:
        """Como en otros exploradores: el nombre seleccionado que no cabe se ve entero, aunque tape las columnas siguientes."""
        selection, model = self.selectionModel(), self.model()
        if selection is None or model is None or not selection.hasSelection():
            return
        area = self.viewport().rect()
        first, last = self.rowAt(area.top()), self.rowAt(area.bottom())
        if first < 0:
            return
        last = model.rowCount() - 1 if last < 0 else last
        editing = self.state() == QAbstractItemView.State.EditingState
        painter = None
        for row in range(first, last + 1):
            if not selection.isRowSelected(row, QModelIndex()) or (editing and self.currentIndex().row() == row):
                continue
            box = self.full_name_box(row)
            if box is None:
                continue
            if painter is None:
                painter = QPainter(self.viewport())
                painter.setFont(self.font())
            paint_full_name(painter, self, box, model.entry(row).display_name)
        if painter is not None:
            painter.end()

    def name_index_at(self, position: QPoint) -> QModelIndex:
        """Índice del archivo bajo ese punto. Sin selección de fila completa, solo cuenta su nombre."""
        index = self.indexAt(position)
        if not index.isValid() or self.model().entry(index.row()) is None:
            return QModelIndex()
        if self.full_row:
            return index.siblingAtColumn(0)
        if index.column() == 0 and self.name_rect(index).contains(position):
            return index
        return QModelIndex()

    def rows_touching(self, rect: QRect) -> list[int]:
        """Filas que toca un rectángulo, en coordenadas de la lista: puede salirse por arriba o por abajo. Sin selección de fila completa, solo cuenta el nombre."""
        model, header = self.model(), self.verticalHeader()
        count = model.rowCount()
        if not count:
            return []
        first, last = header.logicalIndexAt(rect.top()), header.logicalIndexAt(rect.bottom())
        if first < 0:
            first = 0 if rect.top() < header.sectionViewportPosition(0) else count
        if last < 0:
            last = -1 if rect.bottom() < header.sectionViewportPosition(0) else count - 1
        return [row for row in range(first, last + 1)
                if model.entry(row) is not None and (self.full_row or self.name_rect(model.index(row, 0)).intersects(rect))]

    def lasso_rows(self):
        """Devuelve la función que dice qué filas toca un rectángulo, dado respecto al contenido de la lista."""
        return lambda rect: self.rows_touching(rect.translated(-self.content_offset()))

    def set_hover_row(self, row: int) -> None:
        if row == self.hover_row:
            return
        previous, self.hover_row = self.hover_row, row
        for changed in (previous, row):
            if changed >= 0:
                self.viewport().update(self.visualRect(self.model().index(changed, 0)))


class ItemsView(_DropMixin, QListView):
    """Lista, iconos, mosaicos, miniaturas y tira de fotogramas: la misma vista configurada."""

    MODES = {
        # modo: (iconos en cuadrícula, tamaño icono, celda, con saltos de línea, flujo horizontal)
        "list": (False, 16, None, True, False),
        "smallicons": (False, 16, (210, 22), True, True),
        "largeicons": (True, 48, (104, 88), True, True),
        "tiles": (False, 48, (270, 58), True, True),
        "thumbnails": (True, 128, (148, 172), True, True),
        "filmstrip": (True, 96, (118, 134), False, True),
    }

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self._setup_drag()
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.full_row = False
        self.single_click = False
        self.name_limit = 0  # en la lista, el ancho máximo de una columna, en caracteres; 0 sin límite
        self.name_width = 0  # en píxeles: el de la columna del nombre en detalles, si se eligió a mano. Manda sobre el anterior
        self.thumb_size = 128
        self.zoom: dict[str, int] = {}  # el tamaño de los iconos de cada vista que no es el de serie (core/view_zoom.py)
        self.zoom_font = False  # la letra crece con los iconos
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)  # se ven el principio y la extensión
        self.level_colors = True
        self.pane_role = "single"
        self.list_mode = False
        self.hover_row = -1
        self._marks_timer = QTimer(self, singleShot=True, interval=MARKS_LAYOUT_MS)
        self._marks_timer.timeout.connect(self._relayout_for_marks)
        self._tile = TileDelegate(self)
        self._plain = ItemDelegate(self)
        self.configure("thumbnails")

    def configure(self, mode: str) -> None:
        self.current_mode = mode
        grid, icon, cell, wrap, horizontal = self.MODES[mode]
        if mode == "thumbnails":
            icon, cell = self.thumb_size, (self.thumb_size + 20, self.thumb_size + 44)
        elif mode in view_zoom.LEVELS:
            icon, cell = self.zoomed(mode, icon, cell)
        self.setFont(zoomed_font(view_zoom.font_steps(self.zoom, mode) if self.zoom_font else 0))
        self.list_mode = mode == "list"
        # Con carpetas desplegadas cada fila mide distinto; en lista, además, por su nombre.
        self.setUniformItemSizes(not self.list_mode)
        # Medir cada fila lleva tiempo: en carpetas enormes, por lotes para no bloquear la ventana.
        self.setLayoutMode(QListView.LayoutMode.Batched if self.list_mode else QListView.LayoutMode.SinglePass)
        self.setBatchSize(2000)
        self.setViewMode(QListView.ViewMode.IconMode if grid else QListView.ViewMode.ListMode)
        self.setMovement(QListView.Movement.Static)
        self._setup_drag()
        self.setFlow(QListView.Flow.LeftToRight if horizontal else QListView.Flow.TopToBottom)
        self.setWrapping(wrap)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setIconSize(QSize(icon, icon))
        self.setGridSize(QSize(*cell) if cell else QSize())
        self.setWordWrap(grid)
        self.setItemDelegate(self._tile if mode == "tiles" else self._plain)

    def zoomed(self, mode: str, icon: int, cell):
        """El icono y la celda de esa vista con el zoom elegido: la celda crece con el icono."""
        size = view_zoom.size_for(self.zoom, mode)
        extra = size - icon
        if mode == "smallicons":
            cell = (cell[0] + 2 * extra, max(cell[1], size + 6))
        elif mode == "largeicons":
            cell = (max(cell[0], size + 56), cell[1] + extra)
        elif mode == "tiles":
            cell = (cell[0] + extra, max(cell[1], size + 10))
        return size, cell

    def dataChanged(self, top_left, bottom_right, roles=()) -> None:
        super().dataChanged(top_left, bottom_right, roles)
        # Las de git ensanchan el nombre: su columna debe medirse de nuevo. Las de IA ya tenían su sitio.
        if self.list_mode and GitRole in roles and not self._marks_timer.isActive():
            self._marks_timer.start()

    def _relayout_for_marks(self) -> None:
        if self.list_mode:
            if self.horizontalScrollBar().isSliderDown() or self.verticalScrollBar().isSliderDown():
                self._marks_timer.start()
                return
            self.doItemsLayout()

    def doItemsLayout(self) -> None:
        """En la lista desplazada, de una vez y en la misma columna. Por lotes, mientras se coloca, la barra mide menos y Qt recorta su
        posición, que luego no recupera: la vista volvería hacia el principio. Al principio no hay nada que mover: por lotes, sin bloquear."""
        bar = self.horizontalScrollBar()
        value = bar.value()
        model = self.model()
        if (not self.list_mode or not value or model is None or model.rowCount() > SINGLE_PASS_ROWS
                or self.layoutMode() == QListView.LayoutMode.SinglePass):
            super().doItemsLayout()
            return
        self.setLayoutMode(QListView.LayoutMode.SinglePass)
        try:
            super().doItemsLayout()
        finally:
            self.setLayoutMode(QListView.LayoutMode.Batched)
        bar.setValue(value)

    def finish_layout(self) -> None:
        """Coloca ya todos los elementos, sin esperar a los lotes."""
        if self.list_mode:
            self.setLayoutMode(QListView.LayoutMode.SinglePass)
            self.doItemsLayout()
            self.setLayoutMode(QListView.LayoutMode.Batched)
        else:
            self.doItemsLayout()

    def scrollTo(self, index: QModelIndex, hint=QAbstractItemView.ScrollHint.EnsureVisible) -> None:
        if self.list_mode and index.isValid() and not self.visualRect(index).isValid():
            self.finish_layout()  # ese archivo aún no tiene posición: sin ella no habría adónde ir
        # En la lista, cada archivo ocupa para Qt el ancho del nombre más largo de su columna: para «que se vea», desplazaría
        # hasta mostrar la columna entera aunque el nombre ya estuviera a la vista. Basta con que se vea el nombre.
        if hint == QAbstractItemView.ScrollHint.EnsureVisible and index.isValid() and self.viewport().rect().contains(self.name_rect(index)):
            return
        super().scrollTo(index, hint)

    def set_hover_row(self, row: int) -> None:
        if row == self.hover_row:
            return
        previous, self.hover_row = self.hover_row, row
        for changed in (previous, row):
            if changed >= 0:
                self.viewport().update(self.visualRect(self.model().index(changed, 0)))

    def selection_color(self) -> QColor:
        return selection_color_for(self.pane_role)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.list_mode:
            self._paint_full_names()

    def selectionChanged(self, selected, deselected) -> None:
        super().selectionChanged(selected, deselected)
        if self.list_mode:
            # Qt solo vuelve a pintar la celda del archivo: el nombre entero llega más allá, y al quitar la selección (o al
            # seleccionar otro más, que lo deja cortado) tiene que volver a verse lo que tapaba.
            self.viewport().update()

    def full_name_box(self, index: QModelIndex) -> QRect | None:
        """En la lista: donde va el nombre entero de un archivo que no cabe en su columna, o None si cabe."""
        entry = index.data(EntryRole) if index.isValid() else None
        cell = self.visualRect(index)
        if entry is None or entry.is_group or not cell.isValid() or self.itemDelegate() is not self._plain:
            return None
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = cell.adjusted(0, 0, -inline_marks_width(row_badges(index), option.font), 0)
        self._plain.initStyleOption(option, index)
        option.rect = option.rect.adjusted(self._plain._indent(index), 0, 0, 0)
        text = self.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, self)
        return overflow_box(self, text, cell, entry.display_name, option.fontMetrics)

    def _paint_full_names(self) -> None:
        """Como en detalles: el nombre seleccionado que no cabe se ve entero, aunque tape la columna de al lado. Solo con uno
        seleccionado: con varios, los nombres enteros se montarían unos sobre otros (como en otros exploradores, se ven cortados)."""
        selection = self.selectionModel()
        if selection is None or not selection.hasSelection():
            return
        if len([index for index in selection.selectedIndexes() if index.column() == 0]) != 1:
            return
        area = self.viewport().rect()
        editing = self.state() == QAbstractItemView.State.EditingState
        painter = None
        for index in selection.selectedIndexes():
            if index.column() != 0 or (editing and index == self.currentIndex()) or not self.visualRect(index).intersects(area):
                continue
            box = self.full_name_box(index)
            if box is None:
                continue
            if painter is None:
                painter = QPainter(self.viewport())
                painter.setFont(self.font())
            paint_full_name(painter, self, box, index.data(EntryRole).display_name)
        if painter is not None:
            painter.end()

    def name_rect(self, index: QModelIndex) -> QRect:
        if self.itemDelegate() is not self._plain:
            return self.visualRect(index)
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = self.visualRect(index)
        return self._plain.content_rect(option, index)

    def marker_at(self, index: QModelIndex, position: QPoint) -> bool:
        if self.itemDelegate() is self._tile:
            icon = TileDelegate.icon_rect(self.visualRect(index), self.iconSize().width())
        else:
            option = QStyleOptionViewItem()
            self.initViewItemOption(option)
            option.rect = self.visualRect(index)
            icon = self._plain.icon_rect(option, index)
        return marker_rect(icon).contains(position)

    def lasso_rows(self):
        """Devuelve la función que dice qué elementos toca un rectángulo, dado respecto al contenido de la lista. Solo cuenta lo que ocupan, no el hueco de su celda.
        Preguntar dónde está un elemento mide su texto, y hacerlo con todos en cada movimiento se notaría: se mide una vez y luego solo se compara."""
        model = self.model()
        offset = self.content_offset()
        boxes = []
        for row in range(model.rowCount()):
            if model.entry(row) is not None:
                index = model.index(row, 0)
                box = (self.visualRect(index) if self.full_row else self.name_rect(index)).translated(offset)
                boxes.append((row, box.left(), box.top(), box.right(), box.bottom()))

        def touching(rect: QRect) -> list[int]:
            left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
            return [row for row, x1, y1, x2, y2 in boxes if x1 <= right and left <= x2 and y1 <= bottom and top <= y2]

        return touching

    def name_index_at(self, position: QPoint) -> QModelIndex:
        """Índice del archivo bajo ese punto: solo cuenta lo que ocupa, no el hueco de su celda."""
        index = self.indexAt(position)
        if not index.isValid() or self.model().entry(index.row()) is None:
            return QModelIndex()
        return index if self.full_row or self.name_rect(index).contains(position) else QModelIndex()

    def wheelEvent(self, event) -> None:
        """Ctrl + rueda del ratón: amplía o reduce los iconos (en miniaturas, entre los tamaños de las miniaturas)."""
        if not zoom_wheel(self, event):
            super().wheelEvent(event)


def path_crumbs(path: str) -> list[tuple[str, str]]:
    """Tramos de la barra de ruta como (etiqueta, destino). En Windows empiezan por «Este equipo»."""
    if is_results(path):
        return [(results_name(path), path)]
    if remote.is_remote(path):
        return remote.crumbs(path)
    crumbs = [(COMPUTER_LABEL, COMPUTER_PATH)] if has_computer_view() else []
    if not path or path == COMPUTER_PATH:
        return crumbs
    accumulated = None
    for part in PurePath(path).parts:
        accumulated = PurePath(part) if accumulated is None else accumulated / part
        crumbs.append((part.rstrip("\\/") or part, str(accumulated)))  # la raíz de Linux es solo "/"
    return crumbs


class Breadcrumb(QFrame):
    """Ruta en botones; un clic en el espacio libre permite escribirla."""

    pathEntered = Signal(str)
    fieldShown = Signal(bool)  # la ruta está como texto, para escribirla o junto a la lista de carpetas
    elidedChanged = Signal(bool)  # si hay tramos ocultos que no caben en la barra

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("crumbFrame")
        self._path = ""
        self._crumbs: list[tuple[str, str]] = []
        self._is_elided = False
        self._eliding = False
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(1, 0, 1, 0)
        self._bar = QWidget()
        self._row = QHBoxLayout(self._bar)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(0)

        # Desplegable con los tramos de la ruta que no caben y los lugares del sistema.
        # Con padre desde el principio: sin él, mostrarlo lo abriría un instante como ventana suelta.
        self._overflow_button = QToolButton(self._bar)
        self._overflow_button.setObjectName("crumbOverflow")
        self._overflow_button.setAutoRaise(True)
        self._overflow_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._overflow_button.setToolTip(tr("Ubicaciones superiores y del sistema"))
        self._overflow_menu = QMenu(self._overflow_button)
        self._overflow_menu.aboutToShow.connect(self._fill_overflow_menu)
        self._overflow_button.setMenu(self._overflow_menu)
        self._apply_overflow_icon()
        self._row.addWidget(self._overflow_button)

        self._edit = QLineEdit()
        self._edit.returnPressed.connect(self._commit)
        self._edit.installEventFilter(self)
        self._stack.addWidget(self._bar)
        self._stack.addWidget(self._edit)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # Mínimo explícito: si no, una ruta larga impone su ancho a toda la ventana en vez de recortarse.
        self.setMinimumWidth(60)
        self._buttons: list[QToolButton] = []
        self._arrows: dict[QToolButton, QToolButton] = {}
        self.folder_menus = False
        self.favorites_supplier = None

    def _apply_overflow_icon(self) -> None:
        color = getattr(self, "_arrow_color", None) or theme.current().text
        self._overflow_button.setIcon(themed("folder-dropdown", color))
        self._overflow_button.setIconSize(QSize(16, 16))

    def apply_icons(self, arrow_color: str | None = None) -> None:
        if arrow_color is None:
            view = self.parent()
            while view and not hasattr(view, "crumb_strip"):
                view = view.parent()
            if view:
                current, role = theme.current(), view.property("role")
                arrow_color = current.icon if view.crumb_strip.property("fieldShown") else theme.crumb_text_color(current, role)
            else:
                arrow_color = theme.current().text
        self._arrow_color = arrow_color
        self._apply_overflow_icon()

    @property
    def is_elided(self) -> bool:
        return self._is_elided

    def _fill_overflow_menu(self) -> None:
        menu = self._overflow_menu
        menu.clear()

        first_visible = next((i for i, b in enumerate(self._buttons) if not b.isHidden()), len(self._buttons))
        hidden_crumbs = self._crumbs[:first_visible]

        desktop_path = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
        desktop_added = False

        # 1. Tramos de la ruta ocultos (con Escritorio arriba si en Windows se ocultó "Este equipo")
        if has_computer_view() and desktop_path and os.path.isdir(desktop_path):
            if any(target == COMPUTER_PATH for _, target in hidden_crumbs):
                action = menu.addAction(folder_icon(desktop_path), tr("Escritorio"))
                action.triggered.connect(lambda _=False, p=desktop_path: self.pathEntered.emit(p))
                desktop_added = True

        for label, target in hidden_crumbs:
            if target == desktop_path:
                desktop_added = True
            action = menu.addAction(folder_icon(target), label)
            action.triggered.connect(lambda _=False, p=target: self.pathEntered.emit(p))

        menu.addSeparator()

        # 2. Lugares del sistema
        home_path = home_dir()
        if home_path:
            act_home = menu.addAction(themed("home"), tr("Inicio") if has_computer_view() else tr("Carpeta personal"))
            act_home.triggered.connect(lambda _=False, p=home_path: self.pathEntered.emit(p))
            if os.path.normcase(self._path) == os.path.normcase(home_path):
                f = act_home.font()
                f.setBold(True)
                act_home.setFont(f)

        computer_target = COMPUTER_PATH if has_computer_view() else "/"
        computer_label = COMPUTER_LABEL if has_computer_view() else tr("Sistema de archivos")
        act_comp = menu.addAction(folder_icon(computer_target), computer_label)
        act_comp.triggered.connect(lambda _=False, p=computer_target: self.pathEntered.emit(p))
        if self._path == computer_target or (has_computer_view() and self._path.startswith("\\\\")):
            f = act_comp.font()
            f.setBold(True)
            act_comp.setFont(f)

        if desktop_path and os.path.isdir(desktop_path) and not desktop_added:
            act_desk = menu.addAction(folder_icon(desktop_path), tr("Escritorio"))
            act_desk.triggered.connect(lambda _=False, p=desktop_path: self.pathEntered.emit(p))
            if os.path.normcase(self._path) == os.path.normcase(desktop_path):
                f = act_desk.font()
                f.setBold(True)
                act_desk.setFont(f)

        if sys.platform == "win32":
            act_trash = menu.addAction(themed("delete"), tr("Papelera de reciclaje"))
            act_trash.triggered.connect(lambda _=False: os.startfile("shell:RecycleBinFolder") if hasattr(os, "startfile") else None)
        else:
            trash_path = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "Trash", "files")
            if os.path.isdir(trash_path):
                act_trash = menu.addAction(themed("delete"), tr("Papelera de reciclaje"))
                act_trash.triggered.connect(lambda _=False, p=trash_path: self.pathEntered.emit(p))

        menu.addSeparator()

        # 3. Unidades del equipo
        drives = list_drives(with_details=False) if has_computer_view() else []  # las unidades solo existen en Windows
        for drive in drives:
            act_drive = menu.addAction(folder_icon(drive.path), drive.name)
            act_drive.triggered.connect(lambda _=False, p=drive.path: self.pathEntered.emit(p))
            if self._path.casefold().startswith(drive.path.casefold()):
                f = act_drive.font()
                f.setBold(True)
                act_drive.setFont(f)

        # Carpetas de usuario estándar
        for name, loc in (
            (tr("Descargas"), QStandardPaths.StandardLocation.DownloadLocation),
            (tr("Documentos"), QStandardPaths.StandardLocation.DocumentsLocation),
            (tr("Imágenes"), QStandardPaths.StandardLocation.PicturesLocation),
            (tr("Música"), QStandardPaths.StandardLocation.MusicLocation),
            (tr("Vídeos"), QStandardPaths.StandardLocation.MoviesLocation),
        ):
            p = QStandardPaths.writableLocation(loc)
            if p and os.path.isdir(p) and p != desktop_path and p != home_path:
                act_loc = menu.addAction(folder_icon(p), name)
                act_loc.triggered.connect(lambda _=False, target=p: self.pathEntered.emit(target))

        # Favoritos si están disponibles
        if callable(self.favorites_supplier):
            try:
                favs = self.favorites_supplier()
                if favs:
                    menu.addSeparator()
                    for item in favs:
                        if isinstance(item, dict) and item.get("path") and not item.get("separator"):
                            p = item["path"]
                            if os.path.exists(p) or p == COMPUTER_PATH:
                                act_fav = menu.addAction(folder_icon(p), item.get("label") or os.path.basename(p))
                                act_fav.triggered.connect(lambda _=False, target=p: self.pathEntered.emit(target))
            except Exception:
                pass

    def set_folder_menus(self, enabled: bool) -> None:
        """Si el › de cada tramo es un botón que despliega sus subcarpetas, o solo una separación."""
        if enabled != self.folder_menus:
            self.folder_menus = enabled
            if self._path:
                self.set_path(self._path)

    def _folder_arrow(self, folder: str, inside: str) -> QToolButton:
        arrow = QToolButton()
        arrow.setObjectName("crumbArrow")
        arrow.setAutoRaise(True)
        arrow.setText(ARROW_CLOSED)
        arrow.setToolTip(tr("Subcarpetas"))
        arrow.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(arrow)
        menu.aboutToShow.connect(lambda: self._fill_folder_menu(menu, folder, inside))
        menu.aboutToShow.connect(lambda: arrow.setText(ARROW_OPEN))
        menu.aboutToHide.connect(lambda: arrow.setText(ARROW_CLOSED))
        arrow.setMenu(menu)
        return arrow

    def _fill_folder_menu(self, menu: QMenu, folder: str, inside: str) -> None:
        """Las subcarpetas de ese tramo. La que forma parte de la ruta, en negrita."""
        menu.clear()
        try:
            folders = [entry for entry in sort_entries(list_dir(folder)) if entry.is_dir]
        except OSError as exc:
            menu.addAction(str(exc)).setEnabled(False)
            return
        if not folders:
            menu.addAction(tr("Sin subcarpetas")).setEnabled(False)
        for entry in folders:
            action = menu.addAction(folder_icon(entry.path) if entry.is_drive else themed("folder"), entry.display_name)
            action.triggered.connect(lambda _=False, target=entry.path: self.pathEntered.emit(target))
            if os.path.normcase(entry.path) == os.path.normcase(inside):
                font = action.font()
                font.setBold(True)
                action.setFont(font)

    def set_path(self, path: str) -> None:
        self._path = path
        self._crumbs = crumbs = path_crumbs(path)
        self._edit.setText(location_label(path))
        self.show_buttons()
        for btn in self._buttons:
            btn.hide()
            btn.deleteLater()
        for arrow in self._arrows.values():
            arrow.hide()
            arrow.deleteLater()
        self._buttons = []
        self._arrows = {}
        while self._row.count() > 1:
            item = self._row.takeAt(1)
            w = item.widget()
            if w and w is not self._overflow_button:
                w.hide()
                w.deleteLater()
        for position, (label, target) in enumerate(crumbs):
            last = position == len(crumbs) - 1
            button = QToolButton()
            button.setObjectName("crumb")
            button.setAutoRaise(True)
            button.setText(label if last or self.folder_menus else f"{label} ›")
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.clicked.connect(lambda _=False, t=target: self.pathEntered.emit(t))
            self._row.addWidget(button)
            self._buttons.append(button)
            if self.folder_menus and not remote.is_remote(path):  # las de un servidor habría que pedirlas por la red a cada paso
                self._arrows[button] = self._folder_arrow(target, "" if last else crumbs[position + 1][1])
                self._row.addWidget(self._arrows[button])
        self._row.addStretch(1)
        self._elide()

    def show_field(self) -> None:
        self._stack.setCurrentWidget(self._edit)
        self._edit.setText(location_label(self._path))
        self.fieldShown.emit(True)

    def show_buttons(self) -> None:
        self._stack.setCurrentWidget(self._bar)
        self.fieldShown.emit(False)

    def begin_edit(self) -> None:
        self.show_field()
        self._edit.selectAll()
        self._edit.setFocus()

    def is_editing(self) -> bool:
        return self._stack.currentWidget() is self._edit

    def _commit(self) -> None:
        text = self._edit.text().strip().strip('"')
        self.show_buttons()
        if has_computer_view() and text.casefold() == COMPUTER_LABEL.casefold():
            self.pathEntered.emit(COMPUTER_PATH)
        elif text:
            self.pathEntered.emit(os.path.expanduser(text))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.begin_edit()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._edit:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.show_buttons()
                return True
            if event.type() == QEvent.Type.FocusOut:
                self.show_buttons()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        """Ajusta los tramos visibles al espacio disponible. El desplegable [📁 ▼] se muestra siempre."""
        if self._eliding:
            return
        self._eliding = True
        try:
            self._overflow_button.show()
            if not self._buttons:
                if self._is_elided:
                    self._is_elided = False
                    self.elidedChanged.emit(False)
                return

            overflow_width = self._overflow_button.sizeHint().width() + self._row.spacing()
            available = self.width() - 8 - overflow_width
            used = 0
            elided = False
            for idx in range(len(self._buttons) - 1, -1, -1):
                btn = self._buttons[idx]
                arrow = self._arrows.get(btn)
                w = btn.sizeHint().width() + (arrow.sizeHint().width() if arrow else 0)
                used += w
                shown = used <= available or idx == len(self._buttons) - 1
                btn.setVisible(shown)
                if arrow:
                    arrow.setVisible(shown)
                if not shown:
                    elided = True

            if self._is_elided != elided:
                self._is_elided = elided
                self.elidedChanged.emit(elided)
        finally:
            self._eliding = False


class FindBar(QFrame):
    """Aparece al escribir en la lista: busca en los nombres de la carpeta y resalta lo que coincide, sin ocultar nada."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("findBar")
        self.edit = QLineEdit()
        self.count = QLabel()
        self.count.setObjectName("findCount")
        self.pin = QToolButton()
        self.pin.setCheckable(True)
        self.pin.setAutoRaise(True)
        self.pin.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # pulsarlo no debe parecer que se ha salido de la búsqueda
        self.pin.setToolTip(tr("Mantener abierta la búsqueda"))
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 2, 4, 2)
        row.setSpacing(6)
        row.addWidget(QLabel(tr("Buscar:")))
        row.addWidget(self.edit, 1)
        row.addWidget(self.count)
        row.addWidget(self.pin)
        self.apply_icons()

    def apply_icons(self) -> None:
        self.pin.setIcon(themed("pin"))


class FolderList(QObject):
    """Muestra un menú de carpetas como una lista desplegable: justo debajo de la ruta, con su mismo ancho y marcando la carpeta actual."""

    MIN_WIDTH = 260  # con un panel estrecho, la lista debe seguir dejando leer las rutas

    def __init__(self, menu: QMenu, anchor: QWidget, breadcrumb: Breadcrumb, current_path) -> None:
        super().__init__(menu)
        self.menu, self.anchor, self.breadcrumb, self.current_path = menu, anchor, breadcrumb, current_path
        menu.setObjectName("folderList")
        menu.setToolTipsVisible(True)
        menu.aboutToShow.connect(self._showing)
        menu.aboutToHide.connect(breadcrumb.show_buttons)
        menu.installEventFilter(self)

    def _showing(self) -> None:
        width = max(self.anchor.width(), self.MIN_WIDTH)
        self.menu.setFixedWidth(width)
        room = width - 2 * self.menu.style().pixelMetric(QStyle.PixelMetric.PM_SmallIconSize) - 16
        metrics = self.menu.fontMetrics()
        for action in self.menu.actions():
            path = action.data()
            if path:
                action.setToolTip(location_label(path))
                action.setText(metrics.elidedText(location_label(path), Qt.TextElideMode.ElideMiddle, room))
        self.breadcrumb.show_field()

    def _place(self) -> None:
        screen = self.anchor.screen().availableGeometry()
        corner = self.anchor.mapToGlobal(QPoint(0, self.anchor.height()))
        x = max(screen.left(), min(corner.x(), screen.right() + 1 - self.menu.width()))
        y = corner.y()
        if y + self.menu.height() > screen.bottom() + 1:  # si no cabe debajo, encima, como cualquier lista desplegable
            y = max(screen.top(), self.anchor.mapToGlobal(QPoint(0, 0)).y() - self.menu.height())
        self.menu.move(x, y)
        current = self.current_path()
        for action in self.menu.actions():
            if action.data() == current:
                self.menu.setActiveAction(action)
                break

    def eventFilter(self, watched, event) -> bool:
        if watched is self.menu and event.type() == QEvent.Type.Show:
            self._place()
        return False


class PaneBar(QFrame):
    """La línea interior del contorno se pinta aquí y no en la hoja de estilos: así la ruta, que va encima, la cubre con la suya."""

    role = "single"

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(QColor(theme.pane_ring(theme.current(), self.role)))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))


SELECT_EVERY_MS = 30
PATH_TOOLS = {"menu-arrow", "copypath"}
GIT_BRANCH_MAX_WIDTH = 140
ARROW_CLOSED = "›"
ARROW_OPEN = "˅"
FIND_PAGE = 10


LASSO_START_DISTANCE = 3  # lo justo para que un clic con el pulso movido no dibuje nada; más se notaría como un retraso al empezar
LASSO_MEASURE_AT_ONCE = 5000  # hasta aquí, medir al pulsar pasa desapercibido; en carpetas enormes se deja para cuando haga falta


class Lasso:
    """Arrastrar desde fuera de un nombre dibuja un rectángulo y selecciona lo que toca.
    Ctrl invierte lo que toca y Mayús lo añade a lo que ya había."""

    def __init__(self, view, position: QPoint, keys) -> None:
        self.view, self.press, self.last, self.keys = view, position, position, keys
        self.start = position + view.content_offset()  # si la lista se desplaza, el rectángulo sigue anclado al mismo sitio
        # Por filas: al pulsar un nombre, la lista selecciona solo su columna, y al invertir celda a celda la fila seguiría medio seleccionada.
        self.base = {index.row() for index in view.selectionModel().selectedIndexes()}
        self.band: QRubberBand | None = None
        self.rows: list[int] | None = None
        # Mejor aquí que al empezar a arrastrar: ahora nada se está moviendo y no se nota.
        self._touching = view.lasso_rows() if view.model().rowCount() <= LASSO_MEASURE_AT_ONCE else None
        self._scroller = QTimer(view, interval=50)
        self._scroller.timeout.connect(self._scroll)
        # El rectángulo sigue al ratón en cada movimiento. Seleccionar cuesta más, y si se hiciera también en cada uno el rectángulo se quedaría atrás.
        self._selecter = QTimer(view, interval=SELECT_EVERY_MS, singleShot=True)
        self._selecter.timeout.connect(self._update_selection)

    def move(self, position: QPoint) -> None:
        self.last = position
        if self.band is None:
            if (position - self.press).manhattanLength() < LASSO_START_DISTANCE:
                return
            self.band = QRubberBand(QRubberBand.Shape.Rectangle, self.view.viewport())
            palette = self.band.palette()  # la de la lista de detalles lleva el resaltado transparente
            palette.setColor(QPalette.ColorRole.Highlight, QColor(theme.current().accent))
            self.band.setPalette(palette)
            self.band.show()
            self._scroller.start()
        self._update()

    def _update(self) -> None:
        rect = QRect(self.start - self.view.content_offset(), self.last).normalized()
        self.band.setGeometry(rect.intersected(self.view.viewport().rect()))
        if not self._selecter.isActive():
            self._selecter.start()

    def _update_selection(self) -> None:
        if self._touching is None:
            self._touching = self.view.lasso_rows()
        offset = self.view.content_offset()
        rows = self._touching(QRect(self.start, self.last + offset).normalized())
        if rows != self.rows:
            self.rows = rows
            self._select(rows)

    def _select(self, touched: list[int]) -> None:
        if self.keys & Qt.KeyboardModifier.ControlModifier:
            rows = sorted(self.base ^ set(touched))
        elif self.keys & Qt.KeyboardModifier.ShiftModifier:
            rows = sorted(self.base | set(touched))
        else:
            rows = touched
        model = self.view.model()
        last_column = max(0, model.columnCount() - 1)
        chosen = QItemSelection()
        position = 0
        while position < len(rows):
            end = position
            while end + 1 < len(rows) and rows[end + 1] == rows[end] + 1:
                end += 1
            chosen.select(model.index(rows[position], 0), model.index(rows[end], last_column))
            position = end + 1
        self.view.selectionModel().select(chosen, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def _scroll(self) -> None:
        """Al salir de la lista arrastrando, se desplaza para poder seguir seleccionando."""
        area = self.view.viewport().rect()
        before = self.view.content_offset()
        for bar, value, low, high in ((self.view.verticalScrollBar(), self.last.y(), area.top(), area.bottom()),
                                      (self.view.horizontalScrollBar(), self.last.x(), area.left(), area.right())):
            if value < low:
                bar.triggerAction(QAbstractSlider.SliderAction.SliderSingleStepSub)
            elif value > high:
                bar.triggerAction(QAbstractSlider.SliderAction.SliderSingleStepAdd)
        if self.view.content_offset() != before:
            self._update()

    def finish(self) -> None:
        self._scroller.stop()
        self._scroller.deleteLater()
        if self._selecter.isActive():  # lo último que se dibujó es lo que debe quedar seleccionado
            self._selecter.stop()
            self._update_selection()
        self._selecter.deleteLater()
        if self.band is not None:
            self.band.hide()
            self.band.deleteLater()
        if self.rows:  # el teclado sigue desde lo último que se tocó
            self.view.selectionModel().setCurrentIndex(self.view.model().index(self.rows[-1], 0), QItemSelectionModel.SelectionFlag.NoUpdate)


class DiskMeter(QWidget):
    """Barra de ocupación del disco. Se vuelve roja con poco espacio libre."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(56, 12)
        self._used = 0.0
        self.has_data = False
        self.hide()

    def set_usage(self, free: int | None, total: int | None) -> None:
        self.has_data = bool(total)
        self.setVisible(self.has_data and self.parentWidget().width() >= 280 and getattr(self.parentWidget(), "free_shown", True))
        self._used = 1 - (free or 0) / total if total else 0.0
        self.update()

    def paintEvent(self, _event) -> None:
        t = theme.current()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(t.border))
        painter.fillRect(0, 0, int(self.width() * self._used), self.height(),
                         QColor(t.meter_low if self._used >= 0.9 else t.meter_ok))


class StatusRow(QFrame):
    """Estado del panel: carpetas y archivos seleccionados/total, bytes y espacio libre."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("statusRow")
        self.folder_icon, self.file_icon = QLabel(), QLabel()
        self.dirs, self.files, self.size, self.message, self.free = QLabel(), QLabel(), QLabel(), QLabel(), QLabel()
        self.notice = QLabel()
        self.notice.setObjectName("notice")
        self.notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.hide()
        self.chip = QLabel()
        self.chip.setObjectName("chip")
        self.chip.hide()
        self.meter = DiskMeter()
        self.free_shown = True  # con la barra de estado general, el espacio libre va solo en ella
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 1, 6, 1)
        row.setSpacing(4)
        for widget in (self.folder_icon, self.dirs):
            row.addWidget(widget)
        row.addSpacing(6)
        for widget in (self.file_icon, self.files):
            row.addWidget(widget)
        row.addSpacing(10)
        row.addWidget(self.size)
        row.addSpacing(10)
        row.addWidget(self.chip)
        row.addWidget(self.message, 1)
        row.addWidget(self.notice, 3)
        row.addWidget(self.free)
        row.addWidget(self.meter)
        self.setMinimumWidth(80)  # lo que no cabe se oculta por prioridad, sin ensanchar la ventana
        self.apply_icons()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit(event.size().width())

    def _fit(self, width: int) -> None:
        self.free.setVisible(width >= 340 and self.free_shown)
        self.meter.setVisible(width >= 280 and self.meter.has_data and self.free_shown)
        noticing = bool(self.notice.text())
        for widget in (self.folder_icon, self.dirs, self.file_icon, self.files, self.message):
            widget.setVisible(not noticing)
        self.size.setVisible(width >= 220 and not noticing)
        self.chip.setMaximumWidth(16777215 if width >= 440 and not noticing else 0)

    def apply_icons(self) -> None:
        self.folder_icon.setPixmap(pixmap("folder", 14))
        self.file_icon.setPixmap(pixmap("file-kind", 14))

    def text(self) -> str:
        return " ".join(w.text() for w in (self.dirs, self.files, self.size, self.message, self.free) if w.text())

    def set_notice(self, text: str) -> None:
        """Un aviso pasajero del programa. Ocupa el sitio de los contadores, sin mover nada de la ventana."""
        self.notice.setText(text)
        self.notice.setToolTip(text)
        self.notice.setVisible(bool(text))
        self._fit(self.width())

    def show_message(self, text: str) -> None:
        self.dirs.clear()
        self.files.clear()
        self.size.clear()
        self.chip.hide()
        self.message.setText(text)


class FileView(QWidget):
    """Una carpeta abierta. Conserva historial, selección y desplazamiento al recargar."""

    activated = Signal(object)
    hoveredEntryChanged = Signal(object)  # el archivo bajo el ratón, o None al salir de él
    statusChanged = Signal()  # han cambiado los contadores o el espacio libre
    columnsResized = Signal(dict)  # se han cambiado a mano los anchos de las columnas de detalles
    pathChanged = Signal(object)
    selectionChanged = Signal(object)
    openFile = Signal(object, object)   # vista, Entry
    fileMenu = Signal(object, object)    # vista, QPoint global: clic derecho sobre un archivo o carpeta
    folderMenu = Signal(object, object)  # vista, QPoint global: clic derecho fuera de cualquier nombre
    filesDropped = Signal(object, list, object, bool)  # vista, rutas, destino|None, mover
    filesDroppedMenu = Signal(object, list, object, bool)  # igual, soltando con el botón derecho: se pregunta qué hacer
    loadFailed = Signal(object, str)
    commandRequested = Signal(object, str)
    favoritesMenuRequested = Signal(object, object)
    folderOpened = Signal(object, str)
    renamed = Signal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.model = FileModel(self)
        self.path = ""
        self.tab_name = ""  # nombre elegido para la pestaña; vacío, el de la carpeta
        self.show_hidden = False
        self.flat = False
        self.view_mode = "details"
        self._history: list[str] = []
        self._history_pos = -1
        self._saved_selection: list[str] = []
        self._saved_current = ""
        self._saved_scroll = (0, 0)
        self._saved_anchor: tuple[str, QPoint] | None = None  # el primer archivo que se veía, y dónde
        self._saved_at_end = (False, False)
        self.resort_on_change = False  # reordenar la lista en cuanto aparece o cambia un archivo
        self._focus_after_load: str | None = None
        self._rename_after_load: bool | None = None  # al marcar lo de `_focus_after_load`, empezar a renombrarlo: solo el nombre o todo
        self.last_selection: list[str] = []
        self.grid_lines = False
        self.previous_path = ""
        self.hover_enabled = True
        self._swallow_release = False
        self._opened_by_click = 0.0
        self._name_manual = False  # el ancho del nombre lo ha elegido el usuario: ya no sigue al del panel
        self._fitting_name = self._setting_widths = False
        self.hover_card = HoverCard(self)
        self._computer_columns = False
        self._had_groups = False
        self._hover_row = -1
        self._lasso: Lasso | None = None
        self._role_to_show = False
        self._mode_before_results = ""
        # La vista y el orden de cada carpeta: un diccionario compartido por todos los paneles (el de la configuración), o None si no se recuerdan.
        self.folder_views: dict | None = None
        # El formato de cada tipo de carpeta (fotos, música…), también compartido; None si no se usan.
        self.folder_type_formats: dict | None = None
        self.chosen_columns: set[str] | None = None  # las columnas elegidas; None: las que quepan en el panel
        self.folder_format_source = ""  # de dónde salió el formato de la carpeta: "folder", un tipo de carpeta o nada
        self._type_format_pending = False  # el tipo se sabe al leer la carpeta
        self._custom_widths = False  # los anchos se cambiaron a mano en esta carpeta: van en su formato
        self.git_program = ""  # el configurado; vacío, el que haya en el sistema
        self.qbittorrent_dir = ""  # carpeta BT_backup / datos de qBittorrent; vacía, la predeterminada del sistema
        self._applying_folder_view = False
        self.separate_sort = False  # las carpetas van con su propio orden, folder_order; si no, con el de los archivos
        self.folder_order: tuple[str, bool] = ("name", False)
        self.setProperty("role", "single")
        self.setAcceptDrops(True)
        self._panel_decider = DropDecider()

        self.pane_bar = PaneBar()
        self.pane_bar.setObjectName("paneBar")
        self.pane_bar.setMinimumHeight(24)
        self.pane_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pane_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.pane_bar.customContextMenuRequested.connect(self._pane_bar_menu)
        self.history_limit = 0  # 0: sin límite
        self._dual_tools_visible = True
        self._removed_tools: set[str] = set()
        self._tool_buttons: list[tuple[QToolButton, str]] = []
        bar = QHBoxLayout(self.pane_bar)
        bar.setContentsMargins(3, 0, 3, 0)
        bar.setSpacing(1)
        for icon, tip, command in (("goback", tr("Atrás"), "Go BACK"), ("goforward", tr("Adelante"), "Go FORWARD"),
                                   ("goup", tr("Subir"), "Go UP"), ("refresh", tr("Actualizar"), "Go REFRESH"),
                                   ("home", tr("Inicio"), "Go HOME")):
            bar.addWidget(self._tool(icon, tip, command))
        self.favorites_button = self._tool_button("favorites", tr("Favoritos"))
        self.favorites_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._favorites_menu = QMenu(self)
        self._favorites_menu.aboutToShow.connect(lambda: self.favoritesMenuRequested.emit(self, self._favorites_menu))
        self.favorites_button.setMenu(self._favorites_menu)
        bar.addWidget(self.favorites_button)
        self.folder_label = QLabel()
        self.folder_label.setContentsMargins(4, 0, 2, 0)
        self.folder_label.hide()
        self.crumb_strip = QFrame()
        self.crumb_strip.setObjectName("crumbStrip")
        strip_row = QHBoxLayout(self.crumb_strip)
        strip_row.setContentsMargins(0, 0, 0, 0)
        strip_row.setSpacing(1)
        strip_row.addWidget(self.folder_label)
        self.breadcrumb = Breadcrumb()
        self.breadcrumb.pathEntered.connect(lambda _path: self.activated.emit(self))
        self.breadcrumb.pathEntered.connect(self.navigate)
        self.breadcrumb.elidedChanged.connect(self._on_breadcrumb_elided)
        self.breadcrumb.favorites_supplier = self._get_favorites
        strip_row.addWidget(self.breadcrumb, 1)
        bar.addWidget(self.crumb_strip, 1)
        self.history_button = QToolButton()
        self.history_button.setToolTip(tr("Carpetas recientes"))
        self.history_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._history_menu = QMenu(self)
        self._history_menu.aboutToShow.connect(lambda: self.activated.emit(self))
        self._history_menu.aboutToShow.connect(self._fill_history_menu)
        self.history_button.setMenu(self._history_menu)
        self.folder_list = FolderList(self._history_menu, self.crumb_strip, self.breadcrumb, lambda: self.path)
        self.breadcrumb.fieldShown.connect(self._path_field_shown)
        strip_row.addWidget(self.history_button)
        self._tool_buttons.append((self.history_button, "menu-arrow"))
        strip_row.addWidget(self._tool("copypath", tr("Copiar la ruta"), "Clipboard COPYPATH"))
        self.git_label = QLabel()
        self.git_label.setObjectName("gitBranch")
        self.git_label.hide()
        self.git_branch = ""
        bar.addWidget(self.git_label)
        self.thumb_size_button = self._tool_button("thumbnails", tr("Tamaño de las miniaturas"))
        self.thumb_size_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._thumb_size_menu = QMenu(self)
        self._thumb_size_menu.aboutToShow.connect(self._fill_thumb_size_menu)
        self.thumb_size_button.setMenu(self._thumb_size_menu)
        self.thumb_size_button.hide()
        bar.addWidget(self.thumb_size_button)
        bar.addWidget(self._tool("treepane", tr("Mostrar u ocultar el árbol de carpetas de este panel"), "Set PANETREE=Toggle"))
        bar.addWidget(self._tool("terminalpane", tr("Mostrar u ocultar la terminal de este panel"), "Set TERMINAL=Toggle"))
        bar.addWidget(self._tool("terminalonly", tr("Mostrar solo la terminal en este panel"), "Set TERMINALPANE=On"))
        bar.addWidget(self._tool("remote", tr("Conectar este panel a un servidor por SFTP, FTP o WebDAV"), "Set SFTP=Menu"))
        bar.addWidget(self._tool("disconnect", tr("Desconectar este panel del servidor"), "Set SFTP=Off"))
        bar.addWidget(self._tool("share", tr("Compartir esta carpeta en la red local por SFTP o FTP"), "Set SHARE=Folder"))
        self._on_server = False
        self.send_button = self._tool("sendright", tr("Mostrar esta carpeta en el otro visualizador de archivos"), "Go DEST")
        bar.addWidget(self.send_button)
        for icon, tip, command in (("swap", tr("Intercambiar paneles"), "Go SWAP"), ("close", tr("Cerrar este panel"), "Set PANE=Close")):
            bar.addWidget(self._tool(icon, tip, command))

        self.details = DetailsView()
        self.thumbs = ItemsView()
        self.details.setModel(self.model)
        self.thumbs.setModel(self.model)
        self.thumbs.setModelColumn(0)
        self.thumbs.setSelectionModel(self.details.selectionModel())
        self.details.drop_handler = self._dropped
        self.thumbs.drop_handler = self._dropped
        self._set_default_columns()

        self.stack = QStackedWidget()
        self.stack.addWidget(self.details)
        self.stack.addWidget(self.thumbs)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(tr("Filtrar (ej.: *.jpg o texto)"))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self.model.set_filter)
        self.filter_edit.textChanged.connect(lambda _t: self._update_status())
        self.filter_edit.hide()
        self.filter_edit.installEventFilter(self)

        self.find_bar = FindBar()
        self.find_bar.hide()
        self.find_bar.edit.textChanged.connect(self._find_changed)
        self.find_bar.edit.installEventFilter(self)
        self._find_matches: list[int] = []
        self._find_path = ""

        self.status = StatusRow()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar_frame = QFrame()
        bar_frame.setObjectName("paneBarFrame")
        bar_frame.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bar_frame_layout = QVBoxLayout(bar_frame)
        bar_frame_layout.setContentsMargins(0, 0, 0, 0)
        bar_frame_layout.addWidget(self.pane_bar)
        layout.addWidget(bar_frame)
        self.color_band = QFrame()  # el color de la carpeta, si tiene: una franja bajo la barra del panel
        self.color_band.setObjectName("folderColorBand")
        self.color_band.setFixedHeight(FOLDER_BAND_HEIGHT)
        self.color_band.hide()
        self.folder_color = ""
        layout.addWidget(self.color_band)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.filter_edit)
        layout.addWidget(self.find_bar)
        layout.addWidget(self.status)
        self.pane_bar.installEventFilter(self)  # un clic en la barra activa el panel
        self.breadcrumb.installEventFilter(self)  # y también en la ruta, que no le pasa el clic a la barra
        self.apply_icons()

        for view in (self.details, self.thumbs):
            # Solo `doubleClicked`: `activated` también se emite en el doble clic y abriría todo dos veces.
            # Intro se atiende en eventFilter. En el modo de un clic, abre `clicked`.
            view.doubleClicked.connect(self._activate_index)
            view.clicked.connect(self._clicked)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(lambda pos, v=view: self._context_menu(v, pos))
            view.installEventFilter(self)
            view.viewport().installEventFilter(self)
        self.details.selectionModel().selectionChanged.connect(self._selection_changed)
        self.model.loadFinished.connect(self._load_finished)
        self.details.horizontalHeader().sortIndicatorChanged.connect(lambda *_args: self.remember_folder_view())
        self.details.horizontalHeader().sectionMoved.connect(lambda *_args: self.remember_folder_view())
        self.model.renameFailed.connect(lambda msg: self.loadFailed.emit(self, msg))
        self.model.renamed.connect(self.renamed)
        self.model.sizesChanged.connect(self._update_status)
        self.model.modelAboutToBeReset.connect(self._save_view_state)
        self.model.modelReset.connect(self._restore_view_state)
        self.model.modelReset.connect(self._apply_group_rows)
        self.model.layoutChanged.connect(self._apply_group_rows)
        self.details.verticalScrollBar().valueChanged.connect(lambda _v: self.details.set_hover_row(-1))

        self._watcher = QFileSystemWatcher(self)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(350)
        self._refresh_timer.timeout.connect(self._refresh_after_change)
        self._watcher.directoryChanged.connect(lambda _p: self._refresh_timer.start())

    def build_pane_bar_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction(themed("prefs"), tr("Personalizar…"), lambda: QTimer.singleShot(0, lambda: self.commandRequested.emit(self, "Prefs BARS=pane")))
        return menu

    def _pane_bar_menu(self, position: QPoint) -> None:
        self.build_pane_bar_menu().exec(self.pane_bar.mapToGlobal(position))

    def _tool_button(self, icon: str, tip: str) -> QToolButton:
        button = QToolButton()
        button.setToolTip(tip)
        button.setAutoRaise(True)
        button.setIconSize(QSize(16, 16))
        self._tool_buttons.append((button, icon))
        return button

    def _tool(self, icon: str, tip: str, command: str) -> QToolButton:
        button = self._tool_button(icon, tip)
        button.clicked.connect(lambda _=False, c=command: self.commandRequested.emit(self, c))
        return button

    def _bar_icon(self, icon: str):
        """Los iconos de la barra se dibujan para el color que tiene la barra de este panel."""
        current, role = theme.current(), self.property("role")
        return themed(icon, theme.bar_icon_color(current, role), theme.bar_icon_disabled(current, role))

    def _on_breadcrumb_elided(self, elided: bool) -> None:
        pass

    def _get_favorites(self) -> list[dict]:
        win = self.window()
        if hasattr(win, "config"):
            favs = win.config.get("favorites", [])
            from ..core import favorites
            return list(favorites.walk(favorites.with_bar(favs)))
        return []

    def _path_field_shown(self, shown: bool) -> None:
        strip = self.crumb_strip
        if strip.property("fieldShown") == shown:
            return
        strip.setProperty("fieldShown", shown)
        strip.style().unpolish(strip)
        strip.style().polish(strip)
        strip.update()
        self._apply_bar_icons()  # el fondo ya no es el mismo: en un color fuerte los iconos son blancos, y sobre el campo no se verían
        self.folder_label.setVisible(shown)

    def _apply_bar_icons(self) -> None:
        current, role = theme.current(), self.property("role")
        arrow_color = current.icon if self.crumb_strip.property("fieldShown") else theme.crumb_text_color(current, role)
        for button, icon in self._tool_buttons:
            if button.parentWidget() is self.crumb_strip:  # va sobre el tramo de la ruta, no sobre el color de la barra
                button.setIcon(themed(icon, arrow_color))
            else:
                button.setIcon(self._bar_icon(icon))
        self.breadcrumb.apply_icons(arrow_color)

    def apply_icons(self) -> None:
        self._apply_bar_icons()
        self.folder_label.setPixmap(pixmap("folder", 16))
        self.status.apply_icons()
        self.find_bar.apply_icons()
        self.breadcrumb.apply_icons()

    def _set_default_columns(self) -> None:
        widths = {"size": 72, "type": 92, "modified": 112, "attrs": 44, "free": 92, "used": 150, "filesystem": 130, "location": 260,
                  "dimensions": 96, "duration": 64, "taken": 112, "camera": 140, "artist": 140, "album": 140, "title": 160, "bitrate": 72, "tags": 140}
        for column, (key, _) in enumerate(COLUMNS):
            if key in widths:
                self.details.setColumnWidth(column, widths[key])
        # Todas se pueden ensanchar arrastrando su borde. El nombre ocupa el espacio que dejan las demás mientras no se cambie a mano:
        # «Stretch» haría lo mismo, pero Qt no deja arrastrar una columna así.
        header = self.details.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(36)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        header.sectionResized.connect(self._column_resized)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._header_menu)
        self._apply_columns()

    def _fit_name(self) -> None:
        """El nombre, hasta el borde del panel. Si se ensanchó a mano, se respeta."""
        header = self.details.horizontalHeader()
        if self._name_manual or header.isSectionHidden(0):
            return
        others = sum(header.sectionSize(column) for column in range(1, header.count()) if not header.isSectionHidden(column))
        width = max(MIN_NAME_COLUMN, self.details.viewport().width() - others)
        if header.sectionSize(0) != width:
            self._fitting_name = True
            header.resizeSection(0, width)
            self._fitting_name = False

    def _column_resized(self, column: int, _old: int, _new: int) -> None:
        if self._fitting_name or self._setting_widths:
            return
        by_hand = bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)  # arrastrando su borde o con doble clic en él
        if column == 0 and by_hand:
            self._name_manual = True
            self._sync_list_width()
        elif column != 0:
            self._fit_name()
        if by_hand:
            self.columnsResized.emit(self.column_widths())
            # Para el formato de la carpeta hace falta además el ratón sobre la cabecera: con el botón pulsado en otro sitio,
            # como al arrastrar el separador de los paneles, Qt también cambia anchos, y eso no lo ha elegido nadie.
            if self.details.horizontalHeader().underMouse():
                self._custom_widths = True
                self.remember_folder_view()

    def column_widths(self) -> dict[str, int]:
        """Las de las columnas que se ven; el nombre, solo si se cambió a mano."""
        header = self.details.horizontalHeader()
        return {key: header.sectionSize(column) for key, column in COLUMN_INDEX.items()
                if not header.isSectionHidden(column) and (column != 0 or self._name_manual)}

    def set_column_widths(self, widths) -> None:
        if not isinstance(widths, dict):
            return
        self._setting_widths = True
        for key, width in widths.items():
            if key in COLUMN_INDEX and isinstance(width, int) and not isinstance(width, bool) and 20 <= width <= 4000:
                self.details.setColumnWidth(COLUMN_INDEX[key], width)
                if key == "name":
                    self._name_manual = True
        self._setting_widths = False
        self._fit_name()
        self._sync_list_width()

    def fit_name_to_pane(self) -> None:
        self._name_manual = False
        self._fit_name()
        self._sync_list_width()
        self.columnsResized.emit(self.column_widths())

    def _header_menu(self, position: QPoint) -> None:
        menu = QMenu(self)
        self.fill_columns_menu(menu)
        menu.addSeparator()
        menu.addAction(tr("Ajustar el nombre al ancho del panel"), self.fit_name_to_pane).setEnabled(self._name_manual)
        menu.addAction(tr("Ajustar cada columna a su contenido"), self._fit_all_columns)
        menu.addSeparator()
        self.fill_format_menu(menu.addMenu(themed("detailsmode"), tr("Formato de carpeta")))
        menu.exec(self.details.horizontalHeader().mapToGlobal(position))

    def fill_columns_menu(self, menu: QMenu) -> None:
        """Qué columnas se ven. Elegirlas es parte del formato de la carpeta."""
        fixed = not self._formattable(self.path)  # «Este equipo» y los resultados tienen sus propias columnas
        auto = menu.addAction(tr("Columnas según el ancho del panel"), lambda: self.set_chosen_columns(None))
        auto.setCheckable(True)
        auto.setChecked(self.chosen_columns is None)
        auto.setEnabled(not fixed)
        labels = dict(COLUMNS)
        metadata = None
        for key in folder_formats.OPTIONAL_COLUMNS:
            if key in folder_formats.METADATA_COLUMNS and metadata is None:
                metadata = menu.addMenu(tr("Metadatos"))  # se leen de cada archivo: solo las fotos, los vídeos y la música los tienen
                metadata.setEnabled(not fixed)
            shown = not self.details.isColumnHidden(COLUMN_INDEX[key])
            action = (metadata or menu).addAction(labels[key], lambda k=key, s=shown: self._toggle_column(k, not s))
            action.setCheckable(True)
            action.setChecked(shown)
            action.setEnabled(not fixed)

    def _toggle_column(self, key: str, show: bool) -> None:
        shown = {k for k in folder_formats.OPTIONAL_COLUMNS if not self.details.isColumnHidden(COLUMN_INDEX[k])}
        self.set_chosen_columns(shown | {key} if show else shown - {key})

    def set_chosen_columns(self, columns) -> None:
        """Las columnas que se ven además del nombre, o None para que dependan del ancho del panel."""
        self.chosen_columns = None if columns is None else {key for key in columns if key in folder_formats.OPTIONAL_COLUMNS}
        self._apply_columns()
        self.remember_folder_view()

    def _fit_all_columns(self) -> None:
        self._setting_widths = True
        for column in range(1, len(COLUMNS)):
            if not self.details.isColumnHidden(column):
                self.details.resizeColumnToContents(column)
        self._setting_widths = False
        self._fit_name()
        self.columnsResized.emit(self.column_widths())

    # --- navegación ---
    def navigate(self, path: str, add_history: bool = True, focus: str | None = None) -> None:
        path = remote.normalize(path) if remote.is_remote(path) else os.path.normpath(path)
        if add_history:
            if not self._history or self._history[self._history_pos] != path:
                del self._history[self._history_pos + 1:]
                self._history.append(path)
                if self.history_limit:
                    del self._history[:-self.history_limit]
                self._history_pos = len(self._history) - 1
        changed = path != self.path
        if is_results(path) and not is_results(self.path):  # sin la columna de la ubicación, los resultados no dirían dónde está cada uno
            self._mode_before_results = self.view_mode
            self.set_view_mode("details")
        elif is_results(self.path) and not is_results(path) and self._mode_before_results:
            self.set_view_mode(self._mode_before_results)
            self._mode_before_results = ""
        self.previous_path = self.path
        self.path = path
        if changed:
            self._apply_folder_view(path)
        self.stack.setCurrentWidget(self.current_view)
        self._focus_after_load = focus
        if changed and self.filter_edit.text():
            self.filter_edit.clear()
        self.breadcrumb.set_path(path)
        self._apply_columns()
        self._watch(path)
        self.model.load(path, self.show_hidden, self.flat)
        self.status.show_message(tr("Cargando…"))
        self._refresh_remote_tools()
        self.pathChanged.emit(self)

    def _refresh_remote_tools(self) -> None:
        """En un servidor: Conectar no sirve y Desconectar sí."""
        on_server = remote.is_remote(self.path)
        self._bar_tools()["remote"].setEnabled(not on_server)
        self._bar_tools()["share"].setEnabled(not on_server and os.path.isdir(self.path))  # ni servidores, ni comprimidos, ni «Este equipo»
        if on_server != self._on_server:
            self._on_server = on_server
            self._fit_pane_bar()

    def _watch(self, path: str) -> None:
        current = self._watcher.directories()
        if current:
            self._watcher.removePaths(current)
        if archive.split_archive_path(path) is None and os.path.isdir(path):
            self._watcher.addPath(path)
        if path == COMPUTER_PATH:  # las unidades no son una carpeta que se pueda vigilar
            drive_watch.watcher().watch(self, self._drives_changed)
        else:
            drive_watch.watcher().unwatch(self)

    def _drives_changed(self, found: dict) -> None:
        """Una unidad nueva o quitada: se vuelve a leer «Este equipo». Si solo cambia el espacio, basta con mostrarlo."""
        if self.path != COMPUTER_PATH or self.model.is_loading:
            return
        shown = {entry.path: entry.free_space for entry in self.model.entries if entry.is_drive}
        if set(shown) != set(found) or any((shown[path] is None) != (found[path] is None) for path in found):
            self.refresh(resort=True)
        else:
            self.model.update_drive_space(found)

    def refresh(self, resort: bool | None = None, renamed: dict[str, str] | None = None) -> None:
        """`resort`: ordenar otra vez, como al pulsar F5. Sin indicarlo, según la opción: al cambiar algo en la carpeta, de serie no.
        `renamed` (ruta antigua → nueva): sin reordenar, cada archivo renombrado sigue en su sitio."""
        self.model.load(self.path, self.show_hidden, self.flat, self.resort_on_change if resort is None else resort, renamed)

    def set_resort_on_change(self, enabled: bool) -> None:
        self.resort_on_change = enabled

    # --- orden de las carpetas ---
    def set_separate_sort(self, enabled: bool) -> None:
        """Con él, las carpetas siguen folder_order; sin él, el orden de la cabecera, como los archivos."""
        self.separate_sort = bool(enabled)
        self._apply_folder_order()

    def set_folder_order(self, column: str, reverse: bool = False) -> None:
        order = (folder_sort_column(column), bool(reverse))
        if order != self.folder_order:
            self.folder_order = order
            self._apply_folder_order()
            self.remember_folder_view()

    def _apply_folder_order(self) -> None:
        self.model.set_folder_sort(self.folder_order if self.separate_sort else None)
        self._update_sort_tooltip()

    def _update_sort_tooltip(self) -> None:
        header = self.details.horizontalHeader()
        if not self.separate_sort:
            header.setToolTip("")
            return
        labels = {"name": tr("nombre"), "size": tr("tamaño"), "modified": tr("modificación"), "attrs": tr("atributos")}
        column, reverse = self.folder_order
        header.setToolTip(tr("Carpetas: por {column}", column=labels.get(column, column)) + (" ↓" if reverse else " ↑"))

    def can_go_back(self) -> bool:
        return self._history_pos > 0

    def can_go_forward(self) -> bool:
        return self._history_pos < len(self._history) - 1

    def back(self) -> None:
        if self.can_go_back():
            previous = self.path
            self._history_pos -= 1
            self.navigate(self._history[self._history_pos], add_history=False, focus=previous)

    def forward(self) -> None:
        if self.can_go_forward():
            self._history_pos += 1
            self.navigate(self._history[self._history_pos], add_history=False)

    def up(self) -> None:
        parent = self.parent_path()
        if parent:
            self.navigate(parent, focus=self.path)

    def parent_path(self) -> str:
        if self.path == COMPUTER_PATH or is_results(self.path):
            return ""
        if remote.is_remote(self.path):
            return remote.parent(self.path)
        if self.path == root_of(self.path):
            return COMPUTER_PATH if has_computer_view() else ""
        parent = os.path.dirname(self.path.rstrip("/\\"))
        return parent if parent != self.path else ""

    def go_root(self) -> None:
        if self.path != COMPUTER_PATH and not is_results(self.path):
            self.navigate(remote.root(self.path) if remote.is_remote(self.path) else root_of(self.path))

    def go_home(self) -> None:
        self.navigate(home_dir())

    # --- selección ---
    @property
    def current_view(self) -> QAbstractItemView:
        return self.details if self._uses_details() else self.thumbs

    @contextmanager
    def acting_on(self, entries):
        """Mientras dura, lo seleccionado son esos elementos y no lo marcado en la lista: para el menú de una carpeta del árbol,
        que ofrece lo mismo que el de la lista sin tener que abrirla ni tocar la selección del panel."""
        previous, self._selection_override = getattr(self, "_selection_override", None), list(entries)
        try:
            yield
        finally:
            self._selection_override = previous

    def selected_entries(self):
        if getattr(self, "_selection_override", None) is not None:
            return list(self._selection_override)
        # No `selectedRows()`: exige todas las columnas, y un clic en miniaturas o lista solo marca la primera.
        rows = sorted({i.row() for i in self.details.selectionModel().selectedIndexes()})
        return [e for e in (self.model.entry(r) for r in rows) if e is not None]

    def selected_paths(self) -> list[str]:
        """Rutas para operar. Lo que cuelga de una carpeta también seleccionada se omite:
        con carpetas desplegadas, de otro modo se copiaría dos veces."""
        entries = self.selected_entries()
        separator = "/" if remote.is_remote(self.path) else os.sep
        folders = tuple(e.path.rstrip("/\\") + separator for e in entries if e.is_dir)
        return [e.path for e in entries if not e.path.startswith(folders)]

    def current_entry(self):
        index = self.current_view.currentIndex()
        return self.model.entry(index.row()) if index.isValid() else None

    def select_paths(self, paths: list[str]) -> None:
        wanted = {remote.normalize(p) if remote.is_remote(p) else os.path.normpath(p) for p in paths}
        selection = QItemSelection()
        for row, entry in self.model.entry_rows():
            if entry.path in wanted:
                selection.select(self.model.index(row, 0), self.model.index(row, len(COLUMNS) - 1))
        self.details.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def remember_selection(self) -> None:
        selected = [e.path for e in self.selected_entries()]
        if selected:
            self.last_selection = selected

    def select_all(self) -> None:
        self.details.selectAll()

    def select_none(self) -> None:
        self.details.selectionModel().clearSelection()

    def select_invert(self) -> None:
        current = {e.path for e in self.selected_entries()}
        self.select_paths([e.path for e in self.model.entries if e.path not in current])

    def select_glob(self, pattern: str) -> None:
        pattern = pattern.casefold()
        self.select_paths([e.path for e in self.model.entries if fnmatch.fnmatchcase(e.name.casefold(), pattern)])

    def select_compare(self, other: "FileView", present: bool) -> None:
        """Selecciona lo que está (o no está) en el otro panel, por nombre."""
        names = {e.name.casefold() for e in other.model.entries}
        self.select_paths([e.path for e in self.model.entries if (e.name.casefold() in names) == present])

    # --- marcas de git ---
    def _read_git_states(self) -> None:
        """En segundo plano, como `git status`: cada vez que se lee la carpeta, también al cambiar algo en ella."""
        path, configured = self.path, self.git_program
        if (not self.model.git_marks or remote.is_remote(path) or path == COMPUTER_PATH or is_results(path)
                or archive.split_archive_path(path) is not None):
            self.model.set_git_states(None)
            return

        def work(_sink):
            git = git_tools.git_program(configured)
            return git_tools.folder_states(git, path) if git else None

        run_bg(work, lambda states: self.path == path and self.model.set_git_states(states), lambda _exc: None)

    def set_git_marks(self, enabled: bool, program: str = "") -> None:
        self.git_program = program
        if enabled != self.model.git_marks:
            self.model.set_git_marks(enabled)
            self._read_git_states()

    # --- marcas de qBittorrent ---
    def _read_torrent_states(self, force: bool = False) -> None:
        """Lee en segundo plano el estado local de qBittorrent para los archivos de esta carpeta."""
        path, custom_dir = self.path, self.qbittorrent_dir
        needed = force or self.model.torrent_marks or "torrent_complete" in self.model.content_types
        if (not needed or remote.is_remote(path) or path == COMPUTER_PATH or is_results(path)
                or archive.split_archive_path(path) is not None):
            self.model.set_torrent_states(None)
            return

        def work(_sink):
            return qbittorrent.folder_states(path, custom_dir)

        run_bg(work, lambda states: self.path == path and self.model.set_torrent_states(states), lambda _exc: None)

    def set_torrent_marks(self, enabled: bool, kinds: str = "completed", data_dir: str = "") -> None:
        changed_dir = data_dir != self.qbittorrent_dir
        self.qbittorrent_dir = data_dir
        if enabled != self.model.torrent_marks or kinds != self.model.torrent_mark_kinds or changed_dir:
            self.model.set_torrent_marks(enabled, kinds)
            self._read_torrent_states()

    def select_torrent(self, mode: str = "complete") -> int:
        """Selecciona los archivos/carpetas de torrent completados (o incompletos) en esta carpeta."""
        path = self.path
        if (not path or remote.is_remote(path) or path == COMPUTER_PATH or is_results(path)
                or archive.split_archive_path(path) is not None):
            return 0
        # Leer en el momento por si las marcas estaban desactivadas o acaban de cambiar en disco.
        states = qbittorrent.folder_states(path, self.qbittorrent_dir)
        self.model.set_torrent_states(states)
        want_complete = mode.lower() not in ("incomplete", "downloading")
        want_paused = mode.lower() in ("complete_paused", "paused")
        matched = []
        for entry in self.model.entries:
            st = self.model.torrent_state(entry)
            if st is None:
                continue
            if want_paused:
                if st.completed and st.paused:
                    matched.append(entry.path)
            elif st.completed == want_complete:
                matched.append(entry.path)
        self.select_paths(matched)
        return len(matched)

    # --- formato de cada carpeta: vista, orden y columnas ---
    @staticmethod
    def _formattable(path: str) -> bool:
        return bool(path) and path != COMPUTER_PATH and not is_results(path)

    def _remembers(self, path: str) -> bool:
        return self.folder_views is not None and self._formattable(path)

    def _apply_folder_view(self, path: str) -> None:
        """Al entrar en una carpeta, su formato. Sin él, el de su tipo, que se sabe al leerla.
        Si tampoco hay, la carpeta sigue como estaba la pestaña."""
        self.folder_format_source = ""
        self._custom_widths = False
        saved = folder_formats.normalize(self.folder_views.get(path)) if self._remembers(path) else None
        if saved:
            self.apply_format(saved)
            self.folder_format_source = "folder"
        self._type_format_pending = not saved and self.folder_type_formats is not None and self._formattable(path)

    def apply_format(self, fmt: dict) -> None:
        """Lo que diga el formato; lo que no diga, se queda como está."""
        header = self.details.horizontalHeader()
        self._applying_folder_view = True
        try:
            mode = fmt.get("view")
            if mode in ItemsView.MODES or mode == "details":
                self.set_view_mode(mode)
            if fmt.get("sort") in COLUMN_INDEX:
                order = Qt.SortOrder.DescendingOrder if fmt.get("reverse") else Qt.SortOrder.AscendingOrder
                header.setSortIndicator(COLUMN_INDEX[fmt["sort"]], order)
            if fmt.get("folder_sort") in FOLDER_SORT_COLUMNS:
                self.set_folder_order(fmt["folder_sort"], fmt.get("folder_reverse") is True)
            if "columns" in fmt:
                self.chosen_columns = set(fmt["columns"])
            if "order" in fmt:
                self._set_column_order(fmt["order"])
            if "widths" in fmt:
                self.set_column_widths(fmt["widths"])
                self._custom_widths = True
        finally:
            self._applying_folder_view = False
        self._apply_columns()

    def column_order(self) -> list[str]:
        header = self.details.horizontalHeader()
        return [COLUMNS[header.logicalIndex(position)][0] for position in range(header.count())]

    def _set_column_order(self, order: list[str]) -> None:
        header = self.details.horizontalHeader()
        for position, key in enumerate(key for key in order if key in COLUMN_INDEX):
            current = header.visualIndex(COLUMN_INDEX[key])
            if current != position:
                header.moveSection(current, position)

    def current_format(self) -> dict:
        """Cómo se ve ahora la carpeta, para guardarlo."""
        header = self.details.horizontalHeader()
        section = header.sortIndicatorSection()
        fmt = {"view": self.view_mode, "sort": COLUMNS[section][0] if 0 <= section < len(COLUMNS) else "name",
               "reverse": header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder}
        if self.chosen_columns is not None:
            fmt["columns"] = [key for key in folder_formats.OPTIONAL_COLUMNS if key in self.chosen_columns]
        order = self.column_order()
        if order != [key for key, _label in COLUMNS]:
            fmt["order"] = order
        if self._custom_widths:
            fmt["widths"] = self.column_widths()
        if self.separate_sort:  # sin el modo, las carpetas no tienen orden propio que recordar
            fmt["folder_sort"], fmt["folder_reverse"] = self.folder_order
        return fmt

    def folder_kind(self) -> str | None:
        """Imágenes, música, vídeos o documentos, según lo que hay en la carpeta."""
        if not self._formattable(self.path):
            return None
        return folder_formats.folder_type(entry.extension for entry in self.model.entries if not entry.is_dir)

    def _apply_type_format(self) -> None:
        kind = self.folder_kind() if self.folder_type_formats is not None else None
        fmt = folder_formats.normalize(self.folder_type_formats.get(kind)) if kind else None
        if fmt:
            self.apply_format(fmt)
            self.folder_format_source = kind

    def forget_folder_format(self) -> None:
        """La carpeta vuelve a verse con el formato de su tipo, si lo hay."""
        if self.folder_views is not None:
            self.folder_views.pop(self.path, None)
        self.folder_format_source = ""
        self._apply_type_format()

    def save_type_format(self, kind: str) -> None:
        """Lo que se ve ahora será el formato de todas las carpetas de este tipo que no tengan uno propio."""
        if self.folder_type_formats is not None and kind in folder_formats.FOLDER_TYPES:
            self.folder_type_formats[kind] = self.current_format()

    def forget_type_format(self, kind: str) -> None:
        if self.folder_type_formats is not None:
            self.folder_type_formats.pop(kind, None)
        if self.folder_format_source == kind:
            self.folder_format_source = ""

    def format_summary(self) -> str:
        """De dónde sale el formato con que se ve la carpeta."""
        labels, source = folder_formats.FOLDER_TYPES, self.folder_format_source
        if source == "folder":
            own = folder_formats.normalize((self.folder_views or {}).get(self.path))
            return tr("Esta carpeta tiene su propio formato: {format}", format=folder_formats.describe(own))
        if source in labels:
            return tr("Formato de las carpetas de {kind}", kind=labels[source].lower())
        return tr("Esta carpeta no tiene formato: se ve como la pestaña")

    def fill_format_menu(self, menu: QMenu) -> None:
        """El formato de la carpeta: de dónde sale, olvidarlo y usarlo para las de su tipo."""
        labels = folder_formats.FOLDER_TYPES
        kind = self.folder_kind()
        menu.addAction(self.format_summary()).setEnabled(False)
        menu.addSeparator()
        forget = menu.addAction(tr("Olvidar el formato de esta carpeta"), self.forget_folder_format)
        forget.setEnabled(self.folder_format_source == "folder")
        types_on = self.folder_type_formats is not None and self._formattable(self.path)
        if kind is not None:
            menu.addAction(tr("Usar este formato en todas las carpetas de {kind}", kind=labels[kind].lower()),
                           lambda: self.save_type_format(kind)).setEnabled(types_on)
        use = menu.addMenu(tr("Usar este formato en las carpetas de"))
        use.setEnabled(types_on)
        drop = menu.addMenu(tr("Olvidar el formato de las carpetas de"))
        stored = self.folder_type_formats or {}
        for key, label in labels.items():
            action = use.addAction(label, lambda k=key: self.save_type_format(k))
            action.setCheckable(True)
            action.setChecked(key in stored)
            if key in stored:
                described = folder_formats.describe(folder_formats.normalize(stored[key]))
                drop.addAction(f"{label} ({described})", lambda k=key: self.forget_type_format(k))
        drop.setEnabled(bool(drop.actions()))

    def set_default_sort(self, column: str, reverse: bool = False, folders: tuple[str, bool] | None = None) -> None:
        """El orden con que empieza la pestaña. Una carpeta con su orden recordado lo sigue usando. `folders`, el de las carpetas."""
        self._applying_folder_view = True  # no es una elección para esta carpeta: no se recuerda
        try:
            order = Qt.SortOrder.DescendingOrder if reverse else Qt.SortOrder.AscendingOrder
            self.details.horizontalHeader().setSortIndicator(COLUMN_INDEX.get(column, 0), order)
            if folders is not None:
                self.set_folder_order(*folders)
        finally:
            self._applying_folder_view = False

    def remember_folder_view(self) -> None:
        """Lo que se acaba de elegir en esta carpeta pasa a ser su formato. Las últimas se conservan; las más antiguas se olvidan."""
        if self._applying_folder_view or not self._remembers(self.path):
            return
        self.folder_views.pop(self.path, None)
        self.folder_views[self.path] = self.current_format()
        self.folder_format_source = "folder"
        while len(self.folder_views) > MAX_FOLDER_VIEWS:
            del self.folder_views[next(iter(self.folder_views))]

    # --- modos ---
    def set_view_mode(self, mode: str) -> None:
        self.view_mode = mode
        self.model.show_thumbnails = mode in ("thumbnails", "filmstrip", "tiles")
        if mode != "details":
            self._sync_list_width()
            self.thumbs.configure(mode)
        if hasattr(self, "thumb_size_button"):
            self.thumb_size_button.setVisible(mode == "thumbnails")
            self._fit_pane_bar()
        self.stack.setCurrentWidget(self.current_view)

    def _uses_details(self) -> bool:
        """«Este equipo» siempre va en detalles: sus columnas de capacidad y uso no caben en otra vista."""
        return self.view_mode == "details" or self.path == COMPUTER_PATH

    def set_folder_color(self, color: str | None) -> None:
        """La franja del color de la carpeta que se muestra; sin color, no hay franja."""
        self.folder_color = color or ""
        if color:
            self.color_band.setStyleSheet(f"QFrame#folderColorBand {{ background: {color}; border: none; }}")
        self.color_band.setVisible(bool(color))

    def copy_view_settings(self, other: "FileView") -> None:
        """Para duplicar una pestaña: misma vista, mismo orden y mismo historial."""
        self.set_view_mode(other.view_mode)
        self.set_show_hidden(other.show_hidden)
        self.set_flat(other.flat)
        header = other.details.horizontalHeader()
        self.details.horizontalHeader().setSortIndicator(header.sortIndicatorSection(), header.sortIndicatorOrder())
        self.set_folder_order(*other.folder_order)
        self.set_separate_sort(other.separate_sort)
        self.set_thumbnail_size(other.thumbs.thumb_size)
        self.set_zoom(other.thumbs.zoom, other.thumbs.zoom_font)
        self._history = list(other._history)
        self._history_pos = other._history_pos

    def set_show_hidden(self, value: bool) -> None:
        if value != self.show_hidden:
            self.show_hidden = value
            self.refresh(resort=True)  # lo que aparece debe ir en su sitio, no al final

    def set_flat(self, value: bool) -> None:
        if value != self.flat and self.path != COMPUTER_PATH and not is_results(self.path) and archive.split_archive_path(self.path) is None:
            self.flat = value
            self.refresh(resort=True)

    def show_filter(self) -> None:
        self.filter_edit.show()
        self.filter_edit.setFocus()
        self.filter_edit.selectAll()

    def begin_rename(self, only_stem: bool = True) -> None:
        """Con `only_stem`, queda seleccionado el nombre sin la extensión, para cambiarlo sin tocarla."""
        index = self.current_view.currentIndex()
        if not index.isValid():
            return
        index = self.model.index(index.row(), 0)
        self.current_view.edit(index)
        entry = self.model.entry(index.row())
        # El que se acaba de abrir. No por el foco: con la ventana aún sin activar, como al cerrar un menú, no lo tiene.
        editor = next((widget for widget in self.current_view.viewport().findChildren(QLineEdit) if widget.isVisible()), QApplication.focusWidget())
        if only_stem and entry is not None and not entry.is_dir and isinstance(editor, QLineEdit):
            length = stem_length(editor.text())
            editor.setSelection(0, length)
            QTimer.singleShot(0, lambda: editor.setSelection(0, length) if shiboken6.isValid(editor) and editor.hasSelectedText() else None)

    def set_role(self, role: str) -> None:
        if self.property("role") == role:
            return
        self.setProperty("role", role)
        self.pane_bar.role = role
        self.details.pane_role = self.thumbs.pane_role = role
        self._role_to_show = True
        if self.isVisible():  # con muchas pestañas sería mucho trabajo para lo que no se ve: se hace al mostrarlas
            self._show_role()

    def _show_role(self) -> None:
        self._role_to_show = False
        for widget in [self, *self.findChildren(QWidget)]:
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()
        self._apply_bar_icons()

    def showEvent(self, event) -> None:
        if self._role_to_show:
            self._show_role()
        super().showEvent(event)

    def set_check_mode(self, enabled: bool) -> None:
        self.model.set_check_mode(enabled)

    def set_expandable(self, enabled: bool) -> None:
        self.model.expandable = enabled
        self.refresh(resort=True)

    def set_name_elide(self, mode: str) -> None:
        """Cómo se recorta un nombre que no cabe en la lista y en los iconos: «middle», por la mitad, con el principio y la
        extensión a la vista; «end», con «…» al final. En detalles se recorta siempre al final."""
        elide = Qt.TextElideMode.ElideRight if mode == "end" else Qt.TextElideMode.ElideMiddle
        if self.thumbs.textElideMode() != elide:
            self.thumbs.setTextElideMode(elide)
            self.thumbs.viewport().update()

    def set_level_colors(self, enabled: bool) -> None:
        self.details.level_colors = self.thumbs.level_colors = enabled
        self.details.viewport().update()
        self.thumbs.viewport().update()

    def set_zoom(self, zoom: dict[str, int], font: bool = False) -> None:
        """El tamaño de los iconos de cada vista (ver core/view_zoom.py) y si la letra crece con ellos. Vale para la vista que se ve
        y para las demás al cambiar."""
        zoom = view_zoom.clean(zoom)
        size = view_zoom.size_for(zoom, "details")
        details_font = zoomed_font(view_zoom.font_steps(zoom, "details") if font else 0)
        if zoom == self.thumbs.zoom and font == self.thumbs.zoom_font and self.details.iconSize().width() == size:
            return
        self.thumbs.zoom, self.thumbs.zoom_font = zoom, font
        self.details.setFont(details_font)
        self.details.set_icon_size(size)
        self._had_groups = True  # las filas de grupo miden distinto: que se recoloquen todas
        self._apply_group_rows()
        if self.view_mode in view_zoom.LEVELS and self.view_mode != "details":
            self.thumbs.configure(self.view_mode)

    def zoom_state(self) -> dict:
        """Lo que se guarda en una sesión: el zoom de cada vista que no es el de serie y el tamaño de las miniaturas."""
        return {"icons": dict(self.thumbs.zoom), "thumbnails": self.thumbs.thumb_size}

    def restore_zoom_state(self, state, font: bool) -> None:
        if not isinstance(state, dict):
            return
        if state.get("thumbnails") in THUMB_SIZES:
            self.set_thumbnail_size(state["thumbnails"])
        self.set_zoom(state.get("icons"), font)

    def set_thumbnail_size(self, size: int) -> None:
        if size == self.thumbs.thumb_size:
            return
        self.thumbs.thumb_size = size
        self.model.set_thumb_size(max(size, 96))  # pequeñas, se reducen de las de 96: así no se rehacen al cambiar de vista
        if self.view_mode == "thumbnails":
            self.thumbs.configure("thumbnails")

    def set_free_space_shown(self, shown: bool) -> None:
        self.status.free_shown = shown
        self.status._fit(self.status.width())

    def set_previews(self, video_thumbnails: str, folder_previews: bool, ffmpeg_dir: str) -> None:
        """Las miniaturas de los vídeos (cuatro fotogramas, uno o ninguno) y las de las carpetas con sus imágenes dentro."""
        self.model.set_previews(video_thumbnails, folder_previews, ffmpeg_dir)

    def set_generation_marks(self, enabled: bool, kinds: str = "both") -> None:
        self.model.set_generation_marks(enabled, kinds)
        if self.thumbs.list_mode:
            self.thumbs.scheduleDelayedItemsLayout()

    def set_list_name_limit(self, characters: int) -> None:
        """El ancho máximo de las columnas de la lista, en caracteres. 0, sin límite."""
        if characters != self.thumbs.name_limit:
            self.thumbs.name_limit = characters
            if self.thumbs.list_mode:
                self.thumbs.scheduleDelayedItemsLayout()

    def name_is_cut(self, index: QModelIndex) -> bool:
        """Si en la lista no se ve el nombre entero."""
        items = self.thumbs
        if self.current_view is not items or not items.list_mode or not (items.name_limit or items.name_width):
            return False
        entry = index.data(EntryRole)
        if entry is None:
            return False
        if items.name_width:  # icono y márgenes, como al medirlo para la lista
            return items.fontMetrics().horizontalAdvance(entry.display_name) + 34 > items.name_width
        return items.fontMetrics().horizontalAdvance(entry.display_name) > items.name_limit * items.fontMetrics().averageCharWidth()

    def _sync_list_width(self) -> None:
        """Como en otros exploradores: la lista usa el ancho que se le dio a mano al nombre en detalles. Si el nombre
        vuelve a ajustarse al panel, la lista vuelve a su límite de caracteres."""
        width = self.details.columnWidth(COLUMN_INDEX["name"]) if self._name_manual else 0
        if width != self.thumbs.name_width:
            self.thumbs.name_width = width
            if self.thumbs.list_mode:
                self.thumbs.scheduleDelayedItemsLayout()

    def set_single_click(self, enabled: bool) -> None:
        """Un clic abre, como en el modo de un clic del escritorio; para seleccionar, la marca + del icono, Ctrl o Mayús."""
        self.details.single_click = self.thumbs.single_click = enabled
        for view in (self.details, self.thumbs):
            view.viewport().unsetCursor()
            view.viewport().update()

    def set_full_row(self, enabled: bool) -> None:
        self.details.full_row = self.thumbs.full_row = enabled
        self.details.viewport().update()
        self.thumbs.viewport().update()

    def set_grid_lines(self, enabled: bool) -> None:
        self.grid_lines = enabled
        self.details.setProperty("grid", "on" if enabled else "off")
        self.details.style().unpolish(self.details)
        self.details.style().polish(self.details)
        self.details.update()

    def set_dual_tools_visible(self, visible: bool) -> None:
        self._dual_tools_visible = visible
        self._fit_pane_bar()

    def _fit_pane_bar(self) -> None:
        """Muestra los botones que caben junto a la ruta, para que la barra no fije el ancho mínimo del panel.
        Se ocultan primero los que tienen otro camino rápido; Subir es el último."""
        tools = self._bar_tools()
        dual_only = (tools["close"], tools["swap"], self.send_button, tools["terminalonly"])
        keys = ("terminalonly", "share", "remote", "copypath", "favorites", "home", "refresh", "menu-arrow", "close", "swap", "send", "gitbranch", "thumbnails", "treepane", "terminalpane",
                "disconnect", "goforward", "goback", "goup")
        order = [tools[key] for key in keys]
        wanted = [tools[key] for key in keys if key in tools and key not in self._removed_tools and (self._dual_tools_visible or tools[key] not in dual_only) and (key != "gitbranch" or self.git_branch)
                  and (key != "disconnect" or remote.is_remote(self.path)) and (key != "thumbnails" or self.view_mode == "thumbnails")]
        layout = self.pane_bar.layout()
        margins = layout.contentsMargins()
        outlines = 4  # los contornos de la barra y de la ruta
        folder_width = self.folder_label.sizeHint().width() if self.folder_label.isVisible() else 0
        room = self.width() - outlines - margins.left() - margins.right() - folder_width - MIN_BREADCRUMB_WIDTH
        for button in order:
            button.setVisible(False)
        needed = [button.sizeHint().width() + layout.spacing() for button in wanted]
        for position, button in enumerate(wanted):
            button.setVisible(sum(needed[position:]) <= room)

    def _bar_tools(self) -> dict:
        tools = {icon: button for button, icon in self._tool_buttons}
        tools["send"] = self.send_button
        tools["gitbranch"] = self.git_label
        return tools

    def set_git_branch(self, branch: str | None) -> None:
        """La rama de la carpeta que se muestra. Vacía si no es un repositorio."""
        if (branch or "") != self.git_branch:
            self.git_branch = branch or ""
            self.git_label.setText(self.git_label.fontMetrics().elidedText(f"⎇ {branch}", Qt.TextElideMode.ElideMiddle, GIT_BRANCH_MAX_WIDTH) if branch else "")
            self.git_label.setToolTip(tr("Rama de git: {branch}", branch=branch) if branch else "")
            self._fit_pane_bar()

    def set_removed_tools(self, keys: set[str]) -> None:
        """Los botones que no se quieren en la barra, según las preferencias."""
        self._removed_tools = keys
        self._fit_pane_bar()

    def set_tool_order(self, keys: list[str]) -> None:
        """Coloca los botones y la ruta en el orden elegido. La ruta se lleva el espacio que sobre."""
        tools = self._bar_tools()
        layout = self.pane_bar.layout()
        while layout.count():
            layout.takeAt(0)
        strip_row = self.crumb_strip.layout()
        while strip_row.count():
            strip_row.takeAt(0)
        beside_path = False
        for key in keys:
            if key == PATH:
                strip_row.addWidget(self.folder_label)
                strip_row.addWidget(self.breadcrumb, 1)
                layout.addWidget(self.crumb_strip, 1)
                beside_path = True
            elif beside_path and key in PATH_TOOLS:
                strip_row.addWidget(tools[key])  # justo tras la ruta, forman parte de su tramo
            else:
                beside_path = False
                if key in tools:
                    layout.addWidget(tools[key])
        self._apply_bar_icons()

    def set_send_direction(self, icon: str) -> None:
        """La flecha del botón apunta hacia donde está el otro panel."""
        self._tool_buttons = [(button, icon if button is self.send_button else name) for button, name in self._tool_buttons]
        self.send_button.setIcon(self._bar_icon(icon))

    def mark_path(self, path: str) -> None:
        """Selecciona ese archivo y lo muestra en la lista. Si aún no está, al terminar la carga en curso."""
        row = self.model.row_of(path)
        if row < 0:
            if os.path.dirname(path) == self.path:
                self._focus_after_load = path
            return
        self.select_paths([path])
        index = self.model.index(row, 0)
        self.details.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.current_view.scrollTo(index)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_columns(event.size().width())
        self._fit_pane_bar()

    def _apply_columns(self, width: int | None = None) -> None:
        """Columnas según lo que se muestra. En un panel estrecho, el nombre importa más que el resto."""
        width = self.width() if width is None else width
        computer = self.path == COMPUTER_PATH
        if computer:
            hidden = {"modified", "attrs", "location", "tags", *folder_formats.METADATA_COLUMNS}
            # Se ocultan en este orden hasta que el nombre de la unidad quepa entero. Con anchos fijos,
            # no con columnWidth(): una columna oculta mide 0 y la siguiente pasada la volvería a mostrar.
            used = sum(DRIVE_COLUMN_WIDTHS.values()) + SIZE_COLUMN_WIDTH
            for key, column_width in DRIVE_COLUMN_WIDTHS.items():
                if width - used >= MIN_DRIVE_NAME_WIDTH:
                    break
                hidden.add(key)
                used -= column_width
        else:
            hidden = {"free", "used", "filesystem"} | ({"attrs", "type"} if is_results(self.path) else {"location"})
            hidden |= {"tags", *folder_formats.METADATA_COLUMNS}  # solo si se eligen
            if self.chosen_columns is not None and not is_results(self.path):  # las elegidas se ven aunque el panel sea estrecho
                hidden -= self.chosen_columns
                hidden |= {key for key in folder_formats.OPTIONAL_COLUMNS if key not in self.chosen_columns}
            else:
                for limit, key in ((440, "attrs"), (360, "type")):
                    if width < limit:
                        hidden.add(key)
        if computer != self._computer_columns:
            self._computer_columns = computer
            self.details.setColumnWidth(COLUMN_INDEX["type"], 190 if computer else 92)
        for key, index in COLUMN_INDEX.items():
            self.details.setColumnHidden(index, key in hidden)
        self._fit_name()

    def _apply_group_rows(self) -> None:
        """Los títulos de grupo ocupan toda la fila en detalles y no aparecen en las demás vistas."""
        groups = self.model.group_rows()
        if not groups and not self._had_groups:
            return
        self._had_groups = bool(groups)
        self.details.clearSpans()
        height = self.details.verticalHeader().defaultSectionSize()
        for row in range(self.model.rowCount()):
            self.thumbs.setRowHidden(row, row in groups)
            self.details.setRowHeight(row, height + GROUP_ROW_EXTRA if row in groups else height)
        for row in groups:
            self.details.setSpan(row, 0, 1, len(COLUMNS))

    # --- eventos internos ---
    def _save_view_state(self) -> None:
        self._saved_selection = [e.path for e in self.selected_entries()]
        current = self.current_entry()
        self._saved_current = current.path if current else ""
        view = self.current_view
        self._saved_scroll = (view.horizontalScrollBar().value(), view.verticalScrollBar().value())
        # Al final sigue al final al volver a leer la carpeta: si aparece una columna o una fila más, se vería la de antes. Al desplegar, no.
        self._saved_at_end = tuple(bool(self.model.reloading and bar.value() and bar.value() >= bar.maximum())
                                   for bar in (view.horizontalScrollBar(), view.verticalScrollBar()))
        self._saved_anchor = None
        # Solo con una fila por archivo. En la lista o con iconos, un archivo que aparece antes corre los demás un puesto, y el primero que se
        # veía puede pasar a la columna o la fila anterior: seguirlo movería la vista entera. Al desplegar o filtrar, la barra se queda donde estaba.
        if any(self._saved_scroll) and self.model.reloading and view is self.details:
            index, place = first_visible(view)
            entry = self.model.entry(index.row()) if index.isValid() else None
            self._saved_anchor = (entry.path, place) if entry is not None else None

    def _keep_in_place(self, view) -> None:
        """Lo que se veía sigue en su sitio aunque aparezcan o desaparezcan archivos antes, como el temporal de una descarga:
        se lleva la vista hasta él, no hasta los mismos píxeles. Lo que estaba al principio sigue al principio."""
        path, place = self._saved_anchor
        row = self.model.row_of(path)
        if row >= 0:
            keep_at(view, self.model.index(row, 0), place, [axis for axis, saved in zip(("x", "y"), self._saved_scroll) if saved])

    def _restore_view_state(self) -> None:
        self.details.hover_row = -1
        view = self.current_view
        view.setAutoScroll(False)  # si no, Qt saltaría hasta el archivo actual al restaurarlo
        if self._saved_selection:
            self.select_paths(self._saved_selection)
        if self._saved_current:
            row = self.model.row_of(self._saved_current)
            if row >= 0:
                self.details.selectionModel().setCurrentIndex(self.model.index(row, 0),
                                                              QItemSelectionModel.SelectionFlag.NoUpdate)
        view.setAutoScroll(True)
        across, down = self._saved_scroll
        if across and view is self.thumbs:
            view.finish_layout()  # la barra no admite el valor hasta conocer el ancho total
        view.horizontalScrollBar().setValue(across)
        view.verticalScrollBar().setValue(down)
        for bar, at_end in zip((view.horizontalScrollBar(), view.verticalScrollBar()), self._saved_at_end):
            if at_end:
                bar.setValue(bar.maximum())
        if self._saved_anchor is not None and not any(self._saved_at_end):
            if view is self.thumbs:
                view.finish_layout()
            else:
                view.doItemsLayout()  # las filas, ya colocadas: sin eso no se sabe dónde queda cada una
            self._keep_in_place(view)
            self._saved_anchor = None

    def _load_finished(self, error: str) -> None:
        if error:
            self.status.show_message(f"⚠ {error}")
            self.loadFailed.emit(self, error)
            return
        if self._type_format_pending:
            self._type_format_pending = False
            self._apply_type_format()
        self._read_git_states()
        self._read_torrent_states()
        self._find_after_load()
        if self._focus_after_load:
            focus = os.path.normpath(self._focus_after_load)
            self._focus_after_load = None
            rename, self._rename_after_load = self._rename_after_load, None
            row = self.model.row_of(focus)
            if row >= 0:
                index = self.model.index(row, 0)
                self.details.selectionModel().setCurrentIndex(
                    index, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
                self.current_view.scrollTo(index)
                if rename is not None:
                    self.current_view.setFocus()
                    self.begin_rename(rename)
        self._update_status()

    def show_and_rename(self, path: str, only_stem: bool = True) -> None:
        """Lo recién creado: se vuelve a leer la carpeta, se marca y se empieza a escribir su nombre en la lista, como al pulsar F2.
        Sin reordenar, salvo que se haya pedido: aparece al final, como lo que llega de fuera."""
        self._focus_after_load = path
        self._rename_after_load = only_stem
        self.refresh()

    def is_editing(self) -> bool:
        return any(view.state() == QAbstractItemView.State.EditingState for view in (self.details, self.thumbs))

    def _refresh_after_change(self) -> None:
        """Algo cambió en la carpeta. Volver a leerla cierra el nombre que se está escribiendo: se espera a que se termine."""
        if self.is_editing():
            self._refresh_timer.start()
            return
        self.refresh()

    def _selection_changed(self, *_args) -> None:
        self._update_status()
        self.selectionChanged.emit(self)

    def _update_status(self) -> None:
        entries = self.model.entries
        selected = self.selected_entries()
        folders = sum(1 for e in entries if e.is_dir)
        sel_folders = sum(1 for e in selected if e.is_dir)
        total = sum(e.effective_size for e in entries)
        sel_size = sum(e.effective_size for e in selected)
        status = self.status
        status.dirs.setText(f"{sel_folders} / {folders}")
        status.files.setText(f"{len(selected) - sel_folders} / {len(entries) - folders}")
        status.size.setText(f"{format_size(sel_size)} / {format_size(total)}")
        extensions = {e.extension for e in selected if not e.is_dir}
        count = len(selected) - sel_folders
        if len(extensions) == 1 and next(iter(extensions)):
            status.chip.setText(f"{count} · {next(iter(extensions))}")
            status.chip.show()
        else:
            status.chip.hide()
        status.message.setText("filtrado" if self.model.filter_text or self.model.content_types else "")
        free = self.model.free_space
        status.free.setText(tr("{value} libres", value=format_size(free)) if free is not None else "")
        status.meter.set_usage(free, self.model.total_space)
        self.statusChanged.emit()

    def _clicked(self, index: QModelIndex) -> None:
        view = self.current_view
        if not view.single_click or QApplication.keyboardModifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        # La segunda pulsación de un doble clic, por costumbre, no debe abrir también lo que haya quedado debajo.
        if time.monotonic() - self._opened_by_click < QApplication.doubleClickInterval() / 1000:
            return
        self._opened_by_click = time.monotonic()
        self._activate_index(index)

    def _activate_index(self, index: QModelIndex) -> None:
        entry = self.model.entry(index.row())
        if entry is not None:
            self.open_entry(entry)

    def open_entry(self, entry) -> None:
        if entry.is_dir:
            self.navigate(entry.path)
            self.folderOpened.emit(self, entry.path)
        else:
            self.openFile.emit(self, entry)

    def hit_index(self, view: QAbstractItemView, position: QPoint) -> QModelIndex:
        """El archivo bajo ese punto. Solo cuenta su nombre, no el resto de la fila o de la celda."""
        return view.name_index_at(position)

    def _context_menu(self, view: QAbstractItemView, position: QPoint) -> None:
        index = self.hit_index(view, position)
        target = view.viewport().mapToGlobal(position)
        if not index.isValid():
            self.folderMenu.emit(self, target)
            return
        entry = self.model.entry(index.row())
        if entry is not None and entry.path not in {e.path for e in self.selected_entries()}:
            self.select_paths([entry.path])
        self.fileMenu.emit(self, target)

    def _keyboard_menu(self) -> None:
        """Tecla de menú o Mayús+F10: menú de los seleccionados o, si no hay ninguno, de la carpeta."""
        view = self.current_view
        current = view.currentIndex()
        if self.selected_entries() and current.isValid():
            area = view.name_rect(current)
            self.fileMenu.emit(self, view.viewport().mapToGlobal(area.center()))
        else:
            self.folderMenu.emit(self, view.viewport().mapToGlobal(QPoint(8, 8)))

    def dragEnterEvent(self, event) -> None:
        """Lo que no sea la lista, como la barra del panel o su fila de estado: soltar ahí es soltar en su carpeta."""
        if self._panel_decider.enter(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if not self._panel_decider.paths:
            self._panel_decider.begin(event)
        show_operation(event, self._panel_decider.operation(event, self.path))

    def dropEvent(self, event) -> None:
        self._panel_decider.begin(event)
        operation = self._panel_decider.operation(event, self.path)
        ask = self._panel_decider.take_right_button()
        if operation is None:
            event.ignore()
            return
        accept_drop(event)
        paths = self._panel_decider.paths
        QTimer.singleShot(0, lambda: self._dropped(paths, None, operation == "move", ask))

    def _dropped(self, paths: list[str], target: str | None, move: bool, ask: bool = False) -> None:
        (self.filesDroppedMenu if ask else self.filesDropped).emit(self, paths, target, move)

    def _chevron_hit(self, view: QAbstractItemView, pos: QPoint) -> bool:
        """Si el clic cae en la flecha de una carpeta o de un comprimido, lo despliega o lo pliega."""
        if view is self.thumbs and not view.list_mode:
            return False
        index = view.indexAt(pos)
        if not index.isValid() or index.column() != 0:
            return False
        entry = self.model.entry(index.row())
        if entry is None or not self.model.can_unfold(entry):
            return False
        left = view.visualRect(index).left() + entry.depth * INDENT
        if not left <= pos.x() < left + CHEVRON:
            return False
        self.model.set_expanded(entry, not self.model.is_expanded(entry.path))
        return True

    def _handle_hover(self, watched, event) -> bool:
        """Devuelve True si el evento era la petición de tooltip y ya se atendió."""
        kind = event.type()
        viewports = (self.details.viewport(), self.thumbs.viewport())
        if kind == QEvent.Type.ToolTip and self._lasso is not None:
            return True  # mientras se selecciona, una tarjeta encima estorbaría
        if kind == QEvent.Type.ToolTip and watched in viewports:
            view = self.details if watched is viewports[0] else self.thumbs
            under = view.indexAt(event.pos())
            meaning, place = badge_at(view, under.row(), event.pos()) if under.isValid() else ("", QRect())
            if meaning:  # sobre una marca: qué significa, en lugar de la tarjeta; se va al salir de la marca
                self.hover_card.dismiss()
                QToolTip.showText(event.globalPos(), meaning, watched, place)
                return True
            QToolTip.hideText()  # fuera de la marca no debe quedar lo que dijo
        if kind == QEvent.Type.ToolTip and watched is viewports[1]:
            index = self.hit_index(self.thumbs, event.pos())
            entry = self.model.entry(index.row()) if index.isValid() else None
            # Un nombre recortado en la lista se ve entero en la tarjeta; sin ella, en una descripción emergente.
            if entry is not None and self.name_is_cut(index) and (not self.hover_enabled or remote.is_remote(entry.path)):
                QToolTip.showText(event.globalPos(), entry.display_name, self.thumbs.viewport())
                return True
        if kind == QEvent.Type.ToolTip and watched in viewports and self.hover_enabled:
            view = self.details if watched is viewports[0] else self.thumbs
            index = self.hit_index(view, event.pos())
            entry = self.model.entry(index.row()) if index.isValid() else None
            if entry is None or remote.is_remote(entry.path):  # la tarjeta lee el archivo: del servidor sería descargarlo
                self.hover_card.dismiss()
            else:
                self._hover_row = index.row()
                self.hover_card.show_hidden = self.show_hidden
                self.hover_card.show_for(entry, event.globalPos())
            return True
        if not self.hover_card.current_path:
            return False
        if kind == QEvent.Type.MouseMove and watched in viewports:
            view = self.details if watched is viewports[0] else self.thumbs
            if self.hit_index(view, event.position().toPoint()).row() != self._hover_row:
                self.hover_card.dismiss()
        elif kind in (QEvent.Type.Leave, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel, QEvent.Type.KeyPress,
                      QEvent.Type.Hide):
            self.hover_card.dismiss()
        return False

    # --- buscar al escribir ---
    def begin_find(self, text: str = "") -> None:
        bar = self.find_bar
        if bar.isHidden():
            bar.edit.blockSignals(True)
            bar.edit.clear()
            bar.edit.blockSignals(False)
            bar.show()
        self._find_path = self.path
        bar.edit.setFocus()
        bar.edit.insert(text)

    def end_find(self, focus_list: bool = True) -> None:
        bar = self.find_bar
        if bar.isHidden():
            return
        had_focus = bar.edit.hasFocus()
        bar.hide()
        bar.pin.setChecked(False)
        self._set_find_text("")
        self._find_matches = []
        if focus_list or had_focus:
            self.focus_list()

    def _set_find_text(self, text: str) -> None:
        self.details.find_text = self.thumbs.find_text = text.lower()
        self.current_view.viewport().update()

    def _update_find_count(self) -> None:
        bar = self.find_bar
        row = self.current_view.currentIndex().row()
        position = self._find_matches.index(row) + 1 if row in self._find_matches else 0
        bar.count.setText(f"{position} / {len(self._find_matches)}")
        no_match = bool(bar.edit.text()) and not self._find_matches
        if bar.property("noMatch") != no_match:
            bar.setProperty("noMatch", no_match)
            bar.edit.style().unpolish(bar.edit)
            bar.edit.style().polish(bar.edit)

    def _find_changed(self, text: str, move: bool = True) -> None:
        self._set_find_text(text)
        needle = text.lower()
        model = self.model
        self._find_matches = []
        if needle:
            for row in range(model.rowCount()):
                entry = model.entry(row)
                if entry is not None and needle in entry.display_name.lower():
                    self._find_matches.append(row)
        current = self.current_view.currentIndex().row()
        if move and self._find_matches and current not in self._find_matches:
            self._go_to_row(next((row for row in self._find_matches if row > current), self._find_matches[0]))
        self._update_find_count()

    def _go_to_row(self, row: int) -> None:
        index = self.model.index(row, 0)
        self.details.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
        self.current_view.scrollTo(index)

    def find_step(self, step: int) -> None:
        """Salta a otra coincidencia, y al llegar al final vuelve a empezar."""
        matches = self._find_matches
        if not matches:
            return
        current = self.current_view.currentIndex().row()
        if current in matches:
            target = matches[(matches.index(current) + step) % len(matches)]
        else:
            later = [row for row in matches if (row > current) == (step > 0) and row != current]
            target = (later[0] if step > 0 else later[-1]) if later else matches[0 if step > 0 else -1]
        self._go_to_row(target)
        self._update_find_count()

    def _find_after_load(self) -> None:
        """Al cambiar de carpeta la búsqueda se cierra, salvo si se pidió mantenerla. Al actualizarse la misma, sigue."""
        if self.find_bar.isHidden():
            return
        if self.path != self._find_path and not self.find_bar.pin.isChecked():
            self.end_find(focus_list=False)
            return
        moved = self.path != self._find_path
        self._find_path = self.path
        self._find_changed(self.find_bar.edit.text(), move=moved)

    def _find_key(self, event) -> bool:
        key = event.key()
        back = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        steps = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1, Qt.Key.Key_PageUp: -FIND_PAGE, Qt.Key.Key_PageDown: FIND_PAGE, Qt.Key.Key_F3: -1 if back else 1}
        if key == Qt.Key.Key_Escape:
            self.end_find()
        elif key in steps:
            self.find_step(steps[key])
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            index = self.current_view.currentIndex()
            opens = index.isValid() and index.row() in self._find_matches
            self.end_find()
            if opens:
                self._activate_index(index)
        else:
            return False
        return True

    def _starts_find(self, event) -> bool:
        """Una letra o un símbolo sin Ctrl ni Alt. Los dos a la vez son AltGr: con ella se escriben caracteres como @ o €."""
        text = event.text()
        if not text or not text.isprintable() or text == " ":
            return False
        modifiers = event.modifiers()
        ctrl, alt = bool(modifiers & Qt.KeyboardModifier.ControlModifier), bool(modifiers & Qt.KeyboardModifier.AltModifier)
        return ctrl == alt and not modifiers & Qt.KeyboardModifier.MetaModifier

    def eventFilter(self, watched, event) -> bool:
        if self._handle_hover(watched, event):
            return True
        kind = event.type()
        if kind == QEvent.Type.Resize and watched is self.details.viewport():
            self._fit_name()  # el panel cambia de ancho, o aparece o desaparece la barra de desplazamiento
        if watched is self.find_bar.edit:
            if kind == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_F3:
                event.accept()  # en la ventana, F3 es otra cosa; aquí es la siguiente coincidencia
                return True
            if kind == QEvent.Type.KeyPress:
                return self._find_key(event)
            if (kind == QEvent.Type.FocusOut and not self.find_bar.pin.isChecked()
                    and event.reason() in (Qt.FocusReason.MouseFocusReason, Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)):
                self.end_find(focus_list=False)
            return False
        view = self.details if watched is self.details.viewport() else (self.thumbs if watched is self.thumbs.viewport() else None)
        if view is not None:
            if kind == QEvent.Type.MouseMove:
                if self._lasso is not None:
                    if event.buttons() & Qt.MouseButton.LeftButton:
                        self._lasso.move(event.position().toPoint())
                    else:  # se soltó fuera de la ventana, o al cambiar a otra
                        self._end_lasso()
                    return True
                position = event.position().toPoint()
                hovered = view.name_index_at(position)
                if hovered.row() != view.hover_row:
                    self.hoveredEntryChanged.emit(self.model.entry(hovered.row()) if hovered.isValid() else None)
                view.set_hover_row(hovered.row())
                if view.single_click:  # la mano dice que un clic lo abre; sobre la marca, que lo selecciona
                    if hovered.isValid() and not view.marker_at(hovered, position):
                        view.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
                    else:
                        view.viewport().unsetCursor()
            elif kind == QEvent.Type.Leave:
                if view.hover_row != -1:
                    self.hoveredEntryChanged.emit(None)
                view.set_hover_row(-1)
            elif kind == QEvent.Type.MouseButtonRelease and self._lasso is not None and event.button() == Qt.MouseButton.LeftButton:
                self._end_lasso()
                return True
            elif kind == QEvent.Type.MouseButtonRelease and self._swallow_release and event.button() == Qt.MouseButton.LeftButton:
                # La pulsación ya se atendió aquí: la lista no debe tomar su soltar por un clic sobre el archivo.
                self._swallow_release = False
                return True
            elif kind == QEvent.Type.MouseButtonDblClick and view.single_click:
                return True  # el primer clic ya abrió
            elif (kind == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton
                    and not view.name_index_at(event.position().toPoint()).isValid()):
                return True  # fuera del nombre, un doble clic no abre nada
        if kind == QEvent.Type.FocusIn:
            if watched in (self.details, self.thumbs):
                self.activated.emit(self)
        elif kind == QEvent.Type.MouseButtonPress:
            self.activated.emit(self)
            if event.button() == Qt.MouseButton.BackButton:
                self.back()
                return True
            if event.button() == Qt.MouseButton.ForwardButton:
                self.forward()
                return True
            if event.button() == Qt.MouseButton.RightButton:
                # Fuera de un nombre el menú es el de la carpeta: la selección no debe cambiar.
                if view is not None and not self.hit_index(view, event.position().toPoint()).isValid():
                    return True
            if view is not None and event.button() == Qt.MouseButton.LeftButton:
                position = event.position().toPoint()
                if self._chevron_hit(view, position):
                    self._swallow_release = True
                    return True
                marked = view.name_index_at(position) if view.single_click else QModelIndex()
                if marked.isValid() and view.marker_at(marked, position):
                    view.selectionModel().select(marked, QItemSelectionModel.SelectionFlag.Toggle | QItemSelectionModel.SelectionFlag.Rows)
                    view.selectionModel().setCurrentIndex(marked, QItemSelectionModel.SelectionFlag.NoUpdate)
                    view.viewport().update()
                    view.setFocus()
                    self._swallow_release = True
                    return True
                if not view.name_index_at(position).isValid():
                    # Solo se selecciona pulsando el nombre. Fuera de él, se quita la selección (Ctrl y Mayús la conservan).
                    keep = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
                    if not event.modifiers() & keep:
                        self.select_none()
                    self._end_lasso()
                    self._lasso = Lasso(view, position, event.modifiers())
                    view.setFocus()
                    return True
        elif kind == QEvent.Type.KeyPress and watched is self.filter_edit and event.key() == Qt.Key.Key_Escape:
            self.filter_edit.clear()
            self.filter_edit.hide()
            self.current_view.setFocus()
            return True
        elif (kind == QEvent.Type.KeyPress and watched in (self.details, self.thumbs) and self._starts_find(event)
              and self.current_view.state() != QAbstractItemView.State.EditingState):
            self.begin_find(event.text())
            return True
        elif kind == QEvent.Type.KeyPress and watched in (self.details, self.thumbs):
            shift_f10 = event.key() == Qt.Key.Key_F10 and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            if event.key() == Qt.Key.Key_Menu or shift_f10:
                self._keyboard_menu()
                return True
            if event.key() == Qt.Key.Key_Backspace:
                self.up()
                return True
            if event.key() == Qt.Key.Key_Return and not self.current_view.state() == QAbstractItemView.State.EditingState:
                index = self.current_view.currentIndex()
                if index.isValid():
                    self._activate_index(index)
                return True
            if watched is self.details and event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Left):
                entry = self.current_entry()
                if entry is not None and self.model.can_unfold(entry):
                    wanted = event.key() == Qt.Key.Key_Right
                    if wanted != self.model.is_expanded(entry.path):
                        self.model.set_expanded(entry, wanted)
                        return True
        return super().eventFilter(watched, event)

    def _end_lasso(self) -> None:
        if self._lasso is not None:
            self._lasso.finish()
            self._lasso = None

    def focus_list(self) -> None:
        self.current_view.setFocus()

    def dispose(self) -> None:
        """Se llama antes de destruir la vista, para ignorar las cargas que sigan en curso."""
        self._refresh_timer.stop()
        self.hover_card.dismiss()
        self.model.ignore_pending()

    def _fill_history_menu(self) -> None:
        self._history_menu.clear()
        self.build_recent_menu(self._history_menu)

    def _fill_thumb_size_menu(self) -> None:
        self._thumb_size_menu.clear()
        current = self.thumbs.thumb_size
        for size in THUMB_SIZES:
            action = self._thumb_size_menu.addAction(tr("{size} píxeles", size=size))
            action.setData(size)
            action.setCheckable(True)
            action.setChecked(size == current)
            action.triggered.connect(lambda _c=False, s=size: self.commandRequested.emit(self, f"Set THUMBNAILSIZE={s}"))

    def build_recent_menu(self, menu: QMenu) -> None:
        seen: set[str] = set()
        for index in range(len(self._history) - 1, -1, -1):
            path = self._history[index]
            if path not in seen:
                seen.add(path)
                action = menu.addAction(folder_icon(path), location_label(path))
                action.setData(path)
                action.triggered.connect(lambda _=False, i=index: self._jump_history(i))

    def build_history_menu(self, parent: QMenu, forward: bool) -> None:
        indices = range(self._history_pos + 1, len(self._history)) if forward else range(self._history_pos - 1, -1, -1)
        for index in indices:
            action = parent.addAction(self._history[index])
            action.triggered.connect(lambda _=False, i=index: self._jump_history(i))

    def _jump_history(self, index: int) -> None:
        self._history_pos = index
        self.navigate(self._history[index], add_history=False)
