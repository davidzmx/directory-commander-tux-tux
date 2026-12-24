"""Paneles remotos por FTP y FTPS: rutas, perfiles, listados y operaciones, contra un servidor de pruebas."""
import os
import stat
import time

import pytest

from directory_commander_tux_tux.core import fsops, ftp, remote, remote_ops
from directory_commander_tux_tux.core.fsops import Collision, ProgressSink
from tests.ftp_server import PASSWORD, USER, FtpServer, make_certificate

ALL_BYTES = bytes(range(256)) * 300 + b"\r\n\n\r fin"  # si viajara como texto, los saltos de línea cambiarían


@pytest.fixture(params=[True, False], ids=["mlsd", "list"])
def server(request, tmp_path):
    found = FtpServer(str(tmp_path / "servidor"), mlst=request.param)
    yield found
    remote.disconnect_all()
    found.close()


@pytest.fixture
def tls_server(tmp_path):
    found = FtpServer(str(tmp_path / "servidor"), cert=make_certificate(str(tmp_path / "cert")))
    yield found
    remote.disconnect_all()
    found.close()


def profile_for(server, **changes) -> remote.Profile:
    values = {"name": "FTP", "protocol": "ftp", "host": "127.0.0.1", "port": server.port, "user": USER}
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
def test_ftp_paths_carry_their_scheme_and_never_mix_with_sftp():
    sftp_server = remote.server_key("ana", "nas.lan", 22)
    ftp_server = remote.server_key("ana", "nas.lan", 21, "ftp")
    assert sftp_server == "ana@nas.lan:22" and ftp_server == "ftp://ana@nas.lan:21"
    path = remote.make_path(ftp_server, "/fotos/2024")
    assert path == "ftp://ana@nas.lan:21/fotos/2024"
    assert remote.is_remote(path) and remote.is_remote("ftps://ana@nas.lan:21/")
    assert remote.server_of(path) == ftp_server != sftp_server
    assert remote.inner_of(path) == "/fotos/2024" and remote.protocol_of(path) == "ftp"
    assert remote.server_parts(ftp_server) == ("ana", "nas.lan", 21)
    assert remote.parent(path) == "ftp://ana@nas.lan:21/fotos" and remote.join(path, "a.jpg") == "ftp://ana@nas.lan:21/fotos/2024/a.jpg"
    assert remote.label(path) == "ftp://ana@nas.lan:/fotos/2024"
    assert [label for label, _target in remote.crumbs(path)] == ["ana@nas.lan", "fotos", "2024"]
    assert remote.normalize("ftps://ana@nas.lan:990//x/../y/") == "ftps://ana@nas.lan:990/y"
    assert remote.has_shell("sftp://ana@nas.lan:22/") and not remote.has_shell(path)
    assert remote.short_server("ftp://ana@nas.lan:2121") == "ftp://ana@nas.lan:2121"


def test_an_ftp_profile_only_knows_passwords_and_uses_port_21():
    profile = remote.profile_from({"name": "NAS", "protocol": "ftps", "host": "nas.lan", "user": "ana", "auth": "key", "key_file": "~/.ssh/id"})
    assert (profile.port, profile.auth, profile.key_file, profile.verify_cert) == (21, "password", "", True)
    assert profile.server == "ftps://ana@nas.lan:21"
    again = remote.profile_from(profile.to_dict())
    assert again == profile
    old = remote.profile_from({"name": "Viejo", "host": "nas.lan", "user": "ana"})  # los perfiles de antes no tenían protocolo
    assert old.protocol == "sftp" and old.port == 22 and old.server == "ana@nas.lan:22"
    assert remote.profile_from({"name": "Raro", "protocol": "gopher", "host": "nas.lan", "user": "ana"}).protocol == "sftp"


