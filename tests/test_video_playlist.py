"""Visor de vídeo: lista de reproducción, ver a tamaño real y controles que se ocultan en pantalla completa."""
import os
import random

from PySide6.QtCore import QPoint, QSize
from PySide6.QtWidgets import QToolButton

from directory_commander_tux_tux.ui import playlist as playlist_module
from directory_commander_tux_tux.ui.playlist import PlaylistDock, next_index
from tests.test_ui import app, open_video, tree, video_folder, wait_until, window  # noqa: F401 - fixtures


def _as_if_playing(viewer):
    """Los vídeos de prueba no son vídeos de verdad: el visor enseña su página de error. Se espera a que llegue y se muestra el reproductor."""
    wait_until(lambda: viewer.stack.currentWidget() is viewer.failure_page, 3)
    viewer.stack.setCurrentWidget(viewer.media)
    viewer.media.pages.setCurrentWidget(viewer.media.video)


# ---------------------------------------------------------------- qué toca después
def test_what_comes_next_depends_on_the_mode():
    assert next_index("sequence", 0, 3) == 1 and next_index("sequence", 2, 3) is None  # tras el último, se para
    assert next_index("repeat_all", 2, 3) == 0
    assert next_index("repeat_one", 1, 3) == 1
    assert next_index("repeat_all", -1, 3) == 0 and next_index("sequence", -1, 3) == 0  # lo que suena no estaba en la lista
    picks = {next_index("repeat_all", 1, 4, True, (), random.Random(seed)) for seed in range(30)}
    assert picks and 1 not in picks and picks <= {0, 2, 3}  # aleatorio: nunca el mismo dos veces seguidas
    assert next_index("sequence", 1, 4, True, {0, 2, 3}) is None  # ya sonaron todos: se para
    assert next_index("repeat_all", 1, 4, True, {0, 2, 3}, random.Random(1)) in {0, 2, 3}  # o vuelta a empezar
    assert next_index("repeat_all", 0, 4, True, {0, 1, 2}) == 3  # el único que falta
    assert next_index("sequence", 0, 0) is None


def test_the_dock_adds_only_playable_files_without_repeating(app, tmp_path):
    files = []
    for name in ("a.mp4", "b.mkv", "c.mp3", "nota.txt"):
        (tmp_path / name).write_bytes(b"x")
        files.append(str(tmp_path / name))
    dock = PlaylistDock({})
    changes = []
    dock.changed.connect(changes.append)
    dock.show_list([files[0]], 0)
    dock.add_paths(files + [files[1]])  # el texto no se reproduce, y lo repetido no se añade dos veces
    assert changes[-1] == [files[0], files[1], files[2]]
    dock.show_list(changes[-1], 0)
    dock.add_paths([str(tmp_path / "no-existe.mp4")])
    assert len(changes) == 1
    dock.list.item(1).setSelected(True)
    dock.remove_selected()
    assert changes[-1] == [files[0], files[2]]
    dock.show_list([files[0], files[2]], 0)
    dock.add_paths([files[1]], row=0)  # soltado sobre el primero: va delante
    assert changes[-1] == [files[1], files[0], files[2]]
    assert dock.current_mode == "repeat_all"  # de serie, repetir toda la lista
    dock.shuffle.click()
    assert dock.shuffled and dock.config[playlist_module.SHUFFLE_KEY] is True
    dock.show_list([files[0], files[2]], 0)
    remove = dock.list.itemWidget(dock.list.item(1)).findChildren(QToolButton)[0]  # el botón de quitar de cada fila
    remove.click()
    assert changes[-1] == [files[0]]


