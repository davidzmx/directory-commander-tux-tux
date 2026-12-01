"""Segmento del visor de vídeo: marcarlo, repetirlo en bucle y guardarlo como vídeo o GIF."""
import os
import subprocess
import sys
import textwrap

import pytest
from PySide6.QtGui import QImageReader
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QMessageBox

from directory_commander_tux_tux.core import media_info
from directory_commander_tux_tux.core.fsops import Cancelled, ProgressSink
from directory_commander_tux_tux.core.i18n import tr
from directory_commander_tux_tux.core.video_clip import ClipOptions, clip_args, clip_name, export_clip, format_span
from tests.test_ui import app, open_video, tree, video_folder, wait_until, window  # noqa: F401 - fixtures

FFMPEG = media_info.find_tool("ffmpeg")


# ---------------------------------------------------------------- la orden de FFmpeg
def test_the_span_goes_in_the_name_without_characters_windows_refuses(tmp_path):
    assert format_span(65_200) == "1m05s200" and format_span(5_000) == "0m05s" and format_span(3_725_000) == "1h02m05s"
    source = tmp_path / "paseo.mp4"
    first = clip_name(str(source), 1_000, 4_500, "gif")
    assert os.path.basename(first) == "paseo (0m01s-0m04s500).gif"
    open(first, "wb").close()
    assert os.path.basename(clip_name(str(source), 1_000, 4_500, "gif")) == "paseo (0m01s-0m04s500) 2.gif"  # no pisa lo que hay


def test_a_gif_gets_its_own_palette_and_loops_forever():
    args = clip_args("ffmpeg", "v.mp4", "v.gif", 1_500, 4_000, ClipOptions(kind="gif", fps=12, width=320))
    assert args[args.index("-ss") + 1] == "1.500" and args[args.index("-t") + 1] == "2.500"
    assert args.index("-ss") < args.index("-i")  # salta sin decodificar lo de antes
    graph = args[args.index("-filter_complex") + 1]
    assert graph.startswith("fps=12,scale=320:-2") and "palettegen=stats_mode=single" in graph and "paletteuse=new=1" in graph
    assert "bayer_scale=3" in graph  # un tramado fino: el grueso se ve como una trama sobre la imagen
    one = clip_args("ffmpeg", "v.mp4", "v.gif", 0, 1_000, ClipOptions(kind="gif", palette_per_frame=False))
    assert "stats_mode=full" in one[one.index("-filter_complex") + 1] and "new=1" not in one[one.index("-filter_complex") + 1]
    assert args[args.index("-loop") + 1] == "0" and "-an" in args and args[-1] == "v.gif"
    full = clip_args("ffmpeg", "v.mp4", "v.gif", 0, 1_000, ClipOptions(kind="gif", width=0))
    assert full[full.index("-filter_complex") + 1].startswith("fps=15,split")  # 0: el ancho del vídeo


def test_a_video_is_cut_exactly_or_copied_fast():
    exact = clip_args("ffmpeg", "v.mp4", "c.mp4", 0, 2_000, ClipOptions())
    assert exact[exact.index("-c:v") + 1] == "libx264" and "+faststart" in exact
    fast = clip_args("ffmpeg", "v.mkv", "c.mkv", 0, 2_000, ClipOptions(fast=True, mute=True))
    assert fast[fast.index("-c") + 1] == "copy" and "-an" in fast and "-c:v" not in fast
    webm = clip_args("ffmpeg", "v.webm", "c.webm", 0, 2_000, ClipOptions())
    assert webm[webm.index("-c:v") + 1] == "libvpx-vp9" and webm[webm.index("-c:a") + 1] == "libopus"


def test_the_orientation_of_the_viewer_is_applied_and_forces_reencoding():
    args = clip_args("ffmpeg", "v.mp4", "c.mp4", 0, 2_000, ClipOptions(fast=True, rotation=90, flip_h=True))
    assert args[args.index("-vf") + 1] == "hflip,transpose=1"
    assert "copy" not in args  # copiar no puede girar la imagen
    gif = clip_args("ffmpeg", "v.mp4", "c.gif", 0, 2_000, ClipOptions(kind="gif", rotation=270, width=0))
    assert gif[gif.index("-filter_complex") + 1].startswith("fps=15,transpose=2,split")


