"""Compartir una carpeta en la red por SFTP y FTP: lo que se ve, lo que no, quién entra y cómo se para."""
import ftplib
import io
import os
import stat
import sys

import paramiko
import pytest

from directory_commander_tux_tux.core import share_server
from directory_commander_tux_tux.core.share_server import ShareSettings
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures

USER, PASSWORD = "invitado", "clave-de-prueba"


@pytest.fixture
def shared(tmp_path):
    """La carpeta que se comparte, con un enlace que apunta fuera de ella."""
    root = tmp_path / "compartida"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_bytes(b"hola")
    outside = tmp_path / "fuera"
    outside.mkdir()
    (outside / "secreto.txt").write_bytes(b"secreto")
    if sys.platform != "win32":
        os.symlink(outside, root / "enlace")
    return root


@pytest.fixture(autouse=True)
def no_programs(monkeypatch):
    """Ni systemctl ni avahi-resolve: las pruebas no ejecutan programas del sistema."""
    monkeypatch.setattr(share_server, "_service_active", lambda name: False)
    monkeypatch.setattr(share_server.subprocess, "run", lambda *a, **k: pytest.fail("se ha ejecutado un programa"))


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(share_server, "FAILURE_DELAY", 0.0)


class Recorder:
    def __init__(self):
        self.events = []

    def __call__(self, share, kind, client, detail):
        self.events.append((kind, detail))

    def kinds(self):
        return [kind for kind, _detail in self.events]


def start(tmp_path, folder, protocol, **options):
    events = Recorder()
    settings = ShareSettings(str(folder), protocol, 0, USER, PASSWORD, host="127.0.0.1", **options)
    share = share_server.create(settings, events, key_path=str(tmp_path / "clave" / "host_key"))
    share.start()
    return share, events


def sftp_client(share, user=USER, password=PASSWORD):
    transport = paramiko.Transport(("127.0.0.1", share.settings.port))
    transport.connect(username=user, password=password)
    return paramiko.SFTPClient.from_transport(transport), transport


def ftp_client(share, user=USER, password=PASSWORD):
    client = ftplib.FTP()
    client.connect("127.0.0.1", share.settings.port, timeout=10)
    client.login(user, password)
    return client


# ------------------------------------------------------------------ piezas sueltas
def test_local_addresses():
    for address in ("192.168.0.10", "10.1.2.3", "172.16.5.4", "127.0.0.1", "169.254.1.1", "100.101.102.103", "fe80::1%eth0", "fd7a:115c:a1e0::1", "::ffff:192.168.1.2"):
        assert share_server.is_local_address(address), address
    for address in ("8.8.8.8", "2001:4860::8888", "::ffff:8.8.8.8", "", "no-es-una-ip"):
        assert not share_server.is_local_address(address), address


def test_virtual_networks_are_left_out():
    for name in ("docker0", "br-1ac84b958ce2", "vmnet8", "virbr0", "vboxnet0", "VMware Network Adapter VMnet1", "vEthernet (WSL)"):
        assert share_server.is_virtual_interface(name), name
    for name in ("wlo1", "enp4s0", "eth0", "wlan0", "tailscale0", "Wi-Fi", "Ethernet"):
        assert not share_server.is_virtual_interface(name), name


def test_inside_follows_links(shared):
    assert share_server.inside(str(shared), str(shared / "sub"))
    assert share_server.inside(str(shared), str(shared))
    assert not share_server.inside(str(shared), str(shared / ".." / "fuera"))
    assert not share_server.inside(str(shared), str(shared) + "-otra")
    if sys.platform != "win32":
        assert not share_server.inside(str(shared), str(shared / "enlace" / "secreto.txt"))


def test_windows_names_that_would_leave_the_folder():
    for part in ("C:", "..\\..\\Windows", "a.txt:secreto", "CON", "nul.txt", "Com1"):
        assert not share_server.safe_name(part, windows=True), part
    for part in ("a.txt", "consola", "nulo.txt", ".oculto"):
        assert share_server.safe_name(part, windows=True), part
    assert share_server.safe_name("a:b\\c", windows=False)  # en Linux son nombres válidos


def test_guard_blocks_after_too_many_failures():
    now = [1000.0]
    guard = share_server.Guard(clock=lambda: now[0])
    for _ in range(share_server.MAX_FAILURES - 1):
        guard.failed("192.168.0.5")
    assert not guard.banned("192.168.0.5")
    guard.failed("192.168.0.5")
    assert guard.banned("192.168.0.5") and not guard.banned("192.168.0.6")
    now[0] += share_server.BAN_SECONDS + 1
    assert not guard.banned("192.168.0.5")  # pasado el bloqueo, vuelve a poder
    guard.failed("192.168.0.5")
    guard.succeeded("192.168.0.5")
    assert guard._failures == {}


