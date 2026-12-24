"""Buscar en las carpetas de un servidor: el recorrido, el texto de los archivos, el `find` del propio servidor, lo que no se puede hacer allí y
los resultados que se guardan."""
import io
import os
import shutil
import stat
import subprocess
import sys
import threading

import pytest

from directory_commander_tux_tux.core import file_search, fsops, listing, remote, remote_ops, share_server
from directory_commander_tux_tux.core.file_search import default_state, run_search
from directory_commander_tux_tux.core.ftp import Attrs
from directory_commander_tux_tux.core.share_server import ShareSettings

SERVER = "yo@servidor:22"
ROOT = f"sftp://{SERVER}/datos"


class FakeChannel:
    """Un árbol en memoria con lo que se usa de un canal SFTP: {ruta: [Attrs]} y las carpetas que no se dejan leer."""

    def __init__(self, tree, denied=(), cut_after=None, contents=None):
        self.tree, self.denied, self.cut_after = tree, set(denied), cut_after
        self.contents = contents or {}  # {ruta: bytes} de lo que se puede leer
        self.listed = []
        self.opened = []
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
        if inner in self.contents:
            return Attrs(inner.rsplit("/", 1)[-1], stat.S_IFREG | 0o644, len(self.contents[inner]), 0.0)
        raise FileNotFoundError(2, "No such file")

    def open(self, inner, mode="rb"):
        self.opened.append(inner)
        if inner not in self.contents:
            raise PermissionError(13, "Permission denied")
        data = self.contents[inner]
        if isinstance(data, Exception):
            raise data
        return io.BytesIO(data)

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
    assert not found.paths and not server.opened  # sin permiso para leer: no se da por encontrado lo que no se ha mirado
    assert len(found.notes) == 3
    assert any("Leer los archivos del servidor" in note for note in found.notes) and any("comprimidos" in note for note in found.notes)
    assert any("creación" in note for note in found.notes)


# ---------------------------------------------------------------- el texto, leyendo los archivos
CONTENTS = {"/datos/informe.pdf": b"el informe dice hola", "/datos/notas.txt": "café con leche".encode(),
            "/datos/fotos/informe viejo.pdf": b"nada que ver"}


@pytest.fixture
def readable(monkeypatch):
    channel = FakeChannel(TREE, contents=CONTENTS)
    monkeypatch.setattr(remote, "connection_for", lambda path: FakeConnection(channel))
    monkeypatch.setattr(listing, "_remote_entries", {})
    return channel


def test_with_permission_the_text_is_read_from_the_server(readable):
    # «informe.pdf» es texto con otro nombre: sin mirar dentro de los documentos, para que se lea como los demás.
    found = run_search(spec(content={"text": "HOLA"}, remote_read=True, documents=False))
    assert names(found) == ["informe.pdf"]
    assert len(readable.opened) == 6  # todos, también el de 5 MB: el límite es de 10
    assert any("se leyeron 3 archivos" in note for note in found.notes)  # los demás no se dejan abrir
    assert names(run_search(spec(content={"text": "cafe", "diacritics": True}, remote_read=True))) == ["notas.txt"]


def test_files_over_the_limit_are_not_read_and_it_says_how_many(readable, monkeypatch):
    monkeypatch.setattr(file_search, "REMOTE_READ_LIMIT", 1000)
    found = run_search(spec(content={"text": "hola"}, remote_read=True))
    assert "/datos/informe.pdf" not in readable.opened and "/datos/fotos/playa.jpg" not in readable.opened
    assert any(note.startswith("2 archivos de yo@servidor de más de") for note in found.notes)


def test_a_connection_lost_while_reading_keeps_what_was_found(monkeypatch):
    channel = FakeChannel(TREE, contents={**CONTENTS, "/datos/notas.txt": EOFError("se cortó")})

    class Dying(FakeConnection):
        alive = True

    connection = Dying(channel)
    monkeypatch.setattr(remote, "connection_for", lambda path: connection)
    found = run_search(spec(content={"text": "hola"}, remote_read=True))
    assert any("Se cortó la conexión" in note for note in found.notes)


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


