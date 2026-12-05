"""Guardar un trozo de un vídeo como un vídeo nuevo o como un GIF animado, con FFmpeg. Sin Qt, para poder probarlo sin interfaz."""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from . import area_path
from .fsops import Cancelled
from .i18n import tr

VIDEO_FORMATS = ("mp4", "mkv", "webm", "mov")
GIF_FPS = 15
GIF_WIDTH = 480
ERROR_LINES = 6  # de lo que escribe FFmpeg al fallar, solo el final dice qué pasó
# Un filtro más largo que esto va en un archivo: un área que se mueve con cientos de posiciones da una orden más larga de lo
# que admite Windows (32767 caracteres en total).
FILTER_IN_FILE = 4000


@dataclass
class ClipOptions:
    kind: str = "video"  # "video" o "gif"
    fast: bool = False  # copiar sin recodificar: rápido, pero el corte cae en un fotograma clave
    mute: bool = False
    fps: int = GIF_FPS
    width: int = GIF_WIDTH  # 0: el ancho del vídeo
    rotation: int = 0  # el giro y el volteo con que se está viendo
    flip_h: bool = False
    flip_v: bool = False
    color_matrix: str = ""  # cómo pasar el vídeo a RGB para el GIF: bt709, bt601…; vacío, lo que diga el vídeo
    crop: tuple[int, int, int, int] | None = None  # x, y, ancho, alto del área elegida, sobre el vídeo ya girado
    crop_path: tuple[tuple[int, int, int], ...] = ()  # si el área se mueve: sus posiciones (milisegundo, x, y) en el vídeo original
    palette_per_frame: bool = True  # una paleta de 256 colores por fotograma: sin bandas, aunque lo quieto puede temblar un poco


def format_span(milliseconds: int) -> str:
    """Para el nombre de archivo: 1m05s200 en lugar de 1:05.200, que no vale en Windows."""
    seconds, ms = divmod(max(0, milliseconds), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    text = f"{hours}h{minutes:02d}m{seconds:02d}s" if hours else f"{minutes}m{seconds:02d}s"
    return text + (f"{ms:03d}" if ms else "")


def _unique(folder: str, base: str, extension: str) -> str:
    candidate, number = os.path.join(folder, f"{base}.{extension}"), 2
    while os.path.exists(candidate):
        candidate = os.path.join(folder, f"{base} {number}.{extension}")
        number += 1
    return candidate


def clip_name(source: str, start_ms: int, end_ms: int, extension: str, folder: str | None = None) -> str:
    """Junto al original, o en `folder`, con el tramo en el nombre, sin pisar nada que ya exista."""
    stem = os.path.splitext(os.path.basename(source))[0]
    return _unique(folder or os.path.dirname(source), f"{stem} ({format_span(start_ms)}-{format_span(end_ms)})", extension)


def joined_name(source: str, count: int, extension: str) -> str:
    """Varios segmentos unidos en un archivo, junto al original."""
    stem = os.path.splitext(os.path.basename(source))[0]
    return _unique(os.path.dirname(source), tr("{stem} ({count} segmentos)", stem=stem, count=count), extension)


_MATRICES = {"bt709": "bt709", "bt470bg": "bt601", "smpte170m": "bt601", "bt2020nc": "bt2020", "bt2020c": "bt2020", "smpte240m": "smpte240m", "fcc": "fcc"}


def color_matrix(ffprobe: str | None, path: str) -> str:
    """La matriz con que el vídeo guarda los colores. Muchos no la dicen y FFmpeg supone la de definición estándar: en un vídeo HD
    los colores del GIF salen corridos. Sin ella se hace como los reproductores: HD, la de alta definición; si no, la estándar."""
    if not ffprobe:
        return ""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        done = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,color_space", "-of", "json", path],
                              capture_output=True, timeout=10, creationflags=flags, stdin=subprocess.DEVNULL, check=False)
        stream = json.loads(done.stdout or b"{}").get("streams", [{}])[0]
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return ""
    tagged = _MATRICES.get(stream.get("color_space", ""))
    if tagged:
        return tagged
    width, height = stream.get("width") or 0, stream.get("height") or 0
    if not width or not height:
        return ""
    return "bt709" if width >= 1280 or height >= 720 else "bt601"


