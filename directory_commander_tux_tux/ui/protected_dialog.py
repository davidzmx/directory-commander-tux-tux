"""La pregunta al borrar (o al mover, que borra el original) un archivo protegido contra borrado: quitarle la protección y
borrarlo, dejarlo, o cancelar. Desproteger y Omitir tienen una flecha para hacer lo mismo con todos los que vengan."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QMenu, QPushButton, QStyle, QToolButton, QVBoxLayout

from .. import APP_NAME
from ..core.i18n import tr


class ProtectedDialog(QDialog):
    """`answer`: «unprotect», «unprotect_all», «skip», «skip_all», o None si se cancela."""

    def __init__(self, path: str, parent=None) -> None:
        super().__init__(parent)
        self.answer: str | None = None
        self.setWindowTitle(tr("Archivo protegido - {app}", app=APP_NAME))
        icon = QLabel()
        icon.setPixmap(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning).pixmap(40, 40))
        message = QLabel(tr("El archivo «{name}» está protegido contra borrado.\n¿Quitarle la protección y borrarlo?",
                            name=os.path.basename(path.rstrip("/\\")) or path))
        message.setWordWrap(True)
        message.setToolTip(path)
        top = QHBoxLayout()
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(message, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.unprotect_button = self._split(tr("Desproteger"), "unprotect", tr("Desproteger este archivo y permitir eliminarlo"),
                                            tr("Desproteger todos los archivos protegidos"))
        self.skip_button = self._split(tr("Omitir"), "skip", tr("Omitir este archivo y no eliminarlo"),
                                       tr("Omitir todos los archivos protegidos"))
        cancel = QPushButton(tr("Cancelar"))
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        for widget in (self.unprotect_button, self.skip_button, cancel):
            buttons.addWidget(widget)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addSpacing(10)
        layout.addLayout(buttons)
        self.unprotect_button.setFocus()

    def _split(self, text: str, answer: str, one_text: str, all_text: str) -> QToolButton:
        """Un botón con flecha: el botón hace esto con este archivo (con Mayús pulsada, con todos); la flecha ofrece las dos."""
        button = QToolButton()
        button.setText(text)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        button.setMinimumWidth(110)
        button.clicked.connect(lambda: self._choose(answer + ("_all" if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier else "")))
        menu = QMenu(button)
        menu.addAction(one_text, lambda: self._choose(answer))
        every = menu.addAction(all_text, lambda: self._choose(answer + "_all"))
        every.setShortcut(QKeySequence("Shift"))  # en el menú se ve que Mayús al pulsar el botón hace lo mismo
        every.setShortcutVisibleInContextMenu(True)
        button.setMenu(menu)
        return button

    def _choose(self, answer: str) -> None:
        self.answer = answer
        self.accept()
