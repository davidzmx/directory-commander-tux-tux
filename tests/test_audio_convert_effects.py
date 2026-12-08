"""Editor de audio, fases 3 y 4: convertir a otro formato (también desde el panel y sacando el audio de un vídeo) y los efectos, con
deshacer y escuchar el resultado."""
import math
import os
import sys
import wave
from array import array

import pytest

from directory_commander_tux_tux.core import audio_edit, audio_effects, audio_formats
from directory_commander_tux_tux.core.audio_effects import Effects
from directory_commander_tux_tux.core.audio_formats import AudioFormat
from directory_commander_tux_tux.core.fsops import ProgressSink
from tests.test_audio_editor import FFMPEG, _open, _synchronous, _viewer_with_audio, audio_folder, needs_ffmpeg, write_wav  # noqa: F401
from tests.test_ui import app, names, tree, wait_until, window  # noqa: F401 - fixtures


def _value(args, flag):
    return args[args.index(flag) + 1]


# ---------------------------------------------------------------- formatos
def test_each_format_gets_its_encoder_and_quality():
    assert audio_formats.codec_args("mp3", AudioFormat("mp3", kbps=256)) == ["-c:a", "libmp3lame", "-b:a", "256k"]
    assert audio_formats.codec_args("mp3", AudioFormat("mp3", vbr=2)) == ["-c:a", "libmp3lame", "-q:a", "2"]
    assert audio_formats.codec_args("m4a", AudioFormat("m4a"), source_kbps=160) == ["-c:a", "aac", "-b:a", "160k"]  # la del original
    assert audio_formats.codec_args("flac", AudioFormat("flac", kbps=320)) == ["-c:a", "flac"]  # sin pérdida: sin tasa
    assert audio_formats.codec_args("wav", AudioFormat("wav", bits=24, sample_rate=48000, channels=1)) == \
        ["-c:a", "pcm_s24le", "-ar", "48000", "-ac", "1"]
    assert _value(audio_formats.codec_args("opus", AudioFormat("opus", sample_rate=44100)), "-ar") == "48000"  # Opus no admite 44,1 kHz
    assert audio_formats.codec_args("aiff") == ["-c:a", "pcm_s16be"]


def test_tags_and_cover_follow_where_each_format_keeps_them():
    assert audio_formats.tag_args("/m/a.ogg", "mp3") == ["-map_metadata", "0:s:a:0"]  # de la pista de OGG al contenedor de MP3
    assert audio_formats.tag_args("/m/a.mp3", "opus") == ["-map_metadata", "0", "-map_metadata:s:a:0", "0"]
    assert audio_formats.cover_args("/m/a.mp3", "flac") and not audio_formats.cover_args("/m/a.mp3", "ogg")
    assert not audio_formats.cover_args("/m/v.mp4", "mp3")  # de un vídeo, su imagen es el vídeo entero: nunca como carátula


def test_formats_are_remembered_and_described(tmp_path):
    fmt = AudioFormat("mp3", vbr=0, sample_rate=44100, channels=1)
    assert AudioFormat.from_dict(fmt.to_dict()) == fmt
    assert AudioFormat.from_dict({"extension": "exe", "kbps": 7, "channels": 9}) == AudioFormat()  # lo que no se entiende, de serie
    assert AudioFormat.from_dict(None) == AudioFormat()
    assert audio_formats.describe(fmt) == "MP3 · V0 · 44.1 kHz · mono"
    assert audio_formats.describe(AudioFormat(), "/m/a.flac").startswith("FLAC")
    assert AudioFormat().same_as("/m/a.mp3") and AudioFormat("mp3").same_as("/m/a.mp3") and not AudioFormat("ogg").same_as("/m/a.mp3")
    assert not AudioFormat(channels=1).same_as("/m/a.mp3")
    (tmp_path / "a.mp3").write_bytes(b"x")
    assert os.path.basename(audio_formats.converted_name(str(tmp_path / "a.wav"), "mp3", str(tmp_path))) == "a 2.mp3"
    assert os.path.basename(audio_formats.converted_name(str(tmp_path / "a.mp3"), "mp3", str(tmp_path))) == "a (convertido).mp3"
    taken = set()
    first = audio_formats.converted_name(str(tmp_path / "b.mp3"), "flac", str(tmp_path), taken)
    second = audio_formats.converted_name(str(tmp_path / "b.ogg"), "flac", str(tmp_path), taken)
    assert os.path.basename(first) == "b.flac" and os.path.basename(second) == "b 2.flac"  # en la misma tanda, sin pisarse


