"""La cola de copias, la lista de archivos de la ventana de progreso, el tamaño de las unidades en el árbol y cómo se recortan
los nombres largos."""
import threading

from PySide6.QtWidgets import QTreeWidgetItem

from directory_commander_tux_tux.core import fsops
from directory_commander_tux_tux.core.listing import compact_size
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures


# ---------------------------------------------------------------- lista de archivos
def test_every_file_is_listed_from_the_start_and_marked_as_it_goes(tmp_path):
    folder = tmp_path / "serie"
    folder.mkdir()
    for name in ("a.txt", "b.txt"):
        (folder / name).write_text(name)
    (tmp_path / "suelto.txt").write_text("x")
    target = tmp_path / "destino"
    target.mkdir()
    (target / "suelto.txt").write_text("ya estaba")
    state = fsops.TransferState()
    state.plan([str(folder), str(tmp_path / "suelto.txt")])
    assert [row[2] for row in state.files] == ["pending"] * 3  # todos, antes de empezar
    sink = fsops.ProgressSink()
    fsops.transfer([str(folder), str(tmp_path / "suelto.txt")], str(target), policy=fsops.Collision.SKIP, sink=sink)
    status = {row[0].replace("\\", "/").rsplit("/", 1)[-1]: row[2] for row in sink.transfer.files}
    assert status == {"a.txt": "ok", "b.txt": "ok", "suelto.txt": "skipped"} and len(sink.transfer.files) == 3


def test_more_shows_every_file_with_a_tick_or_a_cross(app):
    from directory_commander_tux_tux.ui.transfer_dialog import TransferDialog
    from PySide6.QtCore import Qt
    sink = fsops.ProgressSink()
    sink.transfer = fsops.TransferState(ready=True, total_bytes=300, total_items=3, bytes_done=100)
    for name in ("uno", "dos", "tres"):
        sink.transfer._plan_one(f"D:/{name}.mkv")
    sink.transfer.file_started("D:/uno.mkv", 100)[2] = "ok"
    sink.transfer.file_started("D:/dos.mkv", 100)
    dialog = TransferDialog("Copiando", "D:/", "I:/", sink)
    dialog._tick_timer.stop()
    assert dialog.list_box.isHidden() and dialog.more_button.text() == "Más"
    height = dialog.height()
    dialog.toggle_list()
    model = dialog.files_model
    assert dialog.list_shown() and dialog.more_button.text() == "Menos" and dialog.height() > height
    assert model.rowCount() == 3  # todos desde el principio
    texts = [model.data(model.index(row, 2)) for row in range(3)]
    assert texts == ["OK", "Copiando…", ""]  # lo pendiente, sin estado hasta que se copia
    assert model.data(model.index(0, 1)) == "100 B" or "B" in model.data(model.index(0, 1))  # tamaño legible
    assert model.data(model.index(0, 0), Qt.ItemDataRole.DecorationRole) is not None  # palomita
    assert dialog.files.isColumnHidden(3) and not dialog.only_errors.isEnabled()  # sin errores, ni motivo ni filtro
    sink.transfer.set_status(sink.transfer.files[1], "error", "Acceso denegado")
    dialog.tick(100.0)
    assert model.data(model.index(1, 2)) == "Error" and model.data(model.index(1, 3)) == "Acceso denegado"
    assert model.data(model.index(1, 2), Qt.ItemDataRole.ToolTipRole) == "Acceso denegado"
    assert model.data(model.index(1, 0), Qt.ItemDataRole.DecorationRole) is not None  # tacha
    assert not dialog.files.isColumnHidden(3) and dialog.only_errors.isEnabled() and dialog.only_errors.text() == "Solo errores (1)"
    dialog.only_errors.setChecked(True)  # solo los que fallaron
    assert model.rowCount() == 1 and model.data(model.index(0, 0)) == "D:/dos.mkv"
    dialog.only_errors.setChecked(False)
    assert model.rowCount() == 3
    dialog.toggle_list()
    assert dialog.list_box.isHidden() and dialog.height() == height
    dialog.job_finished()


