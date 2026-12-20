"""El color de una carpeta: una raya en su pestaña, una franja en su panel y, si se quiere, su icono teñido, para reconocerla de un
vistazo. Sin Qt.

El icono se tiñe solo en la carpeta que tiene la regla, no en sus subcarpetas: si todas salieran del mismo color, dejaría de destacar.

Cada regla es una carpeta, un color y si vale también para sus subcarpetas. Si varias valen, manda la más concreta (la más larga).
El marco del panel no cambia: sigue diciendo cuál es el origen y cuál el destino.
"""
from __future__ import annotations

import os
import re

from .i18n import N_

KEY = "folder_colors"
ICONS_KEY = "folder_colors_icons"  # teñir también el icono de la carpeta (solo el de la que tiene la regla)
# Los que ofrece el menú. Se distinguen entre sí en los temas claro y oscuro, y ninguno es el azul de la pestaña activa.
PALETTE = ("#e5484d", "#f76b15", "#ffc53d", "#46a758", "#12a594", "#8e4ec6", "#d6409f", "#8d8d8d")
PALETTE_NAMES = {"#e5484d": N_("Rojo"), "#f76b15": N_("Naranja"), "#ffc53d": N_("Amarillo"), "#46a758": N_("Verde"), "#12a594": N_("Turquesa"),
                 "#8e4ec6": N_("Morado"), "#d6409f": N_("Rosa"), "#8d8d8d": N_("Gris")}
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def _key(path: str) -> str:
    """Cómo se comparan las rutas: las del equipo, normalizadas (y sin mayúsculas en Windows); las de un servidor, tal cual."""
    if "://" in path:
        return path.rstrip("/") or path
    return os.path.normcase(os.path.normpath(path))


def clean(raw) -> list[dict]:
    """Las reglas guardadas. Lo que no es válido se descarta; una carpeta repetida solo cuenta la última vez."""
    rules: dict[str, dict] = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        path, color = item.get("path"), item.get("color")
        if not isinstance(path, str) or not path.strip() or not isinstance(color, str) or not _HEX.fullmatch(color):
            continue
        path = path if "://" in path else os.path.normpath(path)
        rules[_key(path)] = {"path": path, "color": color.lower(), "subfolders": item.get("subfolders") is not False}
    return list(rules.values())


def rule_for(rules, path: str) -> dict | None:
    """La regla que se aplica a `path`: la suya, o la de la carpeta más cercana que la incluye con sus subcarpetas."""
    if not path:
        return None
    target = _key(path)
    best, best_length = None, -1
    for rule in clean(rules):
        folder = _key(rule["path"])
        if target == folder:
            return rule
        separator = "/" if "://" in folder else os.sep
        if rule["subfolders"] and target.startswith(folder.rstrip(separator) + separator) and len(folder) > best_length:
            best, best_length = rule, len(folder)
    return best


def color_for(rules, path: str) -> str | None:
    rule = rule_for(rules, path)
    return rule["color"] if rule else None


def own_colors(rules) -> dict[str, str]:
    """El color propio de cada carpeta con regla, por su ruta comparable (ver `key_of`). Para teñir su icono."""
    return {_key(rule["path"]): rule["color"] for rule in clean(rules)}


def key_of(path: str) -> str:
    return _key(path)


def own_rule(rules, path: str) -> dict | None:
    """La regla de esa misma carpeta, no la heredada de otra."""
    target = _key(path)
    return next((rule for rule in clean(rules) if _key(rule["path"]) == target), None)


def with_color(rules, path: str, color: str, subfolders: bool = False) -> list[dict]:
    if not _HEX.fullmatch(color):
        raise ValueError(color)
    return clean([*clean(rules), {"path": path, "color": color, "subfolders": subfolders}])


def without(rules, path: str) -> list[dict]:
    target = _key(path)
    return [rule for rule in clean(rules) if _key(rule["path"]) != target]
