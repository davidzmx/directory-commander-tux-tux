"""Buscar en las carpetas de un servidor: el recorrido, lo que no se puede hacer allí y los resultados que se guardan."""
import stat

import pytest

from directory_commander_tux_tux.core import file_search, fsops, listing, remote, remote_ops, share_server
from directory_commander_tux_tux.core.file_search import default_state, run_search
from directory_commander_tux_tux.core.ftp import Attrs
from directory_commander_tux_tux.core.share_server import ShareSettings

SERVER = "yo@servidor:22"
ROOT = f"sftp://{SERVER}/datos"


class FakeChannel:
    """Un árbol en memoria con lo que se usa de un canal SFTP: {ruta: [Attrs]} y las carpetas que no se dejan leer."""

    def __init__(self, tree, denied=(), cut_after=None):
        self.tree, self.denied, self.cut_after = tree, set(denied), cut_after
        self.listed = []
        self.closed = False

    def listdir_attr(self, inner):
        if self.cut_after is not None and len(self.listed) >= self.cut_after:
            raise EOFError("el servidor ya no responde")
        self.listed.append(inner)
        if inner in self.denied:
            raise PermissionError(13, "Permission denied")
        if inner not in self.tree:
            raise FileNotFoundError(2, "No such file")
        return list(self.tree[inner])

    def stat(self, inner):
        raise FileNotFoundError(2, "No such file")

    def close(self):
        self.closed = True


class FakeConnection:
    server = SERVER
    alive = True

    def __init__(self, channel):
        self.channel = channel

    def new_sftp(self):
        return self.channel


def folder(name):
    return Attrs(name, stat.S_IFDIR | 0o755, 0, 1_000_000.0)


def file(name, size=10, mtime=1_700_000_000.0, mode=0o644):
    return Attrs(name, stat.S_IFREG | mode, size, mtime)


TREE = {
    "/datos": [file("informe.pdf", 2000), file("notas.txt"), folder("fotos"), folder(".oculta"), folder("cache")],
    "/datos/fotos": [file("playa.jpg", 5_000_000), file("informe viejo.pdf", 100, mtime=1.0)],
    "/datos/.oculta": [file("informe secreto.pdf")],
    "/datos/cache": [file("informe.tmp")],
}


@pytest.fixture
def server(monkeypatch):
    channel = FakeChannel(TREE)
    monkeypatch.setattr(remote, "connection_for", lambda path: FakeConnection(channel))
    monkeypatch.setattr(listing, "_remote_entries", {})
    return channel


def spec(**changes):
    state = default_state()
    state["roots"] = [ROOT]
    state["exclude"] = []
    for key, value in changes.items():
        state[key] = {**state[key], **value} if isinstance(state.get(key), dict) else value
    return state


def names(found):
    return sorted(remote.name_of(path) for path in found.paths)


def test_it_walks_the_server_and_checks_each_rule(server):
    found = run_search(spec(name={"text": "informe"}))
    assert names(found) == ["informe secreto.pdf", "informe viejo.pdf", "informe.pdf", "informe.tmp"]
    assert all(path.startswith(f"sftp://{SERVER}/datos/") for path in found.paths)
    assert not found.notes and not found.denied and server.closed  # su propio canal, cerrado al acabar


def test_size_kind_date_and_subfolders_work_as_on_this_computer(server):
    assert names(run_search(spec(size={"op": "greater", "first": 1.0, "unit": "MB"}))) == ["playa.jpg"]
    assert names(run_search(spec(kind={"kind": "folders"}))) == [".oculta", "cache", "fotos"]
    assert names(run_search(spec(name={"text": "informe"}, subfolders=False))) == ["informe.pdf"]
    old = names(run_search(spec(name={"text": "informe"}, date={"op": "before", "first": "1990-01-01"})))
    assert old == ["informe viejo.pdf"]


def test_exclusions_and_hidden_folders_are_skipped(server):
    found = run_search(spec(name={"text": "informe"}, exclude=["cache"], exclude_hidden=True))
    assert names(found) == ["informe viejo.pdf", "informe.pdf"]
    assert "/datos/cache" not in server.listed and "/datos/.oculta" not in server.listed
    # Una ruta del servidor, con «/» aunque este equipo use otro separador.
    assert names(run_search(spec(name={"text": "informe"}, exclude=["/datos/fotos/*"]))) == ["informe secreto.pdf", "informe.pdf", "informe.tmp"]


