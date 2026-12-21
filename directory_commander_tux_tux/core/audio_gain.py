"""Subir el volumen por encima del 100% sin distorsionar: ganancia con un limitador por envolvente. Sin Qt.

Un limitador muestra a muestra solo evita pasar del máximo: con audio fuerte distorsiona casi como recortar. Este baja la
ganancia en la misma muestra en que la salida pasaría del techo (así nada lo pasa nunca, ni al empezar un golpe fuerte) y
la recupera despacio, en un cuarto de segundo: lo bajo sube tal cual y lo fuerte se queda debajo del techo con la forma de
onda intacta.
"""
from __future__ import annotations

import array
import math

# Cómo se guarda cada formato de muestra: código de `array`, valor máximo y desplazamiento (los de 8 bits no tienen signo).
SAMPLE_FORMATS = {
    "float": ("f", 1.0, 0.0),
    "int16": ("h", 32767.0, 0.0),
    "int32": ("i", 2147483647.0, 0.0),
    "uint8": ("B", 127.0, 128.0),
}


class EnvelopeLimiter:
    """Muestras intercaladas (L R L R…). La ganancia real nunca supera la pedida y baja lo justo para no pasar del techo."""

    def __init__(self, rate: int, channels: int, ceiling: float = 0.95, release_ms: float = 250.0) -> None:
        self.channels = max(1, channels)
        self.ceiling = ceiling
        self._release = math.exp(-1.0 / (max(1, rate) * release_ms / 1000.0))
        self._gain: float | None = None  # la que se aplica ahora; None hasta el primer búfer

    def reset(self) -> None:
        """Tras un salto: lo que viene no tiene que ver con lo anterior."""
        self._gain = None

    @property
    def current_gain(self) -> float | None:
        return self._gain

    def process(self, data: bytes, sample_format: str, gain: float) -> bytes:
        code, scale, offset = SAMPLE_FORMATS[sample_format]
        samples = array.array(code)
        samples.frombytes(data[:len(data) - len(data) % samples.itemsize])
        if gain == 1.0 and self._gain in (None, 1.0):
            return samples.tobytes()
        channels, ceiling = self.channels, self.ceiling
        release = self._release
        g = gain if self._gain is None else self._gain
        low, high = (0, 255) if code == "B" else (-scale - 1, scale)
        floating = code == "f"
        for start in range(0, len(samples) - channels + 1, channels):
            frame = [(samples[start + c] - offset) / scale for c in range(channels)]
            peak = max(abs(value) for value in frame) * gain
            target = gain if peak <= ceiling else gain * ceiling / peak
            g = target if target < g else target + (g - target) * release
            for c in range(channels):
                value = frame[c] * g
                if floating:
                    samples[start + c] = value
                else:
                    samples[start + c] = int(min(high, max(low, round(value * scale + offset))))
        self._gain = g
        return samples.tobytes()