def test_generated_passwords():
    passwords = {share_server.generate_password() for _ in range(50)}
    assert len(passwords) == 50
    assert all(len(p) == share_server.PASSWORD_LENGTH and not set(p) & set("0O1lI") for p in passwords)


def test_firewall_hint(monkeypatch):
    monkeypatch.setattr(share_server.sys, "platform", "linux")
    monkeypatch.setattr(share_server, "_service_active", lambda name: name == "ufw")
    assert share_server.firewall_hint("sftp", 2222) == "sudo ufw allow 2222/tcp"
    assert share_server.firewall_hint("ftp", 2121) == "sudo ufw allow 2121:2141/tcp"  # también los de datos
    monkeypatch.setattr(share_server, "_service_active", lambda name: name == "firewalld")
    assert share_server.firewall_hint("ftp", 2121) == "sudo firewall-cmd --add-port=2121-2141/tcp"
    monkeypatch.setattr(share_server, "_service_active", lambda name: False)
    assert share_server.firewall_hint("sftp", 2222) == ""
    monkeypatch.setattr(share_server.sys, "platform", "win32")
    assert share_server.firewall_hint("sftp", 2222) == ""


def test_the_host_key_is_kept(tmp_path):
    path = str(tmp_path / "share" / "host_key")
    first = share_server.load_host_key(path)
    assert share_server.key_fingerprint(share_server.load_host_key(path)) == share_server.key_fingerprint(first)
    assert share_server.key_fingerprint(first).startswith("SHA256:")
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_free_port_skips_a_busy_one():
    import socket
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        assert not share_server.port_free(port, "127.0.0.1")
        assert share_server.free_port(port, "127.0.0.1") != port


# ------------------------------------------------------------------ SFTP
def test_sftp_shows_only_the_folder(tmp_path, shared, fast):
    share, events = start(tmp_path, shared, "sftp")
    try:
        client, transport = sftp_client(share)
        assert set(client.listdir("/")) >= {"a.txt", "sub"}
        assert client.normalize(".") == "/"
        assert client.open("/a.txt").read() == b"hola"
        with pytest.raises(OSError):
            client.open("/../fuera/secreto.txt").read()
        if sys.platform != "win32":
            with pytest.raises(PermissionError):
                client.open("/enlace/secreto.txt").read()
            with pytest.raises(PermissionError):
                client.listdir("/enlace")
        assert [(c.address, c.user) for c in share.clients()] == [("127.0.0.1", USER)]
        with pytest.raises(paramiko.SSHException):  # ni terminal ni órdenes
            transport.open_session().exec_command("ls")
        transport.close()
        assert wait_until(lambda: share.clients() == [])
    finally:
        share.stop()
    assert "login" in events.kinds() and ("sent", "/a.txt") in events.events and "disconnected" in events.kinds()


def test_sftp_read_only_refuses_every_change(tmp_path, shared, fast):
    share, _events = start(tmp_path, shared, "sftp")
    try:
        client, transport = sftp_client(share)
        for action in (lambda: client.open("/nuevo.txt", "w").write(b"x"), lambda: client.open("/a.txt", "a").write(b"x"),
                       lambda: client.mkdir("/d"), lambda: client.remove("/a.txt"), lambda: client.rename("/a.txt", "/b.txt"),
                       lambda: client.rmdir("/sub"), lambda: client.symlink("/", "/raiz"), lambda: client.utime("/a.txt", (1, 1))):
            with pytest.raises(OSError):
                action()
        transport.close()
    finally:
        share.stop()
    assert sorted(os.listdir(shared)) == sorted(["a.txt", "sub"] + (["enlace"] if sys.platform != "win32" else []))
    assert (shared / "a.txt").read_bytes() == b"hola"


def test_sftp_writable_uploads_and_renames(tmp_path, shared, fast):
    share, events = start(tmp_path, shared, "sftp", writable=True)
    try:
        client, transport = sftp_client(share)
        with client.open("/sub/subido.bin", "w") as handle:
            handle.write(b"x" * 100_000)
        client.rename("/sub/subido.bin", "/sub/final.bin")
        client.utime("/sub/final.bin", (1_000_000_000, 1_000_000_000))
        client.mkdir("/nueva")
        with pytest.raises(OSError):
            client.open("/../fuera/pisado.txt", "w").write(b"x")
        with pytest.raises(OSError):
            client.symlink("/", "/raiz")  # ni siquiera con escritura: el enlace podría apuntar fuera
        transport.close()
    finally:
        share.stop()
    assert (shared / "sub" / "final.bin").stat().st_size == 100_000
    assert int((shared / "sub" / "final.bin").stat().st_mtime) == 1_000_000_000
    assert (shared / "nueva").is_dir() and not (tmp_path / "fuera" / "pisado.txt").exists()
    assert ("received", "/sub/subido.bin") in events.events


