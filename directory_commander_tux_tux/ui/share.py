"""Compartir una carpeta en la red: el diálogo para empezar, los perfiles para compartir, quién lleva las carpetas compartidas
y el panel que las muestra."""
from __future__ import annotations

import os
import sys
import time
from collections import deque

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPixmap
from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ..core import remote, share_server
from ..core.i18n import N_, tr
from ..core.share_server import PROFILES_KEY, Share, ShareProfile, ShareSettings

VIEW_KEY = "share_view"  # dónde se ven las carpetas compartidas: "panel", el panel lateral, o "window", una ventana aparte
DEFAULTS_KEY = "share_defaults"  # el protocolo y el usuario de la última vez. Escribir no se recuerda: cada vez empieza en solo lectura
_PROTOCOL_LABELS = (("sftp", N_("SFTP (cifrado)")), ("ftp", N_("FTP sin cifrar")),
                    ("webdav", N_("WebDAV: navegador y carpeta montada, sin cifrar")))
QR_MODULE_PIXELS = 5
FOLDER_LABEL_WIDTH = 420
LOG_LINES = 200
_session_passwords: dict[str, str] = {}  # sin llavero, las de los perfiles duran hasta cerrar el programa


def profiles(config) -> list[ShareProfile]:
    return share_server.profiles_from(config.get(PROFILES_KEY))


def in_window(config) -> bool:
    return config.get(VIEW_KEY) == "window"


def profile_password(profile: ShareProfile) -> str | None:
    """La contraseña del perfil: la del llavero del sistema o, si no hay llavero, la de esta sesión."""
    return _session_passwords.get(profile.password_key) or remote.stored_password(profile.password_key)


def store_profile_password(profile: ShareProfile, password: str) -> None:
    _session_passwords[profile.password_key] = password
    remote.store_password(profile.password_key, password)


def forget_profile_password(profile: ShareProfile) -> None:
    _session_passwords.pop(profile.password_key, None)
    remote.forget_password(profile.password_key)


def profile_label(profile: ShareProfile) -> str:
    """Para los menús: si el perfil deja escribir, se dice, porque con él se comparte sin preguntar."""
    access = tr("con escritura") if profile.writable else tr("solo lectura")
    return f"{profile.name}  ({profile.protocol.upper()}, {access})"


def local_addresses() -> list[str]:
    """Las direcciones IPv4 de este equipo en la red local, para que otro dispositivo pueda conectarse: primero las del wifi y el cable,
    luego las demás (una VPN, por ejemplo). Sin las de máquinas virtuales y contenedores."""
    physical = (QNetworkInterface.InterfaceType.Wifi, QNetworkInterface.InterfaceType.Ethernet)
    found = []
    for interface in QNetworkInterface.allInterfaces():
        flags = interface.flags()
        if (not flags & QNetworkInterface.InterfaceFlag.IsUp or flags & QNetworkInterface.InterfaceFlag.IsLoopBack
                or share_server.is_virtual_interface(interface.name()) or share_server.is_virtual_interface(interface.humanReadableName())):
            continue
        for entry in interface.addressEntries():
            ip = entry.ip()
            if ip.protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol and share_server.is_local_address(ip.toString()):
                found.append((interface.type() not in physical, ip.toString()))
    return list(dict.fromkeys(ip for _other, ip in sorted(found, key=lambda item: item[0])))


def share_url(share: Share, ip: str, anonymous: bool = False) -> str:
    settings = share.settings
    if settings.protocol == "webdav":  # la del navegador, que también sirve para montarla en Windows y macOS; el usuario lo pide él
        return f"http://{ip}:{settings.port}/"
    user = "" if anonymous else f"{settings.user}@"
    return f"{settings.protocol}://{user}{ip}:{settings.port}"