def test_list_lines_from_unix_and_windows_servers():
    now = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, 0))
    unix = ftp.parse_list_line("-rw-r--r--    1 ana      ana          1234 Nov 03 10:15 informe final.pdf", now)
    assert (unix.filename, unix.st_size, stat.S_ISREG(unix.st_mode), stat.S_IMODE(unix.st_mode)) == ("informe final.pdf", 1234, True, 0o644)
    assert time.gmtime(unix.st_mtime)[:5] == (2026, 11, 3, 10, 15)
    future = ftp.parse_list_line("-rw-r--r-- 1 ana ana 1 Dec 25 08:00 navidad.txt", now)
    assert time.gmtime(future.st_mtime).tm_year == 2025  # sin año y en el futuro: es del año pasado
    old = ftp.parse_list_line("drwxr-xr-x 2 ana ana 4096 Mar  5  2019 viejo", now)
    assert stat.S_ISDIR(old.st_mode) and time.gmtime(old.st_mtime)[:3] == (2019, 3, 5)
    link = ftp.parse_list_line("lrwxrwxrwx 1 ana ana 7 Nov 03 10:15 atajo -> destino", now)
    assert link.filename == "atajo" and stat.S_ISLNK(link.st_mode)
    no_group = ftp.parse_list_line("-rw-r--r-- 1 ftp 77 Nov 03 10:15 sin grupo.txt", now)
    assert (no_group.filename, no_group.st_size) == ("sin grupo.txt", 77)
    folder = ftp.parse_list_line("11-16-24  03:07PM       <DIR>          Mis cosas", now)
    assert folder.filename == "Mis cosas" and stat.S_ISDIR(folder.st_mode)
    assert time.gmtime(folder.st_mtime)[:5] == (2024, 11, 16, 15, 7)
    dos_file = ftp.parse_list_line("01-02-2025  12:30AM             2048 datos.csv", now)
    assert (dos_file.st_size, time.gmtime(dos_file.st_mtime).tm_hour) == (2048, 0)
    assert ftp.parse_list_line("drwxr-xr-x 2 ana ana 4096 Mar  5  2019 .", now) is None
    assert ftp.parse_list_line("total 12", now) is None
    spanish = ftp.parse_list_line("-rw-r--r-- 1 ana ana 5 dic.  1 09:30 de un servidor en español.txt", now)
    assert spanish.filename == "de un servidor en español.txt" and time.gmtime(spanish.st_mtime)[:3] == (2026, 12, 1)
    german = ftp.parse_list_line("-rw-r--r-- 1 ana ana 5 Mär 10  2021 alt.txt", now)
    assert time.gmtime(german.st_mtime)[:3] == (2021, 3, 10)


def test_mlsd_facts():
    folder = ftp.attrs_from_facts("fotos", {"Type": "dir", "Modify": "20241116150700", "UNIX.mode": "0750"})
    assert stat.S_ISDIR(folder.st_mode) and stat.S_IMODE(folder.st_mode) == 0o750 and folder.st_size == 0
    assert time.gmtime(folder.st_mtime)[:5] == (2024, 11, 16, 15, 7)
    item = ftp.attrs_from_facts("a.txt", {"type": "file", "size": "12", "modify": "20241116150700.123"})
    assert stat.S_ISREG(item.st_mode) and item.st_size == 12 and stat.S_IMODE(item.st_mode) == 0o644
    assert stat.S_ISLNK(ftp.attrs_from_facts("l", {"type": "OS.unix=symlink"}).st_mode)
    assert ftp.attrs_from_facts(".", {"type": "cdir"}) is None


# ------------------------------------------------------------------ contra el servidor
def test_listing_and_reading_a_folder(server):
    write(on_server(server, "docs/informe final.pdf"), b"x" * 1234)
    os.makedirs(on_server(server, "docs/sub"))
    write(on_server(server, "docs/.oculto"))
    try:
        os.symlink("informe final.pdf", on_server(server, "docs/atajo"))
        link = {"atajo"}
    except OSError:  # en Windows, crear un enlace pide ser administrador o el modo de desarrollador: sin él, lo demás se prueba igual
        link = set()
    connection = connect(server)
    assert connection.home == "/" and connection.start_path() == f"ftp://{USER}@127.0.0.1:{server.port}/"
    folder = remote.make_path(connection.server, "/docs")
    entries = {entry.name: entry for entry in remote.list_remote(folder, show_hidden=True)}
    assert set(entries) == {"informe final.pdf", "sub", ".oculto"} | link
    assert entries["informe final.pdf"].size == 1234 and not entries["informe final.pdf"].is_dir
    assert entries["sub"].is_dir and all(entries[name].is_link and not entries[name].is_dir for name in link)
    assert abs(entries["informe final.pdf"].mtime - os.path.getmtime(on_server(server, "docs/informe final.pdf"))) < 61
    assert ".oculto" not in {entry.name for entry in remote.list_remote(folder)}
    found = remote.stat_entry(remote.join(folder, "sub"))
    assert found.is_dir and found.name == "sub"
    with pytest.raises(OSError):
        remote.stat_entry(remote.join(folder, "no está"))
    assert remote.exists(remote.join(folder, "informe final.pdf")) and not remote.exists(remote.join(folder, "nada"))


