"""Colecciones: la lista guardada, sin repetidos, y cómo siguen a los archivos que el programa mueve, renombra o borra."""
import os
import sys

import pytest

from directory_commander_tux_tux.core import file_attributes, file_collections, fsops
from directory_commander_tux_tux.core.file_collections import KEY, CollectionStore


@pytest.fixture
def store():
    changes = []
    made = CollectionStore({}, on_change=lambda: changes.append(1))
    made.changes = changes
    yield made
    file_collections.register(None)


def test_create_add_without_repeating_and_remove(store, tmp_path):
    a, b = str(tmp_path / "a.txt"), str(tmp_path / "b.txt")
    assert store.create("Trámite", [a]) == "Trámite"
    assert store.add("trámite", [a, b, b]) == 1  # el nombre, sin distinguir mayúsculas; lo repetido no entra
    assert store.paths("Trámite") == [a, b]
    if sys.platform == "win32":
        assert store.add("Trámite", [a.upper()]) == 0  # en Windows, la misma ruta escrita con otras mayúsculas
    assert store.remove("Trámite", [a]) == 1 and store.paths("Trámite") == [b]
    assert store.changes and store.config[KEY] == [{"name": "Trámite", "paths": [b]}]


def test_only_paths_of_this_computer(store, tmp_path):
    import zipfile
    with zipfile.ZipFile(tmp_path / "c.zip", "w") as made:
        made.writestr("dentro.txt", "x")
    store.create("Mixta")
    added = store.add("Mixta", [str(tmp_path / "x.txt"), "sftp://ana@nas:22/x", "webdav://nas:80/x",
                                str(tmp_path / "c.zip" / "dentro.txt"), "<resultados:x>", ""])
    assert added == 1 and store.paths("Mixta") == [str(tmp_path / "x.txt")]


def test_names_are_checked(store):
    store.create("Fotos")
    with pytest.raises(FileExistsError):
        store.create("fotos")
    for bad in ("", "   ", "a/b", "a>b", "x" * 81):
        with pytest.raises(ValueError):
            store.create(bad)
    store.create("Viaje")
    with pytest.raises(FileExistsError):
        store.rename("Viaje", "FOTOS")
    store.rename("Viaje", "Viaje 2024")
    assert store.names() == ["Fotos", "Viaje 2024"] and store.find("viaje 2024") == "Viaje 2024"
    store.delete("fotos")
    assert store.names() == ["Viaje 2024"]


def test_what_is_read_is_cleaned(tmp_path):
    raw = [{"name": "A", "paths": [str(tmp_path / "1"), str(tmp_path / "1"), 5, "sftp://x@y:22/z"]}, {"name": "a", "paths": []},
           {"name": "B"}, {"paths": []}, "basura", {"name": "C/D", "paths": []}]
    assert file_collections.clean(raw) == [{"name": "A", "paths": [str(tmp_path / "1")]}, {"name": "B", "paths": []}]
    assert file_collections.clean(None) == []


def test_a_missing_file_is_kept(store, tmp_path):
    store.create("Faltan", [str(tmp_path / "no existe.txt")])
    assert store.paths("Faltan") == [str(tmp_path / "no existe.txt")]  # para poder buscar adónde fue


# ------------------------------------------------------------------ lo que hace el programa
def test_the_program_moving_renaming_and_deleting_updates_collections(store, tmp_path):
    file_collections.register(store)
    folder = tmp_path / "proyecto"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "plano.pdf").write_bytes(b"x")
    (folder / "nota.txt").write_bytes(b"y")
    store.create("Proyecto", [str(folder / "nota.txt"), str(folder / "sub" / "plano.pdf"), str(folder / "sub")])

    fsops.rename_one(str(folder / "nota.txt"), "notas.txt")
    assert str(folder / "notas.txt") in store.paths("Proyecto")
    target = tmp_path / "otro sitio"
    target.mkdir()
    fsops.transfer([str(folder / "sub")], str(target), move=True)
    assert store.paths("Proyecto") == [str(folder / "notas.txt"), str(target / "sub" / "plano.pdf"), str(target / "sub")]
    fsops.delete_paths([str(target / "sub")], permanent=True)
    assert store.paths("Proyecto") == [str(folder / "notas.txt")]  # lo borrado sale, también lo de dentro


def test_copying_does_not_change_a_collection(store, tmp_path):
    file_collections.register(store)
    (tmp_path / "a.txt").write_bytes(b"x")
    store.create("Una", [str(tmp_path / "a.txt")])
    before = len(store.changes)
    file_attributes.copied(str(tmp_path / "a.txt"), str(tmp_path / "copia.txt"))
    assert store.paths("Una") == [str(tmp_path / "a.txt")] and len(store.changes) == before


def test_replace_links_a_missing_file_to_where_it_is_now(store, tmp_path):
    store.create("Una", [str(tmp_path / "antes.txt"), str(tmp_path / "otro.txt")])
    assert store.replace("Una", str(tmp_path / "antes.txt"), str(tmp_path / "ahora.txt"))
    assert store.paths("Una") == [str(tmp_path / "ahora.txt"), str(tmp_path / "otro.txt")]
    assert not store.replace("Una", str(tmp_path / "ahora.txt"), str(tmp_path / "otro.txt"))  # ya está: no se repite
    assert not store.replace("Una", str(tmp_path / "ahora.txt"), "sftp://x@y:22/z")


def test_there_is_a_limit(store, tmp_path, monkeypatch):
    monkeypatch.setattr(file_collections, "MAX_ITEMS", 3)
    store.create("Grande")
    assert store.add("Grande", [str(tmp_path / f"{n}.txt") for n in range(10)]) == 3
    assert os.path.basename(store.paths("Grande")[-1]) == "2.txt"
