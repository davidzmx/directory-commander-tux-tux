"""Modelo de la lista de archivos: carga asíncrona, carpetas desplegables y miniaturas."""
from __future__ import annotations

import os
import shutil
from collections import OrderedDict

from PySide6.QtCore import QAbstractTableModel, QBuffer, QFileInfo, QIODevice, QMimeData, QModelIndex, QPointF, QRect, QRectF, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QImage, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFileIconProvider

from ..core import ai_metadata, archive, file_metadata, file_styles, file_tags, file_type_colors, folder_colors, fsops, git_tools, media_info, qbittorrent, remote, windows_shell
from ..core.drives import DRIVE_GROUPS
from ..core.listing import (COMPUTER_PATH, Entry, format_size, format_time, has_visible_entries, is_virtual, list_dir, matches_content_type, matches_filter,
                            sort_entries)
from . import clipboard, pdf_render, theme
from .background import run_bg
from .drag_drop import path_url
from .tinted import tinted
from ..core.i18n import tr

EntryRole = Qt.ItemDataRole.UserRole + 1
GenerationRole = Qt.ItemDataRole.UserRole + 2  # (prompt, workflow, programa) de una imagen o un vídeo generado con IA, o None
GitRole = Qt.ItemDataRole.UserRole + 3  # (estado de git, si es el de lo que contiene una carpeta), o None
TorrentRole = Qt.ItemDataRole.UserRole + 4  # TorrentStatus de qBittorrent para el archivo o carpeta, o None
StyleBackgroundRole = Qt.ItemDataRole.UserRole + 6  # QColor del fondo del estilo propio, que va solo detrás del nombre, o None
TagsRole = Qt.ItemDataRole.UserRole + 5  # ((nombre, color, símbolo o ""), ...) de las etiquetas del archivo, en el orden de la lista de etiquetas
TAG_FILTER_PREFIX = "tag:"  # en el filtro de contenido, «tag:Revisado» deja solo lo que lleva esa etiqueta
# «Etiquetas» va la última: los anchos guardados y alguna cuenta dependen de la posición de las demás.
COLUMNS = (("name", tr("Nombre")), ("size", tr("Tamaño")), ("type", tr("Tipo")), ("modified", tr("Modificación")), ("attrs", tr("Atrib")),
           ("free", tr("Espacio Libre")), ("used", tr("Porcentaje Usado")), ("filesystem", tr("Sistema de Archivos")), ("location", tr("Ubicación")),
           *((key, tr(label)) for key, label in file_metadata.COLUMNS), ("tags", tr("Etiquetas")))
_METADATA = set(file_metadata.KEYS)
COLUMN_KEYS = [key for key, _label in COLUMNS]


def read_tags(entries) -> dict[str, tuple[str, ...]]:
    """Las etiquetas de esos elementos, de los que pueden tenerlas. Lee el disco: desde un hilo de fondo."""
    store = file_tags.store()
    if store is None:
        return {}
    found = {}
    for entry in entries:
        if entry.is_drive or entry.is_group or entry.in_archive or not file_tags.can_have_tags(entry.path):
            continue
        tags = store.read(entry.path)
        if tags:
            found[entry.path] = tags
    return found


def read_styles(entries) -> dict[str, str]:
    """Los estilos propios de esos elementos. Lee el disco: desde un hilo de fondo."""
    store = file_styles.store()
    if store is None:
        return {}
    found = {}
    for entry in entries:
        if entry.is_drive or entry.is_group or entry.in_archive or not file_tags.can_have_tags(entry.path):
            continue
        style = store.read(entry.path)
        if style:
            found[entry.path] = style
    return found


def tags_sort_key(known: dict[str, tuple[str, ...]]):
    """Por etiquetas: lo que no tiene ninguna, al final; lo demás, por el texto de sus etiquetas."""
    return lambda entry: (", ".join(known.get(entry.path, ())).casefold() or "\uffff", entry.natkey)


def _image_size(path: str) -> tuple[int, int]:
    """Las medidas de una imagen, leyendo solo su cabecera. (0, 0) si no se sabe."""
    size = QImageReader(path).size()
    return (size.width(), size.height()) if size.isValid() else (0, 0)
IMAGE_EXTENSIONS = {bytes(f).decode().lower() for f in QImageReader.supportedImageFormats()}
THUMB_SIZE = 128
MAX_THUMB_FILE = 200 * 1024 * 1024
MAX_REMEMBERED_MARKS = 100_000
FOLDER_PREVIEW_IMAGES = 4
MAX_FOLDER_SCAN = 2000  # en una carpeta enorme no se recorre todo para encontrar sus imágenes
MAX_CACHED_PREVIEWS = 2000

