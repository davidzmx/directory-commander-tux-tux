"""Visor de PDF en su propia ventana: las páginas seguidas, zoom, miniaturas, ir a una página y buscar texto. Permite firmar
el documento colocando la imagen de una firma (ver `core/pdf_sign.py`): se mueve y se cambia de tamaño antes de guardar, y se
guarda en otro archivo, sin tocar el original salvo que se elija así.

Las páginas las dibuja PDFium en segundo plano, solo las que se ven y a la escala del zoom, con el mismo candado que las
miniaturas de la lista."""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QAbstractScrollArea, QApplication, QComboBox, QDockWidget, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QFileDialog, QSizePolicy, QSpinBox,
                               QToolButton, QWidgetAction)

from .. import APP_NAME
from ..core import pdf_sign
from ..core.i18n import tr
from . import signatures, theme
from .icons import themed

GAP = 12  # entre páginas, en píxeles
ZOOMS = (25, 50, 75, 100, 125, 150, 200, 300, 400)
POINTS_TO_PIXELS = 96 / 72  # al 100 %, una página A4 mide en pantalla lo que en papel
HANDLE = 7  # radio de las esquinas para cambiar el tamaño de una firma
THUMB = 160  # el lado mayor de las miniaturas de las páginas
SIGNATURE_PREVIEW = QSize(190, 60)  # cada firma en el menú de «Firmar», que se distinga
MAX_CACHED_PAGES = 24
DEFAULT_SIGNATURE_WIDTH = 170.0  # puntos: unos 6 cm


@dataclass
class PlacedSignature:
    page: int
    x: float  # puntos, desde arriba a la izquierda de la página tal como se ve
    y: float
    width: float
    height: float
    path: str
    image: QImage

    def rect(self) -> QRectF:
        return QRectF(self.x, self.y, self.width, self.height)


class _Bridge(QObject):
    rendered = Signal(int, float, QImage, int, bool)  # página, escala, imagen, generación, miniatura


class _RenderJob(QRunnable):
    def __init__(self, viewer: "PdfViewer", page: int, scale: float, generation: int, thumbnail: bool) -> None:
        super().__init__()
        self.viewer, self.page, self.scale, self.generation, self.thumbnail = viewer, page, scale, generation, thumbnail
        self.bridge = viewer._bridge

    def run(self) -> None:
        with pdf_sign.lock:
            document = self.viewer._document
            if document is None:
                return
            try:
                page = document[self.page]
                try:
                    bitmap = page.render(scale=self.scale, fill_color=(255, 255, 255, 255), prefer_bgrx=True, may_draw_forms=True)
                    image = QImage(bitmap.buffer, bitmap.width, bitmap.height, bitmap.stride, QImage.Format.Format_RGB32).copy()
                finally:
                    page.close()
            except Exception:  # noqa: BLE001 - una página dañada se queda en blanco
                return
        self.bridge.rendered.emit(self.page, self.scale, image, self.generation, self.thumbnail)


