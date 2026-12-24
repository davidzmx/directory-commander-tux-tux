"""Paneles remotos por SFTP, FTP y FTPS: las rutas, los perfiles, las contraseñas, las claves de los servidores y las conexiones. Sin Qt.

Una ruta remota es `sftp://usuario@servidor:puerto/carpeta` (o `ftp://`, `ftps://`). Con ella se sabe siempre a qué conexión pertenece, y ninguna
función de rutas locales la confunde con una carpeta del equipo: por eso no debe pasar nunca por `os.path.normpath`, que en Windows cambiaría sus barras.
El nombre de una conexión SFTP es `usuario@servidor:puerto`, como siempre; el de una FTP lleva delante su esquema, para no confundirla con la SFTP
del mismo servidor.
"""
from __future__ import annotations

import base64
import os
import posixpath
import shlex
import stat
import threading
import time
from dataclasses import dataclass

from .i18n import tr
from .archive import REMOTE_PREFIXES
from .listing import Entry
from .shells import POSIX, Shell

SCHEME = "sftp://"
DEFAULT_PORT = 22
PROTOCOLS = ("sftp", "ftp", "ftps", "webdav", "webdavs")
DEFAULT_PORTS = {"sftp": DEFAULT_PORT, "ftp": 21, "ftps": 21, "webdav": 80, "webdavs": 443}  # FTPS explícito: empieza como FTP y pide cifrar
WEBDAV_PROTOCOLS = ("webdav", "webdavs")  # webdavs, por HTTPS
KEYRING_SERVICE = "directory-commander-tux-tux-sftp"
CONNECT_TIMEOUT = 15
OPERATION_TIMEOUT = 20  # sin respuesta en este tiempo, la conexión se da por perdida: sin límite, un servidor colgado no soltaría nunca
KEEPALIVE_SECONDS = 15
AUTH_KINDS = ("password", "key", "agent")
SSH_SHELL = Shell("ssh", "SSH", [], POSIX)  # la terminal de un panel remoto: un intérprete en el servidor, por la misma conexión
PREVIEW_DEFAULT_MB = 20


# ------------------------------------------------------------------ rutas
def is_remote(path) -> bool:
    return isinstance(path, str) and path.startswith(REMOTE_PREFIXES)


def server_key(user: str, host: str, port: int = DEFAULT_PORT, protocol: str = "sftp") -> str:
    """El nombre de una conexión: también es el principio de sus rutas."""
    shown = f"[{host}]" if ":" in host else host
    return f"{'' if protocol == 'sftp' else protocol + '://'}{user}@{shown}:{port}"


def protocol_of(path_or_server: str) -> str:
    """sftp, ftp o ftps, de una ruta o de un nombre de conexión."""
    scheme, sep, _rest = path_or_server.partition("://")
    return scheme if sep and scheme in PROTOCOLS else "sftp"


def has_shell(path: str) -> bool:
    """Si en ese servidor se puede abrir una terminal: por FTP no."""
    return is_remote(path) and protocol_of(path) == "sftp"


def short_server(server: str) -> str:
    """Para mostrarlo: sin el puerto de siempre."""
    return server.removesuffix(f":{DEFAULT_PORTS[protocol_of(server)]}")


def _split(path: str) -> tuple[str, str]:
    protocol = protocol_of(path)
    rest = path.partition("://")[2]
    slash = rest.find("/")
    server, inner = (rest, "/") if slash < 0 else (rest[:slash], rest[slash:])
    if protocol != "sftp":
        server = f"{protocol}://{server}"
    inner = posixpath.normpath(inner)
    if inner.startswith("//"):
        inner = "/" + inner.lstrip("/")  # POSIX deja dos barras al principio: aquí no significan nada
    return server, inner


def server_of(path: str) -> str:
    """La conexión de esa ruta, o "" si es local."""
    return _split(path)[0] if is_remote(path) else ""


def inner_of(path: str) -> str:
    """La carpeta dentro del servidor."""
    return _split(path)[1]


def server_parts(server: str) -> tuple[str, str, int]:
    """(usuario, servidor, puerto) de un nombre de conexión."""
    rest = server.partition("://")[2] if "://" in server else server
    user, _at, rest = rest.rpartition("@")
    host, colon, port = rest.rpartition(":") if not rest.endswith("]") else (rest, "", "")
    if not colon or not port.isdigit():  # escrita a mano sin puerto
        host, port = rest, str(DEFAULT_PORTS[protocol_of(server)])
    return user, host.strip("[]"), int(port)


