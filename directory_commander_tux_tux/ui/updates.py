"""Avisar de versiones nuevas: la comprobación en segundo plano, el indicador de la esquina, la ventana con las novedades y la descarga."""
from __future__ import annotations

import os
import stat
import time

from PySide6.QtCore import QObject, QProcess, QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog, QLabel, QMessageBox, QProgressDialog, QPushButton, QTextBrowser, QToolButton, QVBoxLayout

from .. import APP_NAME, __version__
from ..core import updates
from ..core.config import config_dir
from ..core.fsops import Cancelled
from ..core.i18n import tr
from .background import run_bg
from .icons import themed
from .open_external import open_externally

FIRST_CHECK_DELAY_MS = 5000  # con la ventana ya abierta y las carpetas cargadas
DOWNLOAD, SKIP, LATER = "download", "skip", "later"


def next_steps(kind: str, path: str) -> str:
    """Qué hacer con un paquete que el programa no instala por sí mismo."""
    if kind == updates.APPIMAGE:
        return tr("Cierra el programa y abre la nueva AppImage. La configuración se conserva; después puedes borrar la anterior.")
    if kind == updates.DEB:
        return tr("Para instalarlo, cierra el programa y ejecuta en una terminal:\n\nsudo apt install {path}", path=path)
    return ""


def download_folder(kind: str, environ=os.environ) -> str:
    """La AppImage nueva, junto a la actual si se puede escribir ahí; lo demás, en Descargas."""
    if kind == updates.APPIMAGE:
        current = os.path.dirname(environ.get("APPIMAGE", ""))
        if current and os.access(current, os.W_OK):
            return current
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation) or os.path.expanduser("~")
    os.makedirs(folder, exist_ok=True)
    return folder


class UpdateDialog(QDialog):
    """Las novedades de la versión nueva y qué hacer: descargarla, omitirla o dejarlo para luego. La elección queda en `choice`."""

    def __init__(self, release: updates.Release, can_download: bool, parent=None) -> None:
        super().__init__(parent)
        self.choice = LATER
        self.setWindowTitle(tr("Versión nueva de {APP_NAME}", APP_NAME=APP_NAME))
        self.resize(620, 480)
        title = QLabel(tr("<b>Hay una versión nueva: {version}</b><br>Tienes la {current}.", version=release.version, current=__version__))
        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        self.notes.setMarkdown(release.notes.strip() or tr("Esta versión no tiene notas."))
        buttons = QDialogButtonBox()
        self.download_button = QPushButton(themed("downloads"), tr("Descargar") if can_download else tr("Abrir la página de la versión"))
        if not can_download:
            self.download_button.setToolTip(tr("No hay un paquete para esta forma de instalación: se abre la página de la versión en el navegador"))
        self.skip_button = QPushButton(tr("Omitir esta versión"))
        self.later_button = QPushButton(tr("Recordármelo más tarde"))
        buttons.addButton(self.download_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.skip_button, QDialogButtonBox.ButtonRole.DestructiveRole)
        buttons.addButton(self.later_button, QDialogButtonBox.ButtonRole.RejectRole)
        self.download_button.clicked.connect(lambda: self._choose(DOWNLOAD))
        self.skip_button.clicked.connect(lambda: self._choose(SKIP))
        self.later_button.clicked.connect(lambda: self._choose(LATER))
        self.download_button.setDefault(True)
        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(QLabel(tr("Novedades:")))
        layout.addWidget(self.notes, 1)
        layout.addWidget(buttons)

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept() if choice == DOWNLOAD else self.reject()