# ---------------------------------------------------------------- `find` en el propio servidor
class LocalExec:
    """Lo que se usa de un canal de órdenes de paramiko, ejecutando la orden en este equipo con sh: como un servidor con el `find` de GNU."""

    def __init__(self, command):
        self.command = command
        self.process = subprocess.Popen(["sh", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.out, self.err, self.lock = bytearray(), bytearray(), threading.Lock()
        self.stdin = bytearray()
        self.closed = False
        self.threads = [threading.Thread(target=self._pump, args=pair, daemon=True)
                        for pair in ((self.process.stdout, self.out), (self.process.stderr, self.err))]
        for thread in self.threads:
            thread.start()

    def _pump(self, stream, buffer):
        while chunk := stream.read1(65536):
            with self.lock:
                buffer.extend(chunk)

    def sendall(self, data):
        self.stdin.extend(data)

    def shutdown_write(self):
        self.process.stdin.write(self.stdin)
        self.process.stdin.close()

    def recv_ready(self):
        with self.lock:
            return bool(self.out)

    def recv_stderr_ready(self):
        with self.lock:
            return bool(self.err)

    def _take(self, buffer, size):
        with self.lock:
            data = bytes(buffer[:size])
            del buffer[:size]
            return data

    def recv(self, size):
        return self._take(self.out, size)

    def recv_stderr(self, size):
        return self._take(self.err, size)

    def exit_status_ready(self):
        if self.process.poll() is None:
            return False
        for thread in self.threads:
            thread.join()
        return True

    def recv_exit_status(self):
        return self.process.wait()

    def close(self):
        self.closed = True
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()


class ShellConnection(FakeConnection):
    def __init__(self, channel=None, answer=None):
        super().__init__(channel)
        self.commands = []
        self.answer = answer

    def exec_channel(self, command):
        self.commands.append(command)
        if self.answer is not None:
            return self.answer(command)
        return LocalExec(command)

    def new_sftp(self):
        if self.channel is None:
            pytest.fail("con find en el servidor no se recorre carpeta a carpeta")
        return self.channel


gnu_find = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("xargs") or not file_search.find_reports_folders(),
                              reason="hace falta el find de GNU para hacer de servidor")


@pytest.fixture
def shell_server(tmp_path, monkeypatch):
    base = tmp_path / "datos"
    (base / "sub" / "más hondo").mkdir(parents=True)
    (base / "informe.pdf").write_bytes(b"1" * 100)
    (base / "sub" / "más hondo" / "informe final.pdf").write_text("el texto dice HOLA")
    (base / "sub" / "foto.jpg").write_bytes(b"3")
    (base / "cache").mkdir()
    (base / "cache" / "informe.tmp").write_text("x")
    os.symlink(base / "sub", base / "enlace")
    connection = ShellConnection()
    monkeypatch.setattr(remote, "connection_for", lambda path: connection)
    monkeypatch.setattr(listing, "_remote_entries", {})
    return base, f"sftp://{SERVER}{base}", connection


def server_spec(root, **changes):
    state = spec(**changes)
    state["roots"] = [root]
    return state


@gnu_find
def test_the_servers_own_find_is_used_and_brings_the_data(shell_server):
    base, root, connection = shell_server
    folders = []
    found = run_search(server_spec(root, name={"text": "informe"}, exclude=["cache"]), on_folder=folders.append)
    assert names(found) == ["informe final.pdf", "informe.pdf"] and not found.notes
    assert connection.commands[-1] == file_search.SERVER_COMMAND  # nada de lo buscado va en la orden
    assert folders[0] == root and f"{root}/sub/más hondo" in folders
    entry = listing._remote_entries[f"{root}/informe.pdf"]
    assert (entry.size, entry.is_dir, entry.attrs[:2]) == (100, False, "rw")
    assert file_search.server_tools(connection).find


@gnu_find
def test_on_the_server_grep_looks_for_the_text_and_python_for_the_rest(shell_server):
    _base, root, connection = shell_server
    assert names(run_search(server_spec(root, content={"text": "hola"}, documents=False))) == ["informe final.pdf"]  # es texto, no un PDF
    assert names(run_search(server_spec(root, name={"text": r"^inf.*\.pdf$", "regex": True}))) == ["informe final.pdf", "informe.pdf"]
    # Como el `find` de este equipo: un enlace a una carpeta no cuenta como carpeta, y no se entra en él.
    assert names(run_search(server_spec(root, kind={"kind": "folders"}))) == ["cache", "más hondo", "sub"]
    assert "enlace" in names(run_search(server_spec(root, name={"text": "enlace"})))
    found = run_search(server_spec(root, name={"text": "informe"}, subfolders=False))
    assert names(found) == ["informe.pdf"]
    # Sin diacríticos no lo sabe hacer grep: sin permiso para leer los archivos, se dice.
    found = run_search(server_spec(root, content={"text": "hóla", "diacritics": True}))
    assert not found.paths and any("Leer los archivos" in note for note in found.notes)


@gnu_find
def test_with_rules_that_find_cannot_do_the_text_is_not_given_as_found_without_reading_it(shell_server):
    _base, root, _connection = shell_server
    rules = [{"field": "name", "value": {**default_state()["name"], "text": r"^inf", "regex": True}, "negate": False, "join": "and"},
             {"field": "content", "value": {**default_state()["content"], "text": "hola"}, "negate": True, "join": "and"}]
    found = run_search(server_spec(root, advanced=True, clauses=rules, documents=False))
    # Todas las reglas las comprueba el programa: sin leer los archivos, ni «contiene» ni «no contiene».
    assert not found.paths and any("Leer los archivos" in note for note in found.notes), found.notes


@gnu_find
def test_nothing_that_is_searched_for_reaches_a_shell_on_the_server(tmp_path, monkeypatch):
    base = tmp_path / "datos"
    base.mkdir()
    hostile = ["$(touch ROTO) informe", "`touch ROTO` informe", "informe ' ; touch ROTO ; '", "-informe", "informe\nen dos líneas",
               'informe "comillas" \\ y barra', "informe\tcon tabulador"]
    for name in hostile:
        (base / name).write_text("hola")
    connection = ShellConnection()
    monkeypatch.setattr(remote, "connection_for", lambda path: connection)
    monkeypatch.setattr(listing, "_remote_entries", {})
    monkeypatch.chdir(tmp_path)
    root = f"sftp://{SERVER}{base}"
    for text in ("informe", "$(touch ROTO)", "' ; touch ROTO ; '", "-exec", "`touch ROTO`"):
        run_search(server_spec(root, name={"text": text}, content={"text": text}))
    found = run_search(server_spec(root, name={"text": "informe"}))
    assert sorted(remote.name_of(path) for path in found.paths) == sorted(hostile)
    assert not (tmp_path / "ROTO").exists() and not (base / "ROTO").exists()
    assert set(connection.commands) == {file_search._PROBE, file_search.SERVER_COMMAND}


@gnu_find
@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="root puede leerlo todo")
def test_a_folder_the_servers_find_cannot_read_is_reported(shell_server):
    base, root, _connection = shell_server
    locked = base / "cerrada"
    locked.mkdir()
    locked.chmod(0)
    try:
        found = run_search(server_spec(root, name={"text": "informe"}))
    finally:
        locked.chmod(0o755)
    assert found.denied == [f"{root}/cerrada"] and "informe.pdf" in names(found) and not found.notes