def has_audio(ffprobe: str | None, path: str) -> bool:
    """Si el vídeo tiene sonido. Unir segmentos falla si se pide un sonido que no hay. Sin ffprobe se supone que sí."""
    if not ffprobe:
        return True
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        done = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", path],
                              capture_output=True, timeout=10, creationflags=flags, stdin=subprocess.DEVNULL, check=False)
        return bool(json.loads(done.stdout or b"{}").get("streams"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return True


def _moving(options: ClipOptions) -> bool:
    return bool(options.crop) and len(options.crop_path) > 1


def _picture_filters(options: ClipOptions, offset_ms: int = 0) -> list[str]:
    """El giro y el volteo, y después el área elegida: el área se eligió sobre el vídeo tal como se veía.
    Si el área se mueve, su posición es una expresión que FFmpeg calcula en cada fotograma; `offset_ms` es dónde empieza
    el trozo en el vídeo original."""
    filters = _orientation_filters(options)
    if options.crop:
        x, y, width, height = options.crop
        width, height = max(2, width - width % 2), max(2, height - height % 2)  # los códecs de vídeo piden medidas pares
        if _moving(options):
            path = list(options.crop_path)
            # Entre comillas: las comas de la expresión no separan filtros.
            x, y = (f"'{area_path.crop_expression(path, axis, offset_ms)}'" for axis in (1, 2))
        filters.append(f"crop={width}:{height}:{x}:{y}")
    return filters


def _orientation_filters(options: ClipOptions) -> list[str]:
    """Lo mismo que se ve en el visor: primero el volteo y después el giro, en el sentido de las agujas del reloj."""
    filters = []
    if options.flip_h:
        filters.append("hflip")
    if options.flip_v:
        filters.append("vflip")
    filters += {90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}.get(options.rotation % 360, [])
    return filters


def _gif_chain(options: ClipOptions, filters: list[str]) -> str:
    """Del vídeo al GIF: fotogramas por segundo, giro, tamaño con la matriz de color, y la paleta."""
    scale = [f"{options.width}:-2"] if options.width else []
    if options.color_matrix:
        scale.append(f"in_color_matrix={options.color_matrix}")
    chain = [f"fps={options.fps}", *filters] + (["scale=" + ":".join(scale + ["flags=lanczos"])] if scale else [])
    # Un GIF solo tiene 256 colores. Con una paleta para todo el trozo, los degradados salen en bandas; con una por fotograma,
    # cada uno usa los suyos. El tramado ordenado fino (bayer 3) disimula lo que falte sin llenar la imagen de puntos sueltos.
    if options.palette_per_frame:
        palette = "palettegen=stats_mode=single:reserve_transparent=0[p];[b][p]paletteuse=new=1:dither=bayer:bayer_scale=3"
    else:
        palette = "palettegen=stats_mode=full:reserve_transparent=0[p];[b][p]paletteuse=dither=bayer:bayer_scale=3"
    return ",".join(chain) + ",split[a][b];[a]" + palette


def _video_codecs(extension: str) -> list[str]:
    if extension == "webm":
        return ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-c:a", "libopus", "-b:a", "128k"]
    return ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]


def segments_args(ffmpeg: str, source: str, target: str, ranges: list[tuple[int, int]], options: ClipOptions, audio: bool = True) -> list[str]:
    """Varios segmentos, uno tras otro, en un solo archivo. Cada uno es una entrada que empieza en su sitio: así FFmpeg salta
    directamente a cada uno en lugar de decodificar todo el vídeo. Con uno solo, es `clip_args`."""
    if len(ranges) == 1:
        return clip_args(ffmpeg, source, target, *ranges[0], options)
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y"]
    for start, end in ranges:
        args += ["-ss", f"{start / 1000:.3f}", "-t", f"{max(1, end - start) / 1000:.3f}", "-i", source]
    args += ["-map_metadata", "-1", "-progress", "pipe:1", "-nostats"]
    sound = audio and not options.mute and options.kind != "gif"
    prepared = ""
    if _moving(options):
        # Un área que se mueve sigue el tiempo de cada trozo: se recorta cada uno antes de unirlos.
        prepared = "".join(f"[{i}:v:0]{','.join(_picture_filters(options, start))}[p{i}];" for i, (start, _end) in enumerate(ranges))
        video_in = [f"[p{i}]" for i in range(len(ranges))]
    else:
        video_in = [f"[{i}:v:0]" for i in range(len(ranges))]
    inputs = "".join(video_in[i] + (f"[{i}:a:0]" if sound else "") for i in range(len(ranges)))
    graph = f"{prepared}{inputs}concat=n={len(ranges)}:v=1:a={int(sound)}[cv]" + ("[ca]" if sound else "")
    filters = [] if _moving(options) else _picture_filters(options)
    if options.kind == "gif":
        return args + ["-filter_complex", graph + ";[cv]" + _gif_chain(options, filters), "-an", "-loop", "0", target]
    graph += f";[cv]{','.join(filters) or 'null'}[v]"
    extension = os.path.splitext(target)[1].lstrip(".").lower()
    args += ["-filter_complex", graph, "-map", "[v]"] + (["-map", "[ca]"] if sound else ["-an"]) + _video_codecs(extension)
    if extension in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]
    return args + [target]


