"""Visor de vídeo: elegir un área, con o sin proporción fija, para exportar solo esa parte o guardar ese trozo del fotograma."""
import os
import subprocess

import pytest

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtMultimedia import QVideoFrame
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QToolButton, QWidget, QWidgetAction

from directory_commander_tux_tux.core import media_info
from directory_commander_tux_tux.core.video_clip import ClipOptions, clip_args
from directory_commander_tux_tux.ui.crop_overlay import CropOverlay
from tests.test_ui import app, open_video, tree, video_folder, wait_until, window  # noqa: F401 - fixtures
from tests.test_video_playlist import _as_if_playing

FFMPEG = media_info.find_tool("ffmpeg")


def overlay_on(size=QSize(1920, 1080), screen=QRectF(0, 0, 192, 108)):
    host = QWidget()
    host.resize(200, 120)
    overlay = CropOverlay(host)
    overlay.setGeometry(host.rect())
    overlay.image_size = size
    overlay.image_on_screen = lambda: screen  # una décima parte: 10 píxeles del vídeo por cada uno de la pantalla
    host.show()
    return host, overlay


def test_a_preset_gives_the_largest_centred_area_with_that_shape(app):
    _host, overlay = overlay_on()
    assert overlay.fitted(9 / 16) == QRect(656, 0, 608, 1080)  # vertical dentro de horizontal: todo el alto, centrada
    assert overlay.fitted(16 / 9) == QRect(0, 0, 1920, 1080)
    overlay.selection = QRect(100, 100, 800, 800)
    area = overlay.fitted(16 / 9)
    assert area.width() == 800 and area.height() == 450 and area.center() == QRect(100, 100, 800, 800).center()  # dentro de la actual


def test_dragging_keeps_the_shape_when_one_is_chosen(app):
    _host, overlay = overlay_on()
    overlay.aspect = 16 / 9
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
    QTest.mouseMove(overlay, QPoint(110, 30))  # se arrastra en diagonal, con otra forma
    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(110, 30))
    area = overlay.selection
    assert area.topLeft() == QPoint(100, 100) and area.width() == 1000 and abs(area.height() - 563) <= 1
    overlay.aspect = None  # libre: la que se dibuje
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(150, 5))
    QTest.mouseMove(overlay, QPoint(170, 90))
    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(170, 90))
    assert overlay.selection == QRect(1500, 50, 200, 850)


def test_the_area_is_cropped_after_rotating_with_even_sizes():
    args = clip_args("ffmpeg", "v.mp4", "c.mp4", 0, 1_000, ClipOptions(fast=True, rotation=90, crop=(10, 20, 607, 341)))
    assert args[args.index("-vf") + 1] == "transpose=1,crop=606:340:10:20" and "copy" not in args  # con área, no se copia sin más
    gif = clip_args("ffmpeg", "v.mp4", "c.gif", 0, 1_000, ClipOptions(kind="gif", width=0, crop=(0, 0, 100, 50)))
    assert gif[gif.index("-filter_complex") + 1].startswith("fps=15,crop=100:50:0:0,split")


def test_choosing_an_area_in_the_viewer_and_saving_it(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    try:
        _as_if_playing(viewer)
        monkeypatch.setattr(viewer, "video_size", lambda: QSize(640, 360))
        assert viewer.current_area() is None and not viewer.actions_by_key["save_area"].isEnabled()
        viewer.set_area_aspect(9 / 16)  # elegir la proporción activa el área, con la mayor de esa forma
        assert viewer.area.isVisible() and viewer.current_area() == QRect(219, 0, 202, 360)
        assert viewer.status_labels["area"].text() == "Área: 202 x 360" or "202 x 360" in viewer.status_labels["area"].text()
        assert viewer.actions_by_key["save_area"].isEnabled() and viewer.actions_by_key["export_segment"].isEnabled()
        image = QImage(640, 360, QImage.Format.Format_RGB32)
        image.fill(QColor("green"))
        monkeypatch.setattr(viewer.media, "current_frame", lambda: QVideoFrame(image))
        target = os.path.join(str(video_folder), "trozo.png")
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (target, ""))
        viewer.actions_by_key["save_area"].trigger()
        assert wait_until(lambda: os.path.isfile(target))
        assert wait_until(lambda: QImage(target).size() == QSize(202, 360))  # solo el área
        menus = []
        # Cambiar exec en la clase no tiene efecto en PySide: el menú de verdad esperaría un clic. En el objeto sí.
        monkeypatch.setattr(viewer.save_menu, "exec", lambda *args: menus.append([action.text() for action in viewer.save_menu.actions()]))
        viewer.save_frame_or_area()  # con área, el botón ofrece las dos cosas
        assert menus and len(menus[0]) == 2
        save_button = viewer.toolbar.widgetForAction(viewer.actions_by_key["save_frame"])
        assert save_button.menu() is viewer.save_menu  # y su botón lleva la flecha que lo indica
        assert save_button.popupMode() == QToolButton.ToolButtonPopupMode.MenuButtonPopup
        viewer.actions_by_key["area_clear"].trigger()
        assert not viewer.area.isVisible() and viewer.current_area() is None and viewer.status_labels["area"].text() == ""
        assert save_button.menu() is None  # sin área, guardar es un clic, sin flecha
    finally:
        viewer.close()


