"""El zoom de las vistas: Ctrl + rueda del ratón, Ctrl++, Ctrl+- y Ctrl+0 amplían o reducen los iconos del panel."""
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent

from directory_commander_tux_tux.core import settings_io, view_zoom
from tests.test_ui import app, tree, window  # noqa: F401 - fixtures


def test_levels_and_steps():
    assert view_zoom.size_for({}, "details") == 16 and view_zoom.size_for({}, "tiles") == 48
    assert view_zoom.size_for({}, "thumbnails") is None and view_zoom.size_for({}, "filmstrip") is None  # tienen lo suyo / no se amplían
    zoom = view_zoom.stepped({}, "details", 1)
    assert zoom == {"details": 22}
    assert view_zoom.stepped(zoom, "details", -1) == {}  # de vuelta al de serie: no se guarda
    assert view_zoom.stepped({}, "details", -1) == {}  # no baja del más pequeño
    biggest = {"details": 64}
    assert view_zoom.stepped(biggest, "details", 1) == biggest  # ni sube del más grande
    assert view_zoom.stepped({"details": 48, "tiles": 80}, "tiles", 0) == {"details": 48}  # Ctrl+0: solo esa vista
    assert view_zoom.clean({"details": 23, "tiles": 64, "otra": 16, "list": "32"}) == {"tiles": 64}


def test_the_text_option_travels_with_the_settings():
    assert settings_io._GROUP_OF["view_zoom_font"] == "appearance"


def wheel(widget, up: bool, ctrl: bool = True, delta: int = 120) -> None:
    event = QWheelEvent(QPointF(10, 10), QPointF(widget.mapToGlobal(QPoint(10, 10))), QPoint(), QPoint(0, delta if up else -delta),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase, False)
    widget.wheelEvent(event)


def test_ctrl_wheel_zooms_the_details(window):  # noqa: F811
    view = window.source
    view.set_view_mode("details")
    rows = view.details.verticalHeader().defaultSectionSize()
    group = window.groups[0]
    sibling = group.add_tab(view.path, activate=False)  # otra pestaña del mismo panel
    window._view_activated(view)
    wheel(view.details, up=True)
    assert view.thumbs.zoom == {"details": 22} and view.details.iconSize().width() == 22
    wheel(view.details, up=True)
    assert view.details.iconSize().width() == 32 and view.details.verticalHeader().defaultSectionSize() >= 36 > rows  # las filas crecen
    others = [other for other in window.all_views() if other is not view]  # las demás pestañas y paneles: no cambian
    assert sibling in others and all(other.details.iconSize().width() == 16 for other in others)
    wheel(view.details, up=False)
    assert view.details.iconSize().width() == 22
    window.run_command("Set ZOOM=Reset")
    assert view.details.iconSize().width() == 16 and view.thumbs.zoom == {}


def test_a_touchpad_needs_a_whole_turn(window):  # noqa: F811
    view = window.source
    view.set_view_mode("details")
    for _ in range(3):
        wheel(view.details, up=True, delta=30)  # 90 de 120: aún no
    assert view.details.iconSize().width() == 16
    wheel(view.details, up=True, delta=30)
    assert view.details.iconSize().width() == 22


def test_the_wheel_without_ctrl_still_scrolls(window):  # noqa: F811
    view = window.source
    view.set_view_mode("details")
    wheel(view.details, up=True, ctrl=False)
    assert view.details.iconSize().width() == 16 and window.config.get("view_zoom") in ({}, None)


def test_each_view_keeps_its_own_size(window):  # noqa: F811
    view = window.source
    view.set_view_mode("tiles")
    window.run_command("Set ZOOM=In")
    assert view.thumbs.iconSize().width() == 64 and view.thumbs.gridSize().height() >= 74
    view.set_view_mode("largeicons")
    assert view.thumbs.iconSize().width() == 48  # la suya, la de serie
    wheel(view.thumbs, up=True)
    assert view.thumbs.iconSize().width() == 64 and view.thumbs.gridSize().width() >= 120
    view.set_view_mode("list")
    window.run_command("Set ZOOM=In")
    assert view.thumbs.iconSize().width() == 22
    assert view.thumbs.zoom == {"tiles": 64, "largeicons": 64, "list": 22}
    view.set_view_mode("details")
    assert view.details.iconSize().width() == 16  # detalles no ha cambiado


def test_thumbnails_use_their_own_sizes(window):  # noqa: F811
    view = window.source
    view.set_view_mode("thumbnails")
    window.run_command("Set ZOOM=In")
    assert view.thumbs.thumb_size == 160 and window.config["thumbnail_size"] == 128  # solo esta pestaña
    assert all(other.thumbs.thumb_size == 128 for other in window.all_views() if other is not view)
    window._preferences_changed()  # sin cambiar el tamaño de Preferencias: cada pestaña conserva el suyo
    assert view.thumbs.thumb_size == 160
    window.run_command("Set ZOOM=Reset")
    assert view.thumbs.thumb_size == 128


