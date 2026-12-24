"""Copiar sin que los datos pasen por este equipo: dentro de un servidor con «copy-data», y de un servidor a otro con su scp."""
import os
import shutil
import socket
import subprocess
import sys

import pytest

pytest.importorskip("paramiko")

import paramiko  # noqa: E402

from directory_commander_tux_tux.core import direct_copy, remote, remote_ops  # noqa: E402
from directory_commander_tux_tux.core.fsops import ProgressSink  # noqa: E402
from tests.sftp_server import PASSWORD, USER, SftpServer  # noqa: E402

SFTP_SERVER = "/usr/lib/openssh/sftp-server"
SERVER = "yo@servidor:22"


# ---------------------------------------------------------------- dentro del mismo servidor, con el sftp-server de OpenSSH
class _Pipe:
    """El lado de este proceso de un par de sockets, con lo que paramiko pide a un canal."""

    def __init__(self, sock):
        self.sock = sock

    def send(self, data):
        return self.sock.send(data)

    def recv(self, size):
        return self.sock.recv(size)

    def close(self):
        self.sock.close()

    def settimeout(self, seconds):
        self.sock.settimeout(seconds)

    def get_name(self):
        return "sftp-server"


class OpenSshConnection:
    """Cada canal, un sftp-server de OpenSSH de este equipo, sin red: el mismo programa que responde en casi todos los servidores Linux."""
    server = SERVER
    alive = True

    def __init__(self):
        self.processes = []

    def new_sftp(self):
        ours, theirs = socket.socketpair()
        self.processes.append(subprocess.Popen([SFTP_SERVER], stdin=theirs.fileno(), stdout=theirs.fileno()))
        theirs.close()
        return paramiko.SFTPClient(_Pipe(ours))

    def close(self):
        for process in self.processes:
            process.terminate()
            process.wait()


@pytest.fixture
def openssh(monkeypatch):
    if sys.platform == "win32" or not os.path.exists(SFTP_SERVER):
        pytest.skip("hace falta el sftp-server de OpenSSH")
    connection = OpenSshConnection()
    monkeypatch.setattr(remote, "connection_for", lambda path: connection)
    yield connection
    connection.close()


def on_server(path) -> str:
    return f"sftp://{SERVER}{path}"


def test_inside_one_server_the_server_copies_it(openssh, tmp_path, monkeypatch):
    monkeypatch.setattr(remote, "COPY_DATA_STEP", 1024 * 1024)  # varios trozos, para ver el progreso
    data = os.urandom(5 * 1024 * 1024 + 7)
    (tmp_path / "origen").mkdir()
    (tmp_path / "origen" / "grande.bin").write_bytes(data)
    (tmp_path / "origen" / "carpeta" / "dentro").mkdir(parents=True)
    (tmp_path / "origen" / "carpeta" / "dentro" / "nota.txt").write_text("hola")
    (tmp_path / "destino").mkdir()
    reports = []
    sink = ProgressSink(lambda done, total, name: reports.append(done))
    result = remote_ops.transfer([on_server(tmp_path / "origen" / "grande.bin"), on_server(tmp_path / "origen" / "carpeta")],
                                 on_server(tmp_path / "destino"), sink=sink)
    assert result.ok and (tmp_path / "destino" / "grande.bin").read_bytes() == data
    assert (tmp_path / "destino" / "carpeta" / "dentro" / "nota.txt").read_text() == "hola"
    assert result.notes == ["2 archivos se copiaron dentro del propio servidor"]
    assert len(set(reports)) >= 5 and len(data) in reports  # por trozos, hasta el final
    assert not list((tmp_path / "destino").glob("*.part*"))


def test_copying_inside_one_server_can_be_cancelled(openssh, tmp_path, monkeypatch):
    monkeypatch.setattr(remote, "COPY_DATA_STEP", 1024 * 1024)
    (tmp_path / "grande.bin").write_bytes(os.urandom(5 * 1024 * 1024))
    (tmp_path / "destino").mkdir()
    sink = ProgressSink()
    sink._on_progress = lambda done, total, name: sink.cancel() if done >= 2 * 1024 * 1024 else None
    result = remote_ops.transfer([on_server(tmp_path / "grande.bin")], on_server(tmp_path / "destino"), sink=sink)
    assert result.cancelled and os.listdir(tmp_path / "destino") == []  # ni el archivo a medias


