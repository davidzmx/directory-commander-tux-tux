"""Mis firmas: imágenes de la firma de cada uno, guardadas en la carpeta de configuración para firmar PDF con ellas.

Al añadir una se puede quitar el fondo claro (la foto o el escaneo de una firma en papel) para que no tape el texto, y se
recorta a lo dibujado. Se guarda una copia en PNG: el archivo original puede borrarse después."""
from __future__ import annotations

import os
import sys
import unicodedata

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QVBoxLayout)

from ..core.fsops import validate_name
from ..core.i18n import tr
from ..core.pdf_sign import SignatureImage

FOLDER_NAME = "signatures"
MAX_SIDE = 1200  # más que de sobra para una firma: más grande solo haría el PDF pesado y quitar el fondo lento
LIGHT = 235  # a partir de aquí (en los tres canales) es fondo: transparente del todo
SOFT = 60  # por debajo, una transición suave, para que los bordes del trazo no queden dentados
IMAGE_FILTER = "*.png *.jpg *.jpeg *.bmp *.gif *.webp *.tif *.tiff"


def folder_of(config_directory: str) -> str:
    return os.path.join(config_directory, FOLDER_NAME)


def list_signatures(folder: str) -> list[str]:
    """Las firmas guardadas, por nombre."""
    try:
        # macOS devuelve los nombres con las tildes separadas (NFD); se dan como se escriben (NFC), que allí abren el mismo archivo.
        names = sorted((unicodedata.normalize("NFC", name) if sys.platform == "darwin" else name
                        for name in os.listdir(folder) if name.lower().endswith(".png")), key=str.casefold)
    except OSError:
        return []
    return [os.path.join(folder, name) for name in names]


