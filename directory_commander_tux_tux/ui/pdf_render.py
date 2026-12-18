"""Páginas de PDF como imágenes, para las miniaturas, la vista previa y la tarjeta al pasar el ratón. Las dibuja PDFium (pypdfium2).

PDFium no admite que dos hilos lo usen a la vez: todo pasa por un candado. Sin pypdfium2 instalado, los PDF siguen con su icono."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QImage, QPainter, QPen

try:
    import pypdfium2 as pdfium
except ImportError:  # un paquete hecho sin él, o una instalación a mano incompleta
    pdfium = None

PDF_EXTENSIONS = {"pdf"}
MAX_PDF_BYTES = 512 * 1024 * 1024  # de un comprimido o un servidor se lee a memoria: no algo enorme
from ..core.pdf_sign import lock as _lock  # el mismo que el visor y la firma: PDFium, de uno en uno


def available() -> bool:
    return pdfium is not None


@dataclass
class Page:
    image: QImage
    index: int
    count: int  # las páginas del documento


def render(source, index: int = 0, max_side: int = 256, password: str | None = None) -> Page | None:
    """La página `index` de `source` (una ruta o los bytes del archivo), que quepa en un cuadrado de `max_side` píxeles.
    Con fondo blanco, como en papel. None si no es un PDF que se pueda leer, como uno protegido con contraseña."""
    if pdfium is None:
        return None
    with _lock:
        try:
            document = pdfium.PdfDocument(source, password=password)
        except Exception:  # noqa: BLE001 - dañado, cifrado o que no es un PDF: se queda el icono
            return None
        try:
            count = len(document)
            if not count:
                return None
            index = max(0, min(index, count - 1))
            page = document[index]
            try:
                width, height = page.get_size()
                scale = max_side / max(width, height, 1)
                bitmap = page.render(scale=scale, fill_color=(255, 255, 255, 255), prefer_bgrx=True, draw_annots=True)
                # PDFium da los píxeles en BGRx: en memoria, como un QImage RGB32. Se copian: el búfer es de PDFium.
                image = QImage(bitmap.buffer, bitmap.width, bitmap.height, bitmap.stride, QImage.Format.Format_RGB32).copy()
            finally:
                page.close()
        except Exception:  # noqa: BLE001
            return None
        finally:
            document.close()
    return Page(image, index, count)


def page_count(source) -> int:
    """Cuántas páginas tiene, o 0 si no se puede leer."""
    if pdfium is None:
        return 0
    with _lock:
        try:
            document = pdfium.PdfDocument(source)
        except Exception:  # noqa: BLE001
            return 0
        try:
            return len(document)
        finally:
            document.close()


def as_sheet(image: QImage) -> QImage:
    """La página con un borde fino: una hoja blanca sobre un fondo blanco no se distinguiría."""
    if image.isNull():
        return image
    sheet = image.convertToFormat(QImage.Format.Format_ARGB32)
    painter = QPainter(sheet)
    painter.setPen(QPen(QColor(0, 0, 0, 70), 1))
    painter.drawRect(0, 0, sheet.width() - 1, sheet.height() - 1)
    painter.end()
    return sheet
