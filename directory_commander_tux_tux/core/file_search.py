"""Buscar archivos: qué se pide, cómo se comprueba cada archivo y el comando equivalente en Linux. Sin Qt.

Lo que se pide es un diccionario sencillo, el mismo que se guarda en las plantillas. En Windows busca este módulo.
En Linux busca `find`, y aquí solo se comprueba después lo que `find` no sabe hacer.
"""
from __future__ import annotations

import fnmatch
import functools
import os
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as day_time

from . import archive, document_text, file_tags
from .archive import REMOTE_PREFIXES
from .i18n import tr
from . import listing
from .listing import CONTENT_TYPES, _is_hidden, _windows_attrs

UNITS = {"bytes": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}
PERIODS = {"minutes": 1, "hours": 60, "days": 60 * 24, "weeks": 60 * 24 * 7, "months": 60 * 24 * 30, "years": 60 * 24 * 365}
DATE_FIELDS = ("modified", "created", "accessed")
ATTRIBUTES = ("hidden", "readonly", "system", "archive")
TAG_OPS = ("ignore", "has", "any", "none")  # lleva esa, lleva alguna, no lleva ninguna
DEFAULT_COLLECTION = tr("Resultados de la Búsqueda")
BATCH = 200
_CHUNK = 1024 * 1024
_OVERLAP = 4096
_MAX_MEMBER_TEXT = 256 * 1024 * 1024
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_POLL_SECONDS = 0.1
# El de GNU pone la ruta entre comillas; el de macOS (BSD), sin ellas. Lo que va detrás, el motivo, no lleva dos puntos.
_FIND_DENIED = re.compile(r"^find: (?:[‘'`\"](.+)[’'`\"]|(/.+)): [^:]+$")
# En un servidor, para buscar texto sin `grep` allí, hay que descargar cada archivo: solo si se pide, y hasta este tamaño.
REMOTE_READ_LIMIT = 10 * 1024 ** 2



def default_excludes() -> list[str]:
    if sys.platform == "win32":
        return ["$Recycle.Bin\\*", "System Volume Information\\*"]
    return ["/proc/*", "/sys/*", "/dev/*", "/run/*"]


def default_state() -> dict:
    today = date.today().isoformat()
    return {
        "name": {"text": "", "wildcards": True, "regex": False, "any_word": False, "case": False, "diacritics": False, "partial": True},
        "content": {"text": "", "wildcards": False, "regex": False, "any_word": False, "case": False, "diacritics": False, "partial": True, "utf8": False},
        "kind": {"kind": "all", "content_type": next(iter(CONTENT_TYPES))},
        "date": {"op": "ignore", "field": "modified", "first": today, "second": today, "amount": 7, "unit": "days"},
        "time": {"op": "ignore", "first": "00:00", "second": "23:59"},
        "size": {"op": "ignore", "first": 1.0, "second": 10.0, "unit": "MB"},
        "tag": {"op": "ignore", "name": ""},
        "roots": [], "follow": True, "subfolders": True, "archives": False, "documents": True, "quiet": True, "remote_read": False,
        "exclude": default_excludes(), "exclude_hidden": False,
        "advanced": False, "clauses": [],
        "target": "source_new", "collection": DEFAULT_COLLECTION, "clear": True,
    }


def merged_state(raw) -> dict:
    """Lo guardado, con lo que le falte de lo predeterminado: una plantilla antigua, o editada a mano, debe seguir sirviendo."""
    state = default_state()
    if isinstance(raw, dict):
        for key, value in raw.items():
            if key in state and isinstance(state[key], dict) and isinstance(value, dict):
                state[key].update(value)
            elif key in state and type(value) is type(state[key]):
                state[key] = value
    return state


# ---------------------------------------------------------------- texto
def _strip_marks(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.combining(ch))


def _text_pattern(query: dict, word: str) -> str:
    if query.get("regex"):
        return word
    source = _strip_marks(word) if query.get("diacritics") else word
    escaped = re.escape(source)
    if query.get("wildcards"):
        escaped = escaped.replace(r"\*", ".*").replace(r"\?", ".")
    return escaped


def _words(query: dict) -> list[str]:
    text = query.get("text", "")
    return text.split() if query.get("any_word") else ([text] if text else [])


def compile_text(query: dict, whole_word_when_exact: bool = False):
    """Una función que dice si un texto coincide. None si no se pide nada. Una expresión regular mal escrita es un ValueError."""
    words = _words(query)
    if not words:
        return None
    flags = re.DOTALL | (0 if query.get("case") else re.IGNORECASE)
    try:
        patterns = [re.compile(_text_pattern(query, word), flags) for word in words]
    except re.error as exc:
        raise ValueError(tr("Patrón no válido: {exc}", exc=exc)) from exc
    fold = _strip_marks if query.get("diacritics") else (lambda text: text)
    if query.get("partial", True):
        return lambda text: any(pattern.search(fold(text)) for pattern in patterns)
    if whole_word_when_exact:
        bounded = [re.compile(rf"(?<!\w)(?:{pattern.pattern})(?!\w)", flags) for pattern in patterns]
        return lambda text: any(pattern.search(fold(text)) for pattern in bounded)
    return lambda text: any(pattern.fullmatch(fold(text)) for pattern in patterns)


def _encoding(head: bytes, query: dict) -> tuple[str, int]:
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16", 2
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8", 3
    if query.get("utf8") or sys.platform != "win32":
        return "utf-8", 0
    return "cp1252", 0


def _scan(handle, query: dict, matcher, is_cancelled) -> bool:
    chunk = handle.read(_CHUNK)
    encoding, skip = _encoding(chunk[:4], query)
    chunk = chunk[skip:]
    tail = ""
    while chunk:
        if is_cancelled and is_cancelled():
            return False
        text = tail + chunk.decode(encoding, "replace")
        if matcher(text):
            return True
        tail = text[-_OVERLAP:]
        chunk = handle.read(_CHUNK)
    return False