# ---------------------------------------------------------------- ejecutarla
def _fake_ffmpeg(tmp_path, body: str) -> list[str]:
    """Un programa que se comporta como FFmpeg: lo que importa es su salida y su código de salida."""
    script = tmp_path / "falso_ffmpeg.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return [sys.executable, str(script), str(tmp_path / "salida.mp4")]


def test_progress_is_reported_and_the_file_is_kept(tmp_path):
    args = _fake_ffmpeg(tmp_path, """
        import sys, time
        open(sys.argv[-1], "wb").write(b"video")
        for us in (500000, 1000000, 2000000):
            print(f"out_time_us={us}", flush=True)
        print("progress=end", flush=True)
    """)
    seen = []
    sink = ProgressSink(lambda done, total, name: seen.append((done, total, name)))
    assert export_clip(args, 2_000, sink) == args[-1] and os.path.exists(args[-1])
    assert seen == [(500, 2_000, "salida.mp4"), (1_000, 2_000, "salida.mp4"), (2_000, 2_000, "salida.mp4")]


def test_a_failure_says_why_and_leaves_nothing_behind(tmp_path):
    args = _fake_ffmpeg(tmp_path, """
        import sys
        open(sys.argv[-1], "wb").write(b"a medias")
        print("Unknown encoder 'libx264'", file=sys.stderr)
        sys.exit(1)
    """)
    with pytest.raises(OSError, match="libx264"):
        export_clip(args, 2_000, ProgressSink())
    assert not os.path.exists(args[-1])


def test_cancelling_stops_ffmpeg_and_removes_the_half_file(tmp_path):
    args = _fake_ffmpeg(tmp_path, """
        import sys, time
        open(sys.argv[-1], "wb").write(b"a medias")
        while True:
            print("out_time_us=1000", flush=True)
            time.sleep(0.05)
    """)
    sink = ProgressSink(lambda *_args: sink.cancel())
    with pytest.raises(Cancelled):
        export_clip(args, 2_000, sink)
    assert not os.path.exists(args[-1])


@pytest.mark.skipif(FFMPEG is None, reason="sin FFmpeg")
def test_ffmpeg_really_saves_the_segment_as_video_and_gif(tmp_path):
    source = str(tmp_path / "prueba.mp4")
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=4:size=320x180:rate=10", "-pix_fmt", "yuv420p", source],
                   check=True, timeout=60)
    clip = export_clip(clip_args(FFMPEG, source, str(tmp_path / "trozo.mp4"), 1_000, 2_500, ClipOptions()), 1_500)
    duration = media_info.read_media_info(clip).duration
    assert 1.3 <= duration <= 1.7
    gif = export_clip(clip_args(FFMPEG, source, str(tmp_path / "trozo.gif"), 1_000, 2_000, ClipOptions(kind="gif", fps=10, width=160)), 1_000)
    reader = QImageReader(gif)
    assert reader.supportsAnimation() and reader.imageCount() >= 8 and reader.size().width() == 160


# ---------------------------------------------------------------- en el visor
def _playing(media, monkeypatch, position: int, duration: int = 10_000):
    moved = []
    monkeypatch.setattr(media.player, "position", lambda: position)
    monkeypatch.setattr(media.player, "duration", lambda: duration)
    monkeypatch.setattr(media.player, "playbackState", lambda: QMediaPlayer.PlaybackState.PlayingState)
    monkeypatch.setattr(media.player, "setPosition", moved.append)
    return moved


