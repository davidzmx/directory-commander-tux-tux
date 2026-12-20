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

from . import archive
from .archive import REMOTE_PREFIXES
from .i18n import tr
from . import listing
from .listing import CONTENT_TYPES, _is_hidden, _windows_attrs

UNITS = {"bytes": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}
PERIODS = {"minutes": 1, "hours": 60, "days": 60 * 24, "weeks": 60 * 24 * 7, "months": 60 * 24 * 30, "years": 60 * 24 * 365}
DATE_FIELDS = ("modified", "created", "accessed")
ATTRIBUTES = ("hidden", "readonly", "system", "archive")
DEFAULT_COLLECTION = tr("Resultados de la Búsqueda")
BATCH = 200
_CHUNK = 1024 * 1024
_OVERLAP = 4096
_MAX_MEMBER_TEXT = 256 * 1024 * 1024
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_POLL_SECONDS = 0.1
# El de GNU pone la ruta entre comillas; el de macOS (BSD), sin ellas. Lo que va detrás, el motivo, no lleva dos puntos.
_FIND_DENIED = re.compile(r"^find: (?:[‘'`\"](.+)[’'`\"]|(/.+)): [^:]+$")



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
        "roots": [], "follow": True, "subfolders": True, "archives": False, "quiet": True,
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


def _content_matches(item: "Item", query: dict, matcher, is_cancelled) -> bool:
    if item.is_dir:
        return False
    try:
        if item.in_archive:
            data = archive.read_member(item.path, _MAX_MEMBER_TEXT)
            if data is None:
                return False
            encoding, skip = _encoding(data[:4], query)
            return bool(matcher(data[skip:].decode(encoding, "replace")))
        if not os.path.isfile(item.path):
            return False  # abrir una tubería o un dispositivo se quedaría esperando para siempre
        with open(item.path, "rb") as handle:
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

    def clause_matches(self, clause: dict, item: Item) -> bool:
        kind = clause.get("field")
        matched = True
        if kind == "name":
            matched = bool(clause["matcher"](item.name)) if clause.get("matcher") else True
        elif kind == "content":
            matched = _content_matches(item, clause.get("value", {}), clause["matcher"], self.is_cancelled) if clause.get("matcher") else True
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
        return matched != bool(clause.get("negate"))

    def matches(self, item: Item) -> bool:
        """Lo que cuesta poco primero: leer el contenido solo cuando todo lo demás ya coincide."""
        state = self.state
        if state.get("advanced"):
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
        if self.content_matcher and not _content_matches(item, state["content"], self.content_matcher, self.is_cancelled):
            return False
        return True


def prepare(state: dict, is_cancelled=None) -> Search:
    search = Search(state, is_cancelled=is_cancelled)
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
    """Lo pedido que en un servidor no se hace igual que en este equipo."""
    notes = []
    if _asks_for_text(state):
        notes.append(tr("En un servidor no se busca el texto dentro de los archivos: habría que descargarlos. Ahí no se encuentra nada que lo pida"))
    if state.get("archives"):
        notes.append(tr("En un servidor no se mira dentro de los comprimidos"))
    if _asks_for_creation(state):
        notes.append(tr("Un servidor no da la fecha de creación: se usa la de modificación"))
    return notes


def _walk_server(state: dict, root: str, is_cancelled, denied: list[str], on_folder=None):
    """Como `_walk`, pidiendo cada carpeta al servidor con un canal propio, para no hacer esperar al panel que lo muestra. Da (elemento, Entry).
    No entra en los enlaces a carpetas: podrían llevar a una de más arriba y no acabar nunca."""
    from . import remote

    connection = remote.connection_for(root)
    channel = connection.new_sftp()
    excludes = state.get("exclude", [])
    try:
        pending = [remote.normalize(root)]
        while pending:
            if is_cancelled and is_cancelled():
                return
            folder = pending.pop()
            if on_folder:
                on_folder(folder)
            try:
                found = channel.listdir_attr(remote.inner_of(folder))
            except OSError as exc:
                if isinstance(exc, TimeoutError) or not connection.alive:
                    raise remote.ConnectionLost(connection.server) from exc
                denied.append(folder)
                continue
            except Exception as exc:  # paramiko avisa de un canal cerrado con su propia excepción
                raise remote.ConnectionLost(connection.server) from exc
            for attrs in found:
                if is_cancelled and is_cancelled():
                    return
                try:
                    entry = remote._entry(channel, folder, attrs)
                except OSError:
                    continue
                if is_excluded(remote.inner_of(entry.path), entry.name, excludes, "/"):
                    continue
                mode = attrs.st_mode or 0
                accessed = float(getattr(attrs, "st_atime", 0) or entry.mtime)
                item = Item(entry.path, entry.name, entry.is_dir, entry.size, entry.mtime, entry.mtime, accessed,
                            "-" if mode & stat.S_IWUSR else "r", entry.hidden)
                if entry.is_dir:
                    if state.get("exclude_hidden") and entry.hidden:
                        continue
                    if state.get("subfolders", True) and not entry.is_link:
                        pending.append(entry.path)
                yield item, entry
    finally:
        try:
            channel.close()
        except Exception:  # noqa: BLE001 - con la conexión cortada, cerrar también puede fallar
            pass


