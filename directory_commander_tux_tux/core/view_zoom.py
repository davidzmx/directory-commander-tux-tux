"""El zoom de cada vista: el tamaño de los iconos en detalles, lista, iconos y mosaicos. Sin Qt.

Se cambia con Ctrl + rueda del ratón sobre el panel, o con Ctrl++, Ctrl+- y Ctrl+0, y solo en ese panel: cada pestaña tiene el suyo
para cada vista, empieza con el de serie y se guarda con ella en una sesión con nombre. Crecen los iconos, y las filas con ellos; la letra, solo con la opción `view_zoom_font`. Las miniaturas tienen su propio tamaño
(`thumbnail_size`), y la tira de fotogramas no se amplía.
"""
from __future__ import annotations

TREE_KEY = "tree_zoom"  # el de cada árbol de carpetas: «tree», el general; «pane1», «pane2»…, el propio de cada panel. Se guarda
TREE_LEVELS = (16, 22, 32, 48)
FONT_KEY = "view_zoom_font"  # agrandar también la letra con los iconos: un punto por paso (de serie, no)
LEVELS = {
    "details": (16, 22, 32, 48, 64),
    "list": (16, 22, 32, 48),
    "smallicons": (16, 22, 32, 48),
    "largeicons": (32, 48, 64, 80, 96, 128),
    "tiles": (32, 48, 64, 80, 96),
}
DEFAULTS = {"details": 16, "list": 16, "smallicons": 16, "largeicons": 48, "tiles": 48}


def clean(raw) -> dict[str, int]:
    """Solo las vistas que se amplían, con un tamaño de los suyos; lo demás se descarta (vale el de serie)."""
    if not isinstance(raw, dict):
        return {}
    return {mode: size for mode, size in raw.items() if mode in LEVELS and isinstance(size, int) and size in LEVELS[mode]}


def size_for(raw, mode: str) -> int | None:
    """El tamaño de los iconos de esa vista; None si la vista no se amplía."""
    if mode not in LEVELS:
        return None
    return clean(raw).get(mode, DEFAULTS[mode])


def font_steps(raw, mode: str) -> int:
    """Cuántos pasos está esa vista por encima (o por debajo, en negativo) de su tamaño de serie: lo que crece la letra, en puntos."""
    size = size_for(raw, mode)
    if size is None:
        return 0
    levels = LEVELS[mode]
    return levels.index(size) - levels.index(DEFAULTS[mode])


def stepped(raw, mode: str, step: int) -> dict[str, int]:
    """Los tamaños con esa vista un paso más grande (1), más pequeña (-1) o como de serie (0). Sin pasar de los extremos."""
    found = clean(raw)
    if mode not in LEVELS:
        return found
    levels = LEVELS[mode]
    if step == 0:
        found.pop(mode, None)
        return found
    position = levels.index(found.get(mode, DEFAULTS[mode]))
    found[mode] = levels[max(0, min(len(levels) - 1, position + (1 if step > 0 else -1)))]
    if found[mode] == DEFAULTS[mode]:
        del found[mode]  # como de serie: no se guarda
    return found


def clean_tree(raw) -> dict[str, int]:
    """Los tamaños de los árboles que no son el de serie (16)."""
    if not isinstance(raw, dict):
        return {}
    return {key: size for key, size in raw.items()
            if isinstance(key, str) and (key == "tree" or (key.startswith("pane") and key[4:].isdigit()))
            and isinstance(size, int) and size in TREE_LEVELS and size != TREE_LEVELS[0]}


def tree_size(raw, key: str) -> int:
    return clean_tree(raw).get(key, TREE_LEVELS[0])


def tree_stepped(raw, key: str, step: int) -> dict[str, int]:
    """Los tamaños con ese árbol un paso más grande (1), más pequeño (-1) o como de serie (0)."""
    found = clean_tree(raw)
    position = 0 if step == 0 else max(0, min(len(TREE_LEVELS) - 1, TREE_LEVELS.index(tree_size(found, key)) + (1 if step > 0 else -1)))
    found[key] = TREE_LEVELS[position]
    return clean_tree(found)
