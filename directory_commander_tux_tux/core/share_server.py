"""Compartir una carpeta en la red por SFTP, FTP o WebDAV (share_webdav), mientras el programa está abierto. Sin Qt, para poder probarlo sin interfaz.

Lo que protege a quien comparte:
- Solo se ve la carpeta: toda ruta se resuelve, también los enlaces, y se rechaza la que sale de ella.
- Solo la red local: se cortan las conexiones que vienen de direcciones que no son privadas.
- La contraseña se genera al azar y se compara en tiempo constante. Cada fallo hace esperar, y tras MAX_FAILURES la dirección
  queda bloqueada BAN_SECONDS.
- De serie, solo lectura. El acceso anónimo (FTP y WebDAV) es siempre de solo lectura.
- De serie, los archivos ocultos no aparecen en las listas (sí se abren si se conoce su ruta, como en cualquier carpeta).
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import itertools
import logging
import os
import posixpath
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Callable

from .config import config_dir

PROTOCOLS = ("sftp", "ftp", "webdav")
DEFAULT_PORTS = {"sftp": 2222, "ftp": 2121, "webdav": 8080}
ANONYMOUS_PROTOCOLS = ("ftp", "webdav")  # los que admiten entrar sin contraseña, solo para leer
DEFAULT_USER = "invitado"
PASSIVE_PORTS = 20  # FTP: las conexiones de datos usan los puertos que siguen al de la conexión
MAX_CLIENTS = 8
MAX_FAILURES = 5
BAN_SECONDS = 300
FAILURE_DELAY = 2.0
LOGIN_SECONDS = 60  # SFTP: quien se conecta y no entra en este tiempo, fuera
PASSWORD_LENGTH = 12
_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O, 1/l/I: se dicta o se copia a mano en el móvil
_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")  # direcciones de Tailscale y redes de operador: no cuentan como privadas en Python

# Lo que avisa el servidor (Share.on_event): tipo, cliente y detalle.
CONNECTED, DISCONNECTED, LOGIN, LOGIN_FAILED, REFUSED, SENT, RECEIVED = (
    "connected", "disconnected", "login", "login_failed", "refused", "sent", "received")


def generate_password(length: int = PASSWORD_LENGTH) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def ftp_available() -> bool:
    import importlib.util
    return importlib.util.find_spec("pyftpdlib") is not None


def is_local_address(address: str) -> bool:
    """Una dirección de la red de casa, del propio equipo o de una VPN como Tailscale."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local or (ip.version == 4 and ip in _TAILSCALE)


_VIRTUAL_PREFIXES = ("docker", "br-", "veth", "virbr", "vmnet", "vboxnet", "lxcbr", "lxdbr", "cni", "flannel", "podman", "vethernet")
_VIRTUAL_WORDS = ("vmware", "virtualbox", "hyper-v", "wsl", "docker")


def is_virtual_interface(name: str) -> bool:
    """Las redes de máquinas virtuales y contenedores: desde ahí no se conecta el móvil, y solo confundirían en la lista."""
    name = name.casefold()
    return name.startswith(_VIRTUAL_PREFIXES) or any(word in name for word in _VIRTUAL_WORDS)


def hidden(name: str, st: os.stat_result) -> bool:
    """Oculto como en las listas del programa: en Windows, por su atributo; en los demás, si empieza por punto."""
    if sys.platform == "win32":
        import stat as stat_module
        return bool(getattr(st, "st_file_attributes", 0) & stat_module.FILE_ATTRIBUTE_HIDDEN)
    return name.startswith(".")


def visible(folder: str, name: str, show_hidden: bool) -> bool:
    if show_hidden:
        return True
    try:
        return not hidden(name, os.lstat(os.path.join(folder, name)))
    except OSError:
        return True


