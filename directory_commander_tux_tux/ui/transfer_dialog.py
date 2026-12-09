"""Ventana de progreso al copiar o mover: dos barras, tiempos, gráfica de velocidad y botones para omitir, pausar y cancelar."""
from __future__ import annotations

import os
import time
from collections import deque

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QListWidget, QProgressBar,
                               QPushButton, QSizePolicy, QTableView, QTabWidget, QVBoxLayout, QWidget)

from .. import APP_NAME
from ..core.listing import format_size
from . import taskbar, theme
from ..core.i18n import N_, tr

SHOW_AFTER_MS = 300  # lo que termina enseguida no llega a abrir la ventana
TICK_MS = 100
SPEED_WINDOW_S = 1.5
GRAPH_SAMPLES = 4096  # de sobra para cualquier ancho: al agrandar la ventana, la gráfica se llena con lo ya medido
GRAPH_STEP_PX = 2
LIST_HEIGHT = 260  # lo que crece la ventana al mostrar la lista de archivos
STATUS_TEXT = {"pending": "", "copying": N_("Copiando…"), "ok": N_("OK"), "skipped": N_("Omitido"), "error": N_("Error")}
_marks: dict[str, QIcon] = {}


def status_icon(status: str) -> QIcon | None:
    """Una palomita verde para lo copiado y una tacha roja para lo que falló."""
    if status not in ("ok", "error"):
        return None
    if status not in _marks:
        side = 32
        pixmap = QPixmap(side, side)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#22a33a" if status == "ok" else "#e5484d"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if status == "ok":
            painter.drawPolyline(QPolygonF([QPointF(6, 17), QPointF(13, 24), QPointF(26, 8)]))
        else:
            painter.drawLine(QPointF(8, 8), QPointF(24, 24))
            painter.drawLine(QPointF(24, 8), QPointF(8, 24))
        painter.end()
        _marks[status] = QIcon(pixmap)
    return _marks[status]


class FilesModel(QAbstractTableModel):
    """Los archivos de la operación, leídos de su estado: solo se pinta lo que se ve, aunque sean decenas de miles."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.rows: list = []
        self.only_errors = False
        self._shown: list[int] | None = None  # con el filtro, qué filas de `rows` se ven
        self._headers = [tr("Archivo origen"), tr("Tamaño"), tr("Estado"), tr("Motivo")]

    def set_rows(self, rows: list) -> None:
        shown = [position for position, row in enumerate(rows) if row[2] == "error"] if self.only_errors else None
        count = len(rows) if shown is None else len(shown)
        if rows is self.rows and count == self._count and shown == self._shown:
            if count:  # los estados cambian en el sitio: se vuelven a pintar las filas que se ven
                self.dataChanged.emit(self.index(0, 0), self.index(count - 1, 3))
            return
        self.beginResetModel()
        self.rows, self._shown, self._count = rows, shown, count
        self.endResetModel()

    def set_only_errors(self, only: bool) -> None:
        self.only_errors = only
        self.set_rows(self.rows)

    def row_of(self, position: int) -> int:
        """La fila de la vista que enseña la fila `position` de la operación (-1 si el filtro la oculta)."""
        if self._shown is None:
            return position
        return self._shown.index(position) if position in self._shown else -1

    _count = 0

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else self._count

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self._headers[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= self._count:
            return None
        path, size, status, detail = self.rows[index.row() if self._shown is None else self._shown[index.row()]]
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return (path, format_size(size), tr(STATUS_TEXT.get(status, status)) if STATUS_TEXT.get(status) else "",
                    detail if status == "error" else "")[column]
        if role == Qt.ItemDataRole.DecorationRole and column == 0:
            return status_icon(status)
        if role == Qt.ItemDataRole.ToolTipRole:
            return (detail if status == "error" else "") or path if column != 1 else None
        if role == Qt.ItemDataRole.ForegroundRole and column in (2, 3) and status == "error":
            return QColor("#e5484d")
        if role == Qt.ItemDataRole.TextAlignmentRole and column == 1:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None


def format_clock(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes:02}:{secs:02}"


def format_speed(bytes_per_second: float) -> str:
    return f"{format_size(int(bytes_per_second))}/s"


def _path_rows(*rows: tuple[str, QLabel]) -> QVBoxLayout:
    column = QVBoxLayout()
    column.setSpacing(2)
    for title, value in rows:
        row = QHBoxLayout()
        caption = QLabel(title)
        caption.setFixedWidth(28)
        row.addWidget(caption)
        row.addWidget(value, 1)
        column.addLayout(row)
    return column


class PercentBar(QProgressBar):
    """Barra con el porcentaje en medio, que se lee siempre: en blanco sobre la parte verde y del color del texto del tema sobre
    la vacía, aunque el número quede mitad en cada una."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)  # el fondo y la parte hecha; el texto, sin pintar (setTextVisible(False))
        if self.maximum() <= self.minimum():
            return
        text = f"{round(100 * (self.value() - self.minimum()) / (self.maximum() - self.minimum()))}%"
        painter = QPainter(self)
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        filled = round(self.width() * (self.value() - self.minimum()) / (self.maximum() - self.minimum()))
        for clip, color in ((QRect(0, 0, filled, self.height()), QColor("white")),
                            (QRect(filled, 0, self.width() - filled, self.height()), QColor(theme.current().text))):
            painter.setClipRect(clip)
            painter.setPen(color)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)

    def text(self) -> str:
        if self.maximum() <= self.minimum():
            return ""
        return f"{round(100 * (self.value() - self.minimum()) / (self.maximum() - self.minimum()))}%"


