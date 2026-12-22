"""Compartir por WebDAV: lo que se ve, lo que no, quién entra y qué se puede cambiar. El cliente es el de la biblioteca estándar
(urllib, con su autenticación Digest), no uno hecho a medida del servidor."""
import http.client
import os
import socket
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

import pytest

from directory_commander_tux_tux.core import share_server, share_webdav
from tests.test_share import PASSWORD, USER, fast, no_programs, shared, start  # noqa: F401 - fixtures
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures

DAV = "{DAV:}"


def opener(share, user=USER, password=PASSWORD):
    manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    manager.add_password(None, f"http://127.0.0.1:{share.settings.port}/", user, password)
    return urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(manager))


def call(share, method, path, body=None, headers=None, user=USER, password=PASSWORD):
    """(estado, cabeceras, cuerpo). Los errores HTTP también vuelven como respuesta."""
    request = urllib.request.Request(f"http://127.0.0.1:{share.settings.port}{path}", data=body, method=method, headers=headers or {})
    try:
        with opener(share, user, password).open(request, timeout=10) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def names(body):
    tree = ET.fromstring(body)
    return sorted(response.find(f"{DAV}href").text for response in tree.iter(f"{DAV}response"))


@pytest.fixture
def dav(tmp_path, shared, fast):  # noqa: F811
    share, events = start(tmp_path, shared, "webdav")
    yield share, events
    share.stop()


@pytest.fixture
def writable_dav(tmp_path, shared, fast):  # noqa: F811
    share, events = start(tmp_path, shared, "webdav", writable=True)
    yield share, events
    share.stop()


# ------------------------------------------------------------------ ver
def test_webdav_lists_only_the_folder(dav):
    share, events = dav
    status, headers, body = call(share, "PROPFIND", "/", headers={"Depth": "1"})
    assert status == 207
    assert names(body) == ["/", "/a.txt", "/sub/"]  # el enlace que lleva fuera no aparece
    tree = ET.fromstring(body)
    a_txt = next(r for r in tree.iter(f"{DAV}response") if r.find(f"{DAV}href").text == "/a.txt")
    assert a_txt.find(f".//{DAV}getcontentlength").text == "4"
    sub = next(r for r in tree.iter(f"{DAV}response") if r.find(f"{DAV}href").text == "/sub/")
    assert sub.find(f".//{DAV}resourcetype/{DAV}collection") is not None
    assert share_server.LOGIN in [kind for kind, _ in events.events]


def test_webdav_asks_only_for_what_the_client_wants(dav):
    share, _events = dav
    body = b'<?xml version="1.0"?><D:propfind xmlns:D="DAV:"><D:prop><D:getcontentlength/><D:quota-used-bytes/></D:prop></D:propfind>'
    status, _headers, answer = call(share, "PROPFIND", "/a.txt", body, {"Depth": "0", "Content-Type": "application/xml"})
    tree = ET.fromstring(answer)
    statuses = {propstat.find(f"{DAV}status").text: [child.tag for child in propstat.find(f"{DAV}prop")] for propstat in tree.iter(f"{DAV}propstat")}
    assert status == 207
    assert statuses == {"HTTP/1.1 200 OK": [f"{DAV}getcontentlength"], "HTTP/1.1 404 Not Found": [f"{DAV}quota-used-bytes"]}


def test_webdav_does_not_list_everything_at_once(dav):
    share, _events = dav
    status, _headers, body = call(share, "PROPFIND", "/", headers={"Depth": "infinity"})
    assert status == 403 and b"propfind-finite-depth" in body


def test_webdav_downloads_a_file_and_a_part_of_it(dav):
    share, events = dav
    status, headers, body = call(share, "GET", "/a.txt")
    assert (status, body) == (200, b"hola") and headers["Accept-Ranges"] == "bytes"
    status, headers, body = call(share, "GET", "/a.txt", headers={"Range": "bytes=1-2"})
    assert (status, body, headers["Content-Range"]) == (206, b"ol", "bytes 1-2/4")
    status, _headers, _body = call(share, "GET", "/a.txt", headers={"Range": "bytes=9-"})
    assert status == 416
    assert (share_server.SENT, "/a.txt") in events.events


def test_webdav_gives_the_browser_a_page(dav, shared):  # noqa: F811
    share, _events = dav
    (shared / "con espacio & más.txt").write_bytes(b"x")
    status, headers, body = call(share, "GET", "/")
    page = body.decode("utf-8")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert 'href="/sub/"' in page and 'href="/a.txt"' in page
    assert 'href="/con%20espacio%20%26%20m%C3%A1s.txt"' in page and "con espacio &amp; más.txt" in page
    assert "enlace" not in page
    status, headers, _body = call(share, "GET", "/sub")
    assert status == 200  # urllib sigue la redirección a /sub/