def clip_args(ffmpeg: str, source: str, target: str, start_ms: int, end_ms: int, options: ClipOptions) -> list[str]:
    """La orden de FFmpeg. `-ss` antes de la entrada salta sin decodificar lo de antes y, al recodificar, corta en el fotograma exacto."""
    duration = max(1, end_ms - start_ms)
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", f"{start_ms / 1000:.3f}", "-i", source, "-t", f"{duration / 1000:.3f}",
            "-map_metadata", "-1", "-progress", "pipe:1", "-nostats"]
    filters = _picture_filters(options, start_ms)
    if options.kind == "gif":
        return args + ["-filter_complex", _gif_chain(options, filters), "-an", "-loop", "0", target]
    extension = os.path.splitext(target)[1].lstrip(".").lower()
    if options.fast and not filters:
        args += ["-map", "0:v:0?", "-map", "0:a?", "-c", "copy"]
    else:
        if filters:
            args += ["-vf", ",".join(filters)]
        args += _video_codecs(extension)
    if options.mute:
        args.append("-an")
    if extension in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]  # se puede empezar a ver antes de descargarlo entero
    return args + [target]


@functools.lru_cache(maxsize=8)
def ffmpeg_major(ffmpeg: str) -> int | None:
    """La versión principal de FFmpeg («ffmpeg version n9.0.1…», «… 6.1.1-3ubuntu5…»). None si no se sabe (una compilación
    de desarrollo, «N-11234-g…», que es de las nuevas)."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        done = subprocess.run([ffmpeg, "-hide_banner", "-version"], capture_output=True, timeout=10, creationflags=flags,
                              stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(rb"version n?(\d+)\.", done.stdout or b"")
    return int(found.group(1)) if found else None


# Cómo se le da a FFmpeg un filtro escrito en un archivo: desde la 7, «-/opción archivo»; antes, opciones propias, que la 9 ya no tiene.
_FILE_OPTIONS_OLD = {"-vf": "-filter_script:v", "-filter_complex": "-filter_complex_script"}


def with_filter_files(args: list[str], folder: str) -> tuple[list[str], list[str]]:
    """Los filtros demasiado largos, escritos en archivos dentro de `folder`. Devuelve la orden y los archivos que hay que borrar."""
    long_ones = [i for i in range(len(args) - 1) if args[i] in _FILE_OPTIONS_OLD and len(args[i + 1]) > FILTER_IN_FILE]
    if not long_ones:
        return args, []
    major = ffmpeg_major(args[0])
    changed, written = list(args), []
    for i in long_ones:
        path = os.path.join(folder, f"filtro-{os.getpid()}-{len(written)}.txt")
        with open(path, "w", encoding="utf-8") as script:
            script.write(args[i + 1])
        written.append(path)
        changed[i] = _FILE_OPTIONS_OLD[args[i]] if major is not None and major < 7 else "-/" + args[i].lstrip("-")
        changed[i + 1] = path
    return changed, written


def export_clip(args: list[str], duration_ms: int, sink=None) -> str:
    """Ejecuta la orden con su progreso. Si se cancela o falla, no deja un archivo a medias. Devuelve el archivo creado."""
    target = args[-1]
    with tempfile.TemporaryDirectory(prefix="dctt-ffmpeg-") as scripts:
        args, _written = with_filter_files(args, scripts)
        return _run_export(args, target, duration_ms, sink)


def _run_export(args: list[str], target: str, duration_ms: int, sink) -> str:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    with tempfile.TemporaryFile() as errors:  # en un archivo: una tubería llena bloquearía a FFmpeg
        process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL, creationflags=flags)
        try:
            for raw in process.stdout:
                line = raw.decode(errors="replace").strip()
                if sink is not None:
                    sink.check()
                    if line.startswith("out_time_us=") and line[12:].isdigit():
                        sink.report(min(duration_ms, int(line[12:]) // 1000), duration_ms, os.path.basename(target))
            code = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            _remove(target)
            raise
        if code != 0:
            _remove(target)
            errors.seek(0)
            message = errors.read().decode(errors="replace").strip().splitlines()[-ERROR_LINES:]
            raise OSError(tr("FFmpeg no pudo crear el archivo:\n{message}", message="\n".join(message) or code))
    if sink is not None and sink.is_cancelled:
        _remove(target)
        raise Cancelled()
    return target


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
