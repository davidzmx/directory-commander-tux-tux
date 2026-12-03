"""Miniaturas y vista previa de PDF, dibujadas con PDFium."""
import os
import zipfile

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QFont, QPageSize, QPainter, QPdfWriter

from directory_commander_tux_tux.core.listing import entry_from_path
from directory_commander_tux_tux.ui import hover_card, model, pdf_render
from directory_commander_tux_tux.ui.hover_card import HoverCard
from directory_commander_tux_tux.ui.preview import PreviewPane
from tests.test_ui import app, wait_until  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(not pdf_render.available(), reason="sin pypdfium2")
BLUE, RED = "#2e86de", "#e74c3c"


def make_pdf(path, colors=(BLUE, RED)) -> str:
    """Un PDF con una página por color: la franja de arriba de cada una es de ese color."""
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    painter = QPainter(writer)
    for number, color in enumerate(colors):
        if number:
            writer.newPage()
        painter.fillRect(0, 0, writer.width(), writer.height() // 3, QColor(color))
        painter.setFont(QFont("Arial", 30))
        painter.drawText(400, 3000, f"Página {number + 1}")
    painter.end()
    return str(path)


def top_color(image) -> str:
    image = image.toImage() if hasattr(image, "toImage") else image
    return image.pixelColor(image.width() // 2, max(2, image.height() // 12)).name()


def test_pages_are_drawn_from_a_file_or_from_memory(app, tmp_path):
    path = make_pdf(tmp_path / "doc.pdf")
    first = pdf_render.render(path, 0, 200)
    assert first.count == 2 and first.index == 0 and max(first.image.width(), first.image.height()) == 200
    assert top_color(first.image) == BLUE
    second = pdf_render.render(open(path, "rb").read(), 5, 300)  # una página que no existe: la última
    assert second.index == 1 and top_color(second.image) == RED
    assert pdf_render.page_count(path) == 2
    broken = tmp_path / "roto.pdf"
    broken.write_bytes(b"%PDF-1.4 esto no es un PDF")
    assert pdf_render.render(str(broken)) is None and pdf_render.page_count(str(broken)) == 0
    sheet = pdf_render.as_sheet(first.image)
    assert sheet.pixelColor(0, sheet.height() // 2).alpha() == 255 and sheet.pixelColor(0, sheet.height() // 2) != QColor("white")  # su borde


def test_thumbnails_show_the_first_page(app, tmp_path):
    path = make_pdf(tmp_path / "doc.pdf")
    files = model.FileModel()
    files.thumb_size = 128
    entry = entry_from_path(path)
    assert files._pdf_preview(entry) is None  # se pide en segundo plano
    key = ("pdf", path, entry.mtime, entry.size, 128)
    assert wait_until(lambda: key in model._pdf_thumbs)
    icon = model._pdf_thumbs[key]
    assert icon and top_color(icon.pixmap(128, 128)) == BLUE
    assert files._pdf_preview(entry) is icon  # la segunda vez, de lo recordado


def test_without_pdfium_pdfs_keep_their_icon(app, tmp_path, monkeypatch):
    path = make_pdf(tmp_path / "doc.pdf")
    monkeypatch.setattr(pdf_render, "pdfium", None)
    files = model.FileModel()
    files.show_thumbnails = True
    assert files._thumbnail(entry_from_path(path)) is None and pdf_render.render(path) is None


def test_the_preview_pane_turns_pages(app, tmp_path):
    path = make_pdf(tmp_path / "doc.pdf")
    preview = PreviewPane()
    preview.resize(400, 500)
    preview.show()
    try:
        preview.show_entry(entry_from_path(path))
        assert wait_until(lambda: preview.stack.currentWidget() is preview.image and preview.pdf_bar.isVisible())
        assert top_color(preview.image.pixmap()) == BLUE and "2" in preview.title.text()
        assert not preview.pdf_back.isEnabled() and preview.pdf_forward.isEnabled()
        preview.pdf_forward.click()
        assert wait_until(lambda: top_color(preview.image.pixmap()) == RED)
        assert preview.pdf_back.isEnabled() and not preview.pdf_forward.isEnabled()
        single = make_pdf(tmp_path / "una.pdf", (RED,))
        preview.show_entry(entry_from_path(single))  # de una sola página: sin botones
        assert wait_until(lambda: preview._pdf is not None and preview._pdf[0].path == single)
        assert not preview.pdf_bar.isVisible()
        broken = tmp_path / "roto.pdf"
        broken.write_bytes(b"%PDF-1.4 esto no es un PDF")
        preview.show_entry(entry_from_path(str(broken)))
        assert wait_until(lambda: preview.stack.currentWidget() is preview.info and "contraseña" in preview.info.text())
    finally:
        preview.close()


def test_a_pdf_inside_a_zip_is_shown_without_extracting_it(app, tmp_path):
    from directory_commander_tux_tux.core.listing import list_dir
    source = make_pdf(tmp_path / "doc.pdf")
    zipped = tmp_path / "docs.zip"
    with zipfile.ZipFile(zipped, "w") as handle:
        handle.write(source, "dentro/doc.pdf")
    member = next(e for e in list_dir(os.path.join(str(zipped), "dentro")) if e.name == "doc.pdf")
    assert member.in_archive
    preview = PreviewPane()
    preview.resize(400, 500)
    preview.show()
    try:
        preview.show_entry(member)
        assert wait_until(lambda: preview.stack.currentWidget() is preview.image and top_color(preview.image.pixmap()) == BLUE)
    finally:
        preview.close()


def test_the_hover_card_shows_the_first_page_and_the_page_count(app, tmp_path):
    hover_card._thumb_cache.clear()
    path = make_pdf(tmp_path / "doc.pdf")
    card = HoverCard()
    try:
        card.show_for(entry_from_path(path), QPoint(100, 100))
        assert wait_until(lambda: card.thumb.pixmap() is not None and top_color(card.thumb.pixmap()) == BLUE)
        texts = [card.form.itemAt(i).widget().text() for i in range(card.form.count()) if card.form.itemAt(i).widget() is not None]
        assert any(text.startswith("Páginas") or text.startswith("Pages") for text in texts) and "2" in texts
    finally:
        card.dismiss()
