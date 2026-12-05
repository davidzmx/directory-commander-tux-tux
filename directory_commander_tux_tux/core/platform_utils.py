"""Diferencias entre Windows, KDE, GNOME y otros escritorios Linux."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from .i18n import tr


def desktop() -> str:
    if sys.platform == "win32":
        return "windows"
    current = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    if "KDE" in current:
        return "kde"
    if "GNOME" in current or "UNITY" in current or "CINNAMON" in current or "BUDGIE" in current:
        return "gnome"
    return "other"


# Los argumentos con los que cada programa de terminal abre una carpeta. El orden es el de la búsqueda automática, tras los del escritorio.
TERMINAL_PROGRAMS = {
    "konsole": ["--workdir", "{path}"],
    "kgx": ["--working-directory={path}"],
    "gnome-terminal": ["--working-directory={path}"],
    "ptyxis": ["--working-directory={path}"],
    "xfce4-terminal": ["--working-directory={path}"],
    "mate-terminal": ["--working-directory={path}"],
    "qterminal": ["--workdir", "{path}"],
    "lxterminal": ["--working-directory={path}"],
    "terminator": ["--working-directory={path}"],
    "tilix": ["--working-directory={path}"],
    "kitty": ["--directory", "{path}"],
    "alacritty": ["--working-directory", "{path}"],
    "wezterm": ["start", "--cwd", "{path}"],
    "foot": ["--working-directory={path}"],
    "ghostty": ["--working-directory={path}"],
    "xterm": [],  # sin argumento para la carpeta: la toma del directorio en que se arranca
}
_DESKTOP_TERMINALS = {"kde": ["konsole"], "gnome": ["kgx", "gnome-terminal", "ptyxis"], "other": []}
CUSTOM_TERMINAL = "custom"
# Debian y sus derivados guardan aquí la terminal predeterminada del sistema; «manual» quiere decir que alguien la eligió.
_DEBIAN_ALTERNATIVE = "/var/lib/dpkg/alternatives/x-terminal-emulator"
_DEBIAN_LINK = "/etc/alternatives/x-terminal-emulator"


def installed_terminals(which=shutil.which) -> list[str]:
    """Los programas de terminal conocidos que hay en este equipo, para elegir uno en las preferencias."""
    return [program for program in TERMINAL_PROGRAMS if which(program)]


def _debian_chosen_terminal(which=shutil.which) -> str | None:
    """El programa que se eligió a mano como terminal del sistema con update-alternatives, si es uno de los conocidos."""
    try:
        with open(_DEBIAN_ALTERNATIVE, encoding="utf-8") as alternative:
            if alternative.readline().strip() != "manual":
                return None
    except (OSError, UnicodeDecodeError):
        return None
    program = os.path.basename(os.path.realpath(_DEBIAN_LINK)).removesuffix(".wrapper")
    return program if program in TERMINAL_PROGRAMS and which(program) else None


def _with_path(program: str, path: str) -> list[str]:
    return [program] + [arg.replace("{path}", path) for arg in TERMINAL_PROGRAMS[program]]


def custom_terminal_command(command: str, path: str) -> list[str]:
    """Una orden escrita en las preferencias: `{path}` es la carpeta. Sin él, el programa la toma del directorio en que se arranca."""
    try:
        args = shlex.split(command)
    except ValueError as exc:
        raise OSError(tr("La orden de la terminal no es válida: {exc}", exc=exc)) from exc
    if not args:
        raise OSError(tr("Falta la orden de la terminal"))
    return [arg.replace("{path}", path) for arg in args]


def terminal_command(path: str, which=shutil.which, env_desktop: str | None = None, choice: str = "", custom: str = "") -> list[str] | None:
    """Terminal para abrir `path`, o None si no hay ninguno instalado. `choice` es el programa elegido en las preferencias,
    o CUSTOM_TERMINAL para la orden `custom`; uno que ya no esté instalado cuenta como «Automático»."""
    current = env_desktop or desktop()
    if current == "windows":
        if which("wt.exe"):
            return ["wt.exe", "-d", path]
        return ["cmd.exe"]  # open_terminal ya lo arranca con cwd=path
    if choice == CUSTOM_TERMINAL and custom.strip():
        return custom_terminal_command(custom, path)
    if choice in TERMINAL_PROGRAMS and which(choice):
        return _with_path(choice, path)
    program = automatic_terminal(which, current)
    return _with_path(program, path) if program else None


def automatic_terminal(which=shutil.which, env_desktop: str | None = None) -> str | None:
    """La que se usa con «Automático»: la elegida en Debian con update-alternatives, la del escritorio o la primera instalada."""
    chosen = _debian_chosen_terminal(which)
    if chosen:
        return chosen
    for program in _DESKTOP_TERMINALS.get(env_desktop or desktop(), []) + list(TERMINAL_PROGRAMS):
        if which(program):
            return program
    return None


def open_terminal(path: str, shell=None, choice: str = "", custom: str = "") -> None:
    """En Windows, `shell` es el intérprete elegido en las preferencias. En Linux manda el programa de terminal elegido,
    `choice` y `custom`, o el del escritorio."""
    if shell is not None and sys.platform == "win32":
        subprocess.Popen(shell.argv, cwd=path, env={**os.environ, **shell.env}, creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    command = terminal_command(path, choice=choice, custom=custom)
    if command is None:
        raise OSError(tr("No se encontró ningún programa de terminal instalado"))
    flags = subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
    subprocess.Popen(command, cwd=path, creationflags=flags, start_new_session=sys.platform != "win32")


def run_program(args: list[str], cwd: str) -> None:
    """Lanza un programa sin usar un shell: los argumentos llegan tal cual."""
    subprocess.Popen(args, cwd=cwd if os.path.isdir(cwd) else None, start_new_session=sys.platform != "win32")


def set_dark_title_bar(window_id: int, dark: bool) -> None:
    """Pide a Windows una barra de título clara u oscura. En Linux la decide el escritorio."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    immersive_dark_mode = 20
    value = wintypes.BOOL(dark)
    try:
        ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(window_id), immersive_dark_mode,
                                                   ctypes.byref(value), ctypes.sizeof(value))
    except OSError:
        pass  # es solo estético: sin DWM la ventana sigue funcionando


def home_dir() -> str:
    return os.path.expanduser("~")


def root_of(path: str) -> str:
    drive, _ = os.path.splitdrive(os.path.abspath(path))
    return drive + os.sep if drive else os.sep
