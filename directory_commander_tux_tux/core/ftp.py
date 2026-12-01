"""Un servidor FTP o FTPS visto como un canal SFTP: lo que `remote` y `remote_ops` piden a un canal (listar, leer, escribir, renombrar…),
hecho con `ftplib`. Sin Qt.

FTP no tiene una forma común de describir un archivo: si el servidor entiende MLSD/MLST se usa eso, y si no, se lee el listado de LIST
en el formato de Unix o en el de Windows. Las rutas son siempre absolutas: no se depende de la carpeta en la que esté la conexión.
"""
from __future__ import annotations

import calendar
import ftplib
import posixpath
import re
import ssl
import stat
import time
from dataclasses import dataclass
from datetime import datetime

from .i18n import tr

IDLE_CHECK_SECONDS = 60  # los servidores FTP cierran las conexiones calladas: antes de usar una así, se comprueba que siga
# Casi todos los servidores dan los meses en inglés; algunos, en el idioma de su sistema.
_MONTHS = {name: number for names in (("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"),
                                      ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"),
                                      ("jan", "fév", "mar", "avr", "mai", "jui", "jul", "aoû", "sep", "oct", "nov", "déc"),
                                      ("jan", "feb", "mär", "apr", "mai", "jun", "jul", "aug", "sep", "okt", "nov", "dez"),
                                      ("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"))
           for number, name in enumerate(names, 1) if name != "jui"}  # en francés, junio y julio empiezan igual: ese no se adivina
_UNIX_LINE = re.compile(r"^([-dlcbps])([-rwxsStT]{9})\S*\s+\d+\s+\S+(?:\s+\S+)?\s+(\d+)\s+(\w{3})\.?\s+(\d{1,2})\s+(\d{1,2}:\d{2}|\d{4})\s(.*)$")
_DOS_LINE = re.compile(r"^(\d{2})-(\d{2})-(\d{2,4})\s+(\d{1,2}):(\d{2})\s*([AP]M)?\s+(<DIR>|\d+)\s+(.*)$", re.IGNORECASE)
_TYPES = {"-": stat.S_IFREG, "d": stat.S_IFDIR, "l": stat.S_IFLNK, "c": stat.S_IFCHR, "b": stat.S_IFBLK, "p": stat.S_IFIFO, "s": stat.S_IFSOCK}


class LoginFailed(Exception):
    """El servidor no acepta el usuario y la contraseña. `wrong`: se dio una contraseña."""

    def __init__(self, wrong: bool) -> None:
        super().__init__()
        self.wrong = wrong


@dataclass
class Attrs:
    """Como los SFTPAttributes de paramiko, con lo que se usa de ellos."""
    filename: str
    st_mode: int
    st_size: int = 0
    st_mtime: float = 0.0


# ------------------------------------------------------------------ los listados
def _mode_from_permissions(kind: str, permissions: str) -> int:
    mode = _TYPES.get(kind, stat.S_IFREG)
    bits = (stat.S_IRUSR, stat.S_IWUSR, stat.S_IXUSR, stat.S_IRGRP, stat.S_IWGRP, stat.S_IXGRP, stat.S_IROTH, stat.S_IWOTH, stat.S_IXOTH)
    for char, bit in zip(permissions, bits):
        if char not in "-ST":  # S y T: el bit especial sin el de ejecutar
            mode |= bit
    return mode


def _list_time(month: str, day: str, time_or_year: str, now: float) -> float:
    """`ls` da la hora sin el año en lo de los últimos seis meses, y el año sin la hora en lo demás. Se toma como hora universal:
    el listado no dice de qué zona es."""
    number = _MONTHS.get(month.lower())
    if number is None:
        return 0.0
    try:
        if ":" in time_or_year:
            hour, minute = (int(part) for part in time_or_year.split(":"))
            year = time.gmtime(now).tm_year
            moment = calendar.timegm((year, number, int(day), hour, minute, 0))
            if moment > now + 86400:  # sería del futuro: es del año pasado
                moment = calendar.timegm((year - 1, number, int(day), hour, minute, 0))
            return float(moment)
        return float(calendar.timegm((int(time_or_year), number, int(day), 0, 0, 0)))
    except (ValueError, OverflowError):
        return 0.0