# ------------------------------------------------------------------ no salir de la carpeta
@pytest.mark.parametrize("path", ["/../fuera/secreto.txt", "/%2e%2e/fuera/secreto.txt", "/sub/..%2f..%2ffuera%2fsecreto.txt", "/a.txt%00"])
def test_webdav_does_not_leave_the_folder(dav, path):
    share, _events = dav
    status, _headers, body = call(share, "GET", path)
    assert status in (403, 404) and b"secreto" not in body


@pytest.mark.skipif(sys.platform == "win32", reason="los enlaces necesitan permisos especiales en Windows")
def test_webdav_does_not_follow_links_outside(dav):
    share, _events = dav
    status, _headers, body = call(share, "GET", "/enlace/secreto.txt")
    assert status == 403 and b"secreto" not in body


def test_webdav_refuses_windows_names_that_would_leave_the_folder(monkeypatch, dav):
    share, _events = dav
    monkeypatch.setattr(share_server, "safe_name", lambda part, windows=True: share_server._WINDOWS_DEVICES.isdisjoint({part.casefold()}) and ":" not in part and "\\" not in part)
    for path in ("/C:%5Cfuera", "/nul", "/sub%5C..%5C..%5Cfuera"):
        assert call(share, "GET", path)[0] == 403, path


# ------------------------------------------------------------------ quién entra
def test_webdav_asks_for_the_password(dav):
    share, _events = dav
    connection = http.client.HTTPConnection("127.0.0.1", share.settings.port, timeout=10)
    connection.request("PROPFIND", "/", headers={"Depth": "0"})
    response = connection.getresponse()
    response.read()
    assert response.status == 401
    challenge = response.headers["WWW-Authenticate"]
    assert challenge.startswith("Digest ") and 'qop="auth"' in challenge
    connection.close()


def test_webdav_wrong_passwords_get_the_address_blocked(dav):
    share, events = dav
    for _ in range(share_server.MAX_FAILURES):  # urllib repite solo con la contraseña mala: puede gastar varios intentos en una llamada
        try:
            assert call(share, "GET", "/a.txt", password="mala")[0] == 401
        except (urllib.error.URLError, ConnectionError, http.client.HTTPException):
            break
    assert events.kinds().count(share_server.LOGIN_FAILED) >= share_server.MAX_FAILURES
    with pytest.raises((urllib.error.URLError, ConnectionError, http.client.HTTPException)):
        call(share, "GET", "/a.txt")  # ni con la buena: la dirección está bloqueada
    assert (share_server.REFUSED, "banned") in events.events


def test_webdav_an_old_nonce_is_renewed_without_counting_as_a_failure(dav, monkeypatch):
    share, events = dav
    monkeypatch.setattr(share_webdav, "NONCE_SECONDS", -1)  # todos viejos
    status = call(share, "GET", "/a.txt")[0]
    assert status == 401 and share_server.LOGIN_FAILED not in events.kinds()


def test_webdav_refuses_addresses_outside_the_local_network(tmp_path, shared, monkeypatch):  # noqa: F811
    monkeypatch.setattr(share_server, "is_local_address", lambda address: False)
    share, events = start(tmp_path, shared, "webdav")
    try:
        with pytest.raises((urllib.error.URLError, ConnectionError, http.client.HTTPException)):
            call(share, "GET", "/a.txt")
        assert (share_server.REFUSED, "not_local") in events.events
    finally:
        share.stop()


def test_webdav_anonymous_only_reads(tmp_path, shared, fast):  # noqa: F811
    share, _events = start(tmp_path, shared, "webdav", anonymous=True, writable=True)
    try:
        connection = http.client.HTTPConnection("127.0.0.1", share.settings.port, timeout=10)
        connection.request("GET", "/a.txt")
        response = connection.getresponse()
        assert (response.status, response.read()) == (200, b"hola")
        connection.request("PUT", "/nuevo.txt", body=b"x")
        response = connection.getresponse()
        response.read()
        assert response.status == 401 and not (shared / "nuevo.txt").exists()
        connection.close()
        assert call(share, "PUT", "/nuevo.txt", b"con clave")[0] == 201  # con la contraseña, sí
    finally:
        share.stop()