@gnu_find
def test_cancelling_stops_the_servers_find(shell_server):
    _base, root, connection = shell_server
    found = run_search(server_spec(root), is_cancelled=lambda: len(connection.commands) > 1)
    assert found.cancelled and not found.paths


@pytest.mark.parametrize("answer", ["raises", "sftp_only"])
def test_without_the_servers_find_it_walks_the_folders(monkeypatch, answer):
    def reply(command):
        if answer == "raises":
            raise OSError("Unable to execute command")
        return FakeAnswer(b"This service allows sftp connections only.\n")

    connection = ShellConnection(FakeChannel(TREE), reply)
    monkeypatch.setattr(remote, "connection_for", lambda path: connection)
    monkeypatch.setattr(listing, "_remote_entries", {})
    found = run_search(spec(name={"text": "informe"}))
    assert names(found) == ["informe secreto.pdf", "informe viejo.pdf", "informe.pdf", "informe.tmp"]
    assert connection.commands == [file_search._PROBE]  # se pregunta una vez por conexión
    run_search(spec(name={"text": "informe"}))
    assert connection.commands == [file_search._PROBE]


class FakeAnswer:
    """Un canal que ya ha respondido y terminado."""

    def __init__(self, output, status=1):
        self.output, self.status = output, status

    def sendall(self, data):
        pass

    def shutdown_write(self):
        pass

    def recv_ready(self):
        return bool(self.output)

    def recv(self, size):
        data, self.output = self.output[:size], self.output[size:]
        return data

    def recv_stderr_ready(self):
        return False

    def exit_status_ready(self):
        return True

    def recv_exit_status(self):
        return self.status

    def close(self):
        pass


