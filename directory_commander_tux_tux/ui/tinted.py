"""Un icono teñido de un color, conservando sus luces y sombras: el de una carpeta con color propio.

El tono medio del icono pasa a ser el color elegido; lo más claro tiende a blanco y lo más oscuro a negro en la misma medida, así
que sigue pareciéndose al del tema (los pliegues, el borde, el brillo) pero del color de la carpeta. Se tiñe al pedir cada tamaño,
y se guarda.
"""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QImage, QPainter, QPixmap

_MAX_CACHED = 400
_cache: dict[tuple, QPixmap] = {}


def _lut(color: str, mean: float) -> list[tuple[int, int, int]]:
    """El color que toca a cada gris (0-255): el medio del icono da justo el color elegido."""
    target = QColor(color)
    channels = (target.red(), target.green(), target.blue())
    mean = min(max(mean, 1.0), 254.0)
    table = []
    for gray in range(256):
        if gray >= mean:
            amount = (gray - mean) / (255 - mean)
            table.append(tuple(round(c + (255 - c) * amount) for c in channels))
        else:
            amount = gray / mean
            table.append(tuple(round(c * amount) for c in channels))
    return table


def tint_image(image: QImage, color: str) -> QImage:
    """Una copia teñida. La transparencia no cambia."""
    found = image.convertToFormat(QImage.Format.Format_ARGB32)
    width, height = found.width(), found.height()
    if not width or not height:
        return found
    data = bytearray(found.constBits().tobytes())
    grays = []
    total = weight = 0.0
    for offset in range(0, len(data), 4):  # en memoria: azul, verde, rojo, alfa
        blue, green, red, alpha = data[offset], data[offset + 1], data[offset + 2], data[offset + 3]
        gray = (299 * red + 587 * green + 114 * blue) // 1000
        grays.append(gray)
        total += gray * alpha
        weight += alpha
    table = _lut(color, total / weight if weight else 128.0)
    for position, gray in enumerate(grays):
        offset = 4 * position
        if data[offset + 3]:
            red, green, blue = table[gray]
            data[offset], data[offset + 1], data[offset + 2] = blue, green, red
    result = QImage(bytes(data), width, height, found.bytesPerLine(), QImage.Format.Format_ARGB32).copy()
    result.setDevicePixelRatio(image.devicePixelRatio())
    return result


class _TintEngine(QIconEngine):
    def __init__(self, base: QIcon, color: str) -> None:
        super().__init__()
        self._base, self._color = base, color

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        key = (self._base.cacheKey(), self._color, size.width(), size.height(), int(mode.value), int(state.value))
        found = _cache.get(key)
        if found is None:
            plain = self._base.pixmap(size, mode, state)
            found = QPixmap.fromImage(tint_image(plain.toImage(), self._color)) if not plain.isNull() else plain
            if len(_cache) >= _MAX_CACHED:
                _cache.clear()
            _cache[key] = found
        return found

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:
        scale = painter.device().devicePixelRatioF() if painter.device() is not None else 1.0
        image = self.pixmap(QSize(round(rect.width() * scale), round(rect.height() * scale)), mode, state)
        painter.drawPixmap(rect, image)

    def actualSize(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QSize:
        return self._base.actualSize(size, mode, state)

    def availableSizes(self, mode: QIcon.Mode = QIcon.Mode.Normal, state: QIcon.State = QIcon.State.Off):
        return self._base.availableSizes(mode, state)

    def clone(self) -> QIconEngine:
        return _TintEngine(self._base, self._color)


_icons: dict[tuple, QIcon] = {}


def tinted(icon: QIcon, color: str) -> QIcon:
    """El mismo icono, de ese color. El mismo icono y color dan el mismo objeto: así no se tiñe dos veces."""
    if icon is None or icon.isNull() or not color:
        return icon
    key = (icon.cacheKey(), color)
    found = _icons.get(key)
    if found is None:
        if len(_icons) >= _MAX_CACHED:
            _icons.clear()
        found = _icons[key] = QIcon(_TintEngine(QIcon(icon), color))
    return found
