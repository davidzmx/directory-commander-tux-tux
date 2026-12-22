"""Paneles remotos por WebDAV: el cliente del programa contra su propio servidor (y, para HTTPS y Basic, contra servidores de prueba)."""
import http.server
import os
import ssl
import threading
import time

import pytest

from directory_commander_tux_tux.core import remote, remote_ops, share_server, share_webdav, webdav
from directory_commander_tux_tux.core.fsops import Collision, ProgressSink
from directory_commander_tux_tux.core.share_server import ShareSettings
from tests.ftp_server import make_certificate

USER, PASSWORD = "invitado", "clave-de-prueba"
ALL_BYTES = bytes(range(256)) * 400


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(share_server, "FAILURE_DELAY", 0.0)


class Server:
    """El servidor WebDAV del programa, con escritura y los ocultos a la vista, en 127.0.0.1."""

    def __init__(self, root: str, tls: tuple[str, str] | None = None, **options) -> None:
        os.makedirs(root, exist_ok=True)
        self.root = root
        settings = ShareSettings(root, "webdav", 0, USER, PASSWORD, writable=True, host="127.0.0.1", show_hidden=True, **options)
        self.share = share_webdav.WebDavShare(settings)
        if tls is None:
            self.share.start()
        else:  # lo mismo que start(), con el socket cifrado
            server = share_webdav._Server(("127.0.0.1", 0), share_webdav._Handler)
            server.share = self.share
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            self.share._server, self.share.settings.port, self.share.running = server, server.server_address[1], True
            self.share._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True)
            self.share._thread.start()
        self.port = self.share.settings.port

    def close(self) -> None:
        self.share.stop()


@pytest.fixture
def server(tmp_path):
    found = Server(str(tmp_path / "servidor"))
    yield found
    remote.disconnect_all()
    found.close()


def profile_for(server, **changes) -> remote.Profile:
    values = {"name": "DAV", "protocol": "webdav", "host": "127.0.0.1", "port": server.port, "user": USER}
    values.update(changes)
    return remote.profile_from(values)


def connect(server, **changes) -> remote.Connection:
    return remote.connect(profile_for(server, **changes), PASSWORD)


def on_server(server, inner: str) -> str:
    return os.path.join(server.root, inner.lstrip("/"))


def write(path: str, data: bytes = b"hola") -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


# ------------------------------------------------------------------ rutas y perfiles
def test_webdav_paths_and_profiles():
    server = remote.server_key("ana", "nas.lan", 443, "webdavs")
    path = remote.make_path(server, "/fotos/2024")
    assert path == "webdavs://ana@nas.lan:443/fotos/2024" and remote.is_remote(path) and remote.is_remote("webdav://nas/")
    assert remote.protocol_of(path) == "webdavs" and not remote.has_shell(path)
    address = remote.parse_address("webdav://nas.lan/compartida/")
    assert (address.protocol, address.user, address.port, address.inner) == ("webdav", "anonymous", 80, "/compartida")
    assert remote.parse_address("webdavs://ana:se%20creta@nas.lan:8443/x").password == "se creta"
    profile = remote.profile_from({"name": "nas", "protocol": "webdavs", "host": "nas.lan", "port": 443, "auth": "key", "verify_cert": False})
    assert profile.user == "anonymous" and profile.auth == "password" and not profile.verify_cert


