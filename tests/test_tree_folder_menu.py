"""El clic derecho en una carpeta del árbol: el mismo menú que esa carpeta tiene en la lista, sin abrirla."""
import os

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QTreeWidgetItem

from directory_commander_tux_tux.core import folder_colors
from directory_commander_tux_tux.ui.folder_tree import PATH_ROLE
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures


def texts(menu):
    return [action.text() for action in menu.actions() if not action.isSeparator()]


def test_the_tree_offers_the_folder_menu_of_the_list(window, tree):  # noqa: F811
    left, _right = tree
    view = window.source
    sub = os.path.normpath(str(left / "subcarpeta"))
    menu = window.build_tree_folder_menu(view, sub)
    shown = texts(menu)
    for wanted in ("Abrir", "Abrir en una pestaña nueva", "Copiar", "Cortar", "Renombrar", "Enviar a la papelera",
                   "Copiar ruta de la carpeta", "Color de esta carpeta", "Propiedades"):
        assert wanted in shown, wanted
    assert "Duplicar aquí" not in shown  # duplicaría en la carpeta del panel
    separators = [action.isSeparator() for action in menu.actions()]
    assert not separators[0] and not separators[-1] and not any(a and b for a, b in zip(separators, separators[1:]))


def test_its_commands_act_on_that_folder_and_not_on_the_panel_selection(window, tree):  # noqa: F811
    left, _right = tree
    view = window.source
    sub = os.path.normpath(str(left / "subcarpeta"))
    view.select_paths([])
    before = view.selected_paths()
    from directory_commander_tux_tux.core.listing import entry_from_path

    with view.acting_on([entry_from_path(sub)]):
        assert view.selected_paths() == [sub]
        menu = window.build_tree_folder_menu(view, sub)
        next(action for action in menu.actions() if action.text() == "Copiar ruta de la carpeta").trigger()
        colors = next(action.menu() for action in menu.actions() if action.text() == "Color de esta carpeta")
        next(action for action in colors.actions() if action.text() == "Verde").trigger()
    assert QApplication.clipboard().text() == sub
    assert folder_colors.own_rule(window.config["folder_colors"], sub)["color"] == "#46a758"
    assert view.selected_paths() == before and view.path == os.path.normpath(str(left))  # el panel no cambia


def test_rename_from_the_tree_asks_for_the_name(window, tree, monkeypatch):  # noqa: F811
    left, _right = tree
    sub = os.path.normpath(str(left / "subcarpeta"))
    monkeypatch.setattr(window, "_ask_text", lambda *a, **k: "renombrada")
    view = window.source
    from directory_commander_tux_tux.core.listing import entry_from_path

    with view.acting_on([entry_from_path(sub)]):
        menu = window.build_tree_folder_menu(view, sub)
        next(action for action in menu.actions() if action.text() == "Renombrar").trigger()
    assert os.path.isdir(os.path.join(str(left), "renombrada")) and not os.path.exists(sub)


def test_a_right_click_on_a_folder_of_the_tree_asks_for_its_menu(window, tree, monkeypatch):  # noqa: F811
    left, _right = tree
    folder_tree = window.tree
    asked = []
    monkeypatch.setattr(window, "show_tree_folder_menu", lambda view, path, where: asked.append(path))  # sin abrir el menú de verdad
    item = QTreeWidgetItem(["subcarpeta"])
    item.setData(0, PATH_ROLE, str(left / "subcarpeta"))
    folder_tree.addTopLevelItem(item)
    folder_tree.scrollToItem(item)
    QApplication.processEvents()
    from PySide6.QtGui import QContextMenuEvent

    place = folder_tree.visualItemRect(item).center()
    folder_tree.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, place, folder_tree.viewport().mapToGlobal(place)))
    assert asked == [str(left / "subcarpeta")]
    header = QTreeWidgetItem(["sin ruta"])
    folder_tree.addTopLevelItem(header)
    place = folder_tree.visualItemRect(header).center()
    folder_tree.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, place, QPoint()))
    assert asked == [str(left / "subcarpeta")]  # sin carpeta, sin menú