def test_the_real_sftp_share_does_not_run_commands_and_text_is_read_when_allowed(real_server):
    shared, root = real_server
    (shared / "sub" / "notas.txt").write_text("una nota con la palabra clave")
    connection = remote.connection_for(root)
    assert not file_search.server_tools(connection).find  # el del programa rechaza las órdenes
    state = spec(content={"text": "palabra clave"})
    state["roots"] = [root]
    assert not run_search(state).paths
    found = run_search({**state, "remote_read": True})
    assert names(found) == ["notas.txt"] and any("se leyeron" in note for note in found.notes)


@gnu_find
def test_the_servers_find_through_a_real_ssh_channel(tmp_path, monkeypatch):
    """Con paramiko de verdad: el canal de órdenes, las dos salidas, la entrada y el estado al terminar."""
    from tests.sftp_server import PASSWORD as TEST_PASSWORD, USER as TEST_USER, SftpServer

    monkeypatch.setattr(listing, "_remote_entries", {})
    base = tmp_path / "datos"
    (base / "sub").mkdir(parents=True)
    for number in range(300):  # más de lo que cabe de una vez en la ventana del canal
        (base / "sub" / f"informe {number:03}.txt").write_text("hola" if number % 2 else "adiós")
    locked = base / "cerrada"
    locked.mkdir()
    testing = SftpServer(str(tmp_path / "servidor"), run_commands=True)
    known = str(tmp_path / "known_hosts")
    remote.accept_host_key("127.0.0.1", testing.port, testing.key, known)
    connection = remote.connect(remote.Profile("prueba", "127.0.0.1", testing.port, TEST_USER), TEST_PASSWORD, known)
    try:
        locked.chmod(0)
        root = remote.make_path(connection.server, str(base))
        found = run_search(server_spec(root, name={"text": "informe"}, content={"text": "hola"}))
        assert len(found.paths) == 150 and not found.notes
        if os.geteuid() != 0:
            assert found.denied == [remote.make_path(connection.server, str(locked))]
        assert testing.commands == [file_search._PROBE, file_search.SERVER_COMMAND]
        assert listing._remote_entries[found.paths[0]].size == 4
        found = run_search(server_spec(root), is_cancelled=lambda: len(testing.commands) >= 3)  # la sonda ya se hizo: no se repite
        assert found.cancelled and len(found.paths) < 302 and testing.commands[-1] == file_search.SERVER_COMMAND
    finally:
        locked.chmod(0o755)
        remote.disconnect(connection.server)
        testing.close()


def test_server_files_are_read_as_utf8_even_where_this_computer_uses_another_encoding(readable, monkeypatch):
    monkeypatch.setattr(file_search.sys, "platform", "win32")  # en Windows, lo de este equipo se lee como cp1252
    assert names(run_search(spec(content={"text": "café"}, remote_read=True))) == ["notas.txt"]
