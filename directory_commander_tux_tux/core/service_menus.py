"""Opciones de otros programas para el menú de clic derecho en Linux: los menús de servicio de KDE.

Son archivos `.desktop` en `kio/servicemenus` (o en `kservices5/ServiceMenus`, donde los ponen los programas más antiguos)
de las carpetas de datos del escritorio. Dicen para qué tipos de archivo valen y qué orden ejecutar. Sin Qt, para poder
probarlo sin interfaz: el tipo de cada archivo lo averigua quien llama."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .i18n import N_, current_language, tr
from .windows_shell import ShellItem

SUBFOLDERS = ("kio/servicemenus", "kservices6/ServiceMenus", "kservices5/ServiceMenus")
PLUGIN_TYPE = "KonqPopupMenu/Plugin"
ACTIONS_LABEL = N_("Acciones")
ACTIONS_KEY = "@acciones"
# Condiciones que haría falta preguntar a otros programas por D-Bus: esas opciones no se muestran.
_UNSUPPORTED_KEYS = ("X-KDE-ShowIfRunning", "X-KDE-ShowIfDBusCall")


@dataclass
class ServiceAction:
    key: str  # archivo/acción: no cambia con el idioma ni con lo seleccionado
    label: str
    icon: str
    exec_line: str
    program: str
    mimes: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    counts: set[int] | None = None  # cuántos elementos seleccionados admite; None, cualquiera
    minimum: int = 1
    maximum: int | None = None
    submenu: str = ""
    top_level: bool = False
    desktop_file: str = ""


def data_dirs(environ=os.environ) -> list[str]:
    home = environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    others = [d for d in (environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    return list(dict.fromkeys([home] + others))


def read_desktop(path: str) -> dict[str, dict[str, str]]:
    """Grupos y claves de un archivo `.desktop`, sin interpretar los valores."""
    groups: dict[str, dict[str, str]] = {}
    current = None
    with open(path, encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                current = groups.setdefault(line[1:-1], {})
            elif current is not None and "=" in line:
                key, value = line.split("=", 1)
                current.setdefault(key.strip(), value.strip())
    return groups


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\", ";": ";"}.get(m.group(1), "\\" + m.group(1)), value)


def _list(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"(?<!\\)[;,]", value or "") if item.strip()]


def languages(environ=os.environ) -> list[str]:
    """Las variantes de idioma con que buscar `Name[…]`, de la más concreta a la más general."""
    wanted = [current_language()]
    for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        wanted += (environ.get(name) or "").split(":")
    result: list[str] = []
    for code in wanted:
        code = code.split(".")[0].split("@")[0]
        if not code or code in ("C", "POSIX"):
            continue
        for variant in (code, code.split("_")[0]):
            if variant not in result:
                result.append(variant)
    return result


def _localized(group: dict[str, str], key: str, langs: list[str]) -> str:
    for code in langs:
        if f"{key}[{code}]" in group:
            return _unescape(group[f"{key}[{code}]"])
    return _unescape(group.get(key, ""))


def _number(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _found(program: str, which) -> bool:
    return bool(program) and (os.access(program, os.X_OK) if os.path.isabs(program) else bool(which(program)))


def split_exec(exec_line: str) -> list[str]:
    """Las palabras de un `Exec`, que KDE separa como un shell: con comillas dobles o simples. Vacío si está mal cerrado."""
    try:
        return shlex.split(_unescape(exec_line))
    except ValueError:
        return []


def load(environ=os.environ, which=shutil.which) -> list[ServiceAction]:
    """Todas las opciones instaladas que se pueden ejecutar. Un archivo de la carpeta personal sustituye al del sistema con su nombre."""
    langs = languages(environ)
    seen: set[str] = set()
    actions: list[ServiceAction] = []
    for base in data_dirs(environ):
        for sub in SUBFOLDERS:
            folder = os.path.join(base, sub)
            try:
                names = sorted(os.listdir(folder))
            except OSError:
                continue
            for name in names:
                if not name.endswith(".desktop") or name in seen:
                    continue
                seen.add(name)
                try:
                    actions += _actions_of(os.path.join(folder, name), name, langs, which)
                except (OSError, UnicodeError):
                    continue
    return actions


def _actions_of(path: str, name: str, langs: list[str], which) -> list[ServiceAction]:
    groups = read_desktop(path)
    entry = groups.get("Desktop Entry", {})
    if entry.get("Hidden", "").lower() == "true" or any(key in entry for key in _UNSUPPORTED_KEYS):
        return []
    protocols = _list(entry.get("X-KDE-Protocols") or entry.get("X-KDE-Protocol", ""))
    if protocols and "file" not in protocols:
        return []  # solo para carpetas de red o de otros servicios
    if entry.get("TryExec") and not _found(_unescape(entry["TryExec"]), which):
        return []
    service_types = _list(entry.get("X-KDE-ServiceTypes") or entry.get("ServiceTypes", ""))
    mimes = _list(entry.get("MimeType", "")) + [kind for kind in service_types if kind != PLUGIN_TYPE]
    excluded = _list(entry.get("X-KDE-ExcludeServiceTypes") or entry.get("ExcludeServiceTypes", ""))
    required = {n for n in (_number(v) for v in _list(entry.get("X-KDE-RequiredNumberOfUrls", ""))) if n is not None}
    result = []
    for action_id in _list(entry.get("Actions", "")):
        group = groups.get(f"Desktop Action {action_id}")
        if not group or group.get("NoDisplay", "").lower() == "true":
            continue
        exec_line = group.get("Exec", "")
        words = split_exec(exec_line)
        if not words or (group.get("TryExec") and not _found(_unescape(group["TryExec"]), which)) or not _found(words[0], which):
            continue
        label = _localized(group, "Name", langs)
        if not label:
            continue
        result.append(ServiceAction(
            key=f"{name}/{action_id}", label=label, icon=group.get("Icon", ""), exec_line=exec_line,
            program=os.path.basename(words[0]), mimes=mimes, excluded=excluded, counts=required or None,
            minimum=_number(entry.get("X-KDE-MinNumberOfUrls")) or 1, maximum=_number(entry.get("X-KDE-MaxNumberOfUrls")),
            submenu=_localized(entry, "X-KDE-Submenu", langs), top_level=entry.get("X-KDE-Priority", "") == "TopLevel",
            desktop_file=path))
    return result


def _matches(pattern: str, kinds: set[str], is_dir: bool) -> bool:
    if pattern == "all/all":
        return True
    if pattern == "all/allfiles":
        return not is_dir
    if pattern.endswith("/*"):
        return any(kind.startswith(pattern[:-1]) for kind in kinds)
    return pattern in kinds


def applies(action: ServiceAction, selection: list[tuple[set[str], bool]]) -> bool:
    """`selection`: de cada elemento, su tipo con todos de los que deriva, y si es una carpeta."""
    count = len(selection)
    if not count or (action.counts and count not in action.counts) or count < action.minimum \
            or (action.maximum is not None and count > action.maximum):
        return False
    return all(any(_matches(p, kinds, is_dir) for p in action.mimes) and not any(_matches(p, kinds, is_dir) for p in action.excluded)
               for kinds, is_dir in selection)


def command_lines(action: ServiceAction, paths: list[str]) -> list[list[str]]:
    """Las órdenes que hay que lanzar. `%f` y `%u` llevan un solo archivo: con varios, se lanza una vez por cada uno.
    Cada código se sustituye ya entre las comillas que le tocan, como hace KDE; si quedan redirecciones o tuberías, va por `sh -c`."""
    codes = set(re.findall(r"%[fFuUdDnN]", action.exec_line))
    single = bool(codes & {"%f", "%u", "%d", "%n"}) and not codes & {"%F", "%U", "%D", "%N"}
    groups = [[path] for path in paths] if single else [paths]
    return [_command(expand(action, group)) for group in groups]


def expand(action: ServiceAction, paths: list[str]) -> str:
    """El `Exec` con los códigos sustituidos, escrito para un shell: cada valor va protegido según esté fuera de comillas,
    entre dobles o entre simples."""
    uris = [Path(path).as_uri() for path in paths]
    values = {"F": paths, "U": uris, "D": [os.path.dirname(p) for p in paths], "N": [os.path.basename(p) for p in paths],
              "f": paths[:1], "u": uris[:1], "d": [os.path.dirname(p) for p in paths[:1]], "n": [os.path.basename(p) for p in paths[:1]],
              "c": [action.label], "k": [action.desktop_file], "i": ["--icon", action.icon] if action.icon else []}
    text = _unescape(action.exec_line)
    result, quote, index = [], "", 0
    while index < len(text):
        char = text[index]
        if char == "%" and index + 1 < len(text):
            code = text[index + 1]
            index += 2
            if code == "%":
                result.append("%")
            elif code in values:
                result.append(" ".join(_protect(value, quote) for value in values[code]))
            continue  # los demás códigos, como %v o %m, se quitan
        if char == "\\" and quote != "'" and index + 1 < len(text):
            result.append(text[index:index + 2])
            index += 2
            continue
        if char in "'\"" and quote in ("", char):
            quote = "" if quote else char
        result.append(char)
        index += 1
    return "".join(result)


def _protect(value: str, quote: str) -> str:
    if quote == "'":
        return value.replace("'", "'\\''")
    if quote == '"':
        return re.sub(r'([\\"$`])', r"\\\1", value)
    return shlex.quote(value)


def _command(line: str) -> list[str]:
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return []
    if any(token and set(token) <= set("();<>|&") for token in tokens):
        return ["sh", "-c", line]
    return shlex.split(line)


class ServiceMenu:
    """Las opciones que valen para unos archivos, con la misma forma que el menú de Windows: así se colocan igual.
    Las que no tienen prioridad van en el submenú «Acciones», y las que lo piden, en su propio submenú, como en KDE."""

    def __init__(self, actions: list[ServiceAction], paths: list[str], hidden_keys=(), launch=None) -> None:
        self.paths = paths
        self._launch = launch or _launch
        self._commands: dict[int, ServiceAction] = {}
        self._menus: dict[int, list[ShellItem]] = {}
        shown = [a for a in actions if a.key not in hidden_keys]
        top = self._grouped([a for a in shown if a.top_level])
        rest = self._grouped([a for a in shown if not a.top_level])
        if rest:
            top.append(self._submenu(tr(ACTIONS_LABEL), rest, ACTIONS_KEY))
        self._items = top

    def _grouped(self, actions: list[ServiceAction]) -> list[ShellItem]:
        items: list[ShellItem] = []
        submenus: dict[str, list[ShellItem]] = {}
        for action in sorted(actions, key=lambda a: (a.submenu.casefold(), a.label.casefold())):
            command = len(self._commands) + 1
            self._commands[command] = action
            item = ShellItem(label=action.label, command=command, verb=action.key, program=action.program, icon=action.icon)
            if action.submenu:
                if action.submenu not in submenus:
                    submenus[action.submenu] = []
                    items.append(self._submenu(action.submenu, submenus[action.submenu], "@submenu/" + action.submenu))
                submenus[action.submenu].append(item)
            else:
                items.append(item)
        return items

    def _submenu(self, label: str, children: list[ShellItem], verb: str) -> ShellItem:
        handle = len(self._menus) + 1
        self._menus[handle] = children
        return ShellItem(label=label, submenu=handle, verb=verb)

    @property
    def is_open(self) -> bool:
        return True

    def items(self) -> list[ShellItem]:
        return list(self._items)

    def read_menu(self, handle: int) -> list[ShellItem]:
        return list(self._menus.get(handle, []))

    def prepare_submenu(self, _handle: int, _position: int = 0) -> None:
        pass

    def invoke(self, command: int) -> bool:
        action = self._commands.get(command)
        if action is None:
            return False
        for argv in command_lines(action, self.paths):
            if argv:
                self._launch(argv, os.path.dirname(self.paths[0]) if self.paths else None)
        return True

    def close(self) -> None:
        pass


def _launch(argv: list[str], cwd: str | None) -> None:
    subprocess.Popen(argv, cwd=cwd if cwd and os.path.isdir(cwd) else None, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def installed() -> list[ServiceAction]:
    """Las del escritorio de verdad. Aparte de `load` para que las pruebas lo puedan sustituir."""
    return load()


def menu_for(paths: list[str], selection: list[tuple[set[str], bool]], hidden_keys=(), actions=None) -> ServiceMenu | None:
    available = [a for a in (installed() if actions is None else actions) if applies(a, selection)]
    return ServiceMenu(available, paths, hidden_keys) if available else None