# ---------------------------------------------------------------- efectos
def test_effects_become_filters_in_a_fixed_order():
    effects = Effects(gain_db=-3, fade_in_ms=1000, fade_out_ms=2000, tempo=2.0, reverse=True, pad_start_ms=500, pad_end_ms=1500)
    chain = audio_effects.filters(effects, 10000)
    assert [part.split("=")[0] for part in chain] == ["atempo", "areverse", "volume", "afade", "afade", "adelay", "apad"]
    assert "afade=t=out:st=3.000:d=2.000" in chain  # a doble velocidad, 10 s duran 5: la salida empieza a los 3
    assert audio_effects.output_length(effects, 10000) == 5000 + 500 + 1500
    assert audio_effects.filters(Effects(), 10000) == []
    assert audio_effects.filters(Effects(fade_in_ms=9000), 2000) == ["afade=t=in:st=0:d=2.000"]  # no más largo que el audio


def test_normalizing_measures_first_then_corrects():
    effects = Effects(gain_db=2, normalize=-16)
    measuring = audio_effects.measure_filters(effects, 5000)
    assert measuring[0] == "volume=2dB" and measuring[-1].startswith("loudnorm=I=-16") and "print_format=json" in measuring[-1]
    measured = {"input_i": "-24.1", "input_tp": "-6.0", "input_lra": "3.2", "input_thresh": "-34.5", "target_offset": "0.4"}
    final = audio_effects.filters(effects, 5000, 48000, measured)
    assert "measured_I=-24.1" in final[-3] and "linear=true" in final[-3]
    assert final[-2] == "aresample=48000" and final[-1].startswith("aformat=channel_layouts=")  # vuelve a la frecuencia del original
    log = 'texto\n[Parsed_loudnorm_0 @ 0x1]\n{\n "input_i" : "-24.10",\n "input_tp" : "-6.00",\n "input_lra" : "3.20",\n' \
          ' "input_thresh" : "-34.50",\n "output_i" : "-16.0",\n "target_offset" : "0.40"\n}\n'
    assert audio_effects.parse_loudness(log) == {"input_i": "-24.10", "input_tp": "-6.00", "input_lra": "3.20", "input_thresh": "-34.50",
                                                 "target_offset": "0.40"}
    assert audio_effects.parse_loudness(log.replace('"-24.10"', '"-inf"')) is None  # silencio: nada que normalizar
    assert audio_effects.parse_loudness("sin medidas") is None


def test_trimming_silence_only_touches_the_outer_edges():
    silences = [(0, 800), (3000, 3500), (9200, 10000)]
    assert audio_effects.trimmed([(0, 10000)], silences) == [(800, 9200)]
    assert audio_effects.trimmed([(0, 4000), (6000, 10000)], silences) == [(800, 4000), (6000, 9200)]  # el de en medio se queda
    assert audio_effects.trimmed([(0, 700)], [(0, 1000)]) == [(0, 700)]  # todo silencio: no se deja vacío
    assert audio_effects.trimmed([], silences) == []