def display_name(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def remove_background(image: QImage) -> QImage:
    """Lo casi blanco pasa a transparente, con una transición suave hacia el trazo."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    width, height = image.width(), image.height()
    data = bytearray(image.constBits().tobytes() if hasattr(image.constBits(), "tobytes") else bytes(image.constBits()))
    stride = image.bytesPerLine()
    for row in range(height):
        start = row * stride
        for offset in range(start, start + width * 4, 4):
            lightest = min(data[offset], data[offset + 1], data[offset + 2])  # B, G, R: lo claro lo es en los tres
            if lightest >= LIGHT:
                data[offset + 3] = 0
            elif lightest > LIGHT - SOFT:
                data[offset + 3] = data[offset + 3] * (LIGHT - lightest) // SOFT
    result = QImage(bytes(data), width, height, stride, QImage.Format.Format_ARGB32)
    return result.copy()


def crop_to_content(image: QImage, margin: int = 4) -> QImage:
    """Sin los bordes vacíos (transparentes): la firma ocupa toda la imagen y se coloca donde se ve."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    width, height = image.width(), image.height()
    data = bytes(image.constBits())
    stride = image.bytesPerLine()
    rows = [row for row in range(height) if any(data[row * stride + column * 4 + 3] for column in range(width))]
    if not rows:
        return image
    columns = [column for column in range(width) if any(data[row * stride + column * 4 + 3] for row in range(rows[0], rows[-1] + 1))]
    left, right = max(0, columns[0] - margin), min(width - 1, columns[-1] + margin)
    top, bottom = max(0, rows[0] - margin), min(height - 1, rows[-1] + margin)
    return image.copy(left, top, right - left + 1, bottom - top + 1)


def prepare(image: QImage, clear_background: bool) -> QImage:
    if max(image.width(), image.height()) > MAX_SIDE:
        image = image.scaled(MAX_SIDE, MAX_SIDE, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    if clear_background:
        image = remove_background(image)
    return crop_to_content(image)


def _free_path(folder: str, name: str) -> str:
    candidate = os.path.join(folder, f"{name}.png")
    number = 2
    while os.path.exists(candidate):
        candidate = os.path.join(folder, f"{name} {number}.png")
        number += 1
    return candidate


def add_signature(folder: str, source: str, name: str, clear_background: bool = True) -> str:
    """Guarda una copia preparada de la imagen `source` como la firma `name`. Devuelve su ruta."""
    image = QImage(source)
    if image.isNull():
        raise OSError(tr("No se pudo leer la imagen {name}", name=os.path.basename(source)))
    problem = validate_name(name)
    if problem:
        raise OSError(problem)
    os.makedirs(folder, exist_ok=True)
    path = _free_path(folder, name)
    if not prepare(image, clear_background).save(path, "PNG"):
        raise OSError(tr("No se pudo guardar la firma"))
    return path


def rename_signature(path: str, name: str) -> str:
    problem = validate_name(name)
    if problem:
        raise OSError(problem)
    target = _free_path(os.path.dirname(path), name) if display_name(path) != name else path
    if target != path:
        os.rename(path, target)
    return target


def signature_image(image: QImage) -> SignatureImage:
    """Los píxeles, como los pide el núcleo: BGRA sin premultiplicar y filas sin relleno."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)  # en memoria (little endian) es B, G, R, A
    width, height, stride = image.width(), image.height(), image.bytesPerLine()
    data = bytes(image.constBits())
    row = width * 4
    packed = data if stride == row else b"".join(data[line * stride:line * stride + row] for line in range(height))
    return SignatureImage(width, height, packed[:row * height])


def checkered(image: QImage, size: QSize) -> QIcon:
    """La firma sobre un fondo blanco, como sobre el papel, para la lista."""
    pixmap = QPixmap(size)
    pixmap.fill(QColor("white"))
    painter = QPainter(pixmap)
    scaled = image.scaled(size.width() - 8, size.height() - 8, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    painter.drawImage((size.width() - scaled.width()) // 2, (size.height() - scaled.height()) // 2, scaled)
    painter.end()
    return QIcon(pixmap)


class SignaturesDialog(QDialog):
    """Añadir, renombrar y borrar las firmas."""

    def __init__(self, folder: str, parent=None) -> None:
        super().__init__(parent)
        self.folder = folder
        self.setWindowTitle(tr("Mis firmas"))
        self.resize(520, 380)
        self.list = QListWidget()
        self.list.setViewMode(QListWidget.ViewMode.IconMode)
        self.list.setIconSize(QSize(180, 80))
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setSpacing(8)
        self.list.setMovement(QListWidget.Movement.Static)
        self.clear_background = QCheckBox(tr("Quitar el fondo claro al añadir (para la foto o el escaneo de una firma en papel)"))
        self.clear_background.setChecked(True)
        add = QPushButton(tr("Añadir…"))
        add.clicked.connect(lambda: self.add())  # `clicked` manda si está pulsado: llegaría como `source`
        self.rename_button = QPushButton(tr("Renombrar…"))
        self.rename_button.clicked.connect(self.rename)
        self.delete_button = QPushButton(tr("Borrar"))
        self.delete_button.clicked.connect(self.delete)
        close = QPushButton(tr("Cerrar"))
        close.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        for button in (add, self.rename_button, self.delete_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.clear_background)
        layout.addLayout(buttons)
        self.list.currentItemChanged.connect(lambda *_: self._sync_buttons())
        self.fill()

    def fill(self, select: str | None = None) -> None:
        self.list.clear()
        for path in list_signatures(self.folder):
            item = QListWidgetItem(checkered(QImage(path), self.list.iconSize()), display_name(path))
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.list.addItem(item)
            if path == select:
                self.list.setCurrentItem(item)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        chosen = self.list.currentItem() is not None
        self.rename_button.setEnabled(chosen)
        self.delete_button.setEnabled(chosen)

    def _current(self) -> str | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def add(self, source: str | None = None, name: str | None = None) -> str | None:
        if source is None:
            source, _filter = QFileDialog.getOpenFileName(self, tr("Elegir la imagen de la firma"), "", f"{tr('Imágenes')} ({IMAGE_FILTER})")
            if not source:
                return None
        if name is None:
            name, ok = QInputDialog.getText(self, tr("Mis firmas"), tr("Nombre de la firma:"), text=display_name(source))
            if not ok or not name.strip():
                return None
        try:
            path = add_signature(self.folder, source, name.strip(), self.clear_background.isChecked())
        except OSError as exc:
            QMessageBox.warning(self, tr("Mis firmas"), str(exc))
            return None
        self.fill(path)
        return path

    def rename(self) -> None:
        path = self._current()
        if path is None:
            return
        name, ok = QInputDialog.getText(self, tr("Mis firmas"), tr("Nombre de la firma:"), text=display_name(path))
        if ok and name.strip():
            try:
                self.fill(rename_signature(path, name.strip()))
            except OSError as exc:
                QMessageBox.warning(self, tr("Mis firmas"), str(exc))

    def delete(self) -> None:
        path = self._current()
        if path is None:
            return
        if QMessageBox.question(self, tr("Mis firmas"), tr("¿Borrar la firma «{name}»?", name=display_name(path))) != QMessageBox.StandardButton.Yes:
            return
        try:
            os.remove(path)
        except OSError as exc:
            QMessageBox.warning(self, tr("Mis firmas"), str(exc))
        self.fill()
