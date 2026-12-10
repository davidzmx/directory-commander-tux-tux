"""El ratón en las terminales integradas: los programas que lo piden (vim, htop, mc…) reciben los clics, los arrastres y la
rueda; con Mayús, o si no lo piden, el ratón selecciona texto como siempre."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from directory_commander_tux_tux.core.vt_screen import Screen
from directory_commander_tux_tux.ui.terminal import TerminalView
from tests.test_terminal import FakeSession


# ------------------------------------------------------------------ el emulador
def test_programs_turn_the_mouse_modes_on_and_off():
    screen = Screen(80, 24)
    assert screen.mouse_mode == 0 and not screen.mouse_sgr
    screen.feed_text("\x1b[?1000h\x1b[?1006h")
    assert screen.mouse_mode == 1000 and screen.mouse_sgr
    screen.feed_text("\x1b[?1002h")
    assert screen.mouse_mode == 1002
    screen.feed_text("\x1b[?1000l")  # apagar otro modo no apaga el que está activo
    assert screen.mouse_mode == 1002
    screen.feed_text("\x1b[?1002l\x1b[?1006l")
    assert screen.mouse_mode == 0 and not screen.mouse_sgr
    screen.feed_text("\x1b[?1003h\x1bc")  # un reset lo apaga todo
    assert screen.mouse_mode == 0


def test_mouse_reports_in_both_formats():
    screen = Screen(300, 50)
    screen.feed_text("\x1b[?1000h")
    assert screen.mouse_report(0, 12, 5) == b"\x1b[M" + bytes([32, 32 + 12, 32 + 5])
    assert screen.mouse_report(2, 12, 5, release=True) == b"\x1b[M" + bytes([32 + 3, 32 + 12, 32 + 5])  # soltar: botón 3
    assert screen.mouse_report(0, 250, 5) == b""  # más allá de la columna 223 no cabe en el formato antiguo
    screen.feed_text("\x1b[?1006h")
    assert screen.mouse_report(0, 250, 5) == b"\x1b[<0;250;5M"
    assert screen.mouse_report(2, 3, 4, release=True) == b"\x1b[<2;3;4m"  # SGR sí dice qué botón se soltó
    assert screen.mouse_report(0, 3, 4, motion=True) == b"\x1b[<32;3;4M"
    assert screen.mouse_report(65 + 16, 1, 1) == b"\x1b[<81;1;1M"  # rueda abajo con Ctrl


# ------------------------------------------------------------------ en la terminal
@pytest.fixture
def view(monkeypatch):
    QApplication.instance() or QApplication([])
    FakeSession.instances = []
    monkeypatch.setattr(TerminalView, "session_factory", FakeSession)
    terminal = TerminalView(lambda: ".")
    terminal.resize(640, 400)
    terminal.show()
    QTest.qWait(50)
    assert FakeSession.instances, "la terminal no arrancó su sesión"
    session = FakeSession.instances[-1]
    terminal.session_ = session
    yield terminal
    terminal.close()
    terminal.deleteLater()


def at(view, column: int, row: int) -> QPoint:
    """El centro de la celda (column, row), contando desde 1."""
    return QPoint(int((column - 0.5) * view._cell_width), int((row - 0.5) * view._cell_height))


def test_clicks_go_to_the_program_that_asked_for_the_mouse(view):
    session = view.session_
    view.screen_.feed_text("\x1b[?1049h\x1b[?1000h\x1b[?1006h")
    session.sent = b""
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 5, 3))
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 5, 3))
    assert session.sent == b"\x1b[<0;5;3M\x1b[<0;5;3m"
    assert view._selection is None  # no se seleccionó nada
    session.sent = b""
    QTest.mousePress(view.viewport(), Qt.MouseButton.RightButton, Qt.KeyboardModifier.ControlModifier, at(view, 2, 1))
    assert session.sent == b"\x1b[<18;2;1M"  # derecho (2) con Ctrl (16)
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.RightButton, Qt.KeyboardModifier.ControlModifier, at(view, 2, 1))


def test_drags_are_sent_only_when_the_program_wants_them(view):
    session = view.session_
    view.screen_.feed_text("\x1b[?1000h\x1b[?1006h")
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 1, 1))
    session.sent = b""
    QTest.mouseMove(view.viewport(), at(view, 4, 2))
    assert session.sent == b""  # con 1000, solo clics
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 4, 2))
    view.screen_.feed_text("\x1b[?1002h")
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 1, 1))
    session.sent = b""
    QTest.mouseMove(view.viewport(), at(view, 4, 2))
    QTest.mouseMove(view.viewport(), at(view, 4, 2))  # la misma celda no se repite
    assert session.sent == b"\x1b[<32;4;2M"  # arrastre con el izquierdo
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 4, 2))


def test_the_wheel_goes_to_the_program_as_buttons_64_and_65(view):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QWheelEvent
    session = view.session_
    view.screen_.feed_text("\x1b[?1000h\x1b[?1006h")
    session.sent = b""
    position = QPointF(at(view, 3, 2))
    event = QWheelEvent(position, QPointF(view.viewport().mapToGlobal(at(view, 3, 2))), QPoint(), QPoint(0, -240),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    view.wheelEvent(event)
    assert session.sent == b"\x1b[<65;3;2M" * 2  # dos pasos hacia abajo


def test_with_shift_or_without_mouse_mode_the_mouse_selects_text(view):
    session = view.session_
    view.screen_.feed_text("hola mundo")
    session.sent = b""
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 1, 1))
    QTest.mouseMove(view.viewport(), at(view, 4, 1))
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at(view, 4, 1))
    assert session.sent == b"" and view._selection is not None  # sin modo de ratón: se selecciona
    view.screen_.feed_text("\x1b[?1000h\x1b[?1006h")
    view._selection = None
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, at(view, 1, 1))
    QTest.mouseMove(view.viewport(), at(view, 4, 1))
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, at(view, 4, 1))
    assert session.sent == b"" and view._selection is not None  # con Mayús, también
