"""Ordenar las carpetas por su cuenta y los archivos por la columna elegida."""
import json
import os
import time

import pytest
from PySide6.QtCore import QCoreApplication, QEventLoop, Qt
from PySide6.QtWidgets import QApplication

from directory_commander_tux_tux.core import folder_formats, settings_io
from directory_commander_tux_tux.core.config import DEFAULT_TOOLBAR, SEPARATE_SORT_COMMAND, SINGLE_CLICK_COMMAND, VIEW_MODES_COMMAND, Config
from directory_commander_tux_tux.core.listing import Entry, folder_sort_column, sort_entries
from directory_commander_tux_tux.ui.dialogs import PreferencesDialog
from directory_commander_tux_tux.ui.file_view import COLUMN_INDEX
from directory_commander_tux_tux.ui.main_window import MainWindow

DAY = 86400


def entry(name, is_dir, size=0, mtime=0.0):
    return Entry(name, os.path.join("x", name), is_dir, size, mtime)


def test_without_folder_order_it_sorts_as_before():
    entries = [entry("b", True, mtime=1), entry("a", True, mtime=2), entry("z.txt", False, 5, 1), entry("y.txt", False, 1, 2)]
    assert [e.name for e in sort_entries(entries, "modified", True)] == ["a", "b", "y.txt", "z.txt"]
    assert [e.name for e in sort_entries(entries, "modified", True, folders=None)] == ["a", "b", "y.txt", "z.txt"]


def test_folders_by_name_and_files_by_date():
    entries = [entry("Beta", True, mtime=3), entry("alfa", True, mtime=1), entry("viejo.txt", False, mtime=1),
               entry("nuevo.txt", False, mtime=9), entry("medio.txt", False, mtime=5)]
    ordered = sort_entries(entries, "modified", True, folders=("name", False))
    assert [e.name for e in ordered] == ["alfa", "Beta", "nuevo.txt", "medio.txt", "viejo.txt"]


def test_folders_reversed_and_files_not():
    entries = [entry("a", True), entry("c", True), entry("b", True), entry("2.txt", False), entry("1.txt", False)]
    ordered = sort_entries(entries, "name", False, folders=("name", True))
    assert [e.name for e in ordered] == ["c", "b", "a", "1.txt", "2.txt"]


def test_a_column_that_says_nothing_of_folders_sorts_them_by_name():
    assert folder_sort_column("duration") == "name"
    assert folder_sort_column("type") == "name"
    assert folder_sort_column("size") == "size"
    entries = [entry("b", True, mtime=1), entry("a", True, mtime=2), entry("x.txt", False)]
    assert [e.name for e in sort_entries(entries, "name", False, folders=("duration", False))] == ["a", "b", "x.txt"]


def test_folders_always_go_first():
    entries = [entry("z.txt", False, mtime=0), entry("carpeta", True, mtime=99)]
    for reverse in (False, True):
        assert sort_entries(entries, "modified", reverse, folders=("modified", not reverse))[0].name == "carpeta"


def test_folder_format_keeps_the_folder_order():
    fmt = folder_formats.normalize({"view": "details", "sort": "modified", "reverse": True, "folder_sort": "name", "folder_reverse": False})
    assert fmt["folder_sort"] == "name" and fmt["folder_reverse"] is False
    assert "carpetas por nombre" in folder_formats.describe(fmt)
    old = folder_formats.normalize(["details", "size", False])
    assert "folder_sort" not in old


# ---------------------------------------------------------------- en la ventana

@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if predicate():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def tree(tmp_path):
    left, right = tmp_path / "izq", tmp_path / "der"
    left.mkdir()
    right.mkdir()
    for position, name in enumerate(("carpeta_b", "carpeta_a", "carpeta_c")):
        folder = left / name
        folder.mkdir()
        os.utime(folder, (1_000_000 + position * DAY, 1_000_000 + position * DAY))  # b la más vieja, c la más nueva
    for position, name in enumerate(("viejo.txt", "medio.txt", "nuevo.txt")):
        path = left / name
        path.write_text(name, encoding="utf-8")
        os.utime(path, (2_000_000 + position * DAY, 2_000_000 + position * DAY))
    return left, right


@pytest.fixture
def window(app, tmp_path, tree, monkeypatch):
    left, right = tree
    cfg = Config(str(tmp_path / "cfg"))
    for style in cfg["styles"]:
        if style["view"] == "list":
            style["view"] = "details"
    cfg["queue_notice"] = False
    win = MainWindow(cfg, [str(left), str(right)])
    monkeypatch.setattr(win, "_confirm", lambda *a, **k: True)
    win.show()
    assert wait_until(lambda: win.groups[0].current.model.rowCount() == 6)
    yield win
    win.jobs.cancel_all()
    win.jobs.pool.waitForDone(3000)
    win.close()
    win.deleteLater()
    QCoreApplication.processEvents()


def names(view):
    return [e.name for e in view.model.entries]


def by_date_descending(window):
    window.run_command("Set SORTBY=modified SORTREVERSE=on")


