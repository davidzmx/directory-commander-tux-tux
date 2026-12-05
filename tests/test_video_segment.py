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
from directory_commander_tux_tux.core.segments import Segment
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


# ---------------------------------------------------------------- varios segmentos, sin interfaz
def test_segments_stay_ordered_and_overlapping_ones_merge():
    from directory_commander_tux_tux.core import segments as marks
    found = marks.add([], 8_000, 6_000)  # las marcas, en cualquier orden
    found = marks.add(found, 1_000, 2_000)
    assert [(s.start, s.end) for s in found] == [(1_000, 2_000), (6_000, 8_000)]
    found = marks.add(found, 1_500, 3_000)  # pisa al primero: quedan en uno
    assert [(s.start, s.end) for s in found] == [(1_000, 3_000), (6_000, 8_000)]
    assert marks.add(found, 5_000, 5_010) == found  # más corto que un fotograma: no cuenta
    assert marks.at(found, 2_999) == 0 and marks.at(found, 3_000) is None and marks.at(found, 7_000) == 1
    assert marks.start_before(found, 5_000) == 3_000 and marks.start_before(found, 500) == 0


def test_long_totals_are_shown_in_minutes_and_hours():
    from directory_commander_tux_tux.core.segments import format_length
    assert format_length(45_300) == "45.3 s" and format_length(59_960) == "1:00.0"  # 59.96 s se redondea al minuto
    assert format_length(119_200) == "1:59.2" and format_length(3_723_500) == "1:02:03.5"


def test_the_loop_jumps_from_one_chosen_segment_to_the_next():
    from directory_commander_tux_tux.core import segments as marks
    found = marks.add(marks.add(marks.add([], 1_000, 2_000), 4_000, 5_000), 7_000, 8_000)
    assert marks.next_jump(found, 1_500) is None  # dentro de uno, se sigue
    assert marks.next_jump(found, 2_000) == 4_000  # al acabar, al siguiente
    assert marks.next_jump(found, 8_000) == 1_000  # tras el último, al primero
    assert marks.next_jump(found, 0) == 1_000  # fuera de todos, al siguiente
    found[1].chosen = False  # el que no está elegido se salta
    assert marks.next_jump(found, 2_000) == 7_000 and marks.next_jump(found, 4_500) == 7_000
    assert marks.chosen(found) == [(1_000, 2_000), (7_000, 8_000)]
    for segment in found:
        segment.chosen = False
    assert marks.next_jump(found, 2_000) is None


def test_several_segments_are_joined_in_one_command_that_seeks_to_each():
    from directory_commander_tux_tux.core.video_clip import segments_args
    ranges = [(1_000, 3_000), (8_000, 9_500)]
    args = segments_args("ffmpeg", "v.mp4", "c.mp4", ranges, ClipOptions(rotation=90))
    assert args.count("-i") == 2 and args[args.index("-ss") + 1] == "1.000" and args[args.index("-t") + 1] == "2.000"
    graph = args[args.index("-filter_complex") + 1]
    assert graph == "[0:v:0][0:a:0][1:v:0][1:a:0]concat=n=2:v=1:a=1[cv][ca];[cv]transpose=1[v]"
    assert args[args.index("-map") + 1] == "[v]" and "[ca]" in args and "-c:v" in args
    silent = segments_args("ffmpeg", "v.mp4", "c.mp4", ranges, ClipOptions(), audio=False)  # sin sonido que unir
    assert "concat=n=2:v=1:a=0[cv];[cv]null[v]" in silent[silent.index("-filter_complex") + 1] and "-an" in silent
    gif = segments_args("ffmpeg", "v.mp4", "c.gif", ranges, ClipOptions(kind="gif", width=0))
    assert gif[gif.index("-filter_complex") + 1].startswith("[0:v:0][1:v:0]concat=n=2:v=1:a=0[cv];[cv]fps=15,split")
    one = segments_args("ffmpeg", "v.mp4", "c.mp4", ranges[:1], ClipOptions())
    assert one == clip_args("ffmpeg", "v.mp4", "c.mp4", 1_000, 3_000, ClipOptions())  # uno solo: como siempre


