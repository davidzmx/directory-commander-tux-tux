"""La forma de onda de un audio: el mínimo y el máximo de cada tramo, que FFmpeg saca del archivo. Sin Qt, para poder probarlo sin interfaz.

Se decodifica a mono y a pocas muestras por segundo: para dibujar la forma basta con eso, y así una hora de audio se calcula en
unos segundos. Se guarda en una caché, por archivo, con su tamaño y su fecha: si cambia, se vuelve a calcular."""
from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import sys
from array import array
from dataclasses import dataclass

from .i18n import tr

SAMPLE_RATE = 8000  # muestras por segundo al decodificar: de sobra para la forma, aunque no para oírlo
BUCKET = 40  # muestras por tramo: 200 tramos por segundo, de 5 ms
CHUNK = BUCKET * 2 * 1024  # bytes que se leen de una vez: tramos enteros
ERROR_LINES = 4  # de lo que escribe FFmpeg al fallar, solo el final dice qué pasó
CACHE_MAGIC = b"DCTTWAV1"
CACHE_HEADER = struct.Struct("<8sII")  # marca, tramos por segundo, número de tramos
CACHE_KEEP = 300  # formas de onda guardadas como mucho; se borran las que llevan más tiempo sin usarse
CACHE_FOLDER: str | None = None  # si se da, la caché va aquí: las pruebas nunca tocan la de verdad


@dataclass
class Waveform:
    rate: int  # tramos por segundo
    lows: array  # el mínimo de cada tramo, de -32768 a 32767
    highs: array  # el máximo

    @property
    def duration_ms(self) -> int:
        return len(self.highs) * 1000 // self.rate if self.rate else 0

    def columns(self, start_ms: float, end_ms: float, width: int) -> list[tuple[int, int]]:
        """El mínimo y el máximo de cada una de `width` columnas entre dos momentos. Pasado el final, (0, 0)."""
        count = len(self.highs)
        if width <= 0 or end_ms <= start_ms or not count:
            return [(0, 0)] * max(0, width)
        per_column = (end_ms - start_ms) * self.rate / 1000 / width
        first = start_ms * self.rate / 1000
        result = []
        for column in range(width):
            begin = int(first + column * per_column)
            stop = max(begin + 1, int(first + (column + 1) * per_column))
            if begin >= count or stop <= 0:
                result.append((0, 0))
                continue
            begin, stop = max(0, begin), min(count, stop)
            result.append((min(self.lows[begin:stop]), max(self.highs[begin:stop])))
        return result


def decode_args(ffmpeg: str, path: str) -> list[str]:
    """La primera pista de audio, en mono, a SAMPLE_RATE y como enteros de 16 bits sin cabecera, por la salida estándar."""
    return [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]


def _add_buckets(samples: array, lows: array, highs: array) -> None:
    for start in range(0, len(samples), BUCKET):
        part = samples[start:start + BUCKET]
        lows.append(min(part))
        highs.append(max(part))


def _samples(data: bytes) -> array:
    samples = array("h")
    samples.frombytes(data)
    if sys.byteorder == "big":
        samples.byteswap()  # FFmpeg las da en little endian
    return samples


def compute(ffmpeg: str, path: str, duration_ms: int = 0, sink=None) -> Waveform:
    """Lee el archivo con FFmpeg. `duration_ms`, si se sabe, sirve para decir cuánto falta; `sink` puede cancelarlo."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    process = subprocess.Popen(decode_args(ffmpeg, path), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=flags)
    lows, highs = array("h"), array("h")
    expected = duration_ms * SAMPLE_RATE // 1000 * 2
    read = 0
    try:
        while True:
            if sink is not None:
                sink.check()
            data = process.stdout.read(CHUNK)
            if not data:
                break
            read += len(data)
            data = data[:len(data) // 2 * 2]  # un byte suelto al final no es una muestra
            _add_buckets(_samples(data), lows, highs)
            if sink is not None and expected:
                sink.report(min(read, expected), expected, os.path.basename(path))
        errors = process.stderr.read()
        process.wait()
    except BaseException:
        process.kill()
        process.wait()
        raise
    finally:
        process.stdout.close()
        process.stderr.close()
    if process.returncode != 0 and not highs:
        message = "\n".join(errors.decode("utf-8", "replace").strip().splitlines()[-ERROR_LINES:])
        raise OSError(tr("No se pudo leer el audio: {error}", error=message or process.returncode))
    return Waveform(SAMPLE_RATE // BUCKET, lows, highs)


# ---------------------------------------------------------------- caché
def _cache_file(folder: str, path: str) -> str | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    key = f"{os.path.abspath(path)}\0{info.st_size}\0{info.st_mtime_ns}".encode("utf-8", "surrogateescape")
    return os.path.join(folder, hashlib.sha1(key).hexdigest() + ".wave")


def load_cached(folder: str, path: str) -> Waveform | None:
    target = _cache_file(folder, path)
    if target is None:
        return None
    try:
        with open(target, "rb") as fin:
            magic, rate, count = CACHE_HEADER.unpack(fin.read(CACHE_HEADER.size))
            body = fin.read(count * 4 + 1)
        os.utime(target)  # usada ahora: es de las que se quedan al hacer sitio
    except (OSError, struct.error):
        return None
    if magic != CACHE_MAGIC or not rate or len(body) != count * 4:
        return None
    return Waveform(rate, _samples(body[:count * 2]), _samples(body[count * 2:]))


def save_cached(folder: str, path: str, waveform: Waveform) -> None:
    """Una caché que no se puede escribir no es un error: se volverá a calcular la próxima vez."""
    target = _cache_file(folder, path)
    if target is None:
        return
    lows, highs = array("h", waveform.lows), array("h", waveform.highs)
    if sys.byteorder == "big":
        lows.byteswap()
        highs.byteswap()
    temporary = target + ".tmp"
    try:
        os.makedirs(folder, exist_ok=True)
        with open(temporary, "wb") as fout:
            fout.write(CACHE_HEADER.pack(CACHE_MAGIC, waveform.rate, len(highs)))
            fout.write(lows.tobytes())
            fout.write(highs.tobytes())
        os.replace(temporary, target)
        _prune(folder)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass


def _prune(folder: str) -> None:
    saved = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.endswith(".wave"):
                try:
                    saved.append((entry.stat().st_mtime, entry.path))
                except OSError:
                    pass
    for _used, old in sorted(saved, reverse=True)[CACHE_KEEP:]:
        try:
            os.remove(old)
        except OSError:
            pass


def waveform_of(ffmpeg: str, path: str, cache_folder: str, duration_ms: int = 0, sink=None) -> Waveform:
    """La de la caché, o la calcula y la guarda."""
    cached = load_cached(cache_folder, path)
    if cached is not None:
        return cached
    waveform = compute(ffmpeg, path, duration_ms, sink)
    save_cached(cache_folder, path, waveform)
    return waveform

