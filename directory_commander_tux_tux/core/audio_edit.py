"""Cortar y convertir audio con FFmpeg: guardar trozos, unirlos, quitarlos, buscar los silencios que separan las pistas y pasar a
otro formato, con los efectos del editor si los hay. Sin Qt, para poder probarlo sin interfaz.

Lo que se guarda siempre es un archivo nuevo, con las etiquetas y, donde el formato la admite, la carátula del original."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

from . import audio_effects
from .audio_effects import Effects
from .audio_formats import AudioFormat, bitrate_kbps, codec_args, converted_name, cover_args, tag_args
from .fsops import Cancelled
from .i18n import tr
from .media_info import read_media_info
from .segments import MIN_SEGMENT_MS
from .video_clip import ERROR_LINES, _unique, export_clip

DEFAULT_KBPS = 192
SILENCE_DB = -40  # más bajo que esto es silencio
SILENCE_MIN_MS = 800  # un silencio más corto es una pausa dentro de la pista
TRACK_MIN_MS = 2000  # un trozo con sonido más corto no es una pista: un golpe o un ruido entre dos silencios
TRIM_SILENCE_DB = -50  # al quitar el silencio del principio y del final, lo que cuenta como silencio
TRIM_SILENCE_MS = 200


def _extension(path: str) -> str:
    return os.path.splitext(path)[1].lstrip(".").lower()


def _start(ffmpeg: str) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-y"]


def _progress() -> list[str]:
    return ["-progress", "pipe:1", "-nostats"]


def _ending(source: str, target: str, fmt: AudioFormat | None, kbps: int, fast: bool, measuring: bool) -> list[str]:
    """Las etiquetas, el códec y el destino. Al medir no se escribe nada: la salida es nula."""
    if measuring:
        return _progress() + ["-f", "null", "-"]
    extension = _extension(target)
    return tag_args(source, extension) + (["-c:a", "copy"] if fast else codec_args(extension, fmt, kbps)) + _progress() + [target]


def cut_args(ffmpeg: str, source: str, target: str, start_ms: int | None, end_ms: int | None, fast: bool = False,
             kbps: int = DEFAULT_KBPS, track: str = "", fmt: AudioFormat | None = None, chain: list[str] | None = None,
             measuring: bool = False) -> list[str]:
    """Un trozo, o el archivo entero si `start_ms` es None. Recodificado, el corte cae donde se pide; con `fast` se copia tal cual, y en
    MP3 o AAC cae en la trama más cercana, a unas centésimas. `track` es el número de pista, como «3/12»; `chain`, los filtros."""
    args = _start(ffmpeg)
    if start_ms is not None:
        args += ["-ss", f"{start_ms / 1000:.3f}", "-i", source, "-t", f"{max(1, end_ms - start_ms) / 1000:.3f}"]
    else:
        args += ["-i", source]
    args += ["-map", "0:a:0"]
    if not measuring:
        args += cover_args(source, _extension(target))
    if chain:
        args += ["-af", ",".join(chain)]
    if track and not measuring:
        args += ["-metadata", f"track={track}"]
    return args + _ending(source, target, fmt, kbps, fast and not chain, measuring)


def joined_args(ffmpeg: str, source: str, target: str, ranges: list[tuple[int, int]], kbps: int = DEFAULT_KBPS,
                fmt: AudioFormat | None = None, chain: list[str] | None = None, measuring: bool = False) -> list[str]:
    """Varios trozos, uno tras otro, en un archivo. Cada uno es una entrada que empieza en su sitio: FFmpeg salta directamente a cada
    uno. Unir obliga a recodificar; en WAV o FLAC no se pierde nada."""
    if len(ranges) == 1:
        return cut_args(ffmpeg, source, target, *ranges[0], kbps=kbps, fmt=fmt, chain=chain, measuring=measuring)
    args = _start(ffmpeg)
    for start, end in ranges:
        args += ["-ss", f"{start / 1000:.3f}", "-t", f"{max(1, end - start) / 1000:.3f}", "-i", source]
    inputs = "".join(f"[{index}:a:0]" for index in range(len(ranges)))
    graph = f"{inputs}concat=n={len(ranges)}:v=0:a=1" + (f",{','.join(chain)}" if chain else "") + "[a]"
    args += ["-filter_complex", graph, "-map", "[a]"]
    if not measuring:
        args += cover_args(source, _extension(target))
    return args + _ending(source, target, fmt, kbps, False, measuring)


def complement(ranges: list[tuple[int, int]], duration: int) -> list[tuple[int, int]]:
    """Lo que queda al quitar esos trozos: los huecos entre ellos, sin los que no llegan a lo mínimo."""
    result, position = [], 0
    for start, end in sorted(ranges):
        if start - position >= MIN_SEGMENT_MS:
            result.append((position, start))
        position = max(position, end)
    if duration - position >= MIN_SEGMENT_MS:
        result.append((position, duration))
    return result


def track_name(source: str, number: int, count: int, extension: str, folder: str) -> str:
    """«Concierto 03.mp3»: con ceros delante para que se ordenen bien, sin pisar nada que ya exista."""
    stem = os.path.splitext(os.path.basename(source))[0]
    return _unique(folder, f"{stem} {number:0{max(2, len(str(count)))}d}", extension)


def without_name(source: str, extension: str, folder: str) -> str:
    """El original sin los trozos quitados, junto a él."""
    stem = os.path.splitext(os.path.basename(source))[0]
    return _unique(folder, tr("{stem} (recortado)", stem=stem), extension)


class _Offset:
    """El progreso de una parte del trabajo, contado sobre el total: la segunda empieza donde acabó la primera."""

    def __init__(self, sink, offset: int, total: int) -> None:
        self._sink, self._offset, self._total = sink, offset, total

    def check(self) -> None:
        self._sink.check()

    @property
    def is_cancelled(self) -> bool:
        return self._sink.is_cancelled

    def report(self, done: int, _total: int, name: str) -> None:
        self._sink.report(self._offset + done, self._total, name)


def _step(sink, offset: int, total: int):
    return _Offset(sink, offset, total) if sink is not None else None


class _Job:
    """Un archivo que se crea: de qué trozos del original y adónde. `whole` es el archivo entero, sin cortar."""

    def __init__(self, source: str, target: str, ranges: list[tuple[int, int]], whole: bool = False, track: str = "") -> None:
        self.source, self.target, self.ranges, self.whole, self.track = source, target, ranges, whole, track

    @property
    def length(self) -> int:
        return sum(end - start for start, end in self.ranges)

    def args(self, ffmpeg: str, fast: bool, kbps: int, fmt, chain, measuring: bool = False) -> list[str]:
        if self.whole:
            return cut_args(ffmpeg, self.source, self.target, None, None, fast, kbps, self.track, fmt, chain, measuring)
        if len(self.ranges) == 1:
            return cut_args(ffmpeg, self.source, self.target, *self.ranges[0], fast, kbps, self.track, fmt, chain, measuring)
        return joined_args(ffmpeg, self.source, self.target, self.ranges, kbps, fmt, chain, measuring)


def _weight(job: _Job, effects: Effects | None) -> int:
    """Cuánto cuenta en el progreso: lo que dura el resultado, y el doble si hay que medirlo antes para normalizar."""
    length = audio_effects.output_length(effects, job.length) if effects else job.length
    return max(1, length) * (2 if effects is not None and effects.normalize is not None else 1)


def _render(ffmpeg: str, job: _Job, fast: bool, kbps: int, fmt, effects: Effects | None, sample_rate: int, sink) -> str:
    """Crea un archivo. Para normalizar hace dos pasadas: la primera mide cuánto suena el resultado y la segunda lo corrige."""
    if effects is None:
        return export_clip(job.args(ffmpeg, fast, kbps, fmt, None), job.length, sink)
    length = audio_effects.output_length(effects, job.length)
    measured = None
    if effects.normalize is not None:
        text = _run(job.args(ffmpeg, False, kbps, fmt, audio_effects.measure_filters(effects, job.length), measuring=True),
                    length, os.path.basename(job.target), sink)
        measured = audio_effects.parse_loudness(text)
        if measured is None:  # silencio: no hay nada que normalizar
            effects = Effects(**{**effects.to_dict(), "normalize": None})
        sink = _step(sink, length, 2 * length) if sink is not None else None
    rate = (fmt.sample_rate if fmt is not None and fmt.sample_rate else 0) or sample_rate
    chain = audio_effects.filters(effects, job.length, rate, measured)
    return export_clip(job.args(ffmpeg, False, kbps, fmt, chain or None), length, sink)


def _run_jobs(ffmpeg: str, jobs: list[_Job], fast: bool, kbps: int, fmt, effects, sample_rate: int, sink) -> list[str]:
    total = sum(_weight(job, effects) for job in jobs)
    created, done = [], 0
    for job in jobs:
        created.append(_render(ffmpeg, job, fast, kbps, fmt, effects, sample_rate, _step(sink, done, total)))
        done += _weight(job, effects)
    return created


def export(ffmpeg: str, source: str, target: str, ranges: list[tuple[int, int]], one_per_file: bool = False, fast: bool = False,
           kbps: int = DEFAULT_KBPS, sink=None, fmt: AudioFormat | None = None, effects: Effects | None = None,
           sample_rate: int = 0) -> list[str]:
    """Unidos en `target`, o cada trozo en su archivo dentro de la carpeta `target`, numerados como pistas, en el formato `fmt` (de serie,
    el del original) y con los efectos. Devuelve lo creado; si se cancela a mitad de varios, los terminados se quedan."""
    effects = effects if effects is not None and effects.active else None
    fast = fast and effects is None and (fmt is None or fmt.same_as(source))
    if effects is not None and effects.trim_silence:
        silences = detect_silences(ffmpeg, source, max(end for _start, end in ranges), TRIM_SILENCE_DB, TRIM_SILENCE_MS)
        ranges = ([audio_effects.trimmed([piece], silences)[0] for piece in ranges] if one_per_file
                  else audio_effects.trimmed(ranges, silences))
    if one_per_file:
        extension = (fmt or AudioFormat()).target_extension(source)
        jobs = [_Job(source, track_name(source, number, len(ranges), extension, target), [piece], track=f"{number}/{len(ranges)}")
                for number, piece in enumerate(ranges, 1)]
    else:
        jobs = [_Job(source, target, ranges)]
    return _run_jobs(ffmpeg, jobs, fast, kbps, fmt, effects, sample_rate, sink)


def convert(ffmpeg: str, sources: list[str], folder: str | None, fmt: AudioFormat, effects: Effects | None = None,
            sink=None) -> tuple[list[str], list[tuple[str, str]]]:
    """Cada archivo, entero, en el formato `fmt`: en `folder` o, sin ella, junto a cada original. También saca el audio de un vídeo.
    Sigue con los demás si uno falla: devuelve lo creado y, aparte, los que fallaron con el motivo."""
    effects = effects if effects is not None and effects.active else None
    tools = os.path.dirname(ffmpeg) if os.path.isabs(ffmpeg) else ""
    infos = {path: read_media_info(path, tools) for path in sources}
    jobs, taken = [], set()
    for path in sources:
        duration = int(infos[path].duration * 1000) if infos[path] is not None else 0
        target = converted_name(path, fmt.target_extension(path), folder or os.path.dirname(path), taken)
        jobs.append(_Job(path, target, [(0, duration)], whole=True))
    total = sum(_weight(job, effects) for job in jobs)
    created, failed, done = [], [], 0
    for job in jobs:
        info = infos[job.source]
        try:
            created.append(_render(ffmpeg, job, False, bitrate_kbps(info.bitrate if info else 0), fmt, effects,
                                   info.sample_rate if info else 0, _step(sink, done, total)))
        except OSError as exc:
            failed.append((job.source, str(exc)))
        done += _weight(job, effects)
    return created, failed


# ---------------------------------------------------------------- unir archivos
JOIN_RATE = 44100  # sin saber la del primero ni elegir otra


class _JoinJob:
    """Varios archivos enteros, uno tras otro, en uno. Cada uno se pasa a la misma frecuencia y los mismos canales antes de unirlos:
    `concat` no admite mezclas. Las etiquetas y la carátula son las del primero."""

    def __init__(self, sources: list[str], target: str, lengths: list[int], rate: int, channels: int) -> None:
        self.sources, self.target, self.lengths, self.rate, self.channels = sources, target, lengths, rate, channels

    @property
    def length(self) -> int:
        return sum(self.lengths)

    def args(self, ffmpeg: str, _fast: bool, kbps: int, fmt, chain, measuring: bool = False) -> list[str]:
        args = _start(ffmpeg)
        for source in self.sources:
            args += ["-i", source]
        layout = "mono" if self.channels == 1 else "stereo"
        prepared = "".join(f"[{index}:a:0]aresample={self.rate},aformat=sample_fmts=fltp:channel_layouts={layout}[a{index}];"
                           for index in range(len(self.sources)))
        inputs = "".join(f"[a{index}]" for index in range(len(self.sources)))
        graph = f"{prepared}{inputs}concat=n={len(self.sources)}:v=0:a=1" + (f",{','.join(chain)}" if chain else "") + "[a]"
        args += ["-filter_complex", graph, "-map", "[a]"]
        if not measuring:
            args += cover_args(self.sources[0], _extension(self.target))
        return args + _ending(self.sources[0], self.target, fmt, kbps, False, measuring)


def join(ffmpeg: str, sources: list[str], target: str, fmt: AudioFormat, effects: Effects | None = None, sink=None) -> str:
    """Une `sources`, en ese orden, en `target`. La frecuencia y los canales son los elegidos en `fmt` o, si no, los del primero (en
    estéreo si alguno lo es). Los efectos se aplican al resultado entero: un fundido de salida, al final del último."""
    if len(sources) < 2:
        raise ValueError(tr("Para unir hacen falta al menos dos archivos"))
    effects = effects if effects is not None and effects.active else None
    tools = os.path.dirname(ffmpeg) if os.path.isabs(ffmpeg) else ""
    infos = [read_media_info(path, tools) for path in sources]
    first = infos[0]
    rate = fmt.sample_rate or (first.sample_rate if first is not None and first.sample_rate else JOIN_RATE)
    channels = fmt.channels or (2 if any(info is not None and info.channels >= 2 for info in infos) else 1)
    lengths = [int(info.duration * 1000) if info is not None else 0 for info in infos]
    job = _JoinJob(list(sources), target, lengths, rate, channels)
    kbps = bitrate_kbps(first.bitrate if first is not None else 0)
    return _render(ffmpeg, job, False, kbps, fmt, effects, rate, _step(sink, 0, _weight(job, effects)))


def joined_list_name(sources: list[str], extension: str) -> str:
    """Junto al primero: «Primero (5 archivos unidos).mp3»."""
    stem = os.path.splitext(os.path.basename(sources[0]))[0]
    return _unique(os.path.dirname(sources[0]), tr("{stem} ({count} archivos unidos)", stem=stem, count=len(sources)), extension)


# ---------------------------------------------------------------- silencios
def silence_args(ffmpeg: str, source: str, noise_db: int = SILENCE_DB, min_ms: int = SILENCE_MIN_MS) -> list[str]:
    return _start(ffmpeg) + ["-i", source, "-map", "0:a:0", "-af", f"silencedetect=noise={noise_db}dB:duration={min_ms / 1000:.3f}",
                             "-f", "null"] + _progress() + ["-"]


_SILENCE = re.compile(r"silence_(start|end):\s*(-?[\d.]+)")


def parse_silences(text: str, duration_ms: int) -> list[tuple[int, int]]:
    """Los silencios que escribe `silencedetect`. Uno que llega al final no tiene fin: acaba con el audio."""
    silences, start = [], None
    for kind, value in _SILENCE.findall(text):
        ms = max(0, int(round(float(value) * 1000)))
        if kind == "start":
            start = ms
        elif start is not None:
            silences.append((start, ms))
            start = None
    if start is not None:
        silences.append((start, max(start, duration_ms)))
    return silences


def tracks_between(silences: list[tuple[int, int]], duration_ms: int, min_track_ms: int = TRACK_MIN_MS) -> list[tuple[int, int]]:
    """Lo que suena entre los silencios. Sin silencios, nada: no hay en qué dividir."""
    if not silences:
        return []
    return [(start, end) for start, end in complement(silences, duration_ms) if end - start >= min_track_ms]


def _run(args: list[str], duration_ms: int, name: str, sink) -> str:
    """Una orden que no crea archivos, con su progreso. Devuelve lo que FFmpeg escribe en la salida de errores, que es donde informa."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    with tempfile.TemporaryFile() as log:  # en un archivo: una tubería llena bloquearía a FFmpeg
        process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=log, stdin=subprocess.DEVNULL, creationflags=flags)
        try:
            for raw in process.stdout:
                line = raw.decode(errors="replace").strip()
                if sink is not None:
                    sink.check()
                    if line.startswith("out_time_us=") and line[12:].isdigit() and duration_ms:
                        sink.report(min(duration_ms, int(line[12:]) // 1000), duration_ms, name)
            code = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            raise
        log.seek(0)
        text = log.read().decode(errors="replace")
    if code != 0:
        raise OSError(tr("FFmpeg no pudo leer el audio:\n{message}", message="\n".join(text.strip().splitlines()[-ERROR_LINES:]) or code))
    if sink is not None and sink.is_cancelled:
        raise Cancelled()
    return text


def detect_silences(ffmpeg: str, source: str, duration_ms: int, noise_db: int = SILENCE_DB, min_ms: int = SILENCE_MIN_MS,
                    sink=None) -> list[tuple[int, int]]:
    return parse_silences(_run(silence_args(ffmpeg, source, noise_db, min_ms), duration_ms, os.path.basename(source), sink), duration_ms)