def test_a_folder_it_cannot_read_is_reported_and_the_rest_is_searched(monkeypatch):
    channel = FakeChannel(TREE, denied={"/datos/fotos"})
    monkeypatch.setattr(remote, "connection_for", lambda path: FakeConnection(channel))
    found = run_search(spec(name={"text": "informe"}))
    assert found.denied == [f"sftp://{SERVER}/datos/fotos"]
    assert "informe.pdf" in names(found)


def test_a_lost_connection_keeps_what_was_found(monkeypatch):
    channel = FakeChannel(TREE, cut_after=1)
    monkeypatch.setattr(remote, "connection_for", lambda path: FakeConnection(channel))
    found = run_search(spec(name={"text": "informe"}))
    assert names(found) == ["informe.pdf"]
    assert any("Se cortó la conexión" in note for note in found.notes)


def test_without_a_connection_it_says_so(monkeypatch):
    def none(path):
        raise OSError("No hay conexión con yo@servidor:22: conecta desde su perfil")

    monkeypatch.setattr(remote, "connection_for", none)
    found = run_search(spec(name={"text": "informe"}))
    assert not found.paths and found.notes == ["No hay conexión con yo@servidor:22: conecta desde su perfil"]


def test_what_a_server_cannot_do_is_explained(server):
    found = run_search(spec(content={"text": "hola"}, archives=True, date={"op": "after", "field": "created", "first": "1970-01-01"}))
    assert not found.paths  # el texto no se busca: no se da por encontrado lo que no se ha mirado
    assert len(found.notes) == 3
    assert any("texto" in note for note in found.notes) and any("comprimidos" in note for note in found.notes)
    assert any("creación" in note for note in found.notes)


def test_it_tells_which_folder_it_is_looking_at(server):
    folders = []
    run_search(spec(name={"text": "zzz"}), on_folder=folders.append)
    assert folders[0] == ROOT and f"sftp://{SERVER}/datos/fotos" in folders


def test_cancelling_stops_the_walk(server):
    calls = []

    def cancelled():
        calls.append(1)
        return len(calls) > 3

    found = run_search(spec(), is_cancelled=cancelled)
    assert found.cancelled and len(server.listed) <= 1


def test_found_entries_are_shown_without_asking_the_server_again(server, monkeypatch):
    found = run_search(spec(name={"text": "playa"}))
    listing.set_results("remota", found.paths)
    monkeypatch.setattr(remote, "stat_entry", lambda path: pytest.fail("se ha vuelto a preguntar al servidor"))
    entries = listing.list_dir(listing.results_path("remota"))
    assert [(entry.name, entry.size, entry.is_dir) for entry in entries] == [("playa.jpg", 5_000_000, False)]


def test_a_result_that_was_not_found_by_searching_is_asked_for(monkeypatch):
    monkeypatch.setattr(listing, "_remote_entries", {})
    path = f"sftp://{SERVER}/datos/otro.txt"
    monkeypatch.setattr(remote, "stat_entry", lambda asked: listing.Entry("otro.txt", asked, False, 3))
    listing.set_results("remota", [path, f"sftp://{SERVER}/datos/no-existe.txt"])
    monkeypatch.setattr(remote, "stat_entry", lambda asked: listing.Entry("otro.txt", asked, False, 3) if asked == path else (_ for _ in ()).throw(FileNotFoundError(asked)))
    assert [entry.name for entry in listing.list_dir(listing.results_path("remota"))] == ["otro.txt"]


def test_what_the_program_deletes_or_renames_leaves_the_results(server, monkeypatch):
    found = run_search(spec(name={"text": "informe"}))
    listing.set_results("remota", found.paths)
    listing.forget_remote_entries([f"sftp://{SERVER}/datos/fotos"])  # una carpeta: también lo de dentro
    listing.forget_remote_entries([f"sftp://{SERVER}/datos/informe.pdf"])
    monkeypatch.setattr(remote, "stat_entry", lambda path: (_ for _ in ()).throw(FileNotFoundError(path)))
    assert sorted(entry.name for entry in listing.list_dir(listing.results_path("remota"))) == ["informe secreto.pdf", "informe.tmp"]


