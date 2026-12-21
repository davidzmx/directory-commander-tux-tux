"""El camino del volumen por encima del 100%, con un reproductor y una tarjeta de sonido falsos: búferes hechos a mano."""
import array
import time

import pytest
from PySide6.QtCore import QByteArray, QCoreApplication, QEventLoop, QObject, Signal
from PySide6.QtMultimedia import QAudioBuffer, QAudioFormat, QMediaPlayer
from PySide6.QtWidgets import QApplication

from directory_commander_tux_tux.ui import audio_boost
from directory_commander_tux_tux.ui.audio_boost import AudioBoost

Playing, Paused, Stopped = (QMediaPlayer.PlaybackState.PlayingState, QMediaPlayer.PlaybackState.PausedState,
                            QMediaPlayer.PlaybackState.StoppedState)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if predicate():
            return True
        time.sleep(0.005)
    return False


class FakeOutput:
    def __init__(self):
        self.volume = 0.8

    def setVolume(self, value):
        self.volume = value


class FakePlayer(QObject):
    playbackStateChanged = Signal(object)
    sourceChanged = Signal(object)
    positionChanged = Signal(int)

    def __init__(self):
        super().__init__()
        self.state, self.pos, self.audio_output, self.buffer_output, self.has_audio = Playing, 0, "normal", None, True

    def playbackState(self):
        return self.state

    def set_state(self, state):
        self.state = state
        self.playbackStateChanged.emit(state)

    def position(self):
        return self.pos

    def jump(self, ms):
        self.pos = ms
        self.positionChanged.emit(ms)

    def hasAudio(self):
        return self.has_audio

    def setAudioOutput(self, output):
        self.audio_output = output

    def setAudioBufferOutput(self, output):
        self.buffer_output = output

    def audioBufferOutput(self):
        return self.buffer_output


class FakeDevice:
    def __init__(self, sink):
        self.sink = sink

    def write(self, data):
        self.sink.written.extend(data)
        return len(data)


class FakeSink:
    made = []

    def __init__(self, _device, fmt, _parent=None):
        self.fmt, self.written, self.calls, self.size = fmt, bytearray(), [], 1 << 20
        FakeSink.made.append(self)

    def setBufferSize(self, size):
        self.calls.append(("buffer", size))

    def start(self):
        self.calls.append("start")
        return FakeDevice(self)

    def bytesFree(self):
        return self.size  # la tarjeta se lo lleva todo al momento

    def bufferSize(self):
        return self.size

    def stop(self):
        self.calls.append("stop")

    def reset(self):
        self.calls.append("reset")

    def suspend(self):
        self.calls.append("suspend")

    def resume(self):
        self.calls.append("resume")

    def deleteLater(self):
        pass


def float_format():
    fmt = QAudioFormat()
    fmt.setSampleRate(48000)
    fmt.setChannelCount(2)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
    return fmt


def buffer_at(ms, value=0.1, length_ms=20):
    frames = 48 * length_ms
    data = array.array("f", [value] * (frames * 2)).tobytes()
    return QAudioBuffer(QByteArray(data), float_format(), ms * 1000)


def samples(raw):
    out = array.array("f")
    out.frombytes(bytes(raw))
    return out


@pytest.fixture
def boost(app, monkeypatch):
    FakeSink.made.clear()
    monkeypatch.setattr(audio_boost, "QAudioSink", FakeSink)
    player = FakePlayer()
    made = AudioBoost(player, FakeOutput(), threaded=False)
    made.activate()
    yield made, player
    made.deactivate()


def test_activating_never_detaches_anything(boost):
    """Quitar una salida del reproductor hace caer el programa al destruirlo (motor FFmpeg): las dos se quedan conectadas."""
    made, player = boost
    assert player.audio_output == "normal" and player.buffer_output is made.output
    made.worker.receive(buffer_at(0))
    made.deactivate()
    assert player.audio_output == "normal" and player.buffer_output is made.output
    written = len(FakeSink.made[-1].written)
    made.worker.receive(buffer_at(20))  # inactivo: lo que llega se ignora
    assert len(FakeSink.made[-1].written) == written


