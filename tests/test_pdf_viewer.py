"""El visor de PDF y la firma con imagen: «Mis firmas», colocar, mover, cambiar el tamaño, deshacer, en todas las páginas,
guardar, y cómo se abre desde la lista."""
import os

import pytest
from PySide6.QtCore import QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

pdfium = pytest.importorskip("pypdfium2")

from directory_commander_tux_tux.ui import signatures  # noqa: E402
from directory_commander_tux_tux.ui.dialogs import PreferencesDialog  # noqa: E402
from tests.test_pdf_sign import is_red, is_white, make_pdf, pixel  # noqa: E402
from tests.test_ui import app, entry_from_path, tree, wait_until, window  # noqa: E402,F401 - fixtures


def run_events(milliseconds: int = 50) -> None:
    """Con el bucle de eventos de verdad: el hilo que dibuja las páginas necesita que el principal suelte el intérprete."""
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def scanned_signature(path, background=QColor(247, 245, 240)):
    """Una firma «escaneada»: trazo azul sobre un fondo casi blanco, con márgenes."""
    image = QImage(400, 160, QImage.Format.Format_RGB32)
    image.fill(background)
    painter = QPainter(image)
    painter.setPen(QPen(QColor(200, 0, 0), 12))
    painter.drawLine(80, 60, 320, 100)
    painter.end()
    image.save(str(path))
    return path


# ------------------------------------------------------------------ mis firmas
def test_the_add_button_asks_for_the_image_and_its_name(app, tmp_path, monkeypatch):
    """Al pulsar «Añadir…», Qt manda si el botón está marcado: no debe tomarse por la ruta de la imagen."""
    from PySide6.QtWidgets import QPushButton

    scan = scanned_signature(tmp_path / "scan.png")
    folder = tmp_path / "firmas"
    dialog = signatures.SignaturesDialog(str(folder))
    asked = []
    monkeypatch.setattr(signatures.QFileDialog, "getOpenFileName", lambda *args, **kwargs: asked.append("imagen") or (str(scan), ""))
    monkeypatch.setattr(signatures.QInputDialog, "getText", lambda *args, **kwargs: asked.append(kwargs.get("text")) or ("Mía", True))
    button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Añadir…")
    button.click()
    assert asked == ["imagen", "scan"]  # primero la imagen y luego el nombre, que propone el del archivo
    assert [signatures.display_name(path) for path in signatures.list_signatures(str(folder))] == ["Mía"]
    dialog.deleteLater()


