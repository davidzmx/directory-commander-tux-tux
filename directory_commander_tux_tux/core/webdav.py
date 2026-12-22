"""Cliente WebDAV para los paneles remotos, con la biblioteca estándar: sin dependencias.

Ofrece lo mismo que un canal SFTP de paramiko (como `ftp.FtpClient`): listar, leer y escribir archivos, crear, borrar y renombrar.
Así el resto del programa (paneles, copias, vista previa) no distingue entre SFTP, FTP y WebDAV.

- `webdav://` va por HTTP y `webdavs://` por HTTPS, como en Dolphin.
- La contraseña, con Digest si el servidor lo pide así, o con Basic. Basic por HTTP la manda a la vista: el perfil lo avisa.
- Una carpeta que no está vacía no se borra: en WebDAV un DELETE se lleva todo lo de dentro, y quien borra (remote_ops) vacía antes.
- Subir va en trozos (`chunked`), sin cargar el archivo en memoria.
"""
from __future__ import annotations

import base64
import email.utils
import hashlib
import http.client
import os
import posixpath
import re
import secrets
import socket
import ssl
import stat
import time
import urllib.parse
import xml.etree.ElementTree as ET

from .ftp import Attrs
from .i18n import tr

DAV = "DAV:"
CHUNK = 1 << 16
_FIELD = re.compile(r'(\w+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^,\s]*))')
_PROPFIND = (b'<?xml version="1.0" encoding="utf-8"?><D:propfind xmlns:D="DAV:"><D:prop><D:resourcetype/><D:getcontentlength/>'
             b'<D:getlastmodified/></D:prop></D:propfind>')


class AuthRequired(PermissionError):
    """El servidor no acepta el usuario y la contraseña. Es un error de permisos: a mitad de una copia, se trata como cualquier otro.
    `wrong`: se dio una contraseña."""

    def __init__(self, text: str, wrong: bool) -> None:
        super().__init__(text)
        self.wrong = wrong


def quote_path(inner: str) -> str:
    return urllib.parse.quote(inner or "/", safe="/")


def _parse_challenge(header: str) -> tuple[str, dict[str, str]]:
    scheme, _space, rest = header.strip().partition(" ")
    fields = {}
    for match in _FIELD.finditer(rest):
        quoted = match.group(2)
        fields[match.group(1).lower()] = re.sub(r"\\(.)", r"\1", quoted) if quoted is not None else match.group(3)
    return scheme.lower(), fields


def _challenges(response: http.client.HTTPResponse) -> list[tuple[str, dict[str, str]]]:
    """Las formas de entrar que ofrece el servidor, la mejor primero: Digest antes que Basic."""
    found = [_parse_challenge(value) for value in response.headers.get_all("WWW-Authenticate") or []]
    return sorted((item for item in found if item[0] in ("digest", "basic")), key=lambda item: item[0] != "digest")


def _http_time(text: str | None) -> float:
    try:
        return email.utils.parsedate_to_datetime(text).timestamp() if text else 0.0
    except (TypeError, ValueError, IndexError):
        return 0.0