def test_the_audio_is_raised_by_the_gain(boost):
    made, player = boost
    made.set_gain(2.25)
    made.worker.receive(buffer_at(0, 0.1))
    out = samples(FakeSink.made[-1].written)
    assert len(out) == 48 * 20 * 2
    assert max(out) == pytest.approx(0.225, abs=1e-4)


def test_loud_audio_stays_under_one(boost):
    made, player = boost
    made.set_gain(4.0)
    made.worker.receive(buffer_at(0, 0.8))
    assert max(map(abs, samples(FakeSink.made[-1].written))) < 1.0


def test_a_jump_drops_what_was_waiting(boost):
    made, player = boost
    made.worker.receive(buffer_at(0))
    sink = FakeSink.made[-1]
    made.worker.receive(buffer_at(20))  # sigue al anterior: nada que tirar
    assert "reset" not in sink.calls
    player.jump(5000)
    made.worker.receive(buffer_at(5000))
    assert "reset" in sink.calls


def test_a_buffer_from_before_the_jump_is_skipped(boost):
    made, player = boost
    made.worker.receive(buffer_at(0))
    sink = FakeSink.made[-1]
    before = len(sink.written)
    player.jump(9000)
    made.worker.receive(buffer_at(20))  # aún del sitio anterior
    assert len(sink.written) == before
    made.worker.receive(buffer_at(9000))  # ya del nuevo: se vacía lo anterior y suena
    assert "reset" in sink.calls and len(sink.written) > before


def test_a_slow_interface_is_not_taken_for_a_jump(boost):
    made, player = boost
    made.worker.receive(buffer_at(0))
    sink = FakeSink.made[-1]
    player.jump(300)  # la interfaz se paró un momento: la posición avanza de golpe, pero poco
    made.worker.receive(buffer_at(20))
    assert "reset" not in sink.calls


def test_muted_sends_silence(boost):
    made, player = boost
    made.set_gain(2.0)
    made.set_muted(True)
    made.worker.receive(buffer_at(0, 0.5))
    assert set(samples(FakeSink.made[-1].written)) == {0.0}


def test_pause_and_play_follow_the_player(boost):
    made, player = boost
    made.worker.receive(buffer_at(0))
    sink = FakeSink.made[-1]
    player.set_state(Paused)
    assert sink.calls[-1] == "suspend"
    player.set_state(Playing)
    assert sink.calls[-1] == "resume"


def test_too_much_waiting_audio_is_trimmed(boost):
    made, player = boost
    made.worker.receive(buffer_at(0))
    sink = FakeSink.made[-1]
    sink.size = 0  # la tarjeta no acepta nada: la interfaz estuvo parada
    for ms in range(20, 1000, 20):
        made.worker.receive(buffer_at(ms))
    assert len(made.worker._pending) <= audio_boost.MAX_PENDING_MS * 48 * 2 * 4


def test_without_buffers_it_says_the_backend_does_not_give_them(app, monkeypatch):
    monkeypatch.setattr(audio_boost, "QAudioSink", FakeSink)
    monkeypatch.setattr(audio_boost, "NO_AUDIO_MS", 50)
    player = FakePlayer()
    made = AudioBoost(player, FakeOutput(), threaded=False)
    told = []
    made.unsupported.connect(lambda: told.append(True))
    made.activate()
    assert wait_until(lambda: told)
    made.deactivate()


def test_with_buffers_it_does_not_complain(app, monkeypatch):
    monkeypatch.setattr(audio_boost, "QAudioSink", FakeSink)
    monkeypatch.setattr(audio_boost, "NO_AUDIO_MS", 50)
    player = FakePlayer()
    made = AudioBoost(player, FakeOutput(), threaded=False)
    told = []
    made.unsupported.connect(lambda: told.append(True))
    made.activate()
    made.worker.receive(buffer_at(0))
    assert not wait_until(lambda: told, timeout=0.3)
    made.deactivate()


