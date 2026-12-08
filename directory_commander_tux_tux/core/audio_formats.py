"""Formatos de audio a los que se convierte, y las opciones de FFmpeg para cada uno. Sin Qt, para poder probarlo sin interfaz."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass

from .i18n import N_, tr
from .media_info import AUDIO_EXTENSIONS
from .video_clip import _unique

# Los que se ofrecen al convertir, en este orden. Los demás que se leen (WMA, AIFF, AAC suelto) se pueden cortar, no elegir.
FORMATS = {"mp3": "MP3", "m4a": N_("M4A (AAC)"), "ogg": N_("OGG (Vorbis)"), "opus": "Opus", "flac": N_("FLAC (sin pérdida)"),
           "wav": N_("WAV (sin comprimir)")}
ENCODERS = {"mp3": "libmp3lame", "m4a": "aac", "aac": "aac", "ogg": "libvorbis", "oga": "libvorbis", "opus": "libopus", "flac": "flac",
            "wma": "wmav2"}
LOSSLESS = {"flac", "wav", "aiff", "aif"}
PCM = {"wav": "le", "aiff": "be", "aif": "be"}
STREAM_TAGS = {"ogg", "oga", "opus"}  # guardan las etiquetas en la pista de audio, no en el contenedor
WITH_COVER = {"mp3", "m4a", "flac"}  # en los demás, la carátula como pista de imagen haría fallar a FFmpeg
BITRATES = (64, 96, 128, 160, 192, 256, 320)
VBR_LEVELS = ((0, N_("V0, la mejor (unos 245 kb/s)")), (2, N_("V2, muy buena (unos 190 kb/s)")), (4, N_("V4, buena (unos 165 kb/s)")),
              (6, N_("V6, para voz (unos 115 kb/s)")))
SAMPLE_RATES = (22050, 32000, 44100, 48000, 96000)
DEFAULT_KBPS = 192
MIN_KBPS, MAX_KBPS = 32, 320
OPUS_RATES = (8000, 12000, 16000, 24000, 48000)  # Opus no admite otras: se pide la más cercana por encima


@dataclass
class AudioFormat:
    """Cómo se guarda. Lo que vale 0 o está vacío es «como el original»."""
    extension: str = ""
    kbps: int = 0  # en los formatos con pérdida; 0, la tasa del original
    vbr: int | None = None  # en MP3, el nivel V de LAME en lugar de una tasa fija
    bits: int = 16  # en WAV y AIFF
    sample_rate: int = 0
    channels: int = 0  # 1 mono, 2 estéreo

    def target_extension(self, source: str) -> str:
        return self.extension or _extension(source)

    def same_as(self, source: str) -> bool:
        """Sin nada que cambiar: se puede copiar el audio tal cual."""
        return (not self.extension or self.extension == _extension(source)) and not self.kbps and self.vbr is None \
            and not self.sample_rate and not self.channels and self.bits == 16

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> "AudioFormat":
        """De la configuración: lo que no se entiende queda como el de serie."""
        if not isinstance(data, dict):
            return cls()
        result = cls()
        extension = data.get("extension")
        if extension in FORMATS or extension == "":
            result.extension = extension
        for key, allowed in (("kbps", (0,) + BITRATES), ("bits", (16, 24)), ("sample_rate", (0,) + SAMPLE_RATES), ("channels", (0, 1, 2))):
            if data.get(key) in allowed:
                setattr(result, key, data[key])
        if data.get("vbr") in dict(VBR_LEVELS):
            result.vbr = data["vbr"]
        return result


def _extension(path: str) -> str:
    return os.path.splitext(path)[1].lstrip(".").lower()


def bitrate_kbps(source_bps: int) -> int:
    """La tasa con que se recodifica cuando no se elige otra: la del original, si se sabe, dentro de lo razonable."""
    return max(MIN_KBPS, min(MAX_KBPS, round(source_bps / 1000))) if source_bps else DEFAULT_KBPS


def codec_args(extension: str, fmt: AudioFormat | None = None, source_kbps: int = DEFAULT_KBPS) -> list[str]:
    """El códec, su calidad, la frecuencia y los canales."""
    fmt = fmt or AudioFormat()
    if extension in PCM:
        args = ["-c:a", f"pcm_s{fmt.bits if fmt.bits in (16, 24) else 16}{PCM[extension]}"]
    elif extension in ENCODERS:
        args = ["-c:a", ENCODERS[extension]]
        if extension == "mp3" and fmt.vbr is not None:
            args += ["-q:a", str(fmt.vbr)]
        elif extension not in LOSSLESS:
            args += ["-b:a", f"{fmt.kbps or source_kbps}k"]
    else:
        args = ["-c:a", "copy"]
    rate = fmt.sample_rate
    if extension == "opus" and rate:
        rate = next((r for r in OPUS_RATES if r >= rate), 48000)
    if rate:
        args += ["-ar", str(rate)]
    if fmt.channels:
        args += ["-ac", str(fmt.channels)]
    return args


def tag_args(source: str, target_extension: str) -> list[str]:
    """Las etiquetas del original, estén en el contenedor o, como en OGG y Opus, en la pista de audio."""
    origin = "0:s:a:0" if _extension(source) in STREAM_TAGS else "0"
    return ["-map_metadata", origin] + (["-map_metadata:s:a:0", origin] if target_extension in STREAM_TAGS else [])


def cover_args(source: str, target_extension: str) -> list[str]:
    """La carátula del original, tal cual, si es un audio que la tiene y el formato nuevo la admite. De un vídeo, nunca: su imagen
    es el vídeo entero."""
    if _extension(source) not in AUDIO_EXTENSIONS or target_extension not in WITH_COVER:
        return []
    return ["-map", "0:v?", "-c:v", "copy", "-disposition:v", "attached_pic"]


def converted_name(source: str, extension: str, folder: str, taken: set[str] | None = None) -> str:
    """Con el mismo nombre y la extensión nueva; si es la misma, «(convertido)». Sin pisar nada que ya exista ni ninguno de `taken`,
    los ya elegidos para otros archivos de la misma tanda: «canción.mp3» y «canción.ogg» a FLAC no pueden ir los dos a «canción.flac»."""
    stem = os.path.splitext(os.path.basename(source))[0]
    if extension == _extension(source):
        stem = tr("{stem} (convertido)", stem=stem)
    candidate, number = _unique(folder, stem, extension), 2
    while taken is not None and os.path.normcase(candidate) in taken:
        candidate = _unique(folder, f"{stem} {number}", extension)
        number += 1
    if taken is not None:
        taken.add(os.path.normcase(candidate))
    return candidate


def describe(fmt: AudioFormat, source: str = "") -> str:
    """«MP3 · 192 kb/s · 44.1 kHz · mono»: para decir qué se va a guardar."""
    extension = fmt.target_extension(source)
    parts = [tr(FORMATS.get(extension, extension.upper()))]
    if extension == "mp3" and fmt.vbr is not None:
        parts.append(f"V{fmt.vbr}")
    elif fmt.kbps and extension not in LOSSLESS:
        parts.append(tr("{rate} kb/s", rate=fmt.kbps))
    elif extension in PCM:
        parts.append(tr("{bits} bits", bits=fmt.bits))
    if fmt.sample_rate:
        parts.append(tr("{rate} kHz", rate=f"{fmt.sample_rate / 1000:g}"))
    if fmt.channels:
        parts.append(tr("mono") if fmt.channels == 1 else tr("estéreo"))
    return " · ".join(parts)