def test_the_columns_keep_their_width_while_states_change(app):
    from directory_commander_tux_tux.ui.transfer_dialog import TransferDialog
    sink = fsops.ProgressSink()
    sink.transfer = fsops.TransferState(ready=True, total_bytes=200, total_items=2)
    for name in ("uno", "dos"):
        sink.transfer._plan_one(f"D:/{name}.mkv")
    dialog = TransferDialog("Copiando", "D:/", "I:/", sink)
    dialog._tick_timer.stop()
    dialog.toggle_list()
    header = dialog.files.horizontalHeader()
    widths = [header.sectionSize(column) for column in (1, 2)]
    sink.transfer.file_started("D:/uno.mkv", 100)  # «Copiando…»
    dialog.tick(1.0)
    sink.transfer.set_status(sink.transfer.files[0], "ok")
    dialog.tick(2.0)
    assert [header.sectionSize(column) for column in (1, 2)] == widths
    dialog.job_finished()


def test_the_graph_keeps_enough_history_to_fill_a_wide_window(app):
    from directory_commander_tux_tux.ui.transfer_dialog import GRAPH_STEP_PX, SpeedGraph
    graph = SpeedGraph()
    for value in range(5000):
        graph.add_sample(float(value), 1.0)
    assert len(graph.samples) * GRAPH_STEP_PX >= 3840  # una ventana tan ancha como una pantalla 4K


def test_the_window_stays_open_at_the_end_with_the_list_shown_or_an_error(app):
    from directory_commander_tux_tux.ui.transfer_dialog import TransferDialog
    sink = fsops.ProgressSink()
    sink.transfer = fsops.TransferState(ready=True, total_bytes=100, total_items=1, bytes_done=100)
    dialog = TransferDialog("Copiando", "D:/", "I:/", sink)
    dialog._tick_timer.stop()
    dialog.toggle_list()
    dialog.job_finished(keep_open=True, failed=True)
    assert dialog.isVisible() and dialog.cancel_button.text() == "Cerrar" and dialog.skip_button.isHidden()
    assert dialog.windowTitle().startswith("Terminado con errores")
    dialog.cancel_button.click()
    assert not dialog.isVisible()


# ---------------------------------------------------------------- cola
def test_in_tabs_mode_a_copy_started_while_another_runs_waits_in_its_window(app):
    from directory_commander_tux_tux.ui.utility_panels import JobsPanel
    jobs = JobsPanel()
    jobs.queue_mode = "tabs"
    release = threading.Event()
    started = []

    def slow(sink):
        started.append("primera")
        sink.transfer = fsops.TransferState(ready=True)
        release.wait(5)
        return fsops.OpResult(done=1)

    second_done = threading.Event()

    def quick(sink):
        started.append("segunda")
        sink.transfer = fsops.TransferState(ready=True)
        second_done.wait(5)
        return fsops.OpResult(done=1)

    jobs.start("Copiar 1", slow, transfer=("Copiando", "a", "b"), queued=True)
    assert wait_until(lambda: started == ["primera"])
    window = jobs.transfer_windows[0]
    jobs.start("Copiar 2", quick, transfer=("Copiando", "c", "d"), queued=True)
    assert len(jobs.waiting) == 1 and started == ["primera"]  # espera su turno
    assert jobs.transfer_windows == [window]  # sin otra ventana: en la pestaña «Cola» de la que está en marcha
    assert window.tabs.count() == 2 and window.tabs.tabText(1) == "Cola (1)" and not window.tabs.tabBar().isHidden()
    assert "Copiar 2" in window.queue_list.item(0).text() and "c" in window.queue_list.item(0).text()
    release.set()
    assert wait_until(lambda: started == ["primera", "segunda"] and not jobs.waiting)
    assert jobs.transfer_windows == [window]  # la segunda, en la misma ventana
    assert window.tabs.count() == 1  # la cola se vació: queda solo «Progreso»
    second_done.set()
    assert wait_until(lambda: not jobs.transfer_windows and jobs.running == 0)


