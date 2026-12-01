"""Lo que muestran las columnas de metadatos: medidas, duración, fecha de captura, cámara, etiquetas de la música y tasa de bits. Sin Qt.

Se lee solo la cabecera de cada archivo: el EXIF de una foto, o lo que `media_info` sabe de un vídeo o una canción. Las medidas de una
imagen las da quien llama (`image_size`), porque las sabe leer Qt sin cargarla entera.
"""
from __future__ import annotations

import datetime
import os
import struct
import time
from dataclasses import dataclass

from . import media_info
from .i18n import N_

# (clave, título) en el orden en que se ofrecen. Ninguna se ve de serie: se eligen con el clic derecho en la cabecera.
COLUMNS = (("dimensions", N_("Dimensiones")), ("duration", N_("Duración")), ("taken", N_("Fecha de captura")), ("camera", N_("Cámara")),
           ("artist", N_("Artista")), ("album", N_("Álbum")), ("title", N_("Título")), ("bitrate", N_("Tasa de bits")))
KEYS = tuple(key for key, _label in COLUMNS)
RIGHT_ALIGNED = {"dimensions", "duration", "bitrate"}
EXIF_EXTENSIONS = {"jpg", "jpeg", "jfif", "tif", "tiff", "png", "webp", "dng", "nef", "cr2", "arw", "orf", "rw2"}
IMAGE_EXTENSIONS = EXIF_EXTENSIONS | {"gif", "bmp", "ico", "avif", "heic", "heif", "svg", "tga", "pcx", "ppm", "pgm", "pbm", "xpm", "jxl", "qoi"}
HEAD_BYTES = 256 * 1024  # el EXIF de una foto va al principio; el de un PNG o un WebP se busca en sus trozos


@dataclass
class FileMetadata:
    width: int = 0
    height: int = 0
    duration: float = 0.0
    taken: float | None = None  # segundos desde 1970; la hora del reloj de la cámara, tomada como de este equipo
    camera: str = ""
    artist: str = ""
    album: str = ""
    title: str = ""
    bitrate: int = 0  # bits por segundo

    def text(self, key: str) -> str:
        if key == "dimensions":
            return f"{self.width} × {self.height}" if self.width and self.height else ""
        if key == "duration":
            return media_info.format_duration(self.duration) if self.duration > 0 else ""
        if key == "bitrate":
            return f"{round(self.bitrate / 1000)} kb/s" if self.bitrate else ""
        if key == "taken":
            return ""  # la fecha la escribe quien la muestra, con su formato
        return getattr(self, key, "") or ""

    def sort_value(self, key: str):
        """Para ordenar: un número o un texto. Lo que no se sabe va al final en orden ascendente."""
        if key == "dimensions":
            return self.width * self.height
        if key == "taken":
            return self.taken if self.taken is not None else -1.0
        if key in ("duration", "bitrate"):
            return getattr(self, key)
        return (getattr(self, key) or "").casefold()


def has_metadata(extension: str) -> bool:
    """Si vale la pena abrir un archivo con esa extensión para estas columnas."""
    return extension in IMAGE_EXTENSIONS or media_info.is_media_extension(extension)


def read(path: str, ffmpeg_dir: str = "", image_size=None) -> FileMetadata | None:
    """Lo que se sepa del archivo, o None si no es una imagen, un vídeo o un sonido. `image_size(path)` da (ancho, alto)."""
    extension = os.path.splitext(path)[1].lstrip(".").lower()
    if extension in IMAGE_EXTENSIONS:
        found = FileMetadata()
        if image_size is not None:
            found.width, found.height = image_size(path)
        if extension in EXIF_EXTENSIONS:
            fields = exif_fields(path)
            found.camera = camera_name(fields.get(0x010F, ""), fields.get(0x0110, ""))
            found.taken = exif_time(fields)
        return found
    if media_info.is_media_extension(extension):
        info = media_info.read_media_info(path, ffmpeg_dir)
        if info is None:
            return None
        return FileMetadata(info.width, info.height, info.duration, None, "", info.artist, info.album, info.title, info.bitrate)
    return None