def test_effects_are_remembered_safely():
    effects = Effects(gain_db=4, normalize=-23, fade_in_ms=500, tempo=1.5, trim_silence=True)
    assert Effects.from_dict(effects.to_dict()) == effects and effects.active and not Effects().active
    assert Effects.from_dict({"gain_db": 99, "tempo": 9, "fade_in_ms": -5}) == Effects(gain_db=30, tempo=2.0)
    assert Effects.from_dict({"gain_db": "mucho"}) == Effects() and Effects.from_dict("x") == Effects()
    assert "+4 dB" in effects.summary() and "-23" in effects.summary() and "1.5x" in effects.summary()


# ---------------------------------------------------------------- con FFmpeg de verdad
def _seconds(path) -> float:
    with wave.open(path) as audio:
        return audio.getnframes() / audio.getframerate()


def write_padded(path, rate=8000) -> str:
    """Un segundo de silencio, uno de tono y otro de silencio."""
    frames = array("h", (0 if not rate <= i < 2 * rate else int(15000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(3 * rate)))
    if sys.byteorder == "big":
        frames.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames.tobytes())
    return str(path)


@needs_ffmpeg
def test_converting_several_keeps_going_past_a_broken_one(tmp_path):
    good = write_wav(tmp_path / "bueno.wav")
    broken = tmp_path / "roto.wav"
    broken.write_text("no es audio")
    out = tmp_path / "salida"
    out.mkdir()
    progress = []
    created, failed = audio_edit.convert(FFMPEG, [str(broken), good], str(out), AudioFormat("flac"),
                                         sink=ProgressSink(lambda done, total, name: progress.append((done, total))))
    assert [os.path.basename(p) for p in created] == ["bueno.flac"] and [os.path.basename(p) for p, _why in failed] == ["roto.wav"]
    assert progress and progress[-1][0] <= progress[-1][1]
    created, failed = audio_edit.convert(FFMPEG, [good], None, AudioFormat("wav", sample_rate=22050))  # junto al original
    assert os.path.basename(created[0]) == "bueno (convertido).wav" and not failed
    with wave.open(created[0]) as converted:
        assert converted.getframerate() == 22050


@needs_ffmpeg
def test_effects_change_the_length_as_promised(tmp_path):
    source = write_wav(tmp_path / "tono.wav", seconds=2.0, loud_until=2.0)
    effects = Effects(tempo=2.0, pad_start_ms=500, pad_end_ms=250, fade_out_ms=300)
    (made,) = audio_edit.export(FFMPEG, source, str(tmp_path / "con efectos.wav"), [(0, 2000)], effects=effects, sample_rate=8000)
    assert abs(_seconds(made) - audio_effects.output_length(effects, 2000) / 1000) < 0.05


