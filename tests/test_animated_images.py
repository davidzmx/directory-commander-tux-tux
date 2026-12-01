"""Los GIF animados se reproducen en el visor de imágenes y en el panel de visualización."""
import os
import struct

from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QImageReader
from PySide6.QtWidgets import QMenu

from directory_commander_tux_tux.core.i18n import tr
from directory_commander_tux_tux.core.listing import Entry
from directory_commander_tux_tux.ui.animation import DEFAULT_DELAY_MS, AnimationPlayer, Frames, is_animated, read_frames
from directory_commander_tux_tux.ui.image_viewer import ImageViewer
from directory_commander_tux_tux.ui.preview import PreviewPane
from tests.test_ui import app, image_folder, tree, wait_until, window  # noqa: F401 - fixtures

COLORS = ((255, 0, 0), (0, 160, 0), (0, 0, 255), (255, 255, 255))  # la paleta: el último no se usa


def _pixels(index: int, count: int) -> bytes:
    """Los píxeles de un fotograma de un solo color, en LZW sin comprimir: tras cada dos códigos se vacía la tabla y los códigos siguen siendo de 3 bits."""
    clear, end = 4, 5
    codes = []
    for start in range(0, count, 2):
        codes += [clear] + [index] * min(2, count - start)
    codes.append(end)
    bits = value = 0
    out = bytearray()
    for code in codes:
        value |= code << bits
        bits += 3
        while bits >= 8:
            out.append(value & 0xFF)
            value >>= 8
            bits -= 8
    if bits:
        out.append(value)
    blocks = b"".join(bytes([len(out[i:i + 255])]) + bytes(out[i:i + 255]) for i in range(0, len(out), 255))
    return b"\x02" + blocks + b"\x00"


def make_gif(path, frames, size=(4, 4)) -> str:
    """Un GIF con un fotograma de color por cada (índice de color, centésimas de segundo)."""
    width, height = size
    data = b"GIF89a" + struct.pack("<HHBBB", width, height, 0x91, 0, 0) + b"".join(bytes(c) for c in COLORS)
    data += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"  # repetir siempre
    for color, delay in frames:
        data += b"\x21\xf9\x04\x04" + struct.pack("<H", delay) + b"\x00\x00"
        data += b"\x2c" + struct.pack("<HHHHB", 0, 0, width, height, 0) + _pixels(color, width * height)
    path.write_bytes(data + b"\x3b")
    return str(path)