def inside(root: str, path: str) -> bool:
    """`path`, con sus enlaces resueltos, está dentro de `root` o es `root`."""
    root = os.path.normcase(os.path.realpath(root))
    path = os.path.normcase(os.path.realpath(path))
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def port_free(port: int, host: str = "0.0.0.0") -> bool:
    with socket.socket() as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def free_port(preferred: int, host: str = "0.0.0.0") -> int:
    """El puerto pedido o, si está ocupado, el siguiente libre."""
    for port in range(preferred, min(preferred + 500, 65535)):
        if port_free(port, host):
            return port
    return preferred


_WINDOWS_DEVICES = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))}


def safe_name(part: str, windows: bool = os.name == "nt") -> bool:
    """Un trozo de ruta que llega de la red. En Windows, «\\» y «:» cambiarían de carpeta o de unidad (C:), o abrirían otro flujo
    del archivo, y CON, NUL o COM1 son dispositivos: se rechazan antes de mirar el disco."""
    if not windows:
        return True
    return "\\" not in part and ":" not in part and part.split(".", 1)[0].strip().casefold() not in _WINDOWS_DEVICES


def port_range(protocol: str, port: int) -> tuple[int, int]:
    """Los puertos que hay que dejar abiertos: en FTP, también los de las conexiones de datos."""
    return (port, port + PASSIVE_PORTS) if protocol == "ftp" else (port, port)


def _service_active(name: str) -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", name], timeout=3).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def firewall_hint(protocol: str, port: int) -> str:
    """En Linux, la orden para abrir los puertos si hay un cortafuegos activo; "" si no lo hay. El programa no la ejecuta."""
    if sys.platform != "linux":
        return ""
    first, last = port_range(protocol, port)
    if _service_active("ufw"):
        return f"sudo ufw allow {first}/tcp" if first == last else f"sudo ufw allow {first}:{last}/tcp"
    if _service_active("firewalld"):
        return f"sudo firewall-cmd --add-port={first}/tcp" if first == last else f"sudo firewall-cmd --add-port={first}-{last}/tcp"
    return ""