CLOSE_CHECK = r"""
import math, os, struct, sys, time, wave
import directory_commander_tux_tux
directory_commander_tux_tux.use_ffmpeg_media_backend()  # como el programa: el caso que caía es con el motor FFmpeg
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop
from PySide6.QtWidgets import QApplication
from directory_commander_tux_tux.ui.media_player import MediaPlayer
app = QApplication([])
path = sys.argv[1]
with wave.open(path, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100)
    w.writeframes(b"".join(struct.pack("<h", int(3000 * math.sin(i / 10))) for i in range(44100)))
def spin(s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
m = MediaPlayer({"viewer_muted": True, "viewer_volume_boost": True}); m.show(); m.load(path, play=True); spin(0.8)
m.volume.setValue(150); spin(0.4); assert m.boost.active; m.volume.setValue(100); spin(0.3)
for widget in app.topLevelWidgets():
    widget.close(); widget.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
QCoreApplication.processEvents()
print("cerrado")
"""


def test_closing_the_player_after_boosting_does_not_crash(tmp_path):
    """Con el motor FFmpeg, quitar una salida del reproductor lo hacía caer al destruirlo."""
    import os
    import subprocess
    import sys
    from PySide6.QtMultimedia import QMediaDevices
    if not QMediaDevices.audioOutputs():
        pytest.skip("sin salida de audio")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    result = subprocess.run([sys.executable, "-c", CLOSE_CHECK, str(tmp_path / "tono.wav")], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", env=env, timeout=120,
                            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert result.returncode == 0 and "cerrado" in result.stdout, result.stderr[-2000:]


def test_a_threaded_boost_hands_its_worker_to_the_next_one(app):
    """El trabajador vive en el hilo del audio. Destruirlo allí con `deleteLater` mientras Python soltaba su referencia lo liberaba
    dos veces, y el programa caía: ahora no se destruye, queda libre para el siguiente reproductor."""
    from shiboken6 import Shiboken

    first = AudioBoost(FakePlayer(), FakeOutput())
    worker = first.worker
    assert worker.thread() is not app.thread()
    first.worker.configure(3.0, True)
    first.deleteLater()
    QCoreApplication.sendPostedEvents(None, 52)  # DeferredDelete
    assert wait_until(lambda: worker in audio_boost._idle_workers)
    assert Shiboken.isValid(worker) and worker.gain == 1.0 and not worker.muted and not worker.active
    second = AudioBoost(FakePlayer(), FakeOutput())
    assert second.worker is worker and worker not in audio_boost._idle_workers
    second.deleteLater()
    QCoreApplication.sendPostedEvents(None, 52)
    assert wait_until(lambda: worker in audio_boost._idle_workers)


def test_a_jump_while_inactive_does_not_silence_the_next_activation(boost):
    """Al abrir un vídeo que sigue donde se dejó, la posición salta con el refuerzo apagado. Esa marca se quedaba, y al
    subir del 100 % todo lo que llegaba se tiraba por ser «de antes del salto»: no se oía nada hasta bajar y volver a subir."""
    made, player = boost
    made.deactivate()
    player.jump(18000)
    made.activate()
    made.worker.receive(buffer_at(26000))
    assert len(FakeSink.made[-1].written) > 0


def test_a_wrong_jump_mark_does_not_silence_it_for_long(boost):
    made, player = boost
    made.worker.receive(buffer_at(0))
    sink = FakeSink.made[-1]
    player.jump(9000)  # pero el audio sigue llegando de donde estaba
    before = len(sink.written)
    for ms in range(20, 1000, 20):
        made.worker.receive(buffer_at(ms))
    assert len(sink.written) == before  # durante un segundo se tira, por si es de antes del salto
    for ms in range(1000, 1100, 20):
        made.worker.receive(buffer_at(ms))
    assert len(sink.written) > before  # después, suena
