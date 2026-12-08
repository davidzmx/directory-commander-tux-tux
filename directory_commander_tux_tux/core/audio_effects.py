"""Los efectos del editor de audio y los filtros de FFmpeg que los aplican. Sin Qt, para poder probarlo sin interfaz.

No se aplican uno tras otro en el orden en que se eligen, sino siempre en el mismo: velocidad, invertir, volumen, fundidos, silencios
añadidos y, al final, normalizar, que mide lo que sale de todo lo anterior. Así un fundido siempre acaba en el silencio y la
normalización tiene en cuenta el volumen."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from .i18n import N_, tr

MIN_TEMPO, MAX_TEMPO = 0.5, 2.0  # lo que `atempo` hace en un solo paso
MAX_GAIN_DB = 30.0
LOUDNESS_TARGETS = ((-14.0, N_("−14 LUFS: música en plataformas de streaming")), (-16.0, N_("−16 LUFS: pódcast y voz")),
                    (-23.0, N_("−23 LUFS: radio y televisión (EBU R128)")))
TRUE_PEAK = -1.5  # dB: lo más alto que puede llegar un pico, con margen para que al comprimirlo en MP3 no sature
LOUDNESS_RANGE = 11.0
CHANNEL_LAYOUTS = "mono|stereo|2.1|quad|5.0|5.1|7.1"


@dataclass
class Effects:
    gain_db: float = 0.0
    normalize: float | None = None  # LUFS objetivo; None, sin normalizar
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    trim_silence: bool = False  # quitar el silencio del principio y del final
    tempo: float = 1.0  # velocidad sin cambiar el tono
    reverse: bool = False
    pad_start_ms: int = 0  # silencio que se añade
    pad_end_ms: int = 0

    @property
    def active(self) -> bool:
        return self != Effects()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> "Effects":
        """De la configuración o del historial de deshacer: lo que no se entiende queda como el de serie, y lo que se sale, en su límite."""
        result = cls()
        if not isinstance(data, dict):
            return result
        try:
            result.gain_db = max(-MAX_GAIN_DB, min(MAX_GAIN_DB, float(data.get("gain_db", 0.0))))
            normalize = data.get("normalize")
            result.normalize = float(normalize) if normalize is not None else None
            result.fade_in_ms, result.fade_out_ms = max(0, int(data.get("fade_in_ms", 0))), max(0, int(data.get("fade_out_ms", 0)))
            result.trim_silence, result.reverse = bool(data.get("trim_silence")), bool(data.get("reverse"))
            result.tempo = max(MIN_TEMPO, min(MAX_TEMPO, float(data.get("tempo", 1.0))))
            result.pad_start_ms, result.pad_end_ms = max(0, int(data.get("pad_start_ms", 0))), max(0, int(data.get("pad_end_ms", 0)))
        except (TypeError, ValueError):
            return cls()
        return result

    def summary(self) -> str:
        """«+3 dB · normalizar a −14 LUFS · fundido de 2 s…»: lo que se va a aplicar."""
        parts = []
        if self.gain_db:
            parts.append(tr("{gain} dB", gain=f"{self.gain_db:+g}"))
        if self.normalize is not None:
            parts.append(tr("normalizar a {target} LUFS", target=f"{self.normalize:g}"))
        if self.fade_in_ms:
            parts.append(tr("entrada en fundido de {seconds} s", seconds=f"{self.fade_in_ms / 1000:g}"))
        if self.fade_out_ms:
            parts.append(tr("salida en fundido de {seconds} s", seconds=f"{self.fade_out_ms / 1000:g}"))
        if self.trim_silence:
            parts.append(tr("sin silencios al principio ni al final"))
        if self.tempo != 1.0:
            parts.append(tr("velocidad {tempo}x", tempo=f"{self.tempo:g}"))
        if self.reverse:
            parts.append(tr("al revés"))
        if self.pad_start_ms or self.pad_end_ms:
            parts.append(tr("{start} s de silencio antes y {end} s después", start=f"{self.pad_start_ms / 1000:g}",
                            end=f"{self.pad_end_ms / 1000:g}"))
        return " · ".join(parts)


def output_length(effects: Effects, length_ms: int) -> int:
    """Lo que dura el resultado de un trozo de `length_ms`: la velocidad lo acorta o alarga, y los silencios añadidos lo alargan."""
    return round(length_ms / effects.tempo) + effects.pad_start_ms + effects.pad_end_ms


def _before_normalizing(effects: Effects, length_ms: int) -> list[str]:
    filters = []
    if effects.tempo != 1.0:
        filters.append(f"atempo={effects.tempo:g}")
    if effects.reverse:
        filters.append("areverse")  # guarda todo el audio en la memoria: en uno muy largo, mucha
    if effects.gain_db:
        filters.append(f"volume={effects.gain_db:g}dB")
    played = round(length_ms / effects.tempo)
    fade_in, fade_out = min(effects.fade_in_ms, played), min(effects.fade_out_ms, played)
    if fade_in:
        filters.append(f"afade=t=in:st=0:d={fade_in / 1000:.3f}")
    if fade_out:
        filters.append(f"afade=t=out:st={max(0, played - fade_out) / 1000:.3f}:d={fade_out / 1000:.3f}")
    if effects.pad_start_ms:
        filters.append(f"adelay={effects.pad_start_ms}:all=1")
    if effects.pad_end_ms:
        filters.append(f"apad=pad_dur={effects.pad_end_ms / 1000:.3f}")
    return filters


def measure_filters(effects: Effects, length_ms: int) -> list[str]:
    """La primera pasada de normalizar: todo lo demás, y `loudnorm` midiendo cuánto suena."""
    return _before_normalizing(effects, length_ms) + [
        f"loudnorm=I={effects.normalize:g}:TP={TRUE_PEAK:g}:LRA={LOUDNESS_RANGE:g}:print_format=json"]


def filters(effects: Effects, length_ms: int, sample_rate: int = 0, measured: dict | None = None) -> list[str]:
    """Los filtros, en su orden. Normalizar necesita lo medido en la primera pasada; `loudnorm` trabaja a 192 kHz, así que después se
    vuelve a la frecuencia del original (`sample_rate`) o, sin saberla, a 44,1 kHz."""
    result = _before_normalizing(effects, length_ms)
    if effects.normalize is not None:
        loudnorm = f"loudnorm=I={effects.normalize:g}:TP={TRUE_PEAK:g}:LRA={LOUDNESS_RANGE:g}"
        if measured:
            loudnorm += (f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:measured_LRA={measured['input_lra']}"
                         f":measured_thresh={measured['input_thresh']}:offset={measured['target_offset']}:linear=true")
        # Tras `loudnorm` la distribución de los canales queda sin decir, y codificadores como Vorbis no saben elegirla: se fija,
        # sin cambiar cuántos son.
        result += [loudnorm, f"aresample={sample_rate or 44100}", f"aformat=channel_layouts={CHANNEL_LAYOUTS}"]
    return result


_MEASURED_KEYS = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")


def parse_loudness(text: str) -> dict | None:
    """Lo que escribe `loudnorm` al medir: un bloque JSON al final. None si no está o le falta algo, o si el audio es silencio
    (entonces mide «-inf» y normalizar no tiene sentido)."""
    blocks = re.findall(r"\{[^{}]*\}", text)
    for block in reversed(blocks):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if all(key in data for key in _MEASURED_KEYS):
            try:
                if any(abs(float(data[key])) == float("inf") for key in _MEASURED_KEYS):
                    return None
            except (TypeError, ValueError):
                return None
            return {key: data[key] for key in _MEASURED_KEYS}
    return None


def trimmed(ranges: list[tuple[int, int]], silences: list[tuple[int, int]], minimum: int = 40) -> list[tuple[int, int]]:
    """Los trozos sin el silencio con que empieza el primero ni el que acaba el último. Uno que es todo silencio se queda como está:
    quitarlo dejaría el archivo vacío."""
    if not ranges:
        return []
    result = list(ranges)
    start, end = result[0]
    for silence_start, silence_end in silences:
        if silence_start <= start < silence_end:
            start = silence_end
    last_start, last_end = result[-1]
    if len(result) == 1:
        last_start = start
    for silence_start, silence_end in silences:
        if silence_start < last_end <= silence_end:
            last_end = silence_start
    if len(result) == 1:
        return [(start, last_end)] if last_end - start >= minimum else list(ranges)
    first = (start, end) if end - start >= minimum else ranges[0]
    last = (last_start, last_end) if last_end - last_start >= minimum else ranges[-1]
    return [first] + result[1:-1] + [last]