def test_the_export_dialog_offers_only_the_area(window, video_folder):
    from directory_commander_tux_tux.ui.clip_export import ClipExportDialog
    source = os.path.normpath(str(video_folder / "uno.mp4"))
    dialog = ClipExportDialog(source, [(0, 1_000)], False, area=QRect(10, 20, 300, 400))
    assert not dialog.only_area.isHidden() and dialog.only_area.isChecked() and not dialog.fast.isEnabled()
    assert dialog.options(0, False, False).crop == (10, 20, 300, 400)
    dialog.only_area.setChecked(False)
    assert dialog.fast.isEnabled() and dialog.options(0, False, False).crop is None
    plain = ClipExportDialog(source, [(0, 1_000)], False)
    assert plain.only_area.isHidden() and plain.options(0, False, False).crop is None


def test_the_proportions_come_grouped_with_a_picture_of_their_shape(window, video_folder, monkeypatch):
    from directory_commander_tux_tux.ui.video_viewer import ASPECT_GROUPS
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    try:
        headings = [action.defaultWidget().text() for action in viewer.area_menu.actions() if isinstance(action, QWidgetAction)]
        assert headings == ["Horizontal", "Vertical", "Movimiento"]
        groups = dict(ASPECT_GROUPS)
        assert all(value > 1 for _key, _name, value in groups["Horizontal"]) and all(value < 1 for _key, _name, value in groups["Vertical"])
        choices = viewer._aspect_group.actions()
        assert len(choices) == sum(len(group) for _title, group in ASPECT_GROUPS)
        assert all(not choice.icon().isNull() for choice in choices)
        assert any(choice.text().startswith("9:16") for choice in choices)
        area_button = viewer.toolbar.widgetForAction(viewer.actions_by_key["area"])
        assert area_button.menu() is viewer.area_menu and area_button.popupMode() == QToolButton.ToolButtonPopupMode.MenuButtonPopup
        assert viewer.actions_by_key["area"].menu() is None  # en los menús sigue siendo una orden que se marca, no un submenú
    finally:
        viewer.close()


# ---------------------------------------------------------------- área que se mueve con el vídeo
def test_a_moving_area_goes_in_a_straight_line_between_its_positions():
    from directory_commander_tux_tux.core import area_path
    keys = area_path.set_key([], 2_000, 400, 100)
    keys = area_path.set_key(keys, 0, 0, 0)  # en cualquier orden
    assert keys == [(0, 0, 0), (2_000, 400, 100)]
    assert area_path.position_at(keys, -5) == (0, 0) and area_path.position_at(keys, 9_000) == (400, 100)  # antes y después, quieta
    assert area_path.position_at(keys, 500) == (100, 25) and area_path.position_at(keys, 1_000) == (200, 50)
    assert area_path.set_key(keys, 2_010, 300, 90, tolerance=20) == [(0, 0, 0), (2_010, 300, 90)]  # a medio fotograma: la cambia
    assert area_path.remove_key(keys, 1_990, tolerance=20) == [(0, 0, 0)]
    assert area_path.key_near(keys, 1_990, 20) == (2_000, 400, 100) and area_path.key_near(keys, 1_000, 20) is None
    # Otro tamaño: cada posición conserva su centro, sin salirse del vídeo.
    assert area_path.resized([(0, 100, 100), (1_000, 0, 0)], (200, 200), (100, 100), (640, 360)) == [(0, 150, 150), (1_000, 50, 50)]
    assert area_path.crop_expression([(0, 5, 7)], 1) == "5"  # una sola: quieta
    expression = area_path.crop_expression(keys, 1, offset_ms=1_000)
    assert expression.startswith("if(lt((t+1.000),0.000),0,") and "400" in expression


