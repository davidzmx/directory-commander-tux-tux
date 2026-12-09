"""Lo cortado (Ctrl+X) se ve con el icono atenuado, y la pregunta por los archivos protegidos."""
import os

from PySide6.QtCore import QSize, Qt

from directory_commander_tux_tux.ui import clipboard
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures


def _opacity(icon) -> int:
    image = icon.pixmap(QSize(16, 16)).toImage()
    return max(image.pixelColor(x, y).alpha() for y in range(image.height()) for x in range(image.width()))


def _icon_of(view, name):
    model = view.model
    row = next(r for r in range(model.rowCount()) if model.entry(r) is not None and model.entry(r).name == name)
    return model.data(model.index(row, 0), Qt.ItemDataRole.DecorationRole)


def test_cut_files_show_a_faded_icon_until_something_else_is_copied(window, tree):
    left, _right = tree
    view = window.source
    normal = _opacity(_icon_of(view, "a.txt"))
    clipboard.set_files([str(left / "a.txt")], cut=True)
    assert wait_until(lambda: _opacity(_icon_of(view, "a.txt")) < normal * 0.6)  # atenuado
    other = next(name for name in os.listdir(left) if name != "a.txt" and (left / name).is_file())
    assert _opacity(_icon_of(view, other)) == normal or _opacity(_icon_of(view, other)) > normal * 0.9  # el resto, como siempre
    clipboard.set_files([str(left / "a.txt")], cut=False)  # copiar en lugar de cortar: vuelve a verse normal
    assert wait_until(lambda: _opacity(_icon_of(view, "a.txt")) == normal)


def test_the_protected_question_offers_unprotect_skip_and_for_all(app):
    from directory_commander_tux_tux.ui.protected_dialog import ProtectedDialog
    from PySide6.QtWidgets import QLabel
    dialog = ProtectedDialog(r"I:\serie\capitulo 114.mkv")
    assert any("capitulo 114.mkv" in label.text() and "protegido" in label.text() for label in dialog.findChildren(QLabel))
    dialog.unprotect_button.click()
    assert dialog.answer == "unprotect"
    dialog = ProtectedDialog("/x/y.txt")
    dialog.skip_button.menu().actions()[1].trigger()
    assert dialog.answer == "skip_all"
    dialog = ProtectedDialog("/x/y.txt")
    dialog.unprotect_button.menu().actions()[1].trigger()
    assert dialog.answer == "unprotect_all"
    dialog = ProtectedDialog("/x/y.txt")
    dialog.reject()
    assert dialog.answer is None
