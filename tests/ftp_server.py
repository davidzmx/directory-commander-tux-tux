"""Un servidor FTP de pruebas dentro del propio proceso, sobre una carpeta. Con `mlst=False` solo da listados de LIST, como los servidores
antiguos; con `cert`, admite FTPS explícito (AUTH TLS) y exige que los archivos también vayan cifrados."""
from __future__ import annotations

import calendar
import datetime
import os
import shutil
import socket
import ssl
import stat
import threading
import time

from tests.sftp_server import PASSWORD, USER  # los mismos que el de SFTP: las respuestas de las pruebas de la ventana los dan


def make_certificate(folder: str) -> tuple[str, str]:
    """Un certificado hecho por uno mismo para 127.0.0.1, como el de un servidor casero: (certificado, clave)."""
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    os.makedirs(folder, exist_ok=True)
    cert_path, key_path = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    with open(cert_path, "wb") as handle:
        handle.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as handle:
        handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert_path, key_path


class FtpServer:
    def __init__(self, root: str, mlst: bool = True, cert: tuple[str, str] | None = None) -> None:
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.mlst = mlst
        self.context = None
        if cert is not None:
            self.context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            self.context.load_cert_chain(*cert)
        self.commands: list[str] = []  # lo que han pedido los clientes, sin las contraseñas
        self.plain_data = 0  # conexiones de datos sin cifrar con FTPS
        self.sessions: list[_Session] = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self._closed = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while not self._closed:
            try:
                sock, _address = self.listener.accept()
            except OSError:
                return
            session = _Session(self, sock)
            self.sessions.append(session)
            threading.Thread(target=session.run, daemon=True).start()

    def drop_connections(self) -> None:
        """Como un servidor que cierra las conexiones calladas: sin avisar."""
        for session in list(self.sessions):
            session.drop()

    def close(self) -> None:
        self._closed = True
        self.listener.close()
        self.drop_connections()