def _content_matches(item: "Item", query: dict, matcher, is_cancelled, documents: bool = False) -> bool:
    """`documents`: de un documento de Office o un PDF se lee su texto, no sus bytes. Con «documents_only» en `query`, lo demás ya lo ha
    mirado `grep` y aquí no se vuelve a leer."""
    if item.is_dir:
        return False
    document = documents and document_text.is_document(item.name)
    if query.get("documents_only") and not document:
        return True
    if item.server is not None:
        return item.server.matches(item, query, matcher, is_cancelled, document)
    if is_remote_root(item.path):
        return False  # de un servidor del que no se pueden leer los archivos: no se da por encontrado lo que no se ha mirado
    try:
        if item.in_archive:
            data = archive.read_member(item.path, _MAX_MEMBER_TEXT)
            if data is None:
                return False
            if document:
                return document_text.matches(data, item.name, matcher, is_cancelled)
            encoding, skip = _encoding(data[:4], query)
            return bool(matcher(data[skip:].decode(encoding, "replace")))
        if not os.path.isfile(item.path):
            return False  # abrir una tubería o un dispositivo se quedaría esperando para siempre
        if document:
            return document_text.matches(item.path, item.name, matcher, is_cancelled)
        with open(item.path, "rb") as handle:
            return _scan(handle, query, matcher, is_cancelled)
    except OSError:
        return False
    return False


# ---------------------------------------------------------------- fecha, hora, tamaño
def _parse_date(text) -> date:
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        return date.today()


def _parse_time(text) -> day_time:
    try:
        return day_time.fromisoformat(str(text))
    except ValueError:
        return day_time(0, 0)


def date_matches(test: dict, stamp: float, now: float | None = None) -> bool:
    op = test.get("op", "ignore")
    if op == "ignore":
        return True
    if op == "within":
        minutes = max(0, int(test.get("amount", 0))) * PERIODS.get(test.get("unit"), PERIODS["days"])
        return ((now if now is not None else time.time()) - stamp) <= minutes * 60
    day = datetime.fromtimestamp(stamp).date()
    first, second = _parse_date(test.get("first")), _parse_date(test.get("second"))
    low, high = min(first, second), max(first, second)
    return {"on": day == first, "before": day < first, "after": day > first,
            "between": low <= day <= high, "not_between": not low <= day <= high}.get(op, True)


def _minutes(moment: day_time) -> int:
    return moment.hour * 60 + moment.minute


def time_matches(test: dict, stamp: float) -> bool:
    op = test.get("op", "ignore")
    if op == "ignore":
        return True
    current = _minutes(datetime.fromtimestamp(stamp).time())
    first, second = _minutes(_parse_time(test.get("first"))), _minutes(_parse_time(test.get("second")))
    low, high = min(first, second), max(first, second)
    distance = min(abs(current - first), 24 * 60 - abs(current - first))  # las 23:30 están a media hora de las 00:00
    return {"at": current == first, "before": current < first, "after": current > first, "between": low <= current <= high,
            "not_between": not low <= current <= high, "around_1": distance <= 60, "around_6": distance <= 360}.get(op, True)


def _size_bytes(test: dict, key: str) -> int:
    return round(float(test.get(key, 0)) * UNITS.get(test.get("unit"), 1))


def size_matches(test: dict, size: int) -> bool:
    op = test.get("op", "ignore")
    if op == "ignore":
        return True
    first, second = _size_bytes(test, "first"), _size_bytes(test, "second")
    low, high = min(first, second), max(first, second)
    return {"equals": size == first, "smaller": size < first, "greater": size > first, "between": low <= size <= high,
            "not_between": not low <= size <= high, "around_25": abs(size - first) <= first * 0.25,
            "around_50": abs(size - first) <= first * 0.5}.get(op, True)


# ---------------------------------------------------------------- lo que se comprueba de cada elemento
@dataclass
class Item:
    path: str
    name: str
    is_dir: bool
    size: int = 0
    modified: float = 0.0
    created: float = 0.0
    accessed: float = 0.0
    attrs: str = ""
    hidden: bool = False
    in_archive: bool = False
    is_link: bool = False
    server: object = field(default=None, repr=False)  # _ServerFiles, si es de un servidor y se puede leer su contenido
    regular: bool = True  # un archivo normal, no un dispositivo ni una tubería: leerlos se quedaría esperando


def _item_from_stat(path: str, name: str, info: os.stat_result, is_dir: bool) -> Item:
    attrs = _windows_attrs(info) if sys.platform == "win32" else ("-" if info.st_mode & stat.S_IWUSR else "r")
    created = getattr(info, "st_birthtime", info.st_ctime)
    return Item(path, name, is_dir, 0 if is_dir else info.st_size, info.st_mtime, created, info.st_atime, attrs, _is_hidden(name, info))


def item_from_path(path: str) -> Item | None:
    """Lo necesario de una ruta ya conocida: la de un resultado anterior o la que devuelve otro programa."""
    name = os.path.basename(path.rstrip("/\\")) or path
    try:
        info = os.lstat(path)
    except OSError:
        location = archive.split_archive_path(path)
        if location is None or not location[1]:
            return None
        try:
            member = next((m for m in archive.list_members(location[0]) if m.name == location[1]), None)
        except OSError:
            return None
        return None if member is None else Item(path, name, member.is_dir, member.size, member.mtime, member.mtime, member.mtime, in_archive=True)
    return _item_from_stat(path, name, info, os.path.isdir(path))


def attribute_matches(item: Item, attribute: str) -> bool:
    if attribute == "hidden":
        return item.hidden
    if sys.platform != "win32":
        return attribute == "readonly" and "r" in item.attrs
    return {"readonly": "r", "system": "s", "archive": "a"}.get(attribute, "?") in item.attrs


def tags_of(item: Item) -> tuple[str, ...]:
    """Las del archivo; ni los de un servidor ni los de dentro de un comprimido tienen."""
    store = file_tags.store()
    if store is None or item.in_archive or not file_tags.can_have_tags(item.path):
        return ()
    try:
        return store.read(item.path)
    except OSError:
        return ()


def tag_matches(test: dict, item: Item) -> bool:
    op = test.get("op", "ignore")
    if op == "ignore" or (op == "has" and not file_tags.clean_name(test.get("name"))):
        return True
    tags = tags_of(item)
    if op == "any":
        return bool(tags)
    if op == "none":
        return not tags
    wanted = file_tags.clean_name(test.get("name")).casefold()
    return any(tag.casefold() == wanted for tag in tags)


def kind_matches(test: dict, item: Item) -> bool:
    kind = test.get("kind", "all")
    if kind == "files":
        return not item.is_dir
    if kind == "folders":
        return item.is_dir
    if kind == "type":
        group = CONTENT_TYPES.get(test.get("content_type"))
        return not item.is_dir and (group is None or group[1] is None or os.path.splitext(item.name)[1][1:].lower() in group[1])
    return True