@dataclass
class Address:
    """Una dirección escrita a mano, como en otros programas: `ftp://servidor:3721/carpeta`, con o sin usuario, contraseña y puerto."""
    protocol: str
    user: str
    host: str
    port: int
    inner: str
    password: str | None = None

    @property
    def server(self) -> str:
        return server_key(self.user, self.host, self.port, self.protocol)


def parse_address(path: str, default_user: str = "") -> Address | None:
    """None si no es una dirección de servidor que se entienda. Sin usuario, en FTP se entra como anónimo, igual que haría un navegador;
    en SFTP, con `default_user`."""
    if not is_remote(path):
        return None
    protocol = protocol_of(path)
    rest = path.partition("://")[2]
    slash = rest.find("/")
    authority, inner = (rest, "/") if slash < 0 else (rest[:slash], rest[slash:])
    credentials, at, hostport = authority.rpartition("@")
    user, _colon, password = credentials.partition(":") if at else ("", "", "")
    if hostport.startswith("["):  # IPv6 entre corchetes
        host, _bracket, after = hostport[1:].partition("]")
        port_text = after[1:] if after.startswith(":") else ""
    else:
        host, _colon, port_text = hostport.partition(":")
    from urllib.parse import unquote
    user, password = unquote(user), unquote(password)
    try:
        port = int(port_text) if port_text else DEFAULT_PORTS[protocol]
    except ValueError:
        return None
    user = user or ("anonymous" if protocol != "sftp" else default_user)
    if not host or not user or not 0 < port < 65536 or any(ch.isspace() or ch in "/@" for ch in host):
        return None
    inner = posixpath.normpath("/" + unquote(inner).lstrip("/"))
    return Address(protocol, user, host, port, "/" if inner == "//" else inner, password or None)


def make_path(server: str, inner: str = "/") -> str:
    inner = posixpath.normpath("/" + inner.lstrip("/")) if inner else "/"
    return f"{'' if '://' in server else SCHEME}{server}{'/' + inner.lstrip('/')}"


def normalize(path: str) -> str:
    return make_path(*_split(path))


def join(path: str, name: str) -> str:
    server, inner = _split(path)
    return make_path(server, posixpath.join(inner, name))


def parent(path: str) -> str:
    """"" en la raíz del servidor."""
    server, inner = _split(path)
    return "" if inner == "/" else make_path(server, posixpath.dirname(inner))


def root(path: str) -> str:
    return make_path(server_of(path), "/")


def name_of(path: str) -> str:
    server, inner = _split(path)
    return posixpath.basename(inner) or server


def label(path: str) -> str:
    """Para el título de la ventana: el servidor sin el puerto de siempre, y la carpeta."""
    server, inner = _split(path)
    return f"{short_server(server)}:{inner}"


def crumbs(path: str) -> list[tuple[str, str]]:
    """Los tramos de la barra de ruta: el servidor y después cada carpeta."""
    server, inner = _split(path)
    result = [(short_server(server).partition("://")[2] or short_server(server), make_path(server, "/"))]
    current = "/"
    for part in inner.strip("/").split("/") if inner != "/" else ():
        current = posixpath.join(current, part)
        result.append((part, make_path(server, current)))
    return result


def is_inside(child: str, folder: str) -> bool:
    if server_of(child) != server_of(folder):
        return False
    inner, outer = inner_of(child), inner_of(folder)
    return inner == outer or inner.startswith(outer.rstrip("/") + "/")


# ------------------------------------------------------------------ perfiles
@dataclass
class Profile:
    """Lo que hace falta para conectar. La contraseña no va aquí: se guarda en el llavero del sistema."""
    name: str
    host: str
    port: int = DEFAULT_PORT
    user: str = ""
    auth: str = "password"
    key_file: str = ""
    folder: str = ""  # vacío: la carpeta personal en el servidor
    save_password: bool = True
    protocol: str = "sftp"
    verify_cert: bool = True  # FTPS: comprobar que el certificado es de confianza
    # SFTP: que este servidor envíe él mismo lo copiado a otro, con el agente SSH de este equipo reenviado mientras dura la copia.
    direct_copy: bool = False

    @property
    def server(self) -> str:
        return server_key(self.user, self.host, self.port, self.protocol)

    def to_dict(self) -> dict:
        return {"name": self.name, "protocol": self.protocol, "host": self.host, "port": self.port, "user": self.user, "auth": self.auth,
                "key_file": self.key_file, "folder": self.folder, "save_password": self.save_password, "verify_cert": self.verify_cert,
                "direct_copy": self.direct_copy}


