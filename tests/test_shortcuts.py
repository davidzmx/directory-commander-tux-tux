"""Atajos de teclado configurables: los de los menús se pueden cambiar o quitar, y cualquier otra orden puede tener el suyo."""
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QInputDialog, QMessageBox

from directory_commander_tux_tux.core import settings_io, shortcuts
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures


def keys_of(action) -> list[str]:
    return [key.toString(QKeySequence.SequenceFormat.PortableText) for key in action.shortcuts()]


# ---------------------------------------------------------------- sin interfaz
def test_only_what_differs_from_the_defaults_is_stored():
    defaults = {"Set VIEW=List": "Ctrl+1", "Go REFRESH": "F5;Ctrl+R", "Undo": ""}
    chosen = shortcuts.effective(defaults, {"Set VIEW=List": "Ctrl+Alt+1", "Go REFRESH": "", "Go UP": "Ctrl+Alt+U"})
    assert chosen == {"Set VIEW=List": ["Ctrl+Alt+1"], "Go REFRESH": [], "Undo": [], "Go UP": ["Ctrl+Alt+U"]}
    assert shortcuts.overrides_for(defaults, chosen) == {"Set VIEW=List": "Ctrl+Alt+1", "Go REFRESH": "", "Go UP": "Ctrl+Alt+U"}
    chosen["Go UP"] = []  # una orden propia sin teclas no se guarda
    chosen["Go REFRESH"] = ["F5", "Ctrl+R"]  # como de serie: tampoco
    assert shortcuts.overrides_for(defaults, chosen) == {"Set VIEW=List": "Ctrl+Alt+1"}


def test_repeated_keys_are_found_and_bad_entries_dropped():
    assert shortcuts.conflicts({"a": ["Ctrl+X"], "b": ["ctrl+x", "F2"], "c": ["F3"]}) == {"Ctrl+X": ["a", "b"]}
    assert shortcuts.normalize({"Go UP": " Ctrl+U ; ;F9", "": "F1", "Go BACK": 3, 5: "F2"}) == {"Go UP": "Ctrl+U;F9"}
    assert shortcuts.normalize("no") == {}
    assert settings_io._sanitize("shortcuts", {"Go UP": "F9", "x": None}) == {"Go UP": "F9"}


# ---------------------------------------------------------------- en la ventana
def test_menu_shortcuts_can_be_changed_removed_or_added(window, monkeypatch):
    lists = window._command_actions["Set VIEW=List"]
    assert keys_of(lists) == ["Ctrl+1"]  # de serie
    window.config[shortcuts.KEY] = {"Set VIEW=List": "Ctrl+Alt+1", "Go REFRESH": "", "Go C:\\Windows": "Ctrl+Alt+U"}
    window.apply_shortcuts()
    assert keys_of(lists) == ["Ctrl+Alt+1"] and keys_of(window._command_actions["Go REFRESH"]) == []
    own = [action for action in window._own_shortcut_actions if keys_of(action) == ["Ctrl+Alt+U"]]
    assert len(own) == 1
    ran = []
    monkeypatch.setattr(window, "run_command", ran.append)
    own[0].trigger()
    assert ran == ["Go C:\\Windows"]
    window.config[shortcuts.KEY] = {}
    window.apply_shortcuts()  # volver a lo de serie quita la acción propia
    assert keys_of(lists) == ["Ctrl+1"] and window._own_shortcut_actions == []
    assert keys_of(window._command_actions["Go REFRESH"]) == ["F5", "Ctrl+R"]


def test_menu_entries_without_a_default_shortcut_can_get_one(window):
    window.config[shortcuts.KEY] = {"Set FLATVIEW=Toggle": "Ctrl+Alt+V", "Set SORTBY=sortlist": "Ctrl+Alt+O"}
    window.apply_shortcuts()
    assert keys_of(window._command_actions["Set SORTBY=sortlist"]) == ["Ctrl+Alt+O"]
    assert window._command_actions["Set SORTBY=sortlist"] in window.actions()  # sin atajo de serie también está en la ventana


def test_the_page_assigns_moves_and_stores_shortcuts(window, monkeypatch):
    from directory_commander_tux_tux.ui.shortcuts_page import COMMAND_ROLE, ShortcutsPage

    def select(page, command):
        for row in range(page.tree.topLevelItemCount()):
            group = page.tree.topLevelItem(row)
            for index in range(group.childCount()):
                if group.child(index).data(0, COMMAND_ROLE) == command:
                    page.tree.setCurrentItem(group.child(index))
                    return group.child(index)
        raise AssertionError(command)

    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args[2]) or QMessageBox.StandardButton.Yes)
    page = ShortcutsPage(window.config)
    item = select(page, "Set VIEW=List")
    assert item.text(1) == QKeySequence("Ctrl+1").toString(QKeySequence.SequenceFormat.NativeText)
    page.editor.setKeySequence(QKeySequence("Ctrl+5"))  # ya es de Mosaicos
    page.assign_button.click()
    assert asked and page.keys["Set VIEW=List"] == ["Ctrl+5"] and page.keys["Set VIEW=Tiles"] == []
    assert page.conflict.isHidden()
    select(page, "Go REFRESH")
    page.editor.setKeySequence(QKeySequence("F9"))
    page.add_button.click()  # se suma a F5 y Ctrl+R
    assert page.keys["Go REFRESH"] == ["F5", "Ctrl+R", "F9"]
    page.default_button.click()
    assert page.keys["Go REFRESH"] == ["F5", "Ctrl+R"]
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Go C:\\", True))
    page.own_button.click()  # una orden que no está en los menús
    assert page.current_command() == "Go C:\\" and page.remove_own_button.isEnabled()
    page.editor.setKeySequence(QKeySequence("Ctrl+Alt+C"))
    page.assign_button.click()
    page.search.setText("mosaicos")
    visible = [page.tree.topLevelItem(r).child(i).data(0, COMMAND_ROLE) for r in range(page.tree.topLevelItemCount())
               for i in range(page.tree.topLevelItem(r).childCount()) if not page.tree.topLevelItem(r).child(i).isHidden()]
    assert visible == ["Set VIEW=Tiles"]
    page.apply_to(window.config)
    assert window.config[shortcuts.KEY] == {"Set VIEW=List": "Ctrl+5", "Set VIEW=Tiles": "", "Go C:\\": "Ctrl+Alt+C"}
    window._preferences_changed()
    assert keys_of(window._command_actions["Set VIEW=List"]) == ["Ctrl+5"]


def test_repeated_shortcuts_are_shown_as_a_warning(window):
    from directory_commander_tux_tux.ui.shortcuts_page import ShortcutsPage
    window.config[shortcuts.KEY] = {"Go UP": "Ctrl+1"}  # escrito a mano: Ctrl+1 ya es de Lista
    page = ShortcutsPage(window.config)
    from PySide6.QtGui import QKeySequence

    shown = QKeySequence("Ctrl+1").toString(QKeySequence.SequenceFormat.NativeText)  # en macOS, ⌘1
    assert not page.conflict.isHidden() and shown in page.conflict.text()
