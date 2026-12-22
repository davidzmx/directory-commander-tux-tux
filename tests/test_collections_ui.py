"""Las colecciones en la ventana: el árbol, el panel, añadir, quitar, lo que falta, los menús y el comando."""
import os

from PySide6.QtWidgets import QFileDialog

from directory_commander_tux_tux.core import file_collections
from directory_commander_tux_tux.core.listing import collection_path, set_results, results_path
from tests.test_ui import app, names, tree, wait_until, window  # noqa: F401 - fixtures


def open_collection(win, name):
    view = win.source
    view.navigate(collection_path(name))
    assert wait_until(lambda: view.path == collection_path(name))
    return view


def labels(menu):
    found = []
    for action in menu.actions():
        found.append(action.text())
        if action.menu() is not None:
            found.extend("  " + text for text in labels(action.menu()))
    return found


def test_a_collection_shows_files_from_several_folders(window, tree):  # noqa: F811
    left, right = tree
    (right / "d.txt").write_text("D", encoding="utf-8")
    window.collections.create("Trámite", [str(left / "a.txt"), str(right / "d.txt"), str(left / "subcarpeta")])
    tree_item = window.tree.collections_item
    assert not tree_item.isHidden() and [tree_item.child(i).text(0) for i in range(tree_item.childCount())] == ["Trámite"]
    view = open_collection(window, "Trámite")
    assert wait_until(lambda: sorted(names(view)) == ["a.txt", "d.txt", "subcarpeta"])
    from directory_commander_tux_tux.ui.model import COLUMN_KEYS
    assert view.view_mode == "details" and not view.details.isColumnHidden(COLUMN_KEYS.index("location"))  # dónde está cada uno
    group = window.groups[window.active_side]
    assert group.tabText(group.indexOf(view)) == "Trámite"
    assert os.path.exists(left / "a.txt")  # nada se ha movido


def test_the_collection_icons_follow_the_theme(window, tree):  # noqa: F811
    window.collections.create("Trámite", [str(tree[0] / "a.txt")])
    assert wait_until(lambda: window.tree.collections_item.childCount() == 1)
    items = [window.tree.collections_item, window.tree.collections_item.child(0)]

    def pictures():
        return [item.icon(0).pixmap(16, 16).toImage() for item in items]

    window.config["theme"] = "light"
    window.apply_theme()
    light = pictures()
    window.config["theme"] = "dark"
    window.apply_theme()
    assert all(a != b for a, b in zip(light, pictures()))  # en oscuro no se queda el gris del claro


def test_dropping_or_pasting_adds_a_reference_and_never_moves(window, tree):  # noqa: F811
    left, right = tree
    window.collections.create("Fotos")
    window.start_transfer([str(left / "a.txt"), "sftp://ana@nas:22/x.jpg"], collection_path("Fotos"), move=True)
    assert window.collections.paths("Fotos") == [str(left / "a.txt")] and (left / "a.txt").exists()
    assert "1" in window.statusBar().currentMessage() and "servidor" in window.statusBar().currentMessage()


def test_the_file_menu_adds_and_the_collection_menu_removes(window, tree):  # noqa: F811
    left, _ = tree
    window.collections.create("Proyecto")
    view = window.source
    view.select_paths([str(left / "a.txt"), str(left / "b.txt")])
    menu = window.build_file_menu(view)
    texts = [action.text() for action in menu.actions()]
    assert texts.index("Añadir a la colección") == texts.index("Etiquetas") + 1  # justo debajo de Etiquetas
    sub = next(action.menu() for action in menu.actions() if action.text() == "Añadir a la colección")
    next(action for action in sub.actions() if action.text() == "Proyecto").trigger()
    assert window.collections.paths("Proyecto") == [str(left / "a.txt"), str(left / "b.txt")]

    view = open_collection(window, "Proyecto")
    assert wait_until(lambda: sorted(names(view)) == ["a.txt", "b.txt"])
    view.select_paths([str(left / "a.txt")])
    menu = window.build_file_menu(view)
    assert "Añadir a la colección" not in labels(menu)
    next(action for action in menu.actions() if action.text() == "Quitar de la colección").trigger()
    assert window.collections.paths("Proyecto") == [str(left / "b.txt")] and (left / "a.txt").exists()
    assert wait_until(lambda: names(view) == ["b.txt"])


def test_deleting_from_a_collection_deletes_the_file_and_its_reference(window, tree):  # noqa: F811
    left, _ = tree
    window.collections.create("Borrar", [str(left / "a.txt"), str(left / "b.txt")])
    view = open_collection(window, "Borrar")
    assert wait_until(lambda: len(names(view)) == 2)
    window._confirm = lambda *a, **k: True
    view.select_paths([str(left / "a.txt")])
    window.run_command("Delete NORECYCLE QUIET")
    assert wait_until(lambda: not (left / "a.txt").exists() and window.collections.paths("Borrar") == [str(left / "b.txt")])
    assert wait_until(lambda: names(view) == ["b.txt"])


