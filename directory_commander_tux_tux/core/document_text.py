"""El texto de los documentos de Office (Word, Excel, PowerPoint, OpenDocument) y de los PDF, para buscar dentro de ellos. Sin Qt.

Un .docx o un .ods es un ZIP con el texto en XML: se quitan las etiquetas, juntando sin nada lo que Word parte en trozos dentro de una frase
y separando los párrafos y las celdas. Los PDF, con PDFium (pypdfium2), página a página. Se da el texto a trozos (un XML, una página), para
dejar de leer en cuanto se encuentra lo buscado. No se mira: los .doc y .xls antiguos, ni el texto de los PDF escaneados (son imágenes).
"""
from __future__ import annotations

import html
import io
import re
import zipfile

OFFICE = {
    "docx": "word", "docm": "word", "dotx": "word", "dotm": "word",
    "xlsx": "excel", "xlsm": "excel", "xltx": "excel", "xltm": "excel",
    "pptx": "powerpoint", "pptm": "powerpoint", "potx": "powerpoint", "ppsx": "powerpoint",
    "odt": "opendocument", "ods": "opendocument", "odp": "opendocument", "odg": "opendocument",
    "ott": "opendocument", "ots": "opendocument", "otp": "opendocument",
}
EXTENSIONS = frozenset(OFFICE) | {"pdf"}
MAX_MEMBER_BYTES = 64 * 1024 ** 2  # lo que se descomprime de cada XML, como mucho: un ZIP hecho a propósito podría ocupar muchísimo

_MEMBERS = {
    "word": re.compile(r"word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml"),
    "excel": re.compile(r"xl/(sharedStrings|worksheets/sheet\d+)\.xml"),
    "powerpoint": re.compile(r"ppt/(slides/slide\d+|notesSlides/notesSlide\d+)\.xml"),
    "opendocument": re.compile(r"(content|styles)\.xml"),  # en styles.xml, los encabezados y pies de página
}
# Lo que acaba un párrafo, una celda o una línea: ahí va un salto. Lo demás se quita sin dejar nada, para no partir las palabras.
_BREAKS = re.compile(r"</(?:w:p|a:p|text:p|text:h|si|c|is|table:table-cell)>|<(?:w:br|w:cr|a:br|text:line-break)\b[^>]*/>")
_SPACES = re.compile(r"<(?:w:tab|text:tab|text:s)\b[^>]*/>")
# En las hojas de Excel, una celda de texto guarda el número de su texto en sharedStrings.xml: ese número no es lo que se ve en la celda.
_SHARED_CELL = re.compile(r"<c\b[^>]*\bt=\"s\"(?:[^>]*[^/>])?>.*?</c>", re.DOTALL)
# Lo que no es texto del documento, aunque esté entre etiquetas: las fórmulas de Excel, los campos de Word, lo borrado con control de cambios.
# Sin las que se cierran solas («<f/>»): de esas no hay nada que quitar, y la búsqueda del cierre se comería lo que viene detrás.
_HIDDEN = re.compile(r"<(f|w:instrText|w:delText|text:tracked-changes)\b(?:[^>]*[^/>])?>.*?</\1>", re.DOTALL)
_DOCTYPE = re.compile(r"<!DOCTYPE[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]*>")
_WHITESPACE = re.compile(r"\s+")


def extension_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def is_document(name: str) -> bool:
    return extension_of(name) in EXTENSIONS


def name_patterns() -> list[str]:
    """Para `find -iname`: los que se dejan para mirar después, en vez de leerlos con `grep`."""
    return [f"*.{extension}" for extension in sorted(EXTENSIONS)]


def xml_text(data: bytes) -> str:
    """El texto de un XML de Office u OpenDocument. Con expresiones regulares y no con un analizador de XML: no se resuelve ninguna entidad
    que el archivo defina (no hay forma de que una crezca sin fin), y basta con lo que va entre las etiquetas."""
    text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8", "replace")
    text = _DOCTYPE.sub("", text)
    text = _SHARED_CELL.sub("\n", text)
    text = _HIDDEN.sub("", text)
    text = _BREAKS.sub("\n", text)
    text = _SPACES.sub(" ", text)
    return html.unescape(_TAG.sub("", text))


def _office_pieces(source, family: str, is_cancelled):
    try:
        with zipfile.ZipFile(source) as archive:
            pattern = _MEMBERS[family]
            for info in archive.infolist():
                if is_cancelled and is_cancelled():
                    return
                if info.is_dir() or not pattern.fullmatch(info.filename):
                    continue
                with archive.open(info) as member:
                    data = member.read(MAX_MEMBER_BYTES)
                yield xml_text(data)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, ValueError, NotImplementedError, RuntimeError):
        return  # dañado, cifrado o que no es lo que dice su extensión: no tiene texto que encontrar


def _pdf_pieces(source, is_cancelled):
    try:
        import pypdfium2 as pdfium
    except ImportError:  # un paquete hecho sin él
        return
    from .pdf_sign import lock  # PDFium no admite dos hilos a la vez: el mismo candado que las miniaturas, el visor y la firma

    with lock:
        try:
            document = pdfium.PdfDocument(source)
        except Exception:  # noqa: BLE001 - dañado, con contraseña o que no es un PDF
            return
    try:
        with lock:
            count = len(document)
        for index in range(count):
            if is_cancelled and is_cancelled():
                return
            # Página a página, soltando el candado entre una y otra: las miniaturas no esperan a que se lea un PDF entero.
            with lock:
                try:
                    page = document[index]
                    try:
                        textpage = page.get_textpage()
                        try:
                            text = textpage.get_text_bounded()
                        finally:
                            textpage.close()
                    finally:
                        page.close()
                except Exception:  # noqa: BLE001 - una página que no se deja leer: se sigue con las demás
                    continue
            # Cada línea acaba en un salto: una frase que sigue en la línea siguiente se encuentra igual.
            yield _WHITESPACE.sub(" ", text)
    finally:
        with lock:
            document.close()


def pieces(source, name: str, is_cancelled=None):
    """El texto de `source` (una ruta, los bytes o un archivo abierto que se pueda recorrer) a trozos. Nada si no es un documento o no se puede
    leer."""
    extension = extension_of(name)
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    if extension == "pdf":
        if isinstance(source, io.BytesIO):
            source = source.getvalue()  # PDFium lee los bytes; un archivo de Python abierto, no
        yield from _pdf_pieces(source, is_cancelled)
    elif extension in OFFICE:
        yield from _office_pieces(source, OFFICE[extension], is_cancelled)


def matches(source, name: str, matcher, is_cancelled=None) -> bool:
    for text in pieces(source, name, is_cancelled):
        if is_cancelled and is_cancelled():
            return False
        if text and matcher(text):
            return True
    return False