def color_of(pixmap_or_image) -> tuple:
    image = pixmap_or_image.toImage() if hasattr(pixmap_or_image, "toImage") else pixmap_or_image
    color = QColor(image.pixel(image.width() // 2, image.height() // 2))
    return color.red(), color.green(), color.blue()


def test_the_frames_are_read_with_their_times(app, tmp_path):
    path = make_gif(tmp_path / "tres.gif", [(0, 5), (1, 8), (2, 0)])
    reader = QImageReader(path)
    assert is_animated(reader)
    frames = read_frames(reader)
    assert frames.complete and [color_of(image) for image in frames.images] == list(COLORS[:3])
    assert frames.delays == [50, 80, DEFAULT_DELAY_MS]  # sin tiempo se dibuja como en los navegadores


def test_a_single_frame_gif_is_not_an_animation(app, tmp_path, image_folder):
    assert not is_animated(QImageReader(make_gif(tmp_path / "quieto.gif", [(1, 10)])))
    assert not is_animated(QImageReader(str(image_folder / "uno.png")))


def test_what_does_not_fit_in_memory_keeps_the_first_frames(app, tmp_path):
    path = make_gif(tmp_path / "tres.gif", [(0, 5), (1, 5), (2, 5)])
    one_frame = QImageReader(path).read().sizeInBytes()
    frames = read_frames(QImageReader(path), budget=one_frame * 2)
    assert len(frames.images) == 2 and not frames.complete


def test_the_player_steps_wraps_and_plays_by_itself(app, tmp_path):
    frames = read_frames(QImageReader(make_gif(tmp_path / "tres.gif", [(0, 2), (1, 2), (2, 2)])))
    player = AnimationPlayer()
    shown = []
    player.frameChanged.connect(shown.append)
    player.set_frames(frames, play=False)
    player.step(-1)
    assert player.index == 2 and not player.playing  # del primero se va al último
    player.step(1)
    assert player.index == 0
    player.play()
    assert wait_until(lambda: {1, 2} <= set(shown[3:]) and 0 in shown[4:])  # avanza y vuelve a empezar
    player.step(1)
    assert not player.playing
    player.clear()
    assert player.count == 0 and player.image() is None


def test_a_single_frame_never_plays(app):
    player = AnimationPlayer()
    player.set_frames(Frames([QImageReader().read()], [100]))
    assert not player.playing


def test_the_viewer_plays_an_animated_gif_and_steps_frames(app, tmp_path, image_folder, monkeypatch):
    gif = make_gif(tmp_path / "anima.gif", [(0, 100), (1, 100), (2, 100)], size=(40, 30))
    viewer = ImageViewer([gif, str(image_folder / "uno.png")])
    viewer.resize(500, 400)
    viewer.show()
    try:
        assert wait_until(lambda: viewer.animation.count == 3)
        assert viewer.animation.playing and viewer.animation_bar.isVisible()
        assert viewer.status_labels["format"].text().endswith(" · " + tr("{count} fotogramas", count=3))
        by_key = viewer.actions_by_key
        assert all(by_key[key].isEnabled() for key in ("animation_play", "animation_back", "animation_forward"))
        by_key["animation_play"].trigger()
        assert not viewer.animation.playing
        while viewer.animation.index != 0:
            viewer.animation.step(1)
        by_key["animation_forward"].trigger()
        assert viewer.animation.index == 1 and color_of(viewer._shown) == COLORS[1]
        assert viewer.animation_bar.position.text() == "2 / 3"
        viewer.rotate(90)  # el giro sigue en los fotogramas siguientes
        by_key["animation_forward"].trigger()
        assert color_of(viewer._shown) == COLORS[2] and viewer._shown.width() == 30
        by_key["animation_play"].trigger()
        viewer.set_cropping(True)
        assert not viewer.animation.playing  # se recorta el fotograma que se ve

        shown = []

        class RecordedMenu(QMenu):
            def exec(self, *args):
                shown.append([action.text() for action in self.actions()])

        monkeypatch.setattr("directory_commander_tux_tux.ui.image_viewer.QMenu", RecordedMenu)
        viewer._show_context_menu(QPoint(10, 10))
        assert tr("Reproducir o pausar la animación") in shown[0]

        viewer.step(1)  # una imagen quieta: sin barra ni animación
        assert wait_until(lambda: viewer._shown is not None and viewer._shown.width() == 400)
        assert viewer.animation.count == 0 and not viewer.animation_bar.isVisible()
        assert not by_key["animation_play"].isEnabled()
        viewer._show_context_menu(QPoint(10, 10))
        assert tr("Reproducir o pausar la animación") not in shown[1]
    finally:
        viewer.close()


def test_the_preview_pane_plays_an_animated_gif(app, tmp_path, image_folder):
    gif = make_gif(tmp_path / "anima.gif", [(0, 3), (1, 3), (2, 3)], size=(40, 30))
    preview = PreviewPane()
    preview.resize(400, 300)
    preview.show()
    try:
        preview.show_entry(Entry("anima.gif", gif, False, size=os.path.getsize(gif)))
        assert wait_until(lambda: preview.animation.count == 3 and preview.animation_bar.isVisible())
        assert preview.stack.currentWidget() is preview.image
        seen = set()
        assert wait_until(lambda: seen.add(color_of(preview.image.pixmap())) or len(seen) == 3)  # cambia de fotograma solo

        preview.hide()  # oculto no dibuja, y al volver sigue
        assert not preview.animation.playing
        preview.show()
        assert preview.animation.playing

        still = str(image_folder / "uno.png")
        preview.show_entry(Entry("uno.png", still, False, size=os.path.getsize(still)))
        assert preview.animation.count == 0 and not preview.animation_bar.isVisible()
        assert wait_until(lambda: preview.stack.currentWidget() is preview.image and color_of(preview.image.pixmap()) == (255, 0, 0))
    finally:
        preview.close()


def test_the_hover_card_plays_an_animated_gif(app, tmp_path, image_folder):
    from PySide6.QtCore import QPoint

    from directory_commander_tux_tux.core.listing import entry_from_path
    from directory_commander_tux_tux.ui import hover_card
    from directory_commander_tux_tux.ui.hover_card import HoverCard
    hover_card._thumb_cache.clear()
    hover_card._animation_cache.clear()
    gif = make_gif(tmp_path / "anima.gif", [(0, 3), (1, 3), (2, 3)], size=(40, 30))
    card = HoverCard()
    try:
        card.show_for(entry_from_path(gif), QPoint(100, 100))
        assert wait_until(lambda: card.animation.count == 3 and card.animation.playing)
        frame = card.animation.image()
        assert frame.size() == card.thumb.size()  # los fotogramas, al tamaño de la tarjeta
        seen = set()
        assert wait_until(lambda: seen.add(color_of(card.thumb.pixmap())) or len(seen) == 3)
        card.dismiss()  # al irse el ratón, se detiene y se olvida
        assert card.animation.count == 0 and not card.animation.playing
        card.show_for(entry_from_path(gif), QPoint(100, 100))  # al volver, sin leerlo otra vez
        assert wait_until(lambda: card.animation.count == 3)
        assert len(hover_card._animation_cache) == 1
        still = str(image_folder / "uno.png")
        card.show_for(entry_from_path(still), QPoint(100, 100))  # una imagen quieta no se anima
        assert wait_until(lambda: card.thumb.pixmap() is not None and color_of(card.thumb.pixmap()) == (255, 0, 0))
        assert card.animation.count == 0
        card.hide()
        assert not card.animation.playing
    finally:
        card.dismiss()


def _hover(card, path):
    from PySide6.QtCore import QPoint

    from directory_commander_tux_tux.core.listing import entry_from_path
    card.show_for(entry_from_path(path), QPoint(100, 100))


def test_the_hover_animation_can_be_turned_off_and_limited(app, tmp_path):
    from directory_commander_tux_tux.ui import hover_card
    from directory_commander_tux_tux.ui.hover_card import HoverCard
    hover_card._thumb_cache.clear()
    hover_card._animation_cache.clear()
    gif = make_gif(tmp_path / "anima.gif", [(0, 3), (1, 3), (2, 3)], size=(40, 30))
    card = HoverCard()
    try:
        card.animate = False
        _hover(card, gif)
        assert wait_until(lambda: card.thumb.pixmap() is not None and color_of(card.thumb.pixmap()) == COLORS[0])
        assert not wait_until(lambda: card.animation.count, timeout=0.5)  # quieta: solo el primer fotograma
        card.dismiss()
        card.animate, card.animations_kept = True, 0
        card.animation_mb = 1  # menos de lo que ocupan los tres fotogramas a este tamaño: se queda con los que caben
        one_frame = card.thumb.width() * card.thumb.height() * 4
        _hover(card, gif)
        assert wait_until(lambda: card.animation.count >= 2)
        assert card.animation.count * one_frame <= 1024 * 1024 or card.animation.count == 3
        assert not hover_card._animation_cache  # 0: no se recuerda ninguna
    finally:
        card.dismiss()


def test_hover_animation_settings_in_preferences(window):
    from directory_commander_tux_tux.core import settings_io
    from directory_commander_tux_tux.ui.dialogs import PreferencesDialog
    card = window.source.hover_card
    assert (card.animate, card.animation_mb, card.animations_kept) == (True, 48, 4)  # como hasta ahora
    dialog = PreferencesDialog(window.config)
    assert dialog.hover_animate.isChecked() and dialog.hover_animation_mb.value() == 48 and dialog.hover_animations_kept.value() == 4
    dialog.hover_animate.setChecked(False)
    assert not dialog.hover_animation_mb.isEnabled() and not dialog.hover_animations_kept.isEnabled()
    dialog.hover_animate.setChecked(True)
    dialog.hover_animation_mb.setValue(128)
    dialog.hover_animations_kept.setValue(2)
    dialog.apply_to(window.config)
    dialog.close()
    window._preferences_changed()
    assert (card.animate, card.animation_mb, card.animations_kept) == (True, 128, 2)
    window.config["hover_animate"] = False
    window.config["hover_animation_mb"] = 999_999  # a mano en el archivo: se queda en su máximo
    window._preferences_changed()
    assert not card.animate and card.animation_mb == 1024
    assert settings_io._sanitize("hover_animation_mb", 2) == 8 and settings_io._sanitize("hover_animations_kept", 50) == 20
