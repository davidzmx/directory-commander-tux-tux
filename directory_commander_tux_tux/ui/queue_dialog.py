"""El aviso de que una copia o un movimiento se ha puesto en cola porque ya hay otro en marcha: esperar su turno (Aceptar),
empezar ya a la vez (Ejecutar) o no hacerlo (Cancelar)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout

from .. import APP_NAME
from ..core.i18n import tr


class QueueDialog(QDialog):
    """`answer`: «queue», «run» o None. `quiet_queue`: no preguntar más mientras dure esta cola; `never`: nunca más."""

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.answer: str | None = None
        self.setWindowTitle(APP_NAME)
        icon = QLabel()
        icon.setPixmap(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation).pixmap(36, 36))
        message = QLabel(tr("«{title}» se ha puesto en cola: empezará cuando termine la operación que está en marcha.", title=title))
        message.setWordWrap(True)
        self.quiet_queue = QCheckBox(tr("No mostrar confirmación de nuevo para esta cola"))
        self.never = QCheckBox(tr("No volver a mostrar este mensaje"))
        text = QVBoxLayout()
        text.addWidget(message)
        text.addSpacing(6)
        text.addWidget(self.quiet_queue)
        text.addWidget(self.never)
        top = QHBoxLayout()
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        top.addLayout(text, 1)
        ok = QPushButton(tr("Aceptar"))
        ok.setDefault(True)
        ok.clicked.connect(lambda: self._choose("queue"))
        run = QPushButton(tr("Ejecutar"))
        run.setToolTip(tr("Empezar ahora, a la vez que la que está en marcha"))
        run.setAutoDefault(False)
        run.clicked.connect(lambda: self._choose("run"))
        cancel = QPushButton(tr("Cancelar"))
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for button in (ok, run, cancel):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addSpacing(8)
        layout.addLayout(buttons)

    def _choose(self, answer: str) -> None:
        self.answer = answer
        self.accept()
