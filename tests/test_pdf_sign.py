"""Firmar un PDF con una imagen: la firma queda donde se vio, en páginas giradas y recortadas, con su transparencia, y el
original no cambia."""
import os

import pytest

pdfium = pytest.importorskip("pypdfium2")

from directory_commander_tux_tux.core import pdf_sign  # noqa: E402
from directory_commander_tux_tux.core.pdf_sign import Placement, SignatureImage, SignError  # noqa: E402

RED = bytes([0, 0, 255, 255])  # BGRA
CLEAR = bytes([0, 0, 0, 0])


def make_pdf(path, pages):
    """`pages`: (ancho, alto, giro, recorte o None)."""
    document = pdfium.PdfDocument.new()
    for width, height, rotation, crop in pages:
        page = document.new_page(width, height)
        if rotation:
            page.set_rotation(rotation)
        if crop:
            page.set_cropbox(*crop)
        page.close()
    document.save(str(path))
    document.close()


def pixel(path, number, x, y, scale=2):
    """El color (r, g, b) del punto (x, y) de la página tal como se ve, en puntos."""
    document = pdfium.PdfDocument(str(path))
    try:
        bitmap = document[number].render(scale=scale, fill_color=(255, 255, 255, 255))
        data = bytes(bitmap.buffer)
        offset = int(y * scale) * bitmap.stride + int(x * scale) * bitmap.n_channels
        blue, green, red = data[offset], data[offset + 1], data[offset + 2]
        return red, green, blue
    finally:
        document.close()


def is_red(color):
    return color[0] > 200 and color[1] < 60 and color[2] < 60


def is_white(color):
    return min(color) > 230


def square(color=RED, side=10):
    return SignatureImage(side, side, color * side * side)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_the_signature_lands_where_it_was_seen_on_rotated_pages(tmp_path, rotation):
    source, target = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(source, [(600, 400, rotation, None)])
    pdf_sign.sign(str(source), str(target), [Placement(0, 100, 50, 80, 40, square())])
    assert is_red(pixel(target, 0, 140, 70))  # el centro de la firma
    for x, y in ((98, 70), (182, 70), (140, 48), (140, 92)):  # justo fuera de cada lado
        assert is_white(pixel(target, 0, x, y)), (rotation, x, y)


def test_a_cropped_page_uses_its_visible_corner(tmp_path):
    source, target = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(source, [(600, 400, 0, (50, 20, 550, 380))])
    pdf_sign.sign(str(source), str(target), [Placement(0, 10, 10, 30, 30, square())])
    assert is_red(pixel(target, 0, 25, 25)) and is_white(pixel(target, 0, 45, 25))


def test_transparent_parts_let_the_page_show_through(tmp_path):
    source, target = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(source, [(300, 300, 0, None)])
    half = (RED * 10 + CLEAR * 10) * 20  # 20 x 20: la mitad izquierda roja y la derecha transparente
    pdf_sign.sign(str(source), str(target), [Placement(0, 0, 0, 100, 100, SignatureImage(20, 20, half))])
    assert is_red(pixel(target, 0, 25, 50)) and is_white(pixel(target, 0, 75, 50))


def test_several_pages_and_signatures_and_the_original_untouched(tmp_path):
    source, target = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(source, [(300, 300, 0, None)] * 3)
    before = source.read_bytes()
    pdf_sign.sign(str(source), str(target), [Placement(0, 10, 10, 20, 20, square()), Placement(2, 200, 200, 20, 20, square()),
                                             Placement(2, 10, 10, 20, 20, square())])
    assert source.read_bytes() == before
    assert is_red(pixel(target, 0, 20, 20)) and is_white(pixel(target, 1, 20, 20))
    assert is_red(pixel(target, 2, 210, 210)) and is_red(pixel(target, 2, 20, 20))
    assert target.read_bytes().startswith(before)  # incremental: lo de antes, intacto, y los cambios detrás


def test_signing_over_the_same_file_replaces_it(tmp_path):
    source = tmp_path / "a.pdf"
    make_pdf(source, [(300, 300, 0, None)])
    pdf_sign.sign(str(source), str(source), [Placement(0, 10, 10, 20, 20, square())])
    assert is_red(pixel(source, 0, 20, 20))
    assert [name for name in os.listdir(tmp_path) if name != "a.pdf"] == []  # sin temporales olvidados


def test_errors_are_explained(tmp_path):
    source = tmp_path / "a.pdf"
    make_pdf(source, [(300, 300, 0, None)])
    with pytest.raises(SignError):
        pdf_sign.sign(str(source), str(tmp_path / "b.pdf"), [])
    with pytest.raises(SignError):
        pdf_sign.sign(str(source), str(tmp_path / "b.pdf"), [Placement(5, 0, 0, 10, 10, square())])
    (tmp_path / "roto.pdf").write_bytes(b"no es un pdf")
    with pytest.raises(SignError):
        pdf_sign.sign(str(tmp_path / "roto.pdf"), str(tmp_path / "b.pdf"), [Placement(0, 0, 0, 10, 10, square())])
    assert not (tmp_path / "b.pdf").exists()


def test_the_signed_name_never_overwrites(tmp_path):
    path = tmp_path / "contrato.pdf"
    assert pdf_sign.signed_name(str(path)) == str(tmp_path / "contrato (firmado).pdf")
    (tmp_path / "contrato (firmado).pdf").write_bytes(b"")
    assert pdf_sign.signed_name(str(path)) == str(tmp_path / "contrato (firmado 2).pdf")