def test_marks_make_a_looping_segment_in_any_order(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media, by_key = viewer.media, viewer.actions_by_key
    try:
        assert not by_key["export_segment"].isEnabled() and not by_key["segment_loop"].isEnabled()
        _playing(media, monkeypatch, 3_000)
        by_key["segment_start"].trigger()  # sin fin: hasta el final del vídeo
        assert media.segment == (3_000, 10_000) and media.loop_segment and by_key["segment_loop"].isChecked()
        moved = _playing(media, monkeypatch, 6_500)
        by_key["segment_end"].trigger()
        assert media.segment == (3_000, 6_500) and moved == [3_000]  # se oye el bucle en cuanto se cierra
        assert viewer.status_labels["segment"].text().startswith("⟲ A 00:03.0 – B 00:06.5")
        assert media.seek.segment == (3_000, 6_500)
        _playing(media, monkeypatch, 1_000)
        by_key["segment_end"].trigger()  # un fin antes del inicio: el segmento empieza al principio
        assert media.segment == (0, 1_000)
        assert all(by_key[key].isEnabled() for key in ("segment_loop", "segment_clear", "export_segment"))
        viewer.grab()  # la barra de progreso dibuja el tramo
        menu = viewer.build_video_context_menu()
        submenu = next(action.menu() for action in menu.actions() if action.text() == tr("Segmento"))
        assert by_key["export_segment"] in submenu.actions()
        by_key["segment_clear"].trigger()
        assert media.segment is None and not media.loop_segment and viewer.status_labels["segment"].text() == ""
        assert not by_key["export_segment"].isEnabled()
    finally:
        viewer.close()


def test_the_loop_goes_back_to_the_start_at_the_end_and_can_be_turned_off(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media = viewer.media
    try:
        moved = _playing(media, monkeypatch, 2_000)
        media.loop_segment = True
        media.set_segment(4_000, 1_000)  # en cualquier orden
        assert media.segment == (1_000, 4_000)
        media._keep_in_segment(3_900)
        assert moved == []
        media._keep_in_segment(4_010)
        assert moved == [1_000]
        played = []
        monkeypatch.setattr(media.player, "play", lambda: played.append(True))
        media._status_changed(QMediaPlayer.MediaStatus.EndOfMedia)  # un segmento hasta el final del vídeo
        assert moved == [1_000, 1_000] and played == [True]
        viewer.actions_by_key["segment_loop"].trigger()
        assert not media.loop_segment and not viewer.actions_by_key["segment_loop"].isChecked()
        assert not viewer.status_labels["segment"].text().startswith("⟲")
        media._keep_in_segment(5_000)
        assert moved == [1_000, 1_000]  # sin bucle sigue de largo
        media.set_segment(1_000, 1_010)  # más corto que un fotograma: no hay segmento
        assert media.segment is None
        media.set_segment(1_000, 2_000)
        viewer.step(1)  # el segmento era del vídeo anterior
        assert media.segment is None
    finally:
        viewer.close()


def test_exporting_needs_ffmpeg(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    told = []
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.find_ffmpeg", lambda config: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: told.append(args[2]))
    try:
        viewer.media.set_segment(0, 1_000)
        viewer.actions_by_key["export_segment"].trigger()
        assert told and "FFmpeg" in told[0]
    finally:
        viewer.close()


def test_the_export_dialog_proposes_a_name_and_passes_the_choices(window, video_folder, monkeypatch):
    from directory_commander_tux_tux.ui import clip_export
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media = viewer.media
    runs, dialogs = [], []
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.find_ffmpeg", lambda config: "ffmpeg")
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.run_export", lambda *args: runs.append(args))

    def accept(dialog):
        dialogs.append(dialog)
        assert os.path.basename(dialog.target.text()) == "uno (0m01s-0m03s).mp4"  # el formato del original
        assert not dialog.oriented.isHidden() and dialog.oriented.isChecked() and not dialog.fast.isEnabled()
        dialog.format.setCurrentIndex(dialog.format.findData("gif"))
        assert dialog.target.text().endswith("uno (0m01s-0m03s).gif") and dialog.gif_options.isVisibleTo(dialog)
        assert not dialog.video_options.isVisibleTo(dialog)
        dialog.fps.setValue(20)
        assert dialog.per_frame.isChecked()
        dialog.per_frame.setChecked(False)
        return clip_export.ClipExportDialog.DialogCode.Accepted

    monkeypatch.setattr(clip_export.ClipExportDialog, "exec", accept)
    try:
        media.rotate(90)
        media.set_segment(1_000, 3_000)
        viewer.actions_by_key["export_segment"].trigger()
        assert len(runs) == 1
        _parent, ffmpeg, source, target, start, end, options, _saved = runs[0]
        assert (ffmpeg, start, end) == ("ffmpeg", 1_000, 3_000) and source == viewer.current_path and target.endswith(".gif")
        assert options.kind == "gif" and options.fps == 20 and options.rotation == 90 and not options.palette_per_frame
    finally:
        viewer.close()


def test_the_dialog_refuses_to_overwrite_the_source(window, video_folder, monkeypatch):
    from directory_commander_tux_tux.ui.clip_export import ClipExportDialog
    source = os.path.normpath(str(video_folder / "uno.mp4"))
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args[2]))
    dialog = ClipExportDialog(source, 0, 1_000, False)
    assert dialog.oriented.isHidden() and dialog.fast.isEnabled()
    dialog.target.setText(source)
    dialog._accept()
    assert warned and dialog.result() != ClipExportDialog.DialogCode.Accepted
    dialog.target.setText(os.path.join(str(video_folder), "trozo.mp4"))
    dialog._accept()
    assert dialog.result() == ClipExportDialog.DialogCode.Accepted


# ---------------------------------------------------------------- colores del GIF y aspecto
@pytest.mark.parametrize("stream, expected", [
    ({"width": 1920, "height": 1080, "color_space": "bt709"}, "bt709"),
    ({"width": 1920, "height": 1080, "color_space": "bt470bg"}, "bt601"),  # lo que diga el vídeo manda
    ({"width": 1280, "height": 720}, "bt709"),  # sin decirlo, HD: como los reproductores
    ({"width": 640, "height": 480, "color_space": "unknown"}, "bt601"),
    ({}, ""),
])
def test_the_colour_matrix_comes_from_the_video_or_its_size(monkeypatch, stream, expected):
    import json

    from directory_commander_tux_tux.core import video_clip
    answer = subprocess.CompletedProcess([], 0, json.dumps({"streams": [stream]}).encode(), b"")
    monkeypatch.setattr(video_clip.subprocess, "run", lambda *args, **kwargs: answer)
    assert video_clip.color_matrix("ffprobe", "v.mp4") == expected
    assert video_clip.color_matrix(None, "v.mp4") == ""  # sin ffprobe, lo decide FFmpeg


def test_the_gif_is_converted_with_the_colour_matrix_of_the_video():
    args = clip_args("ffmpeg", "v.mp4", "v.gif", 0, 1_000, ClipOptions(kind="gif", width=320, color_matrix="bt709"))
    assert args[args.index("-filter_complex") + 1].startswith("fps=15,scale=320:-2:in_color_matrix=bt709:flags=lanczos,split")
    full = clip_args("ffmpeg", "v.mp4", "v.gif", 0, 1_000, ClipOptions(kind="gif", width=0, color_matrix="bt601"))
    assert full[full.index("-filter_complex") + 1].startswith("fps=15,scale=in_color_matrix=bt601:flags=lanczos,split")


def test_the_progress_bar_colours_only_inside_the_segment(app):
    from PySide6.QtGui import QColor

    from directory_commander_tux_tux.ui import theme
    from directory_commander_tux_tux.ui.media_player import SeekSlider
    bar = SeekSlider()
    bar.resize(1000, 22)
    bar.setRange(0, 10_000)
    bar.setValue(6_000)
    bar.segment = (4_000, 8_000)
    image = bar.grab().toImage()
    accent, field = QColor(theme.current().accent), QColor(theme.current().field)
    assert image.pixelColor(200, 4) == field  # antes del segmento, sin colorear aunque ya se haya pasado por ahí
    assert image.pixelColor(500, 4) == accent  # del inicio del segmento a la posición
    assert image.pixelColor(700, 4) != accent  # lo que queda del segmento
    bar.segment = None
    assert bar.grab().toImage().pixelColor(200, 4) == accent  # sin segmento, desde el principio


def test_segment_buttons_take_little_room(window, video_folder, monkeypatch):
    from PySide6.QtCore import Qt
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    try:
        window.config["viewer_button_text"] = True
        viewer.apply_bar_buttons()
        style = {key: viewer.toolbar.widgetForAction(viewer.actions_by_key[key]).toolButtonStyle()
                 for key in ("segment_start", "segment_end", "segment_loop", "export_segment", "save_frame")}
        assert style.pop("save_frame") == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        assert set(style.values()) == {Qt.ToolButtonStyle.ToolButtonIconOnly}
        assert viewer.actions_by_key["segment_start"].toolTip() == tr("Marcar el inicio del segmento") + " (I)"  # el nombre, al pasar el ratón
    finally:
        viewer.close()