def camera_name(make: str, model: str) -> str:
    """Muchas cámaras repiten la marca en el modelo («Canon» y «Canon EOS 80D»): entonces basta con el modelo."""
    make, model = make.strip(), model.strip()
    if not make or model.casefold().startswith(make.split()[0].casefold()):
        return model
    return f"{make} {model}".strip()


def exif_time(fields: dict[int, str]) -> float | None:
    """La fecha del EXIF no dice de qué zona es: se toma como la de este equipo, para que se vea la hora que marcaba la cámara."""
    for tag in (0x9003, 0x9004, 0x0132):  # la de captura, la de digitalización y la del archivo
        try:
            moment = datetime.datetime.strptime(fields[tag][:19], "%Y:%m:%d %H:%M:%S")
            return float(time.mktime(moment.timetuple()))
        except (KeyError, ValueError, OverflowError):
            continue
    return None


# ------------------------------------------------------------------ EXIF
def exif_fields(path: str) -> dict[int, str]:
    """Los textos del EXIF que interesan: marca, modelo y fechas. Vacío si no tiene o no se entiende."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(HEAD_BYTES)
            tiff = _exif_block(head, handle)
    except OSError:
        return {}
    return _tiff_texts(tiff) if tiff else {}


def _exif_block(head: bytes, handle) -> bytes:
    if head[:2] == b"\xff\xd8":  # JPEG: el segmento APP1 con «Exif»
        position = 2
        while position + 4 <= len(head) and head[position] == 0xFF:
            marker, length = head[position + 1], struct.unpack(">H", head[position + 2:position + 4])[0]
            if marker == 0xE1 and head[position + 4:position + 10] == b"Exif\0\0":
                return head[position + 10:position + 2 + length]
            if marker in (0xDA, 0xD9) or length < 2:
                break
            position += 2 + length
        return b""
    if head[:4] in (b"II*\0", b"MM\0*"):  # TIFF y los RAW que lo son por dentro
        return head
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return _png_exif(handle)
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return _webp_exif(handle)
    return b""


def _png_exif(handle) -> bytes:
    handle.seek(8)
    while True:
        header = handle.read(8)
        if len(header) < 8:
            return b""
        length, kind = struct.unpack(">I4s", header)
        if kind == b"eXIf":
            return handle.read(min(length, HEAD_BYTES))
        if kind == b"IEND":
            return b""
        handle.seek(length + 4, os.SEEK_CUR)


def _webp_exif(handle) -> bytes:
    handle.seek(12)
    while True:
        header = handle.read(8)
        if len(header) < 8:
            return b""
        kind, length = struct.unpack("<4sI", header)
        if kind == b"EXIF":
            data = handle.read(min(length, HEAD_BYTES))
            return data[6:] if data.startswith(b"Exif\0\0") else data
        handle.seek(length + (length & 1), os.SEEK_CUR)


def _tiff_texts(tiff: bytes) -> dict[int, str]:
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return {}
    order = "<" if tiff[:2] == b"II" else ">"
    found: dict[int, str] = {}
    wanted = {0x010F, 0x0110, 0x0132, 0x9003, 0x9004}

    def walk(offset: int, depth: int) -> None:
        if depth > 2 or not 8 <= offset <= len(tiff) - 2:
            return
        count = struct.unpack_from(order + "H", tiff, offset)[0]
        for entry in range(offset + 2, min(offset + 2 + count * 12, len(tiff) - 11), 12):
            tag, kind, amount, value = struct.unpack_from(order + "HHII", tiff, entry)
            if tag == 0x8769:
                walk(value, depth + 1)
            elif tag in wanted and kind == 2 and amount:
                raw = tiff[entry + 8:entry + 8 + amount] if amount <= 4 else tiff[value:value + amount]
                found[tag] = raw.split(b"\0", 1)[0].decode("utf-8", "replace").strip()

    try:
        walk(struct.unpack_from(order + "I", tiff, 4)[0], 0)
    except struct.error:
        return found
    return found
