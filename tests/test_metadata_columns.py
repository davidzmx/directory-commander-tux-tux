"""Columnas de metadatos: lo que se lee de cada foto, vídeo o canción, cómo se muestra, cómo se ordena y cómo se eligen."""
import os
import struct
import time

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QMenu

from directory_commander_tux_tux.core import file_metadata, folder_formats
from directory_commander_tux_tux.ui.model import COLUMNS
from tests.test_media import id3_frame, mp3_bytes
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures

COLUMN_INDEX = {key: index for index, (key, _label) in enumerate(COLUMNS)}


def tiff_block(make: str, model: str, taken: str, little: bool = True) -> bytes:
    """Un EXIF mínimo: marca y modelo en el primer bloque, y la fecha de captura en el suyo propio."""
    order = "<" if little else ">"
    texts = [make.encode() + b"\0", model.encode() + b"\0", taken.encode() + b"\0"]
    ifd0 = 8
    exif_ifd = ifd0 + 2 + 3 * 12 + 4
    data_start = exif_ifd + 2 + 12 + 4
    offsets = [data_start, data_start + len(texts[0]), data_start + len(texts[0]) + len(texts[1])]
    out = (b"II" if little else b"MM") + struct.pack(order + "HI", 42, ifd0)

    def text_entry(tag: int, index: int) -> bytes:
        # Hasta cuatro bytes, el texto va en la propia entrada en lugar de su posición, como manda EXIF.
        value = texts[index].ljust(4, b"\0") if len(texts[index]) <= 4 else struct.pack(order + "I", offsets[index])
        return struct.pack(order + "HHI", tag, 2, len(texts[index])) + value

    out += struct.pack(order + "H", 3) + text_entry(0x010F, 0) + text_entry(0x0110, 1)
    out += struct.pack(order + "HHII", 0x8769, 4, 1, exif_ifd) + struct.pack(order + "I", 0)
    out += struct.pack(order + "H", 1) + text_entry(0x9003, 2) + struct.pack(order + "I", 0)
    return out + b"".join(texts)


