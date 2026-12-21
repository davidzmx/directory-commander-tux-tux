"""El limitador del volumen por encima del 100%: sube lo bajo tal cual y no deja que lo fuerte pase del techo ni se deforme."""
import array
import math

import pytest

from directory_commander_tux_tux.core.audio_gain import EnvelopeLimiter

RATE = 48000


def sine(amplitude, seconds=0.5, channels=2, freq=440.0):
    frames = int(RATE * seconds)
    return array.array("f", (amplitude * math.sin(2 * math.pi * freq * (i // channels) / RATE) for i in range(frames * channels)))


def floats(data):
    out = array.array("f")
    out.frombytes(data)
    return out


def distortion(output, source):
    """Diferencia con la onda original escalada al mismo pico, relativa a su energía."""
    peak, top = max(map(abs, output)), max(map(abs, source))
    clean = [value / top * peak for value in source]
    error = sum((a - b) ** 2 for a, b in zip(output, clean))
    return math.sqrt(error / sum(c * c for c in clean))


def test_quiet_audio_is_raised_exactly():
    source = sine(0.1)
    output = floats(EnvelopeLimiter(RATE, 2).process(source.tobytes(), "float", 3.0))
    assert max(map(abs, output)) == pytest.approx(0.3, abs=1e-3)
    assert distortion(output, source) < 1e-4


def test_loud_audio_never_passes_one_and_keeps_its_shape():
    source = sine(0.9, seconds=1.0)
    output = floats(EnvelopeLimiter(RATE, 2).process(source.tobytes(), "float", 4.0))
    assert max(map(abs, output)) < 1.0
    settled = len(output) // 2  # tras bajar la ganancia: la forma de onda se conserva
    assert distortion(output[settled:], source[settled:]) < 0.005


def test_hard_clipping_would_distort_much_more():
    source = sine(0.9, seconds=0.2)
    clipped = [max(-1.0, min(1.0, value * 4.0)) for value in source]
    assert distortion(clipped, source) > 0.2  # por eso hace falta la envolvente


def test_state_carries_across_buffers_without_jumps():
    limiter = EnvelopeLimiter(RATE, 2)
    source = sine(0.9, seconds=0.4)
    half = len(source) // 2
    first = floats(limiter.process(source[:half].tobytes(), "float", 4.0))
    gain_after_first = limiter.current_gain
    second = floats(limiter.process(source[half:].tobytes(), "float", 4.0))
    whole = floats(EnvelopeLimiter(RATE, 2).process(source.tobytes(), "float", 4.0))
    assert gain_after_first < 4.0
    assert max(abs(a - b) for a, b in zip(list(first) + list(second), whole)) < 1e-6


def test_reset_forgets_the_reduced_gain():
    limiter = EnvelopeLimiter(RATE, 2)
    limiter.process(sine(0.9, seconds=0.2).tobytes(), "float", 4.0)
    assert limiter.current_gain < 2.0
    limiter.reset()
    output = floats(limiter.process(sine(0.05, seconds=0.05).tobytes(), "float", 4.0))
    assert max(map(abs, output)) == pytest.approx(0.2, abs=2e-3)  # lo bajo, otra vez ×4 desde el principio


def test_int16_mono_is_raised_and_limited():
    source = array.array("h", (int(30000 * math.sin(2 * math.pi * 440 * i / RATE)) for i in range(RATE // 2)))
    output = array.array("h")
    output.frombytes(EnvelopeLimiter(RATE, 1).process(source.tobytes(), "int16", 4.0))
    assert len(output) == len(source)
    assert max(map(abs, output)) <= 32767 * 0.96
    quiet = array.array("h", (int(1000 * math.sin(2 * math.pi * 440 * i / RATE)) for i in range(RATE // 10)))
    raised = array.array("h")
    raised.frombytes(EnvelopeLimiter(RATE, 1).process(quiet.tobytes(), "int16", 4.0))
    assert max(map(abs, raised)) == pytest.approx(4 * max(map(abs, quiet)), abs=2)


def test_uint8_keeps_its_middle_point():
    silence = bytes([128] * 200)
    assert EnvelopeLimiter(RATE, 2).process(silence, "uint8", 4.0) == silence


def test_gain_one_leaves_the_audio_untouched():
    source = sine(0.5, seconds=0.05).tobytes()
    assert EnvelopeLimiter(RATE, 2).process(source, "float", 1.0) == source


def test_it_is_cheap_enough_for_live_playback():
    import time
    source = sine(0.5, seconds=1.0).tobytes()
    limiter = EnvelopeLimiter(RATE, 2)
    started = time.perf_counter()
    limiter.process(source, "float", 2.0)
    assert time.perf_counter() - started < 0.25  # un segundo de audio estéreo, con mucho margen