def test_sftp_wrong_passwords_get_the_address_blocked(tmp_path, shared, fast, monkeypatch):
    monkeypatch.setattr(share_server, "MAX_FAILURES", 2)
    share, events = start(tmp_path, shared, "sftp")
    try:
        for _ in range(2):
            with pytest.raises(paramiko.AuthenticationException):
                sftp_client(share, password="mala")
        with pytest.raises((paramiko.SSHException, OSError, EOFError)):
            sftp_client(share)  # ya con la buena: bloqueada
    finally:
        share.stop()
    assert events.kinds().count("login_failed") == 2
    assert ("refused", "banned") in events.events


def test_sftp_refuses_addresses_outside_the_local_network(tmp_path, shared, monkeypatch):
    monkeypatch.setattr(share_server, "is_local_address", lambda address: False)
    share, events = start(tmp_path, shared, "sftp")
    try:
        with pytest.raises((paramiko.SSHException, OSError, EOFError)):
            sftp_client(share)
    finally:
        share.stop()
    assert events.events == [("refused", "not_local")]


def test_sftp_kick_and_stop_close_the_connections(tmp_path, shared, fast):
    share, _events = start(tmp_path, shared, "sftp")
    client, transport = sftp_client(share)
    second, second_transport = sftp_client(share)
    assert wait_until(lambda: len(share.clients()) == 2)
    share.kick(share.clients()[0].id)
    assert wait_until(lambda: not transport.is_active())
    share.stop()
    assert wait_until(lambda: not second_transport.is_active())
    with pytest.raises((OSError, paramiko.SSHException)):  # nadie escucha ya en ese puerto
        sftp_client(share)


def test_sftp_shows_what_is_being_downloaded(tmp_path, shared, fast):
    (shared / "grande.bin").write_bytes(b"x" * 300_000)
    share, _events = start(tmp_path, shared, "sftp")
    try:
        client, transport = sftp_client(share)
        handle = client.open("/grande.bin")
        handle.read(32768)
        info = share.clients()[0]
        assert (info.activity, info.upload, info.total) == ("/grande.bin", False, 300_000) and info.transferred >= 32768
        handle.close()
        assert wait_until(lambda: share.clients()[0].activity == "")
        transport.close()
    finally:
        share.stop()


# ------------------------------------------------------------------ FTP
def test_ftp_shows_only_the_folder(tmp_path, shared, fast):
    share, events = start(tmp_path, shared, "ftp")
    try:
        client = ftp_client(share)
        assert set(client.nlst()) >= {"a.txt", "sub"} and client.pwd() == "/"
        data = io.BytesIO()
        client.retrbinary("RETR a.txt", data.write)
        assert data.getvalue() == b"hola"
        for path in ("../fuera/secreto.txt", "/../fuera/secreto.txt") + (("enlace/secreto.txt",) if sys.platform != "win32" else ()):
            with pytest.raises(ftplib.error_perm):
                client.retrbinary(f"RETR {path}", lambda _data: None)
        with pytest.raises(ftplib.error_perm):
            client.storbinary("STOR nuevo.txt", io.BytesIO(b"x"))
        with pytest.raises(ftplib.error_perm):
            client.mkd("d")
        with pytest.raises(ftplib.error_perm):
            client.delete("a.txt")
        client.quit()
    finally:
        share.stop()
    assert ("sent", "/a.txt") in events.events and not (shared / "nuevo.txt").exists()


def test_ftp_works_with_the_programs_own_client(tmp_path, shared, fast):
    from directory_commander_tux_tux.core.ftp import FtpClient
    share, _events = start(tmp_path, shared, "ftp", writable=True)
    try:
        client = FtpClient("127.0.0.1", share.settings.port, USER, PASSWORD, False, True, 10)
        assert {item.filename for item in client.listdir_attr("/")} >= {"a.txt", "sub"}
        with client.open("/sub/subido.txt", "wb") as handle:
            handle.write(b"desde el panel")
        with client.open("/sub/subido.txt", "rb") as handle:
            assert handle.read() == b"desde el panel"
        client.rename("/sub/subido.txt", "/sub/movido.txt")
        client.close()
    finally:
        share.stop()
    assert (shared / "sub" / "movido.txt").read_bytes() == b"desde el panel"