@dataclass
class Search:
    """Lo pedido, ya listo para comprobar muchos elementos sin volver a compilarlo."""
    state: dict
    name_matcher: object = None
    content_matcher: object = None
    rules: list = field(default_factory=list)
    is_cancelled: object = None
    documents: bool = False  # buscar el texto dentro de los documentos de Office y los PDF

    def clause_matches(self, clause: dict, item: Item) -> bool:
        kind = clause.get("field")
        matched = True
        if kind == "name":
            matched = bool(clause["matcher"](item.name)) if clause.get("matcher") else True
        elif kind == "content":
            matched = (_content_matches(item, clause.get("value", {}), clause["matcher"], self.is_cancelled, self.documents) if clause.get("matcher")
                       else True)
        elif kind == "kind":
            matched = kind_matches(clause.get("value", {}), item)
        elif kind == "date":
            value = clause.get("value", {})
            matched = date_matches(value, getattr(item, value.get("field", "modified"), item.modified))
        elif kind == "time":
            matched = time_matches(clause.get("value", {}), item.modified)
        elif kind == "size":
            matched = not item.is_dir and size_matches(clause.get("value", {}), item.size)
        elif kind == "attribute":
            matched = attribute_matches(item, clause.get("value", {}).get("attribute", "hidden"))
        elif kind == "tag":
            matched = tag_matches({"op": "has", **clause.get("value", {})}, item)
        return matched != bool(clause.get("negate"))

    def _unread(self, item: Item) -> bool:
        """Un archivo de un servidor cuyo texto se pide en alguna regla y que no se puede leer. Si es un documento, se cuenta para decirlo."""
        if item.is_dir or not is_remote_root(item.path) or (item.server is not None and item.server.channel is not None):
            return False
        if not any(clause.get("field") == "content" and clause.get("matcher") for clause in self.rules):
            return False
        if item.server is not None:
            item.server.unread_documents += self.documents and document_text.is_document(item.name)
        return True

    def matches(self, item: Item) -> bool:
        """Lo que cuesta poco primero: leer el contenido solo cuando todo lo demás ya coincide."""
        state = self.state
        if state.get("advanced"):
            if state.get("documents_rest") and not (self.documents and document_text.is_document(item.name)):
                return True
            if self._unread(item):
                return False  # sin leerlo no se sabe si contiene el texto, ni si no lo contiene: no se da por encontrado
            result = None
            for clause in self.rules:
                if result is None or clause.get("join", "and") == "and":
                    # Y: si ya no coincide, ni se mira. O: si ya coincide, tampoco.
                    result = (result is None or result) and self.clause_matches(clause, item)
                else:
                    result = result or self.clause_matches(clause, item)
            return True if result is None else bool(result)
        if not kind_matches(state["kind"], item):
            return False
        if self.name_matcher and not self.name_matcher(item.name):
            return False
        if not date_matches(state["date"], getattr(item, state["date"].get("field", "modified"), item.modified)):
            return False
        if not time_matches(state["time"], item.modified):
            return False
        if state["size"].get("op", "ignore") != "ignore" and (item.is_dir or not size_matches(state["size"], item.size)):
            return False
        if not tag_matches(state.get("tag", {}), item):
            return False
        if self.content_matcher and not _content_matches(item, state["content"], self.content_matcher, self.is_cancelled, self.documents):
            return False
        return True


def prepare(state: dict, is_cancelled=None) -> Search:
    search = Search(state, is_cancelled=is_cancelled, documents=bool(state.get("documents")))
    search.name_matcher = compile_text(state["name"])
    search.content_matcher = compile_text(state["content"], whole_word_when_exact=True)
    for clause in state.get("clauses", ()):
        prepared = dict(clause)
        if clause.get("field") == "name":
            prepared["matcher"] = compile_text(clause.get("value", {}))
        elif clause.get("field") == "content":
            prepared["matcher"] = compile_text(clause.get("value", {}), whole_word_when_exact=True)
        search.rules.append(prepared)
    return search


# ---------------------------------------------------------------- recorrer
def is_excluded(path: str, name: str, patterns: list[str], sep: str = os.sep) -> bool:
    """Un nombre o una ruta, con comodines. «carpeta\\*» es lo mismo que la carpeta: no se entra en ella. `sep`: el de la ruta, que en un
    servidor es siempre «/»."""
    fold = str.casefold if sys.platform == "win32" and sep == os.sep else (lambda text: text)
    path, name = fold(path), fold(name)
    for raw in patterns:
        pattern = fold(raw)
        if pattern.endswith(("\\*", "/*")):
            pattern = pattern[:-2]
        if fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(path, f"*{sep}{pattern}"):
            return True
    return False


def _walk(state: dict, is_cancelled, denied: list[str], archives_only: bool = False, on_folder=None):
    excludes = state.get("exclude", [])
    for root in state.get("roots", []):
        pending = [root]
        while pending:
            if is_cancelled and is_cancelled():
                return
            folder = pending.pop()
            if on_folder:
                on_folder(folder)
            try:
                with os.scandir(folder) as it:
                    found = list(it)
            except OSError:
                denied.append(folder)
                continue
            for entry in found:
                if is_cancelled and is_cancelled():
                    return
                try:
                    info = entry.stat(follow_symlinks=False)
                    is_dir = entry.is_dir(follow_symlinks=True)
                except OSError:
                    continue
                if is_excluded(entry.path, entry.name, excludes):
                    continue
                item = _item_from_stat(entry.path, entry.name, info, is_dir)
                if is_dir:
                    if state.get("exclude_hidden") and (item.hidden or "s" in item.attrs):
                        continue
                    if state.get("subfolders", True) and not entry.is_symlink() and not entry.is_junction():
                        pending.append(entry.path)
                if not archives_only:
                    yield item
                if state.get("archives") and not is_dir and archive.has_archive_suffix(entry.name):
                    yield from _archive_items(entry.path, denied)


def _archive_items(path: str, denied: list[str]):
    try:
        members = archive.list_members(path)
    except OSError:
        denied.append(path)
        return
    for member in members:
        yield Item(os.path.join(path, *member.name.split("/")), member.name.rsplit("/", 1)[-1], member.is_dir, member.size,
                   member.mtime, member.mtime, member.mtime, in_archive=True)


# ---------------------------------------------------------------- en un servidor
def _asks_for_text(state: dict) -> bool:
    if state.get("advanced"):
        return any(clause.get("field") == "content" and clause.get("value", {}).get("text") for clause in state.get("clauses", ()))
    return bool(state["content"].get("text"))


def _asks_for_creation(state: dict) -> bool:
    if state.get("advanced"):
        return any(clause.get("field") == "date" and clause.get("value", {}).get("field") == "created" for clause in state.get("clauses", ()))
    return state["date"].get("op", "ignore") != "ignore" and state["date"].get("field") == "created"