# ------------------------------------------------------------------ leer y escribir
def test_listing_and_reading_a_folder(server):
    write(on_server(server, "docs/informe final ñ.pdf"), b"x" * 1234)
    os.makedirs(on_server(server, "docs/sub"))
    write(on_server(server, "docs/.oculto"))
    connection = connect(server)
    assert connection.home == "/" and connection.start_path() == f"webdav://{USER}@127.0.0.1:{server.port}/"
    folder = remote.make_path(connection.server, "/docs")
    entries = {entry.name: entry for entry in remote.list_remote(folder, show_hidden=True)}
    assert set(entries) == {"informe final ñ.pdf", "sub", ".oculto"}
    assert entries["informe final ñ.pdf"].size == 1234 and not entries["informe final ñ.pdf"].is_dir and entries["sub"].is_dir
    assert abs(entries["informe final ñ.pdf"].mtime - os.path.getmtime(on_server(server, "docs/informe final ñ.pdf"))) < 2
    assert ".oculto" not in {entry.name for entry in remote.list_remote(folder)}
    assert remote.stat_entry(remote.join(folder, "sub")).is_dir
    with pytest.raises(OSError):
        remote.stat_entry(remote.join(folder, "no está"))
    assert remote.exists(remote.join(folder, "informe final ñ.pdf")) and not remote.exists(remote.join(folder, "nada"))


def test_files_travel_byte_for_byte_both_ways(server, tmp_path):
    write(on_server(server, "datos.bin"), ALL_BYTES)
    connection = connect(server)
    path = remote.make_path(connection.server, "/datos.bin")
    assert remote.read_bytes(path, 1000) == ALL_BYTES[:1000]
    local = str(tmp_path / "bajado.bin")
    progress = []
    remote.download(path, local, lambda done, total: progress.append((done, total)))
    assert open(local, "rb").read() == ALL_BYTES and progress[-1] == (len(ALL_BYTES), len(ALL_BYTES))
    write(local, ALL_BYTES[::-1])
    remote.upload(local, path)
    assert open(on_server(server, "datos.bin"), "rb").read() == ALL_BYTES[::-1]
    assert not os.path.exists(on_server(server, "datos.bin.detuxpart"))
    assert remote.list_remote(remote.make_path(connection.server, "/")) != []  # la conexión sigue sirviendo después


def test_create_rename_copy_move_and_delete(server, tmp_path):
    connection = connect(server)
    top = remote.make_path(connection.server, "/")
    made = remote_ops.create_folder(top, "nueva")
    assert os.path.isdir(on_server(server, "nueva"))
    created = remote_ops.create_file(made, "vacío.txt")
    assert os.path.getsize(on_server(server, "nueva/vacío.txt")) == 0
    with pytest.raises(FileExistsError):
        remote_ops.create_file(made, "vacío.txt")
    renamed = remote_ops.rename_one(created, "lleno.txt")
    assert remote.name_of(renamed) == "lleno.txt" and os.path.exists(on_server(server, "nueva/lleno.txt"))

    local = tmp_path / "local"
    write(str(local / "árbol" / "a.bin"), ALL_BYTES)
    write(str(local / "árbol" / "dentro" / "b.txt"), b"b")
    os.utime(local / "árbol" / "a.bin", (1577872800, 1577872800))
    result = remote_ops.transfer([str(local / "árbol")], made, sink=ProgressSink())
    assert not result.errors and open(on_server(server, "nueva/árbol/a.bin"), "rb").read() == ALL_BYTES
    assert open(on_server(server, "nueva/árbol/dentro/b.txt"), "rb").read() == b"b"
    assert abs(os.path.getmtime(on_server(server, "nueva/árbol/a.bin")) - 1577872800) < 2  # el servidor del programa guarda la fecha

    back = tmp_path / "vuelta"
    back.mkdir()
    result = remote_ops.transfer([remote.join(made, "árbol")], str(back), sink=ProgressSink())
    assert not result.errors and open(back / "árbol" / "a.bin", "rb").read() == ALL_BYTES

    clash = remote_ops.transfer([str(local / "árbol" / "dentro" / "b.txt")], remote.join(made, "árbol", ), policy=Collision.RENAME)
    assert not clash.errors and os.path.exists(on_server(server, "nueva/árbol/b.txt"))
    clash = remote_ops.transfer([str(local / "árbol" / "dentro" / "b.txt")], remote.join(made, "árbol"), policy=Collision.RENAME)
    assert not clash.errors and os.path.exists(on_server(server, "nueva/árbol/b (2).txt"))

    remote_ops.create_folder(top, "otra")
    sent = [event for event in server.share.clients()]
    moved = remote_ops.transfer([remote.join(made, "árbol")], remote.join(top, "otra"), move=True)
    assert not moved.errors and os.path.isdir(on_server(server, "otra/árbol")) and not os.path.exists(on_server(server, "nueva/árbol"))
    assert sent is not None

    deleted = remote_ops.delete_paths([remote.join(top, "otra"), renamed])
    assert not deleted.errors and not os.path.exists(on_server(server, "otra")) and not os.path.exists(on_server(server, "nueva/lleno.txt"))
    refused = remote_ops.delete_paths([top])
    assert refused.errors and os.path.isdir(on_server(server, "nueva"))


