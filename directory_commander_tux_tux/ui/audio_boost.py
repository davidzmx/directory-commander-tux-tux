"""Volumen por encima del 100%: el audio decodificado pasa por la ganancia con el limitador y sale por su propia salida.

`QAudioOutput` no pasa de volumen 1. Con este camino el reproductor entrega el audio ya decodificado
(`QAudioBufferOutput`), al ritmo de la reproducción, y aquí se sube y se manda a la tarjeta con `QAudioSink`.
Solo lo admite el motor FFmpeg de Qt: si en poco tiempo no llega nada, se avisa con `unsupported` y se vuelve al camino normal.

El audio llega cuando su fotograma ya se está mostrando, así que lo que se guarda por delante en la tarjeta es retraso;
con poco guardado, un parón de la interfaz deja la tarjeta sin datos (un corte). Medido en Windows: con 40 ms el sonido va
50-60 ms por detrás de la imagen (tolerable: el oído admite mejor el sonido retrasado que adelantado) y aguanta parones de
la interfaz de 50 ms sin cortes; con 20 ms, los de 30 ms ya cortan. El trabajo va en un hilo propio: en el de la interfaz,
un parón de 80 ms cortaba 630 ms de cada 6 s; aquí, 52.
"""
from __future__ import annotations

import atexit
import os
import threading
import time

from PySide6.QtCore import QCoreApplication, QMetaObject, QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtMultimedia import QAudioBuffer, QAudioBufferOutput, QAudioFormat, QAudioSink, QMediaDevices, QMediaPlayer

from ..core.audio_gain import EnvelopeLimiter

SAMPLE_FORMATS = {QAudioFormat.SampleFormat.Float: "float", QAudioFormat.SampleFormat.Int16: "int16",
                  QAudioFormat.SampleFormat.Int32: "int32", QAudioFormat.SampleFormat.UInt8: "uint8"}
DEVICE_BUFFER_MS = 100  # el tamaño de la salida; no se llena entera
TARGET_LATENCY_MS = 40  # lo que se deja en la tarjeta por delante: el sonido va esto por detrás de la imagen (medido: 50-60 ms en total)
MAX_PENDING_MS = 45  # lo que espera a entrar. Al empezar y tras un salto el audio llega a ráfagas: lo que sobra se tira
PUMP_MS = 4
JUMP_US = 50_000  # un búfer que no sigue al anterior: hubo un salto
SEEK_MS = 1000  # la posición saltó al menos esto: lo que llegue lejos de ella es de antes del salto
STALE_US = 300_000  # en marcha normal un búfer no se separa de la posición más de unos 65 ms
STALE_GIVE_UP_US = 1_000_000  # tirados por viejos más que esto seguido: la marca del salto no era buena, y suena lo que llega
NO_AUDIO_MS = 800  # reproduciendo y sin búferes en este tiempo: el motor no los entrega
LOG_PATH = os.environ.get("DCTT_AUDIO_LOG")  # diagnóstico: con una ruta, se apunta ahí lo que pasa con la salida del refuerzo
LOG_EVERY_S = 1.0


def _log(text: str) -> None:
    if not LOG_PATH:
        return
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as out:
            out.write(f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} [{threading.current_thread().name}] {text}\n")
    except OSError:
        pass

_thread: QThread | None = None
# Los trabajadores no se destruyen nunca mientras dura el programa: uno de Python que destruye `deleteLater` en otro hilo puede
# liberarse dos veces (Python suelta su última referencia a la vez) y el programa cae. Al irse su reproductor vuelve a la lista
# de libres, y lo usa el siguiente.
_workers: list = []
_idle_workers: list = []


def _audio_thread() -> QThread:
    """Uno para todos los reproductores. Se para al salir del programa."""
    global _thread
    if _thread is None:
        _thread = QThread()
        _thread.setObjectName("refuerzo de audio")
        _thread.start()
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_stop_thread)
        atexit.register(_stop_thread)
    return _thread