def _search_server(state: dict, root: str, search: "Search", collector: "_Collector", is_cancelled, on_folder) -> None:
    """Lo que encuentra se guarda con sus datos: al mostrar los resultados no hay que volver a preguntar al servidor por cada uno."""
    from . import remote

    try:
        for item, entry in _walk_server(state, root, is_cancelled, collector.found.denied, on_folder):
            if is_cancelled and is_cancelled():
                break
            if search.matches(item):
                listing.remember_remote_entry(entry)
                collector.add(item.path)
    except remote.ConnectionLost as exc:
        collector.found.notes.append(tr("Se cortó la conexión con {server}: se muestra lo encontrado hasta entonces", server=remote.short_server(exc.server)))
    except OSError as exc:  # sin conexión con ese servidor
        collector.found.notes.append(str(exc))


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


def _grep_tests(query: dict) -> list[str] | None:
    words = _words(query)
    if not words:
        return []
    if query.get("diacritics"):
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
    regular = ["-xtype", "f"] if sys.platform != "darwin" else ["(", "-type", "f", "-o", "-type", "l", "-exec", "test", "-f", "{}", ";", ")"]
    return [*regular, "-exec", "grep", *options, *patterns, "--", "{}", ";"]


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


def _clause_tests(clause: dict) -> list[str] | None:
    kind, value = clause.get("field"), clause.get("value", {})
    tests = {"name": lambda: _name_tests(value), "content": lambda: _grep_tests(value), "kind": lambda: _kind_tests(value), "date": lambda: _date_tests(value),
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


def build_command(state: dict, folders_to: str | None = None) -> Command:
    """`find` con todo lo que sabe hacer. Lo demás se apunta en `python_checks`. `folders_to`: el archivo en el que escribir cada carpeta en la
    que entra, para saber por dónde va; no se enseña, porque el que se copie en una terminal no lo necesita."""
    checks: list[str] = []
    tests: list[str] = []
    if state.get("advanced"):
        joined: list[str] = []
        count = 0
        for clause in state.get("clauses", ()):
            part = _clause_tests(clause)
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
                 (_size_tests(state["size"]), ""), (_grep_tests(state["content"]), tr("el texto, sin diacríticos")))
        for part, note in steps:
            if part is None:
                checks.append(note)
            else:
                tests += part
        if state["time"].get("op", "ignore") != "ignore":
            checks.append(tr("la hora"))
    if state.get("archives"):
        checks.append(tr("lo que hay dentro de los comprimidos"))
    roots = state.get("roots", []) or ["."]
    depth = ["-mindepth", "1"] + ([] if state.get("subfolders", True) else ["-maxdepth", "1"])
    print_part = ["(", *tests, ")", "-print0"] if tests else ["-print0"]
    if folders_to and state.get("subfolders", True):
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


def _residual_state(state: dict, command: Command) -> dict | None:
    """Lo pedido, solo con lo que `find` no ha podido comprobar. None si no queda nada."""
    if not [check for check in command.python_checks if check != tr("lo que hay dentro de los comprimidos")]:
        return None
    if state.get("advanced"):
        return state
    blank = default_state()
    residual = {**state, "kind": blank["kind"], "size": blank["size"], "content": state["content"] if state["content"].get("diacritics") else blank["content"]}
    if _name_tests(state["name"]) is not None:
        residual["name"] = blank["name"]
    if _date_tests(state["date"]) is not None:
        residual["date"] = blank["date"]
    return residual

