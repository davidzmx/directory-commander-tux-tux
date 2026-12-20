"""Etiquetas de archivos: «Importante», «Revisado»… puestas a mano, con su color. Sin Qt.

Dónde se guardan:
- en Linux, en el propio archivo, en el atributo extendido `user.xdg.tags` (la convención de freedesktop, separadas por comas).
  Así viajan con el archivo al copiarlo o moverlo, y las ven otros programas que siguen la misma convención;
- donde eso no se puede (Windows, un sistema de archivos sin atributos extendidos, como FAT o algunos montajes de red), en una
  lista propia, `file_tags.json`, junto a la configuración. Esa lista sigue al archivo solo cuando se copia, se mueve, se renombra
  o se borra con este programa (ver `file_attributes`).

En un servidor, dentro de un comprimido y en «Este equipo» no hay etiquetas.
"""
from __future__ import annotations

import re

from . import file_attributes

KEY = "file_tags"
COLOR_NAMES_KEY = "file_tags_color_names"
XATTR = "user.xdg.tags"
DB_NAME = "file_tags.json"
UNKNOWN_COLOR = "#8d8d8d"  # las que llegan de otro programa y aquí no tienen color
MAX_NAME = 64
_HEX = re.compile(r"#[0-9a-fA-F]{6}")

# Los símbolos que puede llevar una etiqueta en lugar del punto (se dibujan en ui/tag_icons.py). "" es el punto.
ICONS = ("star", "flag", "clock", "check", "exclamation", "heart", "lock", "eye", "fire", "bookmark", "person", "home")
DEFAULT_ICONS = {"importante": "exclamation", "pendiente": "clock", "revisado": "check", "personal": "heart"}

DEFAULT_TAGS = [
    {"name": "Importante", "color": "#e5484d", "icon": "exclamation"},
    {"name": "Pendiente", "color": "#f5a524", "icon": "clock"},
    {"name": "Revisado", "color": "#46a758", "icon": "check"},
    {"name": "Personal", "color": "#8e4ec6", "icon": "heart"},
]


def clean_name(raw) -> str:
    """El nombre de una etiqueta tal como se guarda, o "" si no vale. Sin comas: separan las etiquetas en el atributo."""
    if not isinstance(raw, str):
        return ""
    name = " ".join(raw.replace(",", " ").split())
    return name[:MAX_NAME]


def clean_icon(raw) -> str:
    return raw if isinstance(raw, str) and raw in ICONS else ""


def clean(raw) -> list[dict]:
    """Las etiquetas definidas, en su orden. Un nombre repetido (sin mirar mayúsculas) solo cuenta la primera vez.
    Sin la clave "icon" (las guardadas antes de que hubiera iconos), las de serie toman el suyo; con "icon": "", el punto."""
    tags, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name, color = clean_name(item.get("name")), item.get("color")
        if not name or name.casefold() in seen or not isinstance(color, str) or not _HEX.fullmatch(color):
            continue
        seen.add(name.casefold())
        icon = clean_icon(item["icon"]) if "icon" in item else DEFAULT_ICONS.get(name.casefold(), "")
        tags.append({"name": name, "color": color.lower(), "icon": icon})
    return tags


def clean_tags(raw) -> tuple[str, ...]:
    """Las etiquetas de un archivo: sin vacías ni repetidas, en el orden en que llegan."""
    found, seen = [], set()
    for item in raw if isinstance(raw, (list, tuple)) else ():
        name = clean_name(item)
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            found.append(name)
    return tuple(found)


def parse(raw: bytes) -> tuple[str, ...]:
    return clean_tags(raw.decode("utf-8", "replace").split(","))


def encode(tags) -> bytes:
    return ",".join(clean_tags(tags)).encode("utf-8")


def ordered(tags, defined) -> tuple[str, ...]:
    """Las de un archivo en el orden de la lista de etiquetas (la primera manda en el color); las desconocidas, al final."""
    rank = {tag["name"].casefold(): position for position, tag in enumerate(clean(defined))}
    return tuple(sorted(tags, key=lambda name: rank.get(name.casefold(), len(rank))))


def colors(defined) -> dict[str, str]:
    """El color de cada etiqueta definida, por su nombre sin mayúsculas."""
    return {tag["name"].casefold(): tag["color"] for tag in clean(defined)}


def color_of(name: str, palette: dict[str, str]) -> str:
    return palette.get(name.casefold(), UNKNOWN_COLOR)


def icons(defined) -> dict[str, str]:
    """El símbolo de cada etiqueta definida que lo tiene, por su nombre sin mayúsculas."""
    return {tag["name"].casefold(): tag["icon"] for tag in clean(defined) if tag["icon"]}


def icon_of(name: str, symbols: dict[str, str]) -> str:
    return symbols.get(name.casefold(), "")


def can_have_tags(path: str) -> bool:
    """Solo los archivos del equipo: ni los de un servidor ni los de dentro de un comprimido."""
    return file_attributes.can_have_attributes(path)


class TagStore(file_attributes.AttributeStore):
    """Las etiquetas de los archivos: en el atributo `user.xdg.tags` o en la lista propia."""

    def __init__(self, db_path: str | None, use_xattr: bool | None = None) -> None:
        super().__init__(db_path, XATTR, parse, encode, clean_tags, use_xattr)

    def add(self, paths, name: str) -> None:
        self.write_many({path: (*self.read(path), name) for path in paths})

    def discard(self, paths, name: str) -> None:
        wanted = name.casefold()
        self.write_many({path: tuple(tag for tag in self.read(path) if tag.casefold() != wanted) for path in paths})


def use(db_path: str | None, use_xattr: bool | None = None) -> TagStore | None:
    """La que usa el programa, con su lista propia en `db_path`. Sin lista (None), ninguna: así acaban las pruebas."""
    found = TagStore(db_path, use_xattr) if db_path is not None else None
    file_attributes.register("tags", found)
    return found


def store() -> TagStore | None:
    return file_attributes.registered("tags")
