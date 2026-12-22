"""Colecciones: listas con nombre de archivos y carpetas de cualquier sitio, que un panel muestra como una carpeta (ver
docs/PLAN_COLECCIONES.md). Sin Qt, para poder probarlo sin interfaz.

Se guardan en la configuración, en KEY: [{"name": …, "paths": […]}], en el orden en que se crearon. Solo rutas de este equipo:
ni de servidores ni de dentro de comprimidos. Un archivo que ya no está se conserva, para poder buscar adónde fue.

`CollectionStore` se registra en `file_attributes`: lo que el programa mueve o renombra cambia de ruta en las colecciones, y lo que
borra sale de ellas. Esos avisos llegan desde los hilos de las operaciones: el almacén cambia la lista con un candado y avisa con
`on_change`, y quien lo usa guarda la configuración y vuelve a pintar desde el hilo de la ventana.
"""
from __future__ import annotations

import os
import threading
from typing import Callable

from . import archive, file_attributes

KEY = "collections"
MAX_ITEMS = 5000  # una colección enorme dejaría el panel esperando a comprobar cada elemento
MAX_NAME = 80
_BAD_NAME_CHARS = set('<>/\\:"|?*') | {chr(code) for code in range(32)}  # el nombre va en la ruta virtual y en el título de la pestaña