def test_off_by_default_folders_follow_the_files(window):
    view = window.source
    assert window.config.get("separate_sort") is False
    by_date_descending(window)
    assert names(view) == ["carpeta_c", "carpeta_a", "carpeta_b", "nuevo.txt", "medio.txt", "viejo.txt"]


def test_toggle_gives_folders_their_own_order_and_back(window):
    view = window.source
    by_date_descending(window)
    window.run_command("Set SEPARATESORT=Toggle")
    assert window.config["separate_sort"] is True
    assert names(view) == ["carpeta_a", "carpeta_b", "carpeta_c", "nuevo.txt", "medio.txt", "viejo.txt"]
    assert "Carpetas: por nombre" in view.details.horizontalHeader().toolTip()
    window.run_command("Set SEPARATESORT=Off")
    assert names(view) == ["carpeta_c", "carpeta_a", "carpeta_b", "nuevo.txt", "medio.txt", "viejo.txt"]
    assert view.details.horizontalHeader().toolTip() == ""
    window.run_command("Set SEPARATESORT=On")
    assert window.dest.separate_sort is True  # el modo es de todos los paneles


def test_choosing_a_folder_order_turns_the_mode_on(window):
    view = window.source
    window.run_command("Set SORTBY=name SORTREVERSE=off")
    window.run_command("Set FOLDERSORTBY=modified")
    assert window.config["separate_sort"] is True
    assert names(view) == ["carpeta_b", "carpeta_a", "carpeta_c", "medio.txt", "nuevo.txt", "viejo.txt"]
    window.run_command("Set FOLDERSORTREVERSE=Toggle")
    assert names(view)[:3] == ["carpeta_c", "carpeta_a", "carpeta_b"]
    assert names(view)[3:] == ["medio.txt", "nuevo.txt", "viejo.txt"]
    with pytest.raises(ValueError):
        window._set_foldersortby("duration")


def test_sorting_the_files_keeps_the_folder_order(window):
    view = window.source
    window.run_command("Set FOLDERSORTBY=name")
    by_date_descending(window)
    assert names(view)[:3] == ["carpeta_a", "carpeta_b", "carpeta_c"]
    window.run_command("Set SORTBY=size SORTREVERSE=off")
    assert names(view)[:3] == ["carpeta_a", "carpeta_b", "carpeta_c"]


def test_selection_survives_the_change(window):
    view = window.source
    by_date_descending(window)
    view.select_paths([os.path.join(view.path, "carpeta_b")])
    window.run_command("Set SEPARATESORT=On")
    assert [os.path.basename(e.path) for e in view.selected_entries()] == ["carpeta_b"]


def test_expanded_folder_children_use_the_folder_order(window, tree):
    left, _right = tree
    inner = left / "carpeta_a"
    for position, name in enumerate(("zeta", "alfa")):
        (inner / name).mkdir()
        os.utime(inner / name, (3_000_000 + position * DAY,) * 2)
    window.run_command("Set FOLDERSORTBY=name")
    by_date_descending(window)
    view = window.source
    row = names(view).index("carpeta_a")
    view.model.set_expanded(view.model.entry(row), True)
    assert wait_until(lambda: "alfa" in names(view))
    shown = names(view)
    assert shown.index("alfa") < shown.index("zeta")


def test_the_menus_tick_the_folder_order(window):
    def ticks():
        order = next(a.menu() for a in window.build_folder_menu(window.source).actions() if a.text() == "Ordenar carpetas por")
        return {a.text(): a.isChecked() for a in order.actions() if a.text()}
    assert ticks()["Ordenar por separado carpetas y archivos"] is False
    assert not any(value for value in ticks().values())
    window.run_command("Set FOLDERSORTBY=size")
    assert ticks() == {"Ordenar por separado carpetas y archivos": True, "Nombre": False, "Tamaño": True, "Modificación": False,
                       "Atributos": False, "Invertir el orden de las carpetas": False}


def test_folder_view_remembers_the_folder_order(window, tree):
    left, right = tree
    view = window.source
    window.run_command("Set FOLDERSORTBY=modified")
    saved = view.current_format()
    assert saved["folder_sort"] == "modified"
    view.set_folder_order("name")
    view.apply_format(saved)
    assert view.folder_order == ("modified", False)


def test_new_tab_starts_with_the_configured_folder_order(window):
    window.config["separate_sort"] = True
    window.config["default_folder_sort"] = "modified"
    window.config["default_folder_sort_reverse"] = True
    view = window.groups[0].add_tab(window.source.path)
    assert view.separate_sort is True
    assert view.folder_order == ("modified", True)


def test_preferences_save_the_folder_order(window, app):
    dialog = PreferencesDialog(window.config, window)
    dialog.separate_sort.setChecked(True)
    dialog.default_folder_sort.setCurrentIndex(dialog.default_folder_sort.findData("size"))
    dialog.default_folder_sort_reverse.setChecked(True)
    config = dict(window.config.data)
    dialog.apply_to(config)
    assert config["separate_sort"] is True
    assert config["default_folder_sort"] == "size"
    assert config["default_folder_sort_reverse"] is True


