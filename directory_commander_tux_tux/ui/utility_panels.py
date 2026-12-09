"""Panel inferior de utilidades: trabajos, buscar, sincronizar, duplicados y registro."""
from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import Qt, QThreadPool, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from ..core import fsops, utilities
from ..core.fsops import Collision, OpResult
from ..core.listing import format_size
from .background import run_bg
from .transfer_dialog import TransferDialog
from ..core.i18n import tr

SYNC_LABELS = {"only_a": tr("Solo en origen"), "only_b": tr("Solo en destino"), "newer_a": tr("Más nuevo en origen"),
               "newer_b": tr("Más nuevo en destino"), "differs": tr("Distinto")}


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(table.fontMetrics().height() + 6)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setShowGrid(False)
    return table


class JobRow(QWidget):
    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.label = QLabel(title)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(12)
        self.cancel = QPushButton(tr("Cancelar"))
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        row.addWidget(self.label, 2)
        row.addWidget(self.bar, 3)
        row.addWidget(self.cancel)


class JobsPanel(QWidget):
    """Cola de operaciones de archivos. Hay un máximo de dos a la vez."""

    aboutToStart = Signal()
    jobFinished = Signal(str, object)  # título, OpResult
    progressChanged = Signal()  # ha empezado, avanzado o terminado alguna operación

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.running = 0
        self._calls: set = set()
        # Copias y movimientos: el que llega mientras otro está en marcha espera su turno aquí, como en otros exploradores.
        self.transfer_windows: list[TransferDialog] = []
        self.waiting: list[dict] = []
        self.quiet_queue = False  # «no mostrar confirmación de nuevo para esta cola»: hasta que la cola se vacíe
        # Cómo se ve lo que espera: "windows", cada una en su ventana, que no empieza hasta que termine la anterior; "tabs", en
        # la pestaña «Cola» de la ventana que está copiando, que sigue con ella al terminar. Lo dice Preferencias.
        self.queue_mode = "windows"
        self._merging: list[dict] = []  # copias en marcha a las que se pueden sumar más archivos: clave, orígenes, sink
        self._progress: dict = {}  # fila: (título, hecho, total)
        self.empty = QLabel(tr("No hay operaciones en curso"))
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.inner = QVBoxLayout()
        self.inner.setContentsMargins(0, 0, 0, 0)
        self.inner.addWidget(self.empty)
        self.inner.addStretch(1)
        holder = QWidget()
        holder.setLayout(self.inner)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(holder)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll)

    def transfer_busy(self) -> bool:
        """Si hay una copia o un movimiento en marcha (o esperando): lo que llegue ahora iría a la cola."""
        return bool(self.transfer_windows or self.waiting)

    def merge_transfer(self, key, paths: list[str], retitle=None) -> bool:
        """Suma `paths` a una copia o movimiento con la misma `key` (acción, origen y destino) que ya esté en marcha o en
        cola, en lugar de empezar otra. False si no hay ninguna que los admita. `retitle(n)`: el título con n elementos."""
        for job in self._merging:
            if job["key"] == key:
                fresh = self._unknown(job["sources"], paths)
                if not fresh or job["sink"].add_sources(fresh):
                    job["sources"].extend(fresh)
                    return True
        for job in self.waiting:
            if job.get("key") == key:
                job["sources"].extend(self._unknown(job["sources"], paths))  # la misma lista que copiará al empezar
                if retitle is not None:
                    job["title"] = retitle(len(job["sources"]))
                    job["row"].label.setText(tr("En cola: {title}", title=job["title"]))
                self._show_queue()
                return True
        return False

    @staticmethod
    def _unknown(known: list[str], paths: list[str]) -> list[str]:
        seen = {os.path.normcase(os.path.abspath(path)) for path in known}
        return [path for path in paths if os.path.normcase(os.path.abspath(path)) not in seen]

    def start(self, title: str, fn, on_done=None, transfer: tuple[str, str, str] | None = None, queued: bool = False,
              window: TransferDialog | None = None, key=None, sources: list[str] | None = None) -> None:
        """`fn(sink)` debe devolver un OpResult. Una excepción se convierte en error visible.
        `transfer` (acción, de, a) muestra la ventana de progreso de copiar o mover. Con `queued`, si ya hay otra copia o
        movimiento en marcha, espera a que terminen las de antes.
        `key` y `sources` (la lista que copia `fn`): otra copia con la misma clave se suma a esta (`merge_transfer`)."""
        if queued and transfer is not None and self.transfer_busy():
            row = JobRow(tr("En cola: {title}", title=title))
            self.inner.insertWidget(0, row)
            self.empty.hide()
            job = {"title": title, "fn": fn, "on_done": on_done, "transfer": transfer, "row": row, "key": key,
                   "sources": sources if sources is not None else [], "window": None}
            row.cancel.clicked.connect(lambda: self._drop_waiting(job))
            if self.queue_mode == "windows":
                # Su propia ventana, desde ya, esperando su turno.
                job["window"] = TransferDialog(*transfer, fsops.ProgressSink(), self.window(), waiting=True)
                job["window"].cancelRequested.connect(lambda: self._drop_waiting(job))
            self.waiting.append(job)
            self._show_queue()
            return
        self.aboutToStart.emit()
        row = JobRow(title)
        self.inner.insertWidget(0, row)
        self.empty.hide()
        self.running += 1
        self._progress[row] = (title, 0, 0)
        self.progressChanged.emit()

        def finish(result: OpResult) -> None:
            following = None  # la siguiente de la cola: en esta misma ventana, o en la suya si ya la tiene
            if merging is not None and merging in self._merging:
                self._merging.remove(merging)
            if window is not None:
                result.unattended = window.unattended.isChecked()
                if window in self.transfer_windows:
                    self.transfer_windows.remove(window)
                if self.waiting and not self.transfer_windows:
                    following = self.waiting.pop(0)
                if following is None or following["window"] is not None:
                    # Con la lista de archivos a la vista, o si algo falló, la ventana se queda para ver cómo fue cada uno.
                    failed = bool(result.errors)
                    window.job_finished(keep_open=window.list_shown() or (failed and not result.unattended), failed=failed)
            self.running -= 1
            self._progress.pop(row, None)
            self.progressChanged.emit()
            self.inner.removeWidget(row)
            row.deleteLater()
            self._calls.discard(call)
            self.empty.setVisible(self.running == 0)
            if on_done:
                on_done(result)
            self.jobFinished.emit(title, result)
            if following is not None:
                self.inner.removeWidget(following["row"])
                following["row"].deleteLater()
                self.start(following["title"], following["fn"], following["on_done"], following["transfer"],
                           window=following["window"] or window, key=following["key"], sources=following["sources"])
            elif window is not None and not self.waiting:
                self.quiet_queue = False  # la cola se ha vaciado: la próxima vuelve a avisar

        def failed(exc: BaseException) -> None:
            if isinstance(exc, fsops.Cancelled):
                finish(OpResult(cancelled=True))
            else:
                finish(OpResult(errors=[(title, str(exc) or exc.__class__.__name__)]))

        def progress(value) -> None:
            done, total, name = value
            if total > 0:
                row.bar.setRange(0, 1000)
                row.bar.setValue(int(done * 1000 / total))
            row.label.setText(f"{title}: {name}" if name else title)
            self._progress[row] = (title, done, total)
            self.progressChanged.emit()

        reused = window
        window = None
        call = run_bg(fn, finish, failed, progress, self.pool)
        self._calls.add(call)
        merging = None
        if key is not None and sources is not None:
            # Una copia de la lista: la que usa la copia ya no debe cambiar mientras la recorre; lo nuevo va por el sink.
            merging = {"key": key, "sources": list(sources), "sink": call.sink}
            self._merging.append(merging)
        row.cancel.clicked.connect(lambda: (call.cancel(), row.cancel.setEnabled(False)))
        if transfer is not None:
            if reused is not None:
                window = reused
                window.continue_with(*transfer, call.sink)
                try:
                    window.cancelRequested.disconnect()  # el botón cancela ahora esta, no la anterior
                except (RuntimeError, TypeError):
                    pass
            else:
                window = TransferDialog(*transfer, call.sink, self.window())
            window.cancelRequested.connect(call.cancel)
            self.transfer_windows.append(window)
            self._show_queue()

    def _drop_waiting(self, job: dict) -> None:
        if job in self.waiting:
            self.waiting.remove(job)
            self.inner.removeWidget(job["row"])
            job["row"].deleteLater()
            if job["window"] is not None:
                job["window"].job_finished()
            self.empty.setVisible(self.running == 0 and not self.waiting)
            self._show_queue()

    def _show_queue(self) -> None:
        """La cola se ve en la ventana de la primera copia en marcha, la que seguirá con ella."""
        tabbed = [(job["title"], job["transfer"][1], job["transfer"][2]) for job in self.waiting if job["window"] is None]
        for position, window in enumerate(self.transfer_windows):
            window.set_waiting(tabbed if position == 0 else [])

    def summary(self) -> str:
        """Lo que hay en curso, en una línea: «Copiar 3 elementos: 45 %», o cuántas y su avance conjunto."""
        if not self._progress:
            return ""
        jobs = list(self._progress.values())
        sized = [(done, total) for _title, done, total in jobs if total > 0]
        percent = round(sum(done for done, _total in sized) * 100 / sum(total for _done, total in sized)) if sized else None
        if len(jobs) == 1:
            title = jobs[0][0]
            return tr("{title}: {percent} %", title=title, percent=percent) if percent is not None else tr("{title}…", title=title)
        return (tr("{count} operaciones en curso: {percent} %", count=len(jobs), percent=percent) if percent is not None
                else tr("{count} operaciones en curso", count=len(jobs)))

    def cancel_all(self) -> None:
        for call in list(self._calls):
            call.cancel()