@pytest.mark.skipif(FFMPEG is None, reason="sin FFmpeg")
def test_ffmpeg_really_joins_segments_or_saves_one_file_each(tmp_path):
    from directory_commander_tux_tux.ui.clip_export import export_segments
    source = str(tmp_path / "prueba.mp4")
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=10:size=320x180:rate=10", "-f", "lavfi", "-i",
                    "sine=duration=10", "-pix_fmt", "yuv420p", "-shortest", source], check=True, timeout=60)
    ranges = [(1_000, 2_000), (5_000, 6_500)]
    joined = export_segments(FFMPEG, source, str(tmp_path / "unido.mp4"), ranges, ClipOptions())
    assert 2.3 <= media_info.read_media_info(joined[0]).duration <= 2.7
    folder = tmp_path / "trozos"
    folder.mkdir()
    seen = []
    sink = ProgressSink(lambda done, total, name: seen.append((done, total)))
    separate = export_segments(FFMPEG, source, str(folder), ranges, ClipOptions(), one_per_segment=True, extension="mkv", sink=sink)
    assert [os.path.basename(path) for path in separate] == ["prueba (0m01s-0m02s).mkv", "prueba (0m05s-0m06s500).mkv"]
    assert seen[-1][1] == 2_500 and max(done for done, _total in seen) > 1_000  # el progreso, sobre el total de los dos


# ---------------------------------------------------------------- en el visor
def _playing(media, monkeypatch, position: int, duration: int = 10_000):
    moved = []
    monkeypatch.setattr(media.player, "position", lambda: position)
    monkeypatch.setattr(media.player, "duration", lambda: duration)
    monkeypatch.setattr(media.player, "playbackState", lambda: QMediaPlayer.PlaybackState.PlayingState)
    monkeypatch.setattr(media.player, "setPosition", moved.append)
    return moved


def ranges_of(media):
    return [(segment.start, segment.end) for segment in media.segments]