def profile_from(raw) -> Profile | None:
    """Uno válido, o None. Puede venir editado a mano."""
    if not isinstance(raw, dict):
        return None
    name, host, user = (str(raw.get(key) or "").strip() for key in ("name", "host", "user"))
    protocol = raw.get("protocol") if raw.get("protocol") in PROTOCOLS else "sftp"
    user = user or ("anonymous" if protocol != "sftp" else "")  # en FTP, sin usuario se entra como anónimo
    port = raw.get("port", DEFAULT_PORTS[protocol])
    if not name or not host or not user or not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        return None
    if any(ch.isspace() or ch in "/@" for ch in host) or any(ch.isspace() or ch in "/@:" for ch in user):
        return None
    auth = raw.get("auth") if raw.get("auth") in AUTH_KINDS and protocol == "sftp" else "password"  # FTP solo sabe de contraseñas
    folder = str(raw.get("folder") or "").strip()
    return Profile(name, host, port, user, auth, str(raw.get("key_file") or "").strip() if protocol == "sftp" else "",
                   posixpath.normpath(folder) if folder else "", raw.get("save_password") is not False, protocol, raw.get("verify_cert") is not False,
                   raw.get("direct_copy") is True and protocol == "sftp")


def clean_profiles(raw) -> list[dict]:
    """Los válidos, sin nombres repetidos."""
    seen: set[str] = set()
    result = []
    for item in raw if isinstance(raw, list) else []:
        profile = profile_from(item)
        if profile is not None and profile.name.casefold() not in seen:
            seen.add(profile.name.casefold())
            result.append(profile.to_dict())
    return result


def find_profile(raw, name: str) -> Profile | None:
    return next((profile_from(item) for item in clean_profiles(raw) if item["name"].casefold() == name.casefold()), None)


# ------------------------------------------------------------------ contraseñas
def stored_password(server: str) -> str | None:
    """La guardada en el llavero del sistema. None si no hay, o si no hay llavero."""
    try:
        import keyring
        return keyring.get_password(KEYRING_SERVICE, server)
    except Exception:  # sin llavero, o bloqueado: se pregunta
        return None


def store_password(server: str, password: str) -> bool:
    """False si no hay un llavero donde guardarla: entonces solo se recuerda hasta cerrar el programa."""
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, server, password)
        return True
    except Exception:
        return False


def forget_password(server: str) -> None:
    try:
        import keyring
        keyring.delete_password(KEYRING_SERVICE, server)
    except Exception:
        pass


# ------------------------------------------------------------------ claves de los servidores
def known_hosts_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".ssh", "known_hosts")


def fingerprint(key) -> str:
    """Como la muestra ssh: SHA256 en base64, sin el relleno."""
    import hashlib
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def host_entry(host: str, port: int) -> str:
    return host if port == DEFAULT_PORT else f"[{host}]:{port}"


class UnknownHostKey(Exception):
    """El servidor no está en known_hosts: hay que preguntar si se confía en él."""

    def __init__(self, host: str, port: int, key) -> None:
        super().__init__(tr("Servidor desconocido: {host}", host=host_entry(host, port)))
        self.host, self.port, self.key = host, port, key
        self.key_type = key.get_name()
        self.fingerprint = fingerprint(key)


class ConnectionLost(OSError):
    """El servidor ha dejado de responder. Al leer otra carpeta se vuelve a conectar."""

    def __init__(self, server: str) -> None:
        super().__init__(tr("Se ha perdido la conexión con {server}", server=server))
        self.server = server


class AuthenticationNeeded(Exception):
    """Falta la contraseña, o la dada no vale."""

    def __init__(self, wrong: bool) -> None:
        super().__init__(tr("La contraseña no es correcta") if wrong else tr("Hace falta la contraseña"))
        self.wrong = wrong


def accept_host_key(host: str, port: int, key, path: str | None = None) -> None:
    """La añade al final de known_hosts, como haría ssh. No toca lo que ya había."""
    _append_known_hosts([f"{host_entry(host, port)} {key.get_name()} {key.get_base64()}"], path or known_hosts_path())


def _append_known_hosts(lines: list[str], path: str) -> None:
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder, mode=0o700, exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8") as handle:
        handle.writelines(line + "\n" for line in lines)
    if new and os.name != "nt":
        os.chmod(path, 0o600)


def _host_keys(path: str):
    import paramiko
    keys = paramiko.HostKeys()
    if os.path.isfile(path):
        try:
            keys.load(path)
        except (OSError, UnicodeError):
            pass
    return keys