class LogPanel(QPlainTextEdit):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.setMaximumBlockCount(20000)

    def log(self, text: str) -> None:
        self.appendPlainText(f"[{datetime.now():%H:%M:%S}] {text}")


class SyncPanel(QWidget):
    """Compara dos carpetas. Solo copia en el sentido elegido y nunca borra."""

    runJob = Signal(str, object)
    navigateTo = Signal(str, str)

    def __init__(self, get_pair, parent=None) -> None:
        super().__init__(parent)
        self._get_pair = get_pair
        self._pair: tuple[str, str] | None = None
        self._items: list[utilities.SyncItem] = []
        self.by_content = QCheckBox(tr("Comparar contenido (más lento)"))
        self.go = QPushButton(tr("Comparar paneles"))
        self.to_dest = QPushButton(tr("Copiar origen → destino"), enabled=False)
        self.to_source = QPushButton(tr("Copiar destino → origen"), enabled=False)
        self.summary = QLabel(tr("Compara las carpetas abiertas en los dos paneles"))
        self.results = _table([tr("Elemento"), tr("Estado")])
        self.results.setSortingEnabled(False)
        top = QHBoxLayout()
        top.addWidget(self.by_content)
        top.addStretch(1)
        top.addWidget(self.go)
        top.addWidget(self.to_dest)
        top.addWidget(self.to_source)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(top)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.summary)
        self.go.clicked.connect(self.start)
        self.to_dest.clicked.connect(lambda: self._copy(True))
        self.to_source.clicked.connect(lambda: self._copy(False))

    def start(self) -> None:
        pair = self._get_pair()
        if pair is None:
            self.summary.setText(tr("⚠ Abre dos paneles para comparar"))
            return
        self._pair = pair
        by_content = self.by_content.isChecked()
        self.go.setEnabled(False)
        self.summary.setText(tr("Comparando…"))
        run_bg(lambda sink: utilities.compare_dirs(*pair, by_content, lambda: sink.is_cancelled),
               self._finished, self._failed)

    def _finished(self, items: list[utilities.SyncItem]) -> None:
        self.go.setEnabled(True)
        self._items = items
        self.results.setRowCount(len(items))
        for row, item in enumerate(items):
            self.results.setItem(row, 0, QTableWidgetItem(item.rel))
            self.results.setItem(row, 1, QTableWidgetItem(SYNC_LABELS[item.status]))
        count_a = sum(i.status in ("only_a", "newer_a") for i in items)
        count_b = sum(i.status in ("only_b", "newer_b") for i in items)
        same = tr("Las carpetas coinciden") if not items else tr("{count} diferencias", count=len(items))
        self.summary.setText(same)
        self.to_dest.setEnabled(count_a > 0)
        self.to_source.setEnabled(count_b > 0)

    def _failed(self, exc: BaseException) -> None:
        self.go.setEnabled(True)
        self.summary.setText(f"⚠ {exc}")

    def _copy(self, to_dest: bool) -> None:
        if self._pair is None:
            return
        a, b = self._pair
        wanted = ("only_a", "newer_a") if to_dest else ("only_b", "newer_b")
        source_root, dest_root = (a, b) if to_dest else (b, a)
        rels = [i.rel for i in self._items if i.status in wanted]
        if not rels:
            return

        def work(sink):
            total = OpResult()
            for rel in rels:
                sink.check()
                target_dir = os.path.dirname(os.path.join(dest_root, rel))
                os.makedirs(target_dir, exist_ok=True)
                part = fsops.transfer([os.path.join(source_root, rel)], target_dir, policy=Collision.REPLACE, sink=sink)
                total.done += part.done
                total.errors.extend(part.errors)
                if part.cancelled:
                    total.cancelled = True
                    break
            return total

        self.runJob.emit(tr("Sincronizar {count} elementos", count=len(rels)), work)
        self.to_dest.setEnabled(False)
        self.to_source.setEnabled(False)