# ---------------------------------------------------------------- un servidor que no sabe copiar por sí mismo
@pytest.fixture
def two_servers(tmp_path):
    known = str(tmp_path / "known_hosts")
    servers, paths = [], []
    for name in ("A", "B"):
        server = SftpServer(str(tmp_path / name))
        remote.accept_host_key("127.0.0.1", server.port, server.key, known)
        profile = remote.profile_from({"name": name, "host": "127.0.0.1", "port": server.port, "user": USER, "direct_copy": name == "A"})
        connection = remote.connect(profile, PASSWORD, known)
        servers.append(server)
        paths.append(remote.make_path(connection.server, f"/home/{USER}"))
    yield servers, paths
    remote.disconnect_all()
    for server in servers:
        server.close()


def home(server) -> str:
    return os.path.join(server.root, "home", USER)


def test_a_server_that_cannot_copy_by_itself_is_copied_as_before(two_servers):
    (servers, (path_a, _path_b)) = two_servers
    os.makedirs(os.path.join(home(servers[0]), "otra"))
    with open(os.path.join(home(servers[0]), "a.txt"), "w") as handle:
        handle.write("contenido")
    for _ in range(2):  # la segunda vez ya no lo intenta
        result = remote_ops.transfer([remote.join(path_a, "a.txt")], remote.join(path_a, "otra"))
        assert result.ok and not result.notes
    assert remote.connection_for(path_a).copy_data is False
    assert sorted(os.listdir(os.path.join(home(servers[0]), "otra"))) == ["a (2).txt", "a.txt"]


# ---------------------------------------------------------------- de un servidor a otro
def test_a_direct_route_is_only_tried_when_the_profile_allows_it(two_servers):
    _servers, (path_a, path_b) = two_servers
    assert direct_copy.route_for(remote.join(path_a, "x"), path_b) is not None
    assert direct_copy.route_for(remote.join(path_b, "x"), path_a) is None  # el perfil de B no lo permite
    assert direct_copy.route_for(remote.join(path_a, "x"), remote.join(path_a, "y")) is None  # el mismo servidor: copy-data
    assert direct_copy.route_for("/tmp/x", path_b) is None


def test_scp_gets_only_the_key_this_computer_knows(two_servers):
    _servers, (path_a, path_b) = two_servers
    route = direct_copy.route_for(remote.join(path_a, "x"), path_b)
    route.known = "/tmp/.k"
    arguments = route.arguments("/home/a b.txt", "/home/c.part")
    assert arguments[arguments.index("--") + 1:] == ["/home/a b.txt", f"{USER}@127.0.0.1:/home/c.part"]
    for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "UserKnownHostsFile=/tmp/.k", "GlobalKnownHostsFile=/dev/null",
                   f"HostKeyAlias={route.alias}"):
        assert option in arguments
    assert "-s" in arguments  # por SFTP: la ruta del destino no la lee el intérprete de B
    route.target.profile = remote.profile_from({"name": "v6", "host": "::1", "user": USER})
    assert arguments_tail(route) == f"{USER}@[::1]:/d"


def arguments_tail(route):
    return route.arguments("/o", "/d")[-1]


