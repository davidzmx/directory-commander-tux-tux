"""Formatos de carpeta: la vista, el orden y las columnas de cada carpeta y de cada tipo de carpeta."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu

from directory_commander_tux_tux.core import commands, folder_formats, settings_io
from directory_commander_tux_tux.core.i18n import tr
from directory_commander_tux_tux.ui.model import COLUMNS
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures

COLUMN_INDEX = {key: index for index, (key, _label) in enumerate(COLUMNS)}


def shown_columns(view) -> set[str]:
    return {key for key in folder_formats.OPTIONAL_COLUMNS if not view.details.isColumnHidden(COLUMN_INDEX[key])}


def photo_folder(root, name="fotos", count=4):
    folder = root / name
    folder.mkdir()
    for number in range(count):
        (folder / f"foto{number}.jpg").write_bytes(b"\xff\xd8\xff" + bytes(number))
    (folder / "leeme.txt").write_text("notas", encoding="utf-8")
    return str(folder)


def open_folder(view, path):
    view.navigate(path)
    assert wait_until(lambda: view.path == os.path.normpath(path) and not view._type_format_pending)


# ---------------------------------------------------------------- sin interfaz
def test_the_type_of_a_folder_is_what_most_of_its_files_are():
    assert folder_formats.folder_type(["jpg", "png", "webp", "txt"]) == "images"
    assert folder_formats.folder_type(["mp3", "flac", "jpg"]) == "audio"  # la carátula no la hace de imágenes
    assert folder_formats.folder_type(["mp4", "mkv", "srt"]) == "video"
    assert folder_formats.folder_type(["pdf", "docx", "odt", "zip"]) == "documents"
    assert folder_formats.folder_type(["jpg", "mp3", "pdf", "zip"]) is None  # mezclada
    assert folder_formats.folder_type(["jpg"]) is None  # con uno solo no hay tipo
    assert folder_formats.folder_type([]) is None


def test_formats_are_cleaned_and_old_ones_still_work():
    assert folder_formats.normalize(["thumbnails", "size", True]) == {"view": "thumbnails", "sort": "size", "reverse": True}
    raw = {"view": "list", "columns": ["size", "nombre", "size", 3], "widths": {"size": 90, "type": 5, "attrs": True}, "extra": 1, "reverse": "sí"}
    assert folder_formats.normalize(raw) == {"view": "list", "columns": ["size"], "widths": {"size": 90}}
    assert folder_formats.normalize({"extra": 1}) is None and folder_formats.normalize("lista") is None
    assert folder_formats.describe({"view": "thumbnails", "sort": "size", "reverse": True}) == tr("Miniaturas") + " · " + tr("por {column}", column=tr("tamaño")) + " ↓"


def test_type_formats_travel_in_the_settings_file_but_folder_paths_do_not():
    exported = settings_io.portable_settings({"folder_views": {"C:\\fotos": ["list", "name", False]}, "folder_type_formats_on": True,
                                             "folder_type_formats": {"images": {"view": "thumbnails"}}})
    assert "folder_views" not in exported and exported["folder_type_formats"] == {"images": {"view": "thumbnails"}}
    assert settings_io._sanitize("folder_type_formats", {"images": ["thumbnails", "size", False], "otros": {"view": "list"}, "audio": {"x": 1}}) == \
        {"images": {"view": "thumbnails", "sort": "size", "reverse": False}}


# ---------------------------------------------------------------- en la lista
def test_columns_chosen_in_a_folder_are_part_of_its_format(window, tree):
    left, _right = tree
    view = window.source
    view._apply_columns(300)  # estrecho: sin elegir, el tipo y los atributos no caben
    assert "attrs" not in shown_columns(view) and "type" not in shown_columns(view)
    window.run_command("Set COLUMNS=size,attrs")
    view._apply_columns(300)
    assert shown_columns(view) == {"size", "attrs"}  # las elegidas se ven aunque el panel sea estrecho
    assert window.config["folder_views"][str(left)]["columns"] == ["size", "attrs"]
    view.navigate(os.path.join(str(left), "subcarpeta"))
    window.run_command("Set COLUMNS=auto")
    assert view.chosen_columns is None
    open_folder(view, str(left))
    assert shown_columns(view) == {"size", "attrs"}


def test_the_header_menu_chooses_columns(window, tree, monkeypatch):
    view = window.source
    view.resize(900, view.height())
    assert wait_until(lambda: shown_columns(view) == {"size", "type", "modified", "attrs"})  # las de metadatos, solo si se eligen
    shown = []

    class Recorded(QMenu):
        def exec(self, *args):
            shown.append(self)

    monkeypatch.setattr("directory_commander_tux_tux.ui.file_view.QMenu", Recorded)
    view._header_menu(view.details.horizontalHeader().rect().center())
    labels = dict(COLUMNS)
    action = next(a for a in shown[0].actions() if a.text() == labels["type"])
    assert action.isChecked()
    action.trigger()
    assert shown_columns(view) == {"size", "modified", "attrs"} and view.chosen_columns == {"size", "modified", "attrs"}
    assert any(a.menu() and a.text() == tr("Formato de carpeta") for a in shown[0].actions())


def test_column_order_and_widths_are_remembered_per_folder(window, tree, monkeypatch):
    left, _right = tree
    view = window.source
    header = view.details.horizontalHeader()
    header.moveSection(header.visualIndex(COLUMN_INDEX["modified"]), 1)  # arrastrar la columna junto al nombre
    assert window.config["folder_views"][str(left)]["order"][:2] == ["name", "modified"]
    monkeypatch.setattr("directory_commander_tux_tux.ui.file_view.QApplication.mouseButtons", lambda: Qt.MouseButton.LeftButton)
    view.details.setColumnWidth(COLUMN_INDEX["size"], 140)  # con el botón pulsado fuera de la cabecera: no es una elección para la carpeta
    assert "widths" not in window.config["folder_views"][str(left)]
    monkeypatch.setattr(header, "underMouse", lambda: True)
    view.details.setColumnWidth(COLUMN_INDEX["size"], 150)  # como al arrastrar su borde
    assert window.config["folder_views"][str(left)]["widths"]["size"] == 150
    monkeypatch.undo()
    sub = os.path.join(str(left), "subcarpeta")
    view.navigate(sub)
    header.moveSection(header.visualIndex(COLUMN_INDEX["modified"]), 4)
    view.details.setColumnWidth(COLUMN_INDEX["size"], 80)
    open_folder(view, str(left))
    assert view.column_order()[:2] == ["name", "modified"] and view.details.columnWidth(COLUMN_INDEX["size"]) == 150


def test_a_folder_type_format_applies_to_folders_without_their_own(window, tree):
    left, _right = tree
    view = window.source
    first, second = photo_folder(left, "viaje"), photo_folder(left, "boda")
    open_folder(view, first)
    assert view.folder_kind() == "images" and view.folder_format_source == ""
    window.run_command("Set VIEW=Thumbnails")
    window.run_command("Set SORTBY=size")
    window.run_command("Set FOLDERFORMAT=type")  # el de esta carpeta, que es de imágenes
    assert window.config["folder_type_formats"]["images"]["view"] == "thumbnails"
    open_folder(view, str(left))
    window.run_command("Set VIEW=Details")
    open_folder(view, second)  # otra carpeta de fotos, sin formato propio
    assert view.view_mode == "thumbnails" and view.model._sort_column == "size" and view.folder_format_source == "images"
    assert second not in window.config["folder_views"]  # aplicar el del tipo no lo guarda como suyo
    window.run_command("Set VIEW=List")  # elegir otra cosa en ella sí: pasa a tener el suyo
    assert view.folder_format_source == "folder" and window.config["folder_views"][second]["view"] == "list"
    view.forget_folder_format()  # olvidarlo la devuelve al de su tipo
    assert view.view_mode == "thumbnails" and view.folder_format_source == "images" and second not in window.config["folder_views"]
    window.run_command("Set FOLDERFORMAT=forgettype:images")
    assert "images" not in window.config["folder_type_formats"] and view.folder_format_source == ""


def test_type_formats_can_be_turned_off(window, tree):
    left, _right = tree
    view = window.source
    folder = photo_folder(left)
    window.config["folder_type_formats"] = {"images": {"view": "thumbnails"}}
    window.config["folder_type_formats_on"] = False
    for each in window.all_views():
        window._apply_previews(each)
    open_folder(view, folder)
    assert view.view_mode == "details" and view.folder_type_formats is None


def test_the_format_menu_says_where_the_format_comes_from(window, tree):
    left, _right = tree
    view = window.source
    folder = photo_folder(left)
    window.config["folder_type_formats"]["images"] = {"view": "largeicons", "sort": "name", "reverse": False}
    open_folder(view, folder)
    menu = QMenu()
    view.fill_format_menu(menu)
    texts = [action.text() for action in menu.actions()]
    assert texts[0] == tr("Formato de las carpetas de {kind}", kind=tr("Imágenes").lower())
    forget = next(a for a in menu.actions() if a.text() == tr("Olvidar el formato de esta carpeta"))
    assert not forget.isEnabled()  # no tiene uno propio
    use = next(a.menu() for a in menu.actions() if a.text() == tr("Usar este formato en las carpetas de"))
    assert [a.isChecked() for a in use.actions()] == [True, False, False, False]
    drop = next(a.menu() for a in menu.actions() if a.text() == tr("Olvidar el formato de las carpetas de"))
    assert drop.actions()[0].text().startswith(tr("Imágenes") + " (" + tr("Iconos grandes"))
    open_folder(view, str(left))
    menu = QMenu()
    view.fill_format_menu(menu)
    assert menu.actions()[0].text() == tr("Esta carpeta no tiene formato: se ve como la pestaña")


def test_unknown_values_are_errors(window):
    for command in ("Set FOLDERFORMAT=type:planos", "Set FOLDERFORMAT=borrar", "Set COLUMNS=size,peso"):
        try:
            window._cmd_set(commands.parse(command))
        except ValueError:
            continue
        raise AssertionError(f"{command} debería fallar")
