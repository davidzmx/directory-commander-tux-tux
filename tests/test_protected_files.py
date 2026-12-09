"""Archivos protegidos contra borrado (solo lectura en Windows): al borrar o al mover se pregunta si quitar la protección."""
import os
import stat
import sys

import pytest

from directory_commander_tux_tux.core import fsops

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="el atributo de solo lectura que impide borrar es de Windows")


def protected_file(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.chmod(path, stat.S_IREAD)
    assert fsops.is_protected(str(path))
    return path


def answers(*replies):
    asked = []
    queue = list(replies)

    def ask(path):
        asked.append(os.path.basename(path))
        return queue.pop(0)

    return ask, asked


def test_without_asking_it_is_an_error_as_before(tmp_path):
    target = protected_file(tmp_path / "a.txt")
    result = fsops.delete_paths([str(target)], permanent=True)
    assert result.errors and target.exists()


def test_unprotect_deletes_it_and_skip_leaves_it(tmp_path):
    first, second = protected_file(tmp_path / "a.txt"), protected_file(tmp_path / "b.txt")
    ask, asked = answers("unprotect", "skip")
    result = fsops.delete_paths([str(first), str(second)], permanent=True, ask_protected=ask)
    assert asked == ["a.txt", "b.txt"]
    assert not first.exists() and second.exists()
    assert result.done == 1 and result.skipped == 1 and not result.errors  # omitir no es un error


def test_for_all_is_remembered_also_inside_folders(tmp_path):
    folder = tmp_path / "carpeta"
    for name in ("uno.txt", "dos.txt", "sub/tres.txt"):
        protected_file(folder / name)
    (folder / "libre.txt").write_text("y")
    ask, asked = answers("unprotect_all")
    result = fsops.delete_paths([str(folder)], permanent=True, ask_protected=ask)
    assert len(asked) == 1 and not folder.exists() and result.done == 1


def test_skipping_inside_a_folder_keeps_the_folder_with_what_was_left(tmp_path):
    folder = tmp_path / "carpeta"
    kept = protected_file(folder / "guardado.txt")
    (folder / "libre.txt").write_text("y")
    ask, _asked = answers("skip_all")
    result = fsops.delete_paths([str(folder)], permanent=True, ask_protected=ask)
    assert kept.exists() and not (folder / "libre.txt").exists()
    assert result.skipped == 1 and not result.errors


def test_cancel_stops_everything(tmp_path):
    first, second = protected_file(tmp_path / "a.txt"), tmp_path / "b.txt"
    second.write_text("y")
    ask, _asked = answers(None)
    result = fsops.delete_paths([str(first), str(second)], permanent=True, ask_protected=ask)
    assert result.cancelled and first.exists() and second.exists()


def test_moving_to_another_drive_asks_before_deleting_the_original(tmp_path, monkeypatch):
    source = protected_file(tmp_path / "origen" / "serie.mkv", "video")
    (tmp_path / "destino").mkdir()
    monkeypatch.setattr(fsops.os, "rename", lambda *a: (_ for _ in ()).throw(OSError(18, "EXDEV")))  # como entre dos unidades
    ask, asked = answers("unprotect")
    result = fsops.transfer([str(source)], str(tmp_path / "destino"), move=True, ask_protected=ask)
    assert asked == ["serie.mkv"] and not source.exists() and (tmp_path / "destino" / "serie.mkv").read_text() == "video"
    assert not result.errors
    again = protected_file(tmp_path / "origen" / "otra.mkv", "video")
    ask, _asked = answers("skip")
    result = fsops.transfer([str(again)], str(tmp_path / "destino"), move=True, ask_protected=ask)
    assert again.exists() and (tmp_path / "destino" / "otra.mkv").exists()  # copiado; el original protegido se queda
    assert result.skipped == 1 and not result.errors