def test_the_zoom_is_kept_in_a_named_session_and_a_duplicated_tab(window):  # noqa: F811
    view = window.source
    view.set_view_mode("details")
    window.run_command("Set ZOOM=In")
    view.set_view_mode("thumbnails")
    window.run_command("Set ZOOM=Out")
    snapshot = window._session_snapshot()
    assert snapshot["view_zooms"][0][0] == {"icons": {"details": 22}, "thumbnails": 96}
    window.run_command("Set ZOOM=Reset")
    view.set_view_mode("details")
    window.run_command("Set ZOOM=Reset")
    window._restore_tab_choices(snapshot)
    assert view.thumbs.zoom == {"details": 22} and view.thumbs.thumb_size == 96
    copy = window.groups[0].add_tab(view.path, activate=False)
    copy.copy_view_settings(view)
    assert copy.thumbs.zoom == {"details": 22} and copy.thumbs.thumb_size == 96


def test_the_view_menu_has_the_zoom_with_its_keys(window):  # noqa: F811
    found = {action.text().replace("&", ""): action.shortcut().toString() for action in window.findChildren(type(window.menuBar().actions()[0]))
             if action.text().replace("&", "") in ("Ampliar", "Reducir", "Tamaño normal")}
    assert found == {"Ampliar": "Ctrl++", "Reducir": "Ctrl+-", "Tamaño normal": "Ctrl+0"}


def test_the_text_grows_only_with_the_option(window):  # noqa: F811
    from PySide6.QtWidgets import QApplication

    base = QApplication.font().pointSizeF()
    assert window.config["view_zoom_font"] is False  # de serie, solo los iconos
    view = window.source
    view.set_view_mode("details")
    window.run_command("Set ZOOM=In")
    window.run_command("Set ZOOM=In")
    assert view.details.iconSize().width() == 32 and view.details.font().pointSizeF() == base
    window.config["view_zoom_font"] = True
    window._preferences_changed()
    assert view.details.font().pointSizeF() == base + 2  # dos pasos, dos puntos
    assert view.details.verticalHeader().defaultSectionSize() >= view.details.fontMetrics().height() + 5
    view.set_view_mode("tiles")
    window.run_command("Set ZOOM=In")
    assert view.thumbs.font().pointSizeF() == base + 1
    view.set_view_mode("thumbnails")
    assert view.thumbs.font().pointSizeF() == base  # las miniaturas no
    window.config["view_zoom_font"] = False
    window._preferences_changed()
    view.set_view_mode("details")
    assert view.details.font().pointSizeF() == base


def test_the_preferences_checkbox(window):  # noqa: F811
    from directory_commander_tux_tux.ui.dialogs import PreferencesDialog

    dialog = PreferencesDialog(window.config)
    assert not dialog.zoom_font.isChecked()
    dialog.zoom_font.setChecked(True)
    dialog.apply_to(window.config)
    dialog.close()
    assert window.config["view_zoom_font"] is True


def test_tree_levels():
    assert view_zoom.tree_size({}, "tree") == 16
    assert view_zoom.tree_stepped({}, "tree", 1) == {"tree": 22}
    assert view_zoom.tree_stepped({"tree": 48}, "tree", 1) == {"tree": 48}
    assert view_zoom.tree_stepped({"tree": 22, "pane1": 32}, "tree", 0) == {"pane1": 32}  # el de serie no se guarda
    assert view_zoom.clean_tree({"tree": 23, "pane2": 32, "otro": 22, "pane": 22}) == {"pane2": 32}
    assert settings_io._GROUP_OF["tree_zoom"] == "appearance"


def test_ctrl_wheel_zooms_only_that_tree_and_is_kept(window):  # noqa: F811
    from PySide6.QtWidgets import QApplication
    from directory_commander_tux_tux.core.config import Config
    from directory_commander_tux_tux.ui.main_window import MainWindow

    tree = window.tree
    wheel(tree, up=True)
    wheel(tree, up=True)
    assert tree.iconSize().width() == 32 and window.config["tree_zoom"] == {"tree": 32}
    assert window.source.details.iconSize().width() == 16  # los paneles no cambian
    assert tree.font().pointSizeF() == QApplication.font().pointSizeF()  # la letra, solo con la opción
    window.config["view_zoom_font"] = True
    window._preferences_changed()
    assert tree.font().pointSizeF() == QApplication.font().pointSizeF() + 2
    # Ctrl+0 con el foco en el árbol: ese árbol, no el panel.
    window.source.set_view_mode("details")
    window.run_command("Set ZOOM=In")
    window.activateWindow()
    tree.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is tree
    window.run_command("Set ZOOM=Reset")
    assert tree.iconSize().width() == 16 and window.source.details.iconSize().width() == 22
    # Dura entre sesiones: otra ventana con la misma configuración lo toma.
    window.zoom_tree(tree, 1)
    window.config.save()
    other = MainWindow(Config(window.config.directory), [window.source.path, window.source.path])
    try:
        assert other.tree.iconSize().width() == window.tree.iconSize().width()
    finally:
        other.close()
        other.deleteLater()