def test_files_travel_byte_for_byte_both_ways(server, tmp_path):
    write(on_server(server, "datos.bin"), ALL_BYTES)
    connection = connect(server)
    path = remote.make_path(connection.server, "/datos.bin")
    remote.list_remote(remote.make_path(connection.server, "/"))  # un listado pasa la conexión a texto: después hay que volver a binario
    assert remote.read_bytes(path, 1000) == ALL_BYTES[:1000]
    local = str(tmp_path / "bajado.bin")
    progress = []
    remote.download(path, local, lambda done, total: progress.append((done, total)))
    assert open(local, "rb").read() == ALL_BYTES and progress[-1] == (len(ALL_BYTES), len(ALL_BYTES))
    write(local, ALL_BYTES[::-1])
    remote.upload(local, path)
    assert open(on_server(server, "datos.bin"), "rb").read() == ALL_BYTES[::-1]
    assert not os.path.exists(on_server(server, "datos.bin.detuxpart"))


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
    result = remote_ops.transfer([str(local / "árbol")], made, sink=ProgressSink())
    assert not result.errors and open(on_server(server, "nueva/árbol/a.bin"), "rb").read() == ALL_BYTES
    assert open(on_server(server, "nueva/árbol/dentro/b.txt"), "rb").read() == b"b"
    if server.mlst:  # con MFMT se conserva la fecha
        assert abs(os.path.getmtime(on_server(server, "nueva/árbol/a.bin")) - os.path.getmtime(str(local / "árbol" / "a.bin"))) < 2

    back = tmp_path / "vuelta"
    back.mkdir()
    result = remote_ops.transfer([remote.join(made, "árbol")], str(back), sink=ProgressSink())
    assert not result.errors and open(back / "árbol" / "a.bin", "rb").read() == ALL_BYTES

    again = remote_ops.transfer([str(local / "árbol" / "dentro" / "b.txt")], remote.join(made, "árbol"), policy=Collision.RENAME)
    assert not again.errors and os.path.exists(on_server(server, "nueva/árbol/b.txt"))
    clash = remote_ops.transfer([str(local / "árbol" / "dentro" / "b.txt")], remote.join(made, "árbol"), policy=Collision.RENAME)
    assert not clash.errors and os.path.exists(on_server(server, "nueva/árbol/b (2).txt"))

    remote_ops.create_folder(top, "otra")
    server.commands.clear()
    moved = remote_ops.transfer([remote.join(made, "árbol")], remote.join(top, "otra"), move=True)
    assert not moved.errors and os.path.isdir(on_server(server, "otra/árbol")) and not os.path.exists(on_server(server, "nueva/árbol"))
    assert "RNFR /nueva/árbol" in server.commands and not any(command.startswith("RETR") for command in server.commands)  # mover es renombrar

    deleted = remote_ops.delete_paths([remote.join(top, "otra"), renamed])
    assert not deleted.errors and not os.path.exists(on_server(server, "otra")) and not os.path.exists(on_server(server, "nueva/lleno.txt"))
    refused = remote_ops.delete_paths([top])
    assert refused.errors and os.path.isdir(on_server(server, "nueva"))


def test_wrong_or_missing_password_asks_again(server):
    with pytest.raises(remote.AuthenticationNeeded) as wrong:
        remote.connect(profile_for(server), "mala")
    assert wrong.value.wrong
    with pytest.raises(remote.AuthenticationNeeded) as missing:
        remote.connect(profile_for(server), None)
    assert not missing.value.wrong
    assert remote.probe(profile_for(server), PASSWORD) == "/"
    assert not remote.is_connected(profile_for(server).server)


def test_a_connection_the_server_dropped_comes_back(server, monkeypatch):
    connection = connect(server)
    folder = remote.make_path(connection.server, "/")
    write(on_server(server, "a.txt"))
    assert [entry.name for entry in remote.list_remote(folder)] == ["a.txt"]
    server.drop_connections()
    time.sleep(0.2)
    monkeypatch.setattr(ftp, "IDLE_CHECK_SECONDS", 0)  # callada mucho rato: se prueba con NOOP antes de usarla
    connection.sftp.last_used -= 1
    assert [entry.name for entry in remote.list_remote(folder)] == ["a.txt"]
    assert connection.alive