def test_a_waiting_copy_can_be_removed_and_run_now_skips_the_queue(app):
    from directory_commander_tux_tux.ui.utility_panels import JobsPanel
    jobs = JobsPanel()
    jobs.queue_mode = "tabs"
    release = threading.Event()
    started = []

    def job(name):
        def work(sink):
            started.append(name)
            sink.transfer = fsops.TransferState(ready=True)
            if name == "primera":
                release.wait(5)
            return fsops.OpResult(done=1)
        return work

    jobs.start("1", job("primera"), transfer=("Copiando", "a", "b"), queued=True)
    jobs.start("2", job("en cola"), transfer=("Copiando", "a", "b"), queued=True)
    jobs.waiting[0]["row"].cancel.click()  # se quita de la cola
    assert not jobs.waiting
    jobs.start("3", job("ya"), transfer=("Copiando", "a", "b"), queued=False)  # «Ejecutar»: a la vez
    assert wait_until(lambda: "ya" in started)
    release.set()
    assert wait_until(lambda: jobs.running == 0)
    assert "en cola" not in started


def test_by_default_a_queued_copy_opens_its_own_window_and_waits(app):
    from directory_commander_tux_tux.ui.utility_panels import JobsPanel
    jobs = JobsPanel()
    assert jobs.queue_mode == "windows"
    release, second_done = threading.Event(), threading.Event()
    started = []

    def job(name, gate):
        def work(sink):
            started.append(name)
            sink.transfer = fsops.TransferState(ready=True)
            gate.wait(5)
            return fsops.OpResult(done=1)
        return work

    jobs.start("Copiar 1", job("primera", release), transfer=("Copiando", "a", "b"), queued=True)
    assert wait_until(lambda: started == ["primera"])
    first = jobs.transfer_windows[0]
    jobs.start("Copiar 2", job("segunda", second_done), transfer=("Copiando", "c", "d"), queued=True)
    waiting = jobs.waiting[0]["window"]
    assert waiting is not None and waiting is not first and waiting.waiting  # su propia ventana, en espera
    assert first.tabs.count() == 1  # sin pestaña «Cola» en la otra
    waiting.tick()
    assert "En cola" in waiting.windowTitle() and not waiting.pause_button.isEnabled() and started == ["primera"]
    release.set()
    assert wait_until(lambda: started == ["primera", "segunda"] and not jobs.waiting)
    assert jobs.transfer_windows == [waiting] and not waiting.waiting  # empieza en su ventana al terminar la anterior
    second_done.set()
    assert wait_until(lambda: not jobs.transfer_windows and jobs.running == 0)


def test_a_queued_window_can_be_cancelled_without_starting(app):
    from directory_commander_tux_tux.ui.utility_panels import JobsPanel
    jobs = JobsPanel()
    release = threading.Event()
    started = []

    def job(name):
        def work(sink):
            started.append(name)
            sink.transfer = fsops.TransferState(ready=True)
            if name == "primera":
                release.wait(5)
            return fsops.OpResult(done=1)
        return work

    jobs.start("1", job("primera"), transfer=("Copiando", "a", "b"), queued=True)
    jobs.start("2", job("en cola"), transfer=("Copiando", "c", "d"), queued=True)
    jobs.waiting[0]["window"].cancel()  # «Cancelar» en su ventana: se quita de la cola
    assert not jobs.waiting
    release.set()
    assert wait_until(lambda: jobs.running == 0)
    assert started == ["primera"]


def test_more_files_join_a_copy_that_is_already_running(tmp_path):
    source, target = tmp_path / "origen", tmp_path / "destino"
    source.mkdir()
    target.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (source / name).write_text(name)
    sink = fsops.ProgressSink()
    sink.pause()  # detenida al medir, como si fuera grande
    done = []
    worker = threading.Thread(target=lambda: done.append(fsops.transfer([str(source / "a.txt")], str(target), sink=sink)))
    worker.start()
    assert wait_until(lambda: sink.accepts_more)
    assert sink.add_sources([str(source / "b.txt"), str(source / "c.txt")])
    sink.resume()
    worker.join(10)
    assert done and done[0].ok and sorted(path.name for path in target.iterdir()) == ["a.txt", "b.txt", "c.txt"]
    state = sink.transfer
    assert len(state.files) == 3 and {row[2] for row in state.files} == {"ok"} and state.total_items == 3
    assert not sink.add_sources([str(source / "a.txt")])  # terminada: lo que llegue ahora va aparte