class SpeedGraph(QWidget):
    """Velocidad reciente, de derecha a izquierda. La línea blanca es la media desde el principio."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.samples: deque[float] = deque(maxlen=GRAPH_SAMPLES)
        self.average = 0.0
        self.setMinimumHeight(84)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def add_sample(self, speed: float, average: float) -> None:
        self.samples.append(speed)
        self.average = average
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        area = self.rect().adjusted(0, 0, -1, -1)
        painter.fillRect(area, QColor("black"))
        painter.setPen(QColor(theme.current().border))
        painter.drawRect(area)
        if not self.samples:
            return
        top = max(max(self.samples), self.average, 1.0) * 1.25
        y_of = lambda value: area.bottom() - value / top * (area.height() - 2)
        points = [QPointF(area.right(), area.bottom())]
        for position, value in enumerate(reversed(self.samples)):
            x = area.right() - position * GRAPH_STEP_PX
            if x < area.left():
                break
            points.append(QPointF(x, y_of(value)))
        points.append(QPointF(points[-1].x(), area.bottom()))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#37d14a"))
        painter.setBrush(QColor(12, 110, 28))
        painter.drawPolygon(QPolygonF(points))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        line = round(y_of(self.average))
        painter.setPen(QColor("white"))
        painter.drawLine(area.left() + 1, line, area.right() - 1, line)
        height = painter.fontMetrics().height()
        painter.setPen(QColor("#a8f5e8"))
        text_y = line + 2 if line + 2 + height < area.bottom() else line - height - 2
        painter.drawText(QRect(area.left() + 4, text_y, area.width() // 2, height), Qt.AlignmentFlag.AlignLeft, format_speed(self.average))
        current_y = max(area.top() + 2, round(y_of(self.samples[-1])) - height - 2)
        painter.drawText(QRect(area.left(), current_y, area.width() - 4, height), Qt.AlignmentFlag.AlignRight, format_speed(self.samples[-1]))


class TransferDialog(QDialog):
    cancelRequested = Signal()
    active: list["TransferDialog"] = []  # las copias en marcha: el icono de la ventana principal muestra la suma de todas

    def __init__(self, verb: str, source: str, target: str, sink, parent=None, waiting: bool = False) -> None:
        super().__init__(parent)
        self.verb, self.sink = verb, sink
        self._source, self._target = source, target
        # En cola, en su propia ventana: se ve desde ya, pero no empieza hasta que termine la anterior.
        self.waiting = waiting
        self._finished = False
        self._elapsed = 0.0
        self._last_tick: float | None = None
        self._history: deque[tuple[float, int]] = deque()
        self._name = ""
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowTitleHint | Qt.WindowType.CustomizeWindowHint |
                            Qt.WindowType.WindowMinimizeButtonHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(f"{verb} - {APP_NAME}")
        self.resize(560, 390)
        # Su propio botón en la barra de tareas: al pasar el ratón por el icono del programa se ve su miniatura, con el avance.
        taskbar.own_button(self)
        if not waiting:
            TransferDialog.active.append(self)

        self.from_label, self.to_label = self._elided_label(), self._elided_label()
        self.current_label = self._elided_label()
        self.current_bar = self._bar()
        self.current_size = QLabel(alignment=Qt.AlignmentFlag.AlignRight)
        self.items_label = QLabel()
        self.queue_label = QLabel()  # cuántas copias esperan su turno detrás de esta
        self.queue_label.hide()
        self.elapsed_label = QLabel()
        self.remaining_label = QLabel(alignment=Qt.AlignmentFlag.AlignRight)
        self.total_bar = self._bar()
        self.total_size = QLabel(alignment=Qt.AlignmentFlag.AlignRight)  # con varios elementos, lo copiado de todos
        self.graph = SpeedGraph()
        self.skip_button = QPushButton(tr("Omitir"))
        self.skip_button.setToolTip(tr("Deja este archivo sin copiar y sigue con el siguiente"))
        self.skip_button.clicked.connect(self.skip)
        self.pause_button = QPushButton(tr("Pausar"))
        self.pause_button.clicked.connect(self.toggle_pause)
        self.unattended = QCheckBox(tr("Desatendido"))
        self.unattended.setToolTip(tr("Si hay errores, solo se anotan en el registro: al terminar no se muestra ningún aviso"))
        self.cancel_button = QPushButton(tr("Cancelar"))
        self.cancel_button.clicked.connect(self.cancel)
        # «Más»: la lista de los archivos, con su tamaño y cómo han ido, como en otros programas de copia.
        self.more_button = QPushButton(tr("Más"))
        self.more_button.setToolTip(tr("Muestra la lista de los archivos y cómo ha ido cada uno"))
        self.more_button.clicked.connect(self.toggle_list)
        self.files = QTableView()
        self.files_model = FilesModel(self.files)
        self.files.setModel(self.files_model)
        self.files.verticalHeader().hide()
        self.files.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 6)  # filas compactas, como una lista
        self.files.setShowGrid(False)
        self.files.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files.setWordWrap(False)
        self.files.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        # Anchos fijos (que se pueden cambiar a mano): ajustarlos al contenido los hacía bailar al pasar de «Copiando…» a «OK».
        header = self.files.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        metrics = self.fontMetrics()
        for column, sample in ((1, "9999.99 MB"), (2, max((tr(text) for text in STATUS_TEXT.values() if text), key=metrics.horizontalAdvance)),
                               (3, "x" * 34)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(column, max(metrics.horizontalAdvance(sample), metrics.horizontalAdvance(self.files_model.headerData(
                column, Qt.Orientation.Horizontal))) + 24)
        self.files.setColumnHidden(3, True)  # el motivo, solo cuando algo falla
        self.only_errors = QCheckBox(tr("Solo errores"))
        self.only_errors.setToolTip(tr("Muestra solo los archivos que no se pudieron copiar o mover, con el motivo"))
        self.only_errors.toggled.connect(self._filter_errors)
        self.only_errors.setEnabled(False)
        self.list_box = QWidget()
        list_layout = QVBoxLayout(self.list_box)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(3)
        list_layout.addWidget(self.only_errors)
        list_layout.addWidget(self.files, 1)
        self.list_box.hide()
        self._following = 0  # la fila que se está copiando, para seguirla mientras no se mire otra parte de la lista
        for button in (self.more_button, self.skip_button, self.pause_button, self.cancel_button):
            button.setAutoDefault(False)  # si no, Intro omitiría un archivo sin querer

        paths = _path_rows((tr("De:"), self.from_label), (tr("A:"), self.to_label))
        top_line = QFrame()
        top_line.setFrameShape(QFrame.Shape.HLine)
        top_line.setStyleSheet(f"color: {theme.current().border};")
        size_row = QHBoxLayout()
        size_row.addWidget(self.queue_label)
        size_row.addStretch(1)
        size_row.addWidget(self.current_size)
        times = QHBoxLayout()
        times.addWidget(self.items_label)
        times.addStretch(1)
        times.addWidget(self.elapsed_label)
        times.addSpacing(40)
        times.addWidget(self.remaining_label)
        buttons = QHBoxLayout()
        buttons.addWidget(self.more_button)
        buttons.addWidget(self.skip_button)
        buttons.addWidget(self.pause_button)
        buttons.addWidget(self.unattended)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        # Como en otros exploradores: lo que espera su turno no abre otra ventana, se ve en la pestaña «Cola» de esta, y al
        # terminar esta copia la misma ventana sigue con la siguiente.
        self.progress_page = QWidget()
        self.queue_list = QListWidget()
        self.queue_list.setWordWrap(True)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.progress_page, tr("Progreso"))
        self.tabs.tabBar().hide()  # sin cola, sin pestañas
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.addWidget(self.tabs)
        layout = QVBoxLayout(self.progress_page)
        layout.setSpacing(5)
        layout.addLayout(paths)
        layout.addSpacing(4)
        layout.addWidget(top_line)
        layout.addSpacing(4)
        layout.addWidget(self.current_label)
        layout.addWidget(self.current_bar)
        layout.addLayout(size_row)
        layout.addSpacing(4)
        layout.addLayout(times)
        layout.addWidget(self.total_bar)
        total_row = QHBoxLayout()
        total_row.addStretch(1)
        total_row.addWidget(self.total_size)
        layout.addLayout(total_row)
        layout.addSpacing(6)
        layout.addWidget(self.graph, 1)
        layout.addSpacing(6)
        layout.addLayout(buttons)
        layout.addWidget(self.list_box, 2)

        self._tick_timer = QTimer(self, interval=TICK_MS)
        self._tick_timer.timeout.connect(self.tick)
        self._tick_timer.start()
        self._show_timer = QTimer(self, singleShot=True, interval=SHOW_AFTER_MS)
        self._show_timer.timeout.connect(self._show_now)
        self._show_timer.start()
        if waiting:
            self.cancel_button.setToolTip(tr("Quita esta operación de la cola"))
        self.tick()

    @staticmethod
    def _elided_label() -> QLabel:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    @staticmethod
    def _bar() -> QProgressBar:
        bar = PercentBar()  # el porcentaje lo pinta ella, en dos colores
        bar.setRange(0, 1000)
        bar.setTextVisible(False)
        bar.setFixedHeight(16)
        colors = theme.current()
        bar.setStyleSheet(f"QProgressBar {{ background: {colors.field}; border: 1px solid {colors.border}; border-radius: 0; }}"
                          "QProgressBar::chunk { background: #0f9a24; }")
        return bar

    def _show_now(self) -> None:
        if not self._finished:
            self.show()

    def _set_elided(self, label: QLabel, text: str, mode=Qt.TextElideMode.ElideMiddle) -> None:
        label.setToolTip(text)
        label.setText(label.fontMetrics().elidedText(text, mode, max(60, label.width())))

    def _speed(self, now: float, done: int) -> float:
        """Velocidad de los últimos instantes: la de cada momento varía demasiado para leerla."""
        self._history.append((now, done))
        while len(self._history) > 2 and now - self._history[0][0] > SPEED_WINDOW_S:
            self._history.popleft()
        then, before = self._history[0]
        return max(0.0, (done - before) / (now - then)) if now > then else 0.0

    def tick(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._set_elided(self.from_label, self._source)
        self._set_elided(self.to_label, self._target)
        state = self.sink.transfer
        if self.waiting:
            self.current_label.setText(tr("En cola: empezará cuando termine la operación anterior"))
            for bar in (self.current_bar, self.total_bar):
                bar.setRange(0, 1000)
                bar.setValue(0)
            for widget in (self.skip_button, self.pause_button):
                widget.setEnabled(False)
            self.setWindowTitle(f"{tr('En cola')} - {self.verb} - {APP_NAME}")
            self.remaining_label.setText("")
            return
        if state is None or not state.ready:
            self.current_label.setText(tr("Preparando…"))
            self.current_bar.setRange(0, 0)
            self.total_bar.setRange(0, 0)
            self.skip_button.setEnabled(False)
            self._show_on_taskbar()
            return
        self.current_bar.setRange(0, 1000)
        self.total_bar.setRange(0, 1000)
        paused = self.sink.is_paused
        if self._last_tick is not None and not paused:
            self._elapsed += now - self._last_tick
        self._last_tick = now
        done, total = state.bytes_done, state.total_bytes
        share = min(1.0, done / total) if total > 0 else 0.0
        self.total_bar.setValue(int(share * 1000))
        size, current = state.current_size, state.current_done
        self.current_bar.setValue(int(min(1.0, current / size) * 1000) if size > 0 else 0)
        self._set_elided(self.current_label, tr("Elemento actual:  {current_name}", current_name=state.current_name), Qt.TextElideMode.ElideRight)
        self.current_size.setText(f"{format_size(current)} / {format_size(size)}")
        # Con uno solo sería lo mismo que la línea de arriba.
        self.total_size.setVisible(state.total_items > 1)
        self.total_size.setText(tr("Total: {done} / {total}", done=format_size(done), total=format_size(total)))
        self.items_label.setText(tr("{items_done} / {total_items} elementos:", items_done=state.items_done, total_items=state.total_items))
        self.elapsed_label.setText(tr("{value} transcurrido", value=format_clock(self._elapsed)))
        title = tr("En pausa") if paused else self.verb
        self.setWindowTitle(f"({int(share * 100)}%) {title} - {APP_NAME}")
        self._show_on_taskbar()
        self._sync_list()
        self.skip_button.setEnabled(size > 0 and current < size and not state.skip_requested and self.cancel_button.isEnabled())
        if paused:
            self._history.clear()  # la pausa no cuenta como velocidad baja
            self.remaining_label.setText(tr("en pausa"))
            return
        speed = self._speed(now, done)
        average = done / self._elapsed if self._elapsed > 0 else 0.0
        rate = speed or average
        self.remaining_label.setText(tr("{value} restante", value=format_clock((total - done) / rate)) if rate > 0 else tr("calculando…"))
        if len(self._history) > 1:  # con una sola medida aún no hay velocidad: al empezar o tras una pausa, no es un cero
            self.graph.add_sample(speed, average)

    def _progress(self) -> tuple[int, int, int]:
        """Lo copiado, el total y cómo pintarlo en la barra de tareas: verde, amarillo en pausa o en marcha sin saber cuánto."""
        state = self.sink.transfer
        if state is None or not state.ready:
            return 0, 0, taskbar.INDETERMINATE
        return state.bytes_done, state.total_bytes, taskbar.PAUSED if self.sink.is_paused else taskbar.NORMAL

    def _show_on_taskbar(self) -> None:
        done, total, kind = self._progress()
        taskbar.set_progress(self, done, total, kind)
        main = self.parentWidget()
        if main is None:
            return
        running = [dialog._progress() for dialog in TransferDialog.active if dialog.parentWidget() is main]
        if not running:
            taskbar.clear_progress(main)
            return
        kinds = {kind for _done, _total, kind in running}
        if kinds == {taskbar.PAUSED}:
            kind = taskbar.PAUSED
        elif taskbar.NORMAL in kinds or taskbar.PAUSED in kinds:
            kind = taskbar.NORMAL
        else:
            kind = taskbar.INDETERMINATE
        taskbar.set_progress(main, sum(item[0] for item in running), sum(item[1] for item in running), kind)

    def set_waiting(self, jobs: list[tuple[str, str, str]]) -> None:
        """Lo que espera detrás de esta copia: (qué, desde, a). Se ve en la pestaña «Cola (N)»."""
        self.queue_label.setVisible(bool(jobs))
        self.queue_label.setText(tr("En cola: {count}", count=len(jobs)))
        self.queue_list.clear()
        for title, source, target in jobs:
            self.queue_list.addItem(f"{title}\n{tr('Desde:')} {source}\n{tr('A:')} {target}")
        index = self.tabs.indexOf(self.queue_list)
        if jobs:
            if index < 0:
                index = self.tabs.addTab(self.queue_list, "")
            self.tabs.setTabText(index, tr("Cola ({count})", count=len(jobs)))
            self.tabs.tabBar().show()
        elif index >= 0:
            self.tabs.removeTab(index)  # la cola se vació: queda solo «Progreso»

    def continue_with(self, verb: str, source: str, target: str, sink) -> None:
        """La siguiente de la cola, en esta misma ventana: todo vuelve a empezar con la nueva operación."""
        self.verb, self.sink = verb, sink
        self._source, self._target = source, target
        self.waiting = False
        self.cancel_button.setToolTip("")
        self._finished = False
        self._elapsed = 0.0
        self._last_tick = None
        self._history.clear()
        self.graph.samples.clear()
        self.graph.update()
        self.files_model.set_rows([])
        self.only_errors.setChecked(False)
        self.only_errors.setEnabled(False)
        self.files.setColumnHidden(3, True)
        self._following = 0
        self.skip_button.show()
        self.pause_button.show()
        self.unattended.show()
        self.pause_button.setText(tr("Pausar"))
        for button in (self.cancel_button, self.pause_button):
            button.setEnabled(True)
        self.cancel_button.setText(tr("Cancelar"))
        if self not in TransferDialog.active:
            TransferDialog.active.append(self)
        self.tabs.setCurrentWidget(self.progress_page)
        self._tick_timer.start()
        self.tick()

    def toggle_list(self) -> None:
        shown = self.list_box.isHidden()
        self.list_box.setVisible(shown)
        self.more_button.setText(tr("Menos") if shown else tr("Más"))
        self.resize(self.width(), self.height() + (LIST_HEIGHT if shown else -LIST_HEIGHT))
        self._sync_list()

    def list_shown(self) -> bool:
        return not self.list_box.isHidden()

    def _filter_errors(self, only: bool) -> None:
        self.files_model.set_only_errors(only)
        if not only and self.sink.transfer is not None:  # de vuelta a todos: donde va la copia
            self.files.scrollTo(self.files_model.index(min(self._following, max(0, self.files_model.rowCount() - 1)), 0))

    def _sync_list(self) -> None:
        """Todos los archivos desde el principio; los estados cambian a medida que se copian. Solo con la lista a la vista."""
        state = self.sink.transfer
        if self.list_box.isHidden() or state is None:
            return
        rows = state.files
        if state.failed:
            self.only_errors.setEnabled(True)
            self.only_errors.setText(tr("Solo errores ({count})", count=state.failed))
            self.files.setColumnHidden(3, False)
        self.files_model.set_rows(rows)
        if self.files_model.only_errors:
            return  # mirando los errores: no se salta a la fila que se copia
        # Se sigue el que se está copiando, salvo que se haya movido la lista para mirar otra parte.
        bar = self.files.verticalScrollBar()
        watching = self.files.rowAt(0) <= self._following <= self.files.rowAt(max(0, self.files.viewport().height() - 1)) \
            or bar.value() == 0 or self.files.rowAt(max(0, self.files.viewport().height() - 1)) < 0
        current = next((position for position in range(self._following, len(rows)) if rows[position][2] in ("copying", "pending")),
                       self._following)
        if current != self._following:
            self._following = current
            if watching and rows:
                self.files.scrollTo(self.files_model.index(min(current, len(rows) - 1), 0))

    def skip(self) -> None:
        self.sink.skip_current()
        self.skip_button.setEnabled(False)

    def toggle_pause(self) -> None:
        if self.sink.is_paused:
            self.sink.resume()
            self.pause_button.setText(tr("Pausar"))
        else:
            self.sink.pause()
            self.pause_button.setText(tr("Reanudar"))
        self.tick()

    def cancel(self) -> None:
        self.cancel_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.skip_button.setEnabled(False)
        self.cancel_button.setText(tr("Cancelando…"))
        self.cancelRequested.emit()

    def job_finished(self, keep_open: bool = False, failed: bool = False) -> None:
        """El trabajo terminó, bien o mal. Con `keep_open` (la lista a la vista, o algún error), la ventana se queda, con
        todo como acabó, hasta que se cierre; si no, desaparece."""
        if keep_open:
            self._last_tick = None
            self.tick()  # el último estado, con todos los archivos ya marcados
            self._sync_list()
        self._finished = True
        self._tick_timer.stop()
        self._show_timer.stop()
        if self in TransferDialog.active:
            TransferDialog.active.remove(self)
        taskbar.clear_progress(self)
        main = self.parentWidget()
        if main is not None:
            others = [dialog for dialog in TransferDialog.active if dialog.parentWidget() is main]
            if others:
                others[-1]._show_on_taskbar()  # la suma de las que siguen, ya sin esta
            else:
                taskbar.clear_progress(main)
        if keep_open:
            state = self.sink.transfer
            self.setWindowTitle(f"{tr('Terminado con errores') if failed else tr('Terminado')} - {APP_NAME}")
            for widget in (self.skip_button, self.pause_button, self.unattended):
                widget.hide()
            self.cancel_button.setText(tr("Cerrar"))
            self.cancel_button.setEnabled(True)
            self.cancel_button.clicked.disconnect()
            self.cancel_button.clicked.connect(self.close)
            self.remaining_label.setText("")
            if state is not None and state.total_bytes:
                self.total_bar.setValue(1000 if not failed else self.total_bar.value())
            self.show()
            self.raise_()
            return
        self.hide()
        self.deleteLater()

    def reject(self) -> None:
        """Esc no hace nada: cancelar una copia sin querer sale caro."""

    def closeEvent(self, event) -> None:
        if not self._finished:  # como en cualquier ventana de copia, cerrarla es cancelar
            event.ignore()
            if self.cancel_button.isEnabled():
                self.cancel()
            return
        self.deleteLater()  # terminada y dejada abierta: al cerrarla, se va