def test_exports_follow_each_piece_of_a_moving_area():
    path = ((0, 0, 0), (2_000, 400, 100))
    options = ClipOptions(crop=(0, 0, 120, 120), crop_path=path)
    args = clip_args("ffmpeg", "v.mp4", "c.mp4", 1_000, 1_500, options)
    crop = args[args.index("-vf") + 1]
    assert crop.startswith("crop=120:120:'if(") and "(t+1.000)" in crop  # el tiempo del trozo empieza donde empieza en el original
    from directory_commander_tux_tux.core.video_clip import segments_args
    joined = segments_args("ffmpeg", "v.mp4", "c.mp4", [(0, 500), (1_500, 2_000)], options)
    graph = joined[joined.index("-filter_complex") + 1]
    assert "[0:v:0]crop=120:120:'if(lt(t,0.000)" in graph and "(t+1.500)" in graph  # cada trozo, con su tiempo, antes de unirlos
    assert "[p0][0:a:0][p1][1:a:0]concat" in graph and graph.endswith("[cv]null[v]")


@pytest.mark.skipif(FFMPEG is None, reason="sin FFmpeg")
def test_ffmpeg_really_keeps_a_moving_square_inside_the_area(tmp_path):
    from PySide6.QtGui import QImage
    from directory_commander_tux_tux.core.video_clip import export_clip, segments_args
    source = str(tmp_path / "cuadro.mp4")
    # Un cuadrado blanco de 40 píxeles que cruza el vídeo a 200 píxeles por segundo.
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                    "color=black:s=640x360:r=25:d=3[b];color=white:s=40x40:r=25:d=3[w];[b][w]overlay=x='t*200':y=160:shortest=1",
                    "-pix_fmt", "yuv420p", source], check=True, timeout=60)
    # El área de 120 x 120, centrada en el cuadrado en dos momentos: entre ellos lo sigue.
    path = ((500, 100 + 20 - 60, 120), (2_500, 500 + 20 - 60, 120))
    options = ClipOptions(crop=(0, 0, 120, 120), crop_path=path)
    for name, args in (("uno.mp4", clip_args(FFMPEG, source, str(tmp_path / "uno.mp4"), 1_000, 2_000, options)),
                       ("dos.mp4", segments_args(FFMPEG, source, str(tmp_path / "dos.mp4"), [(700, 1_200), (1_800, 2_300)], options, audio=False))):
        clip = export_clip(args, 1_000)
        for moment in ("0.2", "0.8"):
            frame = str(tmp_path / f"{name}-{moment}.png")
            subprocess.run([FFMPEG, "-v", "error", "-ss", moment, "-i", clip, "-frames:v", "1", frame], check=True, timeout=60)
            image = QImage(frame)
            assert image.size() == QSize(120, 120)
            assert image.pixelColor(60, 60).lightness() > 200, (name, moment)  # el cuadrado, en medio del área
            assert image.pixelColor(5, 60).lightness() < 60 and image.pixelColor(114, 60).lightness() < 60, (name, moment)