class PdfCanvas(QAbstractScrollArea):
    """Las páginas, una debajo de otra, con las firmas colocadas encima."""

    def __init__(self, viewer: "PdfViewer") -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self.zoom_mode: str | float = "width"  # "width", "page" o un porcentaje
        self.scale = 1.0  # píxeles por punto
        self._rects: list[QRectF] = []
        self._content_width = 0.0
        self._cache: dict[int, tuple[float, QImage]] = {}
        self._requested: set[tuple[int, float]] = set()
        self.selected: int | None = None
        self._drag: tuple | None = None
        self._ghost: tuple[int, QPointF] | None = None
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.verticalScrollBar().valueChanged.connect(lambda _value: self.viewer._page_changed())

    # ------------------------------------------------------------------ geometría
    def render_scale(self) -> float:
        return self.scale * self.devicePixelRatioF()

    def relayout(self, keep_page: int | None = None) -> None:
        sizes = self.viewer.sizes
        if not sizes:
            return
        if keep_page is None:
            keep_page = self.current_page()
        widest = max(width for width, _height in sizes)
        tallest = max(height for _width, height in sizes)
        available = max(50, self.viewport().width() - 2 * GAP)
        if self.zoom_mode == "width":
            self.scale = available / widest
        elif self.zoom_mode == "page":
            self.scale = min(available / widest, max(50, self.viewport().height() - 2 * GAP) / tallest)
        else:
            self.scale = float(self.zoom_mode) / 100 * POINTS_TO_PIXELS
        self._content_width = max(self.viewport().width(), widest * self.scale + 2 * GAP)
        self._rects = []
        top = GAP
        for width, height in sizes:
            w, h = width * self.scale, height * self.scale
            self._rects.append(QRectF((self._content_width - w) / 2, top, w, h))
            top += h + GAP
        vertical, horizontal = self.verticalScrollBar(), self.horizontalScrollBar()
        vertical.setRange(0, max(0, int(top - self.viewport().height())))
        vertical.setPageStep(self.viewport().height())
        vertical.setSingleStep(40)
        horizontal.setRange(0, max(0, int(self._content_width - self.viewport().width())))
        horizontal.setPageStep(self.viewport().width())
        self.go_to(keep_page, smooth=False)
        self.viewport().update()

    def _offset(self) -> QPointF:
        return QPointF(-self.horizontalScrollBar().value(), -self.verticalScrollBar().value())

    def page_rect(self, index: int) -> QRectF:
        """Dónde está la página en la ventana, en píxeles."""
        return self._rects[index].translated(self._offset())

    def to_page(self, index: int, point: QPointF) -> QPointF:
        rect = self.page_rect(index)
        return QPointF((point.x() - rect.left()) / self.scale, (point.y() - rect.top()) / self.scale)

    def to_view(self, index: int, rect: QRectF) -> QRectF:
        page = self.page_rect(index)
        return QRectF(page.left() + rect.left() * self.scale, page.top() + rect.top() * self.scale, rect.width() * self.scale, rect.height() * self.scale)

    def page_at(self, point: QPointF) -> int | None:
        for index in self.visible_pages():
            if self.page_rect(index).contains(point):
                return index
        return None

    def visible_pages(self) -> list[int]:
        top, bottom = self.verticalScrollBar().value(), self.verticalScrollBar().value() + self.viewport().height()
        return [index for index, rect in enumerate(self._rects) if rect.bottom() >= top and rect.top() <= bottom]

    def current_page(self) -> int:
        if not self._rects:
            return 0
        bar = self.verticalScrollBar()
        if bar.maximum() > 0 and bar.value() >= bar.maximum():  # al final no se puede subir más: la última que empieza a verse
            bottom = bar.value() + self.viewport().height()
            return max(index for index, rect in enumerate(self._rects) if rect.top() < bottom)
        top = bar.value() + 2 * GAP  # la que está arriba: no depende de la altura de la ventana
        for index, rect in enumerate(self._rects):
            if rect.bottom() + GAP >= top:
                return index
        return len(self._rects) - 1

    def go_to(self, index: int, smooth: bool = True, y: float | None = None) -> None:
        if not self._rects:
            return
        index = max(0, min(index, len(self._rects) - 1))
        target = self._rects[index].top() - GAP + (y * self.scale if y is not None else 0)
        self.verticalScrollBar().setValue(int(target))

    # ------------------------------------------------------------------ dibujo
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.relayout()

    def clear_cache(self) -> None:
        self._cache.clear()
        self._requested.clear()

    def take_render(self, page: int, scale: float, image: QImage) -> None:
        self._requested.discard((page, scale))
        if abs(scale - self.render_scale()) > 1e-6:
            return
        image.setDevicePixelRatio(self.devicePixelRatioF())
        self._cache[page] = (scale, image)
        if len(self._cache) > MAX_CACHED_PAGES:  # las más lejos de lo que se ve
            current = self.current_page()
            for far in sorted(self._cache, key=lambda number: -abs(number - current))[:len(self._cache) - MAX_CACHED_PAGES]:
                del self._cache[far]
        self.viewport().update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), QColor(theme.current().window).darker(115))
        scale = self.render_scale()
        for index in self.visible_pages():
            rect = self.page_rect(index)
            cached = self._cache.get(index)
            painter.fillRect(rect, QColor("white"))
            if cached is not None:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, abs(cached[0] - scale) > 1e-6)
                painter.drawImage(rect, cached[1])  # con otra escala se estira hasta que llega la buena
            if cached is None or abs(cached[0] - scale) > 1e-6:
                self.viewer.request(index, scale)
            painter.setPen(QPen(QColor(0, 0, 0, 60)))
            painter.setBrush(Qt.BrushStyle.NoBrush)  # solo el borde: con relleno taparía la página
            painter.drawRect(rect.adjusted(-0.5, -0.5, 0.5, 0.5))
            for match_rect, current in self.viewer.matches_on(index):
                painter.fillRect(self.to_view(index, match_rect), QColor(255, 140, 0, 130) if current else QColor(255, 230, 0, 110))
            for number, placed in enumerate(self.viewer.placements):
                if placed.page == index:
                    self._paint_signature(painter, placed, number == self.selected)
        if self._ghost is not None and self.viewer.placing is not None:
            index, point = self._ghost
            ghost = self.viewer.new_placement(index, point)
            painter.setOpacity(0.55)
            painter.drawImage(self.to_view(index, ghost.rect()), ghost.image)
            painter.setOpacity(1)
        painter.end()

    def _paint_signature(self, painter: QPainter, placed: PlacedSignature, selected: bool) -> None:
        """Deja el pintor como estaba: el relleno blanco de las esquinas, si se quedara, taparía las páginas que se dibujan después."""
        painter.save()
        try:
            self._draw_signature(painter, placed, selected)
        finally:
            painter.restore()

    def _draw_signature(self, painter: QPainter, placed: PlacedSignature, selected: bool) -> None:
        area = self.to_view(placed.page, placed.rect())
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(area, placed.image)
        if selected:
            painter.setPen(QPen(QColor(theme.current().accent), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(area)
            painter.setPen(QPen(QColor(theme.current().accent), 1))
            painter.setBrush(QColor("white"))
            for corner in (area.topLeft(), area.topRight(), area.bottomLeft(), area.bottomRight()):
                painter.drawRect(QRectF(corner.x() - HANDLE / 2, corner.y() - HANDLE / 2, HANDLE, HANDLE))

    # ------------------------------------------------------------------ ratón
    def _corner_at(self, point: QPointF) -> tuple[int, str] | None:
        """La esquina de la firma elegida que hay bajo el ratón: "tl", "tr", "bl" o "br"."""
        if self.selected is None or self.selected >= len(self.viewer.placements):
            return None
        placed = self.viewer.placements[self.selected]
        area = self.to_view(placed.page, placed.rect())
        for name, corner in (("tl", area.topLeft()), ("tr", area.topRight()), ("bl", area.bottomLeft()), ("br", area.bottomRight())):
            if abs(point.x() - corner.x()) <= HANDLE and abs(point.y() - corner.y()) <= HANDLE:
                return self.selected, name
        return None

    def _signature_at(self, point: QPointF) -> int | None:
        for number in reversed(range(len(self.viewer.placements))):  # la de encima primero
            placed = self.viewer.placements[number]
            if placed.page < len(self._rects) and self.to_view(placed.page, placed.rect()).contains(point):
                return number
        return None

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position()
        if self.viewer.placing is not None:
            index = self.page_at(point)
            if index is not None:
                self.viewer.place(self.viewer.new_placement(index, self.to_page(index, point)))
            return
        corner = self._corner_at(point)
        if corner is not None:
            self.viewer.remember()
            placed = self.viewer.placements[corner[0]]
            self._drag = ("resize", corner[0], corner[1], placed.rect())
            return
        hit = self._signature_at(point)
        self.selected = hit
        self.viewer._selection_changed()
        if hit is not None:
            self.viewer.remember()
            placed = self.viewer.placements[hit]
            self._drag = ("move", hit, self.to_page(placed.page, point), placed.rect())
        self.viewport().update()

    def mouseMoveEvent(self, event) -> None:
        point = event.position()
        if self.viewer.placing is not None:
            index = self.page_at(point)
            self._ghost = (index, self.to_page(index, point)) if index is not None else None
            self.viewport().update()
            return
        if self._drag is None:
            corner = self._corner_at(point)
            if corner is not None:
                shape = Qt.CursorShape.SizeFDiagCursor if corner[1] in ("tl", "br") else Qt.CursorShape.SizeBDiagCursor
            else:
                shape = Qt.CursorShape.SizeAllCursor if self._signature_at(point) is not None else Qt.CursorShape.ArrowCursor
            self.viewport().setCursor(shape)
            return
        kind, number = self._drag[0], self._drag[1]
        placed = self.viewer.placements[number]
        page_width, page_height = self.viewer.sizes[placed.page]
        here = self.to_page(placed.page, point)
        if kind == "move":
            start, original = self._drag[2], self._drag[3]
            x = min(max(0.0, original.left() + here.x() - start.x()), page_width - original.width())
            y = min(max(0.0, original.top() + here.y() - start.y()), page_height - original.height())
            self.viewer.placements[number] = replace(placed, x=x, y=y)
        else:
            corner, original = self._drag[2], self._drag[3]
            anchor_x = original.right() if corner in ("tl", "bl") else original.left()
            anchor_y = original.bottom() if corner in ("tl", "tr") else original.top()
            x = min(max(0.0, here.x()), page_width)
            y = min(max(0.0, here.y()), page_height)
            width = max(8.0, abs(x - anchor_x))
            height = max(8.0, abs(y - anchor_y))
            if not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:  # sin deformar, salvo con Mayús
                height = width * original.height() / max(original.width(), 1e-6)
            left = anchor_x - width if corner in ("tl", "bl") else anchor_x
            top = anchor_y - height if corner in ("tl", "tr") else anchor_y
            self.viewer.placements[number] = replace(placed, x=left, y=top, width=width, height=height)
        self.viewer._changed()

    def mouseReleaseEvent(self, _event) -> None:
        if self._drag is not None:
            number, original = self._drag[1], self._drag[-1]
            if number < len(self.viewer.placements) and self.viewer.placements[number].rect() == original:
                self.viewer.forget_last()  # un clic sin mover: no hay nada que deshacer
            self._drag = None

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if self._ghost is not None:
            self._ghost = None
            self.viewport().update()

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.viewer.zoom_by(1 if event.angleDelta().y() > 0 else -1)
            return
        super().wheelEvent(event)

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self.viewport().update()


class PdfViewer(QMainWindow):
    """Un PDF en su ventana. Las firmas colocadas no se escriben hasta «Guardar firmado…»."""

    def __init__(self, path: str, signatures_folder: str, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.signatures_folder = signatures_folder
        self.path = os.path.normpath(path)
        self.sizes: list[tuple[float, float]] = []
        self.placements: list[PlacedSignature] = []
        self.placing: str | None = None  # la firma que se va a colocar con el próximo clic
        self._placing_image: QImage | None = None
        self._undo: list[list[PlacedSignature]] = []
        self._dirty = False
        self._document = None
        self._data: bytes | None = None
        self._encrypted = False
        self._generation = 0
        self._matches: list[tuple[int, list[QRectF]]] = []  # cada coincidencia: su página y sus rectángulos (uno por línea)
        self._match_index = -1
        self._last_search = ""
        self._bridge = _Bridge(self)
        self._bridge.rendered.connect(self._rendered)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)  # PDFium dibuja de una en una de todas formas
        self._thumbs_requested: set[int] = set()

        self.canvas = PdfCanvas(self)
        self.setCentralWidget(self.canvas)
        self._build_toolbar()
        self._build_thumbnails()
        self._build_shortcuts()
        self.resize(900, 1000)
        screen = QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            self.resize(min(900, available.width() - 80), min(1000, available.height() - 80))
        self.load(self.path)

    # ------------------------------------------------------------------ documento
    def load(self, path: str) -> None:
        """Abre `path` (lo lee a memoria: el archivo queda libre para poder sustituirlo al firmar)."""
        import pypdfium2 as pdfium

        with open(path, "rb") as handle:
            data = handle.read()
        password = None
        while True:
            try:
                with pdf_sign.lock:
                    document = pdfium.PdfDocument(data, password=password)
                break
            except pdfium.PdfiumError as exc:
                if "password" not in str(exc).lower():
                    raise OSError(str(exc)) from exc
                password, ok = QInputDialog.getText(self, tr("PDF protegido"), tr("Contraseña de {name}:", name=os.path.basename(path)),
                                                    QLineEdit.EchoMode.Password)
                if not ok:
                    raise OSError(tr("El PDF está protegido con contraseña")) from exc
        self._close_document()
        import pypdfium2.raw as pdfium_c

        with pdf_sign.lock:
            try:
                document.init_forms()  # los campos de formulario también se dibujan
            except Exception:  # noqa: BLE001
                pass
            self._encrypted = pdfium_c.FPDF_GetSecurityHandlerRevision(document) != -1
            sizes = []
            for index in range(len(document)):
                page = document[index]
                sizes.append(page.get_size())
                page.close()
            self._document = document
            self._data = data  # PDFium lee de estos bytes mientras el documento esté abierto: no pueden liberarse
        self.path = os.path.normpath(path)
        self.sizes = sizes
        self.placements = []
        self._undo = []
        self._dirty = False
        self._matches, self._match_index, self._last_search = [], -1, ""
        self.find_status.setText("")
        self._generation += 1
        self.canvas.selected = None
        self.canvas.clear_cache()
        self.pages.setRange(1, max(1, len(sizes)))
        self.page_total.setText(f"/ {len(sizes)}")
        self._fill_thumbnails()
        self.sign_button.setEnabled(not self._encrypted)
        self.sign_button.setToolTip(tr("Firmar no está disponible en un PDF protegido con contraseña") if self._encrypted else
                                    tr("Coloca la imagen de una firma en la página. No es una firma electrónica con certificado"))
        self._update_title()
        self._sync_actions()
        self.canvas.relayout(0)

    def _close_document(self) -> None:
        self._generation += 1
        self._pool.clear()
        self._pool.waitForDone()
        with pdf_sign.lock:
            if self._document is not None:
                self._document.close()
                self._document = None
                self._data = None

    def request(self, page: int, scale: float, thumbnail: bool = False) -> None:
        key = (page, scale) if not thumbnail else None
        if key is not None:
            if key in self.canvas._requested:
                return
            self.canvas._requested.add(key)
        self._pool.start(_RenderJob(self, page, scale, self._generation, thumbnail))

    def _rendered(self, page: int, scale: float, image: QImage, generation: int, thumbnail: bool) -> None:
        if generation != self._generation:
            return
        if thumbnail:
            item = self.thumbnails.item(page)
            if item is not None:
                item.setIcon(QIcon(QPixmapFrom(image)))
            return
        self.canvas.take_render(page, scale, image)

    # ------------------------------------------------------------------ interfaz
    def _button(self, icon: str, tip: str, slot, text: str | None = None) -> QToolButton:
        button = QToolButton()
        button.setIcon(themed(icon))
        button.setToolTip(tip)
        button.setAutoRaise(True)
        if text:
            button.setText(text)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.clicked.connect(lambda _checked=False: slot())  # `clicked` manda si está pulsado: no debe llegar como argumento
        return button

    def _build_toolbar(self) -> None:
        bar = self.addToolBar(tr("PDF"))
        bar.setMovable(False)
        bar.setIconSize(QSize(20, 20))
        bar.addWidget(self._button("goback", tr("Página anterior"), lambda: self.canvas.go_to(self.canvas.current_page() - 1)))
        self.pages = QSpinBox()
        self.pages.setKeyboardTracking(False)
        self.pages.valueChanged.connect(lambda value: self.canvas.go_to(value - 1) if value - 1 != self.canvas.current_page() else None)
        bar.addWidget(self.pages)
        self.page_total = QLabel()
        bar.addWidget(self.page_total)
        bar.addWidget(self._button("goforward", tr("Página siguiente"), lambda: self.canvas.go_to(self.canvas.current_page() + 1)))
        bar.addSeparator()
        bar.addWidget(self._button("zoomout", tr("Alejar (Ctrl + rueda)"), lambda: self.zoom_by(-1)))
        self.zoom = QComboBox()
        self.zoom.addItem(tr("Ajustar al ancho"), "width")
        self.zoom.addItem(tr("Página completa"), "page")
        for percent in ZOOMS:
            self.zoom.addItem(f"{percent} %", float(percent))
        self.zoom.activated.connect(lambda _index: self.set_zoom(self.zoom.currentData()))
        bar.addWidget(self.zoom)
        bar.addWidget(self._button("zoomin", tr("Acercar (Ctrl + rueda)"), lambda: self.zoom_by(1)))
        bar.addSeparator()
        self.find = QLineEdit()
        self.find.setPlaceholderText(tr("Buscar en el PDF"))
        self.find.setClearButtonEnabled(True)
        self.find.setMaximumWidth(220)
        self.find.returnPressed.connect(lambda: self.find_next(1))
        bar.addWidget(self.find)
        bar.addWidget(self._button("goback", tr("Anterior (Mayús+F3)"), lambda: self.find_next(-1)))
        bar.addWidget(self._button("goforward", tr("Siguiente (F3)"), lambda: self.find_next(1)))
        self.find_status = QLabel()
        bar.addWidget(self.find_status)
        bar.addSeparator()
        self.sign_button = QToolButton()
        self.sign_button.setIcon(themed("sign"))
        self.sign_button.setText(tr("Firmar"))
        self.sign_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.sign_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.sign_menu = QMenu(self.sign_button)
        self.sign_menu.aboutToShow.connect(self._fill_sign_menu)
        self.sign_button.setMenu(self.sign_menu)
        bar.addWidget(self.sign_button)
        self.all_pages_button = self._button("copy", tr("Poner la firma elegida en el mismo sitio de todas las páginas"), self.on_all_pages,
                                             tr("En todas las páginas"))
        bar.addWidget(self.all_pages_button)
        self.remove_button = self._button("delete", tr("Quitar la firma elegida (Supr)"), self.remove_selected)
        bar.addWidget(self.remove_button)
        self.undo_button = self._button("undo", tr("Deshacer (Ctrl+Z)"), self.undo)
        bar.addWidget(self.undo_button)
        self.save_button = self._button("save", tr("Guardar una copia del PDF con las firmas (Ctrl+S)"), self.save_signed, tr("Guardar firmado…"))
        bar.addWidget(self.save_button)

    def _build_thumbnails(self) -> None:
        self.thumbnails = QListWidget()
        self.thumbnails.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumbnails.setFlow(QListWidget.Flow.LeftToRight)  # en una columna estrecha, una debajo de otra, centradas
        self.thumbnails.setWrapping(True)
        self.thumbnails.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.thumbnails.setMovement(QListWidget.Movement.Static)
        self.thumbnails.setIconSize(QSize(THUMB, THUMB))
        self.thumbnails.setGridSize(QSize(THUMB + 16, THUMB + self.fontMetrics().height() + 14))
        self.thumbnails.currentRowChanged.connect(lambda row: self.canvas.go_to(row) if row >= 0 and row != self.canvas.current_page() else None)
        self.thumbnails.verticalScrollBar().valueChanged.connect(lambda _value: self._request_visible_thumbnails())
        dock = QDockWidget(tr("Páginas"), self)
        dock.setObjectName("pdf_pages")
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable)
        dock.setWidget(self.thumbnails)
        dock.setMinimumWidth(THUMB + 40)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)
        self.thumbnails_dock = dock

    def _fill_thumbnails(self) -> None:
        self.thumbnails.blockSignals(True)
        self.thumbnails.clear()
        self._thumbs_requested.clear()
        sheets: dict[tuple[float, float], QIcon] = {}  # una por tamaño de página: en un PDF largo casi todas son iguales
        for number, size in enumerate(self.sizes):
            # Una hoja en blanco de su tamaño mientras llega la miniatura: así la lista mide bien cada una desde el principio.
            if size not in sheets:
                sheets[size] = QIcon(_blank_sheet(*size))
            self.thumbnails.addItem(QListWidgetItem(sheets[size], str(number + 1)))
        self.thumbnails.blockSignals(False)
        QTimer.singleShot(0, self._request_visible_thumbnails)

    def _request_visible_thumbnails(self) -> None:
        view = self.thumbnails
        first = view.indexAt(view.viewport().rect().topLeft()).row()
        last = view.indexAt(view.viewport().rect().bottomLeft()).row()
        first = max(0, first)
        last = len(self.sizes) - 1 if last < 0 else last
        for number in range(first, min(last + 2, len(self.sizes))):
            if number not in self._thumbs_requested:
                self._thumbs_requested.add(number)
                width, height = self.sizes[number]
                self.request(number, THUMB / max(width, height, 1), thumbnail=True)

    def _build_shortcuts(self) -> None:
        for keys, slot in ((QKeySequence.StandardKey.Save, self.save_signed), (QKeySequence.StandardKey.Undo, self.undo),
                           (QKeySequence.StandardKey.Find, self.find.setFocus), (QKeySequence.StandardKey.ZoomIn, lambda: self.zoom_by(1)),
                           (QKeySequence.StandardKey.ZoomOut, lambda: self.zoom_by(-1)), (QKeySequence(Qt.Key.Key_F3), lambda: self.find_next(1)),
                           (QKeySequence("Shift+F3"), lambda: self.find_next(-1))):
            QShortcut(QKeySequence(keys), self, slot)
        delete = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.canvas, self.remove_selected)
        delete.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)  # no al borrar en el cuadro de buscar
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.cancel_placing)

    def _update_title(self) -> None:
        self.setWindowTitle(f"{'*' if self._dirty else ''}{os.path.basename(self.path)} - {APP_NAME}")

    def _sync_actions(self) -> None:
        chosen = self.canvas.selected is not None
        self.all_pages_button.setEnabled(chosen and len(self.sizes) > 1)
        self.remove_button.setEnabled(chosen)
        self.undo_button.setEnabled(bool(self._undo))
        self.save_button.setEnabled(bool(self.placements))

    def _page_changed(self) -> None:
        current = self.canvas.current_page()
        self.pages.blockSignals(True)
        self.pages.setValue(current + 1)
        self.pages.blockSignals(False)
        self.thumbnails.blockSignals(True)
        self.thumbnails.setCurrentRow(current)
        self.thumbnails.blockSignals(False)

    # ------------------------------------------------------------------ zoom
    def set_zoom(self, mode) -> None:
        self.canvas.zoom_mode = mode
        index = self.zoom.findData(mode)
        if index >= 0:
            self.zoom.setCurrentIndex(index)
        else:
            self.zoom.setEditText(f"{round(mode)} %")
        self.canvas.relayout()

    def zoom_by(self, steps: int) -> None:
        current = self.canvas.scale / POINTS_TO_PIXELS * 100
        levels = [percent for percent in ZOOMS if (percent > current + 1 if steps > 0 else percent < current - 1)]
        if levels:
            self.set_zoom(float(min(levels) if steps > 0 else max(levels)))

    # ------------------------------------------------------------------ buscar
    def matches_on(self, page: int) -> list[tuple[QRectF, bool]]:
        return [(rect, number == self._match_index) for number, (index, rects) in enumerate(self._matches) if index == page for rect in rects]

    def _search(self, text: str) -> None:
        import pypdfium2 as pdfium

        self._matches = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            with pdf_sign.lock:
                for number in range(len(self.sizes)):
                    page = self._document[number]
                    textpage = page.get_textpage()
                    try:
                        width, height = self.sizes[number]
                        convert = pdfium.PdfPosConv(page, (0, 0, round(width * 100), round(height * 100), 0))
                        searcher = textpage.search(text)
                        found = searcher.get_next()
                        while found:
                            index, count = found
                            rects = []
                            for rect_number in range(textpage.count_rects(index, count)):
                                left, bottom, right, top = textpage.get_rect(rect_number)
                                x1, y1 = convert.to_bitmap(left, top)
                                x2, y2 = convert.to_bitmap(right, bottom)
                                rects.append(QRectF(QPointF(x1 / 100, y1 / 100), QPointF(x2 / 100, y2 / 100)).normalized())
                            if rects:
                                self._matches.append((number, rects))
                            found = searcher.get_next()
                        searcher.close()
                    finally:
                        textpage.close()
                        page.close()
        finally:
            QApplication.restoreOverrideCursor()

    def find_next(self, step: int) -> None:
        text = self.find.text()
        if not text:
            self._matches, self._match_index = [], -1
            self.find_status.setText("")
            self.canvas.viewport().update()
            return
        if text != self._last_search:
            self._last_search = text
            self._search(text)
            current = self.canvas.current_page()
            self._match_index = next((number for number, (page, _rects) in enumerate(self._matches) if page >= current), 0) - step
        if not self._matches:
            self.find_status.setText(tr("Sin resultados"))
            self.canvas.viewport().update()
            return
        self._match_index = (self._match_index + step) % len(self._matches)
        page, rects = self._matches[self._match_index]
        self.find_status.setText(f"{self._match_index + 1} / {len(self._matches)}")
        self.canvas.go_to(page, y=max(0.0, rects[0].top() - 60))
        self.canvas.viewport().update()

    # ------------------------------------------------------------------ firmar
    def _fill_sign_menu(self) -> None:
        self.sign_menu.clear()
        for path in signatures.list_signatures(self.signatures_folder):
            self.sign_menu.addAction(self._signature_action(path))
        if self.sign_menu.actions():
            self.sign_menu.addSeparator()
        self.sign_menu.addAction(tr("Mis firmas…"), self.manage_signatures)

    def _signature_action(self, path: str) -> QWidgetAction:
        """Una firma del menú, con su imagen grande: los iconos de un menú se dibujan a 16 píxeles y ahí no se distingue ninguna."""
        action = QWidgetAction(self.sign_menu)
        action.setText(signatures.display_name(path))
        button = QToolButton()
        button.setIcon(signatures.checkered(QImage(path), SIGNATURE_PREVIEW))
        button.setIconSize(SIGNATURE_PREVIEW)
        button.setText(signatures.display_name(path))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setAutoRaise(True)  # se resalta al pasar por encima, como una opción del menú
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        def chosen() -> None:
            self.sign_menu.close()
            self.start_placing(path)

        button.clicked.connect(chosen)
        action.setDefaultWidget(button)
        action.triggered.connect(chosen)  # con el teclado: Intro sobre ella
        return action

    def manage_signatures(self) -> None:
        dialog = signatures.SignaturesDialog(self.signatures_folder, self)
        dialog.exec()
        dialog.deleteLater()

    def start_signing(self) -> None:
        """Desde «Firmar PDF…»: sin firmas guardadas, primero se añade una; con una sola, se empieza a colocar."""
        if self._encrypted:
            QMessageBox.information(self, APP_NAME, tr("Firmar no está disponible en un PDF protegido con contraseña"))
            return
        saved = signatures.list_signatures(self.signatures_folder)
        if not saved:
            self.manage_signatures()
            saved = signatures.list_signatures(self.signatures_folder)
        if len(saved) == 1:
            self.start_placing(saved[0])
        elif saved:
            self.sign_button.showMenu()

    def start_placing(self, path: str) -> None:
        image = QImage(path)
        if image.isNull():
            QMessageBox.warning(self, APP_NAME, tr("No se pudo leer la firma {name}", name=signatures.display_name(path)))
            return
        self.placing, self._placing_image = path, image
        self.canvas.viewport().setCursor(Qt.CursorShape.CrossCursor)
        self.statusBar().showMessage(tr("Haz clic en la página donde va la firma (Esc para cancelar)"))
        self.canvas.setFocus()

    def cancel_placing(self) -> None:
        if self.placing is not None:
            self.placing = self._placing_image = None
            self.canvas._ghost = None
            self.canvas.viewport().setCursor(Qt.CursorShape.ArrowCursor)
            self.statusBar().clearMessage()
            self.canvas.viewport().update()
        elif self.canvas.selected is not None:
            self.canvas.selected = None
            self._selection_changed()

    def new_placement(self, page: int, center: QPointF) -> PlacedSignature:
        """La firma que se pondría con el centro en `center`, a un tamaño razonable para la página."""
        image = self._placing_image
        page_width, page_height = self.sizes[page]
        width = min(DEFAULT_SIGNATURE_WIDTH, page_width * 0.4)
        height = width * image.height() / max(image.width(), 1)
        x = min(max(0.0, center.x() - width / 2), max(0.0, page_width - width))
        y = min(max(0.0, center.y() - height / 2), max(0.0, page_height - height))
        return PlacedSignature(page, x, y, width, height, self.placing, image)

    def place(self, placed: PlacedSignature) -> None:
        self.remember()
        self.placements.append(placed)
        self.canvas.selected = len(self.placements) - 1
        self.cancel_placing()
        self.canvas.selected = len(self.placements) - 1
        self._changed()
        self.statusBar().showMessage(tr("Arrastra la firma para moverla y sus esquinas para cambiar el tamaño (con Mayús, sin mantener la forma)"), 8000)

    def remember(self) -> None:
        self._undo.append([replace(placed) for placed in self.placements])
        del self._undo[:-100]
        self._sync_actions()

    def forget_last(self) -> None:
        if self._undo:
            self._undo.pop()
        self._sync_actions()

    def undo(self) -> None:
        if not self._undo:
            return
        self.placements = self._undo.pop()
        if self.canvas.selected is not None and self.canvas.selected >= len(self.placements):
            self.canvas.selected = None
        self._changed()

    def remove_selected(self) -> None:
        number = self.canvas.selected
        if number is None or number >= len(self.placements):
            return
        self.remember()
        del self.placements[number]
        self.canvas.selected = None
        self._changed()

    def on_all_pages(self) -> None:
        number = self.canvas.selected
        if number is None or number >= len(self.placements):
            return
        source = self.placements[number]
        self.remember()
        for page, (page_width, page_height) in enumerate(self.sizes):
            if page == source.page:
                continue
            x = min(source.x, max(0.0, page_width - source.width))
            y = min(source.y, max(0.0, page_height - source.height))
            self.placements.append(replace(source, page=page, x=x, y=y))
        self._changed()
        self.statusBar().showMessage(tr("Firma puesta en las {count} páginas", count=len(self.sizes)), 5000)

    def _selection_changed(self) -> None:
        self._sync_actions()

    def _changed(self) -> None:
        self._dirty = bool(self.placements)
        self._update_title()
        self._sync_actions()
        self.canvas.viewport().update()

    def _save_folder(self) -> str:
        """Junto al original, salvo que sea una copia temporal (de un comprimido o de un servidor)."""
        folder = os.path.dirname(self.path)
        temporary = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
        if os.path.normcase(os.path.realpath(folder)).startswith(temporary) or not os.access(folder, os.W_OK):
            return os.path.expanduser("~")
        return folder

    def save_signed(self, target: str | None = None) -> bool:
        """Escribe el PDF con las firmas. Sin `target`, se pregunta dónde, proponiendo «nombre (firmado).pdf»."""
        if not self.placements:
            return False
        if target is None:
            suggested = pdf_sign.signed_name(os.path.join(self._save_folder(), os.path.basename(self.path)))
            target, _filter = QFileDialog.getSaveFileName(self, tr("Guardar el PDF firmado"), suggested, "PDF (*.pdf)")
            if not target:
                return False
            if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(self.path)):
                answer = QMessageBox.question(self, APP_NAME, tr("¿Sustituir el original por la versión firmada? No se puede deshacer."))
                if answer != QMessageBox.StandardButton.Yes:
                    return False
        placements = [pdf_sign.Placement(placed.page, placed.x, placed.y, placed.width, placed.height, signatures.signature_image(placed.image))
                      for placed in self.placements]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            pdf_sign.sign(self.path, target, placements)
        except (pdf_sign.SignError, OSError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, APP_NAME, tr("No se pudo guardar el PDF firmado: {exc}", exc=exc))
            return False
        QApplication.restoreOverrideCursor()
        self.load(target)  # se sigue viendo el firmado, ya con las firmas dentro
        self.statusBar().showMessage(tr("Guardado: {path}", path=target), 8000)
        return True

    def closeEvent(self, event) -> None:
        if self.placements:
            answer = QMessageBox.question(self, APP_NAME, tr("Hay firmas sin guardar. ¿Guardar el PDF firmado?"),
                                          QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Cancel or (answer == QMessageBox.StandardButton.Save and not self.save_signed()):
                event.ignore()
                return
        self._close_document()
        super().closeEvent(event)


def _blank_sheet(width: float, height: float):
    """Una hoja en blanco con la forma de la página, del tamaño de las miniaturas."""
    from PySide6.QtGui import QPixmap

    longest = max(width, height, 1)
    image = QImage(max(1, round(THUMB * width / longest)), max(1, round(THUMB * height / longest)), QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    return QPixmapFrom(image)


def QPixmapFrom(image: QImage):  # noqa: N802 - como QPixmap.fromImage, pero con el borde de una hoja
    from PySide6.QtGui import QPixmap

    from .pdf_render import as_sheet

    return QPixmap.fromImage(as_sheet(image))