def test_what_is_missing_is_struck_out_and_can_be_found_or_removed(window, tree, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt
    left, right = tree
    window.collections.create("Faltan", [str(left / "a.txt"), str(left / "b.txt")])
    os.replace(left / "a.txt", right / "a movido.txt")  # fuera del programa
    os.remove(left / "b.txt")
    view = open_collection(window, "Faltan")
    assert wait_until(lambda: len(view.model.entries) == 2)
    assert all(entry.missing for entry in view.model.entries)
    row = next(r for r in range(view.model.rowCount()) if view.model.entry(r).name == "a.txt")
    assert view.model.data(view.model.index(row, 0), Qt.ItemDataRole.FontRole).strikeOut()
    assert "Ya no está aquí" in view.model.data(view.model.index(row, 0), Qt.ItemDataRole.ToolTipRole)

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(right / "a movido.txt"), ""))
    view.select_paths([str(left / "a.txt")])
    menu = window.build_file_menu(view)
    next(action for action in menu.actions() if action.text() == "Buscar dónde está…").trigger()
    assert window.collections.paths("Faltan") == [str(right / "a movido.txt"), str(left / "b.txt")]
    assert wait_until(lambda: sorted(names(view)) == ["a movido.txt", "b.txt"])
    window.run_command("Collection MISSING=Remove")
    assert window.collections.paths("Faltan") == [str(right / "a movido.txt")]


def test_the_program_renaming_a_file_updates_the_collection(window, tree):  # noqa: F811
    left, _ = tree
    window.collections.create("Una", [str(left / "a.txt")])
    from directory_commander_tux_tux.core import fsops
    fsops.rename_one(str(left / "a.txt"), "renombrado.txt")
    assert window.collections.paths("Una") == [str(left / "renombrado.txt")]


def test_nothing_is_created_inside_a_collection(window, tree):  # noqa: F811
    window.collections.create("Vacía")
    view = open_collection(window, "Vacía")
    window.run_command("CreateFolder NAME=nueva")
    assert not any(os.path.exists(os.path.join(folder, "nueva")) for folder in tree)
    menu = window.build_folder_menu(view)
    assert not next(action for action in menu.actions() if action.text() == "Nueva carpeta").isEnabled()


def test_the_tree_menu_renames_and_deletes_only_the_list(window, tree, monkeypatch):  # noqa: F811
    left, _ = tree
    window.collections.create("Vieja", [str(left / "a.txt")])
    view = open_collection(window, "Vieja")
    menu = window.build_collection_menu(view, "Vieja")
    assert labels(menu)[:2] == ["Abrir", "Abrir en una pestaña nueva"]
    monkeypatch.setattr(window, "_ask_text", lambda *args, **kwargs: "Nueva")
    window.rename_collection("Vieja")
    assert window.collections.names() == ["Nueva"] and wait_until(lambda: view.path == collection_path("Nueva"))
    asked = []
    window._confirm = lambda text, *a, **k: asked.append(text) or True
    window.delete_collection("Nueva")
    assert window.collections.names() == [] and "los archivos siguen donde están" in asked[0]
    assert (left / "a.txt").exists() and wait_until(lambda: view.path != collection_path("Nueva"))
    assert window.tree.collections_item.isHidden()


def test_the_command(window, tree, monkeypatch):  # noqa: F811
    left, _ = tree
    window.run_command('Collection NEW="Por comando"')
    window.source.select_paths([str(left / "a.txt")])
    window.run_command('Collection ADD="Por comando"')
    window.run_command('Collection ADD="Otra"')  # no existía: se crea
    assert window.collections.paths("Por comando") == [str(left / "a.txt")] and window.collections.paths("Otra") == [str(left / "a.txt")]
    view = open_collection(window, "Por comando")
    assert wait_until(lambda: names(view) == ["a.txt"])
    view.select_paths([str(left / "a.txt")])
    window.run_command("Collection REMOVE")
    assert window.collections.paths("Por comando") == []


def test_search_results_can_be_saved_as_a_collection(window, tree, monkeypatch):  # noqa: F811
    left, _ = tree
    set_results("búsqueda", [str(left / "a.txt"), str(left / "subcarpeta" / "c.txt")])
    window.source.navigate(results_path("búsqueda"))
    assert wait_until(lambda: window.source.path == results_path("búsqueda"))
    menu = window.build_folder_menu(window.source)
    assert "Guardar como colección…" in labels(menu)
    monkeypatch.setattr(window, "_ask_text", lambda *args, **kwargs: "Guardada")
    window.save_results_as_collection(results_path("búsqueda"))
    assert window.collections.paths("Guardada") == [str(left / "a.txt"), str(left / "subcarpeta" / "c.txt")]


def test_collections_are_saved_and_a_tab_comes_back(window, tree):  # noqa: F811
    from directory_commander_tux_tux.ui.main_window import _location_exists
    left, _ = tree
    window.collections.create("Persiste", [str(left / "a.txt")])
    assert window.config[file_collections.KEY] == [{"name": "Persiste", "paths": [str(left / "a.txt")]}]
    assert _location_exists(collection_path("Persiste")) and not _location_exists(collection_path("No existe"))


def test_dragging_onto_a_collection_adds_and_never_moves(window, tree):  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QDragMoveEvent
    from directory_commander_tux_tux.ui.drag_drop import DropDecider
    from tests.test_ui import ANY_ACTION, NO_KEYS, file_mime
    left, _ = tree
    decider = DropDecider()
    event = QDragMoveEvent(QPoint(1, 1), ANY_ACTION, file_mime(left / "a.txt"), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
    decider.begin(event)
    assert decider.operation(event, collection_path("Cualquiera")) == "copy"  # ni con Mayús: añadir no mueve
    remote_only = QDragMoveEvent(QPoint(1, 1), ANY_ACTION, file_mime(left / "a.txt"), Qt.MouseButton.LeftButton, NO_KEYS)
    decider.begin(remote_only)
    decider.paths = ["sftp://ana@nas:22/x"]
    assert decider.operation(remote_only, collection_path("Cualquiera")) is None
