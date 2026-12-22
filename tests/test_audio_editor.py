"""Editor de audio: la forma de onda (FFmpeg y su caché), el widget que la dibuja y la ventana, y cómo se abre desde el panel."""
import math
import os
import struct
import sys
import wave
from array import array

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest

from directory_commander_tux_tux.core import waveform
from directory_commander_tux_tux.core.fsops import Cancelled, ProgressSink
from directory_commander_tux_tux.core.media_info import find_tool
from directory_commander_tux_tux.ui.dialogs import PreferencesDialog
from directory_commander_tux_tux.ui.waveform_view import WaveformPanel, WaveformView
from tests.test_ui import app, names, seek_paused, tree, wait_until, window  # noqa: F401 - fixtures

FFMPEG = find_tool("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="sin FFmpeg")


def write_wav(path, seconds=1.0, loud_until=0.5, rate=8000) -> str:
    """Un tono fuerte hasta `loud_until` segundos y silencio después, en WAV: lo reproduce Qt y lo lee FFmpeg."""
    frames = array("h", (int(20000 * math.sin(2 * math.pi * 440 * i / rate)) if i < loud_until * rate else 0
                         for i in range(int(seconds * rate))))
    if sys.byteorder == "big":
        frames.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames.tobytes())
    return str(path)


def synthetic(seconds=2, rate=200) -> waveform.Waveform:
    """Fuerte el primer segundo, en silencio el segundo."""
    count = seconds * rate
    return waveform.Waveform(rate, array("h", (-10000 if i < rate else 0 for i in range(count))),
                             array("h", (10000 if i < rate else 0 for i in range(count))))


# ---------------------------------------------------------------- núcleo
def test_decoding_asks_for_mono_low_rate_raw_samples():
    args = waveform.decode_args("ffmpeg", "/música/canción.mp3")
    assert args[:2] == ["ffmpeg", "-hide_banner"] and args[args.index("-i") + 1] == "/música/canción.mp3"
    assert args[args.index("-ac") + 1] == "1" and args[args.index("-ar") + 1] == str(waveform.SAMPLE_RATE)
    assert args[args.index("-map") + 1] == "0:a:0" and args[-1] == "pipe:1" and "s16le" in args


def test_columns_give_the_peaks_of_each_part_of_the_view():
    wave_data = synthetic()
    assert wave_data.duration_ms == 2000
    assert wave_data.columns(0, 2000, 4) == [(-10000, 10000), (-10000, 10000), (0, 0), (0, 0)]
    assert wave_data.columns(900, 1100, 2) == [(-10000, 10000), (0, 0)]  # de cerca, el borde entre lo fuerte y el silencio
    assert wave_data.columns(1500, 3000, 3)[-1] == (0, 0)  # pasado el final
    assert len(wave_data.columns(0, 10, 50)) == 50  # más columnas que tramos: cada una repite el suyo
    assert wave_data.columns(0, 2000, 0) == [] and waveform.Waveform(200, array("h"), array("h")).columns(0, 1000, 2) == [(0, 0), (0, 0)]


def test_the_cache_keeps_a_waveform_until_the_file_changes(tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"uno")
    folder = str(tmp_path / "cache")
    assert waveform.load_cached(folder, str(audio)) is None
    waveform.save_cached(folder, str(audio), synthetic())
    cached = waveform.load_cached(folder, str(audio))
    assert cached is not None and cached.rate == 200 and list(cached.highs) == list(synthetic().highs)
    audio.write_bytes(b"otro contenido")  # otro tamaño: ya no vale
    assert waveform.load_cached(folder, str(audio)) is None
    waveform.save_cached(folder, str(audio), synthetic())
    saved = waveform._cache_file(folder, str(audio))
    with open(saved, "r+b") as damaged:
        damaged.truncate(30)  # cortado: se calcula otra vez en lugar de dibujar basura
    assert waveform.load_cached(folder, str(audio)) is None
    assert waveform.load_cached(folder, str(tmp_path / "no-existe.wav")) is None