def test_moving_the_area_at_another_moment_adds_a_position(window, video_folder, monkeypatch):
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    now = {"ms": 0}
    try:
        _as_if_playing(viewer)
        monkeypatch.setattr(viewer, "video_size", lambda: QSize(640, 360))
        monkeypatch.setattr(viewer.media.player, "position", lambda: now["ms"])
        monkeypatch.setattr(viewer.media, "frame_interval_us", lambda: 40_000)
        assert not viewer.actions_by_key["area_motion"].isEnabled()  # sin área, no hay nada que mover
        viewer.set_area_aspect(1.0)
        assert viewer.current_area() == QRect(140, 0, 360, 360)
        viewer.actions_by_key["area_motion"].trigger()
        assert viewer.area_keys == [(0, 140, 0)] and viewer.actions_by_key["area_motion"].isChecked()
        now["ms"] = 2_000
        viewer.area.set_selection(QRect(280, 0, 360, 360))  # como si se arrastrara en otro momento
        assert viewer.area_keys == [(0, 140, 0), (2_000, 280, 0)]
        assert viewer.media.seek.area_keys == [0, 2_000] and "2 posiciones" in viewer.status_labels["area"].text()
        now["ms"] = 1_000
        viewer._follow_area()  # al reproducir, el área va donde toca
        assert viewer.current_area() == QRect(210, 0, 360, 360)
        assert viewer.area_keys == [(0, 140, 0), (2_000, 280, 0)]  # moverla el vídeo no añade posiciones
        viewer.area.set_selection(QRect(220, 10, 300, 300))  # otro tamaño: en todas, con su centro
        assert [key[0] for key in viewer.area_keys] == [0, 1_000, 2_000] and viewer._area_size == (300, 300)
        assert viewer.area_keys[0] == (0, 170, 30)
        dialogs = []

        class Dialog:
            from PySide6.QtWidgets import QDialog
            DialogCode = QDialog.DialogCode

            def __init__(self, *args, **kwargs):
                dialogs.append(kwargs)

            def exec(self):
                return 0

        monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.ClipExportDialog", Dialog)
        monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.find_ffmpeg", lambda config: "ffmpeg")
        monkeypatch.setattr(viewer.media.player, "duration", lambda: 3_000)
        viewer.export_segment()
        assert dialogs and dialogs[0]["area_path"] == viewer.area_keys  # al exportar, el área sigue sus posiciones
        now["ms"] = 1_010
        viewer.actions_by_key["area_key_remove"].trigger()  # a medio fotograma de una: la quita
        assert [key[0] for key in viewer.area_keys] == [0, 2_000]
        viewer.actions_by_key["area_motion"].trigger()  # desactivarlo deja el área quieta donde está
        assert viewer.area_keys == [] and viewer.media.seek.area_keys == [] and viewer.current_area() is not None
    finally:
        viewer.close()


def test_the_export_dialog_follows_a_moving_area(window, video_folder):
    from directory_commander_tux_tux.ui.clip_export import ClipExportDialog
    source = os.path.normpath(str(video_folder / "uno.mp4"))
    path = [(0, 0, 0), (1_000, 100, 50)]
    dialog = ClipExportDialog(source, [(0, 1_000)], False, area=QRect(10, 20, 300, 200), area_path=path)
    assert "2 posiciones" in dialog.only_area.text()
    assert dialog.options(0, False, False).crop_path == tuple(path)
    dialog.only_area.setChecked(False)
    assert dialog.options(0, False, False).crop_path == ()


def test_long_filters_go_in_a_file_with_the_option_each_ffmpeg_knows(tmp_path, monkeypatch):
    from directory_commander_tux_tux.core import video_clip
    short = ["ffmpeg", "-i", "v.mp4", "-vf", "crop=2:2:0:0", "c.mp4"]
    assert video_clip.with_filter_files(short, str(tmp_path)) == (short, [])  # corto: en la orden, como siempre
    long_filter = "crop=2:2:'" + "+0" * 5_000 + "':0"
    args = ["ffmpeg", "-i", "v.mp4", "-filter_complex", long_filter, "c.mp4"]
    for major, option in ((9, "-/filter_complex"), (7, "-/filter_complex"), (None, "-/filter_complex"), (6, "-filter_complex_script")):
        monkeypatch.setattr(video_clip, "ffmpeg_major", lambda _ffmpeg, m=major: m)
        changed, written = video_clip.with_filter_files(args, str(tmp_path))
        assert changed[3] == option and changed[4] == written[0]
        with open(written[0], encoding="utf-8") as script:
            assert script.read() == long_filter
    vf = ["ffmpeg", "-i", "v.mp4", "-vf", long_filter, "c.mp4"]
    monkeypatch.setattr(video_clip, "ffmpeg_major", lambda _ffmpeg: 5)
    assert video_clip.with_filter_files(vf, str(tmp_path))[0][3] == "-filter_script:v"