def test_local_and_remote_folders_are_searched_together(server, tmp_path):
    (tmp_path / "informe local.pdf").write_text("x")
    found = run_search({**spec(name={"text": "informe"}), "roots": [str(tmp_path), ROOT]})
    assert str(tmp_path / "informe local.pdf") in found.paths
    assert f"sftp://{SERVER}/datos/informe.pdf" in found.paths


def test_deleting_mixed_results_deletes_each_where_it_is(tmp_path, monkeypatch):
    local = tmp_path / "local.txt"
    local.write_text("x")
    removed = []
    monkeypatch.setattr(remote_ops, "delete_paths", lambda paths, sink=None: removed.extend(paths) or fsops.OpResult(done=len(paths)))
    with pytest.raises(OSError):
        fsops.delete_paths([str(local), ROOT + "/a.txt"])  # en un servidor no hay papelera
    result = fsops.delete_paths([str(local), ROOT + "/a.txt"], permanent=True)
    assert removed == [ROOT + "/a.txt"] and not local.exists() and result.done == 2


# ---------------------------------------------------------------- con un servidor SFTP de verdad, el del propio programa
USER, PASSWORD = "invitado", "clave-de-prueba"


@pytest.fixture
def real_server(tmp_path, monkeypatch):
    monkeypatch.setattr(share_server, "_service_active", lambda name: False)
    monkeypatch.setattr(share_server, "FAILURE_DELAY", 0.0)
    monkeypatch.setattr(listing, "_remote_entries", {})
    shared = tmp_path / "compartida"
    (shared / "sub" / "más hondo").mkdir(parents=True)
    (shared / "informe.pdf").write_bytes(b"1" * 100)
    (shared / "sub" / "más hondo" / "informe final.pdf").write_bytes(b"2" * 50)
    (shared / "sub" / "foto.jpg").write_bytes(b"3")
    settings = ShareSettings(str(shared), "sftp", 0, USER, PASSWORD, host="127.0.0.1", writable=True)
    share = share_server.create(settings, lambda *args: None, key_path=str(tmp_path / "clave" / "host_key"))
    share.start()
    known = str(tmp_path / "known_hosts")  # nunca el ~/.ssh de este equipo
    profile = remote.Profile("prueba", "127.0.0.1", share.settings.port, USER)
    try:
        remote.connect(profile, PASSWORD, known)
    except remote.UnknownHostKey as exc:
        remote.accept_host_key(exc.host, exc.port, exc.key, known)
        connection = remote.connect(profile, PASSWORD, known)
    else:
        connection = remote.connection_for(remote.make_path(profile.server))
    yield shared, remote.make_path(connection.server, "/")
    remote.disconnect(connection.server)
    share.stop()


def test_searching_a_real_sftp_server(real_server):
    shared, root = real_server
    state = spec(name={"text": "informe"})
    state["roots"] = [root]
    folders = []
    found = run_search(state, on_folder=folders.append)
    assert names(found) == ["informe final.pdf", "informe.pdf"] and not found.notes
    assert any(folder.endswith("/sub/más hondo") for folder in folders)
    listing.set_results("real", found.paths)
    entries = {entry.name: entry for entry in listing.list_dir(listing.results_path("real"))}
    assert entries["informe.pdf"].size == 100 and entries["informe final.pdf"].size == 50
    # Borrar desde los resultados: desaparece del servidor y de la lista.
    fsops.delete_paths([entries["informe.pdf"].path], permanent=True)
    assert not (shared / "informe.pdf").exists()
    assert [entry.name for entry in listing.list_dir(listing.results_path("real"))] == ["informe final.pdf"]


def test_a_real_search_copies_its_results_here(real_server, tmp_path):
    shared, root = real_server
    state = spec(name={"text": "final"})
    state["roots"] = [root]
    found = run_search(state)
    target = tmp_path / "aquí"
    target.mkdir()
    result = fsops.transfer(found.paths, str(target))
    assert not result.errors and (target / "informe final.pdf").read_bytes() == b"2" * 50
    moved = fsops.transfer(found.paths, str(tmp_path), move=True)
    assert not moved.errors and (tmp_path / "informe final.pdf").exists()
    listing.set_results("real", found.paths)
    assert listing.list_dir(listing.results_path("real")) == []  # se movió: ya no está donde se encontró