def test_the_cache_keeps_only_the_most_recently_used(tmp_path, monkeypatch):
    monkeypatch.setattr(waveform, "CACHE_KEEP", 2)
    folder = str(tmp_path / "cache")
    for index in range(4):
        audio = tmp_path / f"{index}.wav"
        audio.write_bytes(b"x" * (index + 1))
        os.utime(audio, (1000 + index, 1000 + index))
        waveform.save_cached(folder, str(audio), synthetic())
        saved = os.path.join(folder, sorted(os.listdir(folder), key=lambda n: os.path.getmtime(os.path.join(folder, n)))[-1])
        os.utime(saved, (2000 + index, 2000 + index))
    assert len(os.listdir(folder)) == 2
    assert waveform.load_cached(folder, str(tmp_path / "3.wav")) is not None and waveform.load_cached(folder, str(tmp_path / "0.wav")) is None


def test_an_unwritable_cache_is_not_an_error(tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")
    blocker = tmp_path / "es-un-archivo"
    blocker.write_text("no es una carpeta")
    waveform.save_cached(str(blocker), str(audio), synthetic())  # no lanza: la próxima vez se calcula otra vez
    assert waveform.load_cached(str(blocker), str(audio)) is None


@needs_ffmpeg
def test_ffmpeg_reads_the_peaks_of_a_real_file(tmp_path):
    audio = write_wav(tmp_path / "tono.wav", seconds=1.0, loud_until=0.5)
    result = waveform.waveform_of(FFMPEG, audio, str(tmp_path / "cache"), 1000)
    assert result.rate == 200 and abs(result.duration_ms - 1000) <= 10
    loud, quiet = result.columns(0, 450, 1)[0], result.columns(550, 1000, 1)[0]
    assert loud[1] > 15000 and loud[0] < -15000 and max(abs(quiet[0]), abs(quiet[1])) < 200
    assert waveform.load_cached(str(tmp_path / "cache"), audio) is not None  # la próxima vez, sin FFmpeg


@needs_ffmpeg
def test_a_file_without_audio_says_why(tmp_path):
    text = tmp_path / "nota.mp3"
    text.write_text("esto no es audio")
    with pytest.raises(OSError):
        waveform.compute(FFMPEG, str(text))


@needs_ffmpeg
def test_computing_can_be_cancelled(tmp_path):
    audio = write_wav(tmp_path / "tono.wav", seconds=3.0)
    sink = ProgressSink()
    sink.cancel()
    with pytest.raises(Cancelled):
        waveform.compute(FFMPEG, audio, 3000, sink)


# ---------------------------------------------------------------- el widget
@pytest.fixture
def view(app):
    widget = WaveformView()
    widget.resize(1000, 200)
    widget.set_waveform(synthetic())
    widget.set_duration(2000)
    widget.show()
    yield widget
    widget.close()


def _drag(widget, start_x, end_x, y=100):
    QTest.mousePress(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(start_x, y))
    QTest.mouseMove(widget, QPoint((start_x + end_x) // 2, y))
    QTest.mouseMove(widget, QPoint(end_x, y))
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(end_x, y))


def test_a_click_seeks_and_a_drag_marks_a_segment(view):
    seeks, drawn = [], []
    view.seekRequested.connect(seeks.append)
    view.segmentDrawn.connect(lambda start, end: drawn.append((start, end)))
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(250, 100))
    assert seeks == [500] and not drawn
    _drag(view, 600, 300)  # hacia la izquierda también vale
    assert drawn == [(600, 1200)] and seeks == [500]
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(700, 100))
    assert seeks == [500, 1400]  # tras arrastrar, un clic vuelve a ser un clic


def test_dragging_a_segment_edge_moves_it(view):
    from directory_commander_tux_tux.core.segments import Segment

    view.set_segments([Segment(500, 1000)], None)
    moved = []
    view.edgeDragged.connect(lambda index, edge, ms: moved.append((index, edge, ms)))
    drawn = []
    view.segmentDrawn.connect(lambda *span: drawn.append(span))
    _drag(view, 700, 640)  # lejos de los dos bordes, en x=250 y x=500: se dibuja otro
    assert drawn == [(1280, 1400)] and not moved
    _drag(view, 503, 560)  # cerca del fin: se arrastra el fin
    assert moved[-1] == (0, "end", 1120) and len(drawn) == 1
    _drag(view, 252, 150)
    assert moved and moved[-1] == (0, "start", 300) and len(drawn) == 1