_icons = QFileIconProvider()
_ext_cache: dict[str, QIcon] = {}
_folder_icon: QIcon | None = None
_file_icon: QIcon | None = None
_path_icon_cache: OrderedDict = OrderedDict()
MAX_PATH_ICONS = 3000
OWN_ICON_EXTENSIONS = ("exe", "lnk", "ico", "appimage", "desktop")  # cada archivo con su icono: no vale el de su extensión
# En Windows, el icono propio de un .exe o un acceso directo puede tardar segundos la primera vez: se pide aparte y se recuerda
# para todas las pestañas. Mientras llega, el genérico.
_own_icon_pool = QThreadPool()
_own_icon_pool.setMaxThreadCount(2)
_own_icons: OrderedDict = OrderedDict()
MAX_OWN_ICONS = 5000
_thumb_pool = QThreadPool()
_thumb_pool.setMaxThreadCount(max(2, (os.cpu_count() or 4) // 2))
_video_pool = QThreadPool()  # aparte: cada vídeo tarda un segundo, y las imágenes no deben esperar a que terminen
_video_pool.setMaxThreadCount(2)
# Se conservan al volver a leer la carpeta y al cambiar de pestaña: los de los vídeos cuestan, y los de las carpetas leen varias imágenes.
_video_thumbs: OrderedDict = OrderedDict()
_folder_thumbs: OrderedDict = OrderedDict()
_pdf_thumbs: OrderedDict = OrderedDict()
_pending_previews: set = set()


def _remember(cache: OrderedDict, key, value) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > MAX_CACHED_PREVIEWS:
        cache.popitem(last=False)


def generation_text(marks) -> str:
    """«ComfyUI · prompt y workflow»: lo que dicen las marcas, para la descripción emergente."""
    if not marks:
        return ""
    has_prompt, workflow, tool, model = (tuple(marks) + ("",))[:4]
    if not has_prompt and not workflow:
        text = tr("Generada con IA ({tool})", tool=tool) if tool else tr("Generada con IA")
        return text + ("\n" + tr("Modelo: {model}", model=model) if model else "")
    carries = tr("prompt y workflow") if has_prompt and workflow else tr("prompt") if has_prompt else tr("workflow")
    text = tr("Generada con IA ({tool}): lleva {carries}", tool=tool, carries=carries) if tool else tr("Generada con IA: lleva {carries}", carries=carries)
    return text + ("\n" + tr("Modelo: {model}", model=model) if model else "")


def torrent_text(status: qbittorrent.TorrentStatus | None) -> str:
    """Descripción emergente de una marca de qBittorrent."""
    if status is None:
        return ""
    if status.completed:
        state = tr("Completado (pausado)") if status.paused else tr("Completado")
    else:
        pct = int(round(max(0.0, min(1.0, status.progress)) * 100))
        state = tr("Incompleto ({pct} %, pausado)", pct=pct) if status.paused else tr("Descargando ({pct} %)", pct=pct)
    if status.name:
        return tr("qBittorrent: {state} — {name}", state=state, name=status.name)
    return tr("qBittorrent: {state}", state=state)


def decorate_video(image: QImage, duration: float, frames: int) -> QImage:
    """Las líneas entre los cuatro fotogramas y la duración en la esquina de abajo, sobre un fondo oscuro."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    if frames == 4:
        painter.setPen(QPen(QColor(255, 255, 255, 200), 1))
        painter.drawLine(image.width() // 2, 0, image.width() // 2, image.height())
        painter.drawLine(0, image.height() // 2, image.width(), image.height() // 2)
    if duration > 0:
        font = QFont()
        font.setPixelSize(max(9, min(13, image.height() // 7)))
        font.setBold(True)
        metrics = QFontMetrics(font)
        text = media_info.format_duration(duration)
        badge = QRectF(2, image.height() - metrics.height() - 3, metrics.horizontalAdvance(text) + 8, metrics.height() + 1)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 170))
        painter.drawRoundedRect(badge, 3, 3)
        painter.setPen(QColor("#ffffff"))
        painter.setFont(font)
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    return image


def folder_with_images(folder: QIcon, images: list[QImage], side: int) -> QIcon:
    """El icono de la carpeta con sus primeras imágenes dentro, de una a cuatro, en una cuadrícula sobre el cuerpo de la carpeta."""
    canvas = QPixmap(side, side)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    folder.paint(painter, QRect(0, 0, side, side))
    body = QRectF(side * 0.13, side * 0.33, side * 0.74, side * 0.5)
    columns = 1 if len(images) == 1 else 2
    rows = 1 if len(images) <= 2 else 2
    gap = max(2.0, side / 40)
    cell_width, cell_height = (body.width() - gap * (columns - 1)) / columns, (body.height() - gap * (rows - 1)) / rows
    for number, image in enumerate(images[:FOLDER_PREVIEW_IMAGES]):
        cell = QRectF(body.left() + (number % columns) * (cell_width + gap), body.top() + (number // columns) * (cell_height + gap), cell_width, cell_height)
        size = image.size().scaled(int(cell.width()) - 2, int(cell.height()) - 2, Qt.AspectRatioMode.KeepAspectRatio)
        target = QRectF(0, 0, size.width(), size.height())
        target.moveCenter(cell.center())
        painter.fillRect(target.adjusted(-1, -1, 1, 1), QColor(255, 255, 255, 230))
        painter.drawImage(target, image)
    painter.end()
    return QIcon(canvas)


def image_reader(path: str, in_archive: bool = False) -> QImageReader:
    """El lector de una imagen, del disco, de dentro de un comprimido o de un servidor. Si es demasiado grande, no da imagen."""
    if not in_archive and not remote.is_remote(path):
        return QImageReader(path)
    try:
        data = remote.read_bytes(path, MAX_THUMB_FILE) if remote.is_remote(path) else archive.read_member(path, MAX_THUMB_FILE)
    except OSError:
        data = None
    if data is None:
        return QImageReader()
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.source = buffer  # el lector no se queda con él, y lo necesita mientras lee
    return reader


def folder_icon(path: str) -> QIcon:
    """El icono propio de una carpeta que existe: Descargas, Documentos, una unidad, Este equipo…"""
    if path == COMPUTER_PATH:
        return _icons.icon(QFileIconProvider.IconType.Computer)
    return _icons.icon(QFileInfo(path))


def icon_for(entry: Entry) -> QIcon:
    global _folder_icon, _file_icon
    if entry.is_drive:
        return _icons.icon(QFileInfo(entry.path))
    if entry.is_dir:
        if _folder_icon is None:
            _folder_icon = _icons.icon(QFileIconProvider.IconType.Folder)
        return _folder_icon
    ext = entry.extension
    if ext:
        cached = _ext_cache.get(ext)
        if cached is not None:
            return cached
    else:
        # En Linux muchos ejecutables, scripts y archivos no llevan extensión.
        # Guardamos en caché por (ruta, mtime) para respetar su icono real sin consultar a disco en cada repintado.
        key = (entry.path, entry.mtime)
        cached = _path_icon_cache.get(key)
        if cached is not None:
            _path_icon_cache.move_to_end(key)
            return cached

    if _file_icon is None:
        _file_icon = _icons.icon(QFileIconProvider.IconType.File)

    if os.path.exists(entry.path):
        icon = _icons.icon(QFileInfo(entry.path))
    else:  # miembro de un comprimido
        icon = _file_icon
    if icon is not _file_icon and not has_visible_pixels(icon):
        # Windows a veces no da el icono (ocupado, por ejemplo, mientras se copia): no se guarda, o todos los archivos con esa
        # extensión se verían sin icono hasta cerrar el programa. Mientras, el genérico; la próxima vez se vuelve a pedir.
        return _file_icon

    if ext:
        if ext not in OWN_ICON_EXTENSIONS:  # estos tienen icono propio
            _ext_cache[ext] = icon
    else:
        _path_icon_cache[key] = icon
        while len(_path_icon_cache) > MAX_PATH_ICONS:
            _path_icon_cache.popitem(last=False)

    return icon


_dimmed: OrderedDict = OrderedDict()
DIMMED_OPACITY = 0.45


def dimmed(icon):
    """El mismo icono, medio transparente: lo cortado que aún no se ha pegado."""
    if not isinstance(icon, QIcon) or icon.isNull():
        return icon
    key = icon.cacheKey()
    cached = _dimmed.get(key)
    if cached is not None:
        _dimmed.move_to_end(key)
        return cached
    faded = QIcon()
    for size in icon.availableSizes() or [QSize(16, 16), QSize(32, 32), QSize(48, 48)]:
        source = icon.pixmap(size)
        canvas = QPixmap(source.size())
        canvas.setDevicePixelRatio(source.devicePixelRatio())
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setOpacity(DIMMED_OPACITY)
        painter.drawPixmap(0, 0, source)
        painter.end()
        faded.addPixmap(canvas)
    _dimmed[key] = faded
    while len(_dimmed) > 4000:
        _dimmed.popitem(last=False)
    return faded


def has_visible_pixels(icon: QIcon) -> bool:
    """Si el icono se ve: uno nulo, o uno con todos sus píxeles transparentes, es como no tenerlo."""
    if icon is None or icon.isNull():
        return False
    image = icon.pixmap(QSize(16, 16)).toImage()
    if image.isNull():
        return False
    return any(image.pixelColor(x, y).alpha() > 0 for y in range(0, image.height(), 2) for x in range(0, image.width(), 2))


def has_own_icon(entry: Entry) -> bool:
    """Un archivo del equipo cuyo icono es solo suyo: un programa, un acceso directo, un icono o uno sin extensión."""
    return (not entry.is_dir and not entry.is_drive and not entry.in_archive and not remote.is_remote(entry.path)
            and (entry.extension in OWN_ICON_EXTENSIONS or not entry.extension))


def _read_own_icon(path: str) -> list[QImage]:
    """En segundo plano: QImage se puede crear fuera del hilo de la ventana; QIcon y QPixmap, no."""
    images = []
    for handle in windows_shell.file_icon_handles(path):
        images.append(QImage.fromHICON(handle))
        windows_shell.destroy_icon(handle)
    return [image for image in images if not image.isNull()]


class FileModel(QAbstractTableModel):
    loadFinished = Signal(str)  # mensaje de error, vacío si fue bien
    aboutToRename = Signal()
    renameFailed = Signal(str)
    renamed = Signal(str, str)
    sizesChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.path = ""
        self._all: list[Entry] = []
        self._rows: list[Entry] = []
        self._entries: list[Entry] = []
        self._filter = ""
        self._content_types: tuple[str, ...] = ()
        self._sort_column = "name"
        self._sort_reverse = False
        self.folder_sort: tuple[str, bool] | None = None  # (columna, al revés) de las carpetas, si van por su cuenta
        self._generation = 0
        self._loading = None
        self.show_thumbnails = False
        self.can_expand = True
        self.show_hidden = False
        self.free_space: int | None = None
        self.device: int | None = None  # el disco de la carpeta: el espacio libre de otro disco se ve en su panel
        self.total_space: int | None = None
        self._thumbs: dict[str, QIcon] = {}
        self._thumb_pending: set[str] = set()
        self.thumb_size = THUMB_SIZE
        self.video_thumbnails = "four"  # four, one u off
        self.folder_previews = True
        self.generation_marks = False  # se muestran con su botón de la barra
        self.git_marks = True
        self._git_states: tuple = ({}, {}, ())  # archivos, carpetas con cambios dentro, carpetas ignoradas
        self.torrent_marks = False
        self.torrent_mark_kinds = "completed"  # completed o both
        self._torrent_states: dict[str, qbittorrent.TorrentStatus] = {}
        self.generation_kinds = "both"  # both, prompt o workflow
        self.reloading = False
        self._own_icons_pending: set[tuple] = set()
        self.ffmpeg_dir = ""
        self._generated: dict[tuple, bool] = {}  # por (ruta, fecha de modificación): sigue valiendo al volver a leer la carpeta
        self._generated_pending: set[tuple] = set()
        self._metadata: dict[tuple, file_metadata.FileMetadata | None] = {}  # por (ruta, fecha, tamaño), como las marcas
        self._metadata_pending: set[tuple] = set()
        self._resort_timer = None
        self._dir_sizes: dict[str, int] = {}
        self._expanded: set[str] = set()
        # Las que se están desplegando: si la carpeta se vuelve a leer mientras tanto, la lectura nueva las incluye y no se pierden.
        self._expanding: set[str] = set()
        self._children: dict[str, list[Entry]] = {}
        self._childless: set[str] = set()  # carpetas que se sabe que no tienen nada que desplegar
        self._probing = None
        self._in_archive = False
        self.expandable = True
        self.unfold_archives = True
        self.remote_previews = False  # miniaturas de un servidor: descargan cada imagen
        self.check_mode = False
        self.checked: set[str] = set()
        self.friendly_dates = "off"
        self._tags: dict[str, tuple[str, ...]] = {}  # ruta: sus etiquetas, leídas al cargar la carpeta
        self.tag_list: list[dict] = []  # las etiquetas definidas, en su orden: dan el color y cuál manda
        self._tag_palette: dict[str, str] = {}
        self._tag_symbols: dict[str, str] = {}
        self.tag_color_names = False  # el nombre del color de su primera etiqueta
        self.type_colors = None  # file_type_colors.TypeColors del tema actual, o None si están desactivados
        self._styles: dict[str, str] = {}  # ruta: su estilo propio («#e03131,bold»), leído al cargar la carpeta
        self.styles_whole_row = False  # en detalles, el estilo propio en toda la fila y no solo en el nombre
        self.folder_icon_colors: dict[str, str] = {}  # ruta comparable → color, de las carpetas con color propio y el icono teñido
        self._readable: dict[tuple, str] = {}

    def set_friendly_dates(self, mode: str) -> None:
        self.friendly_dates = mode
        if self._rows:
            self.dataChanged.emit(self.index(0, 3), self.index(len(self._rows) - 1, 3))

    # --- etiquetas y colores de los nombres ---
    def tags_of(self, entry: Entry) -> tuple[str, ...]:
        """Las etiquetas de un elemento, en el orden de la lista de etiquetas."""
        tags = self._tags.get(entry.path)
        return file_tags.ordered(tags, self.tag_list) if tags else ()

    def name_color(self, entry: Entry, faded: bool = False) -> str | None:
        """El color del nombre que no es el de serie: el de su primera etiqueta, si se pide, y si no el de su tipo.
        Lo atenuado (oculto o ignorado por git) sigue atenuado, salvo una regla de tipo que diga lo contrario."""
        if entry.is_drive or entry.is_group:
            return None
        if self.tag_color_names and not faded:
            tags = self.tags_of(entry)
            if tags:
                return file_tags.color_of(tags[0], self._tag_palette)
        if self.type_colors is not None and not entry.is_dir:
            found = self.type_colors.match(entry.name)
            if found and (not faded or found[1]):
                return found[0]
        return None

    def style_of(self, entry: Entry) -> str:
        return self._styles.get(entry.path, "")

    def style_background(self, entry: Entry) -> str | None:
        found = file_styles.parts(self._styles.get(entry.path, ""))
        return found["background"] or None

    def style_color(self, entry: Entry, on_background: bool = False) -> str | None:
        """El color del estilo propio, ajustado al tema para que se lea; el atenuado, si lo pide. None: no fija color.
        `on_background`: el del nombre, que va sobre el fondo del estilo si tiene; entonces se usa tal cual (o negro o blanco,
        el que se lea sobre él), porque los dos se eligen juntos."""
        style = self._styles.get(entry.path)
        if not style:
            return None
        found = file_styles.parts(style)
        if on_background and found["background"]:
            return found["color"] or file_styles.text_on(found["background"])
        t = theme.current()
        if found["faded"]:
            return t.dim
        if not found["color"]:
            return None
        key = (found["color"], t.list_source, t.text)
        if key not in self._readable:
            self._readable[key] = file_type_colors.readable(found["color"], t.list_source, t.text)
        return self._readable[key]

    def style_font(self, entry: Entry) -> QFont | None:
        style = self._styles.get(entry.path)
        if not style:
            return None
        found = file_styles.parts(style)
        if not any(found[flag] for flag in ("bold", "italic", "underline", "strike")):
            return None
        font = QFont()
        font.setBold(found["bold"])
        font.setItalic(found["italic"])
        font.setUnderline(found["underline"])
        font.setStrikeOut(found["strike"])
        return font

    def set_folder_icon_colors(self, colors: dict[str, str]) -> None:
        """Las carpetas con color propio cuyo icono se tiñe (ver `folder_colors.own_colors`). Vacío: ninguna."""
        if colors != self.folder_icon_colors:
            self.folder_icon_colors = dict(colors)
            if self._rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 0), [Qt.ItemDataRole.DecorationRole])

    def folder_icon_color(self, entry: Entry) -> str | None:
        if not self.folder_icon_colors or not entry.is_dir or entry.is_drive or entry.is_group or entry.in_archive:
            return None
        return self.folder_icon_colors.get(folder_colors.key_of(entry.path))

    def set_styles_whole_row(self, whole_row: bool) -> None:
        if bool(whole_row) != self.styles_whole_row:
            self.styles_whole_row = bool(whole_row)
            if self._rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(COLUMNS) - 1))

    def update_styles(self, changes: dict[str, str]) -> None:
        """Los estilos que se acaban de poner o quitar a esas rutas. Los de otras carpetas no se apuntan."""
        listed = {entry.path for group in [self._all, *self._children.values()] for entry in group}
        changes = {path: style for path, style in changes.items() if path in listed}
        if not changes:
            return
        for path, style in changes.items():
            if style:
                self._styles[path] = style
            else:
                self._styles.pop(path, None)
        if file_styles.STYLE_FILTER_KEY in self._content_types:
            self._rebuild()
            return
        for path in changes:
            row = self.row_of(path)
            if row >= 0:
                self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))

    def set_name_colors(self, type_colors, tag_list, tag_color_names: bool) -> None:
        """Los colores por tipo (ya preparados para el tema) y las etiquetas definidas. Repinta lo que se ve."""
        self.type_colors = type_colors
        self.tag_list = file_tags.clean(tag_list)
        self._tag_palette = file_tags.colors(self.tag_list)
        self._tag_symbols = file_tags.icons(self.tag_list)
        self.tag_color_names = bool(tag_color_names)
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(COLUMNS) - 1),
                                  [Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.DisplayRole, TagsRole])

    def update_tags(self, changes: dict[str, tuple[str, ...]]) -> None:
        """Las etiquetas que se acaban de poner o quitar a esas rutas. Las de otras carpetas no se apuntan."""
        listed = {entry.path for group in [self._all, *self._children.values()] for entry in group}
        changes = {path: tags for path, tags in changes.items() if path in listed}
        if not changes:
            return
        for path, tags in changes.items():
            if tags:
                self._tags[path] = tuple(tags)
            else:
                self._tags.pop(path, None)
        if any(key.startswith(TAG_FILTER_PREFIX) for key in self._content_types) or self._sort_column == "tags":
            if self._sort_column == "tags":
                self._resort_all(self._sort_key("tags"))
            self._rebuild()
            return
        for path in changes:
            row = self.row_of(path)
            if row >= 0:
                self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))

    def known_tags(self) -> set[str]:
        """Las etiquetas que llevan los archivos leídos, también las que no están en la lista."""
        return {tag for tags in self._tags.values() for tag in tags}

    def set_check_mode(self, enabled: bool) -> None:
        self.layoutAboutToBeChanged.emit()
        self.check_mode = enabled
        if not enabled:
            self.checked.clear()
        self.layoutChanged.emit()

    def set_checked(self, paths, checked: bool = True) -> None:
        self.checked.update(paths) if checked else self.checked.difference_update(paths)
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 0),
                                  [Qt.ItemDataRole.CheckStateRole])

    def ignore_pending(self) -> None:
        self._generation += 1
        self._expanding.clear()
        if self._loading:
            self._loading.cancel()
            self._loading = None
        if self._probing:
            self._probing.cancel()
            self._probing = None

    # --- carga ---
    def load(self, path: str, show_hidden: bool = False, flat: bool = False, resort: bool = True, renamed: dict[str, str] | None = None) -> None:
        """`resort` en falso, al volver a leer la misma carpeta porque algo cambió en ella: lo que ya estaba no se mueve, y lo nuevo va al
        final. Así una descarga, una copia o un archivo que se guarda no reordenan la lista, con ella ordenada por fecha, mientras se mira."""
        self._generation += 1
        previous = {entry.path: position for position, entry in enumerate(self._all)} if not resort and path == self.path and not flat else None
        if previous is not None and renamed:
            previous.update({os.path.normpath(new): previous[os.path.normpath(old)] for old, new in renamed.items() if os.path.normpath(old) in previous})
        generation = self._generation
        if self._loading:
            self._loading.cancel()
        if self._probing:
            self._probing.cancel()
            self._probing = None
        column, reverse = self._sort_column, self._sort_reverse
        key = self._sort_key(column)
        folders = self._folder_order(path)
        self.show_hidden = show_hidden
        self.can_expand = self.expandable and not flat and not is_virtual(path)
        if path != self.path:
            self.checked.clear()
        if path != self.path or flat:
            self._dir_sizes.clear()
            self._expanded.clear()
            self._expanding.clear()
            self._children.clear()
            self._childless.clear()
        expanded = self._expanded | self._expanding
        unfolding = set(self._expanding)

        def work(sink):
            entries = list_dir(path, show_hidden, flat, lambda: sink.is_cancelled)
            lists = {}
            for folder in expanded:
                try:
                    lists[folder] = list_dir(folder, show_hidden)
                except OSError:
                    continue  # la carpeta ya no existe: deja de estar desplegada
            everything = [entry for group in [entries, *lists.values()] for entry in group] if path != COMPUTER_PATH else []
            tags, styles = read_tags(everything), read_styles(everything)
            order = tags_sort_key(tags) if column == "tags" else key
            entries = sort_entries(entries, column, reverse, order, folders)
            children = {folder: sort_entries(found, column, reverse, order, folders) for folder, found in lists.items()}
            try:
                local = not (remote.is_remote(path) or archive.split_archive_path(path))
                disk = (shutil.disk_usage(path), os.stat(path).st_dev) if local else None
            except OSError:
                disk = None
            return entries, children, disk, tags, styles

        self.path = path
        self._in_archive = path == COMPUTER_PATH or archive.split_archive_path(path) is not None
        self._loading = run_bg(
            work,
            on_done=lambda value: self._loaded(generation, value, previous, expanded, unfolding),
            on_error=lambda exc: self._failed(generation, exc),
        )

    def _loaded(self, generation: int, value, previous: dict[str, int] | None = None, expanded: set[str] | None = None,
                unfolding: set[str] | None = None) -> None:
        """`expanded`: las que se leyeron con la carpeta. `unfolding`: de ellas, las que aún se estaban desplegando. Las que se plegaron mientras
        tanto ya no están en ninguno de los dos conjuntos del modelo, y no vuelven a desplegarse."""
        if generation != self._generation:
            return
        requested = expanded or set()
        pending = (unfolding or set()) & self._expanding
        self._expanding -= requested  # las que se estaban desplegando ya vienen en esta lectura
        entries, children, disk, self._tags, self._styles = value
        if previous:
            known = sorted((entry for entry in entries if entry.path in previous), key=lambda entry: previous[entry.path])
            entries = known + [entry for entry in entries if entry.path not in previous]  # los nuevos, entre sí, en su orden
        self.free_space, self.total_space = (disk[0].free, disk[0].total) if disk else (None, None)
        self.device = disk[1] if disk else None
        self._loading = None
        self._thumbs.clear()
        self._thumb_pending.clear()
        for group in [entries, *children.values()]:
            for entry in group:
                if entry.path in self._dir_sizes:
                    entry.dir_size = self._dir_sizes[entry.path]
        self.reloading = True  # la misma carpeta o una nueva, leída otra vez: lo que se veía debe seguir viéndose
        self.beginResetModel()
        self._all = entries
        # Las que terminaron de desplegarse mientras se leía, y esta lectura no conocía: siguen desplegadas, con lo que se leyó de ellas.
        for path in self._expanded - requested:
            if path in self._children:
                children.setdefault(path, self._children[path])
        self._children = children
        self._childless.update(path for path in pending if path in children and not children[path])  # se desplegaba y está vacía
        self._expanded = (self._expanded | {path for path in pending if children.get(path)}) & set(children)
        self._rows = self._build_rows()
        self.endResetModel()
        self.reloading = False
        self.loadFinished.emit("")
        self._probe_folders([entry for group in [entries, *children.values()] for entry in group])

    @property
    def is_loading(self) -> bool:
        return self._loading is not None

    def update_drive_space(self, found: dict) -> None:
        """El espacio de cada unidad, sin volver a leer «Este equipo»: así no parpadea ni pierde lo seleccionado."""
        changed = False
        for entry in self._entries:
            space = found.get(entry.path) if entry.is_drive else None
            if space is not None and (entry.dir_size, entry.free_space) != space:
                entry.dir_size, entry.free_space = space
                changed = True
        if changed and self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(COLUMNS) - 1))

    def _probe_folders(self, entries: list[Entry]) -> None:
        """Mira en segundo plano qué carpetas están vacías, para quitarles la flecha. Mientras tanto la conservan: en una unidad de red puede tardar."""
        folders = [entry for entry in entries if entry.is_dir and not entry.is_drive]
        if not folders or not self.can_expand:
            return
        generation = self._generation
        show_hidden = self.show_hidden

        def work(sink):
            checked, empty = set(), set()
            for entry in folders:
                if sink.is_cancelled:
                    break
                checked.add(entry.path)
                if not has_visible_entries(entry, show_hidden):
                    empty.add(entry.path)
            return checked, empty

        self._probing = run_bg(work, on_done=lambda value: self._probed(generation, value))

    def _probed(self, generation: int, value) -> None:
        if generation != self._generation:
            return
        self._probing = None
        checked, empty = value
        self._childless = (self._childless - checked) | empty
        self._repaint_names()

    def _repaint_names(self) -> None:
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 0), [Qt.ItemDataRole.DecorationRole])

    def _failed(self, generation: int, exc: BaseException) -> None:
        if generation != self._generation:
            return
        self._loading = None
        self.beginResetModel()
        self._all, self._rows, self._entries = [], [], []
        self.endResetModel()
        self.free_space = self.total_space = self.device = None
        self.loadFinished.emit(str(exc) or exc.__class__.__name__)

    # --- filas visibles ---
    def _build_rows(self) -> list[Entry]:
        rows = self._build_grouped_rows() if self.path == COMPUTER_PATH else self._build_plain_rows(self._all)
        self._entries = [e for e in rows if not e.is_group]
        return rows

    def _build_grouped_rows(self) -> list[Entry]:
        """Las unidades, bajo un título por cada tipo. Un grupo sin unidades visibles no aparece."""
        rows: list[Entry] = []
        for key, (title, _kind) in DRIVE_GROUPS.items():
            members = self._build_plain_rows([e for e in self._all if e.drive_kind == key])
            count = sum(1 for e in members if e.is_drive)
            if count:
                rows.append(Entry(f"{title} ({count})", f"<{key}>", False, is_group=True))
                rows.extend(members)
        return rows

    def _build_plain_rows(self, top: list[Entry]) -> list[Entry]:
        rows: list[Entry] = []
        # Los tipos se suman entre sí, y las etiquetas entre sí; un tipo y una etiqueta, a la vez: «imágenes con la etiqueta Revisado».
        wanted_tags = {key[len(TAG_FILTER_PREFIX):].casefold() for key in self._content_types if key.startswith(TAG_FILTER_PREFIX)}
        styled_only = file_styles.STYLE_FILTER_KEY in self._content_types

        def add(entries: list[Entry], depth: int) -> None:
            for entry in entries:
                if not (matches_filter(entry.display_name, self._filter)
                        and matches_content_type(entry, self._content_types)):
                    continue
                if "ai" in self._content_types and not self.has_ai_tags(entry):
                    continue
                if "torrent_complete" in self._content_types and not self.is_torrent_completed(entry):
                    continue
                if wanted_tags and not entry.is_dir and not any(tag.casefold() in wanted_tags for tag in self._tags.get(entry.path, ())):
                    continue
                if styled_only and not entry.is_dir and entry.path not in self._styles:
                    continue
                entry.depth = depth
                rows.append(entry)
                if entry.path in self._expanded:
                    add(self._children.get(entry.path, []), depth + 1)

        add(top, 0)
        return rows

    def _rebuild(self) -> None:
        self.beginResetModel()
        self._rows = self._build_rows()
        self.endResetModel()

    def is_expanded(self, path: str) -> bool:
        return path in self._expanded

    def can_unfold(self, entry: Entry) -> bool:
        """Lleva flecha: una carpeta con algo dentro o un comprimido, que se despliega igual. De los comprimidos no se mira antes: habría que abrirlos todos."""
        if not self.can_expand or entry.is_group or entry.path in self._childless:
            return False
        return entry.is_dir or (self.unfold_archives and not (entry.in_archive or self._in_archive) and archive.has_archive_suffix(entry.name))

    def set_unfold_archives(self, enabled: bool) -> None:
        """Al desactivarlo se pliegan los que estuvieran desplegados, y lo de dentro deja de verse."""
        if enabled == self.unfold_archives:
            return
        self.unfold_archives = enabled
        if not enabled and not self._in_archive:
            self._expanded = {path for path in self._expanded if archive.split_archive_path(path) is None}
        self._rebuild()

    def set_expanded(self, entry: Entry, expanded: bool) -> None:
        """Despliega o pliega una carpeta o un comprimido dentro de la propia lista."""
        if not self.can_unfold(entry) or expanded == (entry.path in self._expanded):
            if not expanded:
                self._expanding.discard(entry.path)
            return
        if not expanded:
            self._expanding.discard(entry.path)
            prefix = entry.path.rstrip("/\\") + os.sep
            self._expanded = {p for p in self._expanded if p != entry.path and not p.startswith(prefix)}
            self._rebuild()
            return
        path = entry.path
        if path in self._expanding:  # ya se está leyendo
            return
        self._expanding.add(path)
        show_hidden, column, reverse = self.show_hidden, self._sort_column, self._sort_reverse
        key = self._sort_key(column)
        folders = self._folder_order(self.path)
        def work(_sink):
            found = list_dir(path, show_hidden)
            tags = read_tags(found)
            ordered = sort_entries(found, column, reverse, tags_sort_key({**self._tags, **tags}) if column == "tags" else key, folders)
            return ordered, tags, read_styles(found)

        def failed(exc) -> None:
            self._expanding.discard(path)
            self.renameFailed.emit(str(exc))

        run_bg(work, on_done=lambda value: self._children_loaded(path, *value), on_error=failed)

    def _children_loaded(self, path: str, children: list[Entry], tags: dict | None = None, styles: dict | None = None) -> None:
        """Sin efecto si ya no se está desplegando: se plegó, se cambió de carpeta o una lectura de la carpeta entera ya la trajo."""
        if path not in self._expanding:
            return
        self._expanding.discard(path)
        self._tags.update(tags or {})
        self._styles.update(styles or {})
        if not children:  # se ha quedado vacía desde que se miró, o es un comprimido sin nada
            self._childless.add(path)
            self._repaint_names()
            return
        self._children[path] = children
        self._expanded.add(path)
        self._rebuild()
        self._probe_folders(children)

    def set_filter(self, pattern: str) -> None:
        if pattern != self._filter:
            self._filter = pattern
            self._rebuild()

    def set_content_types(self, content_types) -> None:
        wanted = tuple(content_types)
        if wanted != self._content_types:
            self._content_types = wanted
            if "ai" in wanted:
                for entry in self._all:
                    if not entry.is_dir and entry.extension in ai_metadata.IMAGE_EXTENSIONS | ai_metadata.VIDEO_EXTENSIONS:
                        self._generation_mark(entry)
            self._rebuild()

    @property
    def content_types(self) -> tuple[str, ...]:
        return self._content_types

    @property
    def filter_text(self) -> str:
        return self._filter

    def sort(self, column: int, order=Qt.SortOrder.AscendingOrder) -> None:
        self._sort_column = COLUMNS[column][0]
        self._sort_reverse = order == Qt.SortOrder.DescendingOrder
        key = self._sort_key(self._sort_column)
        if self._sort_column in _METADATA:  # para ordenar hacen falta los de todos, no solo los de las filas que se ven
            for entry in self._all:
                self._file_metadata(entry)
        self._resort_all(key)

    def set_folder_sort(self, order: tuple[str, bool] | None) -> None:
        """(columna, al revés) para ordenar las carpetas por su cuenta; None, para que sigan el orden de los archivos."""
        order = (order[0], bool(order[1])) if order is not None else None
        if order != self.folder_sort:
            self.folder_sort = order
            self._resort_all(self._sort_key(self._sort_column))

    def _folder_order(self, path: str) -> tuple[str, bool] | None:
        """En la vista del equipo las unidades son las carpetas: se ordenan siempre por la columna elegida, la del espacio libre incluida."""
        return None if path == COMPUTER_PATH else self.folder_sort

    def _resort_all(self, key) -> None:
        column, reverse, folders = self._sort_column, self._sort_reverse, self._folder_order(self.path)
        self.layoutAboutToBeChanged.emit()
        # La selección y el actual van con su archivo, no con la fila en que estaban.
        persistent = self.persistentIndexList()
        held = [(index, self._rows[index.row()].path if 0 <= index.row() < len(self._rows) else None) for index in persistent]
        self._all = sort_entries(self._all, column, reverse, key, folders)
        self._children = {p: sort_entries(c, column, reverse, key, folders) for p, c in self._children.items()}
        self._rows = self._build_rows()
        if held:
            rows = {entry.path: row for row, entry in enumerate(self._rows)}
            self.changePersistentIndexList(persistent, [self.index(rows[path], index.column()) if path in rows else QModelIndex()
                                                        for index, path in held])
        self.layoutChanged.emit()

    # --- acceso ---
    def _row(self, row: int) -> Entry | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def entry(self, row: int) -> Entry | None:
        """Elemento de esa fila. Los títulos de grupo no son elementos: dan None."""
        item = self._row(row)
        return None if item is None or item.is_group else item

    @property
    def entries(self) -> list[Entry]:
        return self._entries

    def entry_rows(self):
        """Pares (fila, elemento), sin los títulos de grupo: la fila no coincide con la posición en `entries`."""
        return ((row, item) for row, item in enumerate(self._rows) if not item.is_group)

    def group_rows(self) -> list[int]:
        return [row for row, item in enumerate(self._rows) if item.is_group]

    def row_of(self, path: str) -> int:
        for row, entry in enumerate(self._rows):
            if entry.path == path:
                return row
        return -1

    def apply_dir_sizes(self, sizes: dict[str, int]) -> None:
        self._dir_sizes.update(sizes)  # sobreviven a las recargas de esta misma carpeta
        for entry in self._rows:
            if entry.path in sizes:
                entry.dir_size = sizes[entry.path]
        if self._rows:
            self.dataChanged.emit(self.index(0, 1), self.index(len(self._rows) - 1, 1))
        self.sizesChanged.emit()

    # --- interfaz de QAbstractTableModel ---
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section][1]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        entry = self._row(index.row())
        if entry is None:
            return None
        column = COLUMNS[index.column()][0]
        if entry.is_group and role != EntryRole:
            return entry.name if role == Qt.ItemDataRole.DisplayRole and column == "name" else None
        if role == EntryRole:
            return entry
        if role == Qt.ItemDataRole.EditRole and column == "name":
            return entry.name
        if role == Qt.ItemDataRole.DisplayRole:
            if column == "name":
                return entry.display_name
            if column == "size":
                if entry.is_dir and entry.dir_size is None:
                    return ""
                return format_size(entry.effective_size)
            if column == "type":
                return entry.type_label
            if column == "modified":
                return format_time(entry.mtime, self.friendly_dates)
            if column == "free":
                return format_size(entry.free_space) if entry.free_space is not None else ""
            if column == "used":
                return ""  # lo dibuja el delegado como una barra
            if column == "filesystem":
                return entry.filesystem
            if column == "location":
                return os.path.dirname(entry.path)
            if column == "tags":
                return ", ".join(self.tags_of(entry))
            if column in _METADATA:
                found = self._file_metadata(entry)
                if found is None:
                    return ""
                if column == "taken":
                    return format_time(found.taken, self.friendly_dates) if found.taken is not None else ""
                return found.text(column)
            return entry.attrs
        if role == Qt.ItemDataRole.CheckStateRole and column == "name" and self.check_mode:
            return Qt.CheckState.Checked if entry.path in self.checked else Qt.CheckState.Unchecked
        if role == GenerationRole and column == "name":
            return self._shown_marks(self._generation_mark(entry))
        if role == GitRole and column == "name":
            return self.git_state(entry)
        if role == TorrentRole and column == "name":
            return self.shown_torrent_state(entry)
        if role == TagsRole and column == "name":
            return tuple((name, file_tags.color_of(name, self._tag_palette), file_tags.icon_of(name, self._tag_symbols)) for name in self.tags_of(entry))
        if role == Qt.ItemDataRole.DecorationRole and column == "name":
            icon = self._decoration(entry)
            # Cortado (Ctrl+X): el icono atenuado, como en otros exploradores, hasta que se pega o se copia otra cosa.
            return dimmed(icon) if icon is not None and clipboard.is_cut(entry.path) else icon
        if role == StyleBackgroundRole:
            background = self.style_background(entry) if column == "name" else None
            return QColor(background) if background else None
        if role == Qt.ItemDataRole.FontRole:
            if entry.missing:  # de una colección, y ya no está donde se guardó: tachado
                font = QFont(self.style_font(entry) or QFont())
                font.setStrikeOut(True)
                return font
            return self.style_font(entry) if column == "name" or self.styles_whole_row else None
        if role == Qt.ItemDataRole.ForegroundRole:
            if entry.missing:
                return QColor(theme.current().dim)
            styled = self.style_color(entry, column == "name") if column == "name" or self.styles_whole_row else None
            if styled:
                return QColor(styled)
            faded = entry.hidden or (column == "name" and (self.git_state(entry) or ("",))[0] == "!")  # lo que git ignora, más tenue
            own = self.name_color(entry, faded) if column == "name" else None
            if own:
                return QColor(own)
            if faded:
                return QColor(theme.current().dim)
            if entry.is_dir and column == "name":
                return QColor(theme.current().dir_text)
            return None
        if role == Qt.ItemDataRole.TextAlignmentRole and (column in ("size", "free") or column in file_metadata.RIGHT_ALIGNED):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == "name":
                marks = self._generated.get((entry.path, entry.mtime)) if self.generation_marks else None
                t_state = self.shown_torrent_state(entry)
                extra = []
                if marks:
                    extra.append(generation_text(marks))
                if t_state is not None:
                    extra.append(torrent_text(t_state))
                if entry.missing:
                    extra.append(tr("Ya no está aquí: se movió o se borró fuera del programa. Clic derecho para buscar dónde está o quitarlo"))
                return entry.path + ("\n" + "\n".join(extra) if extra else "")
            if column == "used" and entry.used_fraction is not None:
                return tr("{value:.1f} % usado", value=entry.used_fraction * 100)
        return None

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        item = self._row(index.row())
        if item is not None and item.is_group:
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled
        if index.column() == 0 and not self._in_archive and self._rows[index.row()].in_archive is False:
            flags |= Qt.ItemFlag.ItemIsEditable
        if index.column() == 0 and self.check_mode:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index: QModelIndex, value, role=Qt.ItemDataRole.EditRole) -> bool:
        entry = self.entry(index.row())
        if role == Qt.ItemDataRole.CheckStateRole and entry is not None:
            state = value.value if hasattr(value, "value") else value
            self.set_checked([entry.path], state == Qt.CheckState.Checked.value)
            return True
        if role != Qt.ItemDataRole.EditRole or entry is None or value == entry.name:
            return False
        if remote.is_remote(entry.path):
            self._rename_on_server(entry, str(value))
            return True
        try:
            old = entry.path
            self.aboutToRename.emit()
            target = fsops.rename_one(entry.path, str(value))
        except (OSError, ValueError) as exc:
            self.renameFailed.emit(str(exc))
            return False
        entry.path = target
        entry.name = entry.display_name = os.path.basename(target)
        self.dataChanged.emit(index, index)
        self.renamed.emit(old, target)
        return True

    def _rename_on_server(self, entry: Entry, name: str) -> None:
        """En segundo plano: con el servidor colgado, la lista no debe quedarse esperando."""
        old, generation = entry.path, self._generation

        def renamed(target: str) -> None:
            row = self.row_of(old)
            if generation == self._generation and row >= 0:
                entry.path, entry.name = target, remote.name_of(target)
                entry.display_name = entry.name
                index = self.index(row, 0)
                self.dataChanged.emit(index, index)
            self.renamed.emit(old, target)

        run_bg(lambda _sink: fsops.rename_one(old, name), on_done=renamed, on_error=lambda exc: self.renameFailed.emit(str(exc)))

    def supportedDragActions(self):
        return Qt.DropAction.CopyAction | Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        return ["text/uri-list"]

    def mimeData(self, indexes) -> QMimeData:
        rows = sorted({i.row() for i in indexes})
        mime = QMimeData()
        mime.setUrls([path_url(self._rows[r].path) for r in rows])
        return mime

    # --- miniaturas ---
    def _decoration(self, entry: Entry):
        if self.show_thumbnails:
            thumb = self._thumbnail(entry)
            if thumb is not None:
                return thumb
        icon = self._own_icon(entry) if windows_shell.AVAILABLE and has_own_icon(entry) else icon_for(entry)
        color = self.folder_icon_color(entry)
        return tinted(icon, color) if color and icon is not None else icon

    def repaint_icons(self) -> None:
        self._repaint_names()

    def _thumbnail(self, entry: Entry) -> QIcon | None:
        if entry.extension in IMAGE_EXTENSIONS and not entry.is_dir:
            thumb = self._thumbs.get(entry.path)
            if thumb is None:
                self._request_thumb(entry)
            return thumb
        local = not (entry.in_archive or self._in_archive or remote.is_remote(entry.path))
        if entry.is_dir and self.folder_previews and local and not entry.is_drive:
            return self._folder_preview(entry)
        if entry.extension in media_info.VIDEO_EXTENSIONS and self.video_thumbnails != "off" and local:
            return self._video_preview(entry)
        if entry.extension in pdf_render.PDF_EXTENSIONS and not entry.is_dir and pdf_render.available() and not remote.is_remote(entry.path):
            return self._pdf_preview(entry)
        return None

    def _pdf_preview(self, entry: Entry) -> QIcon | None:
        """La primera página, como una hoja. De dentro de un comprimido se lee a memoria. Si no se puede leer, el icono."""
        path, side = entry.path, self.thumb_size
        in_archive = entry.in_archive or self._in_archive
        key = ("pdf", path, entry.mtime, entry.size, side)
        if key in _pdf_thumbs:
            _pdf_thumbs.move_to_end(key)
            return _pdf_thumbs[key] or None
        if key in _pending_previews or entry.size <= 0:
            return None
        _pending_previews.add(key)

        def work(_sink):
            source = archive.read_member(path, pdf_render.MAX_PDF_BYTES) if in_archive else path
            page = pdf_render.render(source, 0, side) if source else None
            return pdf_render.as_sheet(page.image) if page is not None else QImage()

        def done(image) -> None:
            _pending_previews.discard(key)
            _remember(_pdf_thumbs, key, QIcon(QPixmap.fromImage(image)) if not image.isNull() else False)
            self._repaint_path(path)

        def failed(_exc) -> None:
            _pending_previews.discard(key)
            _remember(_pdf_thumbs, key, False)

        run_bg(work, on_done=done, on_error=failed, pool=_thumb_pool)
        return None

    def _repaint_path(self, path: str) -> None:
        row = self.row_of(path)
        if row >= 0:
            index = self.index(row, 0)
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])

    def _video_preview(self, entry: Entry) -> QIcon | None:
        """Cuatro fotogramas repartidos a lo largo del vídeo, o uno, con su duración. Los saca FFmpeg: sin él, el icono."""
        path, side, ffmpeg_dir = entry.path, self.thumb_size, self.ffmpeg_dir
        frames = 4 if self.video_thumbnails == "four" else 1
        key = ("video", path, entry.mtime, entry.size, side, frames, ffmpeg_dir)
        if key in _video_thumbs:
            _video_thumbs.move_to_end(key)
            return _video_thumbs[key] or None
        if key in _pending_previews or entry.size <= 0:
            return None
        _pending_previews.add(key)

        def work(_sink):
            info = media_info.read_media_info(path, ffmpeg_dir)
            duration = info.duration if info is not None else 0.0
            data = media_info.video_thumbnail(path, ffmpeg_dir, duration, side, frames)
            return (QImage.fromData(data) if data else QImage()), duration

        def done(value) -> None:
            image, duration = value
            _pending_previews.discard(key)
            _remember(_video_thumbs, key, QIcon(QPixmap.fromImage(decorate_video(image, duration, frames))) if not image.isNull() else False)
            self._repaint_path(path)

        def failed(_exc) -> None:
            _pending_previews.discard(key)
            _remember(_video_thumbs, key, False)

        run_bg(work, on_done=done, on_error=failed, pool=_video_pool)
        return None

    def _folder_preview(self, entry: Entry) -> QIcon | None:
        """La carpeta con sus primeras imágenes dentro. Sin imágenes, el icono de siempre."""
        path, side = entry.path, self.thumb_size
        key = ("folder", path, entry.mtime, side)
        if key in _folder_thumbs:
            _folder_thumbs.move_to_end(key)
            return _folder_thumbs[key] or None
        if key in _pending_previews:
            return None
        _pending_previews.add(key)
        cell = max(16, side // 2)

        def work(_sink):
            names = []
            with os.scandir(path) as found:
                for number, item in enumerate(found):
                    if number >= MAX_FOLDER_SCAN:
                        break
                    extension = os.path.splitext(item.name)[1][1:].lower()
                    if extension in IMAGE_EXTENSIONS and not item.name.startswith(".") and item.is_file() and item.stat().st_size <= MAX_THUMB_FILE:
                        names.append(item.name)
            images = []
            for name in sorted(names, key=str.lower):
                reader = QImageReader(os.path.join(path, name))
                reader.setAutoTransform(True)
                size = reader.size()
                if size.isValid():
                    reader.setScaledSize(size.scaled(QSize(cell, cell), Qt.AspectRatioMode.KeepAspectRatio))
                image = reader.read()
                if not image.isNull():
                    images.append(image)
                    if len(images) == FOLDER_PREVIEW_IMAGES:
                        break
            return images

        def done(images) -> None:
            _pending_previews.discard(key)
            _remember(_folder_thumbs, key, folder_with_images(icon_for(entry), images, side) if images else False)
            if images:
                self._repaint_path(path)

        def failed(_exc) -> None:
            _pending_previews.discard(key)
            _remember(_folder_thumbs, key, False)

        run_bg(work, on_done=done, on_error=failed, pool=_thumb_pool)
        return None

    def set_previews(self, video_thumbnails: str, folder_previews: bool, ffmpeg_dir: str) -> None:
        if (video_thumbnails, folder_previews, ffmpeg_dir) == (self.video_thumbnails, self.folder_previews, self.ffmpeg_dir):
            return
        self.video_thumbnails, self.folder_previews, self.ffmpeg_dir = video_thumbnails, folder_previews, ffmpeg_dir
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [Qt.ItemDataRole.DecorationRole])

    def set_generation_marks(self, enabled: bool, kinds: str = "both") -> None:
        if (enabled, kinds) != (self.generation_marks, self.generation_kinds):
            self.generation_marks, self.generation_kinds = enabled, kinds
            if self.rowCount():
                self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [GenerationRole])

    def _request_thumb(self, entry: Entry) -> None:
        path = entry.path
        in_archive = entry.in_archive
        on_server = remote.is_remote(path)
        if on_server and not self.remote_previews:
            return  # se descargarían todas las imágenes de la carpeta: solo si se ha pedido
        if path in self._thumb_pending or entry.size > MAX_THUMB_FILE or not (in_archive or on_server or os.path.isfile(path)):
            return
        self._thumb_pending.add(path)
        generation = self._generation

        side = self.thumb_size

        def work(_sink):
            reader = image_reader(path, in_archive)
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(size.scaled(QSize(side, side), Qt.AspectRatioMode.KeepAspectRatio))
            return reader.read()

        run_bg(work, on_done=lambda image: self._thumb_ready(generation, path, image), pool=_thumb_pool)

    def set_thumb_size(self, size: int) -> None:
        """Las miniaturas ya hechas eran de otro tamaño: se vuelven a hacer al pedirlas."""
        if size == self.thumb_size:
            return
        self.thumb_size = size
        self._thumbs.clear()
        self._thumb_pending.clear()
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [Qt.ItemDataRole.DecorationRole])

    def git_state(self, entry: Entry):
        if not self.git_marks or not any(self._git_states):
            return None
        return git_tools.state_of(entry.path, *self._git_states)

    def set_git_states(self, states) -> None:
        states = states or ({}, {}, ())
        if states == self._git_states:
            return  # al volver a leer la carpeta suele ser lo mismo: avisar haría recolocar la lista para nada
        self._git_states = states
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [GitRole, Qt.ItemDataRole.ForegroundRole])

    def set_git_marks(self, enabled: bool) -> None:
        if enabled != self.git_marks:
            self.git_marks = enabled
            if self.rowCount():
                self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [GitRole, Qt.ItemDataRole.ForegroundRole])

    def set_torrent_states(self, states: dict[str, qbittorrent.TorrentStatus] | None) -> None:
        states = states or {}
        if states == self._torrent_states:
            return
        self._torrent_states = states
        if "torrent_complete" in self._content_types:
            self._rebuild()
        elif self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [TorrentRole])

    def set_torrent_marks(self, enabled: bool, kinds: str = "completed") -> None:
        if (enabled, kinds) != (self.torrent_marks, self.torrent_mark_kinds):
            self.torrent_marks, self.torrent_mark_kinds = enabled, kinds
            if self.rowCount():
                self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [TorrentRole])

    def torrent_state(self, entry: Entry) -> qbittorrent.TorrentStatus | None:
        """Estado de qBittorrent del archivo o carpeta, independientemente de si se muestran las marcas."""
        if entry.is_group or entry.in_archive or remote.is_remote(entry.path) or not self._torrent_states:
            return None
        return self._torrent_states.get(qbittorrent.norm_path(entry.path))

    def shown_torrent_state(self, entry: Entry) -> qbittorrent.TorrentStatus | None:
        """El estado de qBittorrent que se debe pintar como marca según la configuración."""
        if not self.torrent_marks:
            return None
        status = self.torrent_state(entry)
        if status is None:
            return None
        if not status.completed and self.torrent_mark_kinds != "both":
            return None
        return status

    def is_torrent_completed(self, entry: Entry) -> bool:
        """Indica si una entrada (archivo o carpeta de torrent) está completada en qBittorrent."""
        status = self.torrent_state(entry)
        return bool(status and status.completed)

    def _shown_marks(self, marks):
        """Las marcas que se han elegido mostrar: las dos, solo la del prompt o solo la del flujo."""
        if not marks:
            return None
        has_prompt, workflow, tool = marks[:3]
        has_prompt = has_prompt and self.generation_kinds != "workflow"
        workflow = workflow and self.generation_kinds != "prompt"
        has_ai_badge = bool(tool) and self.generation_kinds == "both" and not marks[0] and not marks[1]
        return (has_prompt, workflow, tool) if (has_prompt or workflow or has_ai_badge) else None

    def has_ai_tags(self, entry: Entry) -> bool:
        """Indica si una entrada tiene marcas de IA (prompt, workflow o generada con IA). Las carpetas siempre pasan."""
        if entry.is_dir:
            return True
        if entry.in_archive or remote.is_remote(entry.path):
            return False
        if entry.extension not in ai_metadata.IMAGE_EXTENSIONS | ai_metadata.VIDEO_EXTENSIONS:
            return False
        key = (entry.path, entry.mtime)
        if key in self._generated:
            marks = self._generated[key]
            return bool(marks and (marks[0] or marks[1] or (len(marks) > 2 and marks[2])))
        self._generation_mark(entry)
        return False

    def may_have_generation_marks(self, entry: Entry) -> bool:
        """Si se mostrarán sus marcas de IA cuando se lean: lo que puede tenerlas, del equipo y con las marcas activadas."""
        return (self.generation_marks and not entry.is_dir and not entry.in_archive and not remote.is_remote(entry.path)
                and entry.extension in ai_metadata.IMAGE_EXTENSIONS | ai_metadata.VIDEO_EXTENSIONS)

    def _own_icon(self, entry: Entry) -> QIcon:
        key = (entry.path, entry.mtime)
        icon = _own_icons.get(key)
        if icon is not None:
            _own_icons.move_to_end(key)
            return icon
        if key not in self._own_icons_pending:
            self._own_icons_pending.add(key)
            path = entry.path

            def ready(images: list) -> None:
                self._own_icons_pending.discard(key)
                found = QIcon()
                for image in images:
                    found.addPixmap(QPixmap.fromImage(image))
                _own_icons[key] = found if not found.isNull() else _icons.icon(QFileIconProvider.IconType.File)
                while len(_own_icons) > MAX_OWN_ICONS:
                    _own_icons.popitem(last=False)
                row = self.row_of(path)
                if row >= 0:
                    self.dataChanged.emit(self.index(row, 0), self.index(row, 0), [Qt.ItemDataRole.DecorationRole])

            run_bg(lambda _sink: _read_own_icon(path), on_done=ready, on_error=lambda _exc: ready([]), pool=_own_icon_pool)
        return _icons.icon(QFileIconProvider.IconType.File)

    # --- columnas de metadatos ---
    def _sort_key(self, column: str):
        """La de una columna de metadatos: lo que aún no se ha leído va con lo que no tiene ese dato."""
        if column == "tags":
            return tags_sort_key(self._tags)
        if column not in _METADATA:
            return None
        known = self._metadata
        empty = file_metadata.FileMetadata().sort_value(column)

        def key(entry: Entry):
            found = known.get((entry.path, entry.mtime, entry.size))
            return (found.sort_value(column) if found is not None else empty, entry.natkey)

        return key

    def _file_metadata(self, entry: Entry) -> file_metadata.FileMetadata | None:
        """Lo que se sabe de un archivo del equipo. La primera vez se pide en segundo plano y se da None: al llegar, se repinta su fila."""
        key = (entry.path, entry.mtime, entry.size)
        if key in self._metadata:
            return self._metadata[key]
        if (entry.is_dir or entry.in_archive or self._in_archive or remote.is_remote(entry.path) or key in self._metadata_pending
                or not file_metadata.has_metadata(entry.extension)):
            return None
        self._metadata_pending.add(key)
        if len(self._metadata) > MAX_REMEMBERED_MARKS:
            self._metadata.clear()
        path, ffmpeg_dir = entry.path, self.ffmpeg_dir

        def found(value) -> None:
            self._metadata_pending.discard(key)
            self._metadata[key] = value
            row = self.row_of(path)
            if row >= 0:
                self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1), [Qt.ItemDataRole.DisplayRole])
            if self._sort_column in _METADATA:
                self._resort_soon()

        def failed(_exc) -> None:
            self._metadata_pending.discard(key)
            self._metadata[key] = None

        run_bg(lambda _sink: file_metadata.read(path, ffmpeg_dir, _image_size), on_done=found, on_error=failed, pool=_thumb_pool)
        return None

    def _resort_soon(self) -> None:
        """Con la lista ordenada por un metadato, cada uno que llega la reordena; se espera a que lleguen varios."""
        if self._resort_timer is None:
            self._resort_timer = QTimer(self)
            self._resort_timer.setSingleShot(True)
            self._resort_timer.setInterval(250)
            self._resort_timer.timeout.connect(self._resort)
        self._resort_timer.start()

    def _resort(self) -> None:
        if self._sort_column in _METADATA:
            self.sort(COLUMN_KEYS.index(self._sort_column), Qt.SortOrder.DescendingOrder if self._sort_reverse else Qt.SortOrder.AscendingOrder)

    def _generation_mark(self, entry: Entry):
        """(prompt, workflow, programa), o None. Solo de los archivos del equipo: hay que leer sus metadatos, y se hace en segundo plano."""
        path = entry.path
        key = (path, entry.mtime)
        if key in self._generated:
            return self._generated[key] if (self.generation_marks or "ai" in self._content_types) else None
        extension = entry.extension
        if (not (self.generation_marks or "ai" in self._content_types) or entry.is_dir or entry.in_archive or remote.is_remote(path) or key in self._generated_pending
                or extension not in ai_metadata.IMAGE_EXTENSIONS | ai_metadata.VIDEO_EXTENSIONS):
            return None
        self._generated_pending.add(key)
        if len(self._generated) > MAX_REMEMBERED_MARKS:
            self._generated.clear()

        def found(generation) -> None:
            self._generated_pending.discard(key)
            marks = generation.marks if generation is not None and (generation.has_prompt or generation.workflow or bool(generation.tool)) else None
            self._generated[key] = marks
            if "ai" in self._content_types:
                self._rebuild()
            else:
                row = self.row_of(path)
                if marks and row >= 0:
                    self.dataChanged.emit(self.index(row, 0), self.index(row, 0), [GenerationRole, Qt.ItemDataRole.ToolTipRole])

        run_bg(lambda _sink: ai_metadata.read_generation(path, extension), on_done=found, pool=_thumb_pool)
        return None

    def _thumb_ready(self, generation: int, path: str, image) -> None:
        if generation != self._generation or image.isNull():
            return
        self._thumbs[path] = QIcon(QPixmap.fromImage(image))
        row = self.row_of(path)
        if row >= 0:
            index = self.index(row, 0)
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])