class DavClient:
    """Una conexión con el servidor. Los errores son OSError; uno de la propia conexión la deja cerrada (`connected` en falso)."""

    def __init__(self, host: str, port: int, user: str, password: str | None, tls: bool, verify: bool, timeout: float) -> None:
        self.host, self.port, self.tls, self.timeout = host, port, tls, timeout
        self.user = "" if user == "anonymous" else user  # como en FTP: sin usuario, sin contraseña
        self.password = password or ""
        self.context = None
        if tls:
            self.context = ssl.create_default_context()
            if not verify:
                self.context.check_hostname = False
                self.context.verify_mode = ssl.CERT_NONE
        self.conn: http.client.HTTPConnection | None = None
        self._scheme = ""  # "basic" o "digest", cuando ya se sabe
        self._digest: dict[str, str] = {}
        self._nc = 0
        self.connected = True
        self.last_used = time.monotonic()

    # ---------------------------------------------------------------- HTTP
    def _connection(self) -> http.client.HTTPConnection:
        if self.conn is None:
            if self.tls:
                self.conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self.context)
            else:
                self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self.conn

    def _drop_connection(self) -> None:
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _authorization(self, method: str, path: str) -> str | None:
        if not self.user or not self._scheme:
            return None
        if self._scheme == "basic":
            return "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode("utf-8")).decode("ascii")
        challenge = self._digest
        algorithm = challenge.get("algorithm", "MD5")
        digest = (lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()) if algorithm.upper().startswith("SHA-256") else \
            (lambda text: hashlib.md5(text.encode("utf-8")).hexdigest())
        realm, nonce = challenge.get("realm", ""), challenge.get("nonce", "")
        self._nc += 1
        nc, cnonce = f"{self._nc:08x}", secrets.token_hex(8)
        ha1 = digest(f"{self.user}:{realm}:{self.password}")
        if algorithm.upper().endswith("-SESS"):
            ha1 = digest(f"{ha1}:{nonce}:{cnonce}")
        ha2 = digest(f"{method}:{path}")
        qops = [item.strip() for item in challenge.get("qop", "").split(",") if item.strip()]
        fields = {"username": self.user, "realm": realm, "nonce": nonce, "uri": path, "algorithm": algorithm}
        if "auth" in qops:
            fields.update(qop="auth", nc=nc, cnonce=cnonce, response=digest(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}"))
        else:
            fields["response"] = digest(f"{ha1}:{nonce}:{ha2}")
        if "opaque" in challenge:
            fields["opaque"] = challenge["opaque"]
        unquoted = {"qop", "nc", "algorithm"}
        return "Digest " + ", ".join(f"{key}={value}" if key in unquoted else f'{key}="{value}"' for key, value in fields.items())

    def _learn(self, response: http.client.HTTPResponse) -> bool:
        """Lee cómo pide el servidor la contraseña. True si vale la pena repetir la petición con ella."""
        offered = _challenges(response)
        if not offered or not self.user:
            return False
        scheme, fields = offered[0]
        stale = scheme == "digest" and fields.get("stale", "").lower() == "true"
        first = self._scheme == ""
        self._scheme = scheme
        if scheme == "digest":
            self._digest, self._nc = fields, 0
        return first or stale

    def request(self, method: str, inner: str, body=None, headers: dict | None = None, ok=(200, 201, 204, 207)) -> http.client.HTTPResponse:
        """Hace la petición y devuelve la respuesta sin leer. Repite una vez si la conexión estaba cerrada (las peticiones aquí se pueden
        repetir) o si hace falta la contraseña. El cuerpo es bytes o un archivo; un archivo se vuelve a leer desde el principio."""
        path = quote_path(inner)
        start = body.tell() if hasattr(body, "seek") else None
        for attempt in range(3):
            self.last_used = time.monotonic()
            sent = dict(headers or {})
            authorization = self._authorization(method, path)
            if authorization:
                sent["Authorization"] = authorization
            if start is not None:
                body.seek(start)
            try:
                conn = self._connection()
                conn.request(method, path, body=body, headers=sent)
                response = conn.getresponse()
            except ssl.SSLCertVerificationError as exc:
                self._drop_connection()
                raise OSError(tr("El certificado de {host} no es de confianza ({exc}). Si sabes que el servidor es el tuyo, "
                                 "desactiva «Comprobar el certificado» en su perfil.", host=self.host, exc=exc.verify_message or exc)) from exc
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError, ConnectionAbortedError) as exc:
                self._drop_connection()  # una conexión que el servidor cerró por estar callada: se vuelve a abrir
                if attempt == 0:
                    continue
                self.connected = False
                raise EOFError(str(exc)) from exc
            except (OSError, http.client.HTTPException) as exc:
                self._drop_connection()
                self.connected = False
                raise OSError(tr("No se pudo conectar con {host}: {exc}", host=self.host, exc=exc or exc.__class__.__name__)) from exc
            if response.status == 401 and attempt < 2 and self._learn(response):
                response.read()
                continue
            if response.getheader("Connection", "").lower() == "close":
                self.conn = None  # la siguiente, por otra
            if response.status in ok:
                return response
            self._fail(response, inner)
        raise OSError(tr("El servidor no responde como se esperaba"))

    def _fail(self, response: http.client.HTTPResponse, inner: str) -> None:
        status, reason = response.status, response.reason
        response.read()
        text = f"{status} {reason}: {inner}"
        if status == 401:
            raise AuthRequired(text, bool(self.password))
        if status == 404:
            raise FileNotFoundError(text)
        if status in (403, 423):
            raise PermissionError(text)
        if status in (405, 412) and inner:
            raise FileExistsError(text)
        if status == 409:
            raise FileNotFoundError(text)  # falta la carpeta de dentro de la que se crea
        raise OSError(text)

    # ---------------------------------------------------------------- lo que se pide a un canal
    def normalize(self, _path: str) -> str:
        return "/"

    def noop(self) -> bool:
        try:
            self.request("OPTIONS", "/", ok=range(200, 500)).read()
            return True
        except (OSError, EOFError):
            return False

    def _propfind(self, inner: str, depth: str) -> list[tuple[str, Attrs]]:
        response = self.request("PROPFIND", inner, _PROPFIND, {"Depth": depth, "Content-Type": 'application/xml; charset="utf-8"'})
        data = response.read()
        try:
            root = ET.fromstring(data)
        except ET.ParseError as exc:
            raise OSError(tr("El servidor no responde como un servidor WebDAV")) from exc
        found = []
        for item in root.iter(f"{{{DAV}}}response"):
            href = item.findtext(f"{{{DAV}}}href") or ""
            path = urllib.parse.unquote(urllib.parse.urlsplit(href).path)
            props = None
            for propstat in item.iter(f"{{{DAV}}}propstat"):
                if " 200 " in (propstat.findtext(f"{{{DAV}}}status") or " 200 "):
                    props = propstat.find(f"{{{DAV}}}prop")
            if props is None:
                continue
            is_dir = props.find(f"{{{DAV}}}resourcetype/{{{DAV}}}collection") is not None
            try:
                size = int(props.findtext(f"{{{DAV}}}getcontentlength") or 0)
            except ValueError:
                size = 0
            name = posixpath.basename(path.rstrip("/")) or "/"
            mode = stat.S_IFDIR | 0o755 if is_dir else stat.S_IFREG | 0o644
            found.append((path, Attrs(name, mode, 0 if is_dir else size, _http_time(props.findtext(f"{{{DAV}}}getlastmodified")))))
        return found

    def listdir_attr(self, inner: str) -> list[Attrs]:
        folder = (inner.rstrip("/") or "") + "/"
        entries = self._propfind(folder, "1")
        own = posixpath.normpath(urllib.parse.unquote(folder)).rstrip("/")
        return [attrs for path, attrs in entries if posixpath.normpath(path).rstrip("/") != own]  # sin la propia carpeta

    def listdir(self, inner: str) -> list[str]:
        return [attrs.filename for attrs in self.listdir_attr(inner)]

    def lstat(self, inner: str) -> Attrs:
        inner = posixpath.normpath(inner or "/")
        entries = self._propfind(inner if inner != "/" else "/", "0")
        if not entries:
            raise FileNotFoundError(inner)
        attrs = entries[0][1]
        attrs.filename = posixpath.basename(inner) or "/"
        return attrs

    stat = lstat  # WebDAV no tiene enlaces: lo que se ve ya es el destino

    def open(self, inner: str, mode: str = "rb"):
        return _Upload(self, inner) if "w" in mode else _Download(self, inner)

    def get(self, inner: str, local: str, callback=None) -> None:
        response = self.request("GET", inner, ok=(200,))
        total = int(response.getheader("Content-Length") or 0)
        done = 0
        try:
            with open(local, "wb") as target:
                while chunk := response.read(CHUNK):
                    target.write(chunk)
                    done += len(chunk)
                    if callback is not None:
                        callback(done, total)
        except BaseException:
            self._drop_connection()  # quedó una respuesta a medias en la conexión
            raise

    def put(self, local: str, inner: str) -> None:
        with open(local, "rb") as source:
            self.request("PUT", inner, source, {"Content-Length": str(os.fstat(source.fileno()).st_size)}).read()

    def mkdir(self, inner: str) -> None:
        self.request("MKCOL", inner.rstrip("/") + "/", ok=(201,)).read()

    def rmdir(self, inner: str) -> None:
        if self.listdir_attr(inner):
            raise OSError(tr("La carpeta no está vacía: {path}", path=inner))
        self.request("DELETE", inner.rstrip("/") + "/").read()

    def remove(self, inner: str) -> None:
        if stat.S_ISDIR(self.lstat(inner).st_mode):
            raise IsADirectoryError(inner)
        self.request("DELETE", inner).read()

    def _move(self, source: str, target: str, overwrite: bool) -> None:
        scheme = "https" if self.tls else "http"
        host = f"[{self.host}]" if ":" in self.host else self.host
        destination = f"{scheme}://{host}:{self.port}{quote_path(target)}"
        self.request("MOVE", source, headers={"Destination": destination, "Overwrite": "T" if overwrite else "F"}).read()

    def rename(self, source: str, target: str) -> None:
        self._move(source, target, overwrite=False)

    def posix_rename(self, source: str, target: str) -> None:
        self._move(source, target, overwrite=True)

    def utime(self, inner: str, times) -> None:
        """Casi ningún servidor deja cambiar la fecha (getlastmodified es suya); el del programa sí, como hace Windows."""
        stamp = email.utils.formatdate(times[1], usegmt=True)
        body = ('<?xml version="1.0" encoding="utf-8"?><D:propertyupdate xmlns:D="DAV:" xmlns:Z="urn:schemas-microsoft-com:"><D:set><D:prop>'
                f"<Z:Win32LastModifiedTime>{stamp}</Z:Win32LastModifiedTime></D:prop></D:set></D:propertyupdate>").encode("utf-8")
        answer = self.request("PROPPATCH", inner, body, {"Content-Type": 'application/xml; charset="utf-8"'}).read()
        if b" 200 " not in answer:
            raise OSError(tr("El servidor no permite cambiar la fecha de un archivo"))

    def close(self) -> None:
        self.connected = False
        self._drop_connection()