def key_of(path: str) -> str:
    """Para comparar rutas: normalizada y, en Windows, sin distinguir mayúsculas."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _inside(key: str, folder_key: str) -> bool:
    return key.startswith(folder_key.rstrip(os.sep) + os.sep)


def can_hold(path: str) -> bool:
    """Lo que puede ir en una colección: una ruta de este equipo, no de un servidor ni de dentro de un comprimido."""
    return (isinstance(path, str) and bool(path.strip()) and not path.startswith(archive.REMOTE_PREFIXES)
            and archive.split_archive_path(path) is None and not path.startswith("<"))


def valid_name(name: str) -> bool:
    name = name.strip() if isinstance(name, str) else ""
    return bool(name) and len(name) <= MAX_NAME and not (set(name) & _BAD_NAME_CHARS)


def clean(raw) -> list[dict]:
    """Las válidas: con nombre válido y sin repetir (sin distinguir mayúsculas); en cada una, rutas válidas sin repetir."""
    result: list[dict] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not valid_name(item.get("name")):
            continue
        name = item["name"].strip()
        if name.casefold() in seen:
            continue
        seen.add(name.casefold())
        paths, keys = [], set()
        for path in item.get("paths") if isinstance(item.get("paths"), list) else []:
            if can_hold(path) and key_of(path) not in keys and len(paths) < MAX_ITEMS:
                keys.add(key_of(path))
                paths.append(os.path.normpath(path))
        result.append({"name": name, "paths": paths})
    return result


class CollectionStore:
    """Las colecciones de una configuración. Cada cambio se apunta en ella y se avisa con `on_change`; guardarla es cosa de quien avisa."""

    def __init__(self, config, on_change: Callable[[], None] | None = None) -> None:
        self.config = config
        self.on_change = on_change
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- leer
    def _all(self) -> list[dict]:
        return clean(self.config.get(KEY))

    def names(self) -> list[str]:
        with self._lock:
            return [item["name"] for item in self._all()]

    def find(self, name: str) -> str | None:
        """El nombre tal como se guardó, o None si no existe."""
        wanted = name.strip().casefold()
        return next((existing for existing in self.names() if existing.casefold() == wanted), None)

    def paths(self, name: str) -> list[str]:
        with self._lock:
            found = next((item for item in self._all() if item["name"].casefold() == name.strip().casefold()), None)
            return list(found["paths"]) if found else []

    # ---------------------------------------------------------------- cambiar
    def _write(self, items: list[dict]) -> None:
        self.config[KEY] = items
        if self.on_change is not None:
            self.on_change()

    def _edit(self, name: str, change: Callable[[dict], bool]) -> bool:
        """Aplica `change` a la colección `name`; si dice que cambió algo, se guarda. False si no existe o no cambió nada."""
        with self._lock:
            items = self._all()
            found = next((item for item in items if item["name"].casefold() == name.strip().casefold()), None)
            if found is None or not change(found):
                return False
            self._write(items)
            return True

    def create(self, name: str, paths=()) -> str:
        """Crea una colección, con lo que se dé. Devuelve su nombre. ValueError si no es válido o ya existe."""
        name = name.strip() if isinstance(name, str) else ""
        if not valid_name(name):
            raise ValueError(name)
        with self._lock:
            items = self._all()
            if any(item["name"].casefold() == name.casefold() for item in items):
                raise FileExistsError(name)
            items.append({"name": name, "paths": []})
            self._write(clean(items))
        if paths:
            self.add(name, paths)
        return name

    def rename(self, old: str, new: str) -> None:
        new = new.strip() if isinstance(new, str) else ""
        if not valid_name(new):
            raise ValueError(new)
        with self._lock:
            items = self._all()
            if any(item["name"].casefold() == new.casefold() and item["name"].casefold() != old.casefold() for item in items):
                raise FileExistsError(new)
            found = next((item for item in items if item["name"].casefold() == old.casefold()), None)
            if found is None:
                raise KeyError(old)
            found["name"] = new
            self._write(items)

    def delete(self, name: str) -> None:
        """Elimina la lista, nunca los archivos."""
        with self._lock:
            items = self._all()
            kept = [item for item in items if item["name"].casefold() != name.strip().casefold()]
            if len(kept) != len(items):
                self._write(kept)

    def add(self, name: str, paths) -> int:
        """Añade lo que pueda ir y no esté ya. Devuelve cuántos se añadieron."""
        added = 0

        def change(item: dict) -> bool:
            nonlocal added
            keys = {key_of(path) for path in item["paths"]}
            for path in paths:
                if can_hold(path) and key_of(path) not in keys and len(item["paths"]) < MAX_ITEMS:
                    keys.add(key_of(path))
                    item["paths"].append(os.path.normpath(path))
                    added += 1
            return added > 0

        self._edit(name, change)
        return added

    def remove(self, name: str, paths) -> int:
        """Quita esas referencias de la colección; los archivos no se tocan. Devuelve cuántas se quitaron."""
        gone = {key_of(path) for path in paths}
        removed = 0

        def change(item: dict) -> bool:
            nonlocal removed
            before = len(item["paths"])
            item["paths"] = [path for path in item["paths"] if key_of(path) not in gone]
            removed = before - len(item["paths"])
            return removed > 0

        self._edit(name, change)
        return removed

    def replace(self, name: str, old: str, new: str) -> bool:
        """Cambia una referencia por otra: al encontrar dónde está ahora lo que faltaba."""
        if not can_hold(new):
            return False

        def change(item: dict) -> bool:
            keys = [key_of(path) for path in item["paths"]]
            if key_of(old) not in keys or (key_of(new) in keys and key_of(new) != key_of(old)):
                return False
            item["paths"][keys.index(key_of(old))] = os.path.normpath(new)
            return True

        return self._edit(name, change)

    # ---------------------------------------------------------------- lo que avisa file_attributes
    def moved(self, old: str, new: str) -> None:
        """Lo movido o renombrado por el programa: la referencia sigue al archivo; si era una carpeta, también lo de dentro."""
        source, target = key_of(old), os.path.normpath(os.path.abspath(new))
        with self._lock:
            items, changed = self._all(), False
            for item in items:
                updated = []
                for path in item["paths"]:
                    key = key_of(path)
                    if key == source:
                        path, changed = target, True
                    elif _inside(key, source):
                        path, changed = target + os.path.abspath(path)[len(source):], True
                    updated.append(path)
                item["paths"] = updated
            if changed:
                self._write(clean(items))

    def copied(self, src: str, dest: str) -> None:
        pass  # la copia es otro archivo: la colección sigue apuntando al original

    def removed(self, path: str) -> None:
        """Lo borrado por el programa sale de las colecciones; si era una carpeta, también lo de dentro."""
        source = key_of(path)
        with self._lock:
            items, changed = self._all(), False
            for item in items:
                kept = [entry for entry in item["paths"] if key_of(entry) != source and not _inside(key_of(entry), source)]
                changed |= len(kept) != len(item["paths"])
                item["paths"] = kept
            if changed:
                self._write(items)


def register(store: CollectionStore | None) -> None:
    """El almacén al que avisan las operaciones de archivos; None lo quita (al cerrar la ventana, o en las pruebas)."""
    file_attributes.register("collections", store)


def registered() -> CollectionStore | None:
    return file_attributes.registered("collections")