def test_adding_a_signature_clears_the_background_and_crops_it(app, tmp_path):
    folder = tmp_path / "firmas"
    path = signatures.add_signature(str(folder), str(scanned_signature(tmp_path / "scan.png")), "Mía")
    assert signatures.list_signatures(str(folder)) == [path] and signatures.display_name(path) == "Mía"
    image = QImage(path).convertToFormat(QImage.Format.Format_ARGB32)
    assert image.width() < 300 and image.height() < 100  # recortada a lo dibujado
    assert image.pixelColor(0, 0).alpha() == 0  # el fondo, transparente
    assert image.pixelColor(image.width() // 2, image.height() // 2).alpha() > 200  # el trazo, no
    second = signatures.add_signature(str(folder), str(tmp_path / "scan.png"), "Mía")
    assert signatures.display_name(second) == "Mía 2"  # no pisa la otra
    renamed = signatures.rename_signature(second, "Iniciales")
    assert signatures.display_name(renamed) == "Iniciales" and not os.path.exists(second)
    with pytest.raises(OSError):
        signatures.add_signature(str(folder), str(tmp_path / "no existe.png"), "x")


def test_keeping_the_background_when_asked(app, tmp_path):
    path = signatures.add_signature(str(tmp_path / "firmas"), str(scanned_signature(tmp_path / "scan.png")), "Con fondo", clear_background=False)
    assert QImage(path).pixelColor(0, 0).alpha() == 255


def test_the_pixels_go_to_the_core_as_bgra(app):
    image = QImage(3, 2, QImage.Format.Format_ARGB32)
    image.fill(QColor(255, 0, 0, 255))
    data = signatures.signature_image(image)
    assert (data.width, data.height) == (3, 2) and data.bgra == bytes([0, 0, 255, 255]) * 6


# ------------------------------------------------------------------ visor
@pytest.fixture
def document(tmp_path):
    path = tmp_path / "contrato.pdf"
    make_pdf(path, [(400, 500, 0, None), (400, 500, 0, None), (500, 400, 90, None)])
    return path


@pytest.fixture
def viewer(app, tmp_path, document):
    from directory_commander_tux_tux.ui.pdf_viewer import PdfViewer

    folder = tmp_path / "firmas"
    red = QImage(40, 20, QImage.Format.Format_ARGB32)
    red.fill(QColor(255, 0, 0))
    folder.mkdir()
    red.save(str(folder / "Roja.png"))
    shown = PdfViewer(str(document), str(folder))
    shown.resize(800, 700)
    shown.show()
    run_events(100)
    yield shown
    shown.placements = []  # sin preguntar al cerrar
    shown.close()


def click_page(viewer, page, x, y, modifiers=Qt.KeyboardModifier.NoModifier):
    if page not in viewer.canvas.visible_pages():
        viewer.canvas.go_to(page)
    rect = viewer.canvas.page_rect(page)
    point = QPoint(round(rect.left() + x * viewer.canvas.scale), round(rect.top() + y * viewer.canvas.scale))
    QTest.mouseClick(viewer.canvas.viewport(), Qt.MouseButton.LeftButton, modifiers, point)
    return point


def test_the_viewer_shows_every_page_and_draws_them(viewer):
    assert viewer.sizes == [(400.0, 500.0), (400.0, 500.0), (400.0, 500.0)]  # la girada, como se ve
    assert viewer.pages.maximum() == 3 and viewer.thumbnails.count() == 3
    assert wait_until(lambda: (run_events(20), 0 in viewer.canvas._cache)[1])
    viewer.canvas.go_to(2)
    assert viewer.canvas.current_page() == 2
    viewer.set_zoom(200.0)
    assert abs(viewer.canvas.scale - 2 * 96 / 72) < 1e-6
    viewer.zoom_by(-1)
    assert viewer.zoom.currentData() == 150.0


def test_page_thumbnails_are_big_from_the_start(viewer):
    """Antes medía la primera sin imagen y todas se quedaban en una raya."""
    from directory_commander_tux_tux.ui.pdf_viewer import THUMB

    first = viewer.thumbnails.visualItemRect(viewer.thumbnails.item(0))
    assert first.height() >= THUMB and first.width() >= THUMB * 400 / 500  # la hoja en blanco, con su forma, mientras llega
    assert wait_until(lambda: (run_events(20), viewer.thumbnails.item(0).icon().availableSizes())[1])
    assert viewer.thumbnails.visualItemRect(viewer.thumbnails.item(0)).height() >= THUMB


def test_the_sign_menu_shows_each_signature_big_enough_to_tell_them_apart(viewer):
    from PySide6.QtWidgets import QWidgetAction

    from directory_commander_tux_tux.ui.pdf_viewer import SIGNATURE_PREVIEW

    viewer._fill_sign_menu()
    first = viewer.sign_menu.actions()[0]
    assert isinstance(first, QWidgetAction) and first.text() == "Roja"
    button = first.defaultWidget()
    assert button.iconSize() == SIGNATURE_PREVIEW and button.text() == "Roja"  # un icono de menú son 16 píxeles
    button.click()
    assert viewer.placing is not None  # elegirla empieza a colocarla
    viewer.cancel_placing()
    first.trigger()  # también con el teclado
    assert viewer.placing is not None
    viewer.cancel_placing()


def test_selecting_a_signature_does_not_blank_the_next_page(viewer):
    """Las esquinas de la firma elegida se rellenan de blanco: ese relleno no debe quedarse para el borde de las páginas siguientes."""
    from directory_commander_tux_tux.ui.pdf_viewer import GAP

    canvas = viewer.canvas
    page = QImage(10, 10, QImage.Format.Format_RGB32)
    page.fill(QColor(30, 30, 90))
    canvas._cache[1] = (canvas.render_scale(), page)  # la página 2 ya dibujada, oscura
    viewer.start_placing(signatures.list_signatures(viewer.signatures_folder)[0])
    viewer.place(viewer.new_placement(0, QPointF(200, 470)))  # abajo de la primera, y queda elegida
    assert canvas.selected == 0
    run_events(100)  # que acabe de colocarse la ventana: al cambiar de tamaño vuelve al principio de la página
    canvas.verticalScrollBar().setValue(int(canvas._rects[1].top() - canvas.viewport().height() / 2))
    canvas._cache[1] = (canvas.render_scale(), page)
    shot = canvas.viewport().grab().toImage()  # se dibuja ya, sin esperar al bucle de eventos
    second = canvas.page_rect(1)
    assert second.top() + GAP < canvas.viewport().height()
    color = QColor(shot.pixel(int(second.center().x()), int(second.top()) + 20))
    assert (color.red(), color.green(), color.blue()) == (30, 30, 90)


def test_placing_moving_resizing_and_undoing_a_signature(viewer):
    path = signatures.list_signatures(viewer.signatures_folder)[0]
    viewer.start_placing(path)
    click_page(viewer, 0, 200, 250)
    assert len(viewer.placements) == 1 and viewer.placing is None and viewer.canvas.selected == 0
    placed = viewer.placements[0]
    assert abs(placed.x + placed.width / 2 - 200) < 1 and abs(placed.y + placed.height / 2 - 250) < 1
    assert abs(placed.width / placed.height - 2) < 0.01 and "*" in viewer.windowTitle()
    # moverla
    start = click_page(viewer, 0, 200, 250)
    canvas = viewer.canvas
    end = QPoint(start.x() + round(50 * canvas.scale), start.y() + round(20 * canvas.scale))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(canvas.viewport(), end)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    moved = viewer.placements[0]
    assert abs(moved.x - placed.x - 50) < 2 and abs(moved.y - placed.y - 20) < 2
    # cambiar el tamaño por la esquina de abajo a la derecha, sin deformarla
    area = canvas.to_view(0, moved.rect())
    corner = area.bottomRight().toPoint()
    bigger = QPoint(corner.x() + round(40 * canvas.scale), corner.y())
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, corner)
    QTest.mouseMove(canvas.viewport(), bigger)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, bigger)
    resized = viewer.placements[0]
    assert resized.width > moved.width + 30 and abs(resized.width / resized.height - 2) < 0.01
    # deshacer: el tamaño, el movimiento y la colocación
    viewer.undo()
    assert abs(viewer.placements[0].width - moved.width) < 0.01
    viewer.undo()
    viewer.undo()
    assert viewer.placements == []


