"""El color de una carpeta: una raya en su pestaña y una franja en su panel."""
import os

import pytest

from directory_commander_tux_tux.core import folder_colors, settings_io
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures


def test_rules_are_cleaned():
    raw = [{"path": "/datos/fotos/", "color": "#E5484D"}, {"path": "/datos/fotos", "color": "#46a758", "subfolders": False},
           {"path": "", "color": "#46a758"}, {"path": "/x", "color": "rojo"}, "basura", {"path": "sftp://ana@srv:22/home/ana/", "color": "#ffc53d"}]
    rules = folder_colors.clean(raw)
    assert rules == [{"path": os.path.normpath("/datos/fotos"), "color": "#46a758", "subfolders": False},  # la última de esa carpeta
                     {"path": "sftp://ana@srv:22/home/ana/", "color": "#ffc53d", "subfolders": True}]


def test_the_nearest_folder_wins():
    rules = [{"path": "/datos", "color": "#e5484d"}, {"path": "/datos/fotos", "color": "#46a758"},
             {"path": "/datos/fotos/solo", "color": "#8e4ec6", "subfolders": False}]
    assert folder_colors.color_for(rules, "/datos") == "#e5484d"
    assert folder_colors.color_for(rules, "/datos/textos/2024") == "#e5484d"
    assert folder_colors.color_for(rules, "/datos/fotos/playa") == "#46a758"
    assert folder_colors.color_for(rules, "/datos/fotos/solo") == "#8e4ec6"
    assert folder_colors.color_for(rules, "/datos/fotos/solo/dentro") == "#46a758"  # la de solo esa carpeta no baja
    assert folder_colors.color_for(rules, "/datosviejos") is None  # /datos no es /datosviejos
    assert folder_colors.color_for(rules, "") is None
    remote = [{"path": "sftp://ana@srv:22/home/ana", "color": "#ffc53d"}]
    assert folder_colors.color_for(remote, "sftp://ana@srv:22/home/ana/web") == "#ffc53d"
    assert folder_colors.color_for(remote, "sftp://ana@srv:22/home/anabel") is None


def test_adding_and_removing():
    rules = folder_colors.with_color([], "/datos", "#e5484d")
    rules = folder_colors.with_color(rules, "/datos/fotos", "#46a758", subfolders=False)
    assert folder_colors.own_rule(rules, "/datos/fotos")["subfolders"] is False
    assert folder_colors.own_rule(rules, "/datos/textos") is None and folder_colors.rule_for(rules, "/datos/textos")["path"] == os.path.normpath("/datos")
    assert folder_colors.without(rules, "/datos/") == [{"path": os.path.normpath("/datos/fotos"), "color": "#46a758", "subfolders": False}]
    with pytest.raises(ValueError):
        folder_colors.with_color(rules, "/x", "rojo")


def test_they_travel_with_the_settings():
    assert settings_io._GROUP_OF["folder_colors"] == "appearance"
    assert settings_io._sanitize("folder_colors", [{"path": "/a", "color": "#E5484D"}, {"path": 3}]) == [{"path": os.path.normpath("/a"), "color": "#e5484d", "subfolders": True}]


def test_a_folder_color_in_the_window(window, tree):  # noqa: F811
    left, _right = tree
    view = window.groups[0].current
    window._view_activated(view)
    group = window.groups[0]
    assert view.color_band.isHidden() and group.tabBar().band_color(group.indexOf(view)) is None
    window.run_command("Set FOLDERCOLOR=#46a758")
    assert view.color_band.isVisible() and view.folder_color == "#46a758"
    assert group.tabBar().band_color(group.indexOf(view)) == "#46a758"
    assert window.config["folder_colors"] == [{"path": os.path.normpath(str(left)), "color": "#46a758", "subfolders": True}]
    other = group.add_tab(str(left / "subcarpeta"), activate=False)  # una subcarpeta en otra pestaña: también
    assert wait_until(lambda: other.folder_color == "#46a758")
    view.navigate(str(left / "subcarpeta"))
    assert wait_until(lambda: view.path == os.path.normpath(str(left / "subcarpeta")))
    assert view.folder_color == "#46a758"
    view.navigate(str(left))
    assert wait_until(lambda: view.path == os.path.normpath(str(left)))
    window.run_command("Set FOLDERCOLOR=Off")
    assert view.color_band.isHidden() and other.color_band.isHidden() and window.config["folder_colors"] == []


def test_the_folder_menu_offers_the_colors(window, tree, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.ui import main_window
    left, _right = tree
    view = window.groups[0].current
    window._view_activated(view)
    menu = window.build_folder_menu(view)
    colors = next(action.menu() for action in menu.actions() if action.text() == "Color de esta carpeta")
    texts = [action.text() for action in colors.actions() if action.text()]
    assert texts[:len(folder_colors.PALETTE)] == list(folder_colors.PALETTE)
    assert texts[len(folder_colors.PALETTE):] == ["Otro color…", "También sus subcarpetas", "Quitar el color"]
    next(action for action in colors.actions() if action.text() == "#8e4ec6").trigger()
    assert view.folder_color == "#8e4ec6"
    colors = window.build_folder_color_menu(view.path)
    subfolders = next(action for action in colors.actions() if action.text() == "También sus subcarpetas")
    assert subfolders.isChecked()
    subfolders.trigger()  # solo esta carpeta
    assert window.config["folder_colors"][0]["subfolders"] is False
    view.navigate(str(left / "subcarpeta"))
    assert wait_until(lambda: view.path == os.path.normpath(str(left / "subcarpeta")))
    assert view.color_band.isHidden()
    warnings = []
    monkeypatch.setattr(main_window.QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    window.set_folder_color(str(left), "#8e4ec6", True)
    window.run_command("Set FOLDERCOLOR=Off")  # en la subcarpeta: el color es de la superior
    assert warnings == ["El color viene de una carpeta superior: quítalo allí"] and view.folder_color == "#8e4ec6"
    window.run_command("Set FOLDERCOLOR=verde")
    assert warnings[-1] == "Set FOLDERCOLOR admite un color como #e5484d, Off o Menu"


def test_the_preferences_page(app, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.ui import folder_colors_page
    from PySide6.QtGui import QColor
    config = {"folder_colors": [{"path": "/a", "color": "#e5484d"}, {"path": "/b", "color": "#46a758"}]}
    page = folder_colors_page.FolderColorsPage(config)
    assert page.list.count() == 2
    monkeypatch.setattr(folder_colors_page.QColorDialog, "getColor", lambda *a, **k: QColor("#123456"))
    page.list.setCurrentRow(0)
    page.change()
    page.subfolders.setChecked(False)
    page.list.setCurrentRow(1)
    page.remove()
    page.apply_to(config)
    assert config["folder_colors"] == [{"path": os.path.normpath("/a"), "color": "#123456", "subfolders": False}]