def test_zoom_keeps_the_point_under_the_mouse_and_scrolls(view):
    panel_scroll_events = []
    view.viewChanged.connect(lambda: panel_scroll_events.append(view.visible_range()))
    assert not view.zoomed and view.visible_range() == (0.0, 2000)
    view.zoom(4, 1000)
    start, length = view.visible_range()
    assert view.zoomed and length == 500 and start == 750  # el centro sigue en el centro
    assert view.ms_at(view.x_of(1100)) == 1100
    wheel = QWheelEvent(QPointF(500, 100), view.mapToGlobal(QPointF(500, 100)), QPoint(0, 0), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QTest.qWait(1)
    view.wheelEvent(wheel)
    assert view.visible_range()[0] > 750  # la rueda sola, de cerca, avanza
    view.zoom(1000)  # no más cerca que el mínimo
    assert view.visible_range()[1] >= 200
    view.zoom_fit()
    assert not view.zoomed and panel_scroll_events


def test_while_playing_the_view_follows_the_position(view):
    view.set_view(0, 500)
    view.set_position(800, follow=True)
    start, length = view.visible_range()
    assert start <= 800 <= start + length
    view.set_position(1900, follow=False)
    assert view.visible_range()[0] == start  # en pausa no se mueve: se está mirando otra parte


def test_the_scroll_bar_appears_only_when_zoomed(app):
    panel = WaveformPanel()
    panel.resize(800, 200)
    panel.show()
    panel.view.set_waveform(synthetic())
    panel.view.set_duration(2000)
    assert panel.scroll.isHidden()
    panel.view.zoom(4)
    assert not panel.scroll.isHidden() and panel.scroll.maximum() == 1500 and panel.scroll.pageStep() == 500
    panel.scroll.setValue(1200)
    assert panel.view.visible_range()[0] == 1200
    panel.close()


def test_without_a_waveform_it_says_why(view):
    view.set_waveform(None, "Calculando la forma de onda…")
    image = view.grab()
    assert not image.isNull() and view.message


# ---------------------------------------------------------------- la ventana
@pytest.fixture
def audio_folder(window, tree):
    left, _ = tree
    for name in ("uno.wav", "dos.wav"):
        write_wav(left / name)
    (left / "otro.mp4").write_bytes(b"no es un video")
    window.config["viewer_muted"] = True
    window.run_command("Go REFRESH")
    assert wait_until(lambda: "uno.wav" in names(window.source))
    return left


def _open(window, folder, monkeypatch, name="uno.wav"):
    from tests.test_ui import entry_from_path

    opened = []
    monkeypatch.setattr("PySide6.QtGui.QDesktopServices.openUrl", lambda url: opened.append(url) or True)
    window.source.open_entry(entry_from_path(os.path.normpath(str(folder / name))))
    return opened


def test_audio_opens_in_the_editor_with_the_others_of_the_folder(window, audio_folder, monkeypatch):
    from directory_commander_tux_tux.ui import audio_viewer

    monkeypatch.setattr(audio_viewer, "find_ffmpeg", lambda config: "ffmpeg")
    monkeypatch.setattr(audio_viewer.waveform, "waveform_of", lambda *args: synthetic())
    opened = _open(window, audio_folder, monkeypatch)
    assert not opened and len(window._viewers) == 1
    viewer = window._viewers[0]
    assert isinstance(viewer, audio_viewer.AudioViewer) and viewer.isVisible()
    assert sorted(os.path.basename(p) for p in viewer.paths) == ["dos.wav", "uno.wav"]  # el vídeo no
    assert wait_until(lambda: viewer.wave.view.waveform is not None)
    assert wait_until(lambda: viewer.info is not None) and viewer.title.text() == "uno"
    assert "mono" in viewer.details.text() and viewer.status_labels["name"].text() == "uno.wav"
    viewer.step(1)
    assert os.path.basename(viewer.current_path) != "uno.wav"
    viewer.close()


def test_marking_segments_on_the_waveform_reaches_the_player(window, audio_folder, monkeypatch):
    from directory_commander_tux_tux.ui import audio_viewer

    monkeypatch.setattr(audio_viewer, "find_ffmpeg", lambda config: None)  # sin FFmpeg: se oye, sin forma de onda
    _open(window, audio_folder, monkeypatch)
    viewer = window._viewers[0]
    assert "FFmpeg" in viewer.wave.view.message and viewer.wave.view.waveform is None
    assert wait_until(lambda: viewer.media.player.duration() > 0)
    viewer.wave.view.segmentDrawn.emit(100, 400)
    assert [(s.start, s.end) for s in viewer.media.segments] == [(100, 400)]
    assert [(s.start, s.end) for s in viewer.wave.view.segments] == [(100, 400)]
    assert viewer.actions_by_key["segment_loop"].isEnabled() and viewer.status_labels["segment"].text()
    viewer.wave.view.edgeDragged.emit(0, "end", 600)
    assert viewer.media.segments[0].end == 600
    viewer.wave.view.seekRequested.emit(300)
    assert viewer.wave.view.position == 300
    viewer.actions_by_key["segment_clear"].trigger()
    assert not viewer.wave.view.segments
    viewer.close()


def test_a_waveform_from_the_previous_file_is_not_drawn(window, audio_folder, monkeypatch):
    """Al pasar rápido de un archivo a otro, la forma del anterior llega tarde: no debe dibujarse sobre el nuevo."""
    from directory_commander_tux_tux.ui import audio_viewer

    calls = []
    monkeypatch.setattr(audio_viewer, "find_ffmpeg", lambda config: "ffmpeg")
    monkeypatch.setattr(audio_viewer, "run_bg", lambda fn, on_done=None, on_error=None, on_progress=None: calls.append(on_done) or
                        type("Call", (), {"sink": ProgressSink()})())
    _open(window, audio_folder, monkeypatch)
    viewer = window._viewers[0]
    first_wave = calls[-1]
    viewer.step(1)
    first_wave(synthetic())
    assert viewer.wave.view.waveform is None
    calls[-1](synthetic())
    assert viewer.wave.view.waveform is not None
    viewer.close()


def test_audio_can_open_with_the_system_application(window, audio_folder, monkeypatch):
    window.run_command("Set OPENAUDIO=system")
    assert window.config["open_audio"] == "system"
    opened = _open(window, audio_folder, monkeypatch)
    assert opened and not window._viewers
    window.run_command("Set OPENAUDIO=Toggle")
    assert window.config["open_audio"] == "viewer"
    with pytest.raises(ValueError):
        window._set_openaudio("quizás")


def test_preferences_choose_how_audio_opens(window):
    dialog = PreferencesDialog(window.config)
    assert dialog.open_audio.currentData() == "viewer"
    dialog.open_audio.setCurrentIndex(dialog.open_audio.findData("system"))
    dialog.apply_to(window.config)
    assert window.config["open_audio"] == "system"
    dialog.deleteLater()


def test_the_window_remembers_its_size_and_the_repeat_button(window, audio_folder, monkeypatch):
    from directory_commander_tux_tux.ui import audio_viewer

    monkeypatch.setattr(audio_viewer, "find_ffmpeg", lambda config: None)
    _open(window, audio_folder, monkeypatch)
    viewer = window._viewers[0]
    assert not viewer.media.repeat_button.isChecked()  # el audio no se repite de serie, a diferencia de la ventana de vídeo
    assert viewer.media.back_button is None and viewer.media.pin_button is None  # ni fotogramas ni pantalla completa
    video_repeat = window.config.get("video_window_repeat")
    viewer.media.repeat_button.click()
    assert window.config["audio_window_repeat"] is True and window.config.get("video_window_repeat") == video_repeat
    viewer.resize(777, 444)
    viewer.close()
    assert window.config[audio_viewer.GEOMETRY_KEY]


def test_the_settings_file_carries_the_audio_choice():
    from directory_commander_tux_tux.core import settings_io

    assert settings_io.SETTINGS_TYPES["open_audio"] is str and settings_io.SETTINGS_TYPES["audio_window_repeat"] is bool


def test_struct_of_the_cache_header_is_stable():
    """Cambiar la cabecera sin cambiar la marca leería mal las cachés de versiones anteriores."""
    assert waveform.CACHE_HEADER.size == struct.calcsize("<8sII") and waveform.CACHE_MAGIC.startswith(b"DCTTWAV")


# ---------------------------------------------------------------- fase 2: cortar, unir, quitar y pistas
from directory_commander_tux_tux.core import audio_edit, segments as marks  # noqa: E402


def _value(args, flag):
    return args[args.index(flag) + 1]


def test_a_cut_keeps_tags_and_cover_where_the_format_allows():
    args = audio_edit.cut_args("ffmpeg", "/m/a.mp3", "/m/b.mp3", 1500, 4000, kbps=160, track="2/5")
    assert args.index("-ss") < args.index("-i") and _value(args, "-ss") == "1.500" and _value(args, "-t") == "2.500"
    assert _value(args, "-map_metadata") == "0" and "0:v?" in args and "attached_pic" in args  # la carátula, en MP3 sí
    assert _value(args, "-c:a") == "libmp3lame" and _value(args, "-b:a") == "160k" and "track=2/5" in args and args[-1] == "/m/b.mp3"
    fast = audio_edit.cut_args("ffmpeg", "/m/a.mp3", "/m/b.mp3", 0, 1000, fast=True)
    assert _value(fast, "-c:a") == "copy" and "-b:a" not in fast
    ogg = audio_edit.cut_args("ffmpeg", "/m/a.ogg", "/m/b.ogg", 0, 1000)
    assert "0:v?" not in ogg and "0:s:a:0" in ogg  # sin carátula, y las etiquetas de la pista de audio
    wav = audio_edit.cut_args("ffmpeg", "/m/a.wav", "/m/b.wav", 0, 1000)
    assert _value(wav, "-c:a") == "pcm_s16le" and "-b:a" not in wav  # sin pérdida: sin tasa


def test_joining_puts_each_piece_as_an_input():
    args = audio_edit.joined_args("ffmpeg", "/m/a.flac", "/m/b.flac", [(0, 1000), (5000, 6000), (9000, 9500)])
    assert args.count("-i") == 3 and "concat=n=3:v=0:a=1" in _value(args, "-filter_complex") and _value(args, "-c:a") == "flac"
    assert audio_edit.joined_args("ffmpeg", "/m/a.mp3", "/m/b.mp3", [(0, 1000)]) == audio_edit.cut_args("ffmpeg", "/m/a.mp3", "/m/b.mp3", 0, 1000)


def test_removing_keeps_the_gaps():
    assert audio_edit.complement([(4000, 7000), (14000, 16000)], 20000) == [(0, 4000), (7000, 14000), (16000, 20000)]
    assert audio_edit.complement([(0, 5000)], 5010) == []  # lo que sobra es más corto de lo mínimo
    assert audio_edit.complement([(2000, 3000), (1000, 2500)], 4000) == [(0, 1000), (3000, 4000)]  # en cualquier orden, solapados


def test_silences_become_tracks():
    log = ("[silencedetect @ 0x1] silence_start: 0\n[silencedetect @ 0x1] silence_end: 0.5 | silence_duration: 0.5\n"
           "[silencedetect @ 0x1] silence_start: 4.25\n[silencedetect @ 0x1] silence_end: 5.75 | silence_duration: 1.5\n"
           "[silencedetect @ 0x1] silence_start: 6.1\n[silencedetect @ 0x1] silence_end: 7.0\n[silencedetect @ 0x1] silence_start: 14.5\n")
    silences = audio_edit.parse_silences(log, 15000)
    assert silences == [(0, 500), (4250, 5750), (6100, 7000), (14500, 15000)]  # el último acaba con el audio
    assert audio_edit.tracks_between(silences, 15000, 1000) == [(500, 4250), (7000, 14500)]  # 5,75–6,1 es un golpe, no una pista
    assert audio_edit.tracks_between([], 15000) == []


def test_track_names_are_numbered_and_never_overwrite(tmp_path):
    (tmp_path / "disco 01.mp3").write_bytes(b"x")
    assert os.path.basename(audio_edit.track_name("/m/disco.mp3", 1, 12, "mp3", str(tmp_path))) == "disco 01 2.mp3"
    assert os.path.basename(audio_edit.track_name("/m/disco.mp3", 7, 120, "mp3", str(tmp_path))) == "disco 007.mp3"
    assert os.path.basename(audio_edit.without_name("/m/disco.mp3", "mp3", str(tmp_path))) == "disco (recortado).mp3"
    assert audio_edit.bitrate_kbps(0) == 192 and audio_edit.bitrate_kbps(160277) == 160 and audio_edit.bitrate_kbps(10**7) == 320


def test_splitting_and_moving_the_shared_edge():
    assert [(s.start, s.end) for s in marks.split([], 3000, 10000)] == [(0, 3000), (3000, 10000)]  # sin segmentos: el audio entero
    tracks = marks.split([marks.Segment(1000, 9000, chosen=False)], 4000, 10000)
    assert [(s.start, s.end, s.chosen) for s in tracks] == [(1000, 4000, False), (4000, 9000, False)]
    assert marks.split(tracks, 4010, 10000) == tracks  # tan cerca del borde, una parte quedaría demasiado corta
    moved = marks.move_edge(tracks, 0, "end", 6000, 10000, together=True)
    assert [(s.start, s.end) for s in moved] == [(1000, 6000), (6000, 9000)]  # el punto de corte se mueve con los dos
    moved = marks.move_edge(tracks, 1, "start", 50, 10000, together=True)
    assert moved[0].end == moved[1].start == 1000 + marks.MIN_SEGMENT_MS
    alone = marks.move_edge(tracks, 0, "end", 6000, 10000)
    assert [(s.start, s.end) for s in alone] == [(1000, 4000), (4000, 9000)]  # como en el vídeo: no pisa al vecino


def write_album(path, rate=8000) -> str:
    """Tres tonos de un segundo separados por un segundo de silencio."""
    frames = array("h")
    for second in range(5):
        frames.extend(int(20000 * math.sin(2 * math.pi * 440 * i / rate)) if second % 2 == 0 else 0 for i in range(rate))
    if sys.byteorder == "big":
        frames.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames.tobytes())
    return str(path)


