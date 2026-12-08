"""Los segmentos marcados en un vídeo: tramos entre dos marcas, en milisegundos. Sin Qt, para poder probarlo sin interfaz.

Se guardan en orden y sin solaparse: marcar uno que pisa a otro los une. Cada uno puede estar elegido o no; los elegidos son los que
se repiten en bucle y los que se exportan."""
from __future__ import annotations

from dataclasses import dataclass

MIN_SEGMENT_MS = 40  # más corto que un fotograma no se puede repetir ni exportar


@dataclass
class Segment:
    start: int
    end: int
    chosen: bool = True

    @property
    def duration(self) -> int:
        return self.end - self.start

    def contains(self, position: int) -> bool:
        return self.start <= position < self.end


def add(segments: list[Segment], start: int, end: int) -> list[Segment]:
    """Con uno nuevo, en el orden que vengan las marcas. Los que se tocan o se solapan quedan en uno, elegido."""
    start, end = min(start, end), max(start, end)
    if end - start < MIN_SEGMENT_MS:
        return list(segments)
    result: list[Segment] = []
    for segment in sorted(segments, key=lambda s: s.start):
        if segment.end < start or segment.start > end:
            result.append(segment)
        else:
            start, end = min(start, segment.start), max(end, segment.end)
    result.append(Segment(start, end))
    return sorted(result, key=lambda s: s.start)


def move_edge(segments: list[Segment], index: int, edge: str, position: int, duration: int | None = None,
              together: bool = False) -> list[Segment]:
    """Mueve el inicio (`edge` "start") o el fin ("end") de un segmento. No pasa por encima de sus vecinos ni deja el segmento
    más corto que un fotograma; tampoco sale del vídeo. Con `together`, un borde que comparte con el vecino, como entre dos pistas
    divididas, mueve los dos: es el punto de corte. Devuelve los segmentos con el cambio; si no se puede, como estaban."""
    if not 0 <= index < len(segments) or edge not in ("start", "end"):
        return list(segments)
    result = [Segment(s.start, s.end, s.chosen) for s in segments]
    segment = result[index]
    neighbour = index + 1 if edge == "end" else index - 1
    if together and 0 <= neighbour < len(result) and (result[neighbour].start == segment.end if edge == "end" else result[neighbour].end == segment.start):
        first, second = (segment, result[neighbour]) if edge == "end" else (result[neighbour], segment)
        first.end = second.start = max(first.start + MIN_SEGMENT_MS, min(position, second.end - MIN_SEGMENT_MS))
        return result
    if edge == "start":
        floor = result[index - 1].end if index > 0 else 0
        segment.start = max(floor, min(position, segment.end - MIN_SEGMENT_MS))
    else:
        ceiling = result[index + 1].start if index + 1 < len(result) else (duration if duration else max(position, segment.end))
        segment.end = min(ceiling, max(position, segment.start + MIN_SEGMENT_MS))
    return result


def split(segments: list[Segment], position: int, duration: int) -> list[Segment]:
    """Divide en dos el segmento en que está `position`, en dos que se tocan; sin ninguno, el audio entero. Fuera de los segmentos,
    o tan cerca de un borde que una parte quedaría más corta de lo mínimo, como estaban."""
    if not segments:
        if MIN_SEGMENT_MS <= position <= duration - MIN_SEGMENT_MS:
            return [Segment(0, position), Segment(position, duration)]
        return []
    result = []
    for segment in segments:
        if segment.start + MIN_SEGMENT_MS <= position <= segment.end - MIN_SEGMENT_MS:
            result += [Segment(segment.start, position, segment.chosen), Segment(position, segment.end, segment.chosen)]
        else:
            result.append(Segment(segment.start, segment.end, segment.chosen))
    return result


def edge_target(segments: list[Segment], position: int, edge: str) -> int | None:
    """A qué segmento se refiere «inicio aquí» o «fin aquí» desde `position`: al que la contiene; si no está en ninguno,
    al siguiente para el inicio (se adelanta) y al anterior para el fin (se alarga)."""
    inside = at(segments, position)
    if inside is not None:
        return inside
    if edge == "start":
        return next((i for i, segment in enumerate(segments) if segment.start > position), None)
    return max((i for i, segment in enumerate(segments) if segment.end <= position), default=None)


def at(segments: list[Segment], position: int) -> int | None:
    """El índice del segmento en que está esa posición."""
    return next((index for index, segment in enumerate(segments) if segment.contains(position)), None)


def start_before(segments: list[Segment], position: int) -> int:
    """Dónde empieza un segmento que se cierra en `position` sin haber marcado su inicio: tras el anterior, o al principio del vídeo."""
    return max((segment.end for segment in segments if segment.end <= position), default=0)


def next_jump(segments: list[Segment], position: int) -> int | None:
    """Repitiendo los elegidos: adónde saltar desde `position`, o None si se sigue. Dentro de uno se sigue; al llegar a su fin,
    o fuera de todos, se va al inicio del siguiente, y tras el último se vuelve al primero."""
    chosen = [segment for segment in segments if segment.chosen]
    if not chosen or any(segment.contains(position) for segment in chosen):
        return None
    following = next((segment for segment in chosen if segment.start > position), None)
    return (following or chosen[0]).start


def format_length(milliseconds: int) -> str:
    """Una duración como se lee mejor: «45.3 s» por debajo del minuto; si no, «1:59.2» o «1:02:03.5»."""
    tenths = round(max(0, milliseconds) / 100)
    seconds, tenth = divmod(tenths, 10)
    if seconds < 60:
        return f"{seconds}.{tenth} s"
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{tenth}" if hours else f"{minutes}:{seconds:02d}.{tenth}"


def chosen(segments: list[Segment]) -> list[tuple[int, int]]:
    return [(segment.start, segment.end) for segment in segments if segment.chosen]