def remote_limits(state: dict) -> list[str]:
    """Lo pedido que en ningún servidor se hace igual que en este equipo. Lo del texto depende de cada servidor: lo dice `_search_server`."""
    notes = []
    if state.get("archives"):
        notes.append(tr("En un servidor no se mira dentro de los comprimidos"))
    if _asks_for_creation(state):
        notes.append(tr("Un servidor no da la fecha de creación: se usa la de modificación"))
    return notes


def _lost(connection, exc: BaseException) -> bool:
    """Si un fallo es de la conexión, y no de ese archivo o esa carpeta."""
    return isinstance(exc, TimeoutError) or not isinstance(exc, OSError) or not connection.alive


def _human_size(size: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


class _ServerFiles:
    """Leer el contenido de los archivos de un servidor, por el canal de la búsqueda y hasta `REMOTE_READ_LIMIT` cada uno. Cuenta lo leído
    para decirlo al terminar."""

    def __init__(self, connection, channel) -> None:
        """Sin `channel`, no se lee nada: solo se cuentan los documentos que habría que descargar."""
        self.connection, self.channel = connection, channel
        self.read_files = self.read_bytes = self.too_big = self.unread_documents = 0

    def matches(self, item: Item, query: dict, matcher, is_cancelled, document: bool = False) -> bool:
        """`document`: un documento de Office o un PDF se descarga entero (hasta el límite) para sacar su texto."""
        from . import remote

        if not item.regular:
            return False
        if self.channel is None:
            self.unread_documents += document
            return False
        if item.size > REMOTE_READ_LIMIT:
            self.too_big += 1
            return False
        inner = remote.inner_of(item.path)
        try:
            if item.is_link and not stat.S_ISREG(self.channel.stat(inner).st_mode or 0):
                return False
            with self.channel.open(inner, "rb") as handle:
                counted = _Counted(handle)
                self.read_files += 1
                try:
                    if document:
                        return document_text.matches(_read_all(counted, REMOTE_READ_LIMIT), item.name, matcher, is_cancelled)
                    # Como UTF-8 también en Windows: es lo que usan los servidores, no la codificación de este equipo.
                    return _scan(counted, {**query, "utf8": True}, matcher, is_cancelled)
                finally:
                    self.read_bytes += counted.total
        except Exception as exc:  # noqa: BLE001 - paramiko avisa de un canal cerrado con su propia excepción
            if _lost(self.connection, exc):
                raise remote.ConnectionLost(self.connection.server) from exc
            return False  # sin permiso para leerlo, o ya no está

    def notes(self, server: str) -> list[str]:
        notes = []
        if self.read_files:
            notes.append(tr("Para buscar el texto se leyeron {count} archivos de {server} ({size})", count=self.read_files, server=server,
                            size=_human_size(self.read_bytes)))
        if self.unread_documents:
            notes.append(tr("En {server} no se miró dentro de {count} documentos (Office, PDF): habría que descargarlos. Marca «Leer los archivos "
                            "del servidor» para hacerlo (hasta {size} cada uno)", server=server, count=self.unread_documents,
                            size=_human_size(REMOTE_READ_LIMIT)))
        if self.too_big:
            notes.append(tr("{count} archivos de {server} de más de {size} no se leyeron", count=self.too_big, server=server,
                            size=_human_size(REMOTE_READ_LIMIT)))
        return notes


def _read_all(handle, limit: int) -> bytes:
    """Hasta `limit` bytes: un canal puede dar menos de lo pedido sin haber llegado al final."""
    data = bytearray()
    while len(data) < limit:
        chunk = handle.read(min(_CHUNK, limit - len(data)))
        if not chunk:
            break
        data += chunk
    return bytes(data)


class _Counted:
    def __init__(self, handle) -> None:
        self.handle, self.total = handle, 0

    def read(self, size: int) -> bytes:
        data = self.handle.read(size)
        self.total += len(data)
        return data


def _server_item(entry, accessed: float, mode: int, files: "_ServerFiles | None") -> Item:
    regular = stat.S_ISREG(mode) or stat.S_ISLNK(mode)  # un enlace se comprueba al leerlo
    return Item(entry.path, entry.name, entry.is_dir, entry.size, entry.mtime, entry.mtime, accessed, "-" if mode & stat.S_IWUSR else "r",
                entry.hidden, is_link=entry.is_link, server=files, regular=regular)


def _walk_server(state: dict, root: str, connection, channel, is_cancelled, denied: list[str], on_folder=None, files=None):
    """Como `_walk`, pidiendo cada carpeta al servidor con un canal propio, para no hacer esperar al panel que lo muestra. Da (elemento, Entry).
    No entra en los enlaces a carpetas: podrían llevar a una de más arriba y no acabar nunca."""
    from . import remote

    excludes = state.get("exclude", [])
    pending = [remote.normalize(root)]
    while pending:
        if is_cancelled and is_cancelled():
            return
        folder = pending.pop()
        if on_folder:
            on_folder(folder)
        try:
            found = channel.listdir_attr(remote.inner_of(folder))
        except Exception as exc:  # noqa: BLE001 - paramiko avisa de un canal cerrado con su propia excepción
            if _lost(connection, exc):
                raise remote.ConnectionLost(connection.server) from exc
            denied.append(folder)
            continue
        for attrs in found:
            if is_cancelled and is_cancelled():
                return
            try:
                entry = remote._entry(channel, folder, attrs)
            except OSError:
                continue
            if is_excluded(remote.inner_of(entry.path), entry.name, excludes, "/"):
                continue
            accessed = float(getattr(attrs, "st_atime", 0) or entry.mtime)
            item = _server_item(entry, accessed, attrs.st_mode or 0, files)
            if entry.is_dir:
                if state.get("exclude_hidden") and entry.hidden:
                    continue
                if state.get("subfolders", True) and not entry.is_link:
                    pending.append(entry.path)
            yield item, entry


# ---------------------------------------------------------------- `find` en el propio servidor
# Lo que se escribe en el servidor es siempre esto, sin nada de lo que se busca: los argumentos de `find` van por la entrada, separados por
# NUL, y `xargs` se los pasa tal cual. Así ningún intérprete del servidor, sea cual sea, lee lo que se ha escrito en la búsqueda.
SERVER_COMMAND = "env LC_ALL=C.UTF-8 xargs -0 -x find"
# Sin «!» ni redirecciones fuera de las comillas: así lo entiende también un intérprete que no es sh, como csh o fish.
_PROBE = "env LC_ALL=C sh -c 'exec 2>/dev/null; find --version; echo @@; xargs --version; echo @@; grep -V; echo @@; echo x | grep -qP x && echo P'"
_PROBE_SECONDS = 10.0
# Tipo, tipo al que lleva si es un enlace, tamaño, fechas, permisos y la ruta, que va la última: puede llevar tabuladores.
_SERVER_RECORD = "F%y\\t%Y\\t%s\\t%T@\\t%A@\\t%m\\t%p\\0"
_SERVER_FOLDER = "D%p\\0"


@dataclass
class ServerTools:
    find: bool = False  # el de GNU, con su `xargs`
    grep: bool = False  # el de GNU
    perl_regex: bool = False  # grep -P


def server_tools(connection) -> ServerTools:
    """Qué hay en el servidor para buscar en él mismo. Se pregunta una vez por conexión; si no deja ejecutar órdenes, como las cuentas solo
    SFTP, o no es el `find` de GNU, nada: se recorre carpeta a carpeta. Se mira lo que responde, no solo si termina bien."""
    from . import remote

    tools = getattr(connection, "search_tools", None)
    if tools is not None:
        return tools
    tools = ServerTools()
    exec_channel = getattr(connection, "exec_channel", None)
    if exec_channel is not None:
        output = bytearray()
        channel = None
        try:
            channel = exec_channel(_PROBE)
            remote.run_channel(channel, output.extend, lambda _data: None, None, connection, seconds=_PROBE_SECONDS)
        except Exception:  # noqa: BLE001 - lo rechace como lo rechace, se busca de la otra forma
            output.clear()
        finally:
            if channel is not None:
                channel.close()
        parts = bytes(output).decode("utf-8", "replace").split("@@")
        if len(parts) == 4:
            find, xargs, grep, perl = parts
            tools = ServerTools("GNU findutils" in find and "GNU findutils" in xargs, "GNU grep" in grep, perl.strip() == "P")
    connection.search_tools = tools
    return tools


def build_server_command(state: dict, roots: list[str], tools: ServerTools) -> Command:
    """Los argumentos de `find` para el servidor, con la ruta de dentro de cada carpeta. Escribe un registro por carpeta en la que entra («D»)
    y uno por lo que encuentra («F»), con sus datos: así los resultados no hay que volver a pedirlos uno a uno."""
    return build_command({**state, "roots": roots}, server=tools)


def _server_entry(record: str, server: str):
    """Un registro «F» en un (elemento, Entry). None si no tiene la forma esperada."""
    from . import remote

    parts = record.split("\t", 6)
    if len(parts) != 7:
        return None
    kind, target, size, modified, accessed, mode, inner = parts
    try:
        size_value, modified_value, accessed_value, mode_value = int(size), float(modified), float(accessed), int(mode, 8)
    except ValueError:
        return None
    is_link = kind == "l"
    is_dir = (target if is_link else kind) == "d"
    path = remote.make_path(server, inner)
    name = inner.rstrip("/").rsplit("/", 1)[-1]
    entry = listing.Entry(name, path, is_dir, 0 if is_dir else size_value, modified_value, is_link, stat.filemode(mode_value)[1:], name.startswith("."))
    type_bits = {"f": stat.S_IFREG, "d": stat.S_IFDIR, "l": stat.S_IFLNK}.get(kind, 0)
    return entry, accessed_value, type_bits | (mode_value & 0o7777)


def _search_with_find(state: dict, root: str, connection, tools: ServerTools, search: "Search", collector: "_Collector", is_cancelled, on_folder,
                      files) -> None:
    from . import remote

    server = connection.server
    command = build_server_command(state, [remote.inner_of(remote.normalize(root))], tools)
    only_checks = _residual_state(state, command, tools)
    residual = prepare(only_checks, is_cancelled) if only_checks is not None else None
    errors = bytearray()
    tail = b""

    def output(chunk: bytes) -> None:
        nonlocal tail
        records = (tail + chunk).split(b"\0")
        tail = records.pop()
        last_folder = None
        for raw in records:
            text = raw.decode("utf-8", "surrogateescape")
            if text.startswith("D"):
                last_folder = text[1:]
                continue
            parsed = _server_entry(text[1:], server) if text.startswith("F") else None
            if parsed is None:
                continue
            entry, accessed, mode = parsed
            item = _server_item(entry, accessed, mode, files)
            if residual is None or residual.matches(item):
                listing.remember_remote_entry(entry)
                collector.add(entry.path)
        if on_folder and last_folder is not None:
            on_folder(remote.make_path(server, last_folder))

    channel = connection.exec_channel(SERVER_COMMAND)
    try:
        arguments = b"".join(os.fsencode(word) + b"\0" for word in command.argv[1:])
        status = remote.run_channel(channel, output, errors.extend, is_cancelled, connection, stdin=arguments)
    finally:
        channel.close()  # al cancelar, `find` muere en cuanto vuelve a escribir: ya no hay quien lo lea
    if status is None:
        return
    other = []
    for line in bytes(errors).decode("utf-8", "replace").splitlines():
        match = _FIND_DENIED.match(line)
        if match:
            collector.found.denied.append(remote.make_path(server, match.group(1) or match.group(2)))
        elif line.strip():
            other.append(line)
    if other and status:
        collector.found.notes.append(tr("find en {server}: {error}", server=remote.short_server(server), error=other[0]))


def _search_server(state: dict, root: str, search: "Search", collector: "_Collector", is_cancelled, on_folder) -> None:
    """Con el `find` del servidor si se puede; si no, carpeta a carpeta. Lo que encuentra se guarda con sus datos: al mostrar los resultados
    no hay que volver a preguntar al servidor por cada uno."""
    from . import remote

    server = remote.server_of(root)
    channel = None
    files = None
    try:
        connection = remote.connection_for(root)
        server = connection.server
        tools = server_tools(connection)
        asks = _asks_for_text(state)
        needs_reading = asks and not (tools.find and all(_grep_tests(query, tools) is not None for query in _content_queries(state))
                                      and not (state.get("advanced") and any(_clause_tests(clause, tools) is None for clause in state.get("clauses", ()))))
        documents = asks and bool(state.get("documents"))  # los documentos hay que descargarlos siempre: `grep` no ve su texto
        if (needs_reading or documents) and state.get("remote_read"):
            channel = connection.new_sftp()
            files = _ServerFiles(connection, channel)
        elif needs_reading:
            collector.found.notes.append(tr("En {server} no se busca el texto dentro de los archivos: habría que descargarlos. Marca «Leer los "
                                            "archivos del servidor» para hacerlo (hasta {size} cada uno)", server=remote.short_server(server),
                                            size=_human_size(REMOTE_READ_LIMIT)))
        elif documents:
            files = _ServerFiles(connection, None)  # sin leer nada: solo cuenta los documentos que no se han mirado, para decirlo
        if tools.find:
            if on_folder:
                on_folder(remote.normalize(root))  # hasta que `find` diga por dónde va
            _search_with_find(state, root, connection, tools, search, collector, is_cancelled, on_folder, files)
        else:
            if channel is None:
                channel = connection.new_sftp()
            for item, entry in _walk_server(state, root, connection, channel, is_cancelled, collector.found.denied, on_folder, files):
                if is_cancelled and is_cancelled():
                    break
                if search.matches(item):
                    listing.remember_remote_entry(entry)
                    collector.add(item.path)
    except remote.ConnectionLost as exc:
        collector.found.notes.append(tr("Se cortó la conexión con {server}: se muestra lo encontrado hasta entonces", server=remote.short_server(exc.server)))
    except OSError as exc:  # sin conexión con ese servidor
        collector.found.notes.append(str(exc))
    finally:
        if channel is not None:
            try:
                channel.close()
            except Exception:  # noqa: BLE001 - con la conexión cortada, cerrar también puede fallar
                pass
    if files is not None:
        collector.found.notes += files.notes(remote.short_server(server))


def _content_queries(state: dict) -> list[dict]:
    if state.get("advanced"):
        return [clause.get("value", {}) for clause in state.get("clauses", ()) if clause.get("field") == "content" and clause.get("value", {}).get("text")]
    return [state["content"]] if state["content"].get("text") else []


@dataclass
class Found:
    paths: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)  # carpetas o comprimidos en los que no se pudo mirar
    cancelled: bool = False
    notes: list[str] = field(default_factory=list)  # lo que no se ha podido hacer como se pidió, para decirlo al terminar


