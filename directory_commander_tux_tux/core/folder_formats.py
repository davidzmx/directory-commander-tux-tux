"""Formatos de carpeta: la vista, el orden y las columnas con que se ve una carpeta.

Una carpeta usa el suyo si lo tiene. Si no, el de su tipo (fotos, música, vídeos, documentos), que se deduce de lo que contiene.
Si tampoco, se ve como estaba la pestaña. Sin Qt, para poder probarlo sin interfaz."""
from __future__ import annotations

from collections import Counter

from .i18n import tr
from .listing import CONTENT_TYPES

FOLDER_TYPES = {"images": tr("Imágenes"), "audio": tr("Música"), "video": tr("Vídeos"), "documents": tr("Documentos")}
MIN_FILES = 2  # con un solo archivo no hay tipo de carpeta
MIN_SHARE = 0.6  # la parte de los archivos que tiene que ser de un tipo para que la carpeta sea de ese tipo
METADATA_COLUMNS = ("dimensions", "duration", "taken", "camera", "artist", "album", "title", "bitrate")  # las de `file_metadata`
OPTIONAL_COLUMNS = ("size", "type", "modified", "attrs", "tags") + METADATA_COLUMNS  # el nombre siempre se ve; el resto, según la carpeta
_KEYS = {"view": str, "sort": str, "reverse": bool, "folder_sort": str, "folder_reverse": bool, "columns": list, "order": list, "widths": dict}


def folder_type(extensions) -> str | None:
    """El tipo que tiene la mayoría de los archivos, o None si no lo tiene ninguno. Las carpetas no cuentan: se pasan solo extensiones de archivos."""
    counts: Counter = Counter()
    total = 0
    for extension in extensions:
        total += 1
        kind = next((key for key in FOLDER_TYPES if extension in CONTENT_TYPES[key][1]), None)
        if kind is not None:
            counts[kind] += 1
    if total < MIN_FILES or not counts:
        return None
    kind, count = counts.most_common(1)[0]
    return kind if count >= MIN_FILES and count / total >= MIN_SHARE else None


def normalize(raw) -> dict | None:
    """Un formato guardado, sin lo que no sea válido. Acepta el de versiones anteriores: [vista, columna, al revés]."""
    if isinstance(raw, list) and len(raw) == 3:
        raw = {"view": raw[0], "sort": raw[1], "reverse": raw[2]}
    if not isinstance(raw, dict):
        return None
    result = {key: value for key, value in raw.items() if key in _KEYS and isinstance(value, _KEYS[key])}
    if "columns" in result:
        result["columns"] = [key for key in dict.fromkeys(result["columns"]) if key in OPTIONAL_COLUMNS]
    if "order" in result:
        result["order"] = [key for key in dict.fromkeys(result["order"]) if isinstance(key, str)]
    if "widths" in result:
        result["widths"] = {key: value for key, value in result["widths"].items()
                            if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool) and 20 <= value <= 4000}
    return result or None


def describe(fmt: dict | None) -> str:
    """Para el menú: «Miniaturas · por tamaño»."""
    if not fmt:
        return ""
    views = {"list": tr("Lista"), "details": tr("Detalles"), "smallicons": tr("Iconos pequeños"), "largeicons": tr("Iconos grandes"),
             "tiles": tr("Mosaicos"), "thumbnails": tr("Miniaturas")}
    sorts = {"name": tr("nombre"), "size": tr("tamaño"), "type": tr("tipo"), "modified": tr("modificación"), "attrs": tr("atributos")}
    parts = [views.get(fmt.get("view"), "")]
    if fmt.get("sort") in sorts:
        parts.append(tr("por {column}", column=sorts[fmt["sort"]]) + (" ↓" if fmt.get("reverse") else ""))
    if fmt.get("folder_sort") in sorts:
        parts.append(tr("carpetas por {column}", column=sorts[fmt["folder_sort"]]) + (" ↓" if fmt.get("folder_reverse") else ""))
    return " · ".join(part for part in parts if part)
