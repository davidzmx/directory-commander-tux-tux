"""Compartir una carpeta por WebDAV, con la biblioteca estándar de Python: sin dependencias.

WebDAV es HTTP con órdenes de más (PROPFIND para listar, PUT para subir, MKCOL para crear carpetas, COPY, MOVE, LOCK…). Así un solo
servidor da dos cosas: en el navegador del móvil o de la tele, una página con los archivos; y una carpeta que se monta en Dolphin
(webdav://), en el Finder de macOS y en el Explorador de Windows («Conectar a unidad de red»).

Las mismas protecciones que SFTP y FTP (ver share_server): solo la carpeta, solo la red local, bloqueo tras fallos. La contraseña va
con autenticación Digest, que no la manda a la vista y que Windows admite por HTTP (Basic solo lo admite con HTTPS). Los archivos sí
viajan sin cifrar, como en FTP.

HTTP no tiene sesiones: «quien está conectado» es cada dirección que ha hecho peticiones hace poco (IDLE_SECONDS). Echar a alguien
cierra sus conexiones y bloquea su dirección BAN_SECONDS, porque si no, el cliente volvería a entrar solo con la misma contraseña.
"""
from __future__ import annotations

import email.utils
import hashlib
import hmac
import html
import http.server
import mimetypes
import os
import re
import secrets
import shutil
import socket
import socketserver
import sys
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from typing import Callable

from . import share_server as base
from .share_server import Client, Share, ShareSettings

REALM = "Directory Commander Tux Tux"
NONCE_SECONDS = 300  # un nonce más viejo se rechaza como «stale»: el cliente repite con uno nuevo sin pedir la contraseña
IDLE_SECONDS = 120  # sin peticiones en este tiempo, la dirección deja de contar como conectada
SOCKET_TIMEOUT = 120
MAX_XML = 1 << 20  # los cuerpos XML (PROPFIND, PROPPATCH, LOCK) no necesitan más
MAX_DRAIN = 1 << 20  # al rechazar una petición, se lee y se tira hasta esto de su cuerpo: si no, el cliente choca con la conexión cerrada
CHUNK = 1 << 16
LOCK_SECONDS = 3600
READ_METHODS = {"OPTIONS", "GET", "HEAD", "PROPFIND"}
WRITE_METHODS = {"PUT", "DELETE", "MKCOL", "COPY", "MOVE", "PROPPATCH", "LOCK", "UNLOCK"}
DAV = "DAV:"
_DIGEST_FIELD = re.compile(r'(\w+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^,\s]*))')

ET.register_namespace("D", DAV)


class Refused(Exception):
    def __init__(self, status: int, reason: str = "") -> None:
        super().__init__(reason)
        self.status = status


def _http_date(timestamp: float) -> str:
    return email.utils.formatdate(timestamp, usegmt=True)


def _iso_date(timestamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(timestamp))


def _etag(st: os.stat_result) -> str:
    return f'"{st.st_mtime_ns:x}-{st.st_size:x}"'


def _parse_digest(header: str) -> dict[str, str]:
    fields = {}
    for match in _DIGEST_FIELD.finditer(header):
        quoted = match.group(2)
        fields[match.group(1).lower()] = re.sub(r"\\(.)", r"\1", quoted) if quoted is not None else match.group(3)
    return fields


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def parse_range(header: str, size: int) -> tuple[int, int] | None | bool:
    """`bytes=a-b`: (inicio, fin incluido). None si no hay que hacer caso (otro formato o varios trozos), False si no cabe en el archivo."""
    match = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*", header or "")
    if not match or (not match[1] and not match[2]):
        return None
    if not match[1]:  # los últimos N bytes
        length = int(match[2])
        if length == 0:
            return False
        return max(0, size - length), size - 1
    start = int(match[1])
    end = int(match[2]) if match[2] else size - 1
    if start >= size or end < start:
        return False
    return start, min(end, size - 1)


