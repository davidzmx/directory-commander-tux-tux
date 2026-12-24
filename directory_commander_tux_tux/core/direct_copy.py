"""Copiar de un servidor SFTP a otro sin que los datos pasen por este equipo. Sin Qt.

El servidor de origen (A) envía cada archivo al de destino (B) con su `scp`, entrando en B con el agente SSH de este equipo, que se le
reenvía solo mientras dura la copia: A puede usarlo, pero nunca recibe las claves, y nunca se le da una contraseña. Lo que se escribe en A
es siempre la misma orden; los argumentos, rutas incluidas, van por su entrada, así que ningún intérprete de A los lee. A solo acepta la
clave de B que ya conoce este equipo: un nombre que aquí lleva a B, como «localhost» o una IP de esta red, desde A podría llevar a otro.

Si algo de eso falla, quien copia vuelve a hacerlo pasando por este equipo, y se dice por qué.
"""
from __future__ import annotations

import secrets
import time

from . import remote
from .i18n import tr

COMMAND = "env LC_ALL=C.UTF-8 xargs -0 -x scp"
MIN_SIZE = 1024 * 1024  # para los pequeños, abrir una conexión de A a B cuesta más que pasarlos por aquí
PROGRESS_SECONDS = 0.5
_KNOWN_FOLDERS = ("/tmp", "")  # "" es la carpeta personal en A


class Unavailable(OSError):
    """No se puede copiar directamente entre esos dos servidores. El texto dice por qué."""


def _local_agent_keys() -> int:
    try:
        import paramiko
        agent = paramiko.Agent()
        try:
            return len(agent.get_keys())
        finally:
            agent.close()
    except Exception:  # noqa: BLE001 - sin agente, o uno que no responde
        return 0


def _reason(errors: bytes) -> str:
    """La línea que dice por qué. Ni la de xargs, ni el «Connection closed» de scp, ni el recuadro de «@» con el que ssh avisa de una clave
    cambiada: lo que cuenta es lo último que dijo ssh, como «Host key verification failed.» o «Permission denied (publickey)»."""
    lines = [line.strip() for line in errors.decode("utf-8", "replace").splitlines() if line.strip()]
    useful = [line for line in lines if not line.startswith(("xargs:", "@")) and line != "scp: Connection closed"]
    return (useful or lines or [""])[-1].rstrip(".")  # la nota ya pone su propio punto


def _bracketed(host: str) -> str:
    return f"[{host}]" if ":" in host else host


class Route:
    """De un servidor a otro, durante una copia. Prepara A la primera vez y lo limpia al cerrarse."""

    def __init__(self, source: "remote.Connection", target: "remote.Connection") -> None:
        self.source, self.target = source, target
        self.token = secrets.token_hex(8)
        self.alias = f"dctt-{self.token}"  # el nombre con el que A conoce la clave de B; también sirve para pararlo si se cancela
        self.known: str | None = None
        self.unavailable: str | None = None
        self.sent = 0

    # ------------------------------------------------------------------ preparar
    def _prepare(self) -> None:
        if self.unavailable is not None:
            raise Unavailable(self.unavailable)
        if self.known is not None:
            return
        if not _local_agent_keys():
            self._give_up(tr("el agente SSH de este equipo no tiene ninguna clave"))
        key = self.target.client.get_transport().get_remote_server_key()
        line = f"{self.alias} {key.get_name()} {key.get_base64()}\n".encode()
        sftp = self.source.new_sftp()
        try:
            for folder in _KNOWN_FOLDERS:
                path = f"{folder or self.source.home}/.{self.alias}.known_hosts"
                try:
                    with sftp.open(path, "wb") as handle:
                        handle.write(line)
                    sftp.chmod(path, 0o600)
                except OSError:
                    continue
                self.known = path
                return
        finally:
            sftp.close()
        self._give_up(tr("no se pudo escribir en {server}", server=remote.short_server(self.source.server)))

    def _give_up(self, reason: str) -> None:
        self.unavailable = reason
        raise Unavailable(reason)

    def arguments(self, source_inner: str, target_inner: str) -> list[str]:
        profile = self.target.profile
        return ["-s", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={self.known}",
                "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"HostKeyAlias={self.alias}", "-o", "ConnectTimeout=15",
                "-P", str(profile.port), "--", source_inner, f"{profile.user}@{_bracketed(profile.host)}:{target_inner}"]

    # ------------------------------------------------------------------ copiar
    def send(self, source_inner: str, target_inner: str, on_wait) -> None:
        """Copia un archivo. `on_wait()` se llama cada poco mientras tanto: para contar lo copiado y para cancelar, lanzando una excepción.
        Unavailable si no se puede hacer así: quien llama lo copia de la otra forma."""
        self._prepare()
        errors = bytearray()
        arguments = b"".join(word.encode("utf-8", "surrogateescape") + b"\0" for word in self.arguments(source_inner, target_inner))
        last = [0.0]

        def waiting() -> None:
            now = time.monotonic()
            if now - last[0] >= PROGRESS_SECONDS:
                last[0] = now
                on_wait()

        try:
            channel = self.source.exec_channel(COMMAND, forward_agent=True)
        except Exception as exc:  # noqa: BLE001 - lo rechace como lo rechace, se copia de la otra forma
            self._give_up(tr("{server} no deja ejecutar órdenes ({exc})", server=remote.short_server(self.source.server), exc=exc))
        finished = False
        try:
            status = remote.run_channel(channel, lambda _data: None, errors.extend, None, self.source, stdin=arguments, on_wait=waiting)
            finished = True
        finally:
            channel.close()
            if not finished:
                self._stop()
        if status != 0:
            self._give_up(_reason(bytes(errors)) or tr("scp terminó con el código {status}", status=status))
        self.sent += 1

    def _stop(self) -> None:
        """Al cancelar: cerrar el canal no para a scp si no tiene nada que escribir. Se le busca por el nombre que solo lleva él."""
        try:
            # Con «[H]» el patrón no coincide consigo mismo: así no se para también el intérprete que ejecuta pkill.
            channel = self.source.exec_channel(f"pkill -f '[H]ostKeyAlias={self.alias}'")
            remote.run_channel(channel, lambda _data: None, lambda _data: None, None, self.source, seconds=5)
            channel.close()
        except Exception:  # noqa: BLE001 - si no se puede, terminará solo al acabar ese archivo
            pass

    def close(self) -> None:
        if self.known is None:
            return
        try:
            sftp = self.source.new_sftp()
            try:
                sftp.remove(self.known)
            finally:
                sftp.close()
        except Exception:  # noqa: BLE001 - con la conexión cortada no se puede: es un archivo pequeño, sin nada secreto
            pass
        self.known = None


def route_for(source_path: str, target_path: str) -> Route | None:
    """Una ruta directa si el perfil del servidor de origen lo permite y los dos son SFTP. None si no se intenta."""
    if not (remote.is_remote(source_path) and remote.is_remote(target_path)):
        return None
    if remote.protocol_of(source_path) != "sftp" or remote.protocol_of(target_path) != "sftp":
        return None
    if remote.server_of(source_path) == remote.server_of(target_path):
        return None
    try:
        source, target = remote.connection_for(source_path), remote.connection_for(target_path)
    except OSError:
        return None
    if not getattr(source.profile, "direct_copy", False):
        return None
    return Route(source, target)