def test_esc_cancels_placing_and_delete_removes(viewer):
    path = signatures.list_signatures(viewer.signatures_folder)[0]
    viewer.start_placing(path)
    viewer.cancel_placing()
    click_page(viewer, 0, 100, 100)
    assert viewer.placements == [] and viewer.placing is None
    viewer.start_placing(path)
    click_page(viewer, 0, 100, 100)
    viewer.remove_selected()
    assert viewer.placements == []


def test_the_same_signature_on_every_page(viewer):
    viewer.start_placing(signatures.list_signatures(viewer.signatures_folder)[0])
    click_page(viewer, 0, 350, 450)
    viewer.on_all_pages()
    assert sorted(placed.page for placed in viewer.placements) == [0, 1, 2]
    assert len({(round(placed.x), round(placed.y)) for placed in viewer.placements}) == 1
    viewer.undo()
    assert len(viewer.placements) == 1


def test_saving_writes_a_signed_copy_and_shows_it(viewer, document, tmp_path, monkeypatch):
    viewer.start_placing(signatures.list_signatures(viewer.signatures_folder)[0])
    click_page(viewer, 2, 100, 100)  # en la página girada
    placed = viewer.placements[0]
    target = tmp_path / "contrato (firmado).pdf"
    before = document.read_bytes()
    assert viewer.save_signed(str(target))
    assert document.read_bytes() == before  # el original, igual
    center = (placed.x + placed.width / 2, placed.y + placed.height / 2)
    assert is_red(pixel(target, 2, *center)) and is_white(pixel(target, 2, placed.x - 5, center[1]))
    assert viewer.path == os.path.normpath(str(target)) and viewer.placements == [] and "*" not in viewer.windowTitle()


def test_the_save_button_asks_where_and_saves(viewer, document, tmp_path, monkeypatch):
    """Pulsado de verdad: `clicked` manda si el botón está marcado, y no debe tomarse por el archivo de destino."""
    from directory_commander_tux_tux.ui import pdf_viewer

    viewer.start_placing(signatures.list_signatures(viewer.signatures_folder)[0])
    click_page(viewer, 0, 100, 100)
    target = tmp_path / "elegido.pdf"
    asked = []
    monkeypatch.setattr(pdf_viewer.QFileDialog, "getSaveFileName", lambda parent, title, suggested, filter: asked.append(suggested) or (str(target), ""))
    viewer.save_button.click()
    assert asked and asked[0].endswith("contrato (firmado).pdf") and target.exists()
    assert viewer.path == os.path.normpath(str(target)) and viewer.placements == []


