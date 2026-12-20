"""El color del nombre de un archivo según su tipo: imágenes de un color, código de otro, `*.bak` de otro. Sin Qt.

Cada regla es un patrón y un color, con otro color opcional para el tema oscuro. El patrón es un grupo del filtro de contenido
(«@images», «@code»…) o uno o varios patrones de nombre separados por «;» («*.pdf», «*.py;*.js», «README*»). Si un archivo encaja
en varias, manda la primera de la lista. Solo se colorean archivos: las carpetas conservan su color.

Lo oculto y lo que git ignora siguen atenuados, salvo en las reglas marcadas con «también si está oculto o ignorado».
"""
from __future__ import annotations

import fnmatch
import re

KEY = "file_type_colors"
ON_KEY = "file_type_colors_on"
GROUP_PREFIX = "@"
# Grupos con los que se puede escribir una regla: los del filtro de contenido (`listing.CONTENT_TYPES`) que dependen solo de la
# extensión. Escritos aquí: la configuración carga este módulo antes de fijar el idioma, y los nombres de esos grupos se traducen al cargarlos.
GROUPS = ("images", "audio", "video", "documents", "archives", "code")


def _content_types() -> dict:
    from .listing import CONTENT_TYPES

    return CONTENT_TYPES
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
MIN_CONTRAST = 3.0  # el que se pide a un texto grande o en negrita; para un nombre de color basta para leerlo sin esfuerzo
CACHE_LIMIT = 20_000

# El juego de serie: desactivado hasta que se active en Preferencias. Ninguno es el azul de las carpetas.
DEFAULT_RULES = [
    {"pattern": "@images", "light": "#8e4ec6", "dark": "#b58be0", "over_dim": False},
    {"pattern": "@video", "light": "#c2298a", "dark": "#e57abf", "over_dim": False},
    {"pattern": "@audio", "light": "#0f8a7c", "dark": "#4cc9b8", "over_dim": False},
    {"pattern": "@archives", "light": "#c4372f", "dark": "#f0817a", "over_dim": False},
    {"pattern": "@documents", "light": "#b85a12", "dark": "#f5a35c", "over_dim": False},
    {"pattern": "@code", "light": "#2f7d3c", "dark": "#7fcf8a", "over_dim": False},
]


def _color(value) -> str:
    return value.lower() if isinstance(value, str) and _HEX.fullmatch(value) else ""


def _patterns(pattern: str) -> list[str]:
    return [part.strip() for part in re.split(r"[;,]", pattern) if part.strip()]


def clean_pattern(raw) -> str:
    """El patrón tal como se guarda, o "" si no vale: un grupo que existe, o patrones de nombre."""
    if not isinstance(raw, str):
        return ""
    pattern = raw.strip()
    if pattern.startswith(GROUP_PREFIX):
        return pattern.lower() if pattern[1:].lower() in GROUPS else ""
    return ";".join(_patterns(pattern))


def clean(raw) -> list[dict]:
    """Las reglas guardadas, en su orden. Lo que no es válido se descarta."""
    rules = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        pattern, light = clean_pattern(item.get("pattern")), _color(item.get("light"))
        if not pattern or not light:
            continue
        rules.append({"pattern": pattern, "light": light, "dark": _color(item.get("dark")), "over_dim": item.get("over_dim") is True})
    return rules


def group_of(pattern: str) -> str | None:
    """El grupo de una regla como «@images», o None si es de patrones de nombre."""
    return pattern[1:] if pattern.startswith(GROUP_PREFIX) else None


def describe(pattern: str) -> str:
    """Cómo se lee una regla en la lista de Preferencias: el nombre del grupo, o sus patrones."""
    group = group_of(pattern)
    types = _content_types()
    return types[group][0] if group in types else pattern.replace(";", "; ")


# --- contraste ---

def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _luminance(color: str) -> float:
    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(value) for value in _rgb(color))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def mix(color: str, other: str, amount: float) -> str:
    """`amount` = 0 deja el color; 1 lo convierte en `other`."""
    return "#" + "".join(f"{round(a + (b - a) * amount):02x}" for a, b in zip(_rgb(color), _rgb(other)))


def readable(color: str, background: str, text: str) -> str:
    """El color, acercado al del texto del tema lo justo para que se lea sobre el fondo: aclarado en el oscuro, oscurecido en el claro."""
    if contrast(color, background) >= MIN_CONTRAST:
        return color
    for step in range(1, 11):
        candidate = mix(color, text, step / 10)
        if contrast(candidate, background) >= MIN_CONTRAST:
            return candidate
    return text


def color_for_theme(rule: dict, dark: bool, background: str, text: str) -> str:
    """El color de la regla en ese tema: el suyo si lo tiene; si no, el del otro tema ajustado al fondo."""
    if not dark:
        return rule["light"]
    return rule["dark"] or readable(rule["light"], background, text)


# --- comprobar un nombre ---

class TypeColors:
    """Las reglas preparadas para un tema. Lo que se decide de cada nombre se recuerda: una carpeta con miles de archivos
    no comprueba los patrones en cada repintado."""

    def __init__(self, rules, dark: bool = False, background: str = "#ffffff", text: str = "#000000") -> None:
        self._rules = []
        types = _content_types()
        for rule in clean(rules):
            group = group_of(rule["pattern"])
            extensions = types[group][1] if group else None
            patterns = [] if group else [pattern.lower() for pattern in _patterns(rule["pattern"])]
            self._rules.append((extensions, patterns, color_for_theme(rule, dark, background, text), rule["over_dim"]))
        self._cache: dict[str, tuple[str, bool] | None] = {}

    def __bool__(self) -> bool:
        return bool(self._rules)

    def match(self, name: str) -> tuple[str, bool] | None:
        """(color, también si está atenuado) de la primera regla en que encaja el nombre de un archivo, o None."""
        key = name.lower()
        if key in self._cache:
            return self._cache[key]
        extension = key.rsplit(".", 1)[1] if "." in key.lstrip(".") else ""
        found = None
        for extensions, patterns, color, over_dim in self._rules:
            if (extensions is not None and extension in extensions) or any(fnmatch.fnmatchcase(key, pattern) for pattern in patterns):
                found = (color, over_dim)
                break
        if len(self._cache) >= CACHE_LIMIT:
            self._cache.clear()
        self._cache[key] = found
        return found


def for_config(config, dark: bool, background: str, text: str) -> TypeColors | None:
    """Las reglas que se aplican con esa configuración, o None si los colores por tipo están desactivados."""
    if config.get(ON_KEY) is not True:
        return None
    colors = TypeColors(config.get(KEY), dark, background, text)
    return colors or None