# ------------------------------------------------------------------ cambiar
def test_webdav_read_only_refuses_every_change(dav, shared):  # noqa: F811
    share, _events = dav
    for method, path, extra in (("PUT", "/b.txt", {}), ("DELETE", "/a.txt", {}), ("MKCOL", "/nueva", {}),
                                ("MOVE", "/a.txt", {"Destination": "/b.txt"}), ("COPY", "/a.txt", {"Destination": "/b.txt"}),
                                ("LOCK", "/a.txt", {}), ("PROPPATCH", "/a.txt", {})):
        assert call(share, method, path, b"x" if method == "PUT" else None, extra)[0] == 403, method
    assert sorted(os.listdir(shared)) == sorted(["a.txt", "sub"] + (["enlace"] if sys.platform != "win32" else []))
    status, headers, _body = call(share, "OPTIONS", "/")
    assert "PUT" not in headers["Allow"] and headers["DAV"] == "1, 2"


def test_webdav_writable_changes_files(writable_dav, shared):  # noqa: F811
    share, events = writable_dav
    assert call(share, "PUT", "/sub/nuevo.txt", b"contenido")[0] == 201
    assert (shared / "sub" / "nuevo.txt").read_bytes() == b"contenido"
    assert call(share, "PUT", "/sub/nuevo.txt", b"otro")[0] == 204
    assert (share_server.RECEIVED, "/sub/nuevo.txt") in events.events
    assert call(share, "MKCOL", "/nueva")[0] == 201 and (shared / "nueva").is_dir()
    assert call(share, "MKCOL", "/nueva")[0] == 405
    assert call(share, "MKCOL", "/no/existe")[0] == 409
    assert call(share, "COPY", "/sub/nuevo.txt", headers={"Destination": f"http://127.0.0.1:{share.settings.port}/nueva/copia.txt"})[0] == 201
    assert (shared / "nueva" / "copia.txt").read_bytes() == b"otro"
    assert call(share, "MOVE", "/nueva/copia.txt", headers={"Destination": "/movida%20%C3%B1.txt"})[0] == 201
    assert (shared / "movida ñ.txt").read_bytes() == b"otro" and not (shared / "nueva" / "copia.txt").exists()
    assert call(share, "MOVE", "/a.txt", headers={"Destination": "/movida%20%C3%B1.txt", "Overwrite": "F"})[0] == 412
    assert call(share, "MOVE", "/nueva", headers={"Destination": "/nueva/dentro"})[0] == 403
    assert call(share, "DELETE", "/nueva")[0] == 204 and not (shared / "nueva").exists()
    assert call(share, "DELETE", "/")[0] == 403
    assert call(share, "MOVE", "/a.txt", headers={"Destination": "/../fuera/a.txt"})[0] == 403
    assert not [name for name in os.listdir(shared / "sub") if name.endswith(".subiendo")]


def test_webdav_upload_in_chunks_like_the_mac_finder(writable_dav, shared):  # noqa: F811
    share, _events = writable_dav
    pieces = [b"uno-", b"dos-", b"tres"]  # una lista, no un generador: urllib la vuelve a mandar al repetir con la contraseña
    status = call(share, "PUT", "/trozos.bin", pieces, {"Transfer-Encoding": "chunked"})[0]
    assert status == 201 and (shared / "trozos.bin").read_bytes() == b"uno-dos-tres"


def test_webdav_locks_so_windows_and_mac_mount_it_writable(writable_dav, shared):  # noqa: F811
    share, _events = writable_dav
    body = (b'<?xml version="1.0"?><D:lockinfo xmlns:D="DAV:"><D:lockscope><D:exclusive/></D:lockscope>'
            b'<D:locktype><D:write/></D:locktype><D:owner>yo</D:owner></D:lockinfo>')
    status, headers, answer = call(share, "LOCK", "/bloqueado.txt", body, {"Timeout": "Second-60"})
    assert status == 201 and (shared / "bloqueado.txt").exists()  # bloquear un nombre nuevo crea el archivo vacío
    token = headers["Lock-Token"].strip("<>")
    assert token.startswith("opaquelocktoken:") and token.encode() in answer
    assert call(share, "LOCK", "/bloqueado.txt", None, {"If": f"(<{token}>)"})[0] == 200  # refrescarlo
    assert call(share, "UNLOCK", "/bloqueado.txt", None, {"Lock-Token": f"<{token}>"})[0] == 204
    assert token not in share.locks