def test_every_toolbar_button_can_be_pressed(viewer, monkeypatch):
    """Ningún botón de la barra debe fallar al pulsarlo: los errores dentro de una señal no paran la prueba, así que se recogen aparte."""
    import sys

    from PySide6.QtWidgets import QToolButton

    from directory_commander_tux_tux.ui import pdf_viewer

    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, value, trace: errors.append(value))
    monkeypatch.setattr(pdf_viewer.QFileDialog, "getSaveFileName", lambda *args, **kwargs: ("", ""))  # se cancela
    monkeypatch.setattr(pdf_viewer.QMessageBox, "question", lambda *args, **kwargs: pdf_viewer.QMessageBox.StandardButton.No)
    viewer.start_placing(signatures.list_signatures(viewer.signatures_folder)[0])
    click_page(viewer, 0, 100, 100)  # con una firma puesta y elegida, todos están activos
    # También los que no caben y quedan tras «»»; no el de ese menú, que es de Qt.
    buttons = [button for button in viewer.findChildren(QToolButton)
               if button.isEnabled() and button.menu() is None and button.objectName() != "qt_toolbar_ext_button"]
    assert viewer.save_button in buttons and viewer.remove_button in buttons
    for button in buttons:
        button.click()
        run_events(10)
    assert errors == []


def test_closing_with_unsaved_signatures_asks(viewer, monkeypatch):
    viewer.start_placing(signatures.list_signatures(viewer.signatures_folder)[0])
    click_page(viewer, 0, 100, 100)
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Cancel)
    viewer.close()
    assert viewer.isVisible()  # se quedó abierto
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Discard)
    viewer.close()
    assert not viewer.isVisible()


def test_searching_text_finds_and_counts_matches(app, tmp_path):
    from PySide6.QtGui import QFont, QPageSize, QPdfWriter

    from directory_commander_tux_tux.ui.pdf_viewer import PdfViewer

    path = tmp_path / "texto.pdf"
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A6))
    writer.setResolution(72)
    painter = QPainter(writer)
    painter.setFont(QFont("Arial", 12))
    painter.drawText(20, 40, "hola mundo hola")
    writer.newPage()
    painter.drawText(20, 40, "adiós hola")
    painter.end()
    shown = PdfViewer(str(path), str(tmp_path / "firmas"))
    shown.show()
    run_events(50)
    shown.find.setText("hola")
    shown.find_next(1)
    if not shown._matches:
        pytest.skip("sin fuentes para escribir texto en el PDF de prueba")
    assert shown.find_status.text() == "1 / 3" and [page for page, _rects in shown._matches] == [0, 0, 1]
    shown.find_next(-1)
    assert shown.find_status.text() == "3 / 3"
    shown.find.setText("nada de esto")
    shown.find_next(1)
    assert shown.find_status.text() == "Sin resultados"
    shown.close()


# ------------------------------------------------------------------ desde la lista
def test_a_pdf_opens_in_the_viewer_or_with_the_system(window, tmp_path, monkeypatch):
    from directory_commander_tux_tux.ui.pdf_viewer import PdfViewer

    path = tmp_path / "doc.pdf"
    make_pdf(path, [(300, 300, 0, None)])
    opened = []
    monkeypatch.setattr("PySide6.QtGui.QDesktopServices.openUrl", lambda url: opened.append(url) or True)
    window.source.open_entry(entry_from_path(str(path)))
    viewers = window.findChildren(PdfViewer)
    assert len(viewers) == 1 and not opened and viewers[0].path == os.path.normpath(str(path))
    window.source.open_entry(entry_from_path(str(path)))
    assert len(window.findChildren(PdfViewer)) == 1  # el mismo, al frente
    viewers[0].close()
    window.run_command("Set OPENPDF=system")
    assert window.config["open_pdf"] == "system"
    window.source.open_entry(entry_from_path(str(path)))
    assert opened
    window.run_command("Set OPENPDF=Toggle")
    assert window.config["open_pdf"] == "viewer"
    with pytest.raises(ValueError):
        window._set_openpdf("quizás")


def test_sign_from_the_context_menu_asks_for_a_signature_first(window, tmp_path, monkeypatch):
    from directory_commander_tux_tux.ui import pdf_viewer

    path = tmp_path / "doc.pdf"
    make_pdf(path, [(300, 300, 0, None)])
    monkeypatch.setenv("DIRECTORY_COMMANDER_TUX_TUX_CONFIG", str(tmp_path / "cfg"))
    managed = []
    monkeypatch.setattr(pdf_viewer.PdfViewer, "manage_signatures", lambda self: managed.append(True))
    window.config.directory = str(tmp_path / "cfg")
    assert window.open_pdf_viewer(str(path), sign=True)
    assert managed == [True]  # sin firmas guardadas, primero «Mis firmas»
    for shown in window.findChildren(pdf_viewer.PdfViewer):
        shown.close()


def test_preferences_choose_how_pdfs_open(window):
    dialog = PreferencesDialog(window.config)
    assert dialog.open_pdf.currentData() == "viewer"
    dialog.open_pdf.setCurrentIndex(dialog.open_pdf.findData("system"))
    dialog.apply_to(window.config)
    assert window.config["open_pdf"] == "system"