def known_host_lines(servers, path: str | None = None) -> list[str]:
    """Las claves que se conocen de estos servidores, dados como (servidor, puerto), en líneas de known_hosts sin cifrar el nombre."""
    keys = _host_keys(path or known_hosts_path())
    lines: list[str] = []
    for host, port in dict.fromkeys(servers):
        entry = host_entry(host, port)
        for kind, key in (keys.lookup(entry) or {}).items():
            lines.append(f"{entry} {kind} {key.get_base64()}")
    return lines


def add_known_hosts(lines, path: str | None = None) -> tuple[int, list[str]]:
    """Añade las que falten. Si ya hay otra clave del mismo tipo para ese servidor, se deja la que había:
    puede que el servidor la haya cambiado, o que el archivo no sea de fiar. Devuelve (añadidas, servidores en conflicto)."""
    from paramiko.hostkeys import HostKeyEntry
    path = path or known_hosts_path()
    keys = _host_keys(path)
    added: list[str] = []
    conflicts: list[str] = []
    for line in lines:
        try:
            entry = HostKeyEntry.from_line(line) if isinstance(line, str) and "\n" not in line else None
        except Exception:  # una clave que no se entiende
            entry = None
        if entry is None or entry.key is None or len(entry.hostnames) != 1 or entry.hostnames[0].startswith("|"):
            continue
        name, kind = entry.hostnames[0], entry.key.get_name()
        known = (keys.lookup(name) or {}).get(kind)
        if known is not None:
            if known.asbytes() != entry.key.asbytes() and name not in conflicts:
                conflicts.append(name)
            continue
        keys.add(name, kind, entry.key)
        added.append(f"{name} {kind} {entry.key.get_base64()}")
    if added:
        _append_known_hosts(added, path)
    return len(added), conflicts