def test_ftp_anonymous_only_reads(tmp_path, shared, fast):
    share, _events = start(tmp_path, shared, "ftp", writable=True, anonymous=True)
    try:
        client = ftp_client(share, "anonymous", "")
        data = io.BytesIO()
        client.retrbinary("RETR a.txt", data.write)
        assert data.getvalue() == b"hola"
        with pytest.raises(ftplib.error_perm):
            client.storbinary("STOR anonimo.txt", io.BytesIO(b"x"))  # aunque el usuario con contraseña sí pueda escribir
        client.quit()
    finally:
        share.stop()
    assert not (shared / "anonimo.txt").exists()


def test_ftp_without_anonymous_refuses_it(tmp_path, shared, fast):
    share, events = start(tmp_path, shared, "ftp")
    try:
        with pytest.raises(ftplib.error_perm):
            ftp_client(share, "anonymous", "")
        with pytest.raises(ftplib.error_perm):
            ftp_client(share, USER, "mala")
    finally:
        share.stop()
    assert events.kinds().count("login_failed") == 2


def test_ftp_refuses_addresses_outside_the_local_network(tmp_path, shared, monkeypatch):
    monkeypatch.setattr(share_server, "is_local_address", lambda address: False)
    share, events = start(tmp_path, shared, "ftp")
    try:
        with pytest.raises((ftplib.error_temp, EOFError, OSError)):
            ftp_client(share)
    finally:
        share.stop()
    assert ("refused", "not_local") in events.events


def test_ftp_kick_and_stop(tmp_path, shared, fast):
    share, _events = start(tmp_path, shared, "ftp")
    client = ftp_client(share)
    assert wait_until(lambda: len(share.clients()) == 1)
    share.kick(share.clients()[0].id)
    assert wait_until(lambda: share.clients() == [])
    with pytest.raises((EOFError, OSError, ftplib.Error)):
        client.pwd()
    share.stop()
    with pytest.raises(OSError):
        ftp_client(share)


# ------------------------------------------------------------------ en la ventana
@pytest.fixture
def share_dialog(monkeypatch):
    """El diálogo de compartir, aceptado tal cual sale; en `chosen`, lo que se habría elegido."""
    from directory_commander_tux_tux.ui import main_window, share as share_ui
    chosen = []

    def run(dialog):
        dialog.port.setValue(share_server.free_port(dialog.port.value() + 5000))
        chosen.append(dialog)
        return share_ui.QDialog.DialogCode.Accepted
    monkeypatch.setattr(main_window.ShareDialog, "exec", run)
    return chosen


def test_sharing_from_the_window(window, tree, share_dialog, fast):  # noqa: F811
    left, _right = tree
    view = window.groups[0].current
    window._view_activated(view)
    window.run_command("Set SHARE=Folder")
    assert len(window.shares.shares) == 1
    share = window.shares.shares[0]
    assert share.root == os.path.realpath(str(left)) and share.settings.protocol == "sftp" and not share.settings.writable
    assert len(share.settings.password) == share_server.PASSWORD_LENGTH
    assert os.path.exists(os.path.join(window.config.directory, "share", "ssh_host_ed25519_key"))  # en la configuración de la prueba
    assert window.shares_dock.isVisible()  # el panel lateral se abre solo al compartir
    assert share.fingerprint in window.shares_panel.details.text().replace("\u200b", "") and share.settings.password in window.shares_panel.details.text()
    group = window.groups[0]
    assert group.tabIcon(group.indexOf(view)).cacheKey() != 0
    labels = [action.text() for action in window.build_folder_menu(view).actions()]
    assert "Dejar de compartir esta carpeta" in labels and "Compartir esta carpeta en la red…" not in labels
    assert window.config["share_defaults"] == {"protocol": "sftp", "user": share_server.DEFAULT_USER}

    client = paramiko.Transport(("127.0.0.1", share.settings.port))
    client.connect(username=share.settings.user, password=share.settings.password)
    assert wait_until(lambda: window.shares.connected() == 1)
    window.shares_dock.hide()  # cerrado el panel, el indicador de arriba sigue diciéndolo
    assert wait_until(lambda: window.share_indicator.text() == "Compartiendo 1 carpeta · 1 conectado")
    assert window.share_indicator.isVisible() and share.settings.folder in window.share_indicator.toolTip()
    window.share_indicator.click()
    assert window.shares_dock.isVisible()
    assert wait_until(lambda: window.shares_panel.clients.rowCount() == 1)
    assert window.shares_panel.clients.item(0, 0).text() == "127.0.0.1"
    assert any("ha entrado como" in line for line in window.shares.log(share))

    asked = []
    window._confirm = lambda text, *a, **k: asked.append(text) or False
    assert not window._confirm_exit()
    assert "carpetas compartidas" in asked[0]

    window._confirm = lambda *a, **k: True
    window.run_command("Set SHARE=Off")
    assert window.shares.shares == []
    assert wait_until(lambda: not client.is_active())
    assert not window.share_indicator.isVisible()
    labels = [action.text() for action in window.build_folder_menu(view).actions()]
    assert "Compartir esta carpeta en la red…" in labels