class UpdateChecker(QObject):
    """Pregunta a GitHub por la última versión y, si es más nueva, enseña el indicador. Al iniciar, solo con el programa empaquetado:
    desde el código se actualiza con git, y así las pruebas nunca salen a la red."""

    def __init__(self, window, indicator: QToolButton) -> None:
        super().__init__(window)
        self.window_ = window
        self.config = window.config
        self.indicator = indicator
        self.release: updates.Release | None = None  # la nueva de la que se avisa
        self._call = None
        self._download = None
        indicator.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        indicator.setAutoRaise(True)
        indicator.setIcon(themed("downloads"))
        indicator.clicked.connect(self.show_dialog)
        indicator.hide()

    @staticmethod
    def fetch() -> updates.Release:
        return updates.fetch_latest()

    def start(self, kind: str | None = None) -> None:
        if (kind or updates.install_kind()) != updates.SOURCE and updates.is_due(self.config):
            QTimer.singleShot(FIRST_CHECK_DELAY_MS, lambda: self.check(manual=False))

    @property
    def busy(self) -> bool:
        return self._call is not None

    def check(self, manual: bool = True) -> None:
        if self._call is not None:
            return
        self._call = run_bg(lambda _sink: self.fetch(), lambda release: self._checked(release, manual), lambda exc: self._failed(exc, manual))

    def _checked(self, release: updates.Release, manual: bool) -> None:
        self._call = None
        self.config[updates.LAST_CHECK_KEY] = time.time()
        self.config.save()
        if updates.worth_telling(release, self.config, manual):
            self.release = release
            self._show_indicator()
            if manual:
                self.show_dialog()
        elif manual:
            QMessageBox.information(self.window_, APP_NAME, tr("Tienes la versión más reciente, {version}.", version=__version__))

    def _failed(self, exc, manual: bool) -> None:
        self._call = None  # sin anotar la hora: al iniciar otra vez se vuelve a intentar
        if manual:
            QMessageBox.warning(self.window_, APP_NAME, tr("No se pudo consultar si hay una versión nueva: {exc}", exc=exc))

    def _show_indicator(self) -> None:
        self.indicator.setText(tr("Versión {version} disponible", version=self.release.version))
        self.indicator.setToolTip(tr("Hay una versión nueva de {APP_NAME}. Pulsa para ver qué trae y descargarla.", APP_NAME=APP_NAME))
        self.indicator.show()
        self.window_.corner_changed()

    def _hide_indicator(self) -> None:
        self.indicator.hide()
        self.window_.corner_changed()

    def show_dialog(self) -> None:
        release = self.release
        if release is None:
            return
        kind = updates.install_kind()
        name = updates.package_name(kind, release.version)
        asset = release.asset(name) if name else None
        dialog = UpdateDialog(release, asset is not None, self.window_)
        dialog.exec()
        if dialog.choice == SKIP:
            self.config[updates.SKIPPED_KEY] = release.version
            self.config.save()
            self.release = None
            self._hide_indicator()
        elif dialog.choice == DOWNLOAD:
            if asset is None:
                open_externally(release.page)
            else:
                self.download(asset, kind)

    def download(self, asset: updates.Asset, kind: str) -> None:
        """Baja el paquete, lo comprueba con las sumas SHA-256 de la versión y sigue según la forma de instalación."""
        if self._download is not None:
            return
        release = self.release
        try:
            target, ready = updates.free_target(download_folder(kind), asset.name, asset.size)
        except OSError as exc:
            QMessageBox.warning(self.window_, APP_NAME, tr("No se pudo descargar {name}: {exc}", name=asset.name, exc=exc))
            return

        def work(sink) -> tuple[str, bool]:
            sums = updates.fetch_sums(release) if release is not None else None
            if not ready:
                updates.download(asset, target, sink)
            return target, updates.verify(target, asset.name, sums, sink)

        def done(result: tuple[str, bool]) -> None:
            path, verified = result
            self._downloaded(path, kind, verified)

        self._in_background(tr("Descargando {name}…", name=asset.name), tr("Descargar la versión nueva"), asset.size, work, done,
                            lambda exc: tr("No se pudo descargar {name}: {exc}", name=asset.name, exc=exc))

    def _in_background(self, text: str, title: str, total: int, work, on_done, failure_text) -> None:
        """`work(sink)` en otro hilo, con una ventana de progreso que permite cancelar."""
        kilobytes = max(1, total // 1024)  # en KB: la barra de progreso no admite más de 2 GB
        progress = QProgressDialog(text, tr("Cancelar"), 0, kilobytes, self.window_)
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def done(value) -> None:
            self._download = None
            progress.close()
            on_done(value)

        def failed(exc) -> None:
            self._download = None
            progress.close()
            if isinstance(exc, updates.ChecksumMismatch):
                QMessageBox.warning(self.window_, APP_NAME, tr("{name} no es el archivo publicado: su suma SHA-256 no coincide. Se ha borrado; "
                                                               "vuelve a intentarlo más tarde.", name=exc))
            elif not isinstance(exc, Cancelled):
                QMessageBox.warning(self.window_, APP_NAME, failure_text(exc))

        def report(value) -> None:
            if progress.isVisible() and value[1]:
                progress.setValue(min(kilobytes, value[0] * kilobytes // value[1]))  # la descarga y la comprobación, cada una de 0 a 100 %

        call = run_bg(work, done, failed, report)
        progress.canceled.connect(call.cancel)
        self._download = (call, progress)

    def ask(self, text: str, yes: str, no: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME, text, parent=self.window_)
        accept = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
        box.addButton(no, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(accept)
        box.exec()
        return box.clickedButton() is accept

    @staticmethod
    def launch(program: str, folder: str) -> bool:
        started = QProcess.startDetached(program, [], folder)
        return bool(started[0] if isinstance(started, tuple) else started)

    def _start_and_close(self, program: str) -> None:
        """Abre `program` y cierra esta ventana. Si no se pudo abrir, la ventana sigue."""
        if self.launch(program, os.path.dirname(program)):
            self.window_.close()
        else:
            QMessageBox.warning(self.window_, APP_NAME, tr("No se pudo abrir {path}.", path=program))

    def _downloaded(self, path: str, kind: str, verified: bool) -> None:
        if kind == updates.APPIMAGE:
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.window_.source.navigate(os.path.dirname(path), focus=path)
        checked = (tr("Descargado y comprobado (SHA-256) en {path}.", path=path) if verified else
                   tr("Descargado en {path}. Esta versión no publica sumas SHA-256: no se ha podido comprobar.", path=path))
        if kind == updates.WINDOWS_SETUP:
            if self.ask(checked + "\n\n" + tr("¿Instalar ahora? Se cerrará el programa y se abrirá el instalador; la configuración se conserva."),
                        tr("Instalar ahora"), tr("Más tarde")):
                self._start_and_close(path)
        elif kind in (updates.WINDOWS_PORTABLE, updates.LINUX_PORTABLE):
            current = updates.program_folder()
            parent = os.path.dirname(current)
            if self.ask(checked + "\n\n" + tr("¿Descomprimir la versión nueva junto a la actual, en {folder}? La actual no se toca.", folder=parent),
                        tr("Descomprimir"), tr("Ahora no")):
                self.unpack(path, parent)
        else:
            QMessageBox.information(self.window_, APP_NAME, checked + "\n\n" + next_steps(kind, path))

    def unpack(self, package: str, parent: str) -> None:
        if not os.access(parent, os.W_OK):
            parent = QFileDialog.getExistingDirectory(self.window_, tr("Dónde descomprimir la versión nueva"), os.path.dirname(package))
            if not parent:
                return
        self._in_background(tr("Descomprimiendo {name}…", name=os.path.basename(package)), tr("Descomprimir la versión nueva"), 1024 * 1024,
                            lambda sink: updates.extract_portable(package, parent, sink), self._unpacked,
                            lambda exc: (tr("Ya existe {path}: no se ha tocado. Bórrala o muévela y vuelve a intentarlo.", path=exc.args[0])
                                         if isinstance(exc, FileExistsError) and exc.args else
                                         tr("No se pudo descomprimir {name}: {exc}", name=os.path.basename(package), exc=exc)))

    def _unpacked(self, folder: str) -> None:
        source = config_dir()
        if os.path.isdir(source) and self.ask(tr("¿Copiar tu configuración a la nueva versión?\n\nDe: {source}\nA: {target}",
                                                 source=source, target=os.path.join(folder, os.path.basename(source))),
                                              tr("Copiar"), tr("No, empezar de cero")):
            try:
                updates.copy_config(source, folder)
            except OSError as exc:
                QMessageBox.warning(self.window_, APP_NAME, tr("No se pudo copiar la configuración: {exc}", exc=exc))
        self.window_.source.navigate(os.path.dirname(folder), focus=folder)
        program = updates.portable_executable(folder)
        if self.ask(tr("La versión nueva está en {folder}.\n\n¿Abrirla y cerrar esta? La anterior no se borra: puedes quitarla cuando veas que la nueva va bien.",
                       folder=folder), tr("Abrir la nueva"), tr("Más tarde")):
            self._start_and_close(program)