class _Collector:
    def __init__(self, on_batch) -> None:
        self.on_batch = on_batch
        self.found = Found()
        self._pending: list[str] = []

    def add(self, path: str) -> None:
        self.found.paths.append(path)
        self._pending.append(path)
        if self.on_batch and len(self._pending) >= BATCH:
            self.flush()

    def flush(self) -> None:
        if self.on_batch and self._pending:
            self.on_batch(self._pending)
        self._pending = []


def is_remote_root(path: str) -> bool:
    return path.startswith(REMOTE_PREFIXES)


def run_search(state: dict, is_cancelled=None, on_batch=None, on_folder=None) -> Found:
    """`on_folder(carpeta)`: en cuál se está mirando, desde el hilo que busca y muy a menudo; quien lo enseñe decide cada cuánto."""
    search = prepare(state, is_cancelled)
    collector = _Collector(on_batch)
    roots = state.get("roots", [])
    local = {**state, "roots": [root for root in roots if not is_remote_root(root)]}
    servers = [root for root in roots if is_remote_root(root)]
    if local["roots"]:
        if on_folder:
            on_folder(local["roots"][0])  # hasta que `find` diga por dónde va
        if uses_command():
            _run_command(local, search, collector, is_cancelled, on_folder)
            items = _walk(local, is_cancelled, collector.found.denied, archives_only=True, on_folder=on_folder) if state.get("archives") else ()
        else:
            items = _walk(local, is_cancelled, collector.found.denied, on_folder=on_folder)
        for item in items:
            if is_cancelled and is_cancelled():
                break
            if search.matches(item):
                collector.add(item.path)
    if servers:
        collector.found.notes += remote_limits(state)
        for root in servers:
            if is_cancelled and is_cancelled():
                break
            _search_server(state, root, search, collector, is_cancelled, on_folder)
    collector.flush()
    collector.found.cancelled = bool(is_cancelled and is_cancelled())
    return collector.found