def test_a_lost_connection_is_reported_and_reconnects_on_the_next_folder(server):
    connection = connect(server)
    folder = remote.make_path(connection.server, "/")
    server.drop_connections()
    time.sleep(0.2)
    with pytest.raises(remote.ConnectionLost):
        remote.list_remote(folder)
    assert not connection.alive
    assert remote.list_remote(folder) == []
    assert connection.alive


def test_ftp_panes_have_no_terminal(server):
    connection = connect(server)
    with pytest.raises(OSError, match="FTP"):
        remote.RemoteShellSession([], connection.start_path(), 80, 24, lambda data: None, lambda: None)


# ------------------------------------------------------------------ FTPS
def test_ftps_refuses_a_certificate_it_cannot_trust(tls_server):
    with pytest.raises(OSError, match="certificado"):
        remote.connect(profile_for(tls_server, protocol="ftps"), PASSWORD)


def test_ftps_encrypts_commands_and_files(tls_server, tmp_path):
    connection = remote.connect(profile_for(tls_server, protocol="ftps", verify_cert=False), PASSWORD)
    assert connection.server.startswith("ftps://")
    write(on_server(tls_server, "secreto.bin"), ALL_BYTES)
    folder = remote.make_path(connection.server, "/")
    assert [entry.name for entry in remote.list_remote(folder)] == ["secreto.bin"]
    local = str(tmp_path / "secreto.bin")
    remote.download(remote.join(folder, "secreto.bin"), local)
    assert open(local, "rb").read() == ALL_BYTES
    result = remote_ops.transfer([local], remote_ops.create_folder(folder, "copia"))
    assert not result.errors and open(on_server(tls_server, "copia/secreto.bin"), "rb").read() == ALL_BYTES
    assert tls_server.commands[0] == "AUTH TLS" and "PROT P" in tls_server.commands
    assert tls_server.plain_data == 0


def test_plain_ftp_against_an_ftps_only_server_is_refused(tls_server):
    with pytest.raises((OSError, remote.AuthenticationNeeded)):
        remote.connect(profile_for(tls_server), PASSWORD)


def test_transfers_keep_the_same_conflict_rules(server, tmp_path):
    connection = connect(server)
    folder = remote.make_path(connection.server, "/")
    write(on_server(server, "a.txt"), b"servidor")
    local = write(str(tmp_path / "a.txt"), b"equipo")
    skipped = remote_ops.transfer([local], folder, policy=Collision.SKIP)
    assert skipped.skipped == 1 and open(on_server(server, "a.txt"), "rb").read() == b"servidor"
    replaced = remote_ops.transfer([local], folder, policy=Collision.REPLACE)
    assert not replaced.errors and open(on_server(server, "a.txt"), "rb").read() == b"equipo"
    assert fsops.PART_SUFFIX and not any(name.endswith(fsops.PART_SUFFIX) for name in os.listdir(server.root))


# ------------------------------------------------------------------ en la ventana
from PySide6.QtWidgets import QApplication  # noqa: E402

from directory_commander_tux_tux.core.config import Config  # noqa: E402
from directory_commander_tux_tux.ui import sftp  # noqa: E402
from directory_commander_tux_tux.ui.drag_drop import path_url, url_path  # noqa: E402
from directory_commander_tux_tux.ui.file_view import path_crumbs  # noqa: E402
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
    monkeypatch.setattr(TerminalView, "remote_session_factory", lambda *args: pytest.fail("Una terminal intentó abrirse en un servidor FTP"))
    sftp._session_passwords.clear()
    left, right = tmp_path / "izquierda", tmp_path / "derecha"
    left.mkdir()
    right.mkdir()
    config = Config()
    config[sftp.PROFILES_KEY] = [{"name": "NAS", "protocol": "ftp", "host": "127.0.0.1", "port": server.port, "user": USER},
                                 {"name": "Shell", "host": "127.0.0.1", "port": 22, "user": USER}]
    main = MainWindow(config, [str(left), str(right)])
    main.resize(1400, 800)
    main.show()
    QApplication.processEvents()
    main.left, main.right = left, right
    yield main
    main.close()
    main.deleteLater()
    QApplication.processEvents()