def test_sharing_a_selected_folder(window, tree, share_dialog):  # noqa: F811
    left, _right = tree
    view = window.groups[0].current
    window._view_activated(view)
    folder = next(entry for entry in view.model.entries if entry.is_dir)
    view.select_paths([folder.path])
    labels = [action.text() for action in window.build_file_menu(view).actions()]
    assert "Compartir esta carpeta en la red…" in labels
    window.run_command("Set SHARE=Selected")
    assert window.shares.shares[0].root == os.path.realpath(folder.path)
    window.run_command("Set SHARE=Selected")  # ya compartida: se enseña, no se comparte dos veces
    assert len(window.shares.shares) == 1 and len(share_dialog) == 1
    window.shares.stop_all()


def test_only_local_folders_can_be_shared(window, share_dialog, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.core.listing import COMPUTER_PATH
    from directory_commander_tux_tux.ui import main_window
    assert not window._shareable(COMPUTER_PATH)
    assert not window._shareable("sftp://ana@srv:22/home/ana")
    assert window._shareable(window.source.path)
    warnings = []
    monkeypatch.setattr(main_window.QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    window.run_command("Set SHARE=Nada")
    assert window.shares.shares == [] and not share_dialog
    assert warnings == ["No hay ningún perfil para compartir llamado «Nada»"]


def test_closing_the_window_stops_sharing(window, share_dialog):  # noqa: F811
    window.run_command("Set SHARE=Folder")
    share = window.shares.shares[0]
    window.close()
    assert not share.running
    assert share_server.port_free(share.settings.port)


def test_the_dialog_always_starts_read_only(app, tmp_path):  # noqa: F811
    from directory_commander_tux_tux.ui.share import ShareDialog
    dialog = ShareDialog(str(tmp_path), {"protocol": "ftp", "user": "yo", "writable": True})
    assert not dialog.writable.isChecked() and not dialog.anonymous.isChecked()
    assert dialog.user.text() == "yo" and dialog.settings().protocol == ("ftp" if share_server.ftp_available() else "sftp")
    assert len(dialog.password.text()) == share_server.PASSWORD_LENGTH
    dialog.deleteLater()


def test_the_tab_of_a_shared_folder_blinks_green(window, share_dialog):  # noqa: F811
    from directory_commander_tux_tux.ui.connection_led import GREEN
    from directory_commander_tux_tux.ui.icons import themed
    view = window.groups[0].current
    window._view_activated(view)
    window.run_command("Set SHARE=Folder")
    group = window.groups[0]
    from directory_commander_tux_tux.ui.connection_led import DIM_GREEN
    icons = {themed("share", GREEN).cacheKey(), themed("share", DIM_GREEN).cacheKey()}
    seen = set()
    for lit in (True, False):  # parpadea con el foquito de las conexiones
        group.update_leds(lit)
        seen.add(group.tabIcon(group.indexOf(view)).cacheKey())
    assert seen == icons
    window.shares.stop_all()
    assert group.tabIcon(group.indexOf(view)).cacheKey() != themed("share", GREEN).cacheKey()


def test_the_side_panel_can_be_toggled(window):  # noqa: F811
    assert window.shares_dock.isHidden()
    window.run_command("Set SHARE=Toggle")
    assert window.shares_dock.isVisible() and window.shares_panel.empty.isVisible()
    window.run_command("Set SHARE=Toggle")
    assert window.shares_dock.isHidden()
    window.run_command("Set SHARE=List")
    assert window.shares_dock.isVisible()


# ------------------------------------------------------------------ perfiles para compartir
def test_profiles_are_cleaned():
    raw = [{"name": "Móvil", "protocol": "ftp", "port": 2300, "user": "yo", "writable": True, "anonymous": True},
           {"name": "móvil", "protocol": "sftp"},  # repetido
           {"name": "Raro", "protocol": "smb", "port": 80, "user": " ", "anonymous": True},
           {"name": ""}, "basura", {"protocol": "ftp"}]
    profiles = share_server.profiles_from(raw)
    assert [p.to_dict() for p in profiles] == [
        {"name": "Móvil", "protocol": "ftp", "port": 2300, "user": "yo", "writable": True, "anonymous": True, "show_hidden": True},
        {"name": "Raro", "protocol": "sftp", "port": 2222, "user": "invitado", "writable": False, "anonymous": False, "show_hidden": True}]
    assert share_server.find_profile(raw, " MÓVIL ").port == 2300
    settings = profiles[0].settings("/tmp/x", "clave")
    assert (settings.protocol, settings.port, settings.user, settings.password, settings.writable, settings.anonymous) == ("ftp", 2300, "yo", "clave", True, True)
    assert profiles[0].password_key == "compartir:Móvil"


@pytest.fixture
def share_keyring():
    from tests.test_sftp import MemoryKeyring
    keyring = pytest.importorskip("keyring")
    previous = keyring.get_keyring()
    fake = MemoryKeyring().backend
    keyring.set_keyring(fake)
    yield fake
    keyring.set_keyring(previous)


def test_sharing_with_a_profile_asks_nothing(window, tree, share_dialog, share_keyring, fast):  # noqa: F811
    from directory_commander_tux_tux.ui import share as share_ui
    port = share_server.free_port(24000)
    window.config[share_server.PROFILES_KEY] = [{"name": "Móvil", "protocol": "sftp", "port": port, "user": "yo"}]
    share_ui.store_profile_password(share_server.find_profile(window.config[share_server.PROFILES_KEY], "Móvil"), "fija-123")
    assert [(name, value) for (_service, name), value in share_keyring.stored.items()] == [("compartir:Móvil", "fija-123")]  # en el llavero
    view = window.groups[0].current
    window._view_activated(view)
    menu = window.build_folder_menu(view)
    sub = next(action.menu() for action in menu.actions() if action.text() == "Compartir esta carpeta en la red…")
    assert [action.text() for action in sub.actions() if action.text()] == ["Móvil  (SFTP, solo lectura)", "Elegir cómo…", "Administrar perfiles…"]
    window.run_command('Set SHARE="Móvil"')
    assert not share_dialog  # sin diálogo
    share = window.shares.shares[0]
    assert (share.settings.port, share.settings.user, share.settings.password, share.settings.writable) == (port, "yo", "fija-123", False)
    client = paramiko.Transport(("127.0.0.1", port))
    client.connect(username="yo", password="fija-123")
    client.close()
    window.shares.stop_all()


def test_a_profile_without_password_opens_the_dialog_filled(window, share_dialog, share_keyring):  # noqa: F811
    window.config[share_server.PROFILES_KEY] = [{"name": "Tele", "protocol": "ftp", "port": 2400, "user": "tele", "writable": True}]
    window.run_command('Set SHARE="Tele"')
    dialog = share_dialog[0]
    assert dialog.chosen.currentData() == "Tele" and dialog.user.text() == "tele" and dialog.writable.isChecked()
    window.shares.stop_all()


def test_saving_a_profile_from_the_dialog(window, share_keyring, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.ui import main_window, share as share_ui

    def run(dialog):
        dialog.port.setValue(share_server.free_port(25000))
        dialog.save_as.setChecked(True)
        dialog.save_name.setText("Portátil")
        dialog.password.setText("otra-clave")
        return share_ui.QDialog.DialogCode.Accepted
    monkeypatch.setattr(main_window.ShareDialog, "exec", run)
    window.run_command("Set SHARE=Folder")
    saved = share_server.find_profile(window.config[share_server.PROFILES_KEY], "Portátil")
    assert saved is not None and not saved.writable
    assert share_ui.profile_password(saved) == "otra-clave"
    window.shares.stop_all()


def test_the_preferences_page_keeps_passwords_until_applied(app, share_keyring, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.ui import share as share_ui
    monkeypatch.setattr(share_ui, "_session_passwords", {})
    config = {share_server.PROFILES_KEY: [{"name": "Viejo", "protocol": "sftp", "port": 2222, "user": "a"}]}
    share_ui.store_profile_password(share_server.find_profile(config[share_server.PROFILES_KEY], "Viejo"), "vieja")
    page = share_ui.ShareProfilesPage(config)

    def run_new(dialog):
        dialog.name.setText("Nuevo")
        dialog.protocol.setCurrentIndex(dialog.protocol.findData("sftp"))
        dialog.password.setText("nueva")
        dialog.writable.setChecked(True)
        return True
    monkeypatch.setattr(share_ui.ShareDialog, "exec", run_new)
    page.add()
    page.list.setCurrentRow(0)
    page.remove()
    assert remote_password("compartir:Nuevo") is None and remote_password("compartir:Viejo") == "vieja"  # nada hasta aplicar
    page.apply_to(config)
    assert [p["name"] for p in config[share_server.PROFILES_KEY]] == ["Nuevo"] and config[share_server.PROFILES_KEY][0]["writable"]
    assert remote_password("compartir:Nuevo") == "nueva" and remote_password("compartir:Viejo") is None


def test_the_profile_dialog_checks_names(app, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.ui import share as share_ui
    warnings = []
    monkeypatch.setattr(share_ui.QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    dialog = share_ui.ShareDialog(None, taken_names=["Móvil"])
    dialog._accept()
    dialog.name.setText("móvil")
    dialog._accept()
    assert warnings == ["El perfil necesita un nombre.", "Ya hay un perfil llamado «móvil»."]
    dialog.name.setText("Otro")
    dialog._accept()
    assert dialog.result() == share_ui.QDialog.DialogCode.Accepted and dialog.profile().name == "Otro"


def remote_password(key):
    from directory_commander_tux_tux.core import remote
    return remote.stored_password(key)


def test_the_computer_name_on_linux(monkeypatch):
    import subprocess
    monkeypatch.setattr(share_server.sys, "platform", "linux")
    monkeypatch.setattr(share_server.socket, "gethostname", lambda: "Portatil.casa.lan")
    monkeypatch.setattr(share_server.shutil, "which", lambda name: "/usr/bin/" + name)
    assert share_server.mdns_name() == ""  # sin Avahi en marcha
    monkeypatch.setattr(share_server, "_service_active", lambda name: name == "avahi-daemon")
    asked = []
    answer = subprocess.CompletedProcess([], 0, "portatil.local\t192.168.0.10\n", "")
    monkeypatch.setattr(share_server.subprocess, "run", lambda command, **k: asked.append(command) or answer)
    assert share_server.mdns_name() == "portatil.local"
    assert asked == [["avahi-resolve", "-4", "-n", "portatil.local"]]
    monkeypatch.setattr(share_server.subprocess, "run", lambda command, **k: subprocess.CompletedProcess([], 1, "", "Failed"))
    assert share_server.mdns_name() == ""  # Avahi lo publica con otro nombre: este no responde
    monkeypatch.setattr(share_server.socket, "gethostname", lambda: "mi_equipo")
    assert share_server.mdns_name() == ""  # no vale como nombre de red


def test_the_computer_name_elsewhere(monkeypatch):
    monkeypatch.setattr(share_server.sys, "platform", "win32")
    monkeypatch.setattr(share_server.socket, "gethostname", lambda: "ESCRITORIO-7")
    assert share_server.mdns_name() == "escritorio-7.local" and share_server.mdns_hint() == ""


def test_the_panel_lists_the_name_first(window, share_dialog, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.ui import share as share_ui
    monkeypatch.setattr(share_server, "mdns_name", lambda: "debian.local")
    monkeypatch.setattr(share_ui, "local_addresses", lambda: ["192.168.0.10"])
    window.run_command("Set SHARE=Folder")
    port = window.shares.shares[0].settings.port
    panel = window.shares_panel
    assert [panel.addresses.item(i).text() for i in range(panel.addresses.count())] == [
        f"sftp://invitado@debian.local:{port}", f"sftp://invitado@192.168.0.10:{port}"]
    assert panel.addresses.currentRow() == 0 and "aunque cambie la IP" in panel.details.text()
    window.shares.stop_all()


def test_the_panel_says_how_to_get_a_name(window, share_dialog, monkeypatch):  # noqa: F811
    monkeypatch.setattr(share_server, "mdns_name", lambda: "")
    monkeypatch.setattr(share_server, "mdns_hint", lambda: "sudo apt install avahi-daemon")  # como en Linux, sin tocar sys.platform con la ventana abierta
    window.run_command("Set SHARE=Folder")
    assert "sudo apt install avahi-daemon" in window.shares_panel.details.text()
    window.shares.stop_all()


def test_the_old_menu_name_keeps_its_place():
    from directory_commander_tux_tux.core import context_menu
    layout = context_menu.normalize_layout({"order": ["Compartir en la red…", "Pegar"], "hidden": ["Compartir en la red…"]}, context_menu.FOLDER)
    assert layout["order"][0] == "Compartir esta carpeta en la red…" and layout["hidden"] == ["Compartir esta carpeta en la red…"]


def test_the_view_closes_when_nothing_is_shared(window, share_dialog):  # noqa: F811
    from directory_commander_tux_tux.ui.connection_led import GREEN
    from directory_commander_tux_tux.ui.icons import themed
    window.run_command("Set SHARE=Folder")
    assert window.shares_dock.isVisible()
    assert window.share_indicator.icon().cacheKey() == themed("share", GREEN).cacheKey()  # verde: se ve también con el tema oscuro
    window.shares.stop_all()
    assert window.shares_dock.isHidden() and not window.share_indicator.isVisible()


def test_the_shared_folders_in_a_separate_window(window, share_dialog):  # noqa: F811
    window.config["share_view"] = "window"
    window.run_command("Set SHARE=Folder")
    assert window.shares_window is not None and window.shares_window.isVisible() and window.shares_dock.isHidden()
    assert window.shares_window.panel.current() is window.shares.shares[0]
    window.run_command("Set SHARE=Toggle")
    assert not window.shares_window.isVisible()
    window.run_command("Set SHARE=Toggle")
    assert window.shares_window.isVisible()
    window.config["share_view"] = "panel"
    window._preferences_changed()  # cambiado en las preferencias: pasa al panel
    assert not window.shares_window.isVisible() and window.shares_dock.isVisible()
    window.config["share_view"] = "window"
    window._preferences_changed()
    window.shares.stop_all()
    assert not window.shares_window.isVisible() and window.shares_dock.isHidden()


def test_the_preferences_page_chooses_where_to_show_them(app):  # noqa: F811
    from directory_commander_tux_tux.ui import share as share_ui
    config = {}
    page = share_ui.ShareProfilesPage(config)
    assert page.view.currentData() == "panel"
    page.view.setCurrentIndex(page.view.findData("window"))
    page.apply_to(config)
    assert config["share_view"] == "window" and share_ui.in_window(config)


def test_the_tab_menu_stops_sharing_its_folder(window, tree, share_dialog):  # noqa: F811
    group = window.groups[0]
    shared_view = group.current
    window._view_activated(shared_view)
    window.run_command("Set SHARE=Folder")
    assert len(window.shares.shares) == 1
    other = group.add_tab(str(tree[1]))  # otra pestaña, ahora la activa
    group.setCurrentWidget(other)

    def labels(view):
        return [action.text() for action in group.tab_menu(group.indexOf(view)).actions()]
    assert "Dejar de compartir esta carpeta" in labels(shared_view)
    assert "Dejar de compartir esta carpeta" not in labels(other)
    menu = group.tab_menu(group.indexOf(shared_view))
    next(action for action in menu.actions() if action.text() == "Dejar de compartir esta carpeta").trigger()
    assert window.shares.shares == []  # la de su pestaña, aunque no sea la activa
    assert "Dejar de compartir esta carpeta" not in labels(shared_view)


def make_hidden(folder):
    """Un archivo oculto como lo ve el sistema: con punto en Linux y macOS, con el atributo en Windows."""
    path = folder / ".oculto.txt"
    path.write_bytes(b"oculto")
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x2)  # FILE_ATTRIBUTE_HIDDEN
    return path.name


@pytest.mark.parametrize("protocol", ["sftp", "ftp"])
def test_hidden_files_are_not_listed_unless_asked(tmp_path, shared, fast, protocol):
    name = make_hidden(shared)
    for show_hidden in (False, True):
        share, _events = start(tmp_path, shared, protocol, show_hidden=show_hidden)
        try:
            if protocol == "sftp":
                client, transport = sftp_client(share)
                listed = client.listdir("/")
                with client.open("/" + name) as handle:  # con su nombre, se abre igual
                    assert handle.read() == b"oculto"
                transport.close()
            else:
                client = ftp_client(share)
                listed = [entry.rsplit("/", 1)[-1] for entry in client.nlst()]
                client.quit()
        finally:
            share.stop()
        assert (name in listed) == show_hidden, (show_hidden, listed)


def test_profiles_keep_whether_hidden_files_are_shown():
    [profile] = share_server.profiles_from([{"name": "casa", "protocol": "webdav", "port": 8080, "show_hidden": False}])
    assert not profile.show_hidden and profile.to_dict()["show_hidden"] is False
    assert not profile.settings("/x", "clave").show_hidden
    assert share_server.profiles_from([{"name": "casa"}])[0].show_hidden  # de serie se ven, también en los perfiles de antes
    assert ShareSettings("/x").show_hidden


def test_the_dialog_shows_hidden_files_unless_unchecked(app, tmp_path):  # noqa: F811
    from directory_commander_tux_tux.ui.share import ShareDialog
    dialog = ShareDialog(str(tmp_path))
    assert dialog.show_hidden.isChecked() and dialog.settings().show_hidden
    dialog.show_hidden.setChecked(False)
    assert not dialog.settings().show_hidden


def test_the_qr_code_is_drawn_module_by_module(app):  # noqa: F811
    import segno

    from directory_commander_tux_tux.ui.share import QR_MODULE_PIXELS, qr_pixmap
    text = "http://192.168.0.10:8080/"
    image = qr_pixmap(text).toImage()
    rows = list(segno.make(text, error="m").matrix_iter(scale=1, border=4))
    assert image.width() == image.height() == len(rows) * QR_MODULE_PIXELS
    middle = QR_MODULE_PIXELS // 2
    for y, row in enumerate(rows):
        for x, dark in enumerate(row):
            pixel = image.pixelColor(x * QR_MODULE_PIXELS + middle, y * QR_MODULE_PIXELS + middle)
            assert (pixel.lightness() < 128) == bool(dark), (x, y)
