"""Avisar de versiones nuevas: la última publicada en GitHub, si es más nueva que esta, y el paquete que toca según cómo está instalado. Sin Qt.

Solo se pregunta a GitHub, que ve la dirección IP; no se envía nada más. Sin conexión, simplemente no hay aviso.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field

from .. import APP_ID, REPO_URL, __version__
from .archive import safe_member_name

API_URL = "https://api.github.com/repos/davidzmx/directory-commander-tux-tux/releases/latest"
RELEASES_URL = REPO_URL + "/releases"
ENABLED_KEY = "check_updates"
LAST_CHECK_KEY = "update_last_check"
SKIPPED_KEY = "update_skipped"
CHECK_EVERY = 24 * 60 * 60  # como mucho una vez al día al iniciar
TIMEOUT = 15
MAX_ANSWER = 1024 * 1024  # la respuesta de GitHub ocupa unos pocos KB
SUMS_NAME = "SHA256SUMS.txt"  # lo publica el flujo «Paquetes» junto a los paquetes de cada versión
_VERSION = re.compile(r"v?(\d+(?:\.\d+)*)(.*)", re.IGNORECASE)

# Cómo está instalado el programa: decide qué paquete se descarga.
SOURCE = "source"  # desde el código: se actualiza con git
WINDOWS_SETUP = "windows-setup"
WINDOWS_PORTABLE = "windows-portable"
LINUX_PORTABLE = "linux-portable"
APPIMAGE = "appimage"
DEB = "deb"
OTHER = "other"  # empaquetado, pero no se sabe cómo: se ofrece la página de la versión


def parse_version(text) -> tuple[tuple[int, ...], bool] | None:
    """`v1.2.0` → ((1, 2, 0), False). El segundo valor dice si es de prueba (`1.2.0-rc1`). None si no es una versión."""
    match = _VERSION.fullmatch(text.strip()) if isinstance(text, str) else None
    if not match:
        return None
    numbers = tuple(int(part) for part in match.group(1).split("."))
    numbers = numbers + (0,) * (3 - len(numbers))  # 1.2 es 1.2.0
    while len(numbers) > 3 and numbers[-1] == 0:
        numbers = numbers[:-1]
    suffix = match.group(2).strip()
    return numbers, bool(suffix) and not suffix.startswith("+")  # 1.2.0-rc1 es de prueba; 1.2.0+build es la misma versión que 1.2.0


def is_newer(candidate: str, current: str = __version__) -> bool:
    """Si `candidate` es posterior a `current`. Una de prueba es anterior a la definitiva del mismo número."""
    new, old = parse_version(candidate), parse_version(current)
    if new is None or old is None:
        return False
    return (new[0], not new[1]) > (old[0], not old[1])


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int


@dataclass(frozen=True)
class Release:
    version: str  # sin la v
    notes: str  # en Markdown, como se escribieron en GitHub
    page: str
    prerelease: bool = False
    assets: tuple[Asset, ...] = field(default_factory=tuple)

    def asset(self, name: str) -> Asset | None:
        return next((asset for asset in self.assets if asset.name == name), None)


def parse_release(data) -> Release:
    """La respuesta de GitHub. ValueError si no es una versión publicada."""
    if not isinstance(data, dict) or data.get("draft"):
        raise ValueError("no es una versión publicada")
    tag = data.get("tag_name")
    if parse_version(tag) is None:
        raise ValueError(f"etiqueta sin versión: {tag!r}")
    assets = []
    for item in data.get("assets") or []:
        if not isinstance(item, dict):
            continue
        name, url, size = item.get("name"), item.get("browser_download_url"), item.get("size")
        # Solo descargas de GitHub: lo que diga la respuesta no puede mandar a otro sitio.
        if isinstance(name, str) and isinstance(url, str) and url.startswith(REPO_URL + "/releases/download/") and isinstance(size, int) and size > 0:
            assets.append(Asset(name, url, size))
    page = data.get("html_url")
    if not isinstance(page, str) or not page.startswith(REPO_URL + "/"):
        page = RELEASES_URL
    notes = data.get("body")
    return Release(tag.strip().lstrip("vV"), notes if isinstance(notes, str) else "", page, bool(data.get("prerelease")), tuple(assets))


def fetch_latest(opener=None, timeout: float = TIMEOUT) -> Release:
    """La última versión publicada. OSError si no hay conexión o GitHub no responde; ValueError si la respuesta no se entiende."""
    opener = opener or urllib.request.urlopen  # buscado al llamar: las pruebas lo sustituyen para no salir nunca a la red
    request = urllib.request.Request(API_URL, headers={"Accept": "application/vnd.github+json", "User-Agent": f"{APP_ID}/{__version__}"})
    with opener(request, timeout=timeout) as answer:
        raw = answer.read(MAX_ANSWER + 1)
    if len(raw) > MAX_ANSWER:
        raise ValueError("respuesta demasiado grande")
    try:
        return parse_release(json.loads(raw.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(str(exc)) from exc


def install_kind(frozen: bool | None = None, platform: str = sys.platform, executable: str = sys.executable,
                 environ=os.environ, portable: bool | None = None) -> str:
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return SOURCE
    if portable is None:
        from .config import is_portable
        portable = is_portable()
    if platform == "win32":
        return WINDOWS_PORTABLE if portable else WINDOWS_SETUP
    if platform == "darwin":
        return OTHER  # aún no hay paquete para macOS: se avisa de la versión nueva, sin instalarla
    if environ.get("APPIMAGE"):
        return APPIMAGE
    if portable:
        return LINUX_PORTABLE
    if posixpath.normpath(executable).startswith(f"/opt/{APP_ID}/"):  # una ruta de Linux, aunque las pruebas corran en Windows
        return DEB
    return OTHER


def package_name(kind: str, version: str) -> str | None:
    """El nombre del paquete de esa versión, el mismo que publica el flujo «Paquetes». None si no hay uno para ese tipo de instalación."""
    names = {
        WINDOWS_SETUP: f"{APP_ID}-{version}-windows-setup.exe",
        WINDOWS_PORTABLE: f"{APP_ID}-{version}-windows-portable.zip",
        LINUX_PORTABLE: f"{APP_ID}-{version}-linux-portable.tar.gz",
        APPIMAGE: f"{APP_ID}-{version}-x86_64.AppImage",
        DEB: f"{APP_ID}_{version}_amd64.deb",
    }
    return names.get(kind)


def is_due(config, now: float | None = None) -> bool:
    """Si toca comprobar al iniciar: activado y sin comprobar en el último día."""
    if not config.get(ENABLED_KEY, True):
        return False
    last = config.get(LAST_CHECK_KEY)
    now = time.time() if now is None else now
    return not isinstance(last, (int, float)) or not 0 <= now - last < CHECK_EVERY


def worth_telling(release: Release, config, manual: bool = False, current: str = __version__) -> bool:
    """Si avisar de `release`. Las de prueba, nunca; la que se pidió omitir, solo si se busca a mano."""
    if release.prerelease or not is_newer(release.version, current):
        return False
    return manual or config.get(SKIPPED_KEY) != release.version


def download(asset: Asset, target: str, sink=None, opener=None, chunk: int = 256 * 1024) -> str:
    """Baja `asset` a `target`. Se escribe primero en `target.part`: si se corta o se cancela, no queda un paquete a medias con el nombre bueno.
    `sink` es un ProgressSink; cancelarlo lanza su excepción y borra lo bajado."""
    opener = opener or urllib.request.urlopen
    partial = target + ".part"
    request = urllib.request.Request(asset.url, headers={"User-Agent": f"{APP_ID}/{__version__}"})
    done = 0
    try:
        with opener(request, timeout=TIMEOUT) as answer, open(partial, "wb") as out:
            while True:
                if sink is not None:
                    sink.check()
                block = answer.read(chunk)
                if not block:
                    break
                done += len(block)
                if done > asset.size:
                    raise ValueError("el archivo es más grande de lo anunciado")
                out.write(block)
                if sink is not None:
                    sink.report(done, asset.size, asset.name)
        if done != asset.size:
            raise ValueError(f"descarga incompleta: {done} de {asset.size} bytes")
        os.replace(partial, target)
    except BaseException:
        try:
            os.remove(partial)
        except OSError:
            pass
        raise
    return target


def free_target(folder: str, name: str, size: int) -> tuple[str, bool]:
    """Dónde guardar `name` en `folder`, y si ya está bajado (mismo nombre y mismo tamaño). Si hay otro archivo con ese nombre, no se pisa."""
    target = os.path.join(folder, name)
    if os.path.isfile(target) and os.path.getsize(target) == size:
        return target, True
    stem, extension = (name[:-len(".tar.gz")], ".tar.gz") if name.endswith(".tar.gz") else os.path.splitext(name)
    number = 1
    while os.path.exists(target):
        target = os.path.join(folder, f"{stem} ({number}){extension}")
        number += 1
    return target, False


# ------------------------------------------------------------------ fase 2: comprobar lo descargado e instalarlo

class ChecksumMismatch(ValueError):
    """El archivo descargado no es el publicado: está dañado o lo han cambiado por el camino."""


def parse_sums(text: str) -> dict[str, str]:
    """Las líneas de `sha256sum`: «suma  nombre» o «suma *nombre». Lo que no encaja se ignora."""
    sums = {}
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line.strip())
        if match:
            sums[match.group(2).strip()] = match.group(1).lower()
    return sums


def fetch_sums(release: Release, opener=None) -> dict[str, str] | None:
    """Las sumas de esa versión. None si la versión no las publica (las anteriores a la fase 2)."""
    asset = release.asset(SUMS_NAME)
    if asset is None:
        return None
    if asset.size > MAX_ANSWER:
        raise ValueError("archivo de sumas demasiado grande")
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(asset.url, headers={"User-Agent": f"{APP_ID}/{__version__}"})
    with opener(request, timeout=TIMEOUT) as answer:
        raw = answer.read(MAX_ANSWER + 1)
    return parse_sums(raw.decode("utf-8", "replace"))


def sha256_of(path: str, sink=None, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    total, done = os.path.getsize(path), 0
    with open(path, "rb") as source:
        while block := source.read(chunk):
            if sink is not None:
                sink.check()
            digest.update(block)
            done += len(block)
            if sink is not None:
                sink.report(done, total, os.path.basename(path))
    return digest.hexdigest()


def verify(path: str, name: str, sums: dict[str, str] | None, sink=None) -> bool:
    """True si la suma de `path` es la publicada para `name`; False si no hay suma con la que comparar.
    Si no coincide, borra el archivo y lanza ChecksumMismatch: un paquete dañado no debe quedarse a mano para abrirlo."""
    expected = (sums or {}).get(name)
    if expected is None:
        return False
    if sha256_of(path, sink) != expected:
        try:
            os.remove(path)
        except OSError:
            pass
        raise ChecksumMismatch(name)
    return True


def program_folder(executable: str = sys.executable) -> str:
    """La carpeta del programa empaquetado: la del portable, con su carpeta config dentro."""
    return os.path.dirname(os.path.abspath(executable))


def portable_executable(folder: str, platform: str = sys.platform) -> str:
    return os.path.join(folder, APP_ID + (".exe" if platform == "win32" else ""))


def _top_folder(names: list[str]) -> str:
    """El paquete portable lleva todo dentro de una sola carpeta. Un nombre peligroso (absoluto, con `..`) lo invalida entero."""
    tops = set()
    for raw in names:
        name = safe_member_name(raw)
        if name is None:
            raise ValueError(f"nombre no válido dentro del paquete: {raw!r}")
        tops.add(name.split("/")[0])
    if len(tops) != 1:
        raise ValueError("el paquete no tiene una sola carpeta")
    return tops.pop()


def extract_portable(package: str, parent: str, sink=None) -> str:
    """Descomprime el portable en `parent` y devuelve su carpeta. Nada sale de ella: ni `..`, ni rutas absolutas, ni enlaces.
    Se descomprime primero en una carpeta temporal dentro de `parent` y luego se pone en su sitio: si falla a medias, no queda una versión rota.
    FileExistsError si ya hay algo con ese nombre: no se pisa."""
    is_zip = package.lower().endswith(".zip")
    with (zipfile.ZipFile(package) if is_zip else tarfile.open(package, "r:gz")) as archive:
        members = archive.infolist() if is_zip else archive.getmembers()
        top = _top_folder([member.filename if is_zip else member.name for member in members])
        target = os.path.join(parent, top)
        if os.path.lexists(target):
            raise FileExistsError(target)
        if is_zip and any(stat.S_ISLNK(member.external_attr >> 16) for member in members):
            raise ValueError("el paquete lleva enlaces")
        temporary = tempfile.mkdtemp(prefix=".actualizando-", dir=parent)
        try:
            for number, member in enumerate(members, 1):
                if sink is not None:
                    sink.check()
                if is_zip:
                    archive.extract(member, temporary)
                else:
                    archive.extract(member, temporary, filter="data")  # rechaza enlaces que salgan, dispositivos y permisos peligrosos
                if sink is not None:
                    sink.report(number, len(members), top)
            os.rename(os.path.join(temporary, top), target)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
    return target


def copy_config(source: str, new_folder: str) -> str:
    """Copia la configuración del portable actual a la nueva versión. Copiar, no mover: la anterior sigue funcionando igual."""
    target = os.path.join(new_folder, os.path.basename(os.path.normpath(source)))
    shutil.copytree(source, target, dirs_exist_ok=True)
    return target