def test_several_segments_are_marked_with_start_and_end(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media, by_key = viewer.media, viewer.actions_by_key
    try:
        assert not by_key["export_segment"].isEnabled() and not by_key["segment_loop"].isEnabled()
        _playing(media, monkeypatch, 3_000)
        by_key["segment_start"].trigger()  # un inicio sin fin: aún no hay segmento, pero se ve en la barra
        assert media.segments == [] and media.seek.pending == 3_000
        assert viewer.status_labels["segment"].text() == "A 00:03.0 – B …"
        moved = _playing(media, monkeypatch, 6_500)
        by_key["segment_end"].trigger()
        assert ranges_of(media) == [(3_000, 6_500)] and moved == [3_000]  # se oye el bucle en cuanto se cierra
        assert media.loop_segment and by_key["segment_loop"].isChecked() and media.seek.pending is None
        assert viewer.status_labels["segment"].text().startswith("⟲ A 00:03.0 – B 00:06.5")
        assert not viewer.segments_dock.isVisible()  # con uno solo, la lista no hace falta
        _playing(media, monkeypatch, 8_000)
        by_key["segment_start"].trigger()
        _playing(media, monkeypatch, 9_000)
        by_key["segment_end"].trigger()
        _playing(media, monkeypatch, 1_000)
        by_key["segment_end"].trigger()  # un fin sin inicio: desde el principio
        assert ranges_of(media) == [(0, 1_000), (3_000, 6_500), (8_000, 9_000)]
        assert viewer.segments_dock.isVisible() and by_key["segment_list"].isChecked()  # con varios, se abre la lista
        assert viewer.segments_dock.list.count() == 3
        assert viewer.status_labels["segment"].text() == "⟲ " + tr("{chosen} de {count} segmentos · {length}", chosen=3, count=3, length="5.5 s")
        _playing(media, monkeypatch, 7_000)
        by_key["segment_end"].trigger()  # un fin dentro de otro: lo alarga desde el anterior
        assert ranges_of(media) == [(0, 1_000), (3_000, 7_000), (8_000, 9_000)]
        menu = viewer.build_video_context_menu()
        submenu = next(action.menu() for action in menu.actions() if action.text() == tr("Segmentos"))
        assert by_key["export_segment"] in submenu.actions() and by_key["segment_list"] in submenu.actions()
        _playing(media, monkeypatch, 3_500)
        by_key["segment_remove"].trigger()  # el segmento en que se está
        assert ranges_of(media) == [(0, 1_000), (8_000, 9_000)]
        by_key["segment_clear"].trigger()
        assert media.segments == [] and not media.loop_segment and viewer.status_labels["segment"].text() == ""
        assert not by_key["export_segment"].isEnabled()
    finally:
        viewer.close()


def test_the_list_chooses_jumps_and_removes(window, video_folder, monkeypatch):
    from PySide6.QtCore import Qt
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media, dock = viewer.media, viewer.segments_dock
    try:
        media.set_segments([(1_000, 2_000), (4_000, 5_000), (7_000, 8_000)])
        assert dock.list.item(1).text().startswith("2.  00:04.0 – 00:05.0")
        dock.list.item(1).setCheckState(Qt.CheckState.Unchecked)  # este no se repite ni se exporta
        assert not media.segments[1].chosen and dock.export_button.isEnabled()
        assert dock.total.text() == tr("{chosen} de {count} elegidos · {length}", chosen=2, count=3, length="2.0 s")
        moved = _playing(media, monkeypatch, 2_000)
        media.loop_segment = True
        media._keep_in_segment(2_000)
        assert moved == [7_000]  # salta el que no está elegido
        dock.list.itemActivated.emit(dock.list.item(1))  # doble clic o Intro: a su inicio
        assert moved[-1] == 4_000
        moved.clear()
        media.go_to_segment(1)
        assert moved == [4_000]  # ] y [ recorren todos, elegidos o no
        dock.list.item(0).setSelected(True)
        dock.list.item(2).setSelected(True)
        dock.remove_selected()
        assert ranges_of(media) == [(4_000, 5_000)] and not media.loop_segment  # sin elegidos no hay bucle
        assert not viewer.actions_by_key["export_segment"].isEnabled()
        media.set_segments([(1_000, 2_000)])
        viewer.step(1)  # eran del vídeo anterior
        assert media.segments == [] and dock.list.count() == 0
    finally:
        viewer.close()


def test_the_loop_goes_back_to_the_first_at_the_end_and_can_be_turned_off(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media = viewer.media
    try:
        moved = _playing(media, monkeypatch, 2_000)
        media.set_segments([(4_000, 1_000), (6_000, 10_000)])  # en cualquier orden
        media.loop_segment = True
        media._keep_in_segment(3_900)
        assert moved == []
        media._keep_in_segment(4_010)
        assert moved == [6_000]
        played = []
        monkeypatch.setattr(media.player, "play", lambda: played.append(True))
        media._status_changed(QMediaPlayer.MediaStatus.EndOfMedia)  # el último llega hasta el final del vídeo
        assert moved == [6_000, 1_000] and played == [True]
        viewer.actions_by_key["segment_loop"].trigger()
        assert not media.loop_segment and not viewer.actions_by_key["segment_loop"].isChecked()
        assert not viewer.status_labels["segment"].text().startswith("⟲")
        media._keep_in_segment(5_000)
        assert moved == [6_000, 1_000]  # sin bucle sigue de largo
    finally:
        viewer.close()


def test_exporting_needs_ffmpeg(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    told = []
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.find_ffmpeg", lambda config: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: told.append(args[2]))
    try:
        viewer.media.set_segments([(0, 1_000)])
        viewer.actions_by_key["export_segment"].trigger()
        assert told and "FFmpeg" in told[0]
    finally:
        viewer.close()


def test_the_export_dialog_proposes_a_name_and_passes_the_choices(window, video_folder, monkeypatch):
    from directory_commander_tux_tux.ui import clip_export
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media = viewer.media
    runs = []
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.find_ffmpeg", lambda config: "ffmpeg")
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.run_export", lambda *args: runs.append(args))

    def accept(dialog):
        assert os.path.basename(dialog.target.text()) == "uno (0m01s-0m03s).mp4"  # el formato del original
        assert dialog.joined.isHidden() and not dialog.one_per_segment  # con uno solo, no hay que elegir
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
        media.set_segments([(1_000, 3_000)])
        viewer.actions_by_key["export_segment"].trigger()
        _parent, ffmpeg, source, target, ranges, options, _saved, one_each, extension = runs[0]
        assert (ffmpeg, ranges, one_each, extension) == ("ffmpeg", [(1_000, 3_000)], False, "gif")
        assert source == viewer.current_path and target.endswith(".gif")
        assert options.kind == "gif" and options.fps == 20 and options.rotation == 90 and not options.palette_per_frame
    finally:
        viewer.close()


def test_with_several_segments_the_dialog_joins_them_or_saves_each(window, video_folder, monkeypatch):
    from directory_commander_tux_tux.ui.clip_export import ClipExportDialog
    source = os.path.normpath(str(video_folder / "uno.mp4"))
    dialog = ClipExportDialog(source, [(1_000, 3_000), (5_000, 6_000)], False)
    assert not dialog.joined.isHidden() and dialog.joined.isChecked()
    assert os.path.basename(dialog.target.text()) == tr("{stem} ({count} segmentos)", stem="uno", count=2) + ".mp4"
    assert not dialog.fast.isEnabled()  # unir pide recodificar
    dialog.separate.setChecked(True)
    assert dialog.one_per_segment and dialog.target.text() == os.path.dirname(source) and dialog.fast.isEnabled()
    assert dialog.where.text() == tr("Guardar en la carpeta:")
    dialog._accept()
    assert dialog.result() == ClipExportDialog.DialogCode.Accepted
    dialog.joined.setChecked(True)
    assert dialog.target.text().endswith(".mp4")  # de carpeta a archivo, con su nombre


def test_the_dialog_refuses_to_overwrite_the_source(window, video_folder, monkeypatch):
    from directory_commander_tux_tux.ui.clip_export import ClipExportDialog
    source = os.path.normpath(str(video_folder / "uno.mp4"))
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args[2]))
    dialog = ClipExportDialog(source, [(0, 1_000)], False)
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
    bar.segments = [Segment(4_000, 8_000), Segment(9_000, 9_500)]
    image = bar.grab().toImage()
    accent, field = QColor(theme.current().accent), QColor(theme.current().field)
    assert image.pixelColor(200, 4) == field  # antes del segmento, sin colorear aunque ya se haya pasado por ahí
    assert image.pixelColor(500, 4) == accent  # del inicio del segmento a la posición
    assert image.pixelColor(700, 4) != accent  # lo que queda del segmento
    assert image.pixelColor(920, 4) != accent  # el otro segmento, sin colorear: no se está en él
    bar.segments = []
    assert bar.grab().toImage().pixelColor(200, 4) == accent  # sin segmentos, desde el principio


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


# ---------------------------------------------------------------- corregir el inicio y el fin
def test_an_edge_moves_without_overlapping_its_neighbours():
    from directory_commander_tux_tux.core import segments as marks
    found = marks.add(marks.add([], 1_000, 3_000), 5_000, 8_000)
    assert [(s.start, s.end) for s in marks.move_edge(found, 1, "start", 2_000)] == [(1_000, 3_000), (3_000, 8_000)]  # hasta el anterior
    assert [(s.start, s.end) for s in marks.move_edge(found, 0, "end", 6_000)] == [(1_000, 5_000), (5_000, 8_000)]  # hasta el siguiente
    assert marks.move_edge(found, 0, "end", 900)[0].end == 1_000 + marks.MIN_SEGMENT_MS  # nunca más corto que un fotograma
    assert marks.move_edge(found, 1, "end", 99_000, duration=10_000)[1].end == 10_000  # ni fuera del vídeo
    assert marks.move_edge(found, 1, "start", 0)[1].chosen and found[1].start == 5_000  # no cambia la lista de origen
    assert marks.edge_target(found, 2_000, "start") == 0  # dentro de uno: ese
    assert marks.edge_target(found, 4_000, "start") == 1 and marks.edge_target(found, 4_000, "end") == 0  # entre dos: el que se alarga
    assert marks.edge_target(found, 500, "end") is None


def test_dragging_an_edge_on_the_bar_moves_it_and_a_click_elsewhere_seeks(app):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from directory_commander_tux_tux.ui.media_player import SeekSlider
    bar = SeekSlider(Qt.Orientation.Horizontal)
    bar.resize(1001, 22)
    bar.setRange(0, 10_000)
    bar.segments = [Segment(2_000, 4_000)]
    bar.show()
    dragged = []
    bar.edgeDragged.connect(lambda index, edge, value: dragged.append((index, edge, value)))
    edge_x = bar._x_of(bar._area(), 4_000)
    assert bar.edge_at(edge_x + 2) == (0, "end") and bar.edge_at(bar._x_of(bar._area(), 3_000)) is None
    QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=QPoint(edge_x, 10))
    assert dragged == []  # pulsarlo sin moverlo no lo cambia
    QTest.mouseMove(bar, QPoint(edge_x + 100, 10))
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=QPoint(edge_x + 100, 10))
    assert dragged and dragged[-1][:2] == (0, "end") and 4_900 <= dragged[-1][2] <= 5_100
    assert bar.value() == 0  # arrastrar un borde no mueve la posición de la barra
    QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(bar._x_of(bar._area(), 7_000), 10))
    assert 6_900 <= bar.value() <= 7_100 and len(dragged) == 1  # fuera de los bordes, un clic lleva ahí, como siempre