# ---------------------------------------------------------------- el comando de Linux
def uses_command() -> bool:
    return sys.platform != "win32" and shutil.which("find") is not None


@functools.lru_cache(maxsize=1)
def find_reports_folders() -> bool:
    """El `find` de GNU puede escribir cada carpeta en la que entra en otro archivo (`-fprint`), aparte de lo que encuentra. El de macOS no."""
    try:
        found = subprocess.run(["find", "--version"], capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return b"GNU" in found.stdout


def _glob_text(text: str) -> str:
    return re.sub(r"([\\\[\]*?])", r"\\\1", text)


def _glob_for(query: dict, word: str) -> str:
    if query.get("wildcards"):
        pattern = word.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    else:
        pattern = _glob_text(word)
    if query.get("partial", True):
        pattern = f"*{pattern.strip('*') if query.get('wildcards') else pattern}*"
    return pattern


def _name_tests(query: dict) -> list[str] | None:
    """None si `find` no sabe hacerlo: una expresión regular de Python o ignorar los diacríticos."""
    words = _words(query)
    if not words:
        return []
    if query.get("regex") or query.get("diacritics"):
        return None
    option = "-name" if query.get("case") else "-iname"
    tests = [token for word in words for token in ("-o", option, _glob_for(query, word))][1:]
    return ["(", *tests, ")"] if len(words) > 1 else tests


def _grep_wildcards(word: str) -> str:
    """En `grep -E` una barra invertida delante de algo que no es especial da un aviso: solo se escapa lo que lo necesita."""
    return re.sub(r"[\\.^$+()\[{|]", lambda match: "\\" + match.group(), word).replace("*", ".*").replace("?", ".")


def _documents_check() -> str:
    return tr("el texto de los documentos (Office, PDF)")


def _document_tests() -> list[str]:
    return [token for pattern in document_text.name_patterns() for token in ("-o", "-iname", pattern)][1:]


def _grep_tests(query: dict, server: "ServerTools | None" = None, documents: bool = False) -> list[str] | None:
    """`server`: lo que hay en el servidor en el que se va a ejecutar; si no, se ejecuta en este equipo. `documents`: los documentos de Office
    y los PDF no pasan por `grep`, que no ve su texto: se dejan pasar y los mira el programa después."""
    words = _words(query)
    if not words:
        return []
    if query.get("diacritics"):
        return None
    if server is not None and (not server.grep or (query.get("regex") and not server.perl_regex)):
        return None
    options = ["-q", "-s"]
    if not query.get("case"):
        options.append("-i")
    if not query.get("partial", True):
        options.append("-w")
    if query.get("regex"):
        options.append("-P")
        patterns = ["-e", "|".join(f"(?:{word})" for word in words)]
    elif query.get("wildcards"):
        options.append("-E")
        patterns = [token for word in words for token in ("-e", _grep_wildcards(word))]
    else:
        options.append("-F")
        patterns = [token for word in words for token in ("-e", word)]
    # Solo archivos normales, o enlaces a ellos: grep se quedaría esperando para siempre al leer una tubería o un dispositivo.
    # El `find` de macOS no tiene -xtype: un enlace se comprueba con `test -f`, que lo sigue.
    regular = ["-xtype", "f"] if server is not None or sys.platform != "darwin" else ["(", "-type", "f", "-o", "-type", "l", "-exec", "test", "-f", "{}", ";", ")"]
    grep = ["-exec", "grep", *options, *patterns, "--", "{}", ";"]
    if documents:
        return [*regular, "(", *_document_tests(), "-o", *grep, ")"]
    return [*regular, *grep]


def _date_tests(test: dict) -> list[str] | None:
    op = test.get("op", "ignore")
    if op == "ignore":
        return []
    if test.get("field") == "created":
        return None  # `find` de GNU no sabe leer la fecha de creación: con -newerBt termina con un error, sin buscar nada
    letter = {"modified": "m", "accessed": "a"}.get(test.get("field"), "m")
    if op == "within":
        minutes = max(0, int(test.get("amount", 0))) * PERIODS.get(test.get("unit"), PERIODS["days"])
        return [f"-{letter}min", f"-{minutes}"]
    first, second = _parse_date(test.get("first")), _parse_date(test.get("second"))
    low, high = min(first, second), max(first, second)
    option = f"-newer{letter}t"
    next_day = timedelta(days=1)
    return {"on": [option, first.isoformat(), "!", option, (first + next_day).isoformat()],
            "before": ["!", option, first.isoformat()],
            "after": [option, (first + next_day).isoformat()],
            "between": [option, low.isoformat(), "!", option, (high + next_day).isoformat()],
            "not_between": ["(", "!", option, low.isoformat(), "-o", option, (high + next_day).isoformat(), ")"]}.get(op)


def _size_tests(test: dict) -> list[str] | None:
    op = test.get("op", "ignore")
    if op == "ignore":
        return []
    first, second = _size_bytes(test, "first"), _size_bytes(test, "second")
    low, high = min(first, second), max(first, second)
    if op in ("around_25", "around_50"):
        share = 0.25 if op == "around_25" else 0.5
        low, high, op = round(first * (1 - share)), round(first * (1 + share)), "between"
    # -size +Nc significa «más de N bytes»: para que los límites cuenten hay que correrlos uno.
    return ["!", "-type", "d", *{"equals": ["-size", f"{first}c"], "smaller": ["-size", f"-{first}c"], "greater": ["-size", f"+{first}c"],
                                 "between": ["-size", f"+{max(low - 1, 0)}c", "-size", f"-{high + 1}c"] if low else ["-size", f"-{high + 1}c"],
                                 "not_between": ["(", "-size", f"-{low}c", "-o", "-size", f"+{high}c", ")"]}.get(op, [])]


def _kind_tests(test: dict) -> list[str]:
    kind = test.get("kind", "all")
    if kind == "files":
        return ["!", "-type", "d"]
    if kind == "folders":
        return ["-type", "d"]
    if kind == "type":
        group = CONTENT_TYPES.get(test.get("content_type"))
        if group is not None and group[1] is not None:
            options = [token for extension in sorted(group[1]) for token in ("-o", "-iname", f"*.{extension}")][1:]
            return ["!", "-type", "d", "(", *options, ")"]
    return []


def _clause_tests(clause: dict, server: "ServerTools | None" = None, documents: bool = False) -> list[str] | None:
    kind, value = clause.get("field"), clause.get("value", {})
    if kind == "content" and documents:
        tests = _grep_tests(value, server)
        if not tests:
            return tests
        # Los documentos pasan siempre, también si la regla es «no contiene»: el programa vuelve a comprobar todas las reglas con ellos.
        checked = ["!", "(", *tests, ")"] if clause.get("negate") else tests
        return ["(", "(", "!", "-type", "d", "(", *_document_tests(), ")", ")", "-o", "(", *checked, ")", ")"]
    tests = {"name": lambda: _name_tests(value), "content": lambda: _grep_tests(value, server), "kind": lambda: _kind_tests(value), "date": lambda: _date_tests(value),
             "size": lambda: _size_tests(value)}.get(kind, lambda: None)()
    if tests is None:
        return None
    return ["!", "(", *tests, ")"] if clause.get("negate") and tests else tests


@dataclass
class Command:
    argv: list[str]
    python_checks: list[str]  # lo que `find` no sabe hacer: lo comprueba el programa con lo que devuelve
    environment: dict = field(default_factory=dict)


def _exclude_tests(state: dict) -> list[str]:
    options: list[str] = []
    for raw in state.get("exclude", []):
        pattern = raw[:-2] if raw.endswith(("/*", "\\*")) else raw
        options += ["-o", "-path" if "/" in pattern else "-name", pattern]
    if state.get("exclude_hidden"):
        options += ["-o", "(", "-type", "d", "-name", ".*", ")"]
    return ["(", *options[1:], ")", "-prune", "-o"] if options else []


def build_command(state: dict, folders_to: str | None = None, server: "ServerTools | None" = None) -> Command:
    """`find` con todo lo que sabe hacer. Lo demás se apunta en `python_checks`. `folders_to`: el archivo en el que escribir cada carpeta en la
    que entra, para saber por dónde va; no se enseña, porque el que se copie en una terminal no lo necesita. `server`: para ejecutarlo en un
    servidor con el `find` de GNU, que escribe cada carpeta y cada resultado con sus datos en registros."""
    checks: list[str] = []
    tests: list[str] = []
    documents = bool(state.get("documents")) and _asks_for_text(state)
    if state.get("advanced"):
        joined: list[str] = []
        count = 0
        for clause in state.get("clauses", ()):
            part = _clause_tests(clause, server, documents)
            if part is None:
                # En una mezcla de Y y O no se puede quitar una parte sin cambiar el resultado: se comprueban todas después.
                checks = [tr("todas las reglas, porque alguna no se puede expresar con find")]
                joined = []
                break
            if not part:
                continue
            # `find` da prioridad a Y sobre O, y las reglas se leen de izquierda a derecha: lo que ya hay va entre paréntesis.
            if count > 1:
                joined = ["(", *joined, ")"]
            if joined and clause.get("join", "and") == "or":
                joined.append("-o")
            joined += ["(", *part, ")"]
            count += 1
        tests = joined
    else:
        steps = ((_kind_tests(state["kind"]), ""), (_name_tests(state["name"]), tr("el nombre (expresión regular o sin diacríticos)")),
                 (_date_tests(state["date"]), tr("la fecha de creación")),
                 (_size_tests(state["size"]), ""), (_grep_tests(state["content"], server, documents), tr("el texto, sin diacríticos")))
        for part, note in steps:
            if part is None:
                checks.append(note)
            else:
                tests += part
        if state["time"].get("op", "ignore") != "ignore":
            checks.append(tr("la hora"))
        if state.get("tag", {}).get("op", "ignore") != "ignore":
            checks.append(tr("la etiqueta"))
    if documents and (not checks or checks[0] != tr("todas las reglas, porque alguna no se puede expresar con find")) and \
            tr("el texto, sin diacríticos") not in checks:
        checks.append(_documents_check())
    if state.get("archives"):
        checks.append(tr("lo que hay dentro de los comprimidos"))
    roots = state.get("roots", []) or ["."]
    depth = ["-mindepth", "1"] + ([] if state.get("subfolders", True) else ["-maxdepth", "1"])
    action = ["-printf", _SERVER_RECORD] if server is not None else ["-print0"]
    print_part = ["(", *tests, ")", *action] if tests else action
    if server is not None and state.get("subfolders", True):
        print_part = ["(", "-type", "d", "-printf", _SERVER_FOLDER, "-false", ")", "-o", *print_part]
    elif folders_to and state.get("subfolders", True):
        # Se escribe y no cuenta: «-false» hace que siga, y que la carpeta se compruebe como cualquier otro elemento.
        print_part = ["(", "-type", "d", "-fprint", folders_to, "-false", ")", "-o", *print_part]
    environment = {"LC_ALL": "C.UTF-8"} if state["content"].get("utf8") and state["content"].get("text") else {}
    # -H: sin él, una carpeta que es un enlace simbólico no se recorre y no se encontraría nada dentro de ella.
    return Command(["find", "-H", *roots, *depth, *_exclude_tests(state), *print_part], checks, environment)


_BARE = {"(": r"\(", ")": r"\)", "!": r"\!", ";": r"\;"}


def describe_command(command: Command) -> str:
    """El texto que se enseña: se puede pegar en una terminal y hace lo mismo."""
    words = [_BARE.get(word, shlex.quote(word)) for word in command.argv]
    prefix = "".join(f"{key}={value} " for key, value in command.environment.items())
    text = prefix + " ".join(words)
    if command.python_checks:
        text += "\n# " + tr("Después, el programa comprueba: {checks}", checks=", ".join(check for check in command.python_checks if check))
    return text


def _run_command(state: dict, search: Search, collector: _Collector, is_cancelled, on_folder=None) -> None:
    folders = None
    if on_folder and state.get("subfolders", True) and find_reports_folders():
        reader, writer = os.pipe()
        folders = os.fdopen(reader, "rb", buffering=0)
    try:
        command = build_command(state, f"/dev/fd/{writer}" if folders else None)
        # En su propio grupo: al cancelar hay que parar también el grep que esté leyendo un archivo.
        process = subprocess.Popen(command.argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                   env={**os.environ, **command.environment}, start_new_session=True, pass_fds=(writer,) if folders else ())
    except BaseException:
        if folders:
            folders.close()
        raise
    finally:
        if folders:
            os.close(writer)  # solo lo tiene abierto `find`: al terminar, la lectura acaba
    only_checks = _residual_state(state, command)
    residual = prepare(only_checks, is_cancelled) if only_checks is not None else None
    tail = errors = folder_tail = b""
    streams = {process.stdout, process.stderr} | ({folders} if folders else set())
    try:
        while streams:
            if is_cancelled and is_cancelled():
                return
            # Con una espera limitada: `find` puede pasar mucho tiempo sin escribir nada, y cancelar debe notarse enseguida.
            for stream in select.select(list(streams), [], [], _POLL_SECONDS)[0]:
                chunk = os.read(stream.fileno(), 65536)
                if not chunk:
                    streams.discard(stream)
                elif stream is process.stderr:
                    errors += chunk
                elif stream is folders:
                    lines = (folder_tail + chunk).split(b"\n")
                    folder_tail = lines.pop()
                    if lines:
                        on_folder(os.fsdecode(lines[-1]))
                else:
                    parts = (tail + chunk).split(b"\0")
                    tail = parts.pop()
                    for raw in parts:
                        path = os.fsdecode(raw)
                        if residual is None:
                            collector.add(path)
                            continue
                        item = item_from_path(path)
                        if item is not None and residual.matches(item):
                            collector.add(path)
                    if on_folder and not folders and parts:
                        on_folder(os.path.dirname(os.fsdecode(parts[-1])))  # sin `-fprint`, al menos la carpeta de lo último encontrado
    finally:
        if streams:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass  # ya había terminado
        process.stdout.close()
        process.stderr.close()
        if folders:
            folders.close()
        process.wait()
    _report_find_errors(errors, process.returncode, collector.found)


def _report_find_errors(errors: bytes, status: int, found: Found) -> None:
    """Lo que no pudo leer se anota. Si `find` falla por otra cosa y no da nada, es un error: decir «0 resultados» sería mentira."""
    other = []
    for line in os.fsdecode(errors).splitlines():
        match = _FIND_DENIED.match(line)
        if match:
            found.denied.append(match.group(1) or match.group(2))
        elif line.strip():
            other.append(line)
    if other and status and not found.paths:
        raise OSError(other[0])


def _residual_state(state: dict, command: Command, server: "ServerTools | None" = None) -> dict | None:
    """Lo pedido, solo con lo que `find` no ha podido comprobar. None si no queda nada."""
    pending = [check for check in command.python_checks if check != tr("lo que hay dentro de los comprimidos")]
    if not pending:
        return None
    if state.get("advanced"):
        # Si solo faltan los documentos, lo demás ya lo ha decidido `find`: las reglas se vuelven a comprobar solo con ellos.
        return {**state, "documents_rest": True} if pending == [_documents_check()] else state
    blank = default_state()
    if _grep_tests(state["content"], server) is None:
        content = state["content"]
    elif _documents_check() in command.python_checks:
        content = {**state["content"], "documents_only": True}  # lo demás ya lo ha mirado `grep`
    else:
        content = blank["content"]
    residual = {**state, "kind": blank["kind"], "size": blank["size"], "content": content}
    if _name_tests(state["name"]) is not None:
        residual["name"] = blank["name"]
    if _date_tests(state["date"]) is not None:
        residual["date"] = blank["date"]
    return residual

