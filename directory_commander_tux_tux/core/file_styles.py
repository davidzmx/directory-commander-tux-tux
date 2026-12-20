"""El estilo propio de un archivo o una carpeta: un color, un fondo detrás del nombre y negrita, cursiva, subrayado, tachado o atenuado. Sin Qt.

Se pone a mano desde el clic derecho («Estilo») y manda sobre los demás colores del nombre: el de la etiqueta y el del tipo. Lo que
no fija (p. ej. una negrita sin color) deja ver lo de debajo. Se guarda como las etiquetas (ver `file_attributes`): en Linux, en el
atributo extendido `user.directory-commander-tux-tux.style` del propio archivo; donde no se puede, en `file_styles.json`.

Como texto, el estilo es una lista separada por comas: el color («#e03131»), el fondo («bg#ffd43b») y las marcas («bold», «italic»,
«underline», «strike», «faded»), siempre en ese orden. Vacío: sin estilo. Con fondo, el color se usa tal cual, sin ajustarlo al tema:
los dos se eligen juntos.
"""
from __future__ import annotations

import re

from . import file_attributes
from .i18n import N_

XATTR = "user.directory-commander-tux-tux.style"
DB_NAME = "file_styles.json"
SAVED_KEY = "file_saved_styles"  # los estilos guardados con nombre, {"name", "style"}, en su orden: salen los primeros en el menú
WHOLE_ROW_KEY = "file_styles_whole_row"  # en detalles, toda la fila con el estilo, no solo el nombre
FLAGS = ("bold", "italic", "underline", "strike", "faded")
STYLE_FILTER_KEY = "style:any"  # en el filtro de contenido: solo lo que tiene estilo propio
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
BG = "bg"  # delante del color del fondo: «bg#ffd43b»

# Los de los menús. Se ajustan al tema al pintarlos, para que se lean sobre el fondo claro y sobre el oscuro.
COLORS = (("#2f6fd0", N_("Azul")), ("#2f9e44", N_("Verde")), ("#e8590c", N_("Naranja")), ("#9c36b5", N_("Morado")), ("#e03131", N_("Rojo")))
PRESETS = ((N_("Negrita"), "bold"), (N_("Negrita azul"), "#2f6fd0,bold"), (N_("Negrita verde"), "#2f9e44,bold"),
           (N_("Negrita naranja"), "#e8590c,bold"), (N_("Negrita morada"), "#9c36b5,bold"), (N_("Negrita roja"), "#e03131,bold"),
           (N_("Blanco sobre rojo"), "#ffffff,bg#e03131"), (N_("Blanco sobre azul"), "#ffffff,bg#2f6fd0"),
           (N_("Blanco sobre verde"), "#ffffff,bg#2f9e44"), (N_("Negro sobre amarillo"), "#000000,bg#ffd43b"),
           (N_("Atenuado"), "faded"), (N_("Cursiva"), "italic"), (N_("Subrayado"), "underline"), (N_("Tachado"), "strike"))


def clean(raw) -> str:
    """El estilo tal como se guarda, o "" si no tiene nada. Admite el texto o un diccionario como el de `parts`."""
    if isinstance(raw, dict):
        background = raw.get("background") or ""
        raw = ",".join([raw.get("color") or "", BG + background if background else "", *(flag for flag in FLAGS if raw.get(flag) is True)])
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", "replace")
    if not isinstance(raw, str):
        return ""
    tokens = {token.strip().lower() for token in raw.split(",") if token.strip()}
    color = next((token for token in sorted(tokens) if _HEX.fullmatch(token)), "")
    background = next((token for token in sorted(tokens) if token.startswith(BG) and _HEX.fullmatch(token[len(BG):])), "")
    return ",".join([color] * bool(color) + [background] * bool(background) + [flag for flag in FLAGS if flag in tokens])


def parts(style) -> dict:
    """{"color": "#..." o "", "background": "#..." o "", "bold": bool, ...}"""
    tokens = clean(style).split(",") if clean(style) else []
    color = tokens[0] if tokens and tokens[0].startswith("#") else ""
    background = next((token[len(BG):] for token in tokens if token.startswith(BG)), "")
    return {"color": color, "background": background, **{flag: flag in tokens for flag in FLAGS}}


def with_color(style, color: str) -> str:
    """El mismo estilo con otro color (o sin él), conservando el fondo, la negrita y lo demás."""
    return clean({**parts(style), "color": color})


def text_on(background: str) -> str:
    """El color de letra que se lee sobre ese fondo, si el estilo no fija uno: negro sobre lo claro, blanco sobre lo oscuro."""
    red, green, blue = (int(background[i:i + 2], 16) for i in (1, 3, 5))
    return "#000000" if 0.299 * red + 0.587 * green + 0.114 * blue > 150 else "#ffffff"


def clean_name(raw) -> str:
    return " ".join(raw.split())[:64] if isinstance(raw, str) else ""


def clean_saved(raw) -> list[dict]:
    """Los estilos guardados, en su orden. Sin nombre o sin nada que aplicar, se descartan; un nombre repetido (sin mirar
    mayúsculas) solo cuenta la primera vez."""
    saved, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name, style = clean_name(item.get("name")), clean(item.get("style"))
        if name and style and name.casefold() not in seen:
            seen.add(name.casefold())
            saved.append({"name": name, "style": style})
    return saved


def with_saved(saved, name: str, style: str) -> list[dict]:
    """La lista con ese estilo guardado: si ya había uno con ese nombre, se cambia en su sitio; si no, va al final."""
    found = clean_saved(saved)
    name = clean_name(name)
    for position, item in enumerate(found):
        if item["name"].casefold() == name.casefold():
            found[position] = {"name": item["name"], "style": clean(style)}
            return clean_saved(found)
    return clean_saved([*found, {"name": name, "style": style}])


def parse(raw: bytes) -> str:
    return clean(raw)


def encode(style) -> bytes:
    return clean(style).encode("utf-8")


class StyleStore(file_attributes.AttributeStore):
    def __init__(self, db_path: str | None, use_xattr: bool | None = None) -> None:
        super().__init__(db_path, XATTR, parse, encode, clean, use_xattr)


def use(db_path: str | None, use_xattr: bool | None = None) -> StyleStore | None:
    """El que usa el programa, con su lista propia en `db_path`. Sin lista (None), ninguno."""
    found = StyleStore(db_path, use_xattr) if db_path is not None else None
    file_attributes.register("styles", found)
    return found


def store() -> StyleStore | None:
    return file_attributes.registered("styles")