@needs_ffmpeg
def test_normalizing_reaches_the_target_loudness(tmp_path):
    source = write_wav(tmp_path / "tono.wav", seconds=3.0, loud_until=3.0)
    (made,) = audio_edit.export(FFMPEG, source, str(tmp_path / "normalizado.wav"), [(0, 3000)], effects=Effects(normalize=-23),
                                sample_rate=8000)
    import subprocess

    log = subprocess.run([FFMPEG, "-hide_banner", "-i", made, "-af", "loudnorm=print_format=json", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    assert abs(float(audio_effects.parse_loudness(log)["input_i"]) + 23) < 1.5
    with wave.open(made) as result:
        assert result.getframerate() == 8000  # `loudnorm` trabaja a 192 kHz: se vuelve a la del original


@needs_ffmpeg
def test_trimming_silence_removes_the_quiet_edges(tmp_path):
    source = write_padded(tmp_path / "con silencios.wav")
    (made,) = audio_edit.export(FFMPEG, source, str(tmp_path / "recortado.wav"), [(0, 3000)], effects=Effects(trim_silence=True),
                                sample_rate=8000)
    assert abs(_seconds(made) - 1.0) < 0.1


# ---------------------------------------------------------------- interfaz
def test_the_format_picker_shows_only_what_each_format_needs(app):
    from directory_commander_tux_tux.ui.audio_export import FormatPicker

    picker = FormatPicker("/m/a.wav")
    assert picker.format.currentData() == "" and picker.extension == "wav" and picker.value().same_as("/m/a.wav")
    picker.format.setCurrentIndex(picker.format.findData("mp3"))
    assert not picker.kbps.isHidden() and not picker.mode.isHidden() and picker.vbr.isHidden() and picker.bits.isHidden()
    picker.mode.setCurrentIndex(picker.mode.findData("vbr"))
    assert picker.kbps.isHidden() and not picker.vbr.isHidden() and picker.value().vbr == picker.vbr.currentData()
    picker.format.setCurrentIndex(picker.format.findData("flac"))
    assert picker.kbps.isHidden() and picker.quality_label.isHidden() and picker.value().kbps == 0
    picker.format.setCurrentIndex(picker.format.findData("wav"))
    picker.bits.setCurrentIndex(picker.bits.findData(24))
    assert picker.value() == AudioFormat("wav", bits=24)
    chosen = AudioFormat("opus", kbps=96, sample_rate=48000, channels=2)
    picker.set_value(chosen)
    assert picker.value() == chosen


def test_the_convert_dialog_remembers_the_format(app, tmp_path, monkeypatch):
    from directory_commander_tux_tux.ui import audio_export

    config = {}
    dialog = audio_export.ConvertDialog([str(tmp_path / "a.mp3"), str(tmp_path / "b.mp3")], config)
    assert dialog.target_folder is None and dialog.picker.value().extension == "mp3"
    dialog.picker.set_value(AudioFormat("flac"))
    warnings = []
    monkeypatch.setattr(audio_export.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    dialog.elsewhere.setChecked(True)
    dialog.folder.setText(str(tmp_path / "no-existe"))
    dialog._accept()
    assert warnings and audio_export.CONVERT_KEY not in config
    dialog.folder.setText(str(tmp_path))
    dialog._accept()
    assert dialog.target_folder == str(tmp_path) and config[audio_export.CONVERT_KEY]["extension"] == "flac"
    again = audio_export.ConvertDialog([str(tmp_path / "c.wav")], config)
    assert again.picker.value().extension == "flac"
    video = audio_export.ConvertDialog([str(tmp_path / "v.mp4")], config)
    assert video.windowTitle() == "Guardar el audio"


def test_the_effects_panel_reports_changes_and_resets(app):
    from directory_commander_tux_tux.ui.audio_effects_dock import EffectsDock

    dock = EffectsDock()
    changes = []
    dock.changed.connect(lambda: changes.append(dock.value()))
    assert not dock.value().active and not dock.reset.isEnabled()
    dock.gain.setValue(3)
    dock.normalize.setChecked(True)
    dock.fade_out.setValue(2.5)
    assert changes[-1] == Effects(gain_db=3, normalize=-14.0, fade_out_ms=2500) and dock.reset.isEnabled()
    assert dock.target.isEnabled() and "+3 dB" in dock.summary.text()
    count = len(changes)
    dock.set_value(Effects(tempo=1.5))  # como al deshacer: no es un cambio nuevo
    assert len(changes) == count and dock.value() == Effects(tempo=1.5)
    dock.reset.click()
    assert changes[-1] == Effects() and not dock.reset.isEnabled()


def test_the_waveform_shows_volume_and_fades(app):
    from directory_commander_tux_tux.ui.waveform_view import WaveformView
    from tests.test_audio_editor import synthetic

    view = WaveformView()
    view.resize(400, 120)
    view.set_waveform(synthetic())
    view.set_duration(2000)
    plain = view.grab().toImage()
    view.set_effects(2.0, (0, 500, 2000, 500))
    changed = view.grab().toImage()
    assert view.gain == 2.0 and view.fades == (0, 500, 2000, 500) and plain != changed


def test_undo_and_redo_cover_effects_and_segments(window, audio_folder, monkeypatch):
    viewer, _module = _viewer_with_audio(window, audio_folder, monkeypatch)
    assert not viewer.actions_by_key["undo"].isEnabled()
    viewer.effects_dock.gain.setValue(5)
    viewer._history_timer.timeout.emit()  # sin esperar a que se asiente
    viewer.media.add_segment(100, 300)
    viewer._history_timer.timeout.emit()
    assert viewer.actions_by_key["undo"].isEnabled()
    viewer.actions_by_key["undo"].trigger()
    assert not viewer.media.segments and viewer.effects_dock.value().gain_db == 5
    viewer.actions_by_key["undo"].trigger()
    assert viewer.effects_dock.value() == Effects() and not viewer.actions_by_key["undo"].isEnabled()
    viewer.actions_by_key["redo"].trigger()
    viewer.actions_by_key["redo"].trigger()
    assert viewer.effects_dock.value().gain_db == 5 and [(s.start, s.end) for s in viewer.media.segments] == [(100, 300)]
    assert not viewer.actions_by_key["redo"].isEnabled()
    viewer.effects_dock.fade_in.setValue(1)
    viewer.actions_by_key["undo"].trigger()  # un cambio que aún no se había asentado también se deshace
    assert viewer.effects_dock.value().fade_in_ms == 0
    assert viewer.wave.view.gain == pytest.approx(10 ** (5 / 20))  # la onda, con el volumen de los efectos
    viewer.close()


def test_listening_prepares_a_temporary_file_and_removes_it(window, audio_folder, monkeypatch):
    viewer, audio_viewer = _viewer_with_audio(window, audio_folder, monkeypatch)
    _synchronous(monkeypatch, audio_viewer)
    made = []

    def fake_export(ffmpeg, source, target, ranges, *rest):
        made.append((target, ranges, rest))
        with open(target, "wb") as out, open(source, "rb") as original:
            out.write(original.read())
        return [target]

    monkeypatch.setattr(audio_viewer.audio_edit, "export", fake_export)
    viewer.effects_dock.fade_in.setValue(0.5)
    viewer.media.add_segment(100, 600)
    viewer.actions_by_key["listen"].trigger()
    (target, ranges, rest), = made
    assert ranges == [(100, 600)] and target.endswith(".flac") and rest[-2] == Effects(fade_in_ms=500)
    preview = viewer._preview
    assert preview.isVisible() and os.path.exists(target)
    preview.close()
    assert wait_until(lambda: not os.path.exists(target))
    viewer.close()


def test_a_file_still_in_use_is_removed_as_soon_as_it_is_free(app, tmp_path, monkeypatch):
    """En Windows el reproductor suelta el archivo un poco después de cerrarlo: se reintenta hasta poder borrarlo."""
    from directory_commander_tux_tux.ui import audio_effects_dock

    target = tmp_path / "resultado.flac"
    target.write_bytes(b"x")
    real_remove, refusals = os.remove, []

    def busy_twice(path):
        if len(refusals) < 2:
            refusals.append(path)
            raise PermissionError("en uso")
        real_remove(path)

    monkeypatch.setattr(audio_effects_dock.os, "remove", busy_twice)
    monkeypatch.setattr(audio_effects_dock, "REMOVE_RETRY_MS", 10)
    audio_effects_dock.remove_when_free(str(target))
    assert target.exists() and wait_until(lambda: not target.exists(), 3) and len(refusals) == 2
    leftover = tmp_path / "sigue.flac"
    leftover.write_bytes(b"x")
    registered = []
    monkeypatch.setattr(audio_effects_dock.os, "remove", lambda path: (_ for _ in ()).throw(PermissionError("en uso")))
    monkeypatch.setattr(audio_effects_dock.atexit, "register", lambda fn, path: registered.append(path))
    audio_effects_dock.remove_when_free(str(leftover), tries=0)
    assert registered == [str(leftover)]  # si no se puede, al salir del programa


def test_the_panel_converts_selected_audio_as_a_job(window, audio_folder, monkeypatch):
    from directory_commander_tux_tux.ui import audio_export, extra_commands
    from tests.test_ui import entry_from_path

    view = window.source
    view.select_paths([str(audio_folder / "uno.wav"), str(audio_folder / "otro.mp4")])
    menu = window.build_file_menu(view)
    audio_menu = next(action.menu() for action in menu.actions() if action.text() == "Audio")
    assert [action.text() for action in audio_menu.actions()] == ["Convertir…"]  # con un vídeo, no se abre en el editor
    view.select_paths([str(audio_folder / "uno.wav")])
    audio_menu = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Audio")
    assert [action.text() for action in audio_menu.actions()] == ["Abrir en el editor de audio", "Convertir…"]
    monkeypatch.setattr(extra_commands.media_info, "find_tool", lambda name, folder="": "ffmpeg")
    monkeypatch.setattr(audio_export.ConvertDialog, "exec", lambda self: audio_export.ConvertDialog.DialogCode.Accepted)
    runs = []
    monkeypatch.setattr(extra_commands.audio_edit, "convert",
                        lambda ffmpeg, paths, folder, fmt, sink=None: runs.append((paths, folder, fmt)) or ([str(audio_folder / "uno.mp3")], []))
    window.run_command("Audio CONVERT")
    assert wait_until(lambda: runs and window.jobs.running == 0)
    assert runs[0][0] == [os.path.normpath(str(audio_folder / "uno.wav"))] and runs[0][1] is None
    assert entry_from_path  # la selección vino de la lista


def test_the_video_viewer_can_save_its_audio(window, tree, monkeypatch):
    from directory_commander_tux_tux.ui import audio_export, clip_export
    from directory_commander_tux_tux.ui.video_viewer import VideoViewer
    from directory_commander_tux_tux.core import audio_edit as edit

    left, _right = tree
    video = left / "clip.mp4"
    video.write_bytes(b"no es un video")
    viewer = VideoViewer(window.config, [str(video)])
    assert "save_audio" in viewer.actions_by_key
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.find_ffmpeg", lambda config: "ffmpeg")
    monkeypatch.setattr(audio_export.ConvertDialog, "exec", lambda self: audio_export.ConvertDialog.DialogCode.Accepted)
    monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.run_with_progress",
                        lambda parent, title, label, total, work, on_done, failure: on_done(work(ProgressSink())))
    runs = []
    monkeypatch.setattr(edit, "convert", lambda ffmpeg, paths, folder, fmt, sink=None: runs.append(paths) or ([str(left / "clip.mp3")], []))
    viewer.actions_by_key["save_audio"].trigger()
    assert runs == [[str(video)]] and "clip.mp3" in viewer.statusBar().currentMessage()
    viewer.close()
    assert clip_export.Scaled  # el progreso en milésimas, compartido con el editor de audio


# ---------------------------------------------------------------- fase 5: unir la lista de reproducción
def test_joining_evens_out_rate_and_channels_and_keeps_the_first_tags():
    job = audio_edit._JoinJob(["/m/a.mp3", "/m/b.wav", "/m/c.mp4"], "/m/todo.flac", [1000, 2000, 500], 48000, 2)
    args = job.args("ffmpeg", False, 192, AudioFormat("flac"), ["volume=3dB"])
    assert args.count("-i") == 3 and job.length == 3500
    graph = _value(args, "-filter_complex")
    assert graph.count("aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo") == 3
    assert "concat=n=3:v=0:a=1,volume=3dB[a]" in graph
    assert "0:v?" in args and _value(args, "-map_metadata") == "0" and args[-1] == "/m/todo.flac"  # carátula y etiquetas del primero
    measuring = job.args("ffmpeg", False, 192, None, ["loudnorm=print_format=json"], measuring=True)
    assert measuring[-3:] == ["-f", "null", "-"] and "0:v?" not in measuring
    with pytest.raises(ValueError):
        audio_edit.join("ffmpeg", ["/m/solo.mp3"], "/m/x.mp3", AudioFormat())


def test_the_joined_file_is_named_after_the_first(tmp_path):
    first = str(tmp_path / "Disco.mp3")
    assert os.path.basename(audio_edit.joined_list_name([first, "/x/b.ogg", "/x/c.wav"], "mp3")) == "Disco (3 archivos unidos).mp3"


@needs_ffmpeg
def test_ffmpeg_joins_files_of_different_kinds(tmp_path):
    mono = write_wav(tmp_path / "mono.wav", seconds=1.0, loud_until=1.0, rate=8000)
    import subprocess

    stereo = str(tmp_path / "estereo.wav")
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=500:d=0.5", "-ac", "2", "-ar", "16000", stereo], check=True)
    made = audio_edit.join(FFMPEG, [mono, stereo, mono], str(tmp_path / "todo.wav"), AudioFormat("wav"), Effects(fade_out_ms=200))
    with wave.open(made) as joined:
        assert joined.getnchannels() == 2 and joined.getframerate() == 8000  # estéreo si alguno lo es; la frecuencia del primero
        assert abs(joined.getnframes() / joined.getframerate() - 2.5) < 0.05


def test_join_needs_the_playlist_with_two_or_more(window, audio_folder, monkeypatch):
    viewer, audio_viewer = _viewer_with_audio(window, audio_folder, monkeypatch)
    infos = []
    monkeypatch.setattr(audio_viewer.QMessageBox, "information", lambda *args: infos.append(args[2]))
    assert not viewer.actions_by_key["join"].isEnabled() and not viewer.join_button.isEnabled()
    viewer.join_playlist()
    assert infos and "Ctrl+L" in infos[0]  # sin lista, dice cómo hacerlo
    viewer.toggle_playlist()
    assert wait_until(lambda: viewer.playlist_active()) and not viewer.join_button.isEnabled()  # con uno no hay nada que unir
    assert viewer.playlist_dock.crossfade.isHidden()  # la transición entre fotogramas es del vídeo
    viewer.playlist_dock.add_paths([str(audio_folder / "dos.wav")])
    assert wait_until(lambda: viewer.join_button.isEnabled() and viewer.actions_by_key["join"].isEnabled())
    _synchronous(monkeypatch, audio_viewer)
    runs = []
    monkeypatch.setattr(audio_viewer.audio_edit, "join", lambda ffmpeg, sources, target, fmt, effects, sink: runs.append(
        (sources, target, fmt, effects)) or target)
    seen = {}

    def accept(self):
        seen.update(target=os.path.basename(self.target.text()), effects=self.apply_effects.isVisible())
        return audio_viewer.JoinDialog.DialogCode.Accepted

    monkeypatch.setattr(audio_viewer.JoinDialog, "exec", accept)
    viewer.join_button.click()
    (sources, target, fmt, effects), = runs
    assert [os.path.basename(p) for p in sources] == ["uno.wav", "dos.wav"] and seen == {"target": "uno (2 archivos unidos).wav", "effects": False}
    assert fmt.same_as(sources[0]) and effects is None and "Guardado" in viewer.statusBar().currentMessage()
    viewer.close()


def test_the_join_dialog_never_overwrites_a_source(app, tmp_path, monkeypatch):
    from directory_commander_tux_tux.ui import audio_export

    sources = [str(tmp_path / "a.mp3"), str(tmp_path / "b.mp3")]
    warnings = []
    monkeypatch.setattr(audio_export.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    dialog = audio_export.JoinDialog(sources, effects=Effects(gain_db=2))
    assert dialog.apply_effects.isChecked() and not dialog.apply_effects.isHidden()
    dialog.picker.format.setCurrentIndex(dialog.picker.format.findData("flac"))
    assert dialog.target.text().endswith("a (2 archivos unidos).flac")
    dialog.target.setText(sources[1])
    dialog._accept()
    assert warnings and dialog.result() != dialog.DialogCode.Accepted
