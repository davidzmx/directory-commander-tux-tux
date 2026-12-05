"""Los favoritos que son uniones (junctions) o enlaces se ven y se abren como cualquier carpeta; uno que no está se puede pulsar y dice por qué."""
import os
import shutil
import subprocess
import sys

import pytest
from PySide6.QtWidgets import QMenu, QMessageBox

from directory_commander_tux_tux.core import listing
from directory_commander_tux_tux.core.i18n import tr
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures


def make_junction(link, target) -> None:
    if sys.platform == "win32":  # una unión de Windows no pide ser administrador, a diferencia de un enlace simbólico
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


def test_a_folder_reached_through_a_junction_is_present(tmp_path, monkeypatch):
    target = tmp_path / "datos" / "salida"
    target.mkdir(parents=True)
    link = tmp_path / "atajo"
    make_junction(link, target)
    assert listing.path_present(str(link)) and listing.path_states([str(link)]) == {str(link): True}
    # Aunque os.path.exists se equivoque con la unión, como pasa con algunas versiones de Python, sigue contando.
    monkeypatch.setattr(listing.os.path, "exists", lambda path: False)
    assert listing.path_present(str(link))
    monkeypatch.undo()
    shutil.rmtree(target)  # la unión se queda apuntando a nada: se puede intentar abrir, y se dirá por qué no
    assert listing.path_present(str(link))
    assert not listing.path_present(str(tmp_path / "no-existe"))


def _menu_entry(window, label):
    menu = QMenu()
    window._populate_favorites(menu)
    return menu, next(action for action in menu.actions() if action.text().replace("&&", "&") == label)


def test_favorites_are_clickable_and_say_where_they_are(window, tree, monkeypatch):
    left, _right = tree
    gone = str(left / "ya no existe")
    window.config["favorites"] = [{"label": "Aquí", "path": str(left)}, {"label": "Perdida", "path": gone}]
    menu, here = _menu_entry(window, "Aquí")
    assert here.isEnabled() and menu.toolTipsVisible()
    assert here.toolTip().startswith(str(left))
    # La fecha de creación, donde el sistema la da: Linux no la da en os.stat.
    has_date = hasattr(os.stat(left), "st_birthtime") or sys.platform == "win32"
    assert (tr("Fecha de creación: {date}", date="").strip() in here.toolTip()) == has_date
    _menu, lost = _menu_entry(window, "Perdida")
    assert lost.isEnabled() and tr("No se encuentra esta carpeta") in lost.toolTip()  # se puede pulsar
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args[2]))
    before = window.source.path
    lost.trigger()
    assert warned and gone in warned[0] and window.source.path == before  # dice por qué y no se mueve


@pytest.mark.skipif(sys.platform != "win32", reason="las uniones son de Windows")
def test_a_favorite_junction_opens_its_folder(window, tree):
    left, _right = tree
    link = left / "salida enlazada"
    make_junction(link, left / "subcarpeta")
    window.config["favorites"] = [{"label": "Salida", "path": str(link)}]
    _menu, entry = _menu_entry(window, "Salida")
    assert entry.isEnabled()
    entry.trigger()
    assert wait_until(lambda: window.source.path == str(link) and window.source.model.rowCount() == 1)  # c.txt, de la carpeta de destino