def parse_list_line(line: str, now: float | None = None) -> Attrs | None:
    """Una línea de LIST en el formato de Unix o en el de Windows. None si no se entiende, o si es «.» o «..»."""
    now = time.time() if now is None else now
    found = _UNIX_LINE.match(line)
    if found:
        kind, permissions, size, month, day, when, name = found.groups()
        if kind == "l" and " -> " in name:
            name = name.split(" -> ", 1)[0]
        if name in (".", ".."):
            return None
        return Attrs(name, _mode_from_permissions(kind, permissions), int(size), _list_time(month, day, when, now))
    found = _DOS_LINE.match(line)
    if found:
        month, day, year, hour, minute, half, size, name = found.groups()
        hour_number = int(hour) % 12 + (12 if (half or "").upper() == "PM" else 0) if half else int(hour)
        full_year = int(year) + (2000 if int(year) < 70 else 1900) if len(year) == 2 else int(year)
        try:
            moment = float(calendar.timegm((full_year, int(month), int(day), hour_number, int(minute), 0)))
        except (ValueError, OverflowError):
            moment = 0.0
        if size.upper() == "<DIR>":
            return Attrs(name, stat.S_IFDIR | 0o755, 0, moment)
        return Attrs(name, stat.S_IFREG | 0o644, int(size), moment)
    return None


