"""Las opciones propias de los menús de clic derecho llevan icono, como las de otros programas."""
import os
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMenu

sys.path.insert(0, os.path.dirname(__file__))
from test_separate_sort import app, tree, wait_until, window  # noqa: E402,F401  (mismas carpetas de prueba)

# Las que no llevan icono a propósito: las que se marcan (la marca ocupa su sitio) y los algoritmos de hash, que son nombres.
UNMARKED = {"md5", "sha1", "sha256", "sha512", "blake2b"}


def without_icon(menu: QMenu, prefix: str = "") -> list[str]:
    missing = []
    for action in menu.actions():
        if action.isSeparator() or not action.text() or action.isCheckable():
            continue
        name = prefix + action.text().replace("&", "")
        if action.icon().isNull() and action.text() not in UNMARKED:
            missing.append(name)
        if action.menu() is not None and action.menu() is not menu:
            missing += without_icon(action.menu(), name + " > ")
    return missing


def test_folder_menu_has_icons(window):
    assert without_icon(window.build_folder_menu(window.source)) == []


def test_file_menus_have_icons(window, tree):
    left, _right = tree
    names = ("x.mp3", "x.png", "x.zip", "x.mp4", "x.txt")
    for name in names:
        (left / name).write_bytes(b"0")
    view = window.source
    view.refresh()
    assert wait_until(lambda: all(view.model.row_of(os.path.join(view.path, name)) >= 0 for name in names))
    for name in names + ("carpeta_a",):
        view.select_paths([os.path.join(view.path, name)])
        assert without_icon(window.build_file_menu(view)) == [], name


def test_open_with_from_windows_keeps_the_program_icon(app):
    from directory_commander_tux_tux.core.windows_shell import ShellItem
    from directory_commander_tux_tux.ui.icons import themed
    from directory_commander_tux_tux.ui.shell_menu import add_shell_items

    class Shell:
        def items(self):
            return [ShellItem(label="A&brir con", verb="openas", submenu=60, command=8)]

    menu = QMenu()
    place = menu.addAction(themed("openwith"), "Abrir con")
    add_shell_items(menu, Shell(), open_with_place=place)
    assert [a.text() for a in menu.actions()] == ["A&brir con"]
    assert not menu.actions()[0].icon().isNull()