def photo(path, width=64, height=48, make="Canon", model="Canon EOS 80D", taken="2023:07:14 18:30:05", little=True) -> str:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("teal"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPG")
    jpeg = bytes(buffer.data())
    exif = b"Exif\0\0" + tiff_block(make, model, taken, little)
    segment = b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
    with open(path, "wb") as handle:
        handle.write(jpeg[:2] + segment + jpeg[2:])
    return str(path)


def song(path, title="Canción", artist="Grupo", album="Disco", frames=100) -> str:
    tags = id3_frame(b"TIT2", b"\x03" + title.encode()) + id3_frame(b"TPE1", b"\x03" + artist.encode()) + id3_frame(b"TALB", b"\x03" + album.encode())
    with open(path, "wb") as handle:
        handle.write(mp3_bytes(frames, tags))
    return str(path)


def image_size(path):
    from directory_commander_tux_tux.ui.model import _image_size
    return _image_size(path)


# ------------------------------------------------------------------ lo que se lee
def test_a_photo_gives_its_size_camera_and_date(tmp_path, app):  # noqa: F811
    found = file_metadata.read(photo(tmp_path / "foto.jpg"), image_size=image_size)
    assert (found.width, found.height, found.camera) == (64, 48, "Canon EOS 80D")
    assert time.localtime(found.taken)[:6] == (2023, 7, 14, 18, 30, 5)  # la hora que marcaba la cámara
    assert found.text("dimensions") == "64 × 48" and found.text("duration") == ""
    other = file_metadata.read(photo(tmp_path / "otra.jpg", make="NIKON CORPORATION", model="Z 6", little=False), image_size=image_size)
    assert other.camera == "NIKON CORPORATION Z 6"  # en orden de bytes de Motorola, como las Nikon


def test_exif_inside_png_and_webp_chunks(tmp_path):
    tiff = tiff_block("Google", "Pixel 8", "2024:01:02 03:04:05")
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4s", 13, b"IHDR") + bytes(13) + bytes(4)
    png += struct.pack(">I4s", len(tiff), b"eXIf") + tiff + bytes(4) + struct.pack(">I4s", 0, b"IEND") + bytes(4)
    (tmp_path / "a.png").write_bytes(png)
    assert file_metadata.exif_fields(str(tmp_path / "a.png"))[0x0110] == "Pixel 8"
    chunk = b"Exif\0\0" + tiff
    body = b"WEBP" + struct.pack("<4sI", b"VP8 ", 10) + bytes(10) + struct.pack("<4sI", b"EXIF", len(chunk)) + chunk + bytes(len(chunk) & 1)
    (tmp_path / "a.webp").write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    found = file_metadata.read(str(tmp_path / "a.webp"))
    assert found.camera == "Google Pixel 8" and time.localtime(found.taken)[:3] == (2024, 1, 2)


def test_a_song_gives_its_tags_duration_and_bitrate(tmp_path):
    found = file_metadata.read(song(tmp_path / "tema.mp3", "Mañana", "Los de aquí", "Primero"))
    assert (found.title, found.artist, found.album) == ("Mañana", "Los de aquí", "Primero")
    assert found.duration > 2 and found.text("duration") == "0:03"
    assert found.bitrate > 0 and found.text("bitrate") == f"{round(found.bitrate / 1000)} kb/s"  # el de la muestra es de mentira: dice tener más audio del que lleva


def test_broken_or_foreign_files_never_raise(tmp_path):
    (tmp_path / "roto.jpg").write_bytes(b"\xff\xd8\xff\xe1\x00\x10Exif\0\0II*\0\xff\xff\xff\xff")
    (tmp_path / "roto.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xff\xff\xffeXIf")
    (tmp_path / "nada.txt").write_text("hola")
    assert file_metadata.read(str(tmp_path / "roto.jpg")).camera == ""
    assert file_metadata.read(str(tmp_path / "roto.png")).taken is None
    assert file_metadata.read(str(tmp_path / "nada.txt")) is None
    assert file_metadata.camera_name("", "") == "" and file_metadata.camera_name("Apple", "iPhone 15") == "Apple iPhone 15"


# ------------------------------------------------------------------ en la lista
def shown_columns(view) -> set[str]:
    return {key for key in folder_formats.OPTIONAL_COLUMNS if not view.details.isColumnHidden(COLUMN_INDEX[key])}


def cell(view, name: str, key: str) -> str:
    model = view.model
    row = next(row for row, entry in model.entry_rows() if entry.name == name)
    return model.data(model.index(row, COLUMN_INDEX[key])) or ""


def media_folder(root):
    folder = root / "medios"
    folder.mkdir()
    photo(folder / "grande.jpg", 300, 200, taken="2020:01:01 10:00:00")
    photo(folder / "pequeña.jpg", 20, 10, make="Apple", model="iPhone 15", taken="2024:05:05 10:00:00")
    song(folder / "larga.mp3", "Larga", "Banda", "Álbum", frames=400)
    song(folder / "corta.mp3", "Corta", "Banda", "Álbum", frames=40)
    (folder / "notas.txt").write_text("sin metadatos")
    return str(folder)


def test_metadata_columns_are_hidden_until_chosen_and_then_fill_in(window, tree, tmp_path):  # noqa: F811
    view = window.source
    folder = media_folder(tmp_path)
    view.navigate(folder)
    assert wait_until(lambda: view.path == folder and view.model.rowCount() == 5)
    view.resize(1600, view.height())
    assert not shown_columns(view) & set(folder_formats.METADATA_COLUMNS)
    window.run_command("Set COLUMNS=size,dimensions,duration,taken,camera,artist,title")
    assert shown_columns(view) == {"size", "dimensions", "duration", "taken", "camera", "artist", "title"}
    assert wait_until(lambda: cell(view, "grande.jpg", "dimensions") == "300 × 200" and cell(view, "larga.mp3", "artist") == "Banda")
    # Cada archivo se lee por su lado: hay que esperar a cada dato, no solo al primero que llega.
    assert wait_until(lambda: cell(view, "pequeña.jpg", "camera") == "Apple iPhone 15" and cell(view, "grande.jpg", "taken"))
    assert wait_until(lambda: cell(view, "corta.mp3", "title") == "Corta") and cell(view, "notas.txt", "duration") == ""
    assert window.config["folder_views"][folder]["columns"] == ["size", "dimensions", "duration", "taken", "camera", "artist", "title"]
    model = view.model
    alignment = model.data(model.index(0, COLUMN_INDEX["duration"]), Qt.ItemDataRole.TextAlignmentRole)
    assert alignment & Qt.AlignmentFlag.AlignRight


def test_sorting_by_a_metadata_column(window, tree, tmp_path):  # noqa: F811
    view = window.source
    folder = media_folder(tmp_path)
    view.navigate(folder)
    assert wait_until(lambda: view.path == folder and view.model.rowCount() == 5)
    names = lambda: [entry.name for _row, entry in view.model.entry_rows()]  # noqa: E731
    window.run_command("Set SORTBY=dimensions")
    assert wait_until(lambda: names()[-2:] == ["pequeña.jpg", "grande.jpg"])  # los que no tienen medidas, antes
    window.run_command("Set SORTBY=duration")
    assert wait_until(lambda: names()[-2:] == ["corta.mp3", "larga.mp3"])
    window.run_command("Set SORTBY=taken")
    window.run_command("Set SORTREVERSE=Toggle")
    assert wait_until(lambda: names()[:2] == ["pequeña.jpg", "grande.jpg"])


def test_the_header_menu_groups_the_metadata_columns(window, tree, monkeypatch):  # noqa: F811
    view = window.source
    shown = []

    class Recorded(QMenu):
        def exec(self, *args):
            shown.append(self)

    monkeypatch.setattr("directory_commander_tux_tux.ui.file_view.QMenu", Recorded)
    view._header_menu(view.details.horizontalHeader().rect().center())
    submenu = next(action.menu() for action in shown[0].actions() if action.menu() is not None and action.text() == "Metadatos")
    labels = dict(COLUMNS)
    action = next(a for a in submenu.actions() if a.text() == labels["camera"])
    assert not action.isChecked()
    action.trigger()
    assert "camera" in shown_columns(view)


def test_files_on_a_server_or_in_an_archive_are_not_opened(window, tree, tmp_path):  # noqa: F811
    from directory_commander_tux_tux.core.listing import Entry
    model = window.source.model
    remote_entry = Entry("a.jpg", "sftp://ana@srv:22/a.jpg", False, 10, 0.0, False, "rw", False)
    assert model._file_metadata(remote_entry) is None and not model._metadata_pending
    assert os.path.basename(remote_entry.path) == "a.jpg"
