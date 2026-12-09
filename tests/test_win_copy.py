"""La copia con la función de Windows (CopyFileExW): avance, pausa, omitir, cancelar y errores."""
import os
import time

import pytest

from directory_commander_tux_tux.core import fsops, win_copy

pytestmark = pytest.mark.skipif(not win_copy.available, reason="solo en Windows")
SIZE = 48 * 1024 * 1024  # lo bastante grande para que Windows avise varias veces por el camino


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "origen.bin"
    block = os.urandom(1024 * 1024)
    with open(path, "wb") as out:
        for _ in range(SIZE // len(block)):
            out.write(block)
    return path


def test_it_copies_and_reports_every_byte(source, tmp_path):
    seen = []
    target = tmp_path / "copia.bin"
    win_copy.copy_file(str(source), str(target), seen.append)
    assert target.read_bytes() == source.read_bytes()
    assert sum(seen) == SIZE and len(seen) > 1  # por el camino, no solo al final


@pytest.mark.parametrize("reason", ["skip", "cancel"])
def test_stopping_half_way_leaves_nothing_behind(source, tmp_path, reason):
    target = tmp_path / "copia.bin"
    done = []
    with pytest.raises(win_copy.Stopped) as stopped:
        win_copy.copy_file(str(source), str(target), done.append, stop=lambda: reason if sum(done) >= SIZE // 4 else "")
    assert stopped.value.reason == reason
    assert not target.exists() and sum(done) < SIZE  # Windows borra lo copiado a medias


def test_a_pause_waits_without_failing(source, tmp_path):
    until = time.monotonic() + 0.4
    started = time.monotonic()
    win_copy.copy_file(str(source), str(tmp_path / "copia.bin"), lambda _n: None, paused=lambda: time.monotonic() < until)
    assert time.monotonic() - started >= 0.35


def test_errors_in_the_progress_function_and_in_windows_come_out_as_exceptions(source, tmp_path):
    def broken(_n):
        raise ValueError("falla al avisar")

    with pytest.raises(ValueError):
        win_copy.copy_file(str(source), str(tmp_path / "copia.bin"), broken)
    with pytest.raises(OSError):
        win_copy.copy_file(str(tmp_path / "no-existe.bin"), str(tmp_path / "copia.bin"), lambda _n: None)


def test_transfer_uses_it_and_skipping_moves_on_to_the_next_file(source, tmp_path):
    other = tmp_path / "otro.txt"
    other.write_text("hola")
    target = tmp_path / "destino"
    target.mkdir()
    sink = fsops.ProgressSink()
    sink.transfer = fsops.TransferState()
    real = win_copy.copy_file

    def skip_the_big_one(src, dest, progress, paused, stop):
        if src.endswith("origen.bin"):
            sink.skip_current()
        return real(src, dest, progress, paused, stop)

    original_copy = win_copy.copy_file
    win_copy.copy_file = skip_the_big_one
    try:
        result = fsops.transfer([str(source), str(other)], str(target), sink=sink)
    finally:
        win_copy.copy_file = original_copy
    assert not (target / "origen.bin").exists() and not any(name.endswith(fsops.PART_SUFFIX) for name in os.listdir(target))
    assert (target / "otro.txt").read_text() == "hola" and not result.errors
