"""Si Windows no da el icono de un archivo una vez, no se queda sin icono toda esa extensión hasta reiniciar."""
from PySide6.QtGui import QIcon

from directory_commander_tux_tux.core.listing import entry_from_path
from directory_commander_tux_tux.ui import model
from tests.test_ui import app  # noqa: F401 - fixture


def test_a_blank_icon_is_not_remembered_for_the_whole_extension(app, tmp_path, monkeypatch):
    video = tmp_path / "capitulo.zzvideo"
    video.write_bytes(b"x")
    entry = entry_from_path(str(video))
    from PySide6.QtWidgets import QFileIconProvider
    real = model._icons.icon
    monkeypatch.setattr(model, "_file_icon", real(QFileIconProvider.IconType.File))  # el genérico, ya preparado
    failing = {"times": 1}

    def flaky(info):
        if failing["times"]:
            failing["times"] -= 1
            return QIcon()  # como cuando el sistema está ocupado y no lo da
        return real(info)

    monkeypatch.setattr(model._icons, "icon", flaky)
    model._ext_cache.pop("zzvideo", None)
    first = model.icon_for(entry)
    assert model.has_visible_pixels(first)  # mientras, el genérico, que se ve
    assert "zzvideo" not in model._ext_cache
    second = model.icon_for(entry)
    assert model.has_visible_pixels(second) and "zzvideo" in model._ext_cache  # la siguiente vez sí lo da, y se guarda
