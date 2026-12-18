"""Firmar un PDF con imágenes: cada firma es una imagen que se dibuja en el contenido de una página, como lo impreso.

Las posiciones son las de la página tal como se ve: en puntos, desde su esquina de arriba a la izquierda, con el giro de la
página (`/Rotate`) y su recorte (CropBox) ya aplicados, como la dibuja PDFium. Aquí se pasan a las coordenadas del PDF, que
empiezan abajo a la izquierda y no giran, para que la firma quede donde se vio y derecha.

Sin Qt: las imágenes llegan ya como píxeles BGRA (azul, verde, rojo, alfa, un byte cada uno, de arriba abajo)."""
from __future__ import annotations

import ctypes
import os
import tempfile
import threading
from dataclasses import dataclass

from .i18n import tr

try:
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c
except ImportError:  # un paquete hecho sin él
    pdfium = pdfium_c = None

# El mismo candado que las miniaturas: PDFium no admite dos hilos a la vez. Lo comparte la interfaz (ui/pdf_render.py).
lock = threading.RLock()
_PRECISION = 100  # FPDF_DeviceToPage trabaja con enteros: con un lienzo cien veces mayor, centésimas de punto


def available() -> bool:
    return pdfium is not None


@dataclass
class SignatureImage:
    width: int
    height: int
    bgra: bytes  # width * height * 4 bytes, filas de arriba abajo sin relleno


@dataclass
class Placement:
    page: int  # desde 0
    x: float  # en puntos, desde la esquina de arriba a la izquierda de la página tal como se ve
    y: float
    width: float
    height: float
    image: SignatureImage


class SignError(Exception):
    pass


def _corner(page, width: float, height: float, x: float, y: float) -> tuple[float, float]:
    """Un punto de la página tal como se ve, en coordenadas del PDF."""
    args = (0, 0, max(1, round(width * _PRECISION)), max(1, round(height * _PRECISION)), 0)
    return pdfium.PdfPosConv(page, args).to_page(round(x * _PRECISION), round(y * _PRECISION))


def placement_matrix(page, placement: Placement):
    """La matriz que lleva el cuadrado unidad de la imagen (0,0 abajo a la izquierda) a su sitio en la página. Con las tres
    esquinas basta: así sale bien con cualquier giro y cualquier recorte."""
    width, height = page.get_size()
    left, top = placement.x, placement.y
    right, bottom = placement.x + placement.width, placement.y + placement.height
    origin = _corner(page, width, height, left, bottom)
    across = _corner(page, width, height, right, bottom)
    up = _corner(page, width, height, left, top)
    return pdfium.PdfMatrix(across[0] - origin[0], across[1] - origin[1], up[0] - origin[0], up[1] - origin[1], origin[0], origin[1])


def _image_object(document, image: SignatureImage):
    bitmap = pdfium.PdfBitmap.new_native(image.width, image.height, pdfium_c.FPDFBitmap_BGRA)
    stride = bitmap.stride
    row = image.width * 4
    if len(image.bgra) < row * image.height:
        raise SignError(tr("La imagen de la firma está incompleta"))
    for line in range(image.height):  # PDFium puede rellenar cada fila: se copian una a una
        ctypes.memmove(ctypes.addressof(bitmap.buffer) + line * stride, image.bgra[line * row:(line + 1) * row], row)
    picture = pdfium.PdfImage.new(document)
    picture.set_bitmap(bitmap)
    bitmap.close()
    return picture


def sign(source: str, target: str, placements: list[Placement], password: str | None = None) -> None:
    """Escribe en `target` el PDF `source` con las firmas. `source` no se toca, aunque `target` sea el mismo archivo: se
    escribe aparte y luego se cambia por el original. Se guarda añadiendo los cambios al final (incremental), para que las
    firmas digitales que ya tuviera sigan ahí."""
    if pdfium is None:
        raise SignError(tr("Falta la biblioteca pypdfium2"))
    if not placements:
        raise SignError(tr("No hay ninguna firma que guardar"))
    with open(source, "rb") as handle:
        data = handle.read()  # en memoria: el original queda libre para poder sustituirlo
    with lock:
        try:
            document = pdfium.PdfDocument(data, password=password)
        except pdfium.PdfiumError as exc:
            raise SignError(tr("No se pudo abrir el PDF: {exc}", exc=exc)) from exc
        try:
            if pdfium_c.FPDF_GetSecurityHandlerRevision(document) != -1:
                raise SignError(tr("El PDF está protegido con contraseña: no se puede firmar sin perder la protección"))
            pages = sorted({placement.page for placement in placements})
            for number in pages:
                if not 0 <= number < len(document):
                    raise SignError(tr("La página {number} no existe", number=number + 1))
                page = document[number]
                try:
                    for placement in (item for item in placements if item.page == number):
                        picture = _image_object(document, placement.image)
                        picture.set_matrix(placement_matrix(page, placement))
                        page.insert_obj(picture)
                    page.gen_content()
                finally:
                    page.close()
            folder = os.path.dirname(os.path.abspath(target))
            handle, temporary = tempfile.mkstemp(prefix=".firmando-", suffix=".pdf", dir=folder)
            os.close(handle)
            try:
                try:
                    document.save(temporary, flags=pdfium_c.FPDF_INCREMENTAL)
                except pdfium.PdfiumError:
                    document.save(temporary)  # si el incremental no puede con este PDF, completo
                os.replace(temporary, target)
            except BaseException:
                if os.path.exists(temporary):
                    os.remove(temporary)
                raise
        finally:
            document.close()


def signed_name(path: str) -> str:
    """«contrato.pdf» → «contrato (firmado).pdf», sin pisar uno que ya exista."""
    folder, name = os.path.split(path)
    stem, extension = os.path.splitext(name)
    candidate = os.path.join(folder, f"{stem} ({tr('firmado')}){extension or '.pdf'}")
    number = 2
    while os.path.exists(candidate):
        candidate = os.path.join(folder, f"{stem} ({tr('firmado')} {number}){extension or '.pdf'}")
        number += 1
    return candidate