@needs_ffmpeg
def test_ffmpeg_finds_the_tracks_and_exports_them(tmp_path):
    album = write_album(tmp_path / "disco.wav")
    tracks = audio_edit.tracks_between(audio_edit.detect_silences(FFMPEG, album, 5000, -40, 500), 5000, 500)
    assert len(tracks) == 3 and all(abs(a - b) <= 30 for track, expected in zip(tracks, [(0, 1000), (2000, 3000), (4000, 5000)])
                                    for a, b in zip(track, expected))
    out = tmp_path / "pistas"
    out.mkdir()
    created = audio_edit.export(FFMPEG, album, str(out), tracks, one_per_file=True)
    assert [os.path.basename(p) for p in created] == ["disco 01.wav", "disco 02.wav", "disco 03.wav"]
    with wave.open(created[1]) as piece:
        assert abs(piece.getnframes() / piece.getframerate() - 1.0) < 0.05
    trimmed = audio_edit.export(FFMPEG, album, str(tmp_path / "sin.wav"), audio_edit.complement(tracks[1:2], 5000))[0]
    with wave.open(trimmed) as rest:
        assert abs(rest.getnframes() / rest.getframerate() - 4.0) < 0.1


@needs_ffmpeg
def test_a_failed_export_leaves_nothing(tmp_path):
    text = tmp_path / "nota.wav"
    text.write_text("no es audio")
    with pytest.raises(OSError):
        audio_edit.export(FFMPEG, str(text), str(tmp_path / "corte.wav"), [(0, 1000)])
    assert not (tmp_path / "corte.wav").exists()