class WebDavShare(Share):
    def __init__(self, settings: ShareSettings, on_event: Callable | None = None) -> None:
        super().__init__(settings, on_event)
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._secret = secrets.token_bytes(32)
        self._by_address: dict[str, Client] = {}
        self._seen: dict[int, float] = {}
        self._sockets: dict[str, set[socket.socket]] = {}
        self._kicked: dict[str, float] = {}
        self.locks: dict[str, tuple[str, float]] = {}  # token: (ruta, caduca); no se imponen, solo se recuerdan para refrescarlos

    def start(self) -> None:
        self._server = _Server((self.settings.host, self.settings.port), _Handler)
        self._server.share = self
        self.settings.port = self._server.server_address[1]
        self.running = True
        self.started = time.time()
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.25}, name="webdav-share", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        server = self._server
        if server is not None:
            if self._thread is not None and self._thread is not threading.current_thread():
                server.shutdown()
            for address in list(self._sockets):
                self._close_address(address)
            server.server_close()
        for client in self.clients():
            self._forget(client.id)

    def kick(self, client_id: int) -> None:
        with self._lock:
            client = self._clients.get(client_id)
        if client is None:
            return
        with self._lock:
            self._kicked[client.address] = time.monotonic()
        self._close_address(client.address)
        self._forget(client_id)

    # ------------------------------------------------------------------ quién está conectado
    def _refusal(self, address: str) -> str:
        if self.settings.local_only and not base.is_local_address(address):
            return "not_local"
        if self.guard.banned(address):
            return "banned"
        with self._lock:
            kicked = self._kicked.get(address)
            if kicked is not None and time.monotonic() - kicked >= base.BAN_SECONDS:
                self._kicked.pop(address, None)
                kicked = None
            if kicked is not None:
                return "banned"
            if address not in self._by_address and len(self._clients) >= base.MAX_CLIENTS:
                return "too_many"
        return ""

    def _client_for(self, address: str) -> Client:
        with self._lock:
            client = self._by_address.get(address)
            if client is not None:
                self._seen[client.id] = time.monotonic()
                return client
        client = self._add_client(address)
        with self._lock:
            self._by_address[address] = client
            self._seen[client.id] = time.monotonic()
        return client

    def _forget(self, client_id: int) -> None:
        with self._lock:
            client = self._clients.get(client_id)
            if client is not None:
                self._by_address.pop(client.address, None)
            self._seen.pop(client_id, None)
        if client is not None:
            self._remove_client(client)

    def _forget_idle(self) -> None:
        now = time.monotonic()
        with self._lock:
            idle = [client_id for client_id, seen in self._seen.items()
                    if now - seen > IDLE_SECONDS and not self._clients.get(client_id, Client(0, "")).activity]
        for client_id in idle:
            self._forget(client_id)

    def _close_address(self, address: str) -> None:
        with self._lock:
            sockets = list(self._sockets.pop(address, ()))
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # ------------------------------------------------------------------ la contraseña
    def nonce(self) -> str:
        stamp = f"{int(time.time()):x}"
        return f"{stamp}:{hmac.new(self._secret, stamp.encode(), hashlib.sha256).hexdigest()[:32]}"

    def nonce_state(self, nonce: str) -> str:
        """"ok", "stale" (bueno pero viejo) o "bad"."""
        stamp, _, mac = nonce.partition(":")
        good = hmac.new(self._secret, stamp.encode(), hashlib.sha256).hexdigest()[:32]
        if not mac or not hmac.compare_digest(mac, good):
            return "bad"
        try:
            age = time.time() - int(stamp, 16)
        except ValueError:
            return "bad"
        return "ok" if 0 <= age <= NONCE_SECONDS else "stale"

    def check_digest(self, method: str, fields: dict[str, str]) -> bool:
        settings = self.settings
        user, password = settings.user, settings.password
        ha1 = _md5(f"{fields.get('username', '')}:{REALM}:{password}")
        if fields.get("algorithm", "MD5").upper() == "MD5-SESS":
            ha1 = _md5(f"{ha1}:{fields.get('nonce', '')}:{fields.get('cnonce', '')}")
        ha2 = _md5(f"{method}:{fields.get('uri', '')}")
        if fields.get("qop"):
            expected = _md5(f"{ha1}:{fields.get('nonce', '')}:{fields.get('nc', '')}:{fields.get('cnonce', '')}:{fields['qop']}:{ha2}")
        else:
            expected = _md5(f"{ha1}:{fields.get('nonce', '')}:{ha2}")
        ok = secrets.compare_digest(fields.get("username", "").encode(), user.encode())
        ok &= secrets.compare_digest(fields.get("response", "").lower().encode(), expected.encode())  # las dos, siempre
        return ok and bool(password) and fields.get("realm") == REALM


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"  # en Windows dejaría que otro programa usara el mismo puerto a la vez
    share: WebDavShare

    def verify_request(self, request, client_address) -> bool:
        address = client_address[0]
        reason = self.share._refusal(address)
        if reason:
            self.share._event(base.REFUSED, Client(0, address), reason)
            return False
        with self.share._lock:
            self.share._sockets.setdefault(address, set()).add(request)
        return True

    def shutdown_request(self, request) -> None:
        with self.share._lock:
            for sockets in self.share._sockets.values():
                sockets.discard(request)
        super().shutdown_request(request)

    def service_actions(self) -> None:
        self.share._forget_idle()

    def handle_error(self, request, client_address) -> None:
        pass  # una conexión cortada a medias no es un error del programa


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "DirectoryCommanderTuxTux"
    sys_version = ""
    timeout = SOCKET_TIMEOUT
    server: _Server

    def log_message(self, format, *args) -> None:
        pass

    def __getattr__(self, name: str):
        if name.startswith("do_") and name[3:] in READ_METHODS | WRITE_METHODS:
            return lambda: self._serve(name[3:])
        raise AttributeError(name)

    # ------------------------------------------------------------------ lo común a todas las órdenes
    def _serve(self, method: str) -> None:
        share = self.server.share
        self.share, self.method = share, method
        self.client = share._client_for(self.client_address[0])
        self._body_left = self._content_length()
        try:
            if not self._authorized(method):
                return
            if method in WRITE_METHODS and not share.settings.writable:
                raise Refused(403, "solo lectura")
            getattr(self, "_" + method.lower())()
        except Refused as refused:
            self._drain()
            self._send(refused.status, str(refused).encode("utf-8"), "text/plain; charset=utf-8")
        except (BrokenPipeError, ConnectionError, TimeoutError, socket.timeout):
            self.close_connection = True
        except OSError as error:
            self._drain()
            self._send(403 if isinstance(error, PermissionError) else 409 if isinstance(error, FileNotFoundError) else 500)
        finally:
            if self._body_left:
                self.close_connection = True  # quedó cuerpo sin leer: la siguiente petición no empezaría donde toca

    def _content_length(self) -> int:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            return -1
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return 0

    def _send(self, status: int, body: bytes = b"", content_type: str = "", headers: dict | None = None) -> None:
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _authorized(self, method: str) -> bool:
        share = self.share
        if method == "OPTIONS" or (share.settings.anonymous and method in READ_METHODS):
            return True
        header = self.headers.get("Authorization", "")
        stale = False
        if header[:7].lower() == "digest ":
            fields = _parse_digest(header[7:])
            state = share.nonce_state(fields.get("nonce", ""))
            if state == "stale":
                stale = True
            elif state == "ok" and share.check_digest(method, fields):
                if not self.client.user:
                    share._logged(self.client, fields["username"], True)
                return True
            elif state == "bad":
                pass  # un nonce que no es de este servidor (de antes de volver a compartir): no prueba ninguna contraseña
            else:
                share._logged(self.client, fields.get("username", ""), False)
                time.sleep(base.FAILURE_DELAY)
                if share.guard.banned(self.client.address):
                    self.close_connection = True
        challenge = f'Digest realm="{REALM}", qop="auth", algorithm=MD5, nonce="{share.nonce()}"' + (', stale=TRUE' if stale else "")
        self._drain()
        self._send(401, b"", headers={"WWW-Authenticate": challenge})
        return False

    # ------------------------------------------------------------------ rutas
    def _parts(self, raw_path: str) -> list[str]:
        path = urllib.parse.urlsplit(raw_path).path
        parts = []
        for piece in path.split("/"):
            if not piece:
                continue
            name = urllib.parse.unquote(piece, errors="strict")
            if name in (".", "..") or "/" in name or "\x00" in name or not base.safe_name(name):
                raise Refused(403, "ruta no válida")
            parts.append(name)
        return parts

    def _local(self, parts: list[str], must_exist: bool = True) -> str:
        """La ruta en el disco. Si existe, con sus enlaces dentro de la carpeta; si no, su carpeta."""
        root = self.share.root
        local = os.path.join(root, *parts) if parts else root
        if os.path.lexists(local):
            if not base.inside(root, local):
                raise Refused(403, "fuera de la carpeta compartida")
        elif must_exist:
            raise Refused(404, "no existe")
        elif not base.inside(root, os.path.dirname(local)):
            raise Refused(403, "fuera de la carpeta compartida")
        return local

    @staticmethod
    def _href(parts: list[str], folder: bool) -> str:
        path = "/" + "/".join(urllib.parse.quote(part, safe="") for part in parts)
        return path + "/" if folder and parts else path

    def _target(self) -> tuple[list[str], str]:
        parts = self._parts(self.path)
        return parts, self._local(parts, must_exist=self.method in READ_METHODS | {"DELETE", "COPY", "MOVE", "PROPPATCH", "UNLOCK"})

    def _drain(self) -> None:
        """Antes de rechazar: lo que quede del cuerpo, si es poco, se lee y se tira. Así quien sube sin contraseña recibe el 401 y
        repite con ella; si no, al cerrar la conexión a medio envío, el cliente ve un error de conexión en lugar de la respuesta."""
        if not self._body_left:  # también si la conexión se va a cerrar: Windows, al cerrar con datos sin leer, la corta (RST)
            return                # y el cliente pierde la respuesta
        try:
            for _piece in self._chunks(MAX_DRAIN):
                pass
        except (Refused, ConnectionError, OSError):
            self.close_connection = True

    def _read_body(self, limit: int = MAX_XML) -> bytes:
        if self._body_left == -1:
            data = b"".join(self._chunks(limit))
        else:
            if self._body_left > limit:
                raise Refused(413, "demasiado grande")
            data = self.rfile.read(self._body_left)
        self._body_left = 0
        return data

    def _chunks(self, limit: int | None = None):
        """El cuerpo, en trozos. Con «Transfer-Encoding: chunked» (el Finder de macOS sube así) o con Content-Length."""
        total = 0
        if self._body_left == -1:
            while True:
                size_line = self.rfile.readline(1024)
                try:
                    size = int(size_line.split(b";", 1)[0].strip(), 16)
                except ValueError:
                    raise ConnectionError("trozo mal formado")
                if size == 0:
                    while self.rfile.readline(1024).strip():
                        pass
                    break
                total += size
                if limit is not None and total > limit:
                    raise Refused(413, "demasiado grande")
                left = size
                while left:
                    piece = self.rfile.read(min(CHUNK, left))
                    if not piece:
                        raise ConnectionError("cortado")
                    left -= len(piece)
                    yield piece
                self.rfile.readline(1024)
        else:
            if limit is not None and self._body_left > limit:
                raise Refused(413, "demasiado grande")
            while self._body_left > 0:
                piece = self.rfile.read(min(CHUNK, self._body_left))
                if not piece:
                    raise ConnectionError("cortado")
                self._body_left -= len(piece)
                yield piece
        self._body_left = 0

    def _xml(self):
        data = self._read_body()
        if not data.strip():
            return None
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise Refused(400, "XML no admitido")
        try:
            return ET.fromstring(data)
        except ET.ParseError:
            raise Refused(400, "XML mal formado")

    # ------------------------------------------------------------------ las órdenes
    def _options(self) -> None:
        allow = ", ".join(sorted(READ_METHODS | (WRITE_METHODS if self.share.settings.writable else set())))
        self._send(200, headers={"Allow": allow, "DAV": "1, 2", "MS-Author-Via": "DAV"})

    def _head(self) -> None:
        self._get()

    def _get(self) -> None:
        parts, local = self._target()
        if os.path.isdir(local):
            if self.path.split("?", 1)[0].endswith("/") or not parts:
                self._listing_page(parts, local)
            else:
                self._send(301, headers={"Location": self._href(parts, True)})
            return
        st = os.stat(local)
        etag = _etag(st)
        if self.headers.get("If-None-Match") == etag:
            self._send(304, headers={"ETag": etag})
            return
        size = st.st_size
        span = parse_range(self.headers.get("Range", ""), size) if self.headers.get("Range") else None
        if span is False:
            self._send(416, headers={"Content-Range": f"bytes */{size}"})
            return
        start, end = span if span else (0, size - 1)
        length = max(0, end - start + 1)
        self.send_response(206 if span else 200)
        self.send_header("Content-Type", mimetypes.guess_type(local)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Last-Modified", _http_date(st.st_mtime))
        self.send_header("ETag", etag)
        self.send_header("Accept-Ranges", "bytes")
        if span:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD" or length == 0:
            return
        share, client = self.share, self.client
        share._begin(client, "/" + "/".join(parts), False, length)
        complete = False
        try:
            with open(local, "rb") as source:
                source.seek(start)
                left = length
                while left > 0:
                    piece = source.read(min(CHUNK, left))
                    if not piece:
                        break
                    self.wfile.write(piece)
                    left -= len(piece)
                    client.transferred += len(piece)
            complete = left == 0
        finally:
            share._end(client, complete)

    def _listing_page(self, parts: list[str], local: str) -> None:
        """Para el navegador: la lista de la carpeta, con enlaces para entrar y descargar."""
        rows = []
        if parts:
            rows.append(f'<tr><td><a href="{html.escape(self._href(parts[:-1], True))}">⬑ ..</a></td><td></td><td></td></tr>')
        for name, is_dir, st in self._entries(local):
            href = html.escape(self._href(parts + [name], is_dir))
            size = "" if is_dir else _human_size(st.st_size)
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            icon = "📁 " if is_dir else ""
            rows.append(f'<tr><td><a href="{href}">{icon}{html.escape(name)}{"/" if is_dir else ""}</a></td>'
                        f'<td class="n">{size}</td><td class="n">{when}</td></tr>')
        title = html.escape("/" + "/".join(parts))
        page = (f'<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                f"<title>{title}</title><style>body{{font-family:sans-serif;margin:1em}}table{{border-collapse:collapse;width:100%}}"
                f"td{{padding:.45em .6em;border-bottom:1px solid #ddd}}td.n{{text-align:right;white-space:nowrap;color:#555}}"
                f"a{{text-decoration:none}}</style></head><body><h3>{title}</h3><table>{''.join(rows)}</table></body></html>")
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def _entries(self, local: str):
        """Lo que hay en una carpeta, sin los enlaces que llevan fuera ni, si así se comparte, los ocultos: carpetas primero, por nombre."""
        found = []
        try:
            with os.scandir(local) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink() and not base.inside(self.share.root, entry.path):
                            continue
                        if not base.visible(local, entry.name, self.share.settings.show_hidden):
                            continue
                        st = entry.stat()
                        found.append((entry.name, entry.is_dir(), st))
                    except OSError:
                        continue
        except OSError:
            pass
        return sorted(found, key=lambda item: (not item[1], item[0].casefold()))

    def _propfind(self) -> None:
        parts, local = self._target()
        depth = self.headers.get("Depth", "infinity").strip().lower()
        if depth not in ("0", "1"):
            body = (f'<?xml version="1.0" encoding="utf-8"?><D:error xmlns:D="{DAV}"><D:propfind-finite-depth/></D:error>').encode()
            self._read_body()
            self._send(403, body, 'application/xml; charset="utf-8"')
            return
        request = self._xml()
        mode, wanted = "allprop", []
        if request is not None:
            if request.find(f"{{{DAV}}}propname") is not None:
                mode = "propname"
            elif request.find(f"{{{DAV}}}prop") is not None:
                mode = "prop"
                wanted = [child.tag for child in request.find(f"{{{DAV}}}prop")]
        resources = [(parts, local, os.path.isdir(local), os.stat(local))]
        if depth == "1" and resources[0][2]:
            resources += [(parts + [name], os.path.join(local, name), is_dir, st) for name, is_dir, st in self._entries(local)]
        root = ET.Element(f"{{{DAV}}}multistatus")
        for item_parts, _path, is_dir, st in resources:
            response = ET.SubElement(root, f"{{{DAV}}}response")
            ET.SubElement(response, f"{{{DAV}}}href").text = self._href(item_parts, is_dir)
            props = self._properties(item_parts, is_dir, st)
            found, missing = ET.Element(f"{{{DAV}}}prop"), ET.Element(f"{{{DAV}}}prop")
            if mode == "prop":
                for tag in wanted:
                    builder = props.get(tag)
                    builder(ET.SubElement(found, tag)) if builder else ET.SubElement(missing, tag)
            else:
                for tag, builder in props.items():
                    element = ET.SubElement(found, tag)
                    if mode == "allprop":
                        builder(element)
            for prop, status in ((found, "200 OK"), (missing, "404 Not Found")):
                if len(prop):
                    propstat = ET.SubElement(response, f"{{{DAV}}}propstat")
                    propstat.append(prop)
                    ET.SubElement(propstat, f"{{{DAV}}}status").text = f"HTTP/1.1 {status}"
        self._send(207, b'<?xml version="1.0" encoding="utf-8"?>' + ET.tostring(root, encoding="utf-8", xml_declaration=False),
                   'application/xml; charset="utf-8"')

    def _properties(self, parts: list[str], is_dir: bool, st: os.stat_result) -> dict:
        def text(value):
            return lambda element: setattr(element, "text", value)

        def collection(element):
            if is_dir:
                ET.SubElement(element, f"{{{DAV}}}collection")

        def supported(element):
            for scope in ("exclusive", "shared"):
                entry = ET.SubElement(element, f"{{{DAV}}}lockentry")
                ET.SubElement(ET.SubElement(entry, f"{{{DAV}}}lockscope"), f"{{{DAV}}}{scope}")
                ET.SubElement(ET.SubElement(entry, f"{{{DAV}}}locktype"), f"{{{DAV}}}write")

        props = {
            f"{{{DAV}}}displayname": text(parts[-1] if parts else os.path.basename(self.share.root.rstrip(os.sep)) or "/"),
            f"{{{DAV}}}resourcetype": collection,
            f"{{{DAV}}}getlastmodified": text(_http_date(st.st_mtime)),
            f"{{{DAV}}}creationdate": text(_iso_date(getattr(st, "st_birthtime", st.st_ctime))),
            f"{{{DAV}}}supportedlock": supported,
            f"{{{DAV}}}lockdiscovery": lambda element: None,
        }
        if not is_dir:
            props[f"{{{DAV}}}getcontentlength"] = text(str(st.st_size))
            props[f"{{{DAV}}}getcontenttype"] = text(mimetypes.guess_type(parts[-1] if parts else "")[0] or "application/octet-stream")
            props[f"{{{DAV}}}getetag"] = text(_etag(st))
        return props

    def _proppatch(self) -> None:
        """Windows manda las fechas del archivo que copia: la de modificación se aplica; lo demás se acepta sin guardarlo."""
        parts, local = self._target()
        request = self._xml()
        names = []
        if request is not None:
            for prop in request.iter(f"{{{DAV}}}prop"):
                for child in prop:
                    names.append(child.tag)
                    if child.tag.endswith("}Win32LastModifiedTime") or child.tag == f"{{{DAV}}}getlastmodified":
                        try:
                            when = email.utils.parsedate_to_datetime((child.text or "").strip()).timestamp()
                            os.utime(local, (os.stat(local).st_atime, when))
                        except (TypeError, ValueError, OverflowError, OSError):
                            pass
        root = ET.Element(f"{{{DAV}}}multistatus")
        response = ET.SubElement(root, f"{{{DAV}}}response")
        ET.SubElement(response, f"{{{DAV}}}href").text = self._href(parts, os.path.isdir(local))
        propstat = ET.SubElement(response, f"{{{DAV}}}propstat")
        prop = ET.SubElement(propstat, f"{{{DAV}}}prop")
        for tag in names:
            ET.SubElement(prop, tag)
        ET.SubElement(propstat, f"{{{DAV}}}status").text = "HTTP/1.1 200 OK"
        self._send(207, b'<?xml version="1.0" encoding="utf-8"?>' + ET.tostring(root, encoding="utf-8"), 'application/xml; charset="utf-8"')

    def _put(self) -> None:
        parts, local = self._target()
        if not parts or os.path.isdir(local):
            raise Refused(405, "es una carpeta")
        if not os.path.isdir(os.path.dirname(local)):
            raise Refused(409, "no existe la carpeta")
        existed = os.path.lexists(local)
        if existed and os.path.islink(local):
            raise Refused(403, "es un enlace")
        share, client = self.share, self.client
        temporary = os.path.join(os.path.dirname(local), f".{os.path.basename(local)}.{secrets.token_hex(4)}.subiendo")
        share._begin(client, "/" + "/".join(parts), True)
        complete = False
        try:
            with open(temporary, "wb") as target:
                for piece in self._chunks():
                    target.write(piece)
                    client.transferred += len(piece)
            os.replace(temporary, local)
            complete = True
        finally:
            share._end(client, complete)
            if not complete:
                try:
                    os.remove(temporary)
                except OSError:
                    pass
        self._send(204 if existed else 201)

    def _delete(self) -> None:
        parts, local = self._target()
        if not parts:
            raise Refused(403, "la carpeta compartida no se borra")
        if os.path.isdir(local) and not os.path.islink(local):
            shutil.rmtree(local)
        else:
            os.remove(local)
        self._send(204)

    def _mkcol(self) -> None:
        parts, local = self._target()
        if self._body_left:
            raise Refused(415, "MKCOL no lleva cuerpo")
        if not parts or os.path.lexists(local):
            raise Refused(405, "ya existe")
        if not os.path.isdir(os.path.dirname(local)):
            raise Refused(409, "no existe la carpeta")
        os.mkdir(local)
        self._send(201)

    def _destination(self) -> tuple[list[str], str]:
        header = self.headers.get("Destination", "")
        if not header:
            raise Refused(400, "falta Destination")
        parts = self._parts(urllib.parse.urlsplit(header).path)
        if not parts:
            raise Refused(403, "destino no válido")
        return parts, self._local(parts, must_exist=False)

    def _copy(self) -> None:
        self._copy_or_move(move=False)

    def _move(self) -> None:
        self._copy_or_move(move=True)

    def _copy_or_move(self, move: bool) -> None:
        parts, local = self._target()
        target_parts, target = self._destination()
        if not parts:
            raise Refused(403, "la carpeta compartida no se mueve")
        if target_parts[:len(parts)] == parts:
            raise Refused(403, "dentro de sí misma")
        if not os.path.isdir(os.path.dirname(target)):
            raise Refused(409, "no existe la carpeta de destino")
        existed = os.path.lexists(target)
        if existed:
            if self.headers.get("Overwrite", "T").strip().upper() == "F":
                raise Refused(412, "ya existe")
            if os.path.isdir(target) and not os.path.islink(target):
                shutil.rmtree(target)
            else:
                os.remove(target)
        if move:
            os.replace(local, target)
        elif os.path.isdir(local) and not os.path.islink(local):
            if self.headers.get("Depth", "infinity").strip() == "0":
                os.mkdir(target)
            else:
                shutil.copytree(local, target, symlinks=True)
        else:
            shutil.copy2(local, target, follow_symlinks=False)
        self._send(204 if existed else 201)

    def _lock(self) -> None:
        """Sin bloqueos, Windows y macOS montan la carpeta solo para leer. Se conceden siempre (quien comparte es una persona, no un
        grupo editando a la vez) y se recuerdan para poder refrescarlos."""
        parts, local = self._target()
        request = self._xml()
        share = self.share
        try:
            seconds = min(LOCK_SECONDS, int(re.search(r"Second-(\d+)", self.headers.get("Timeout", "")).group(1)))
        except (AttributeError, ValueError):
            seconds = LOCK_SECONDS
        created = False
        if request is None:  # refrescar uno que ya tiene
            found = re.search(r"<?(opaquelocktoken:[0-9a-f-]+)>?", self.headers.get("If", ""))
            token = found.group(1) if found else ""
            if token not in share.locks:
                raise Refused(412, "bloqueo desconocido")
        else:
            token = f"opaquelocktoken:{uuid.uuid4()}"
            if not os.path.lexists(local):
                if not os.path.isdir(os.path.dirname(local)):
                    raise Refused(409, "no existe la carpeta")
                open(local, "ab").close()  # bloquear un nombre nuevo crea el archivo vacío
                created = True
        share.locks[token] = (local, time.monotonic() + seconds)
        root = ET.Element(f"{{{DAV}}}prop")
        active = ET.SubElement(ET.SubElement(root, f"{{{DAV}}}lockdiscovery"), f"{{{DAV}}}activelock")
        ET.SubElement(ET.SubElement(active, f"{{{DAV}}}locktype"), f"{{{DAV}}}write")
        ET.SubElement(ET.SubElement(active, f"{{{DAV}}}lockscope"), f"{{{DAV}}}exclusive")
        ET.SubElement(active, f"{{{DAV}}}depth").text = "0"
        ET.SubElement(active, f"{{{DAV}}}timeout").text = f"Second-{seconds}"
        ET.SubElement(ET.SubElement(active, f"{{{DAV}}}locktoken"), f"{{{DAV}}}href").text = token
        ET.SubElement(ET.SubElement(active, f"{{{DAV}}}lockroot"), f"{{{DAV}}}href").text = self._href(parts, os.path.isdir(local))
        self._send(201 if created else 200, b'<?xml version="1.0" encoding="utf-8"?>' + ET.tostring(root, encoding="utf-8"),
                   'application/xml; charset="utf-8"', {"Lock-Token": f"<{token}>"})

    def _unlock(self) -> None:
        self._target()
        token = self.headers.get("Lock-Token", "").strip().strip("<>")
        self.share.locks.pop(token, None)
        self._send(204)


def _human_size(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return str(value)
