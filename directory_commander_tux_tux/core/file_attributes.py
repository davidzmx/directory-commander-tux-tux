"""Datos propios de cada archivo (etiquetas, estilo) guardados con el archivo o, si no se puede, en una lista aparte. Sin Qt.

- En Linux van en el propio archivo, en un atributo extendido: así viajan con él al copiarlo o moverlo.
- Donde eso no se puede (Windows, un sistema de archivos sin atributos extendidos, como FAT o algunos montajes de red), en una lista
  propia en JSON junto a la configuración. Esa lista sigue al archivo solo cuando se copia, se mueve, se renombra o se borra con este
  programa: `moved`, `copied` y `removed`, que llaman las operaciones de `fsops` y `rename` para todos los almacenes registrados.
"""
from __future__ import annotations

import errno
import json
import os
import sys
import threading

# El sistema de archivos no admite atributos extendidos: se usa la lista propia.
UNSUPPORTED = {errno.ENOTSUP, errno.EOPNOTSUPP, getattr(errno, "ENOSYS", -1)}
NO_ATTRIBUTE = {getattr(errno, "ENODATA", -2), getattr(errno, "ENOATTR", -3)}


def can_have_attributes(path: str) -> bool:
    """Solo los archivos del equipo: ni los de un servidor ni los de dentro de un comprimido."""
    from . import archive, remote

    if not path or remote.is_remote(path):
        return False
    inside = archive.split_archive_path(path)
    return inside is None or not inside[1]  # el comprimido mismo sí; lo de dentro, no


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _inside(key: str, folder: str) -> bool:
    return key.startswith(folder.rstrip(os.sep) + os.sep)


class AttributeStore:
    """Lee y escribe un dato de los archivos. Se usa desde hilos de fondo: la lista propia va protegida.

    `parse(bytes)` y `encode(valor)` pasan del atributo al valor y al revés; `clean(lo_que_sea)` deja un valor válido, que es falso
    cuando no hay nada (así se guarda también en la lista propia)."""

    def __init__(self, db_path: str | None, attribute: str, parse, encode, clean, use_xattr: bool | None = None) -> None:
        self.db_path = db_path
        self.attribute = attribute
        self._parse, self._encode, self._clean = parse, encode, clean
        self.use_xattr = (sys.platform.startswith("linux") and hasattr(os, "getxattr")) if use_xattr is None else use_xattr
        self._db: dict | None = None
        self._lock = threading.RLock()

    # --- la lista propia ---
    def _entries(self) -> dict:
        if self._db is None:
            self._db = {}
            if self.db_path and os.path.isfile(self.db_path):
                try:
                    with open(self.db_path, encoding="utf-8") as handle:
                        raw = json.load(handle)
                except (OSError, ValueError):
                    raw = {}
                for path, value in (raw.items() if isinstance(raw, dict) else ()):
                    value = self._clean(value)
                    if isinstance(path, str) and value:
                        self._db[path] = value
        return self._db

    def _save(self) -> None:
        if not self.db_path or self._db is None:
            return
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        temporary = self.db_path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({key: list(value) if isinstance(value, tuple) else value for key, value in self._db.items()},
                      handle, ensure_ascii=False, indent=0, sort_keys=True)
        os.replace(temporary, self.db_path)

    def _db_value(self, path: str):
        with self._lock:
            return self._entries().get(_key(path), self._clean(None))

    def _db_set(self, path: str, value) -> bool:
        """Cambia la lista propia sin guardarla. Devuelve si cambió algo."""
        key, entries = _key(path), self._entries()
        if value:
            if entries.get(key) == value:
                return False
            entries[key] = value
            return True
        return entries.pop(key, None) is not None

    # --- lo que se usa ---
    def read(self, path: str):
        if self.use_xattr:
            try:
                return self._parse(os.getxattr(path, self.attribute))
            except OSError as exc:
                if exc.errno not in UNSUPPORTED | NO_ATTRIBUTE:
                    return self._clean(None)
        return self._db_value(path)

    def write(self, path: str, value) -> None:
        self.write_many({path: value})

    def write_many(self, changes: dict) -> None:
        """Pone a cada ruta su valor (vacío: se lo quita). La lista propia se guarda una sola vez."""
        with self._lock:
            changed = False
            for path, value in changes.items():
                value = self._clean(value)
                if self.use_xattr and self._write_attribute(path, value):
                    changed = self._db_set(path, None) or changed  # lo que tuviera en la lista propia ya no hace falta
                else:
                    changed = self._db_set(path, value) or changed
            if changed:
                self._save()

    def _write_attribute(self, path: str, value) -> bool:
        """En el propio archivo. False si su sistema de archivos no lo admite; otro error se propaga."""
        try:
            if value:
                os.setxattr(path, self.attribute, self._encode(value))
            else:
                try:
                    os.removexattr(path, self.attribute)
                except OSError as exc:
                    if exc.errno not in NO_ATTRIBUTE:
                        raise
            return True
        except OSError as exc:
            if exc.errno in UNSUPPORTED:
                return False
            raise

    # --- para que la lista propia siga a los archivos ---
    def moved(self, old: str, new: str) -> None:
        with self._lock:
            entries, source = self._entries(), _key(old)
            found = {key: value for key, value in entries.items() if key == source or _inside(key, source)}
            if not found:
                return
            target = _key(new)
            for key, value in found.items():
                del entries[key]
                entries[target + key[len(source):]] = value
            self._save()

    def copied(self, src: str, dest: str) -> None:
        """Tras copiar un archivo o una carpeta (sin lo de dentro: cada archivo copiado avisa por su cuenta)."""
        value = self.read(src)
        if value and self.read(dest) != value:
            try:
                self.write(dest, value)  # p. ej. de un disco con atributos a uno sin ellos, o al revés
            except OSError:
                pass

    def removed(self, path: str) -> None:
        with self._lock:
            entries, source = self._entries(), _key(path)
            gone = [key for key in entries if key == source or _inside(key, source)]
            for key in gone:
                del entries[key]
            if gone:
                self._save()


_stores: dict[str, AttributeStore] = {}


def register(name: str, store: AttributeStore | None) -> None:
    """El almacén que usa el programa para ese dato; None lo quita."""
    if store is None:
        _stores.pop(name, None)
    else:
        _stores[name] = store


def registered(name: str) -> AttributeStore | None:
    return _stores.get(name)


def _quietly(action: str, *paths) -> None:
    """Para las operaciones de archivos: que no salgan bien estos datos no debe hacer fallar la copia ni el borrado."""
    for store in list(_stores.values()):
        try:
            getattr(store, action)(*paths)
        except OSError:
            pass


def moved(old: str, new: str) -> None:
    _quietly("moved", old, new)


def copied(src: str, dest: str) -> None:
    _quietly("copied", src, dest)


def removed(path: str) -> None:
    _quietly("removed", path)