def test_a_pane_works_on_an_ftp_server(window, server, answers, memory_keyring):  # noqa: F811
    write(on_server(server, "en el servidor.txt"), b"hola")
    (window.left / "local.txt").write_text("del equipo")
    window._view_activated(window.groups[1].current)
    window.run_command("Set TERMINAL=On")
    terminal = window.terminals[1]
    assert wait_until(lambda: terminal.session is not None)
    window.run_command("Set SFTP=NAS")
    view = window.groups[1].current
    assert wait_until(lambda: view.path == f"ftp://{USER}@127.0.0.1:{server.port}/")
    assert answers["questions"] == [] and len(answers["passwords"]) == 1  # sin huella que confirmar: FTP no tiene
    assert memory_keyring.stored == {(remote.KEYRING_SERVICE, f"ftp://{USER}@127.0.0.1:{server.port}"): PASSWORD}
    assert wait_until(lambda: "en el servidor.txt" in {entry.name for entry in view.model.entries})
    assert [label for label, _target in path_crumbs(view.path)] == [f"{USER}@127.0.0.1:{server.port}"]
    assert terminal.server == ""  # la terminal de un panel FTP se queda en el equipo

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


def test_the_terminal_menu_offers_only_ssh_profiles(window):
    menu = window.build_ssh_menu(0)
    names = [action.text() for action in menu.actions()]
    assert "Shell" in names and "NAS" not in names
    assert {action.text() for action in window.build_sftp_menu(window.source).actions()} >= {"NAS", "Shell"}


def test_ftp_paths_drag_as_ftp_urls():
    path = "ftps://ana@nas.lan:990/fotos/a b.jpg"
    url = path_url(path)
    assert url.scheme() == "ftps" and url.port() == 990 and url.path() == "/fotos/a b.jpg"
    assert url_path(url) == path
    from PySide6.QtCore import QUrl
    assert url_path(QUrl("ftp://ana@nas.lan/x")) == "ftp://ana@nas.lan:21/x"


def test_the_profile_dialog_adapts_to_the_protocol(window):
    dialog = sftp.ProfileDialog()
    assert dialog.port.value() == 22 and not dialog.form.isRowVisible(dialog.verify_cert)
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("ftps"))
    assert dialog.port.value() == 21 and not dialog.form.isRowVisible(dialog.auth) and dialog.form.isRowVisible(dialog.verify_cert)
    assert dialog.plain_warning.isHidden()
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("ftp"))
    assert not dialog.plain_warning.isHidden()
    dialog.port.setValue(2121)
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("ftps"))
    assert dialog.port.value() == 2121  # uno elegido a mano no se cambia
    dialog.host.setText("nas.lan")
    dialog.user.setText("ana")
    dialog.verify_cert.setChecked(False)
    profile = dialog.profile()
    assert (profile.protocol, profile.port, profile.verify_cert, profile.auth) == ("ftps", 2121, False, "password")
    again = sftp.ProfileDialog(profile)
    assert again.protocol.currentData() == "ftps" and again.port.value() == 2121 and not again.verify_cert.isChecked()


# ------------------------------------------------------------------ direcciones escritas a mano
def test_typed_addresses_are_understood():
    found = remote.parse_address("ftp://192.168.0.16:3721")
    assert (found.server, found.inner, found.password) == ("ftp://anonymous@192.168.0.16:3721", "/", None)
    found = remote.parse_address("ftp://ana:se%40c@nas/Mis%20fotos/")
    assert (found.server, found.inner, found.password) == ("ftp://ana@nas:21", "/Mis fotos", "se@c")
    assert remote.parse_address("sftp://srv/etc", "david").server == "david@srv:22"
    assert remote.parse_address("sftp://srv/etc") is None  # sin usuario no se sabe con quién entrar
    assert remote.parse_address("ftp://srv:puerto/") is None and remote.parse_address("/home") is None
    assert remote.server_parts("ftp://192.168.0.16:3721") == ("", "192.168.0.16", 3721)


def test_typing_an_ftp_address_connects_like_a_browser(window, server, answers, monkeypatch):  # noqa: F811
    monkeypatch.setattr("tests.ftp_server.USER", "anonymous")
    monkeypatch.setattr("tests.ftp_server.PASSWORD", "anonymous@")  # lo que envía ftplib al entrar como anónimo
    window.config[sftp.PROFILES_KEY] = []  # sin un perfil de ese servidor
    write(on_server(server, "Music/tema.mp3"), b"x")
    view = window.groups[1].current
    window._view_activated(view)
    local = view.path
    view.navigate(f"ftp://127.0.0.1:{server.port}/Music")
    target = f"ftp://anonymous@127.0.0.1:{server.port}/Music"
    assert wait_until(lambda: view.path == target and "tema.mp3" in {entry.name for entry in view.model.entries})
    assert answers["passwords"] == [] and answers.get("warnings") is None  # sin preguntar nada
    assert sftp.profiles(window.config) == []  # no se guarda como perfil
    window.run_command("Set SFTP=Off")
    assert view.path == local  # vuelve adonde estaba