def test_settings_file_accepts_only_folder_columns():
    assert settings_io._ALLOWED_VALUES["default_folder_sort"] == {"name", "size", "modified", "attrs"}


# ---------------------------------------------------------------- la barra

def test_the_button_is_after_the_single_click_button():
    position = next(i for i, item in enumerate(DEFAULT_TOOLBAR) if SEPARATE_SORT_COMMAND in item.get("commands", []))
    assert SINGLE_CLICK_COMMAND in DEFAULT_TOOLBAR[position - 1]["commands"]


def test_a_saved_toolbar_gets_the_button_once(tmp_path):
    folder = tmp_path / "cfg"
    folder.mkdir()
    toolbar = [item for item in DEFAULT_TOOLBAR if SEPARATE_SORT_COMMAND not in item.get("commands", [])]
    (folder / "config.json").write_text(json.dumps({"config_version": 27, "toolbar": toolbar}), encoding="utf-8")
    cfg = Config(str(folder))
    found = [item for item in cfg["toolbar"] if SEPARATE_SORT_COMMAND in item.get("commands", [])]
    assert len(found) == 1
    position = cfg["toolbar"].index(found[0])
    assert SINGLE_CLICK_COMMAND in cfg["toolbar"][position - 1]["commands"]
    cfg.save()
    again = Config(str(folder))
    assert sum(SEPARATE_SORT_COMMAND in item.get("commands", []) for item in again["toolbar"]) == 1


def test_header_sort_keeps_the_selection_on_its_file(window):
    """Antes se quedaba en la fila: al reordenar, lo seleccionado pasaba a ser otro archivo."""
    view = window.source
    by_date_descending(window)
    view.select_paths([os.path.join(view.path, "carpeta_b"), os.path.join(view.path, "viejo.txt")])
    window.run_command("Set SORTBY=name SORTREVERSE=off")
    assert sorted(os.path.basename(e.path) for e in view.selected_entries()) == ["carpeta_b", "viejo.txt"]


def test_without_the_single_click_button_it_goes_after_the_view_modes_one(tmp_path):
    folder = tmp_path / "cfg"
    folder.mkdir()
    toolbar = [item for item in DEFAULT_TOOLBAR if not {SEPARATE_SORT_COMMAND, SINGLE_CLICK_COMMAND} & set(item.get("commands", []))]
    (folder / "config.json").write_text(json.dumps({"config_version": 27, "toolbar": toolbar}), encoding="utf-8")
    cfg = Config(str(folder))
    position = next(i for i, item in enumerate(cfg["toolbar"]) if SEPARATE_SORT_COMMAND in item.get("commands", []))
    assert VIEW_MODES_COMMAND in cfg["toolbar"][position - 1]["commands"]


def test_menus_say_files_have_icons_and_explain_the_switch(window):
    menu = window.build_folder_menu(window.source)
    actions = {a.text(): a for a in menu.actions() if a.text()}
    assert "Ordenar por" not in actions
    for label in ("Ordenar archivos por", "Ordenar carpetas por", "Mostrar ocultos", "Vista plana"):
        assert not actions[label].icon().isNull(), label
    folders = actions["Ordenar carpetas por"].menu()
    switch = next(a for a in folders.actions() if a.text() == "Ordenar por separado carpetas y archivos")
    assert "Desactivado: las carpetas siguen el mismo orden que los archivos" in switch.toolTip()
    assert folders.toolTipsVisible()
    view_menu = next(a.menu() for a in window.menuBar().actions() if a.text() == "&Ver")
    in_bar = {a.text(): a for a in view_menu.actions()}
    assert "Desactivado" in in_bar["Ordenar por separado carpetas y archivos"].toolTip() and view_menu.toolTipsVisible()
    assert not in_bar["Mostrar ocultos"].icon().isNull() and not in_bar["Ordenar archivos por…"].icon().isNull()


def test_a_saved_toolbar_without_the_tip_still_explains_the_switch(window):
    from PySide6.QtWidgets import QMenu
    menu = QMenu(window)
    window._fill_button_menu(menu, [{"label": "Ordenar por separado carpetas y archivos", "commands": [SEPARATE_SORT_COMMAND]}])
    assert "Desactivado" in menu.actions()[0].toolTip() and menu.toolTipsVisible()


def test_a_saved_context_menu_keeps_the_renamed_entry_in_place():
    from directory_commander_tux_tux.core import context_menu
    layout = context_menu.normalize_layout({"order": ["Ver", "Ordenar por", "Mostrar ocultos"], "hidden": ["Ordenar por"]}, context_menu.FOLDER)
    assert layout["order"][:4] == ["Ver", "Ordenar archivos por", "Ordenar carpetas por", "Mostrar ocultos"] or \
        layout["order"].index("Ordenar archivos por") + 1 == layout["order"].index("Ordenar carpetas por")
    assert layout["hidden"] == ["Ordenar archivos por"]