def qr_pixmap(text: str) -> QPixmap | None:
    """El código QR de una dirección, para leerla con el móvil. Sin la biblioteca segno no hay código."""
    try:
        import segno
    except ImportError:
        return None
    code = segno.make(text, error="m")
    rows = list(code.matrix_iter(scale=1, border=4))
    image = QImage(len(rows[0]), len(rows), QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    for y, row in enumerate(rows):
        for x, dark in enumerate(row):
            if dark:
                image.setPixel(x, y, QColor("black").rgb())
    return QPixmap.fromImage(image.scaled(image.width() * QR_MODULE_PIXELS, image.height() * QR_MODULE_PIXELS))


def folder_label_text(folder: str, metrics, width: int) -> str:
    """Una ruta larga, recortada por el medio: el principio y la carpeta compartida, que es lo que importa."""
    return metrics.elidedText(folder, Qt.TextElideMode.ElideMiddle, width)


def _size(value: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return str(value)


# ------------------------------------------------------------------ empezar a compartir, o un perfil
class ShareDialog(QDialog):
    """Cómo se comparte una carpeta: protocolo, puerto, usuario, contraseña y si se puede escribir. Se puede partir de un perfil,
    y guardar lo elegido como perfil. Sin `folder`, edita un perfil (`profile`), para la página de las preferencias."""

    def __init__(self, folder: str | None, defaults: dict | None = None, taken_ports=(), parent=None, saved: list[ShareProfile] | None = None,
                 profile: ShareProfile | None = None, password: str = "", taken_names=()) -> None:
        super().__init__(parent)
        self.folder = folder
        self.editing = folder is None
        self.setWindowTitle(tr("Perfil para compartir") if self.editing else tr("Compartir en la red"))
        self._taken_ports = set(taken_ports)
        self._taken_names = {name.casefold() for name in taken_names}
        self._saved = saved or []
        defaults = defaults if isinstance(defaults, dict) else {}
        self.chosen = QComboBox()
        self.chosen.addItem(tr("Ninguno: elegir aquí"), None)
        for item in self._saved:
            self.chosen.addItem(profile_label(item), item.name)
        self.name = QLineEdit(profile.name if profile else "")
        self.protocol = QComboBox()
        for key, label in _PROTOCOL_LABELS:
            if key != "ftp" or share_server.ftp_available():
                self.protocol.addItem(tr(label), key)
        index = self.protocol.findData(profile.protocol if profile else defaults.get("protocol"))
        self.protocol.setCurrentIndex(max(index, 0))
        self.port = QSpinBox()
        self.port.setRange(1024, 65535 - share_server.PASSIVE_PORTS)
        self.user = QLineEdit(profile.user if profile else str(defaults.get("user") or share_server.DEFAULT_USER))
        self.password = QLineEdit(password or share_server.generate_password())
        generate = QPushButton(tr("Generar otra"))
        generate.clicked.connect(lambda: self.password.setText(share_server.generate_password()))
        password_row = QHBoxLayout()
        password_row.addWidget(self.password, 1)
        password_row.addWidget(generate)
        self.anonymous = QCheckBox(tr("Permitir entrar sin contraseña (anónimo), solo para ver y descargar"))
        self.writable = QCheckBox(tr("Permitir subir, cambiar y borrar archivos"))
        self.show_hidden = QCheckBox(tr("Mostrar también los archivos ocultos"))
        self.show_hidden.setChecked(True)
        self.show_hidden.setToolTip(tr("Sin marcar, los ocultos no salen en las listas, aunque se pueden abrir si se conoce su nombre"))
        self.save_as = QCheckBox(tr("Guardar como perfil:"))
        self.save_name = QLineEdit()
        self.save_name.setEnabled(False)
        self.save_as.toggled.connect(self.save_name.setEnabled)
        save_row = QHBoxLayout()
        save_row.addWidget(self.save_as)
        save_row.addWidget(self.save_name, 1)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setObjectName("notice")
        form = QFormLayout()
        if self.editing:
            form.addRow(tr("Nombre:"), self.name)
        else:
            folder_label = QLabel(folder_label_text(folder, self.fontMetrics(), FOLDER_LABEL_WIDTH))
            folder_label.setToolTip(folder)
            form.addRow(tr("Carpeta:"), folder_label)
            if self._saved:
                form.addRow(tr("Perfil:"), self.chosen)
        form.addRow(tr("Protocolo:"), self.protocol)
        form.addRow(tr("Puerto:"), self.port)
        form.addRow(tr("Usuario:"), self.user)
        form.addRow(tr("Contraseña:"), password_row)
        form.addRow("", self.anonymous)
        form.addRow("", self.writable)
        form.addRow("", self.show_hidden)
        if not self.editing:
            form.addRow("", save_row)
        about = QLabel(tr("Solo se podrá entrar desde la red local, y solo a esta carpeta. Se deja de compartir al cerrar el programa.") if not self.editing
                       else tr("La contraseña se guarda en el llavero del sistema, nunca en la configuración. Con un perfil se comparte "
                               "sin preguntar nada más, también con escritura si el perfil la permite."))
        about.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Guardar") if self.editing else tr("Compartir"))
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(about)
        layout.addWidget(self.notice)
        layout.addWidget(buttons)
        self.protocol.currentIndexChanged.connect(self._protocol_changed)
        self.writable.toggled.connect(self._update_notice)
        self.anonymous.toggled.connect(self._update_notice)
        self.chosen.currentIndexChanged.connect(self._profile_chosen)
        self._protocol_changed()
        if profile is not None:
            self._fill(profile, password)
        self.setMinimumWidth(560)

    def _key(self) -> str:
        return self.protocol.currentData() or "sftp"

    def _protocol_changed(self) -> None:
        key = self._key()
        port = share_server.DEFAULT_PORTS[key]
        while port in self._taken_ports:
            port += share_server.PASSIVE_PORTS + 1
        self.port.setValue(port if self.editing else share_server.free_port(port))
        self.anonymous.setVisible(key in share_server.ANONYMOUS_PROTOCOLS)
        if key not in share_server.ANONYMOUS_PROTOCOLS:
            self.anonymous.setChecked(False)
        self._update_notice()

    def _fill(self, profile: ShareProfile, password: str | None) -> None:
        self.protocol.setCurrentIndex(max(self.protocol.findData(profile.protocol), 0))
        self.port.setValue(profile.port)  # el del perfil, aunque esté ocupado: el otro dispositivo lo tiene guardado así
        self.user.setText(profile.user)
        if password:
            self.password.setText(password)
        self.writable.setChecked(profile.writable)
        self.show_hidden.setChecked(profile.show_hidden)
        self.anonymous.setChecked(profile.anonymous and profile.protocol in share_server.ANONYMOUS_PROTOCOLS)

    def _profile_chosen(self) -> None:
        name = self.chosen.currentData()
        profile = next((item for item in self._saved if item.name == name), None)
        if profile is not None:
            self._fill(profile, profile_password(profile))
            self.save_as.setChecked(False)

    def _update_notice(self) -> None:
        lines = []
        if self._key() == "ftp":
            lines.append(tr("FTP no cifra: la contraseña y los archivos viajan a la vista de cualquiera que esté en la red. Úsalo solo en una red de confianza."))
        if self._key() == "webdav":
            lines.append(tr("WebDAV no cifra los archivos: viajan a la vista de cualquiera que esté en la red (la contraseña no). Úsalo solo en una red de confianza."))
        if self.writable.isChecked():
            lines.append(tr("Quien tenga la contraseña podrá cambiar y borrar los archivos de esta carpeta."))
        if self.anonymous.isChecked():
            lines.append(tr("Cualquiera en la red podrá ver y descargar los archivos de esta carpeta, sin contraseña."))
        self.notice.setText("\n".join(lines))
        self.notice.setVisible(bool(lines))

    def _accept(self) -> None:
        user, password = self.user.text().strip(), self.password.text()
        name = (self.name.text() if self.editing else self.save_name.text() if self.save_as.isChecked() else "").strip()
        if not user or not password:
            QMessageBox.warning(self, self.windowTitle(), tr("Hacen falta un usuario y una contraseña."))
            return
        if user.casefold() == "anonymous":
            QMessageBox.warning(self, self.windowTitle(), tr("«anonymous» es el usuario del acceso sin contraseña: elige otro."))
            return
        if (self.editing or self.save_as.isChecked()) and not name:
            QMessageBox.warning(self, self.windowTitle(), tr("El perfil necesita un nombre."))
            return
        if name and name.casefold() in self._taken_names:
            QMessageBox.warning(self, self.windowTitle(), tr("Ya hay un perfil llamado «{name}».", name=name))
            return
        if not self.editing and (self.port.value() in self._taken_ports or not share_server.port_free(self.port.value())):
            QMessageBox.warning(self, self.windowTitle(), tr("El puerto {port} está ocupado: elige otro.", port=self.port.value()))
            return
        self.accept()

    def settings(self) -> ShareSettings:
        return ShareSettings(self.folder or "", self._key(), self.port.value(), self.user.text().strip(), self.password.text(),
                             writable=self.writable.isChecked(), anonymous=self.anonymous.isChecked(), show_hidden=self.show_hidden.isChecked())

    def profile(self) -> ShareProfile | None:
        """El perfil que hay que guardar: el que se edita, o el de «Guardar como perfil». None si no hay que guardar ninguno."""
        name = (self.name.text() if self.editing else self.save_name.text() if self.save_as.isChecked() else "").strip()
        if not name:
            return None
        return ShareProfile(name, self._key(), self.port.value(), self.user.text().strip(), self.writable.isChecked(), self.anonymous.isChecked(),
                            self.show_hidden.isChecked())

    def defaults(self) -> dict:
        return {"protocol": self._key(), "user": self.user.text().strip()}


# ------------------------------------------------------------------ los perfiles, en las preferencias
class ShareProfilesPage(QWidget):
    """Los perfiles para compartir. Las contraseñas se guardan en el llavero al aplicar: cancelar no deja nada."""

    def __init__(self, config) -> None:
        super().__init__()
        self._profiles = profiles(config)
        self._forgotten: list[ShareProfile] = []
        self._new_passwords: dict[str, tuple[ShareProfile, str]] = {}
        self.list = QListWidget()
        for profile in self._profiles:
            self.list.addItem(profile_label(profile))
        add = QPushButton(tr("Nuevo…"))
        add.clicked.connect(self.add)
        self.edit_button = QPushButton(tr("Editar…"))
        self.edit_button.clicked.connect(self.edit)
        self.remove_button = QPushButton(tr("Eliminar"))
        self.remove_button.clicked.connect(self.remove)
        buttons = QVBoxLayout()
        for button in (add, self.edit_button, self.remove_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addLayout(buttons)
        hint = QLabel(tr("Con un perfil, una carpeta se comparte con un clic (clic derecho → Compartir en la red), siempre con el mismo "
                         "protocolo, puerto, usuario y contraseña: el móvil u otro equipo pueden guardarlos. Las contraseñas van al "
                         "llavero del sistema, nunca a la configuración."))
        hint.setWordWrap(True)
        self.view = QComboBox()
        self.view.addItem(tr("En un panel lateral"), "panel")
        self.view.addItem(tr("En una ventana aparte"), "window")
        self.view.setCurrentIndex(1 if in_window(config) else 0)
        view_row = QHBoxLayout()
        view_row.addWidget(QLabel(tr("Mostrar las carpetas compartidas:")))
        view_row.addWidget(self.view)
        view_row.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr("Perfiles para compartir carpetas en la red:")))
        layout.addLayout(row, 1)
        layout.addWidget(hint)
        layout.addLayout(view_row)
        self.list.currentRowChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda _item: self.edit())
        self.list.setCurrentRow(0)
        self._update_buttons()

    def _update_buttons(self, *_args) -> None:
        chosen = self.list.currentRow() >= 0
        self.edit_button.setEnabled(chosen)
        self.remove_button.setEnabled(chosen)

    def _password(self, profile: ShareProfile) -> str:
        pending = self._new_passwords.get(profile.name)
        return pending[1] if pending else (profile_password(profile) or "")

    def add(self) -> None:
        dialog = ShareDialog(None, parent=self, taken_names=[profile.name for profile in self._profiles])
        if dialog.exec():
            profile = dialog.profile()
            self._profiles.append(profile)
            self._new_passwords[profile.name] = (profile, dialog.password.text())
            self.list.addItem(profile_label(profile))
            self.list.setCurrentRow(self.list.count() - 1)

    def edit(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        old = self._profiles[row]
        dialog = ShareDialog(None, parent=self, profile=old, password=self._password(old),
                             taken_names=[profile.name for index, profile in enumerate(self._profiles) if index != row])
        if dialog.exec():
            new = dialog.profile()
            if new.name != old.name:
                self._forgotten.append(old)
                self._new_passwords.pop(old.name, None)
            self._new_passwords[new.name] = (new, dialog.password.text())
            self._profiles[row] = new
            self.list.item(row).setText(profile_label(new))

    def remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            profile = self._profiles.pop(row)
            self._new_passwords.pop(profile.name, None)
            self._forgotten.append(profile)
            self.list.takeItem(row)
            self._update_buttons()

    def apply_to(self, config) -> None:
        config[VIEW_KEY] = self.view.currentData()
        config[PROFILES_KEY] = [profile.to_dict() for profile in self._profiles]
        kept = {profile.name for profile in self._profiles}
        for profile in self._forgotten:
            if profile.name not in kept:
                forget_profile_password(profile)
        self._forgotten.clear()
        for profile, password in self._new_passwords.values():
            store_profile_password(profile, password)
        self._new_passwords.clear()


# ------------------------------------------------------------------ las carpetas compartidas
class ShareManager(QObject):
    """Las carpetas que se están compartiendo. Lo que avisan sus servidores llega por una señal, en el hilo de la ventana."""

    changed = Signal()
    _arrived = Signal(object, str, object, str)

    def __init__(self, report, config_directory: str | None = None, parent=None) -> None:
        super().__init__(parent)
        self.report = report
        self.key_path = share_server.host_key_path(config_directory)
        self.shares: list[Share] = []
        self.logs: dict[int, deque[str]] = {}
        self._arrived.connect(self._handle)

    def start(self, settings: ShareSettings) -> Share:
        share = share_server.create(settings, lambda *args: self._arrived.emit(*args), self.key_path)
        share.start()
        self.shares.append(share)
        self.logs[id(share)] = deque(maxlen=LOG_LINES)
        self._log(share, tr("Compartiendo {folder} por {protocol} en el puerto {port}", folder=settings.folder,
                            protocol=settings.protocol.upper(), port=settings.port))
        self.changed.emit()
        return share

    def stop(self, share: Share) -> None:
        if share in self.shares:
            share.stop()
            self.shares.remove(share)
            self.report(tr("Se ha dejado de compartir {folder}", folder=share.settings.folder))
            self.changed.emit()

    def stop_all(self) -> None:
        for share in list(self.shares):
            share.stop()
        self.shares.clear()
        self.changed.emit()

    def share_for(self, path: str) -> Share | None:
        """La carpeta compartida que contiene `path`, si la hay."""
        if not path or "://" in path:
            return None
        for share in self.shares:
            if share_server.inside(share.root, path) and os.path.exists(path):
                return share
        return None

    def connected(self) -> int:
        return sum(len(share.clients()) for share in self.shares)

    def log(self, share: Share) -> list[str]:
        return list(self.logs.get(id(share), ()))

    def _log(self, share: Share, text: str) -> None:
        self.logs.setdefault(id(share), deque(maxlen=LOG_LINES)).append(time.strftime("%H:%M:%S ") + text)

    def _handle(self, share: Share, kind: str, client, detail: str) -> None:
        if share not in self.shares:
            return
        address = client.address if client is not None else ""
        name = os.path.basename(share.settings.folder.rstrip("/\\")) or share.settings.folder
        if kind == share_server.CONNECTED:
            text = tr("{address} se ha conectado", address=address)
        elif kind == share_server.DISCONNECTED:
            text = tr("{address} se ha desconectado", address=address)
        elif kind == share_server.LOGIN:
            text = tr("{address} ha entrado como {user}", address=address, user=detail)
        elif kind == share_server.LOGIN_FAILED:
            text = tr("{address} ha fallado la contraseña (usuario «{user}»)", address=address, user=detail)
        elif kind == share_server.SENT:
            text = tr("{address} ha descargado {file}", address=address, file=detail)
        elif kind == share_server.RECEIVED:
            text = tr("{address} ha subido {file}", address=address, file=detail)
        elif detail == "not_local":
            text = tr("Rechazada una conexión desde {address}: no es de la red local", address=address)
        elif detail == "banned":
            text = tr("Rechazada una conexión desde {address}: bloqueada por fallar la contraseña demasiadas veces", address=address)
        else:
            text = tr("Rechazada una conexión desde {address}: hay demasiadas conexiones", address=address)
        self._log(share, text)
        if kind not in (share_server.CONNECTED, share_server.DISCONNECTED):  # de cada conexión basta con saber si entró
            self.report(tr("Compartir {name}: {text}", name=name, text=text))
        self.changed.emit()


class SharesPanel(QWidget):
    """Las carpetas compartidas: cómo conectarse a cada una, quién está conectado y qué hace, y lo que ha pasado.
    Va en un panel lateral, que se puede soltar como ventana: por eso todo va en columna."""

    def __init__(self, manager: ShareManager, parent=None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.selector = QComboBox()
        self.empty = QLabel(tr("No se está compartiendo ninguna carpeta. Para compartir una: clic derecho en el panel → «Compartir esta carpeta en la red…»."))
        self.empty.setWordWrap(True)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.addresses = QListWidget()
        self.addresses.setMaximumHeight(90)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        copy_address = QPushButton(tr("Copiar la dirección"))
        copy_address.clicked.connect(self._copy_address)
        copy_password = QPushButton(tr("Copiar la contraseña"))
        copy_password.clicked.connect(self._copy_password)
        self.clients = QTableWidget(0, 3)  # desde cuándo está conectado, al pasar el ratón: en un panel estrecho no cabe todo
        self.clients.setHorizontalHeaderLabels([tr("Dirección"), tr("Usuario"), tr("Transfiriendo")])
        header = self.clients.horizontalHeader()
        for column in range(2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.clients.setWordWrap(True)
        self.clients.verticalHeader().hide()
        self.clients.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.clients.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.kick_button = QPushButton(tr("Desconectar"))
        self.kick_button.clicked.connect(self._kick)
        self.stop_button = QPushButton(tr("Dejar de compartir"))
        self.stop_button.clicked.connect(self._stop)
        self.events = QPlainTextEdit()
        self.events.setReadOnly(True)
        self.events.setMaximumBlockCount(LOG_LINES)
        copy_row = QHBoxLayout()
        copy_row.addWidget(copy_address)
        copy_row.addWidget(copy_password)
        copy_row.addStretch(1)
        client_buttons = QHBoxLayout()
        client_buttons.addWidget(self.kick_button)
        client_buttons.addStretch(1)
        client_buttons.addWidget(self.stop_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.selector)
        layout.addWidget(self.empty)
        layout.addWidget(self.details)
        layout.addWidget(self.addresses)
        layout.addLayout(copy_row)
        layout.addWidget(self.qr)
        self.clients_label = QLabel(tr("Conectados:"))
        layout.addWidget(self.clients_label)
        layout.addWidget(self.clients, 1)
        layout.addLayout(client_buttons)
        self.events_label = QLabel(tr("Lo que ha pasado:"))
        layout.addWidget(self.events_label)
        layout.addWidget(self.events, 1)
        self.setMinimumWidth(260)
        self._hints: dict[int, str] = {}
        self._host_name: str | None = None  # «equipo.local»; se averigua una vez, al mostrar la primera carpeta
        self.selector.currentIndexChanged.connect(self._show_share)
        self.addresses.currentRowChanged.connect(lambda _row: self._update_qr())
        manager.changed.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._update_clients)
        self.refresh()

    def showEvent(self, event) -> None:
        self.timer.start()
        self.refresh()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self.timer.stop()
        super().hideEvent(event)

    def show_share(self, share: Share | None) -> None:
        if share in self.manager.shares:
            self.selector.setCurrentIndex(self.manager.shares.index(share))

    def current(self) -> Share | None:
        index = self.selector.currentIndex()
        return self.manager.shares[index] if 0 <= index < len(self.manager.shares) else None

    def refresh(self) -> None:
        share = self.current()
        self.selector.blockSignals(True)
        self.selector.clear()
        for item in self.manager.shares:
            name = os.path.basename(item.settings.folder.rstrip("/\\")) or item.settings.folder
            self.selector.addItem(f"{name}  ({item.settings.protocol.upper()}, {item.settings.port})")
            self.selector.setItemData(self.selector.count() - 1, item.settings.folder, Qt.ItemDataRole.ToolTipRole)
        if share in self.manager.shares:
            self.selector.setCurrentIndex(self.manager.shares.index(share))
        self.selector.blockSignals(False)
        self._show_share()

    def _show_share(self) -> None:
        share = self.current()
        sharing = share is not None
        for widget in (self.details, self.addresses, self.clients, self.events, self.clients_label, self.events_label,
                       *self.findChildren(QPushButton)):
            widget.setVisible(sharing)
        self.selector.setVisible(len(self.manager.shares) > 1)
        self.empty.setVisible(not sharing)
        if not sharing:
            self.qr.hide()
            self.clients.setRowCount(0)
            return
        settings = share.settings
        lines = [tr("Carpeta: {folder}", folder=settings.folder),
                 tr("Solo lectura") if not settings.writable else tr("Se puede subir, cambiar y borrar archivos"),
                 tr("Usuario: {user}", user=settings.user), tr("Contraseña: {password}", password=settings.password)]
        if settings.anonymous:
            lines.append(tr("También se puede entrar sin contraseña (anónimo), solo para ver y descargar"))
        lines.append(tr("Se ven también los archivos ocultos") if settings.show_hidden else tr("Los archivos ocultos no se ven"))
        if settings.protocol == "webdav":
            lines.append(tr("En el navegador del móvil o de la tele, abre la dirección. Para montarla como carpeta: en Dolphin, webdav:// en lugar de "
                            "http://; en Windows, «Conectar a unidad de red»; en el Finder de macOS, «Conectarse al servidor»."))
            if sys.platform == "win32":
                lines.append(tr("Windows, como cliente, no baja por WebDAV archivos de más de unos 50 MB salvo que se cambie un ajuste de su "
                                "registro (FileSizeLimitInBytes del servicio WebClient). El navegador no tiene ese límite."))
        if share.fingerprint:  # con huecos invisibles cada pocas letras: si no, una línea tan larga no se parte en un panel estrecho
            breakable = "\u200b".join(share.fingerprint[i:i + 12] for i in range(0, len(share.fingerprint), 12))
            lines.append(tr("Huella del servidor: {fingerprint}", fingerprint=breakable))
        if id(share) not in self._hints:
            self._hints[id(share)] = share_server.firewall_hint(settings.protocol, settings.port)
        hint = self._hints[id(share)]
        if hint:
            lines.append(tr("Hay un cortafuegos activo: puede que tengas que abrir el puerto con: {command}", command=hint))
        elif sys.platform == "win32":
            lines.append(tr("La primera vez, Windows preguntará si se permiten las conexiones: hay que permitirlas en las redes privadas."))
        if self._host_name is None:
            self._host_name = share_server.mdns_name()
        if self._host_name:
            lines.append(tr("Con el nombre del equipo ({name}), la dirección guardada en el móvil sigue valiendo aunque cambie la IP. "
                            "Si una app no lo encuentra, usa una de las de IP.", name=self._host_name))
        elif share_server.mdns_hint():
            lines.append(tr("Este equipo no se anuncia por su nombre en la red. Para usarlo en lugar de la IP, instala Avahi: {command}",
                            command=share_server.mdns_hint()))
        self.details.setText("\n".join(lines))
        row = max(self.addresses.currentRow(), 0)
        self.addresses.clear()
        ips = local_addresses()
        for ip in ([self._host_name] if self._host_name and ips else []) + ips:  # el nombre, primero: es el que no cambia
            self.addresses.addItem(share_url(share, ip))
            if settings.anonymous and settings.protocol != "webdav":  # en WebDAV es la misma dirección
                self.addresses.addItem(share_url(share, ip, anonymous=True))
        if not ips:
            self.addresses.addItem(tr("Este equipo no está conectado a ninguna red local"))
        self.addresses.setCurrentRow(min(row, self.addresses.count() - 1))
        self._update_qr()
        self.events.setPlainText("\n".join(self.manager.log(share)))
        self.events.verticalScrollBar().setValue(self.events.verticalScrollBar().maximum())
        self._update_clients()

    def _update_qr(self) -> None:
        item = self.addresses.currentItem()
        pixmap = qr_pixmap(item.text()) if item is not None and "://" in item.text() and self.current() is not None else None
        if pixmap is None:
            self.qr.clear()
            self.qr.hide()
        else:
            self.qr.setPixmap(pixmap)
            self.qr.setToolTip(tr("Apunta con la cámara del móvil para copiar la dirección"))
            self.qr.show()

    def _update_clients(self) -> None:
        share = self.current()
        clients = share.clients() if share is not None else []
        selected = self._selected_client()
        self.clients.setRowCount(len(clients))
        for row, client in enumerate(clients):
            if client.activity:
                done = _size(client.transferred) + (f" / {_size(client.total)}" if client.total else "")
                activity = (tr("Subiendo {file}: {done}", file=client.activity, done=done) if client.upload
                            else tr("Descargando {file}: {done}", file=client.activity, done=done))
            else:
                activity = ""
            since = tr("Conectado desde las {time}", time=time.strftime("%H:%M:%S", time.localtime(client.since)))
            for column, value in enumerate((client.address, client.user or tr("(sin entrar)"), activity)):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, client.id)
                item.setToolTip(f"{since}\n{activity}" if activity else since)
                self.clients.setItem(row, column, item)
            if client.id == selected:
                self.clients.selectRow(row)
        self.kick_button.setEnabled(bool(clients))

    def _selected_client(self) -> int | None:
        rows = self.clients.selectionModel().selectedRows() if self.clients.selectionModel() else []
        if not rows:
            return None
        item = self.clients.item(rows[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _kick(self) -> None:
        share, client = self.current(), self._selected_client()
        if share is not None and client is not None:
            share.kick(client)

    def _stop(self) -> None:
        share = self.current()
        if share is None:
            return
        if share.clients() and QMessageBox.question(self, tr("Carpetas compartidas"), tr("Hay alguien conectado. ¿Dejar de compartir igualmente?")) != QMessageBox.StandardButton.Yes:
            return
        self.manager.stop(share)

    def _copy_address(self) -> None:
        item = self.addresses.currentItem()
        if item is not None and "://" in item.text():
            QGuiApplication.clipboard().setText(item.text())

    def _copy_password(self) -> None:
        share = self.current()
        if share is not None:
            QGuiApplication.clipboard().setText(share.settings.password)


class SharesWindow(QDialog):
    """Las carpetas compartidas en una ventana aparte, para quien no las quiere en un panel lateral."""

    def __init__(self, manager: ShareManager, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Carpetas compartidas"))
        self.panel = SharesPanel(manager, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.panel)
        self.resize(560, 640)
