"""Guardar un trozo de un vídeo como un vídeo nuevo o como un GIF animado, con FFmpeg. Sin Qt, para poder probarlo sin interfaz."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from .fsops import Cancelled
from .i18n import tr

VIDEO_FORMATS = ("mp4", "mkv", "webm", "mov")
GIF_FPS = 15
GIF_WIDTH = 480
ERROR_LINES = 6  # de lo que escribe FFmpeg al fallar, solo el final dice qué pasó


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
    palette_per_frame: bool = True  # una paleta de 256 colores por fotograma: sin bandas, aunque lo quieto puede temblar un poco


def format_span(milliseconds: int) -> str:
    """Para el nombre de archivo: 1m05s200 en lugar de 1:05.200, que no vale en Windows."""
    seconds, ms = divmod(max(0, milliseconds), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    text = f"{hours}h{minutes:02d}m{seconds:02d}s" if hours else f"{minutes}m{seconds:02d}s"
    return text + (f"{ms:03d}" if ms else "")


def clip_name(source: str, start_ms: int, end_ms: int, extension: str) -> str:
    """Junto al original, con el tramo en el nombre, sin pisar nada que ya exista."""
    folder, name = os.path.split(source)
    stem = os.path.splitext(name)[0]
    base = f"{stem} ({format_span(start_ms)}-{format_span(end_ms)})"
    candidate, number = os.path.join(folder, f"{base}.{extension}"), 2
    while os.path.exists(candidate):
        candidate = os.path.join(folder, f"{base} {number}.{extension}")
        number += 1
    return candidate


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


def _orientation_filters(options: ClipOptions) -> list[str]:
    """Lo mismo que se ve en el visor: primero el volteo y después el giro, en el sentido de las agujas del reloj."""
    filters = []
    if options.flip_h:
        filters.append("hflip")
    if options.flip_v:
        filters.append("vflip")
    filters += {90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}.get(options.rotation % 360, [])
    return filters


def clip_args(ffmpeg: str, source: str, target: str, start_ms: int, end_ms: int, options: ClipOptions) -> list[str]:
    """La orden de FFmpeg. `-ss` antes de la entrada salta sin decodificar lo de antes y, al recodificar, corta en el fotograma exacto."""
    duration = max(1, end_ms - start_ms)
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", f"{start_ms / 1000:.3f}", "-i", source, "-t", f"{duration / 1000:.3f}",
            "-map_metadata", "-1", "-progress", "pipe:1", "-nostats"]
    filters = _orientation_filters(options)
    if options.kind == "gif":
        scale = [f"{options.width}:-2"] if options.width else []
        if options.color_matrix:
            scale.append(f"in_color_matrix={options.color_matrix}")
        if scale:
            filters.append("scale=" + ":".join(scale + ["flags=lanczos"]))
        filters.insert(0, f"fps={options.fps}")
        # Un GIF solo tiene 256 colores. Con una paleta para todo el trozo, los degradados salen en bandas; con una por fotograma,
        # cada uno usa los suyos. El tramado ordenado fino (bayer 3) disimula lo que falte sin llenar la imagen de puntos sueltos.
        if options.palette_per_frame:
            palette = "palettegen=stats_mode=single:reserve_transparent=0[p];[b][p]paletteuse=new=1:dither=bayer:bayer_scale=3"
        else:
            palette = "palettegen=stats_mode=full:reserve_transparent=0[p];[b][p]paletteuse=dither=bayer:bayer_scale=3"
        graph = ",".join(filters) + ",split[a][b];[a]" + palette
        return args + ["-filter_complex", graph, "-an", "-loop", "0", target]
    extension = os.path.splitext(target)[1].lstrip(".").lower()
    if options.fast and not filters:
        args += ["-map", "0:v:0?", "-map", "0:a?", "-c", "copy"]
    else:
        if filters:
            args += ["-vf", ",".join(filters)]
        if extension == "webm":
            args += ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-c:a", "libopus", "-b:a", "128k"]
        else:
            args += ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]
    if options.mute:
        args.append("-an")
    if extension in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]  # se puede empezar a ver antes de descargarlo entero
    return args + [target]


def export_clip(args: list[str], duration_ms: int, sink=None) -> str:
    """Ejecuta la orden con su progreso. Si se cancela o falla, no deja un archivo a medias. Devuelve el archivo creado."""
    target = args[-1]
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
