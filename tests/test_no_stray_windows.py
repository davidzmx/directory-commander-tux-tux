"""Al arrancar o abrir una pestaña no debe asomar ninguna ventana suelta: un widget sin padre que se muestra parpadea como ventana propia."""
import pytest
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication

from directory_commander_tux_tux.core.config import Config
from directory_commander_tux_tux.ui.file_view import Breadcrumb
from directory_commander_tux_tux.ui.main_window import MainWindow


class ShownWindows(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.shown: list[str] = []

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Show and obj.isWidgetType() and obj.isWindow() and not isinstance(obj, MainWindow):
            self.shown.append(f"{type(obj).__name__} '{obj.objectName()}'")
        return False


@pytest.fixture
def qapp_offscreen():
    return QApplication.instance() or QApplication([])


def test_the_path_bar_dropdown_is_never_a_window_of_its_own(qapp_offscreen):
    crumb = Breadcrumb()
    assert not crumb._overflow_button.isWindow()
    assert crumb._overflow_button.isVisibleTo(crumb)


def test_starting_and_opening_a_tab_show_only_the_main_window(qapp_offscreen, tmp_path, monkeypatch):
    monkeypatch.setenv("DIRECTORY_COMMANDER_TUX_TUX_CONFIG", str(tmp_path / "cfg"))
    watcher = ShownWindows()
    qapp_offscreen.installEventFilter(watcher)
    try:
        main = MainWindow(Config(), [str(tmp_path), str(tmp_path)])
        main.show()
        QApplication.processEvents()
        main.groups[0].add_tab(str(tmp_path))
        QApplication.processEvents()
    finally:
        qapp_offscreen.removeEventFilter(watcher)
    assert watcher.shown == []
    main.close()
    main.deleteLater()
    QApplication.processEvents()
