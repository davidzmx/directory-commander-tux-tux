"""Pestañas que se llaman igual: qué parte de la ruta añadir a cada una para distinguirlas, como hacen los editores con los
archivos del mismo nombre. Solo la carpeta donde empiezan a ser distintas; si no es la de justo encima, los niveles iguales de
en medio se resumen con «…». Sin Qt, para poder probarlo sin interfaz."""
from __future__ import annotations

import ntpath
import posixpath

MAX_PART = 18  # una carpeta añadida más larga se recorta por el medio


def _module(path: str):
    return ntpath if (ntpath.splitdrive(path)[0] or "\\" in path) else posixpath


def _parents(path: str) -> list[str]:
    """Las carpetas de encima, de la más cercana a la más lejana, sin la unidad ni la raíz."""
    module = _module(path)
    drive, rest = module.splitdrive(path)
    parts = [part for part in rest.replace("\\", "/").split("/") if part]
    return list(reversed(parts[:-1]))


def _key(text: str) -> str:
    return text.casefold()


def _shortened(name: str, others: list[str]) -> str:
    """Recortada por el medio. Si así quedara igual que otra, se recorta alrededor de donde se diferencian."""
    if len(name) <= MAX_PART:
        return name
    head, tail = 7, MAX_PART - 8
    short = f"{name[:head]}…{name[-tail:]}"
    clashes = [other for other in others if len(other) > MAX_PART and _key(f"{other[:head]}…{other[-tail:]}") == _key(short)]
    if not clashes:
        return short
    differs = min(next((i for i, (a, b) in enumerate(zip(_key(name), _key(other))) if a != b), min(len(name), len(other)))
                  for other in clashes)
    start = max(0, differs - 4)
    piece = name[start:start + MAX_PART - 2]
    return ("…" if start else "") + piece + ("…" if start + len(piece) < len(name) else "")


def distinguishing_prefixes(paths: list[str], group_key=None) -> dict[str, str]:
    """Para cada ruta que comparte nombre con otra, lo que hay que poner delante de su nombre: «David\\» o
    «Cliente Norte\\…\\». Las que no coinciden con ninguna, o no tienen carpeta encima que las distinga (como la que está en
    la raíz de la unidad, frente a otra más honda), no aparecen. `group_key` dice qué cuenta como el mismo nombre (de serie,
    el nombre de la carpeta, sin distinguir mayúsculas)."""
    if group_key is None:
        group_key = lambda path: _key(_module(path).basename(path.rstrip("/\\")))
    groups: dict[str, list[str]] = {}
    for path in dict.fromkeys(paths):
        groups.setdefault(group_key(path), []).append(path)
    found: dict[str, str] = {}
    for same in groups.values():
        unique = list({_key(path.rstrip("/\\")): path for path in same}.values())  # la misma carpeta abierta dos veces no cuenta
        if len(unique) < 2:
            continue
        parents = {path: _parents(path) for path in unique}
        for path in unique:
            mine = parents[path]
            level = 0  # cuántos niveles hay que subir para que no coincida con ninguna otra
            for other in unique:
                if _key(other.rstrip("/\\")) == _key(path.rstrip("/\\")):
                    continue
                theirs = parents[other]
                first = next((i for i in range(max(len(mine), len(theirs)))
                              if i >= len(mine) or i >= len(theirs) or _key(mine[i]) != _key(theirs[i])), None)
                if first is not None:
                    level = max(level, first + 1)
            if level == 0 or level > len(mine):
                continue  # no tiene esa carpeta: su nombre solo ya la distingue de las que la llevan
            name = mine[level - 1]
            others = [parents[other][level - 1] for other in unique if other != path and len(parents[other]) >= level]
            separator = "\\" if _module(path) is ntpath else "/"
            found[path] = _shortened(name, others) + separator + (f"…{separator}" if level > 1 else "")
    return found