def test_a_typed_address_uses_the_saved_profile_of_that_server(window, server, answers):  # noqa: F811
    view = window.groups[1].current
    window._view_activated(view)
    view.navigate(f"ftp://127.0.0.1:{server.port}/")  # sin usuario: el del perfil «NAS»
    assert wait_until(lambda: view.path == f"ftp://{USER}@127.0.0.1:{server.port}/")
    assert len(answers["passwords"]) == 1  # la del perfil, que no estaba guardada


def test_when_anonymous_is_refused_it_asks_for_the_user(window, server, monkeypatch):  # noqa: F811
    window.config[sftp.PROFILES_KEY] = []
    asked = []

    def fake_exec(dialog):
        asked.append((dialog.protocol.currentData(), dialog.host.text(), dialog.port.value(), dialog.user.text()))
        dialog.user.setText(USER)
        dialog.password.setText(PASSWORD)
        dialog.save_profile.setChecked(False)
        return True

    monkeypatch.setattr(sftp.ProfileDialog, "exec", fake_exec)
    view = window.groups[1].current
    window._view_activated(view)
    view.navigate(f"ftp://127.0.0.1:{server.port}/")
    assert wait_until(lambda: view.path == f"ftp://{USER}@127.0.0.1:{server.port}/")
    assert asked == [("ftp", "127.0.0.1", server.port, "")]
    assert sftp.profiles(window.config) == []


def test_a_password_in_the_address_does_not_stay_in_the_history(window, server):  # noqa: F811
    window.config[sftp.PROFILES_KEY] = []
    view = window.groups[1].current
    view.navigate(f"ftp://{USER}:{PASSWORD}@127.0.0.1:{server.port}/")
    assert wait_until(lambda: view.path == f"ftp://{USER}@127.0.0.1:{server.port}/")
    assert not any(PASSWORD in item for item in view._history)


def test_an_ftp_profile_without_user_logs_in_as_anonymous(window):
    dialog = sftp.ProfileDialog()
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("ftp"))
    dialog.host.setText("192.168.0.16")
    dialog.port.setValue(3721)
    assert dialog.user.placeholderText() == "Vacío: anónimo"
    profile = dialog.profile()
    assert profile is not None and profile.user == "anonymous" and profile.server == "ftp://anonymous@192.168.0.16:3721"
    assert dialog._problem(profile) == ""
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("sftp"))
    assert dialog.profile() is None and dialog.user.placeholderText() == ""  # por SSH hace falta un usuario


@pytest.mark.parametrize("previous", ["Panel remoto (SFTP)…", "Panel remoto (SFTP/FTP)…"])
def test_the_renamed_remote_pane_option_keeps_its_place_and_hidden_state(previous):
    from directory_commander_tux_tux.core import context_menu
    current = "Panel remoto (SFTP/FTP/WebDAV)…"
    old = list(context_menu.DEFAULT_LAYOUTS[context_menu.FOLDER])
    old[old.index(current)] = previous
    layout = context_menu.normalize_layout({"order": old[::-1], "hidden": [previous]}, context_menu.FOLDER)
    assert current in layout["order"] and previous not in layout["order"]
    assert layout["order"].index(current) == old[::-1].index(previous)
    assert layout["hidden"] == [current]


def test_copying_directly_to_other_servers_is_an_sftp_choice_off_by_default(window):
    dialog = sftp.ProfileDialog()
    assert dialog.form.isRowVisible(dialog.direct_copy) and not dialog.direct_copy.isChecked()
    assert "agente SSH" in dialog.direct_copy.toolTip()
    dialog.host.setText("nas.lan")
    dialog.user.setText("ana")
    dialog.direct_copy.setChecked(True)
    profile = dialog.profile()
    assert profile.direct_copy and sftp.ProfileDialog(profile).direct_copy.isChecked()
    dialog.protocol.setCurrentIndex(dialog.protocol.findData("ftp"))
    assert not dialog.form.isRowVisible(dialog.direct_copy) and not dialog.profile().direct_copy