class FakeRoute:
    """Lo que haría scp en A, pero desde aquí: escribe en el disco de B lo que hay en el de A."""

    def __init__(self, servers, fail=None):
        self.servers, self.fail = servers, fail
        self.sent = 0
        self.unavailable = None
        self.closed = False
        self.source = type("C", (), {"server": "A"})()
        self.target = type("C", (), {"server": "B"})()

    def send(self, source_inner, target_inner, on_wait):
        if self.fail:
            self.unavailable = self.fail
            raise direct_copy.Unavailable(self.fail)
        data = open(os.path.join(self.servers[0].root, source_inner.lstrip("/")), "rb").read()
        with open(os.path.join(self.servers[1].root, target_inner.lstrip("/")), "wb") as handle:
            handle.write(data[: len(data) // 2])
            handle.flush()
            on_wait()  # lo que se cuenta mientras tanto: lo que ya hay en B
            handle.write(data[len(data) // 2:])
        self.sent += 1

    def close(self):
        self.closed = True


@pytest.mark.parametrize("fail", [None, "Permission denied (publickey)"])
def test_between_servers_the_files_go_directly_or_as_before(two_servers, monkeypatch, fail):
    servers, (path_a, path_b) = two_servers
    big = os.urandom(direct_copy.MIN_SIZE * 2)
    with open(os.path.join(home(servers[0]), "grande.bin"), "wb") as handle:
        handle.write(big)
    with open(os.path.join(home(servers[0]), "pequeño.txt"), "w") as handle:
        handle.write("poca cosa")
    route = FakeRoute(servers, fail)
    monkeypatch.setattr(direct_copy, "route_for", lambda source, target: route)
    reports = []
    result = remote_ops.transfer([remote.join(path_a, "grande.bin"), remote.join(path_a, "pequeño.txt")], path_b,
                                 sink=ProgressSink(lambda done, total, name: reports.append(done)))
    assert result.ok and route.closed
    with open(os.path.join(home(servers[1]), "grande.bin"), "rb") as handle:
        assert handle.read() == big
    assert open(os.path.join(home(servers[1]), "pequeño.txt")).read() == "poca cosa"  # los pequeños, siempre por aquí
    if fail:
        assert route.sent == 0 and result.notes == [f"No se pudo copiar directamente de A a B: {fail}. Se copió pasando por este equipo"]
    else:
        assert route.sent == 1 and result.notes == ["1 archivos se copiaron directamente de A a B"]
        assert len(big) // 2 in reports  # el progreso, mirando lo que ya ha llegado a B
    assert not [name for name in os.listdir(home(servers[1])) if ".part" in name]


class Answer:
    """Un canal de órdenes que ya ha terminado."""

    def __init__(self, status=0, errors=b""):
        self.status, self.errors, self.stdin = status, errors, b""

    def sendall(self, data):
        self.stdin += data

    def shutdown_write(self):
        pass

    def recv_ready(self):
        return False

    def recv_stderr_ready(self):
        return bool(self.errors)

    def recv_stderr(self, size):
        data, self.errors = self.errors, b""
        return data

    def exit_status_ready(self):
        return True

    def recv_exit_status(self):
        return self.status

    def close(self):
        pass


def test_a_route_that_fails_is_not_tried_again_and_nothing_reaches_a_shell(two_servers, monkeypatch):
    _servers, (path_a, path_b) = two_servers
    route = direct_copy.route_for(remote.join(path_a, "x"), path_b)
    monkeypatch.setattr(direct_copy, "_local_agent_keys", lambda: 1)
    channels = []

    def exec_channel(command, forward_agent=False):
        channels.append((command, forward_agent))
        return Answer(1, b"scp: Connection refused\n") if len(channels) == 1 else pytest.fail("no se vuelve a intentar")

    route.source.exec_channel = exec_channel
    with pytest.raises(direct_copy.Unavailable):
        route.send("/home/$(touch x) a.bin", "/home/b.part", lambda: None)
    assert channels == [(direct_copy.COMMAND, True)]  # la orden es siempre la misma, con el agente reenviado
    assert route.unavailable == "scp: Connection refused"
    with pytest.raises(direct_copy.Unavailable):
        route.send("/home/a.bin", "/home/b.part", lambda: None)
    route.close()
    assert route.known is None


def test_without_keys_in_the_agent_it_is_not_tried(two_servers, monkeypatch):
    _servers, (path_a, path_b) = two_servers
    route = direct_copy.route_for(remote.join(path_a, "x"), path_b)
    monkeypatch.setattr(direct_copy, "_local_agent_keys", lambda: 0)
    route.source.exec_channel = lambda *args, **kwargs: pytest.fail("sin claves no se ejecuta nada")
    with pytest.raises(direct_copy.Unavailable, match="no tiene ninguna clave"):
        route.send("/a", "/b", lambda: None)


def test_the_profile_keeps_the_choice_and_ftp_never_has_it():
    profile = remote.profile_from({"name": "s", "host": "h", "user": "u", "direct_copy": True})
    assert profile.direct_copy and remote.profile_from(profile.to_dict()).direct_copy
    assert not remote.profile_from({"name": "s", "host": "h", "user": "u"}).direct_copy
    assert not remote.profile_from({"name": "f", "protocol": "ftp", "host": "h", "user": "u", "direct_copy": True}).direct_copy


@pytest.mark.skipif(shutil.which("scp") is None, reason="sin scp")
def test_this_computers_scp_understands_the_options_used():
    """Las opciones que se pasan a scp existen en el de OpenSSH de este equipo (el CI tiene uno reciente)."""
    found = subprocess.run(["scp", "-s", "-q", "-o", "BatchMode=yes", "-o", "HostKeyAlias=x", "-P", "1", "--", "/nada", "/nada2"],
                           capture_output=True, text=True, timeout=30)
    assert "unknown option" not in found.stderr.lower() and "illegal option" not in found.stderr.lower()


def test_the_reason_given_is_what_ssh_said():
    changed = (b"@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
               b"@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
               b"Host key verification failed.\nscp: Connection closed\nxargs: scp: exited with status 255; aborting\n")
    assert direct_copy._reason(changed) == "Host key verification failed"
    refused = b"yo@nas: Permission denied (publickey).\r\nscp: Connection closed\nxargs: scp: exited with status 255; aborting\n"
    assert direct_copy._reason(refused) == "yo@nas: Permission denied (publickey)"
    assert direct_copy._reason(b"") == ""