class _Download:
    """Un archivo que se lee mientras llega."""

    def __init__(self, client: DavClient, inner: str) -> None:
        self.client = client
        self.response = client.request("GET", inner, ok=(200,))
        self.finished = False

    def read(self, size: int = -1) -> bytes:
        data = self.response.read(size if size and size > 0 else None)
        if not data:
            self.finished = True
        return data

    def prefetch(self) -> None:
        pass

    def set_pipelined(self, _value: bool = True) -> None:
        pass

    def close(self) -> None:
        response, self.response = self.response, None
        if response is None:
            return
        if not self.finished and not response.isclosed():
            self.client._drop_connection()  # a medio leer: la conexión aún trae el resto del archivo
        else:
            response.read()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


class _Upload:
    """Un archivo que se sube mientras se escribe, en trozos: no se guarda entero en memoria. Antes se hace una petición pequeña para
    tener la contraseña al día: a mitad de una subida ya no se puede repetir."""

    def __init__(self, client: DavClient, inner: str) -> None:
        self.client, self.inner = client, inner
        client.request("PROPFIND", posixpath.dirname(inner.rstrip("/")) or "/", _PROPFIND, {"Depth": "0"}).read()
        path = quote_path(inner)
        conn = client._connection()
        try:
            conn.putrequest("PUT", path)
            authorization = client._authorization("PUT", path)
            if authorization:
                conn.putheader("Authorization", authorization)
            conn.putheader("Transfer-Encoding", "chunked")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.endheaders()
        except (OSError, http.client.HTTPException) as exc:
            client._drop_connection()
            raise OSError(tr("No se pudo conectar con {host}: {exc}", host=client.host, exc=exc)) from exc
        self.conn = conn
        self.done = False

    def write(self, data: bytes) -> int:
        if data:
            self.client.last_used = time.monotonic()
            self.conn.send(f"{len(data):x}\r\n".encode() + bytes(data) + b"\r\n")
        return len(data)

    def prefetch(self) -> None:
        pass

    def set_pipelined(self, _value: bool = True) -> None:
        pass

    def close(self) -> None:
        if self.done:
            return
        self.done = True
        try:
            self.conn.send(b"0\r\n\r\n")
            response = self.conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            self.client._drop_connection()
            raise OSError(tr("Se cortó la subida de {path}: {exc}", path=self.inner, exc=exc)) from exc
        if response.status not in (200, 201, 204):
            self.client._fail(response, self.inner)
        response.read()

    def abort(self) -> None:
        self.done = True
        self.client._drop_connection()  # el servidor ve la subida cortada y no deja el archivo

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_rest) -> None:
        if exc_type is not None:
            self.abort()
        else:
            self.close()
