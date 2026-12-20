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
    assert folder_colors.own_rule(folder_colors.with_color([], "/datos", "#e5484d"), "/datos")["subfolders"] is False  # de serie, solo esa
    rules = folder_colors.with_color([], "/datos", "#e5484d", subfolders=True)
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
    # De serie, solo esa carpeta.
    assert window.config["folder_colors"] == [{"path": os.path.normpath(str(left)), "color": "#46a758", "subfolders": False}]
    window.set_folder_color(str(left), "#46a758", True)
    other = group.add_tab(str(left / "subcarpeta"), activate=False)  # con sus subcarpetas, una subcarpeta en otra pestaña: también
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
    assert texts[:len(folder_colors.PALETTE)] == ["Rojo", "Naranja", "Amarillo", "Verde", "Turquesa", "Morado", "Rosa", "Gris"]  # por su nombre
    assert [action.toolTip() for action in colors.actions()][:len(folder_colors.PALETTE)] == list(folder_colors.PALETTE)
    assert texts[len(folder_colors.PALETTE):] == ["Otro color…", "También sus subcarpetas", "Quitar el color"]
    subfolders = next(action for action in colors.actions() if action.text() == "También sus subcarpetas")
    assert not subfolders.isChecked()
    next(action for action in colors.actions() if action.text() == "Morado").trigger()
    assert view.folder_color == "#8e4ec6"
    colors = window.build_folder_color_menu(view.path)
    subfolders = next(action for action in colors.actions() if action.text() == "También sus subcarpetas")
    assert not subfolders.isChecked() and window.config["folder_colors"][0]["subfolders"] is False  # de serie, solo esta carpeta
    subfolders.trigger()
    assert window.config["folder_colors"][0]["subfolders"] is True
    window.build_folder_color_menu(view.path)
    next(action for action in window.build_folder_color_menu(view.path).actions() if action.text() == "También sus subcarpetas").trigger()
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


def test_only_the_folder_with_the_rule_gets_its_icon_tinted():
    rules = [{"path": "/datos", "color": "#e5484d"}, {"path": "/datos/fotos/solo", "color": "#46a758", "subfolders": False}]
    colors = folder_colors.own_colors(rules)
    assert colors == {folder_colors.key_of("/datos"): "#e5484d", folder_colors.key_of("/datos/fotos/solo"): "#46a758"}
    assert folder_colors.key_of("/datos/fotos") not in colors  # su raya y su franja sí, por la regla; su icono, no


def test_tinting_keeps_the_shading_and_the_transparency(app):  # noqa: F811
    from PySide6.QtGui import QColor, QImage
    from directory_commander_tux_tux.ui.tinted import tint_image

    image = QImage(3, 1, QImage.Format.Format_ARGB32)
    image.setPixelColor(0, 0, QColor(40, 40, 40))  # oscuro
    image.setPixelColor(1, 0, QColor(200, 200, 200))  # claro
    image.setPixelColor(2, 0, QColor(0, 0, 0, 0))  # transparente
    found = tint_image(image, "#e5484d")
    dark, light, clear = (found.pixelColor(x, 0) for x in range(3))
    assert dark.red() > dark.green() and light.red() > light.green()  # rojizos los dos
    assert dark.lightness() < light.lightness()  # y lo oscuro sigue más oscuro que lo claro
    assert clear.alpha() == 0


def test_the_folder_icon_is_tinted_in_the_list_the_tree_and_the_tab(window, tree):  # noqa: F811
    from directory_commander_tux_tux.ui.folder_tree import PATH_ROLE
    from directory_commander_tux_tux.ui.icons import themed
    from directory_commander_tux_tux.ui.model import icon_for
    from directory_commander_tux_tux.ui.tinted import tinted
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QTreeWidgetItem

    left, _right = tree
    view = window.groups[0].current
    window._view_activated(view)
    sub = os.path.normpath(str(left / "subcarpeta"))
    window.set_folder_color(sub, "#e5484d", True)
    model = view.model
    row = next(row for row in range(model.rowCount()) if model.entry(row).path == sub)
    entry = model.entry(row)
    shown = model.index(row, 0).data(Qt.ItemDataRole.DecorationRole)
    assert model.folder_icon_color(entry) == "#e5484d"
    assert shown.cacheKey() == tinted(icon_for(entry), "#e5484d").cacheKey()
    # El árbol: una carpeta con el icono normal se tiñe; las demás no.
    item, other = QTreeWidgetItem(["subcarpeta"]), QTreeWidgetItem(["otra"])
    item.setData(0, PATH_ROLE, sub)
    other.setData(0, PATH_ROLE, os.path.join(sub, "dentro"))
    window.tree.addTopLevelItem(item)
    window.tree.addTopLevelItem(other)
    window.tree._plain_folder(item)
    window.tree._plain_folder(other)
    assert item.icon(0).cacheKey() == tinted(window.tree._folder_icon(), "#e5484d").cacheKey()
    assert other.icon(0).cacheKey() == window.tree._folder_icon().cacheKey()  # su subcarpeta: el icono normal
    # La pestaña de esa carpeta.
    group = window.groups[0]
    tab = group.add_tab(sub, activate=False)
    assert wait_until(lambda: group.tabIcon(group.indexOf(tab)).cacheKey() == tinted(themed("folder"), "#e5484d").cacheKey()
                      or not group.settings["show_icons"])
    # Sin la opción, nada teñido.
    window.config[folder_colors.ICONS_KEY] = False
    window._folder_colors_changed()
    assert model.index(row, 0).data(Qt.ItemDataRole.DecorationRole).cacheKey() == icon_for(entry).cacheKey()
    assert item.icon(0).cacheKey() == window.tree._folder_icon().cacheKey()


def test_a_folder_in_the_list_offers_its_color(window, tree):  # noqa: F811
    left, _right = tree
    view = window.groups[0].current
    window._view_activated(view)
    sub = os.path.normpath(str(left / "subcarpeta"))
    view.select_paths([sub])
    colors = next((action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Color de esta carpeta"), None)
    assert colors is not None  # sin tener que entrar en ella
    next(action for action in colors.actions() if action.text() == "Verde").trigger()
    assert folder_colors.own_rule(window.config["folder_colors"], sub)["color"] == "#46a758"
    assert view.path == os.path.normpath(str(left)) and not view.folder_color  # el panel no entra ni cambia de color
    colors = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Color de esta carpeta")
    assert [action.text() for action in colors.actions() if action.isChecked()][:1] == ["Verde"]
    # Un archivo o varias cosas a la vez: no se ofrece.
    view.select_paths([os.path.join(str(left), name) for name in os.listdir(left) if os.path.isfile(os.path.join(str(left), name))][:1])
    assert "Color de esta carpeta" not in [action.text() for action in window.build_file_menu(view).actions()]
