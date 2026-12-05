"""Un área que se mueve a lo largo del vídeo: se fija dónde está en algunos momentos (posiciones clave) y entre uno y otro
va en línea recta. Sin Qt, para poder probarlo sin interfaz. Una posición es (milisegundo, x, y) en píxeles del vídeo."""
from __future__ import annotations

Key = tuple[int, int, int]


def position_at(keys: list[Key], ms: int) -> tuple[int, int] | None:
    """Dónde está el área en ese momento. Antes de la primera posición, en la primera; después de la última, en la última."""
    if not keys:
        return None
    if ms <= keys[0][0]:
        return keys[0][1], keys[0][2]
    for (start, x0, y0), (end, x1, y1) in zip(keys, keys[1:]):
        if ms < end:
            share = (ms - start) / max(1, end - start)
            return round(x0 + (x1 - x0) * share), round(y0 + (y1 - y0) * share)
    return keys[-1][1], keys[-1][2]


def set_key(keys: list[Key], ms: int, x: int, y: int, tolerance: int = 0) -> list[Key]:
    """Fija la posición en ese momento. Si ya había una a menos de `tolerance` (medio fotograma), la cambia."""
    kept = [key for key in keys if abs(key[0] - ms) > tolerance]
    return sorted(kept + [(ms, x, y)])


def remove_key(keys: list[Key], ms: int, tolerance: int = 0) -> list[Key]:
    """Quita la posición de ese momento, si la hay."""
    return [key for key in keys if abs(key[0] - ms) > tolerance]


def key_near(keys: list[Key], ms: int, tolerance: int) -> Key | None:
    near = [key for key in keys if abs(key[0] - ms) <= tolerance]
    return min(near, key=lambda key: abs(key[0] - ms)) if near else None


def resized(keys: list[Key], old_size: tuple[int, int], new_size: tuple[int, int], frame: tuple[int, int]) -> list[Key]:
    """Si el área cambia de tamaño, cambia en todas las posiciones: cada una conserva su centro, sin salirse del vídeo."""
    (old_w, old_h), (new_w, new_h), (frame_w, frame_h) = old_size, new_size, frame
    moved = []
    for ms, x, y in keys:
        center_x, center_y = x + old_w / 2, y + old_h / 2
        moved.append((ms, max(0, min(round(center_x - new_w / 2), frame_w - new_w)), max(0, min(round(center_y - new_h / 2), frame_h - new_h))))
    return moved


def _seconds(ms: int) -> str:
    return f"{ms / 1000:.3f}"


def crop_expression(keys: list[Key], axis: int, offset_ms: int = 0) -> str:
    """La coordenada (`axis` 1: x, 2: y) como expresión de FFmpeg, que la calcula en cada fotograma con su tiempo `t`.
    `offset_ms`: en qué punto del vídeo original empieza el trozo que se exporta, donde `t` vale 0.
    Los tramos van en un árbol equilibrado de `if`: FFmpeg no admite más de unos 100 niveles de anidación, y una cadena
    de un `if` dentro de otro por posición fallaría a partir de unas 95. Así, con miles, son una docena."""
    if not keys:
        return "0"
    if len(keys) == 1:
        return str(keys[0][axis])
    when = f"(t+{_seconds(offset_ms)})" if offset_ms else "t"

    def stretch(index: int) -> str:  # de la posición `index` a la siguiente, en línea recta
        (start, a), (end, b) = (keys[index][0], keys[index][axis]), (keys[index + 1][0], keys[index + 1][axis])
        return f"{a}+({b - a})*({when}-{_seconds(start)})/{_seconds(max(1, end - start))}" if a != b else str(a)

    def tree(low: int, high: int) -> str:  # los tramos de `low` a `high`; el tramo i empieza en la posición i
        if low == high:
            return stretch(low)
        middle = (low + high + 1) // 2
        return f"if(lt({when},{_seconds(keys[middle][0])}),{tree(low, middle - 1)},{tree(middle, high)})"

    first, last = keys[0], keys[-1]
    return (f"if(lt({when},{_seconds(first[0])}),{first[axis]},"
            f"if(gte({when},{_seconds(last[0])}),{last[axis]},{tree(0, len(keys) - 2)}))")