def test_a_folder_that_is_not_empty_is_never_deleted_at_once(server):
    write(on_server(server, "llena/dentro.txt"))
    client = connect(server).new_sftp()
    with pytest.raises(OSError, match="no está vacía"):
        client.rmdir("/llena")  # en WebDAV, DELETE se llevaría todo: se vacía antes, como hace remote_ops
    assert os.path.exists(on_server(server, "llena/dentro.txt"))
    client.close()


def test_writing_a_file_in_pieces_and_abandoning_it(server):
    client = connect(server).new_sftp()
    with client.open("/escrito.txt", "wb") as target:
        target.write(b"uno ")
        target.write(b"dos")
    assert open(on_server(server, "escrito.txt"), "rb").read() == b"uno dos"
    with pytest.raises(RuntimeError):
        with client.open("/cortado.txt", "wb") as target:
            target.write(b"a medias")
            raise RuntimeError("cancelado")
    time.sleep(0.2)
    assert not os.path.exists(on_server(server, "cortado.txt"))  # la subida cortada no deja el archivo
    with client.open("/escrito.txt", "rb") as source:
        assert source.read(3) == b"uno"  # se deja a medias
    assert client.listdir("/") == ["escrito.txt"]  # y la conexión sigue sirviendo
    client.close()


# ------------------------------------------------------------------ contraseña y conexión
def test_wrong_or_missing_password_asks_again(server):
    with pytest.raises(remote.AuthenticationNeeded) as wrong:
        remote.connect(profile_for(server), "mala")
    assert wrong.value.wrong
    with pytest.raises(remote.AuthenticationNeeded) as missing:
        remote.connect(profile_for(server), None)
    assert not missing.value.wrong
    assert remote.probe(profile_for(server), PASSWORD) == "/"
    assert not remote.is_connected(profile_for(server).server)


def test_anonymous_reads_and_a_write_asks_for_permission(tmp_path):
    found = Server(str(tmp_path / "servidor"), anonymous=True)
    try:
        write(on_server(found, "a.txt"))
        connection = remote.connect(profile_for(found, user=""), None)
        assert connection.server.startswith("webdav://anonymous@")
        assert [entry.name for entry in remote.list_remote(connection.start_path())] == ["a.txt"]
        with pytest.raises(PermissionError):  # escribir pide la contraseña: es un error como otro cualquiera para una copia
            connection.new_sftp().mkdir("/nueva")
    finally:
        remote.disconnect_all()
        found.close()


def test_a_connection_the_server_dropped_comes_back(server):
    connection = connect(server)
    folder = remote.make_path(connection.server, "/")
    write(on_server(server, "a.txt"))
    assert [entry.name for entry in remote.list_remote(folder)] == ["a.txt"]
    server.share._close_address("127.0.0.1")  # el servidor cierra las conexiones calladas
    time.sleep(0.2)
    assert [entry.name for entry in remote.list_remote(folder)] == ["a.txt"]
    assert connection.alive


def test_webdav_panes_have_no_terminal(server):
    connection = connect(server)
    with pytest.raises(OSError, match="WebDAV"):
        remote.RemoteShellSession([], connection.start_path(), 80, 24, lambda data: None, lambda: None)