@pytest.mark.skipif(FFMPEG is None, reason="sin FFmpeg")
def test_ffmpeg_follows_hundreds_of_positions_beyond_the_command_line_limit(tmp_path):
    from PySide6.QtGui import QImage
    from directory_commander_tux_tux.core.video_clip import export_clip, segments_args
    source = str(tmp_path / "cuadro.mp4")
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                    "color=black:s=640x360:r=25:d=3[b];color=white:s=40x40:r=25:d=3[w];[b][w]overlay=x='t*200':y=160:shortest=1",
                    "-pix_fmt", "yuv420p", source], check=True, timeout=60)
    # Como al arrastrar el área mientras se reproduce: una posición cada 5 ms, siempre centrada en el cuadrado.
    path = tuple((ms, round(ms / 1000 * 200) + 20 - 60 if ms >= 300 else 0, 120) for ms in range(0, 2_800, 5))
    options = ClipOptions(crop=(0, 0, 120, 120), crop_path=path)
    args = clip_args(FFMPEG, source, str(tmp_path / "largo.mp4"), 1_000, 2_000, options)
    assert len(" ".join(args)) > 32_767  # más de lo que admite una orden en Windows
    for name, command in (("largo.mp4", args),
                          ("unidos.mp4", segments_args(FFMPEG, source, str(tmp_path / "unidos.mp4"), [(700, 1_200), (1_800, 2_300)], options, audio=False))):
        clip = export_clip(command, 1_000)
        frame = str(tmp_path / f"{name}.png")
        subprocess.run([FFMPEG, "-v", "error", "-ss", "0.6", "-i", clip, "-frames:v", "1", frame], check=True, timeout=60)
        image = QImage(frame)
        assert image.size() == QSize(120, 120) and image.pixelColor(60, 60).lightness() > 200, name
        assert image.pixelColor(5, 60).lightness() < 60 and image.pixelColor(114, 60).lightness() < 60, name


def test_the_ffmpeg_expression_stays_shallow_and_matches_the_preview():
    import re
    from directory_commander_tux_tux.core import area_path
    keys = [(i * 37, (i * 13) % 500, (i * 7) % 300) for i in range(2_000)]
    expression = area_path.crop_expression(keys, 1, offset_ms=500)
    depth = deepest = 0
    for char in expression:
        depth += {"(": 1, ")": -1}.get(char, 0)
        deepest = max(deepest, depth)
    assert deepest < 60  # FFmpeg no admite más de unos 100 niveles; en cadena serían miles
    python = re.sub(r"\bt\b", "T", expression.replace("if(", "IF(").replace("gte(", "GTE(").replace("lt(", "LT("))
    names = {"IF": lambda c, a, b: a if c else b, "LT": lambda a, b: a < b, "GTE": lambda a, b: a >= b}
    compiled = compile(python, "expresión", "eval")
    for ms in range(-600, 75_000, 97):
        value = eval(compiled, dict(names, T=ms / 1000))  # lo que calcularía FFmpeg en ese fotograma del trozo
        assert abs(value - area_path.position_at(keys, ms + 500)[0]) <= 1, ms


def test_buttons_that_do_not_fit_open_as_a_list(window, video_folder, monkeypatch):
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QMenu
    open_video(window, video_folder, monkeypatch)
    viewer = window._viewers[0]
    try:
        viewer.resize(360, 400)
        QApplication.processEvents()
        ext = viewer.toolbar.findChild(QToolButton, "qt_toolbar_ext_button")
        assert ext is not None and ext.isVisible()
        shown = []

        class RecordedMenu(QMenu):  # cambiar exec en la clase no tiene efecto en PySide
            def exec(self, *args):
                shown.append([action.text() for action in self.actions() if not action.isSeparator()])

        monkeypatch.setattr("directory_commander_tux_tux.ui.video_viewer.QMenu", RecordedMenu)
        press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(3, 3), QPointF(ext.mapToGlobal(QPoint(3, 3))),
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(ext, press)
        assert shown and shown[0]  # una lista con los que no caben, como en el visor de imágenes
        assert not viewer.toolbar.isFloating() and viewer.toolbar.height() < 60  # y no la fila de más de Qt
    finally:
        viewer.close()


def test_leaving_fullscreen_returns_to_how_the_window_was():
    from directory_commander_tux_tux.ui.window_state import enter_fullscreen, leave_fullscreen
    calls = []

    class Window:
        maximized = True

        def isMaximized(self):
            return self.maximized

        def winId(self):
            return 0  # sin ventana de verdad: el ajuste de Windows no hace nada

        def showFullScreen(self):
            calls.append("full")

        def showMaximized(self):
            calls.append("max")

        def showNormal(self):
            calls.append("normal")

    window = Window()
    assert enter_fullscreen(window) is True
    leave_fullscreen(window, True)
    window.maximized = False
    assert enter_fullscreen(window) is False
    leave_fullscreen(window, False)
    assert calls == ["full", "max", "full", "normal"]
