"""Copiar la ruta de la imagen desde el menú y desde el clic derecho del visor."""
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QMenu

from directory_commander_tux_tux.core.i18n import tr
from directory_commander_tux_tux.ui.image_viewer import ImageViewer
from tests.test_ui import app, image_folder, tree, wait_until  # noqa: F401 - fixtures


def edit_menu(viewer):
    return next(action.menu() for action in viewer.menuBar().actions() if action.menu() and action.text() == tr("&Editar"))


def test_the_edit_menu_copies_the_path_of_the_image_shown(app, image_folder):
    paths = [str(image_folder / "uno.png"), str(image_folder / "dos.png")]
    viewer = ImageViewer(paths, 1)
    try:
        action = viewer.actions_by_key["copy_path"]
        assert action in edit_menu(viewer).actions()
        assert action.text() == tr("Copiar ruta del archivo") and action.shortcut().toString() == "Ctrl+Shift+C"
        action.trigger()
        assert QApplication.clipboard().text() == paths[1]
        viewer.step(-1)
        action.trigger()
        assert QApplication.clipboard().text() == paths[0]
    finally:
        viewer.close()


def test_the_context_menu_has_copy_path(app, image_folder, monkeypatch):
    shown = []

    # Una subclase: cambiar QMenu.exec en la clase no tiene efecto, y el menú de verdad se quedaría esperando un clic.
    class RecordedMenu(QMenu):
        def exec(self, *args):
            shown.append([action.text() for action in self.actions()])

    monkeypatch.setattr("directory_commander_tux_tux.ui.image_viewer.QMenu", RecordedMenu)
    viewer = ImageViewer([str(image_folder / "uno.png")])
    try:
        assert wait_until(lambda: viewer._shown is not None)  # sin imagen cargada no hay menú
        viewer._show_context_menu(QPoint(10, 10))
        assert tr("Copiar ruta del archivo") in shown[0]
        viewer.set_cropping(True)
        viewer._show_context_menu(QPoint(10, 10))
        assert tr("Copiar ruta del archivo") in shown[1]
    finally:
        viewer.close()