class DupePanel(QWidget):
    runJob = Signal(str, object)
    navigateTo = Signal(str, str)

    def __init__(self, get_roots, trash, parent=None) -> None:
        super().__init__(parent)
        self._get_roots = get_roots
        self._trash = trash
        self._call = None
        self.go = QPushButton(tr("Buscar duplicados en la carpeta actual"))
        self.stop = QPushButton(tr("Detener"), enabled=False)
        self.remove = QPushButton(tr("Enviar selección a la papelera"), enabled=False)
        self.summary = QLabel()
        self.results = _table([tr("Archivo"), tr("Grupo"), tr("Tamaño")])
        top = QHBoxLayout()
        top.addWidget(self.go)
        top.addWidget(self.stop)
        top.addStretch(1)
        top.addWidget(self.remove)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(top)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.summary)
        self.go.clicked.connect(self.start)
        self.stop.clicked.connect(lambda: self._call and self._call.cancel())
        self.remove.clicked.connect(self._remove)
        self.results.itemSelectionChanged.connect(
            lambda: self.remove.setEnabled(bool(self.results.selectionModel().selectedRows())))
        self.results.cellDoubleClicked.connect(
            lambda row, _c: self.navigateTo.emit(os.path.dirname(self.results.item(row, 0).text()),
                                                 self.results.item(row, 0).text()))

    def start(self) -> None:
        roots = self._get_roots()
        self.go.setEnabled(False)
        self.stop.setEnabled(True)
        self.summary.setText(tr("Analizando…"))
        self.results.setRowCount(0)
        self._call = run_bg(lambda sink: utilities.find_duplicates(roots, 1, lambda: sink.is_cancelled),
                            self._finished, self._failed)

    def _finished(self, groups: list[list[str]]) -> None:
        self._call = None
        self.go.setEnabled(True)
        self.stop.setEnabled(False)
        self.results.setRowCount(sum(len(g) for g in groups))
        row = wasted = 0
        for number, group in enumerate(groups, 1):
            try:
                size = os.path.getsize(group[0])
            except OSError:
                size = 0
            wasted += size * (len(group) - 1)
            for path in group:
                self.results.setItem(row, 0, QTableWidgetItem(path))
                self.results.setItem(row, 1, QTableWidgetItem(str(number)))
                self.results.setItem(row, 2, QTableWidgetItem(format_size(size)))
                row += 1
        self.summary.setText(tr("{count} grupos de duplicados · {value} recuperables", count=len(groups), value=format_size(wasted)))

    def _failed(self, exc: BaseException) -> None:
        self._call = None
        self.go.setEnabled(True)
        self.stop.setEnabled(False)
        self.summary.setText(f"⚠ {exc}")

    def _remove(self) -> None:
        rows = sorted({i.row() for i in self.results.selectionModel().selectedRows()})
        paths = [self.results.item(r, 0).text() for r in rows]
        if not paths:
            return
        groups = {self.results.item(r, 1).text() for r in rows}
        for group in groups:
            members = sum(1 for r in range(self.results.rowCount()) if self.results.item(r, 1).text() == group)
            selected = sum(1 for r in rows if self.results.item(r, 1).text() == group)
            if selected >= members:
                QMessageBox.warning(self, tr("Duplicados"), tr("Has seleccionado todas las copias del grupo {group}. Deja al menos una.", group=group))
                return
        answer = QMessageBox.question(self, tr("Duplicados"), tr("¿Enviar {count} archivos a la papelera?", count=len(paths)))
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.runJob.emit(tr("Eliminar duplicados"), lambda sink: fsops.delete_paths(paths, False, self._trash, sink))
        for row in reversed(rows):
            self.results.removeRow(row)


class UtilityPanel(QTabWidget):
    def __init__(self, jobs: JobsPanel, find: QWidget, sync: SyncPanel, dupes: DupePanel, log: LogPanel, parent=None) -> None:
        super().__init__(parent)
        self.jobs, self.find, self.sync, self.dupes, self.log = jobs, find, sync, dupes, log
        self.addTab(jobs, tr("Trabajos"))
        self.addTab(find, tr("Buscar"))
        self.addTab(sync, tr("Sincronizar"))
        self.addTab(dupes, tr("Duplicados"))
        self.addTab(log, tr("Registro"))