def test_a_copy_with_the_same_source_and_target_joins_the_one_running_or_queued(app):
    from directory_commander_tux_tux.ui.utility_panels import JobsPanel
    jobs = JobsPanel()
    release = threading.Event()
    sinks = []

    def running(sink):
        sink.accepts_more = True
        sinks.append(sink)
        sink.transfer = fsops.TransferState(ready=True)
        release.wait(5)
        return fsops.OpResult(done=1)

    key = (False, False, "d:\\fotos", "e:\\copia")
    jobs.start("Copiar 1 elementos", running, transfer=("Copiando", "D:/fotos", "E:/copia"), queued=True, key=key,
               sources=["D:/fotos/1.jpg"])
    assert wait_until(lambda: sinks)
    assert jobs.merge_transfer(key, ["D:/fotos/2.jpg"])  # en marcha: se suma a ella
    assert sinks[0].take_sources() == ["D:/fotos/2.jpg"]
    assert jobs.merge_transfer(key, ["D:/fotos/1.jpg"])  # ya estaba: no se repite
    assert sinks[0].take_sources() == []
    assert not jobs.merge_transfer((False, False, "d:\\otra", "e:\\copia"), ["D:/otra/x"])  # otro origen: aparte
    other = (True, False, "c:\\a", "c:\\b")
    queued_sources = ["C:/a/1"]
    jobs.start("Mover 1 elementos", lambda sink: fsops.OpResult(), transfer=("Moviendo", "C:/a", "C:/b"), queued=True, key=other,
               sources=queued_sources)
    assert jobs.merge_transfer(other, ["C:/a/2", "C:/a/1"], lambda count: f"Mover {count} elementos")  # en cola
    assert queued_sources == ["C:/a/1", "C:/a/2"] and jobs.waiting[0]["title"] == "Mover 2 elementos"
    release.set()
    assert wait_until(lambda: jobs.running == 0 and not jobs.waiting)


def test_the_queue_notice_offers_ok_run_and_cancel(app):
    from directory_commander_tux_tux.ui.queue_dialog import QueueDialog
    dialog = QueueDialog("Copiar 6 elementos")
    assert dialog.quiet_queue.text() and dialog.never.text()
    from PySide6.QtWidgets import QPushButton
    buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
    buttons["Ejecutar"].click()
    assert dialog.answer == "run"
    dialog = QueueDialog("x")
    dialog.reject()
    assert dialog.answer is None


# ---------------------------------------------------------------- unidades y nombres
def test_drive_sizes_are_written_short():
    assert compact_size(4_000_787_030_016) == "3.64TB" and compact_size(2_000_398_934_016) == "1.82TB"
    assert compact_size(1_000_204_886_016) == "932GB" and compact_size(64 * 1024 ** 3) == "64GB"


def test_the_tree_can_show_each_drive_size_after_its_letter(app):
    from directory_commander_tux_tux.ui.folder_tree import FolderTree
    tree = FolderTree()
    root = QTreeWidgetItem(["Este equipo"])
    tree.addTopLevelItem(root)
    tree.root_item = root
    tree._merge(root, [("Disco local (C:)", "C:\\", True, True, ("NTFS", "", 4_000_787_030_016, 10))])
    drive = root.child(0)
    assert drive.text(0) == "Disco local (C:)"  # de serie, sin tamaño
    tree.set_show_drive_size(True)
    assert drive.text(0) == "Disco local (C:) (3.64TB)"
    tree._show_drive_usage(drive, 4_000_787_030_016, 20)  # cambia el espacio libre: el nombre sigue igual
    assert drive.text(0) == "Disco local (C:) (3.64TB)" and drive.toolTip(0).startswith("Disco local (C:)")
    tree.set_show_drive_size(False)
    assert drive.text(0) == "Disco local (C:)"


def test_long_names_can_be_cut_at_the_end(window):
    from PySide6.QtCore import Qt
    view = window.source
    assert view.thumbs.textElideMode() == Qt.TextElideMode.ElideMiddle  # de serie, por la mitad
    window.config["name_elide"] = "end"
    window._apply_level_colors()
    assert view.thumbs.textElideMode() == Qt.TextElideMode.ElideRight