_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def mdns_name() -> str:
    """El nombre de este equipo en la red local, «equipo.local», o "" si no se anuncia. Con él, la dirección que guarda el móvil sigue
    valiendo aunque cambie la IP. En Linux lo anuncia Avahi: se comprueba que está en marcha y que responde por ese nombre (si había otro
    equipo con el mismo, Avahi usa otro y este ya no respondería). Windows y macOS lo anuncian solos."""
    name = socket.gethostname().split(".", 1)[0].strip().casefold()
    if not _HOST_LABEL.fullmatch(name):
        return ""
    if sys.platform == "linux":
        if not shutil.which("avahi-resolve") or not _service_active("avahi-daemon"):
            return ""
        try:
            answer = subprocess.run(["avahi-resolve", "-4", "-n", f"{name}.local"], capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return ""
        if answer.returncode != 0 or not answer.stdout.strip():
            return ""
    return f"{name}.local"


def mdns_hint() -> str:
    """Qué hace falta para que el equipo se anuncie por su nombre, si no lo hace."""
    return "sudo apt install avahi-daemon" if sys.platform == "linux" else ""


class Guard:
    """Cuenta los fallos de contraseña por dirección. Tras MAX_FAILURES, la dirección no puede volver a intentarlo en BAN_SECONDS."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, address: str) -> list[float]:
        now = self._clock()
        recent = [when for when in self._failures.pop(address, []) if now - when < BAN_SECONDS]
        if recent:  # sin fallos recientes no se guarda nada: tantas direcciones como se quiera no llenan la memoria
            self._failures[address] = recent
        return recent

    def banned(self, address: str) -> bool:
        with self._lock:
            return len(self._recent(address)) >= MAX_FAILURES

    def failed(self, address: str) -> None:
        with self._lock:
            self._failures[address] = self._recent(address) + [self._clock()]

    def succeeded(self, address: str) -> None:
        with self._lock:
            self._failures.pop(address, None)


@dataclass
class ShareSettings:
    folder: str
    protocol: str = "sftp"
    port: int = DEFAULT_PORTS["sftp"]
    user: str = DEFAULT_USER
    password: str = ""
    writable: bool = False
    anonymous: bool = False  # FTP y WebDAV; siempre de solo lectura
    host: str = "0.0.0.0"
    local_only: bool = True
    show_hidden: bool = False


PROFILES_KEY = "share_profiles"
PASSWORD_PREFIX = "compartir:"  # en el llavero, junto a las de los servidores: «compartir:nombre del perfil»


@dataclass
class ShareProfile:
    """Cómo compartir, para no elegirlo cada vez. La contraseña no va aquí: va al llavero del sistema."""
    name: str
    protocol: str = "sftp"
    port: int = DEFAULT_PORTS["sftp"]
    user: str = DEFAULT_USER
    writable: bool = False
    anonymous: bool = False
    show_hidden: bool = False

    @property
    def password_key(self) -> str:
        return PASSWORD_PREFIX + self.name

    def settings(self, folder: str, password: str) -> ShareSettings:
        return ShareSettings(folder, self.protocol, self.port, self.user, password, writable=self.writable,
                             anonymous=self.anonymous and self.protocol in ANONYMOUS_PROTOCOLS, show_hidden=self.show_hidden)

    def to_dict(self) -> dict:
        return {"name": self.name, "protocol": self.protocol, "port": self.port, "user": self.user,
                "writable": self.writable, "anonymous": self.anonymous, "show_hidden": self.show_hidden}


def profiles_from(raw) -> list[ShareProfile]:
    """Los perfiles guardados. Lo que no es válido se descarta, y un nombre repetido solo cuenta la primera vez."""
    result: list[ShareProfile] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or name.strip().casefold() in seen:
            continue
        protocol = item.get("protocol") if item.get("protocol") in PROTOCOLS else "sftp"
        port = item.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535 - PASSIVE_PORTS:
            port = DEFAULT_PORTS[protocol]
        user = item.get("user") if isinstance(item.get("user"), str) and item.get("user").strip() else DEFAULT_USER
        seen.add(name.strip().casefold())
        result.append(ShareProfile(name.strip(), protocol, port, user.strip(), item.get("writable") is True,
                                   item.get("anonymous") is True and protocol in ANONYMOUS_PROTOCOLS, item.get("show_hidden") is True))
    return result


def find_profile(raw, name: str) -> ShareProfile | None:
    return next((profile for profile in profiles_from(raw) if profile.name.casefold() == name.strip().casefold()), None)


@dataclass
class Client:
    id: int
    address: str
    since: float = field(default_factory=time.time)
    user: str = ""
    activity: str = ""  # el archivo que se está transfiriendo, como lo ve el cliente
    upload: bool = False
    transferred: int = 0
    total: int = 0  # tamaño del archivo que se descarga; al subir no se sabe
    _close: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    _bytes: Callable[[], int] | None = field(default=None, repr=False, compare=False)


class Share:
    """Una carpeta compartida. `on_event(share, kind, client, detail)` se llama desde los hilos del servidor."""

    _ids = itertools.count(1)

    def __init__(self, settings: ShareSettings, on_event: Callable | None = None) -> None:
        self.settings = settings
        self.on_event = on_event
        self.guard = Guard()
        self.root = os.path.realpath(settings.folder)
        self.running = False
        self.started = 0.0
        self._clients: dict[int, Client] = {}
        self._lock = threading.Lock()

    @property
    def fingerprint(self) -> str:
        return ""

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def clients(self) -> list[Client]:
        with self._lock:
            result = []
            for client in self._clients.values():
                copy = replace(client)
                if client._bytes is not None and client.activity:
                    try:
                        copy.transferred = client._bytes()
                    except Exception:  # la conexión de datos se está cerrando
                        pass
                result.append(copy)
        return sorted(result, key=lambda c: c.id)

    def kick(self, client_id: int) -> None:
        with self._lock:
            client = self._clients.get(client_id)
        if client is not None and client._close is not None:
            client._close()

    # Para las subclases
    def _event(self, kind: str, client: Client | None, detail: str = "") -> None:
        if self.on_event is not None:
            try:
                self.on_event(self, kind, client, detail)
            except Exception:  # un fallo de quien escucha no tira el servidor
                logging.getLogger(__name__).exception("share event")

    def _refusal(self, address: str) -> str:
        """Por qué no se admite una conexión, o ""."""
        if self.settings.local_only and not is_local_address(address):
            return "not_local"
        if self.guard.banned(address):
            return "banned"
        with self._lock:
            if len(self._clients) >= MAX_CLIENTS:
                return "too_many"
        return ""

    def _add_client(self, address: str) -> Client:
        client = Client(next(self._ids), address)
        with self._lock:
            self._clients[client.id] = client
        self._event(CONNECTED, client)
        return client

    def _remove_client(self, client: Client) -> None:
        with self._lock:
            known = self._clients.pop(client.id, None)
        if known is not None:
            self._event(DISCONNECTED, client)

    def _check_login(self, client: Client, user: str, password: str) -> bool:
        ok = secrets.compare_digest(user.encode(), self.settings.user.encode())
        ok &= secrets.compare_digest(password.encode(), self.settings.password.encode())  # las dos comparaciones, siempre
        self._logged(client, user, ok and bool(self.settings.password))
        return ok and bool(self.settings.password)

    def _logged(self, client: Client, user: str, ok: bool) -> None:
        if ok:
            self.guard.succeeded(client.address)
            client.user = user
            self._event(LOGIN, client, user)
        else:
            self.guard.failed(client.address)
            self._event(LOGIN_FAILED, client, user)

    def _begin(self, client: Client, path: str, upload: bool, total: int = 0) -> None:
        client.activity, client.upload, client.transferred, client.total = path, upload, 0, total

    def _end(self, client: Client, complete: bool = True) -> None:
        if client.activity and complete:
            self._event(RECEIVED if client.upload else SENT, client, client.activity)
        client.activity, client.transferred, client.total = "", 0, 0


def create(settings: ShareSettings, on_event: Callable | None = None, key_path: str | None = None) -> Share:
    """`key_path`: dónde se guarda la clave del servidor SFTP; si no se da, en la configuración del programa."""
    if settings.protocol == "ftp":
        return FtpShare(settings, on_event)
    if settings.protocol == "webdav":
        from .share_webdav import WebDavShare
        return WebDavShare(settings, on_event)
    return SftpShare(settings, on_event, key_path=key_path)


# ---------------------------------------------------------------------------------------------------------- SFTP

def host_key_path(directory: str | None = None) -> str:
    return os.path.join(directory or config_dir(), "share", "ssh_host_ed25519_key")


def load_host_key(path: str | None = None):
    """La clave del servidor SFTP. Se crea la primera vez y se conserva: así la huella no cambia de una vez a otra."""
    import paramiko
    path = path or host_key_path()
    if not os.path.exists(path):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
        data = ed25519.Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption())
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    return paramiko.Ed25519Key(filename=path)


def key_fingerprint(key) -> str:
    """Como la enseña ssh: SHA256:… en base64 sin relleno."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


class SftpShare(Share):
    def __init__(self, settings: ShareSettings, on_event: Callable | None = None, key=None, key_path: str | None = None) -> None:
        super().__init__(settings, on_event)
        self.key = key
        self.key_path = key_path
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None

    @property
    def fingerprint(self) -> str:
        return key_fingerprint(self.key) if self.key is not None else ""

    def start(self) -> None:
        if self.key is None:
            self.key = load_host_key(self.key_path)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # en Windows dejaría a otro programa usar el mismo puerto
        try:
            listener.bind((self.settings.host, self.settings.port))
            listener.listen(MAX_CLIENTS)
        except OSError:
            listener.close()
            raise
        listener.settimeout(0.5)  # cerrarlo desde otro hilo no despierta a accept() en todos los sistemas: se mira cada medio segundo
        self.settings.port = listener.getsockname()[1]
        self._listener = listener
        self.running = True
        self.started = time.time()
        self._thread = threading.Thread(target=self._accept, name="sftp-share", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(5)
        for client in self.clients():
            self.kick(client.id)

    def _accept(self) -> None:
        try:
            self._accept_loop()
        finally:
            self._listener.close()

    def _accept_loop(self) -> None:
        while self.running:
            try:
                sock, address = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            reason = self._refusal(address[0])
            if reason:
                sock.close()
                self._event(REFUSED, Client(0, address[0]), reason)
                continue
            client = self._add_client(address[0])
            threading.Thread(target=self._session, args=(sock, client), daemon=True).start()

    def _session(self, sock: socket.socket, client: Client) -> None:
        import paramiko
        transport = paramiko.Transport(sock)
        client._close = transport.close
        try:
            transport.add_server_key(self.key)
            transport.set_subsystem_handler("sftp", paramiko.SFTPServer, _sftp_class("files"))
            transport.start_server(server=_sftp_class("login")(self, client, transport))
            deadline = time.monotonic() + LOGIN_SECONDS
            while transport.is_active() and self.running:
                if not transport.is_authenticated() and time.monotonic() > deadline:
                    break
                transport.join(0.5)
        except (paramiko.SSHException, EOFError, OSError):
            pass
        finally:
            transport.close()
            self._remove_client(client)


def _sftp_server_interface():
    import paramiko

    class Login(paramiko.ServerInterface):
        def __init__(self, share: SftpShare, client: Client, transport) -> None:
            self.share, self.client, self.transport = share, client, transport

        def get_allowed_auths(self, username):
            return "password"

        def check_auth_password(self, username, password):
            if self.share.guard.banned(self.client.address):
                threading.Thread(target=self.transport.close, daemon=True).start()
                return paramiko.AUTH_FAILED
            if self.share._check_login(self.client, username, password):
                return paramiko.AUTH_SUCCESSFUL
            time.sleep(FAILURE_DELAY)
            return paramiko.AUTH_FAILED

        def check_channel_request(self, kind, chanid):
            # Solo la sesión para el subsistema SFTP: nada de reenviar puertos. La terminal y las órdenes se rechazan,
            # porque ServerInterface dice que no a todo lo que no se define aquí.
            return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    return Login


def _sftp_files():
    import paramiko
    denied = paramiko.SFTP_PERMISSION_DENIED

    def errno_of(exc: OSError):
        return paramiko.SFTPServer.convert_errno(exc.errno) if exc.errno else paramiko.SFTP_FAILURE

    class Handle(paramiko.SFTPHandle):
        def __init__(self, flags, share: SftpShare, client: Client) -> None:
            super().__init__(flags)
            self.share, self.client = share, client

        def read(self, offset, length):
            data = super().read(offset, length)
            if isinstance(data, bytes):
                self.client.transferred = max(self.client.transferred, offset + len(data))
            return data

        def write(self, offset, data):
            result = super().write(offset, data)
            self.client.transferred = max(self.client.transferred, offset + len(data))
            return result

        def stat(self):
            try:
                return paramiko.SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
            except OSError as exc:
                return errno_of(exc)

        def chattr(self, attr):
            return paramiko.SFTP_OK

        def close(self):
            super().close()
            client = self.client  # una descarga cuenta si llegó al final; una subida, si se escribió algo
            self.share._end(client, complete=client.transferred > 0 if client.upload else client.transferred >= client.total)

    class Files(paramiko.SFTPServerInterface):
        """La carpeta compartida como raíz «/». Lo que esté fuera, también por un enlace, no existe."""

        def __init__(self, server, *args, **kwargs) -> None:
            super().__init__(server, *args, **kwargs)
            self.share: SftpShare = server.share
            self.client: Client = server.client

        def canonicalize(self, path):
            path = path.decode("utf-8", "replace") if isinstance(path, bytes) else path
            return "/" + posixpath.normpath("/" + path).lstrip("/")

        def _real(self, path) -> str:
            parts = [part for part in self.canonicalize(path).split("/") if part]
            if not all(safe_name(part) for part in parts):
                raise PermissionError
            real = os.path.join(self.share.root, *parts)
            if not inside(self.share.root, real):
                raise PermissionError
            return real

        def _write(self, action, path, *paths):
            if not self.share.settings.writable:
                return denied
            try:
                action(self._real(path), *[self._real(other) for other in paths])
            except PermissionError:
                return denied
            except OSError as exc:
                return errno_of(exc)
            return paramiko.SFTP_OK

        def list_folder(self, path):
            try:
                real = self._real(path)
                result = []
                for name in os.listdir(real):
                    if not visible(real, name, self.share.settings.show_hidden):
                        continue
                    attrs = paramiko.SFTPAttributes.from_stat(os.lstat(os.path.join(real, name)))
                    attrs.filename = name
                    result.append(attrs)
                return result
            except PermissionError:
                return denied
            except OSError as exc:
                return errno_of(exc)

        def stat(self, path):
            try:
                return paramiko.SFTPAttributes.from_stat(os.stat(self._real(path)))
            except PermissionError:
                return denied
            except OSError as exc:
                return errno_of(exc)

        def lstat(self, path):
            try:
                return paramiko.SFTPAttributes.from_stat(os.lstat(self._real(path)))
            except PermissionError:
                return denied
            except OSError as exc:
                return errno_of(exc)

        def open(self, path, flags, attr):
            writing = flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC)
            if writing and not self.share.settings.writable:
                return denied
            try:
                real = self._real(path)
                if os.path.isdir(real):
                    return paramiko.SFTP_FAILURE
                fd = os.open(real, flags | getattr(os, "O_BINARY", 0), 0o644)
            except PermissionError:
                return denied
            except OSError as exc:
                return errno_of(exc)
            if flags & os.O_WRONLY:
                mode = "ab" if flags & os.O_APPEND else "wb"
            elif flags & os.O_RDWR:
                mode = "a+b" if flags & os.O_APPEND else "r+b"
            else:
                mode = "rb"
            handle = Handle(flags, self.share, self.client)
            stream = os.fdopen(fd, mode)
            handle.filename = real
            handle.readfile = handle.writefile = stream
            self.share._begin(self.client, self.canonicalize(path), bool(writing), 0 if writing else os.fstat(fd).st_size)
            return handle

        def remove(self, path):
            return self._write(os.remove, path)

        def rename(self, oldpath, newpath):
            if self.share.settings.writable:
                try:
                    if os.path.lexists(self._real(newpath)):
                        return paramiko.SFTP_FAILURE  # como SFTP versión 3: no pisa
                except PermissionError:
                    return denied
            return self._write(os.rename, oldpath, newpath)

        def posix_rename(self, oldpath, newpath):
            return self._write(os.replace, oldpath, newpath)

        def mkdir(self, path, attr):
            return self._write(os.mkdir, path)

        def rmdir(self, path):
            return self._write(os.rmdir, path)

        def chattr(self, path, attr):
            if attr.st_mtime is None:
                return paramiko.SFTP_OK if self.share.settings.writable else denied  # los permisos no se cambian
            return self._write(lambda real: os.utime(real, (attr.st_atime or attr.st_mtime, attr.st_mtime)), path)

        def symlink(self, target_path, path):
            return denied  # un enlace podría apuntar fuera de la carpeta

        def readlink(self, path):
            return paramiko.SFTP_OP_UNSUPPORTED

    return Files


_built: dict[str, type] = {}


def _sftp_class(name: str):
    """Las clases que heredan de paramiko se crean al usarlas por primera vez: importar este módulo no carga paramiko."""
    if name not in _built:
        _built[name] = _sftp_server_interface() if name == "login" else _sftp_files()
    return _built[name]


# ---------------------------------------------------------------------------------------------------------- FTP

class FtpShare(Share):
    def __init__(self, settings: ShareSettings, on_event: Callable | None = None) -> None:
        super().__init__(settings, on_event)
        self._server = None
        self._pending: list[Callable[[], None]] = []  # lo que otros hilos piden al del servidor
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        from pyftpdlib.authorizers import AuthenticationFailed, DummyAuthorizer
        from pyftpdlib.filesystems import AbstractedFS
        from pyftpdlib.handlers import FTPHandler
        from pyftpdlib.ioloop import IOLoop
        from pyftpdlib.servers import FTPServer

        ftp_log = logging.getLogger("pyftpdlib")
        if not ftp_log.handlers:  # si no, pyftpdlib escribe en la consola cada orden de cada cliente
            ftp_log.addHandler(logging.NullHandler())
            ftp_log.propagate = False
        share, settings = self, self.settings

        class Authorizer(DummyAuthorizer):
            def validate_authentication(self, username, password, handler):
                client = handler.share_client
                if username == "anonymous" and settings.anonymous:
                    share._logged(client, username, True)
                    return
                if not share._check_login(client, username, password):
                    raise AuthenticationFailed("Authentication failed.")

        authorizer = Authorizer()
        authorizer.add_user(settings.user, "-", self.root, perm="elradfmwMT" if settings.writable else "elr")
        if settings.anonymous:
            authorizer.add_anonymous(self.root, perm="elr")

        class Handler(FTPHandler):
            banner = "Directory Commander Tux Tux"
            max_login_attempts = 3
            auth_failed_timeout = FAILURE_DELAY
            timeout = 600
            share_client: Client | None = None

            def handle(self):
                reason = share._refusal(self.remote_ip)
                if reason:
                    share._event(REFUSED, Client(0, self.remote_ip), reason)
                    self.respond("421 Service not available.")
                    self.close_when_done()
                    return
                self.share_client = share._add_client(self.remote_ip)
                self.share_client._close = lambda: share._call(self.close)
                self.share_client._bytes = lambda: self.data_channel.get_transmitted_bytes() if self.data_channel else 0
                super().handle()

            def on_disconnect(self):
                if self.share_client is not None:
                    share._remove_client(self.share_client)

            def on_login_failed(self, username, password):
                if share.guard.banned(self.remote_ip):
                    self.close_when_done()

            def ftp_RETR(self, file):
                try:
                    size = os.path.getsize(file)
                except OSError:
                    size = 0
                share._begin(self.share_client, self.fs.fs2ftp(file), False, size)
                return super().ftp_RETR(file)

            def ftp_STOR(self, file, mode="w"):
                share._begin(self.share_client, self.fs.fs2ftp(file), True)
                return super().ftp_STOR(file, mode)

            def on_file_sent(self, file):
                share._end(self.share_client)

            def on_file_received(self, file):
                share._end(self.share_client)

            def on_incomplete_file_sent(self, file):
                share._end(self.share_client, complete=False)

            def on_incomplete_file_received(self, file):
                share._end(self.share_client, complete=False)

        class Folder(AbstractedFS):
            def listdir(self, path):
                return [name for name in super().listdir(path) if visible(path, name, settings.show_hidden)]

        Handler.authorizer = authorizer
        Handler.abstracted_fs = Folder
        Handler.passive_ports = list(range(settings.port + 1, settings.port + 1 + PASSIVE_PORTS)) if settings.port else None
        self._server = FTPServer((settings.host, settings.port), Handler, ioloop=IOLoop())
        self.settings.port = self._server.address[1]
        if Handler.passive_ports is None:
            Handler.passive_ports = list(range(self.settings.port + 1, self.settings.port + 1 + PASSIVE_PORTS))
        self.running = True
        self.started = time.time()
        self._thread = threading.Thread(target=self._loop, name="ftp-share", daemon=True)
        self._thread.start()

    def _call(self, action: Callable[[], None]) -> None:
        """pyftpdlib no admite que otro hilo toque sus conexiones: se hace en el suyo, en la siguiente vuelta."""
        with self._lock:
            self._pending.append(action)

    def _loop(self) -> None:
        server = self._server
        try:
            while self.running:
                server.serve_forever(timeout=0.2, blocking=False, handle_exit=False)
                with self._lock:
                    pending, self._pending = self._pending, []
                for action in pending:
                    try:
                        action()
                    except Exception:
                        pass
        finally:
            server.close_all()
            for client in self.clients():
                self._remove_client(client)

    def stop(self) -> None:
        self.running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(5)