def test_the_export_dialog_offers_keeping_or_removing(app, tmp_path):
    from directory_commander_tux_tux.ui.audio_export import AudioExportDialog

    source = str(tmp_path / "disco.mp3")
    dialog = AudioExportDialog(source, [(1000, 2000), (5000, 6000)], 10000)
    assert dialog.keep.isChecked() and dialog.ranges == [(1000, 2000), (5000, 6000)]
    assert os.path.basename(dialog.target.text()) == "disco (2 segmentos).mp3" and not dialog.fast.isEnabled()  # unir recodifica
    dialog.separate.setChecked(True)
    assert dialog.one_per_file and dialog.target.text() == str(tmp_path) and dialog.fast.isEnabled()
    dialog.remove.setChecked(True)
    assert dialog.ranges == [(0, 1000), (2000, 5000), (6000, 10000)] and dialog.target.text() == str(tmp_path)
    dialog.joined.setChecked(True)
    assert os.path.basename(dialog.target.text()) == "disco (recortado).mp3"
    removing = AudioExportDialog(source, [(0, 3000)], 8000, remove=True)
    assert removing.remove.isChecked() and removing.ranges == [(3000, 8000)] and removing.fast.isEnabled()  # un trozo: se puede copiar
    everything = AudioExportDialog(source, [(0, 8000)], 8000, remove=True)
    assert not everything.remove.isEnabled() and everything.keep.isChecked()  # quitarlo todo no deja nada