def _fact_time(value: str) -> float:
    """YYYYMMDDHHMMSS[.sss] en hora universal, como manda MLSD."""
    try:
        moment = datetime.strptime(value[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return 0.0
    return float(calendar.timegm(moment.timetuple()))


def attrs_from_facts(name: str, facts: dict) -> Attrs | None:
    """Lo que da MLSD o MLST de un archivo. None para la carpeta misma y la de arriba."""
    facts = {key.lower(): value for key, value in facts.items()}
    kind = facts.get("type", "file").lower()
    if kind in ("cdir", "pdir") or name in (".", ".."):
        return None
    if kind == "dir":
        mode = stat.S_IFDIR
    elif kind.startswith("os.unix=symlink") or kind.startswith("os.unix=slink"):
        mode = stat.S_IFLNK
    else:
        mode = stat.S_IFREG
    try:
        mode |= int(facts["unix.mode"], 8) & 0o7777
    except (KeyError, ValueError):
        mode |= 0o755 if mode == stat.S_IFDIR else 0o644
    try:
        size = int(facts.get("size") or facts.get("sizd") or 0)
    except ValueError:
        size = 0
    return Attrs(name, mode, 0 if stat.S_ISDIR(mode) else size, _fact_time(facts.get("modify", "")))


def _parse_facts(text: str) -> tuple[str, dict]:
    """`type=file;size=12;modify=…; nombre`: los datos y el nombre."""
    facts_text, _space, name = text.partition(" ")
    facts = {}
    for fact in facts_text.split(";"):
        key, sep, value = fact.partition("=")
        if sep:
            facts[key] = value
    return name, facts


# ------------------------------------------------------------------ la conexión
class _TlsFtp(ftplib.FTP_TLS):
    """Las conexiones de datos reutilizan la sesión TLS de la de control: muchos servidores (vsftpd, por ejemplo) no aceptan otra cosa."""

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size


class FtpClient:
    """Una conexión de control con el servidor. Ofrece lo que se usa de un canal SFTP de paramiko; los errores son OSError,
    y uno de la propia conexión (corte, tiempo agotado) la deja cerrada para que quien la usa lo note en `connected`."""

    def __init__(self, host: str, port: int, user: str, password: str | None, tls: bool, verify: bool, timeout: float) -> None:
        self.host = host
        self.tls = tls
        if tls:
            context = ssl.create_default_context()
            if not verify:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            self.ftp = _TlsFtp(context=context, timeout=timeout)
        else:
            self.ftp = ftplib.FTP(timeout=timeout)
        self.ftp.encoding = "utf-8"
        self.connected = False
        self.last_used = time.monotonic()
        try:
            self.ftp.connect(host, port, timeout=timeout)
            if tls:
                self.ftp.auth()
        except ssl.SSLCertVerificationError as exc:
            self._drop()
            raise OSError(tr("El certificado de {host} no es de confianza ({exc}). Si sabes que el servidor es el tuyo, "
                             "desactiva «Comprobar el certificado» en su perfil.", host=host, exc=exc.verify_message or exc)) from exc
        except ftplib.error_perm as exc:
            self._drop()
            raise OSError(tr("El servidor no admite FTPS: {exc}", exc=exc)) from exc
        except (OSError, EOFError, ftplib.Error) as exc:
            self._drop()
            raise OSError(tr("No se pudo conectar con {host}: {exc}", host=host, exc=exc or exc.__class__.__name__)) from exc
        try:
            self.ftp.login(user, password or "")
        except ftplib.error_perm as exc:
            self._drop()
            if str(exc).startswith("530"):
                raise LoginFailed(bool(password)) from exc
            raise OSError(tr("El servidor no acepta la conexión: {exc}", exc=exc)) from exc
        except (OSError, EOFError, ftplib.Error) as exc:
            self._drop()
            raise OSError(tr("No se pudo conectar con {host}: {exc}", host=host, exc=exc or exc.__class__.__name__)) from exc
        self.connected = True
        try:
            if tls:
                self.ftp.prot_p()  # los archivos también cifrados, no solo las órdenes
            self.features = self._features()
            if "UTF8" in self.features:
                self._do(lambda: self.ftp.sendcmd("OPTS UTF8 ON"), quiet=True)
            self.binary()
        except OSError:
            self.close()
            raise

    def _features(self) -> set[str]:
        try:
            reply = self.ftp.sendcmd("FEAT")
        except ftplib.Error:
            return set()
        return {line.strip().split(" ")[0].upper() for line in reply.splitlines()[1:-1] if line.strip()}

    # ---------------------------------------------------------------- errores
    def _drop(self) -> None:
        self.connected = False
        try:
            self.ftp.close()
        except Exception:
            pass

    def _do(self, action, quiet: bool = False):
        """Ejecuta una orden y traduce sus errores. Con `quiet`, una negativa del servidor no es un error."""
        self.last_used = time.monotonic()
        try:
            return action()
        except ftplib.error_perm as exc:
            if quiet:
                return None
            text = str(exc)
            if text.startswith("550") and any(word in text.lower() for word in ("not found", "no such", "not exist", "doesn't exist")):
                raise FileNotFoundError(text) from None
            raise PermissionError(text) if "denied" in text.lower() or "permission" in text.lower() else OSError(text) from None
        except ftplib.error_temp as exc:
            if str(exc).startswith("421"):  # el servidor cierra la conexión
                self._drop()
                raise EOFError(str(exc)) from None
            if quiet:
                return None
            raise OSError(str(exc)) from None
        except (ftplib.error_reply, ftplib.error_proto) as exc:
            self._drop()
            raise OSError(str(exc)) from None
        except (EOFError, TimeoutError, ConnectionError, ssl.SSLError):
            self._drop()
            raise
        except OSError:
            self._drop()  # un error del propio socket: la conexión ya no es de fiar
            raise

    def noop(self) -> bool:
        """Si sigue viva. Para no fiarse de una conexión que lleva rato callada."""
        try:
            self._do(lambda: self.ftp.voidcmd("NOOP"))
            return True
        except (OSError, EOFError):
            return False

    def binary(self) -> None:
        """Cada listado pasa la conexión a texto: antes de un archivo hay que volver a binario, o se estropearía."""
        self._do(lambda: self.ftp.voidcmd("TYPE I"))

    # ---------------------------------------------------------------- lo que se pide a un canal
    def normalize(self, _path: str) -> str:
        return self._do(self.ftp.pwd) or "/"

    def listdir_attr(self, inner: str) -> list[Attrs]:
        if "MLST" in self.features:
            entries = self._do(lambda: list(self.ftp.mlsd(inner)))
            found = (attrs_from_facts(name, facts) for name, facts in entries)
        else:
            lines: list[str] = []

            def read() -> None:
                self.ftp.cwd(inner)
                try:
                    self.ftp.retrlines("LIST -a", lines.append)  # con -a, los que empiezan por punto, si el servidor lo entiende
                except ftplib.error_perm:
                    lines.clear()
                    self.ftp.retrlines("LIST", lines.append)

            self._do(read)
            now = time.time()
            found = (parse_list_line(line, now) for line in lines)
        return [attrs for attrs in found if attrs is not None]

    def listdir(self, inner: str) -> list[str]:
        return [attrs.filename for attrs in self.listdir_attr(inner)]

    def lstat(self, inner: str) -> Attrs:
        inner = posixpath.normpath(inner) if inner else "/"
        if inner in ("/", "//"):
            return Attrs("/", stat.S_IFDIR | 0o755)
        name = posixpath.basename(inner)
        if "MLST" in self.features:
            try:
                reply = self._do(lambda: self.ftp.sendcmd(f"MLST {inner}"))
            except (FileNotFoundError, PermissionError):
                raise FileNotFoundError(inner) from None
            except OSError:
                if not self.connected:
                    raise
                raise FileNotFoundError(inner) from None  # 550 sin más detalle: lo normal es que no exista
            lines = [line for line in reply.splitlines()[1:] if line.startswith(" ")]
            if lines:
                _name, facts = _parse_facts(lines[0].strip())
                # Algunos servidores llaman cdir a la carpeta por la que se pregunta.
                facts = {key: "dir" if key.lower() == "type" and value.lower() in ("cdir", "pdir") else value for key, value in facts.items()}
                return attrs_from_facts(name, facts)
        for attrs in self.listdir_attr(posixpath.dirname(inner) or "/"):
            if attrs.filename == name:
                return attrs
        raise FileNotFoundError(inner)

    def stat(self, inner: str) -> Attrs:
        """Como lstat, pero un enlace dice si lleva a una carpeta: se intenta entrar en él."""
        attrs = self.lstat(inner)
        if not stat.S_ISLNK(attrs.st_mode):
            return attrs
        try:
            self._do(lambda: self.ftp.cwd(inner))
            return Attrs(attrs.filename, stat.S_IFDIR | 0o755, 0, attrs.st_mtime)
        except OSError:
            if not self.connected:
                raise
        self.binary()
        size = self._do(lambda: self.ftp.size(inner), quiet=True)
        return Attrs(attrs.filename, stat.S_IFREG | 0o644, size or 0, attrs.st_mtime)

    def open(self, inner: str, mode: str = "rb"):
        return _Transfer(self, inner, write="w" in mode)

    def get(self, inner: str, local: str, callback=None) -> None:
        self.binary()
        total = self._do(lambda: self.ftp.size(inner), quiet=True) or 0
        done = 0
        with open(local, "wb") as target, self.open(inner, "rb") as source:
            while chunk := source.read(65536):
                target.write(chunk)
                done += len(chunk)
                if callback is not None:
                    callback(done, total)

    def put(self, local: str, inner: str) -> None:
        with open(local, "rb") as source, self.open(inner, "wb") as target:
            while chunk := source.read(65536):
                target.write(chunk)

    def mkdir(self, inner: str) -> None:
        self._do(lambda: self.ftp.mkd(inner))

    def rmdir(self, inner: str) -> None:
        self._do(lambda: self.ftp.rmd(inner))

    def remove(self, inner: str) -> None:
        self._do(lambda: self.ftp.delete(inner))

    def rename(self, source: str, target: str) -> None:
        self._do(lambda: self.ftp.rename(source, target))

    def posix_rename(self, source: str, target: str) -> None:
        """FTP no dice qué pasa si el destino existe: casi todos los servidores lo sustituyen, y si alguno no, quien llama lo borra antes."""
        self.rename(source, target)

    def utime(self, inner: str, times) -> None:
        if "MFMT" not in self.features:
            raise OSError(tr("El servidor no permite cambiar la fecha de un archivo"))
        stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime(times[1]))
        self._do(lambda: self.ftp.voidcmd(f"MFMT {stamp} {inner}"))

    def close(self) -> None:
        if self.connected:
            self.connected = False
            try:
                self.ftp.quit()
            except Exception:
                pass
        self._drop()


class _Transfer:
    """Un archivo que se lee o se escribe por una conexión de datos. Mientras dura, su conexión de control no sirve para otra cosa."""

    def __init__(self, client: FtpClient, inner: str, write: bool) -> None:
        self.client, self.write_mode = client, write
        self.finished = False
        client.binary()
        self.conn = client._do(lambda: client.ftp.transfercmd(f"{'STOR' if write else 'RETR'} {inner}"))
        self.file = None if write else self.conn.makefile("rb")

    def read(self, size: int = -1) -> bytes:
        data = self.file.read(size)
        if not data or (size > 0 and len(data) < size):
            self.finished = True
        return data

    def write(self, data: bytes) -> int:
        self.client.last_used = time.monotonic()
        self.conn.sendall(data)
        return len(data)

    def prefetch(self) -> None:
        pass  # una conexión de datos ya va seguida

    def set_pipelined(self, _value: bool = True) -> None:
        pass

    def close(self) -> None:
        conn, self.conn = self.conn, None
        if conn is None:
            return
        if self.file is not None:
            self.file.close()
        if self.client.tls and (self.write_mode or self.finished):
            try:
                conn.unwrap()  # cierra TLS como es debido: sin esto, algunos servidores dan el archivo por cortado
            except (OSError, ValueError):
                pass
        conn.close()
        # Al cerrar un archivo a medio leer, el servidor responde que se ha cortado la transferencia: eso no es un error.
        self.client._do(self.client.ftp.voidresp, quiet=not self.write_mode)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        if exc_info[0] is not None and self.write_mode:
            try:
                self.close()
            except Exception:
                pass
            return
        self.close()