def _take_worker() -> "_Worker":
    if _idle_workers:
        return _idle_workers.pop()
    worker = _Worker()
    worker.moveToThread(_audio_thread())
    _workers.append(worker)
    return worker


def _stop_thread() -> None:
    global _thread
    if _thread is not None:
        for worker in _workers:  # se cierran en su hilo y pasan al principal: Python los destruye al final sin tocar otro hilo
            QMetaObject.invokeMethod(worker, "shut_down", Qt.ConnectionType.BlockingQueuedConnection)
        _thread.quit()
        _thread.wait(2000)
        _thread = None


class _Worker(QObject):
    """Todo lo que toca los búferes y la tarjeta. Vive en el hilo del audio (o en el de quien lo crea, en las pruebas)."""

    audioArrived = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.active = False
        self.gain = 1.0
        self.muted = False
        self.playing = False
        self._sink: QAudioSink | None = None
        self._device = None
        self._format: tuple | None = None
        self._limiter: EnvelopeLimiter | None = None
        self._pending = bytearray()
        self._bytes_per_ms = 0.0
        self._frame_bytes = 1
        self._expected_us: int | None = None
        self._seek_ms: int | None = None
        self._skipped_us = 0
        self._told = False
        self._pump = QTimer(self)  # se mueve de hilo con él
        self._pump.setInterval(PUMP_MS)
        self._pump.timeout.connect(self._write)

    # ------------------------------------------------------------ órdenes (desde la interfaz)
    @Slot(bool)
    def set_active(self, active: bool) -> None:
        _log(f"trabajador: activo={active} reproduciendo={self.playing} salida={'sí' if self._sink else 'no'}")
        self.active = active
        self._told = False
        self._seek_ms = None  # un salto de cuando no estaba activo ya no cuenta: dejaba en silencio la primera subida
        if active:
            self._pump.start()
        else:
            self._pump.stop()
            self._close_sink()

    @Slot(float, bool)
    def configure(self, gain: float, muted: bool) -> None:
        self.gain, self.muted = max(0.0, gain), muted

    @Slot(int)
    def seek(self, position_ms: int) -> None:
        if self.active:  # inactivo no llega nada que tirar, y la marca se quedaría para cuando se active
            self._seek_ms, self._skipped_us = position_ms, 0

    @Slot(str)
    def set_state(self, state: str) -> None:
        self.playing = state == "playing"
        if self._sink is None:
            return
        if state == "playing":
            self._sink.resume()
        elif state == "paused":
            self._sink.suspend()
        else:
            self.drop()

    @Slot()
    def drop(self) -> None:
        """Tras un salto o al cambiar de archivo: lo que quedaba por sonar es de otro sitio."""
        self._pending.clear()
        self._expected_us = None
        if self._limiter is not None:
            self._limiter.reset()
        if self._sink is not None:
            self._sink.reset()
            self._device = self._sink.start()
            if not self.playing:
                self._sink.suspend()

    @Slot()
    def retire(self) -> None:
        """Su reproductor ya no existe: queda libre para otro."""
        self.set_active(False)
        self.gain, self.muted, self.playing = 1.0, False, False
        _idle_workers.append(self)

    @Slot()
    def shut_down(self) -> None:
        self.set_active(False)
        app = QCoreApplication.instance()
        if app is not None:
            self.moveToThread(app.thread())

    @Slot()
    def device_changed(self) -> None:
        self._close_sink()  # el siguiente búfer abre la salida predeterminada de ahora

    # ------------------------------------------------------------ búferes
    @Slot(QAudioBuffer)
    def receive(self, buffer) -> None:
        if not self.active or not buffer.isValid():
            return
        if not self._told:
            self._told = True
            self.audioArrived.emit()
            _log(f"primer búfer: inicio={buffer.startTime() // 1000} ms, {buffer.format().sampleRate()} Hz, {buffer.format().channelCount()} canales")
        fmt = buffer.format()
        kind = SAMPLE_FORMATS.get(fmt.sampleFormat())
        if kind is None:
            return
        start = buffer.startTime()
        if self._seek_ms is not None:
            if abs(start - self._seek_ms * 1000) > STALE_US and self._skipped_us < STALE_GIVE_UP_US:
                self._skipped_us += buffer.duration()
                return  # de antes del salto
            self._seek_ms = None
            self.drop()
        if self._sink is None or self._format != (fmt.sampleRate(), fmt.channelCount(), kind):
            self._open_sink(fmt, kind)
        elif self._expected_us is not None and abs(start - self._expected_us) > JUMP_US:
            self.drop()
        self._expected_us = start + buffer.duration()
        data = bytes(buffer.constData())
        if self.muted:
            data = bytes(len(data)) if kind != "uint8" else bytes([128]) * len(data)
        else:
            data = self._limiter.process(data, kind, self.gain)
        self._pending.extend(data)
        excess = len(self._pending) - int(MAX_PENDING_MS * self._bytes_per_ms)
        if excess > 0:
            del self._pending[:excess + (-excess) % self._frame_bytes]
        self._write()

    def _open_sink(self, fmt: QAudioFormat, kind: str) -> None:
        self._close_sink()
        self._format = (fmt.sampleRate(), fmt.channelCount(), kind)
        self._bytes_per_ms = fmt.bytesForDuration(1000)
        self._frame_bytes = max(1, fmt.bytesPerFrame())
        self._limiter = EnvelopeLimiter(fmt.sampleRate(), fmt.channelCount())
        device = QMediaDevices.defaultAudioOutput()
        self._sink = QAudioSink(device, fmt, self)
        self._sink.setBufferSize(fmt.bytesForDuration(DEVICE_BUFFER_MS * 1000))
        self._device = self._sink.start()
        if not self.playing:
            self._sink.suspend()
        if LOG_PATH:
            self._logged_at, self._peak = time.monotonic(), 0.0
            _log(f"salida abierta: dispositivo «{device.description()}» (nulo={device.isNull()}), {kind}, {fmt.sampleRate()} Hz, "
                 f"{fmt.channelCount()} canales, búfer={self._sink.bufferSize()} bytes, estado={self._sink.state().name}, "
                 f"error={self._sink.error().name}, reproduciendo={self.playing}")

    def _close_sink(self) -> None:
        if self._sink is not None:
            self._sink.stop()
            self._sink.deleteLater()
        self._sink = None
        self._device = None
        self._format = None
        self._pending.clear()
        self._expected_us = None
        self._seek_ms = None

    def _write(self) -> None:
        if self._device is None or not self._pending:
            return
        free = self._sink.bytesFree()
        room = int(TARGET_LATENCY_MS * self._bytes_per_ms) - (self._sink.bufferSize() - free)
        count = min(room, free, len(self._pending)) // self._frame_bytes * self._frame_bytes
        if count > 0:
            if LOG_PATH:
                self._note_level(count)
            written = self._device.write(bytes(self._pending[:count]))
            if written > 0:
                del self._pending[:written]

    def _note_level(self, count: int) -> None:
        import array

        kind = self._format[2] if self._format else ""
        chunk = bytes(self._pending[:count])
        if kind == "float":
            samples, scale = array.array("f", chunk[:len(chunk) // 4 * 4]), 1.0
        elif kind == "int16":
            samples, scale = array.array("h", chunk[:len(chunk) // 2 * 2]), 32768.0
        else:
            samples, scale = (), 1.0
        if samples:
            self._peak = max(self._peak, max(abs(x) for x in samples) / scale)
        now = time.monotonic()
        if now - self._logged_at >= LOG_EVERY_S:
            sink = self._sink
            _log(f"salida: sonado={sink.processedUSecs() // 1000} ms, en la tarjeta={sink.bufferSize() - sink.bytesFree()} bytes, "
                 f"esperando={len(self._pending)} bytes, pico escrito={self._peak:.3f}, ganancia={self.gain:.2f}, callado={self.muted}, "
                 f"estado={sink.state().name}, error={sink.error().name}")
            self._logged_at, self._peak = now, 0.0


class AudioBoost(QObject):
    """Mientras está activo, el `QAudioOutput` del reproductor sigue conectado pero callado (volumen 0, lo pone quien lo
    activa): el audio que se oye sale por aquí. Ninguna salida se desconecta nunca: con el motor FFmpeg, quitar una salida
    del reproductor (la normal o la de búferes) hace que el programa caiga al destruirlo. La de búferes se conecta la
    primera vez que hace falta y se queda; mientras no está activo, lo que entrega se ignora."""

    unsupported = Signal()
    _activate = Signal(bool)
    _configure = Signal(float, bool)
    _seek = Signal(int)
    _state = Signal(str)
    _drop = Signal()
    _device_changed = Signal()

    def __init__(self, player: QMediaPlayer, normal_output, parent=None, threaded: bool = True) -> None:
        super().__init__(parent)
        self.player = player
        self.normal_output = normal_output
        self.output = QAudioBufferOutput(self)
        self.active = False
        self.gain = 1.0
        self.muted = False
        self._got_audio = False
        self._last_position = 0
        if threaded:
            self.worker = _take_worker()
            self.destroyed.connect(self.worker.retire)
        else:
            self.worker = _Worker()
            self.worker.setParent(self)
        self.output.audioBufferReceived.connect(self.worker.receive)  # llega desde un hilo del motor; va al del audio
        self._activate.connect(self.worker.set_active)
        self._configure.connect(self.worker.configure)
        self._seek.connect(self.worker.seek)
        self._state.connect(self.worker.set_state)
        self._drop.connect(self.worker.drop)
        self._device_changed.connect(self.worker.device_changed)
        self.worker.audioArrived.connect(self._audio_arrived)
        self._watchdog = QTimer(self, singleShot=True, interval=NO_AUDIO_MS, timeout=self._check_audio)
        player.playbackStateChanged.connect(self._state_changed)
        player.positionChanged.connect(self._position_changed)
        player.sourceChanged.connect(lambda _url: self._drop.emit())
        self._devices = QMediaDevices(self)
        self._devices.audioOutputsChanged.connect(self._device_changed.emit)
        self._state_changed(player.playbackState())

    def activate(self) -> None:
        if self.active:
            return
        _log(f"refuerzo activado: ganancia={self.gain:.2f}, callado={self.muted}, estado={self.player.playbackState().name}, "
             f"salida de búferes ya puesta={self.player.audioBufferOutput() is self.output}")
        self.active = True
        self._got_audio = False
        self._configure.emit(self.gain, self.muted)
        self._activate.emit(True)
        if self.player.audioBufferOutput() is not self.output:
            self.player.setAudioBufferOutput(self.output)
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._watchdog.start()

    def deactivate(self) -> None:
        if not self.active:
            return
        _log("refuerzo desactivado")
        self.active = False
        self._watchdog.stop()
        self._activate.emit(False)

    def set_gain(self, gain: float) -> None:
        self.gain = max(0.0, gain)
        self._configure.emit(self.gain, self.muted)

    def set_muted(self, muted: bool) -> None:
        self.muted = muted
        self._configure.emit(self.gain, self.muted)

    def _state_changed(self, state) -> None:
        names = {QMediaPlayer.PlaybackState.PlayingState: "playing", QMediaPlayer.PlaybackState.PausedState: "paused"}
        self._state.emit(names.get(state, "stopped"))
        if state == QMediaPlayer.PlaybackState.PlayingState and self.active and not self._got_audio:
            self._watchdog.start()

    def _position_changed(self, position: int) -> None:
        if abs(position - self._last_position) >= SEEK_MS:
            self._seek.emit(position)
        self._last_position = position

    def _audio_arrived(self) -> None:
        self._got_audio = True
        self._watchdog.stop()

    def _check_audio(self) -> None:
        playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if self.active and playing and not self._got_audio and self.player.hasAudio():
            _log(f"sin búferes en {NO_AUDIO_MS} ms: se vuelve al 100 %")
            self.unsupported.emit()