def test_webdav_keeps_the_date_windows_sends(writable_dav, shared):  # noqa: F811
    share, _events = writable_dav
    body = (b'<?xml version="1.0"?><D:propertyupdate xmlns:D="DAV:" xmlns:Z="urn:schemas-microsoft-com:"><D:set><D:prop>'
            b"<Z:Win32LastModifiedTime>Wed, 01 Jan 2020 10:00:00 GMT</Z:Win32LastModifiedTime></D:prop></D:set></D:propertyupdate>")
    assert call(share, "PROPPATCH", "/a.txt", body)[0] == 207
    assert abs(os.stat(shared / "a.txt").st_mtime - 1577872800) < 2


# ------------------------------------------------------------------ echar y dejar de compartir
def test_webdav_kick_blocks_the_address_and_stop_closes(tmp_path, shared, fast):  # noqa: F811
    share, events = start(tmp_path, shared, "webdav")
    try:
        assert call(share, "GET", "/a.txt")[0] == 200
        [client] = share.clients()
        assert client.address == "127.0.0.1" and client.user == USER
        share.kick(client.id)
        assert share.clients() == [] and share_server.DISCONNECTED in events.kinds()
        with pytest.raises((urllib.error.URLError, ConnectionError, http.client.HTTPException)):
            call(share, "GET", "/a.txt")
    finally:
        share.stop()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", share.settings.port), timeout=2).close()


def test_webdav_forgets_who_stopped_asking(dav, monkeypatch):
    share, events = dav
    assert call(share, "GET", "/a.txt")[0] == 200
    assert len(share.clients()) == 1
    monkeypatch.setattr(share_webdav, "IDLE_SECONDS", 0)
    time.sleep(0.05)
    share._forget_idle()
    assert share.clients() == [] and share_server.DISCONNECTED in events.kinds()


# ------------------------------------------------------------------ desde la ventana
def test_sharing_by_webdav_from_the_window(window, tree, monkeypatch, fast):  # noqa: F811
    from directory_commander_tux_tux.ui import main_window, share as share_ui

    def run(dialog):
        dialog.protocol.setCurrentIndex(dialog.protocol.findData("webdav"))
        assert dialog.anonymous.isVisible() or not dialog.isVisible()
        assert "WebDAV no cifra" in dialog.notice.text()
        dialog.anonymous.setChecked(True)
        dialog.port.setValue(share_server.free_port(dialog.port.value() + 5000))
        return share_ui.QDialog.DialogCode.Accepted
    monkeypatch.setattr(main_window.ShareDialog, "exec", run)
    left, _right = tree
    view = window.groups[0].current
    window._view_activated(view)
    window.run_command("Set SHARE=Folder")
    [share] = window.shares.shares
    assert share.settings.protocol == "webdav" and share.settings.anonymous and not share.settings.writable
    panel = window.shares_panel
    addresses = [panel.addresses.item(row).text() for row in range(panel.addresses.count())]
    assert addresses and all(address.startswith("http://") and address.endswith(f":{share.settings.port}/") for address in addresses)
    assert "webdav://" in panel.details.text() and "Conectar a unidad de red" in panel.details.text()
    assert not panel.qr.isHidden() and not panel.qr.pixmap().isNull()  # el QR de la dirección elegida, para la cámara del móvil
    connection = http.client.HTTPConnection("127.0.0.1", share.settings.port, timeout=10)
    connection.request("GET", "/")  # el navegador, sin contraseña: es anónimo
    response = connection.getresponse()
    assert response.status == 200 and b"<table>" in response.read()
    connection.close()
    assert wait_until(lambda: panel.clients.rowCount() == 1)
    window._confirm = lambda *a, **k: True
    window.run_command("Set SHARE=Off")
    assert window.shares.shares == []


def test_webdav_shows_names_as_they_are(writable_dav):
    share, events = writable_dav
    assert call(share, "PUT", "/con%20espacio%20%C3%B1.txt", b"x")[0] == 201
    assert (share_server.RECEIVED, "/con espacio ñ.txt") in events.events  # en el panel, no «%20»


def test_webdav_hides_hidden_files_unless_asked(tmp_path, shared, fast):  # noqa: F811
    from tests.test_share import make_hidden
    name = make_hidden(shared)
    for show_hidden in (False, True):
        share, _events = start(tmp_path, shared, "webdav", show_hidden=show_hidden)
        try:
            listed = names(call(share, "PROPFIND", "/", headers={"Depth": "1"})[2])
            page = call(share, "GET", "/")[2].decode("utf-8")
            assert call(share, "GET", "/" + name)[2] == b"oculto"  # con su nombre, se abre igual
        finally:
            share.stop()
        assert ("/" + name in listed) == show_hidden and (name in page) == show_hidden
