"""Sin Qt Multimedia (en Linux, si falta libva desde PySide6 6.12.1): el programa sigue funcionando y dice qué falta y cómo arreglarlo."""
import os

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage

from directory_commander_tux_tux.core import media_info
from directory_commander_tux_tux.core.listing import Entry
from directory_commander_tux_tux.ui import multimedia
from directory_commander_tux_tux.ui.preview import PreviewPane
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures

LIBVA_ERROR = ImportError("libva-drm.so.2: cannot open shared object file: No such file or directory")


def png_bytes(width=64, height=36) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("orange"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def test_the_reason_names_the_library_and_how_to_install_it():
    libva = multimedia.explain(LIBVA_ERROR)
    assert "libva-drm.so.2" in libva and "sudo apt install libva2 libva-drm2 libva-x11-2" in libva
    other = multimedia.explain(ImportError("libpulse.so.0: cannot open shared object file"))
    assert "libpulse.so.0" in other and "apt" not in other
    assert "algo raro" in multimedia.explain(ImportError("algo raro"))


def test_it_is_checked_only_once(monkeypatch):
    monkeypatch.setattr(multimedia, "_checked", [])
    assert multimedia.unavailable_reason() == ""  # aquí sí se carga
    monkeypatch.setattr(multimedia, "_checked", ["falta algo"])
    assert multimedia.unavailable_reason() == "falta algo"


def test_the_preview_shows_a_frame_and_the_details_instead_of_playing(app, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(multimedia, "_checked", [multimedia.explain(LIBVA_ERROR)])
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\0" * 100)
    info = media_info.MediaInfo(kind="video", width=1920, height=1080, duration=75.0, codec="avc1", audio_codec="mp4a", bitrate=2_000_000)
    monkeypatch.setattr(media_info, "read_media_info", lambda path, ffmpeg_dir="": info)
    monkeypatch.setattr(media_info, "video_frame", lambda path, ffmpeg_dir="", duration=0.0, width=192: png_bytes())
    preview = PreviewPane()
    preview.resize(400, 300)
    preview.show()
    try:
        preview.show_entry(Entry("clip.mp4", str(video), False, size=100))
        assert wait_until(lambda: preview.stack.currentWidget() is preview.image)
        title = preview.title.text()
        assert "1920 × 1080" in title and "1:15" in title and "H.264 / AAC" in title and "libva2" in title
        assert preview.media is None  # el reproductor no se llegó a crear
    finally:
        preview.close()


def test_without_a_frame_the_preview_says_why_in_text(app, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(multimedia, "_checked", [multimedia.explain(LIBVA_ERROR)])
    song = tmp_path / "tema.mp3"
    song.write_bytes(b"\0" * 100)
    info = media_info.MediaInfo(kind="audio", duration=200.0, audio_codec="mp3", artist="Grupo", title="Tema")
    monkeypatch.setattr(media_info, "read_media_info", lambda path, ffmpeg_dir="": info)
    preview = PreviewPane()
    preview.resize(400, 300)
    preview.show()
    try:
        preview.show_entry(Entry("tema.mp3", str(song), False, size=100))
        assert wait_until(lambda: "libva" in preview.info.text())
        assert "3:20" in preview.info.text() and "Grupo — Tema" in preview.info.text() and preview.stack.currentWidget() is preview.info
    finally:
        preview.close()


def test_the_video_window_falls_back_to_the_system_app_and_says_why(window, tree, monkeypatch):  # noqa: F811
    monkeypatch.setattr(multimedia, "_checked", [multimedia.explain(LIBVA_ERROR)])
    opened = []
    monkeypatch.setattr("directory_commander_tux_tux.ui.main_window.open_externally", lambda path: opened.append(path) or True)
    left, _right = tree
    video = os.path.join(str(left), "clip.mp4")
    with open(video, "wb") as handle:
        handle.write(b"\0" * 100)
    window._show_in_viewer([video], 0, "video", window.source)
    assert opened == [video]
    assert "libva2" in window.statusBar().currentMessage()