def test_edges_are_corrected_from_the_bar_the_list_and_the_keyboard(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media, dock, by_key = viewer.media, viewer.segments_dock, viewer.actions_by_key
    try:
        moved = _playing(media, monkeypatch, 2_000)
        media.set_segments([(1_000, 3_000), (5_000, 8_000)])
        media._edge_dragged(0, "end", 4_000)  # arrastrando en la barra: el vídeo enseña ese fotograma
        assert ranges_of(media) == [(1_000, 4_000), (5_000, 8_000)] and moved[-1] == 3_999
        _playing(media, monkeypatch, 2_500)
        by_key["segment_start_here"].trigger()  # Alt+I: el inicio del segmento en que se está
        assert ranges_of(media) == [(2_500, 4_000), (5_000, 8_000)]
        _playing(media, monkeypatch, 9_000)
        by_key["segment_end_here"].trigger()  # fuera de todos: alarga el anterior
        assert ranges_of(media) == [(2_500, 4_000), (5_000, 9_000)]
        dock.list.setCurrentRow(0)  # con uno elegido en la lista, es ese aunque se esté en otro sitio
        dock.list.item(0).setSelected(True)
        _playing(media, monkeypatch, 1_200)
        dock.start_here_button.click()
        assert ranges_of(media) == [(1_200, 4_000), (5_000, 9_000)]
        assert dock.list.item(0).text().startswith("1.  00:01.2 – 00:04.0")
    finally:
        viewer.close()