# ---------------------------------------------------------------- en el visor
def test_the_playlist_replaces_the_folder_list_and_follows_its_mode(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    media, dock = viewer.media, viewer.playlist_dock
    first = viewer.current_path
    folder = list(viewer.paths)
    try:
        viewer.actions_by_key["playlist"].trigger()
        assert viewer.playlist_active() and viewer.paths == [first] and dock.isVisible()
        others = [os.path.normpath(str(video_folder / name)) for name in ("dos.mkv", "tres.mp4")]
        dock.add_paths(others + [str(video_folder / "a.txt")])
        assert viewer.paths == [first] + others and viewer.index == 0
        assert viewer.status_labels["position"].text() == "1/3"
        assert dock.current_mode == "repeat_all"  # de serie
        media.finished.emit()  # terminó el primero
        assert viewer.index == 1 and viewer.current_path == others[0]
        viewer.go_to_index(2)
        media.finished.emit()
        assert viewer.index == 0  # repetir la lista: del último al primero
        dock.mode.setCurrentIndex(dock.mode.findData("sequence"))
        viewer.go_to_index(2)
        media.finished.emit()
        assert viewer.index == 2  # en orden: tras el último se para
        dock.mode.setCurrentIndex(dock.mode.findData("repeat_one"))
        assert media.loops_override is True  # el reproductor repite el archivo solo
        dock.mode.setCurrentIndex(dock.mode.findData("sequence"))
        assert media.loops_override is False
        viewer.actions_by_key["playlist"].trigger()  # desactivarla vuelve a la carpeta, sin cortar lo que se ve
        assert not viewer.playlist_active() and viewer.paths == folder and viewer.current_path == others[1]
        assert media.loops_override is None
    finally:
        viewer.close()


def test_removing_or_clearing_keeps_playing_and_the_list_stays_open(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    dock = viewer.playlist_dock
    first = viewer.current_path
    loads = []
    try:
        viewer.toggle_playlist()
        dock.add_paths([str(video_folder / "dos.mkv")])
        monkeypatch.setattr(viewer, "load_current", lambda: loads.append(viewer.current_path))
        dock.list.item(0).setSelected(True)
        dock.remove_selected()  # el que suena: se quita de la lista, pero no se corta
        assert loads == [] and viewer.current_path == first and viewer.index == -1
        assert viewer.status_labels["position"].text() == "–/1"
        dock.clear_button.click()
        assert viewer.playlist_active() and dock.isVisible() and viewer.paths == [] and viewer.current_path == first
        monkeypatch.undo()
        dock.add_paths([str(video_folder / "tres.mp4")])
        viewer.media.finished.emit()  # al terminar lo que sonaba, sigue la lista
        assert viewer.current_path.endswith("tres.mp4") and viewer.index == 0
    finally:
        viewer.close()


def test_clicking_the_resolution_fits_the_window_to_the_video(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    try:
        _as_if_playing(viewer)
        viewer.showNormal()
        viewer.resize(900, 700)
        monkeypatch.setattr(viewer, "video_size", lambda: QSize(320, 240))
        viewer.status_labels["format"].mousePressEvent(None)
        # A escala 1:1: un lado del hueco es el del vídeo y el otro no es menor (la ventana no se estrecha más que su barra de menús).
        assert wait_until(lambda: (abs(viewer.media.video.width() - 320) <= 2 or abs(viewer.media.video.height() - 240) <= 2)
                          and viewer.media.video.width() >= 318 and viewer.media.video.height() >= 238 and viewer.height() < 700)
        monkeypatch.setattr(viewer, "video_size", lambda: QSize(20_000, 15_000))  # más grande que la pantalla: maximizada
        viewer.show_actual_size()
        assert wait_until(lambda: viewer.isMaximized())
    finally:
        viewer.close()


def test_in_fullscreen_the_controls_hide_and_come_back_near_the_bottom(window, video_folder, monkeypatch):
    from directory_commander_tux_tux.ui import video_viewer
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    controls = viewer.media.controls
    where = {"point": QPoint(0, 0)}
    monkeypatch.setattr(video_viewer.QCursor, "pos", lambda: where["point"])
    try:
        _as_if_playing(viewer)
        assert viewer.media.pin_button.isHidden()  # la chincheta, solo en pantalla completa
        viewer.toggle_fullscreen()
        assert wait_until(lambda: viewer.isFullScreen()) and viewer._controls_timer.isActive()
        _as_if_playing(viewer)
        assert wait_until(lambda: not viewer.media.pin_button.isHidden())
        video_size = viewer.media.video.size()
        where["point"] = viewer.media.mapToGlobal(QPoint(10, 10))  # arriba: lejos de los controles
        viewer._controls_seen -= 10
        viewer._check_controls()
        assert not controls.isVisible()
        assert viewer.media.video.size() == video_size  # los controles van encima: ocultarlos no cambia el vídeo de tamaño
        where["point"] = viewer.media.mapToGlobal(QPoint(10, viewer.media.height() - 20))  # cerca del borde de abajo
        viewer._check_controls()
        assert controls.isVisible()
        viewer.media.pin_button.click()  # fijados: no se ocultan
        where["point"] = viewer.media.mapToGlobal(QPoint(10, 10))
        viewer._controls_seen -= 10
        viewer._check_controls()
        assert controls.isVisible() and window.config["video_fullscreen_controls_pinned"] is True
        assert viewer.actions_by_key["pin_controls"].isChecked()
        viewer.toggle_fullscreen()
        assert controls.isVisible() and not viewer._controls_timer.isActive()
        assert viewer.media.pin_button.isHidden()
    finally:
        viewer.close()


def test_switching_files_in_a_list_keeps_the_last_frame_until_the_next_one_arrives(app, tmp_path, monkeypatch):
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtMultimedia import QVideoFrame
    from directory_commander_tux_tux.ui.media_player import MediaPlayer
    media = MediaPlayer({"viewer_muted": True})
    media.resize(320, 240)
    media.show()
    image = QImage(64, 48, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    media.video.video_item.held = QVideoFrame(image)  # el último fotograma que se vio, aunque Qt ya haya vaciado la imagen al terminar
    media.pages.setCurrentWidget(media.video)
    target = tmp_path / "siguiente.mp4"
    target.write_bytes(b"")
    media.load(str(target), play=False, keep_frame=True)
    # Qt vacía el vídeo al cambiar de archivo: lo tapa una foto del último hasta que llega uno nuevo.
    assert not media.frame_cover.isHidden() and not media.frame_cover.pixmap().isNull()
    media._frame_arrived(QVideoFrame(image))
    assert media.frame_cover.isHidden()
    media.load(str(target), play=False)  # al abrir otro archivo sin más, no hay nada que tapar
    assert media.frame_cover.isHidden()
    media.load(str(target), play=False, keep_frame=True)
    media.drop_frame_cover()  # o si falla, o si no llega nada en un rato
    assert media.frame_cover.isHidden()
    media.pages.setCurrentWidget(media.video)
    media.load(str(target), play=False, keep_frame=True, fade=True)  # transición suave: se desvanece en lugar de quitarse
    media._frame_arrived(QVideoFrame(image))
    assert not media.frame_cover.isHidden() and media._fade_animation.state() == media._fade_animation.State.Running
    assert wait_until(lambda: media.frame_cover.isHidden(), timeout=3)
    media.clear()
    assert media.video.video_item.held is None  # cerrado: ya no hay último fotograma que mantener
    media.close()


def test_the_last_frame_stays_on_screen_when_qt_empties_the_picture(app):
    from PySide6.QtCore import QRectF, QSizeF
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtMultimedia import QVideoFrame
    from PySide6.QtWidgets import QGraphicsScene
    from directory_commander_tux_tux.ui.media_player import SmoothVideoItem
    red = QImage(40, 20, QImage.Format.Format_RGB32)
    red.fill(QColor("red"))
    scene = QGraphicsScene()
    item = SmoothVideoItem()
    scene.addItem(item)
    item.setSize(QSizeF(40, 20))

    def shown() -> QColor:
        picture = QImage(40, 20, QImage.Format.Format_RGB32)
        picture.fill(QColor("black"))
        painter = QPainter(picture)
        scene.render(painter, QRectF(0, 0, 40, 20), QRectF(0, 0, 40, 20))
        painter.end()
        return picture.pixelColor(20, 10)

    item.videoSink().setVideoFrame(QVideoFrame(red))
    assert shown().red() > 200
    item.videoSink().setVideoFrame(QVideoFrame())  # como al terminar un vídeo: Qt manda un fotograma vacío
    assert shown().red() > 200  # sigue el último, no negro
    item.forget_frame()
    assert shown().red() < 50


def test_a_reduced_video_is_averaged_instead_of_skipping_pixels(app):
    from PySide6.QtCore import QRectF, QSizeF
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtMultimedia import QVideoFrame
    from PySide6.QtWidgets import QGraphicsScene
    from directory_commander_tux_tux.ui.media_player import SmoothVideoItem
    stripes = QImage(400, 200, QImage.Format.Format_RGB32)
    for x in range(400):  # columnas de un píxel, negras y blancas: lo más difícil de reducir bien
        for y in range(200):
            stripes.setPixelColor(x, y, QColor("black" if x % 2 else "white"))
    scene = QGraphicsScene()
    item = SmoothVideoItem()
    scene.addItem(item)
    item.setSize(QSizeF(400, 200))
    item.videoSink().setVideoFrame(QVideoFrame(stripes))
    shown = QImage(100, 50, QImage.Format.Format_RGB32)  # a la cuarta parte, como un vídeo grande en una ventana pequeña
    shown.fill(QColor("red"))
    painter = QPainter(shown)
    scene.render(painter, QRectF(0, 0, 100, 50), QRectF(0, 0, 400, 200))
    painter.end()
    values = [shown.pixelColor(x, 25).lightness() for x in range(5, 95)]
    assert all(100 <= value <= 160 for value in values), values  # gris: la media de los dos, no rayas negras o blancas