class _Session:
    def __init__(self, server: FtpServer, sock: socket.socket) -> None:
        self.server, self.sock = server, sock
        self.reader = sock.makefile("rb")
        self.cwd = "/"
        self.user = ""
        self.logged = False
        self.protected = False
        self.passive = None
        self.rename_from = None

    def drop(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def reply(self, text: str) -> None:
        self.sock.sendall((text + "\r\n").encode())

    def real(self, path: str) -> str:
        inner = os.path.normpath(os.path.join(self.cwd, path or "")).replace("\\", "/")
        inner = "/" + inner.lstrip("/")
        return os.path.join(self.server.root, inner.lstrip("/"))

    def inner(self, path: str) -> str:
        return "/" + os.path.normpath(os.path.join(self.cwd, path or "")).replace("\\", "/").lstrip("/")

    def run(self) -> None:
        try:
            self.reply("220 Servidor de pruebas")
            while True:
                line = self.reader.readline()
                if not line:
                    return
                text = line.decode().rstrip("\r\n")
                command, _space, argument = text.partition(" ")
                command = command.upper()
                self.server.commands.append(command if command == "PASS" else text)
                if self.handle(command, argument) is False:
                    return
        except (OSError, ValueError):
            pass
        finally:
            self.sock.close()

    # ---------------------------------------------------------------- datos
    def open_passive(self) -> int:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.passive = listener
        return listener.getsockname()[1]

    def data(self):
        listener, self.passive = self.passive, None
        listener.settimeout(10)
        conn, _address = listener.accept()
        listener.close()
        if self.protected:
            conn = self.server.context.wrap_socket(conn, server_side=True)
        elif self.server.context is not None:
            self.server.plain_data += 1
        return conn

    def send_data(self, payload: bytes) -> None:
        self.reply("150 Abriendo la conexión de datos")
        conn = self.data()
        try:
            conn.sendall(payload)
            if self.protected:
                conn = conn.unwrap()
        finally:
            conn.close()
        self.reply("226 Hecho")

    # ---------------------------------------------------------------- listados
    def facts(self, real: str, name: str, kind: str | None = None) -> str:
        st = os.lstat(real)
        if kind is None:
            kind = "OS.unix=symlink" if stat.S_ISLNK(st.st_mode) else "dir" if stat.S_ISDIR(st.st_mode) else "file"
        modify = time.strftime("%Y%m%d%H%M%S", time.gmtime(st.st_mtime))
        return f"type={kind};size={st.st_size};modify={modify};unix.mode=0{stat.S_IMODE(st.st_mode):o}; {name}"

    def list_line(self, real: str, name: str) -> str:
        st = os.lstat(real)
        moment = time.gmtime(st.st_mtime)
        month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[moment.tm_mon - 1]  # en inglés, como los servidores de verdad
        when = f"{month} {moment.tm_mday:02d} " + (f"{moment.tm_hour:02d}:{moment.tm_min:02d}" if time.time() - st.st_mtime < 180 * 86400 else f" {moment.tm_year}")
        shown = f"{name} -> {os.readlink(real)}" if stat.S_ISLNK(st.st_mode) else name
        return f"{stat.filemode(st.st_mode)}    1 ana      ana {st.st_size:>12} {when} {shown}"

    # ---------------------------------------------------------------- órdenes
    def handle(self, command: str, argument: str):
        server = self.server
        if command == "AUTH" and server.context is not None:
            self.reply("234 Adelante")
            self.sock = server.context.wrap_socket(self.sock, server_side=True)
            self.reader = self.sock.makefile("rb")
            return None
        if command == "PBSZ":
            return self.reply("200 PBSZ=0")
        if command == "PROT":
            self.protected = argument.upper() == "P"
            return self.reply("200 Hecho")
        if command == "USER":
            self.user = argument
            if server.context is not None and not isinstance(self.sock, ssl.SSLSocket):
                return self.reply("530 Hay que cifrar antes")
            return self.reply("331 La contraseña")
        if command == "PASS":
            self.logged = self.user == USER and argument == PASSWORD
            return self.reply("230 Dentro" if self.logged else "530 Login incorrect.")
        if command == "QUIT":
            self.reply("221 Adiós")
            return False
        if command == "FEAT":
            lines = ["211-Lo que hay:", " UTF8", " SIZE", " PASV"]
            if server.mlst:
                lines += [" MLST type*;size*;modify*;unix.mode*;", " MFMT"]
            if server.context is not None:
                lines += [" AUTH TLS", " PBSZ", " PROT"]
            return self.reply("\r\n".join(lines + ["211 Fin"]))
        if not self.logged:
            return self.reply("530 Primero identifícate")
        real = self.real(argument) if argument else self.real(".")
        if command in ("TYPE", "OPTS", "NOOP"):
            return self.reply("200 Vale")
        if command == "SYST":
            return self.reply("215 UNIX Type: L8")
        if command == "PWD":
            return self.reply(f'257 "{self.cwd}"')
        if command == "CWD":
            if os.path.isdir(real):
                self.cwd = self.inner(argument)
                return self.reply("250 Vale")
            return self.reply("550 No such file or directory")
        if command == "PASV":
            port = self.open_passive()
            return self.reply(f"227 Entering Passive Mode (127,0,0,1,{port >> 8},{port & 255})")
        if command == "EPSV":
            return self.reply(f"229 Entering Extended Passive Mode (|||{self.open_passive()}|)")
        if command == "LIST":
            target = self.real(" ".join(part for part in argument.split() if not part.startswith("-")) or ".")
            names = sorted(os.listdir(target)) if os.path.isdir(target) else []
            return self.send_data("".join(self.list_line(os.path.join(target, name), name) + "\r\n" for name in names).encode())
        if command == "MLSD" and server.mlst:
            if not os.path.isdir(real):
                return self.reply("550 No such file or directory")
            lines = [self.facts(real, ".", "cdir")] + [self.facts(os.path.join(real, name), name) for name in sorted(os.listdir(real))]
            return self.send_data("".join(line + "\r\n" for line in lines).encode())
        if command == "MLST" and server.mlst:
            if not os.path.lexists(real):
                return self.reply("550 No such file or directory")
            return self.reply(f"250-Datos\r\n {self.facts(real, self.inner(argument))}\r\n250 Fin")
        if command == "SIZE":
            return self.reply(f"213 {os.path.getsize(real)}" if os.path.isfile(real) else "550 No such file or directory")
        if command == "RETR":
            if not os.path.isfile(real):
                return self.reply("550 No such file or directory")
            with open(real, "rb") as handle:
                payload = handle.read()
            self.reply("150 Abriendo la conexión de datos")
            conn = self.data()
            try:
                conn.sendall(payload)
                if self.protected:
                    conn = conn.unwrap()
            except OSError:
                conn.close()
                return self.reply("426 Cortado")
            conn.close()
            return self.reply("226 Hecho")
        if command == "STOR":
            if not os.path.isdir(os.path.dirname(real)):
                return self.reply("553 No such file or directory")
            self.reply("150 Abriendo la conexión de datos")
            conn = self.data()
            with open(real, "wb") as handle:
                while chunk := conn.recv(65536):
                    handle.write(chunk)
            conn.close()
            return self.reply("226 Hecho")
        if command == "DELE":
            if not os.path.isfile(real) and not os.path.islink(real):
                return self.reply("550 No such file or directory")
            os.remove(real)
            return self.reply("250 Borrado")
        if command == "MKD":
            if os.path.lexists(real):
                return self.reply("550 File exists")
            os.mkdir(real)
            return self.reply(f'257 "{self.inner(argument)}" creada')
        if command == "RMD":
            try:
                os.rmdir(real)
            except OSError:
                return self.reply("550 Directory not empty")
            return self.reply("250 Borrada")
        if command == "RNFR":
            if not os.path.lexists(real):
                return self.reply("550 No such file or directory")
            self.rename_from = real
            return self.reply("350 Y el nombre nuevo")
        if command == "RNTO":
            source, self.rename_from = self.rename_from, None
            os.replace(source, real) if not os.path.isdir(real) else shutil.move(source, real)
            return self.reply("250 Renombrado")
        if command == "MFMT" and server.mlst:
            stamp, _space, name = argument.partition(" ")
            moment = calendar.timegm(time.strptime(stamp, "%Y%m%d%H%M%S"))
            target = self.real(name)
            os.utime(target, (moment, moment))
            return self.reply(f"213 Modify={stamp}; {name}")
        return self.reply("502 No implementado")