def test_the_export_dialog_never_overwrites_the_source(app, tmp_path, monkeypatch):
    from directory_commander_tux_tux.ui import audio_export

    source = tmp_path / "disco.mp3"
    source.write_bytes(b"x")
    warnings = []
    monkeypatch.setattr(audio_export.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    dialog = audio_export.AudioExportDialog(str(source), [(0, 1000)], 5000)
    dialog.target.setText(str(source))
    dialog._accept()
    assert warnings and dialog.result() != dialog.DialogCode.Accepted


def _viewer_with_audio(window, folder, monkeypatch):
    from directory_commander_tux_tux.ui import audio_viewer

    monkeypatch.setattr(audio_viewer, "find_ffmpeg", lambda config: "ffmpeg")
    monkeypatch.setattr(audio_viewer.waveform, "waveform_of", lambda *args: synthetic())
    _open(window, folder, monkeypatch)
    viewer = window._viewers[0]
    from PySide6.QtMultimedia import QMediaPlayer
    started = (QMediaPlayer.MediaStatus.BufferedMedia, QMediaPlayer.MediaStatus.EndOfMedia)
    # Hasta que de verdad suena: con el motor de Windows, un salto pedido antes (con la duración ya sabida, cargando o recién cargado)
    # lo deshace el propio motor al arrancar, y la posición vuelve a 0.
    assert wait_until(lambda: viewer.media.player.duration() > 0 and viewer.media.player.mediaStatus() in started)
    return viewer, audio_viewer


def _synchronous(monkeypatch, module):
    """La ventana de progreso, sin hilos: el trabajo se hace al momento."""
    monkeypatch.setattr(module, "run_with_progress", lambda parent, title, label, total, work, on_done, failure: on_done(work(ProgressSink())))


def test_detected_tracks_become_segments(window, audio_folder, monkeypatch):
    viewer, audio_viewer = _viewer_with_audio(window, audio_folder, monkeypatch)
    _synchronous(monkeypatch, audio_viewer)
    monkeypatch.setattr(audio_viewer.SilenceDialog, "exec", lambda self: audio_viewer.SilenceDialog.DialogCode.Accepted)
    monkeypatch.setattr(audio_viewer.audio_edit, "detect_silences", lambda *args: [(400, 600)])
    viewer.media.add_segment(100, 300)
    monkeypatch.setattr(audio_viewer.QMessageBox, "question", lambda *args: audio_viewer.QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(audio_viewer.SilenceDialog, "values", property(lambda self: (-40, 800, 100)))
    viewer.actions_by_key["detect_tracks"].trigger()
    assert [(s.start, s.end) for s in viewer.media.segments] == [(0, 400), (600, viewer.media.player.duration())]
    assert viewer.segments_dock.isVisible() and viewer.actions_by_key["export"].isEnabled()
    viewer.close()


def test_split_here_divides_the_segment(window, audio_folder, monkeypatch):
    viewer, _module = _viewer_with_audio(window, audio_folder, monkeypatch)
    assert seek_paused(viewer.media.player, 500)
    viewer.actions_by_key["split"].trigger()
    assert len(viewer.media.segments) == 2 and viewer.media.segments[0].end == viewer.media.segments[1].start
    assert seek_paused(viewer.media.player, viewer.media.segments[0].end)
    assert wait_until(lambda: viewer.media.player.position() == viewer.media.segments[0].end)
    viewer.actions_by_key["split"].trigger()  # justo en el borde: no se divide, y se dice por qué
    assert len(viewer.media.segments) == 2 and viewer.statusBar().currentMessage()
    viewer.close()


def test_export_runs_with_what_the_dialog_chose(window, audio_folder, monkeypatch):
    viewer, audio_viewer = _viewer_with_audio(window, audio_folder, monkeypatch)
    _synchronous(monkeypatch, audio_viewer)
    runs = []
    monkeypatch.setattr(audio_viewer.audio_edit, "export", lambda *args: runs.append(args) or [str(audio_folder / "uno 01.wav")])

    def accept(self):
        self.remove.setChecked(True)
        return audio_viewer.AudioExportDialog.DialogCode.Accepted

    monkeypatch.setattr(audio_viewer.AudioExportDialog, "exec", accept)
    viewer.media.add_segment(200, 400)
    viewer.actions_by_key["export"].trigger()
    (ffmpeg, source, target, ranges, one_per_file, fast, kbps, _sink, fmt, effects, _rate), = runs
    duration = viewer.media.player.duration()
    assert source == viewer.current_path and ranges == [(0, 200), (400, duration)] and not one_per_file and not fast
    assert os.path.basename(target) == "uno (recortado).wav" and kbps == audio_edit.bitrate_kbps(viewer.info.bitrate if viewer.info else 0)
    assert fmt.same_as(source) and effects is None  # sin efectos elegidos, nada que aplicar
    assert "Guardado" in viewer.statusBar().currentMessage()
    viewer.close()


def test_without_segments_the_whole_audio_is_exported(window, audio_folder, monkeypatch):
    viewer, audio_viewer = _viewer_with_audio(window, audio_folder, monkeypatch)
    _synchronous(monkeypatch, audio_viewer)
    runs = []
    monkeypatch.setattr(audio_viewer.audio_edit, "export", lambda *args: runs.append(args) or [str(audio_folder / "uno.mp3")])
    seen = {}

    def accept(self):
        seen.update(whole=self.whole, remove=self.remove.isVisible(), effects=self.apply_effects.isChecked(), fast=self.fast.isEnabled())
        self.picker.format.setCurrentIndex(self.picker.format.findData("mp3"))
        seen["target"] = os.path.basename(self.target.text())
        return audio_viewer.AudioExportDialog.DialogCode.Accepted

    monkeypatch.setattr(audio_viewer.AudioExportDialog, "exec", accept)
    viewer.effects_dock.gain.setValue(-3)
    assert viewer.actions_by_key["export"].isEnabled() and not viewer.actions_by_key["remove_segments"].isEnabled()
    viewer.actions_by_key["export"].trigger()
    assert seen == {"whole": True, "remove": False, "effects": True, "fast": False, "target": "uno.mp3"}
    (_ffmpeg, _source, target, ranges, _one, fast, _kbps, _sink, fmt, effects, _rate), = runs
    assert ranges == [(0, viewer.media.player.duration())] and fmt.extension == "mp3" and effects.gain_db == -3 and not fast
    viewer.close()
