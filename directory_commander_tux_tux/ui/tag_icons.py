"""Los símbolos de las etiquetas (estrella, bandera, reloj…), que se pintan en lugar del punto, del color de la etiqueta.

Son siluetas rellenas, sin trazos finos, para que se reconozcan a 9 o 10 píxeles, con un borde oscuro tenue para que se vean
sobre cualquier fondo, igual que el punto.
"""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from ..core.file_tags import ICONS
from ..core.i18n import N_, tr

_CIRCLE = "M{x} {top}a{r} {r} 0 1 1 0 {d}a{r} {r} 0 1 1 0-{d}z"


def _circle(x: float, y: float, r: float) -> str:
    return _CIRCLE.format(x=x, top=y - r, r=r, d=2 * r)


# Lienzo de 24×24. Los huecos (las agujas del reloj, la puerta de la casa…) salen con la regla par-impar.
SHAPES = {
    "star": "M12 1.5l3.2 6.5 7.1 1-5.2 5 1.3 7.1L12 17.7l-6.4 3.4 1.3-7.1-5.2-5 7.1-1z",
    "flag": "M3.5 1.5h2.6v21H3.5z M6.1 2.5h14.4l-3.8 5.5 3.8 5.5H6.1z",
    "clock": _circle(12, 12, 10.5) + " M10.7 5h2.6v5.7h4.7v2.6h-7.3z",
    "check": "M1.8 12.6l3.4-3.4 4.6 4.6 8.9-9.3 3.5 3.3L9.9 20.3z",
    "exclamation": "M9.3 1.5h5.4l-.9 14.2h-3.6z " + _circle(12, 19.6, 2.8),
    "heart": "M12 22C4.8 16.6 1 12.8 1 8.2 1 4.9 3.6 2.4 6.8 2.4c2.1 0 4 1.1 5.2 2.9 1.2-1.8 3.1-2.9 5.2-2.9 3.2 0 5.8 2.5 5.8 5.8 0 4.6-3.8 8.4-11 13.8z",
    "lock": "M3.5 10h17v12.5h-17z M10.6 13.5h2.8v5.5h-2.8z M6 10V7.5a6 6 0 0 1 12 0V10h-2.8V7.5a3.2 3.2 0 0 0-6.4 0V10z",
    "eye": "M.8 12C3.9 6.3 7.7 4.2 12 4.2s8.1 2.1 11.2 7.8c-3.1 5.7-6.9 7.8-11.2 7.8S3.9 17.7.8 12z " + _circle(12, 12, 4.6) + " " + _circle(12, 12, 2.3),
    "fire": "M12.5 1c1.2 4.3 6.5 6.4 6.5 12.4 0 5-3.4 8.8-7 9.6-3.9-.5-7.5-4-7.5-9 0-3.2 1.6-5.4 3.3-7 0 2.2.8 3.8 2.2 4.7C9.6 7.8 10.6 4 12.5 1z",
    "bookmark": "M4.5 1.5h15v21l-7.5-6-7.5 6z",
    "person": _circle(12, 6.5, 5) + " M2.5 22.5c0-5.6 4.2-9.2 9.5-9.2s9.5 3.6 9.5 9.2z",
    "home": "M12 1.5l11 10h-3.2v11H4.2v-11H1z M9.8 15.5h4.4v7H9.8z",
}

LABELS = {"star": N_("Estrella"), "flag": N_("Bandera"), "clock": N_("Reloj"), "check": N_("Visto bueno"), "exclamation": N_("Exclamación"),
          "heart": N_("Corazón"), "lock": N_("Candado"), "eye": N_("Ojo"), "fire": N_("Fuego"), "bookmark": N_("Marcador"),
          "person": N_("Persona"), "home": N_("Casa")}
assert set(SHAPES) == set(ICONS) == set(LABELS)

_cache: dict[tuple, QPixmap] = {}


def label(icon: str) -> str:
    return tr(LABELS[icon]) if icon in LABELS else tr("Sin icono (punto)")


def _svg(icon: str, color: str) -> bytes:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{SHAPES[icon]}" fill="{color}" fill-rule="evenodd" '
            f'stroke="#000000" stroke-opacity="0.35" stroke-width="1.3" stroke-linejoin="round"/></svg>').encode()


def tag_pixmap(icon: str, color: str, size: int) -> QPixmap:
    """El símbolo de ese color, de `size` píxeles reales (ya multiplicados por la escala de la pantalla)."""
    key = (icon, color, size)
    found = _cache.get(key)
    if found is None:
        found = QPixmap(size, size)
        found.fill(Qt.GlobalColor.transparent)
        painter = QPainter(found)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        QSvgRenderer(QByteArray(_svg(icon, QColor(color).name()))).render(painter, QRectF(0, 0, size, size))
        painter.end()
        if len(_cache) > 2000:
            _cache.clear()
        _cache[key] = found
    return found


def paint(painter: QPainter, rect: QRectF, icon: str, color: str) -> None:
    """Lo pinta en ese cuadro, nítido también en pantallas con escala."""
    scale = painter.device().devicePixelRatioF() if painter.device() is not None else 1.0
    image = tag_pixmap(icon, color, max(1, round(rect.width() * scale)))
    painter.drawPixmap(rect, image, QRectF(image.rect()))


def tag_icon(icon: str, color: str) -> QIcon:
    """Para menús y listas: el símbolo, o el punto de color si la etiqueta no tiene."""
    result = QIcon()
    for size in (16, 20, 24, 32):
        if icon in SHAPES:
            result.addPixmap(tag_pixmap(icon, color, size))
            continue
        image = QPixmap(size, size)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(0, 0, 0, 70))
        painter.setBrush(QColor(color))
        margin = size * 0.2
        painter.drawEllipse(QRectF(margin, margin, size - 2 * margin, size - 2 * margin))
        painter.end()
        result.addPixmap(image)
    return result