def _reject_unknown():
    import paramiko

    class _Reject(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            host, port = hostname, DEFAULT_PORT
            if hostname.startswith("[") and "]:" in hostname:
                host, port = hostname[1:].split("]:", 1)[0], int(hostname.rsplit(":", 1)[1])
            raise UnknownHostKey(host, port, key)

    return _Reject()


# ------------------------------------------------------------------ conexiones
class Connection:
    """Una sesión SSH con su canal SFTP para listar. Las copias abren su propio canal: así no esperan a que acabe un listado."""

    def __init__(self, profile: Profile, password: str | None = None, known_hosts: str | None = None) -> None:
        self.profile = profile
        self.password = password
        self.known_hosts = known_hosts or known_hosts_path()
        self.lock = threading.RLock()
        self.client = None
        self.sftp = None
        self.home = "/"

    @property
    def server(self) -> str:
        return self.profile.server

    def open(self) -> None:
        import paramiko
        client = paramiko.SSHClient()
        if os.path.exists(self.known_hosts):
            try:
                client.load_host_keys(self.known_hosts)
            except (OSError, ValueError, paramiko.SSHException) as exc:
                raise OSError(tr("No se pudo leer {path}: {exc}", path=self.known_hosts, exc=exc)) from exc
        client.set_missing_host_key_policy(_reject_unknown())  # nunca se añade solo: lo aceptado lo escribe accept_host_key
        profile = self.profile
        key_file = os.path.expanduser(profile.key_file) if profile.auth == "key" and profile.key_file else None
        try:
            client.connect(profile.host, profile.port, profile.user, password=self.password or None, key_filename=key_file,
                           passphrase=self.password or None if key_file else None,
                           allow_agent=profile.auth != "password", look_for_keys=profile.auth != "password",
                           timeout=CONNECT_TIMEOUT, banner_timeout=CONNECT_TIMEOUT, auth_timeout=CONNECT_TIMEOUT)
        except paramiko.BadHostKeyException as exc:
            client.close()
            raise OSError(tr("¡La clave del servidor {host} ha cambiado! Puede que alguien se esté haciendo pasar por él. "
                             "No se conecta. Si sabes por qué ha cambiado, quita la antigua de {path}.",
                             host=host_entry(profile.host, profile.port), path=self.known_hosts)) from exc
        except paramiko.AuthenticationException as exc:
            client.close()
            raise AuthenticationNeeded(bool(self.password)) from exc
        except UnknownHostKey:
            client.close()
            raise
        except (paramiko.SSHException, EOFError) as exc:
            client.close()
            if "authentication methods" in str(exc):  # sin contraseña ni claves que probar
                raise AuthenticationNeeded(False) from exc
            raise OSError(tr("No se pudo conectar con {host}: {exc}", host=profile.host, exc=exc)) from exc
        client.get_transport().set_keepalive(KEEPALIVE_SECONDS)
        try:
            sftp = _with_timeout(client.open_sftp())
            home = sftp.normalize(".")
        except (OSError, paramiko.SSHException) as exc:
            client.close()
            raise OSError(tr("El servidor no ofrece SFTP: {exc}", exc=exc)) from exc
        self.client, self.sftp, self.home = client, sftp, home

    @property
    def alive(self) -> bool:
        transport = self.client.get_transport() if self.client is not None else None
        return transport is not None and transport.is_active()

    def ensure(self) -> None:
        """Si se cortó, se vuelve a conectar con lo mismo: la clave del servidor ya se aceptó."""
        if not self.alive:
            self.close()
            self.open()

    def new_sftp(self):
        """Un canal SFTP propio para una operación larga."""
        with self.lock:
            self.ensure()
            return _with_timeout(self.client.open_sftp())

    def run(self, operation):
        """`operation(sftp)` con el canal de listar. Si el servidor no responde, la conexión se cierra y se avisa: así nadie se queda esperándola."""
        with self.lock:
            self.ensure()
            try:
                return operation(self.sftp)
            except (TimeoutError, EOFError) as exc:
                self.close()
                raise ConnectionLost(self.server) from exc
            except OSError:
                if not self.alive:
                    self.close()
                    raise ConnectionLost(self.server) from None
                raise
            except Exception as exc:  # paramiko avisa de un canal cerrado con su propia excepción
                self.close()
                raise ConnectionLost(self.server) from exc

    def exec_channel(self, command: str, forward_agent: bool = False):
        """Una orden en el servidor, en su propio canal, sin terminal. Quien la usa lee sus salidas y cierra el canal. Con `forward_agent`,
        la orden puede usar el agente SSH de este equipo, sin recibir las claves, hasta que se cierra el canal."""
        with self.lock:
            self.ensure()
            channel = self.client.get_transport().open_session(timeout=OPERATION_TIMEOUT)
        try:
            channel.settimeout(OPERATION_TIMEOUT)
            if forward_agent:
                import paramiko.agent
                channel.agent_handler = paramiko.agent.AgentRequestHandler(channel)  # se cierra con el canal
            channel.exec_command(command)
        except BaseException:
            channel.close()
            raise
        return channel

    def start_path(self) -> str:
        return make_path(self.server, self.profile.folder or self.home)

    def close(self) -> None:
        client, self.client, self.sftp = self.client, None, None
        if client is not None:
            # Con el servidor colgado, cerrar puede esperar: que no lo haga quien la cierra.
            threading.Thread(target=client.close, daemon=True).start()


class FtpConnection(Connection):
    """Lo mismo por FTP o FTPS. Su «canal» es una conexión de control con el servidor; una copia abre la suya propia."""

    def _client(self):
        from . import ftp
        profile = self.profile
        try:
            return ftp.FtpClient(profile.host, profile.port, profile.user, self.password, profile.protocol == "ftps", profile.verify_cert,
                                 OPERATION_TIMEOUT)
        except ftp.LoginFailed as exc:
            raise AuthenticationNeeded(exc.wrong) from exc

    def open(self) -> None:
        client = self._client()
        try:
            home = client.normalize(".")
        except (OSError, EOFError) as exc:
            client.close()
            raise OSError(tr("No se pudo conectar con {host}: {exc}", host=self.profile.host, exc=exc)) from exc
        self.sftp, self.home = client, home

    @property
    def alive(self) -> bool:
        return self.sftp is not None and self.sftp.connected

    def ensure(self) -> None:
        """Además de reconectar si se cortó: los servidores FTP cierran las conexiones calladas sin avisar, así que una que lleva rato
        sin usarse se prueba antes."""
        from . import ftp
        if self.alive and time.monotonic() - self.sftp.last_used > ftp.IDLE_CHECK_SECONDS and not self.sftp.noop():
            self.close()
        super().ensure()

    def new_sftp(self):
        return self._client()

    def exec_channel(self, command: str, forward_agent: bool = False):
        raise OSError(tr("Un servidor FTP no ejecuta órdenes"))

    def close(self) -> None:
        client, self.sftp = self.sftp, None
        if client is not None:
            threading.Thread(target=client.close, daemon=True).start()


class DavConnection(FtpConnection):
    """Lo mismo por WebDAV. HTTP no tiene sesión: la «conexión» es la del cliente, que se vuelve a abrir sola si el servidor la cierra."""

    def _client(self):
        from . import webdav
        profile = self.profile
        return webdav.DavClient(profile.host, profile.port, profile.user, self.password, profile.protocol == "webdavs", profile.verify_cert,
                                OPERATION_TIMEOUT)

    def open(self) -> None:
        from . import webdav
        client = self._client()
        home = self.profile.folder or "/"
        try:
            client.lstat(home)  # comprueba la contraseña y que es un servidor WebDAV
        except webdav.AuthRequired as exc:
            client.close()
            raise AuthenticationNeeded(exc.wrong) from exc
        except (OSError, EOFError) as exc:
            client.close()
            raise OSError(tr("No se pudo conectar con {host}: {exc}", host=self.profile.host, exc=exc)) from exc
        self.sftp, self.home = client, home

    def ensure(self) -> None:
        Connection.ensure(self)

    def exec_channel(self, command: str, forward_agent: bool = False):
        raise OSError(tr("Un servidor WebDAV no ejecuta órdenes"))


def _connection(profile: Profile, password: str | None, known_hosts: str | None) -> Connection:
    kind = Connection if profile.protocol == "sftp" else DavConnection if profile.protocol in WEBDAV_PROTOCOLS else FtpConnection
    return kind(profile, password, known_hosts)


def _with_timeout(sftp):
    sftp.get_channel().settimeout(OPERATION_TIMEOUT)
    return sftp


_connections: dict[str, Connection] = {}
_connections_lock = threading.Lock()


def connect(profile: Profile, password: str | None = None, known_hosts: str | None = None) -> Connection:
    """Abre una conexión y la deja disponible para sus rutas. Da UnknownHostKey, AuthenticationNeeded u OSError."""
    connection = _connection(profile, password, known_hosts)
    connection.open()
    with _connections_lock:
        previous = _connections.pop(profile.server, None)
        _connections[profile.server] = connection
    if previous is not None:
        previous.close()
    return connection


def connection_for(path: str) -> Connection:
    server = server_of(path)
    with _connections_lock:
        found = _connections.get(server)
    if found is None:
        raise OSError(tr("No hay conexión con {server}: conecta desde su perfil", server=server))
    return found


def is_connected(server: str) -> bool:
    with _connections_lock:
        return server in _connections


def is_alive(server: str) -> bool:
    """Conectada y con la sesión en marcha. Una que se cortó sigue en la lista hasta que se vuelve a conectar o se cierra."""
    with _connections_lock:
        found = _connections.get(server)
    return found is not None and found.alive


def active_servers() -> list[str]:
    with _connections_lock:
        return sorted(_connections)


def probe(profile: Profile, password: str | None = None, known_hosts: str | None = None) -> str:
    """Prueba los datos de un perfil: conecta y se desconecta, sin dejar la conexión abierta. Devuelve la carpeta personal en el servidor.
    Da los mismos errores que `connect`."""
    connection = _connection(profile, password, known_hosts)
    connection.open()
    connection.close()
    return connection.home


def disconnect(server: str) -> None:
    with _connections_lock:
        found = _connections.pop(server, None)
    if found is not None:
        found.close()


def disconnect_all() -> None:
    with _connections_lock:
        found = list(_connections.values())
        _connections.clear()
    for connection in found:
        connection.close()


# ------------------------------------------------------------------ lectura
def _attrs_is_dir(sftp, inner: str, attrs) -> tuple[bool, bool]:
    """(es carpeta, es enlace). Un enlace se sigue para saber si lleva a una carpeta."""
    mode = attrs.st_mode or 0
    if stat.S_ISLNK(mode):
        try:
            return stat.S_ISDIR(sftp.stat(inner).st_mode or 0), True
        except OSError:
            return False, True
    return stat.S_ISDIR(mode), False


def _entry(sftp, folder: str, attrs) -> Entry:
    path = join(folder, attrs.filename)
    is_dir, is_link = _attrs_is_dir(sftp, inner_of(path), attrs)
    return Entry(attrs.filename, path, is_dir, 0 if is_dir else attrs.st_size or 0, float(attrs.st_mtime or 0), is_link,
                 stat.filemode(attrs.st_mode or 0)[1:], attrs.filename.startswith("."))


def list_remote(path: str, show_hidden: bool = False) -> list[Entry]:
    entries = connection_for(path).run(lambda sftp: [_entry(sftp, path, attrs) for attrs in sftp.listdir_attr(inner_of(path))])
    return [entry for entry in entries if show_hidden or not entry.hidden]


def stat_entry(path: str) -> Entry:
    def read(sftp) -> Entry:
        attrs = sftp.lstat(inner_of(path))
        attrs.filename = name_of(path)
        return _entry(sftp, parent(path) or root(path), attrs)

    return connection_for(path).run(read)


def exists(path: str) -> bool:
    try:
        stat_entry(path)
        return True
    except OSError:
        return False


CHANNEL_POLL_SECONDS = 0.02


def run_channel(channel, on_output, on_errors, is_cancelled, connection, stdin: bytes = b"", seconds: float | None = None,
                on_wait=None) -> int | None:
    """Envía `stdin`, lee las dos salidas a la vez y espera a que termine. None si se canceló o pasó el tiempo. Lee las dos a la vez porque
    si una se llena, el servidor deja de enviar la otra y nadie terminaría. `on_wait()`: mientras no llega nada; puede lanzar una excepción
    para parar."""
    if stdin:
        channel.sendall(stdin)
    channel.shutdown_write()
    deadline = None if seconds is None else time.monotonic() + seconds
    while True:
        if (is_cancelled and is_cancelled()) or (deadline is not None and time.monotonic() > deadline):
            return None
        busy = False
        if channel.recv_ready():
            on_output(channel.recv(65536))
            busy = True
        if channel.recv_stderr_ready():
            on_errors(channel.recv_stderr(65536))
            busy = True
        if not busy:
            if channel.exit_status_ready():
                return channel.recv_exit_status()
            if not connection.alive:
                raise ConnectionLost(connection.server)
            if on_wait is not None:
                on_wait()
            time.sleep(CHANNEL_POLL_SECONDS)


COPY_DATA_STEP = 16 * 1024 ** 2


class CopyUnsupported(OSError):
    """El servidor no sabe copiar por sí mismo: se copia leyendo y escribiendo desde este equipo."""


def copy_data(sftp, source: str, target: str, on_step) -> None:
    """Copia `source` en `target` dentro del servidor, con la extensión «copy-data» del sftp-server de OpenSSH: no pasa nada por la red.
    Va por trozos para poder contar y cancelar: `on_step(bytes copiados hasta ahora)` puede lanzar una excepción para parar."""
    if not hasattr(sftp, "_request"):
        raise CopyUnsupported(tr("Este servidor no copia por sí mismo"))
    from paramiko.sftp import CMD_EXTENDED, int64

    with sftp.open(source, "rb") as fin, sftp.open(target, "wb") as fout:
        offset = 0
        while True:
            try:
                sftp._request(CMD_EXTENDED, "copy-data", fin.handle, int64(offset), int64(COPY_DATA_STEP), fout.handle, int64(offset))
            except EOFError:
                return  # el último trozo era más corto: ya está todo
            except OSError as exc:
                # paramiko no da el código: «Operation unsupported» es el texto del de OpenSSH, y de casi todos.
                if offset == 0 and exc.errno is None and "support" in str(exc).lower():
                    raise CopyUnsupported(str(exc)) from exc
                raise
            offset += COPY_DATA_STEP
            on_step(offset)


def read_bytes(path: str, limit: int) -> bytes:
    """El principio de un archivo, para una miniatura."""
    connection = connection_for(path)
    sftp = connection.new_sftp()
    try:
        with sftp.open(inner_of(path), "rb") as handle:
            return handle.read(limit)
    finally:
        sftp.close()


def _once_more_if_dropped(path: str, transfer) -> None:
    """`transfer(connection)`, y otra vez si la conexión se cayó a mitad: un servidor que corta una conexión callada (o un corte de la red)
    no debe hacer fallar una copia que, con una conexión nueva, sale bien. Si la conexión sigue viva, el error es de verdad y no se repite."""
    connection = connection_for(path)
    try:
        transfer(connection)
    except (OSError, EOFError, ConnectionError) as exc:
        if isinstance(exc, (FileNotFoundError, PermissionError, FileExistsError)) or connection.alive:
            raise
        with connection.lock:
            connection.ensure()
        transfer(connection)
    except Exception as exc:  # paramiko avisa de un canal o una conexión cerrados con su propia excepción
        if connection.alive or exc.__class__.__module__.split(".")[0] != "paramiko":
            raise
        with connection.lock:
            connection.ensure()
        transfer(connection)


def download(path: str, local: str, progress=None) -> None:
    """Lo descarga entero en `local`. `progress(hechos, total)` puede lanzar una excepción para cancelar."""
    def transfer(connection) -> None:
        sftp = connection.new_sftp()
        try:
            sftp.get(inner_of(path), local, callback=progress)
        finally:
            sftp.close()

    _once_more_if_dropped(path, transfer)


def upload(local: str, path: str) -> None:
    """Sube un archivo y sustituye al que haya. Se escribe aparte y se cambia de nombre al final: si se corta, el anterior sigue."""
    _once_more_if_dropped(path, lambda connection: _upload_with(connection, local, path))


def _upload_with(connection, local: str, path: str) -> None:
    sftp = connection.new_sftp()
    inner = inner_of(path)
    partial = inner + ".detuxpart"
    try:
        sftp.put(local, partial)
        _replace(sftp, partial, inner)
    except BaseException:
        try:
            sftp.remove(partial)
        except Exception:  # con la conexión caída, también falla esto: el error que cuenta es el de la subida
            pass
        raise
    finally:
        sftp.close()


def _replace(sftp, source: str, target: str) -> None:
    """SFTP no deja renombrar encima de otro archivo; OpenSSH sí, con su extensión."""
    try:
        sftp.posix_rename(source, target)
    except OSError:
        try:
            sftp.remove(target)
        except OSError:
            pass
        sftp.rename(source, target)


# ------------------------------------------------------------------ la terminal
def cd_line(path: str) -> str | None:
    """Lo que se escribe para ir a esa carpeta. Con un espacio delante, bash y zsh no lo guardan en el historial si así se configura.
    None si el nombre no se puede escribir sin riesgo."""
    inner = inner_of(path)
    return f" cd {shlex.quote(inner)}\r" if inner.isprintable() else None


class RemoteShellSession:
    """Un intérprete en el servidor, por la misma conexión del panel. Ofrece lo mismo que PtySession a la terminal.
    Se abre en segundo plano: con el servidor lento o colgado, la ventana no espera. Lo escrito mientras tanto se envía al abrirse."""

    def __init__(self, argv, cwd: str, cols: int, rows: int, on_data, on_exit, env=None) -> None:
        if not has_shell(cwd):
            raise OSError(tr("Un servidor WebDAV no tiene terminal") if protocol_of(cwd) in WEBDAV_PROTOCOLS else tr("Un servidor FTP no tiene terminal"))
        self.connection = connection_for(cwd)  # sin conexión, se avisa ya: la terminal lo muestra
        self.channel = None
        self._on_data, self._on_exit = on_data, on_exit
        self._closed = False
        self._size = (cols, rows)
        self._pending: list[bytes] = []
        self._lock = threading.Lock()
        threading.Thread(target=self._run, args=(cwd,), daemon=True).start()

    def _open(self, cwd: str):
        connection = self.connection
        with connection.lock:
            connection.ensure()
            channel = connection.client.get_transport().open_session(timeout=OPERATION_TIMEOUT)
        cols, rows = self._size
        channel.get_pty(term="xterm-256color", width=cols, height=rows)
        channel.invoke_shell()
        line = cd_line(cwd)
        if line and inner_of(cwd) != connection.home:
            channel.sendall(line.encode())
        return channel

    def _run(self, cwd: str) -> None:
        try:
            channel = self._open(cwd)
        except Exception as exc:
            if not self._closed:
                self._on_data(("\r\n" + tr("El servidor no abrió una terminal: {exc}", exc=exc) + "\r\n").encode())
            return
        with self._lock:
            self.channel = channel
            pending, self._pending = self._pending, []
        if self._closed:
            channel.close()
            return
        for data in pending:
            self.write(data)
        try:
            while True:
                data = channel.recv(32768)
                if not data:
                    break
                self._on_data(data)
        except Exception:
            pass
        if not self._closed:
            self._on_exit()

    def write(self, data: bytes) -> None:
        with self._lock:
            if self.channel is None:
                self._pending.append(data)
                return
        try:
            self.channel.sendall(data)
        except Exception:
            pass  # la conexión se ha cortado: lo dirá el hilo de lectura

    def resize(self, cols: int, rows: int) -> None:
        self._size = (cols, rows)
        try:
            if self.channel is not None:
                self.channel.resize_pty(width=cols, height=rows)
        except Exception:
            pass

    def shell_is_idle(self) -> bool:
        return True  # desde aquí no se ve si hay un programa en marcha: manda lo que muestre el indicador

    def current_directory(self):
        return None

    def close(self) -> None:
        self._closed = True
        if self.channel is not None:
            self.channel.close()