# ------------------------------------------------------------------ HTTPS y Basic
@pytest.fixture
def tls_server(tmp_path):
    found = Server(str(tmp_path / "servidor"), tls=make_certificate(str(tmp_path / "cert")))
    yield found
    remote.disconnect_all()
    found.close()


def test_https_refuses_a_certificate_it_cannot_trust(tls_server):
    with pytest.raises(OSError, match="certificado"):
        remote.connect(profile_for(tls_server, protocol="webdavs"), PASSWORD)


def test_https_with_the_check_off_works(tls_server, tmp_path):
    write(on_server(tls_server, "secreto.bin"), ALL_BYTES)
    connection = remote.connect(profile_for(tls_server, protocol="webdavs", verify_cert=False), PASSWORD)
    assert connection.server.startswith("webdavs://")
    assert [entry.name for entry in remote.list_remote(connection.start_path())] == ["secreto.bin"]
    local = str(tmp_path / "secreto.bin")
    remote.download(remote.join(connection.start_path(), "secreto.bin"), local)
    assert open(local, "rb").read() == ALL_BYTES


def test_basic_authentication(tmp_path):
    """Muchos servidores (y casi todos por HTTPS) piden Basic. Uno mínimo que solo sabe responder a PROPFIND."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_PROPFIND(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(self.headers.get("Authorization"))
            if self.headers.get("Authorization") != "Basic aW52aXRhZG86Y2xhdmUtZGUtcHJ1ZWJh":  # invitado:clave-de-prueba
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="nas"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = (b'<?xml version="1.0"?><D:multistatus xmlns:D="DAV:"><D:response><D:href>/</D:href><D:propstat><D:prop>'
                    b"<D:resourcetype><D:collection/></D:resourcetype></D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
                    b"</D:multistatus>")
            self.send_response(207)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        profile = remote.profile_from({"name": "nas", "protocol": "webdav", "host": "127.0.0.1", "port": httpd.server_address[1], "user": USER})
        assert remote.probe(profile, PASSWORD) == "/"
        assert seen[0] is None and seen[-1].startswith("Basic ")
    finally:
        httpd.shutdown()
        httpd.server_close()


# ------------------------------------------------------------------ desde la ventana
from PySide6.QtWidgets import QApplication  # noqa: E402

from directory_commander_tux_tux.core.config import Config  # noqa: E402
from directory_commander_tux_tux.ui import sftp  # noqa: E402
from directory_commander_tux_tux.ui.drag_drop import path_url, url_path  # noqa: E402
from directory_commander_tux_tux.ui.main_window import MainWindow  # noqa: E402
from directory_commander_tux_tux.ui.terminal import TerminalView  # noqa: E402
from tests.test_sftp import answers, memory_keyring, wait_until  # noqa: E402,F401 - fixtures
from tests.test_terminal import FakeSession  # noqa: E402


@pytest.fixture
def window(tmp_path, monkeypatch, server, memory_keyring, answers):  # noqa: F811
    QApplication.instance() or QApplication([])
    monkeypatch.setenv("DIRECTORY_COMMANDER_TUX_TUX_CONFIG", str(tmp_path / "cfg"))
    FakeSession.instances = []
    monkeypatch.setattr(TerminalView, "session_factory", FakeSession)
    monkeypatch.setattr(TerminalView, "remote_session_factory", lambda *args: pytest.fail("Una terminal intentó abrirse en un servidor WebDAV"))
    sftp._session_passwords.clear()
    left, right = tmp_path / "izquierda", tmp_path / "derecha"
    left.mkdir()
    right.mkdir()
    config = Config()
    config[sftp.PROFILES_KEY] = [{"name": "NAS", "protocol": "webdav", "host": "127.0.0.1", "port": server.port, "user": USER}]
    main = MainWindow(config, [str(left), str(right)])
    main.resize(1400, 800)
    main.show()
    QApplication.processEvents()
    main.left, main.right = left, right
    yield main
    main.close()
    main.deleteLater()
    QApplication.processEvents()


def test_a_pane_works_on_a_webdav_server(window, server, answers, memory_keyring):  # noqa: F811
    write(on_server(server, "en el servidor.txt"), b"hola")
    (window.left / "local.txt").write_text("del equipo")
    window._view_activated(window.groups[1].current)
    window.run_command("Set SFTP=NAS")
    view = window.groups[1].current
    assert wait_until(lambda: view.path == f"webdav://{USER}@127.0.0.1:{server.port}/")
    assert answers["questions"] == [] and len(answers["passwords"]) == 1
    assert memory_keyring.stored == {(remote.KEYRING_SERVICE, f"webdav://{USER}@127.0.0.1:{server.port}"): PASSWORD}
    assert wait_until(lambda: "en el servidor.txt" in {entry.name for entry in view.model.entries})

    local_view = window.groups[0].current
    window._view_activated(local_view)
    local_view.refresh()
    assert wait_until(lambda: "local.txt" in {entry.name for entry in local_view.model.entries})
    local_view.select_paths([str(window.left / "local.txt")])
    window.run_command("Copy")
    assert wait_until(lambda: not window.jobs.running and os.path.exists(on_server(server, "local.txt")))
    window._view_activated(view)
    view.refresh()
    assert wait_until(lambda: "local.txt" in {entry.name for entry in view.model.entries})
    view.select_paths([remote.join(view.path, "en el servidor.txt")])
    window.run_command("Copy MOVE")
    assert wait_until(lambda: not window.jobs.running and (window.left / "en el servidor.txt").exists())
    assert not os.path.exists(on_server(server, "en el servidor.txt"))
    window.run_command("Set SFTP=Off")
    assert view.path == str(window.right) and not remote.active_servers()


def test_the_profile_dialog_offers_webdav(window):
    dialog = sftp.ProfileDialog()
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("webdavs"))
    assert dialog.port.value() == 443 and dialog.form.isRowVisible(dialog.verify_cert) and not dialog.form.isRowVisible(dialog.auth)
    assert dialog.plain_warning.isHidden()
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("webdav"))
    assert dialog.port.value() == 80 and not dialog.form.isRowVisible(dialog.verify_cert)
    assert not dialog.plain_warning.isHidden() and "WebDAV" in dialog.plain_warning.text()
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("ftp"))
    assert "FTP sin cifrar" in dialog.plain_warning.text()
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("webdavs"))
    dialog.host.setText("nas.lan")
    dialog.folder.setText("/remote.php/dav/files/ana")
    profile = dialog.profile()
    assert (profile.protocol, profile.port, profile.user, profile.folder) == ("webdavs", 443, "anonymous", "/remote.php/dav/files/ana")


def test_webdav_paths_drag_as_webdav_urls():
    path = "webdavs://ana@nas.lan:443/fotos/a b.jpg"
    url = path_url(path)
    assert url.scheme() == "webdavs" and url.port() == 443 and url.path() == "/fotos/a b.jpg"
    assert url_path(url) == path


def test_typing_a_webdav_address_connects(window, tmp_path, answers):  # noqa: F811
    found = Server(str(tmp_path / "abierto"), anonymous=True)
    try:
        write(on_server(found, "Música/tema.mp3"), b"x")
        window.config[sftp.PROFILES_KEY] = []
        view = window.groups[1].current
        window._view_activated(view)
        view.navigate(f"webdav://127.0.0.1:{found.port}/Música")
        target = f"webdav://anonymous@127.0.0.1:{found.port}/Música"
        assert wait_until(lambda: view.path == target and "tema.mp3" in {entry.name for entry in view.model.entries})
        assert answers["passwords"] == []
        window.run_command("Set SFTP=Off")
    finally:
        found.close()
