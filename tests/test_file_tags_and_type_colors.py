"""Colores por tipo de archivo, etiquetas y estilo propio: el núcleo, que sigan a los archivos, y cómo se ven en la ventana."""
import errno
import json
import os
import sys
import time
import zipfile

import pytest
from PySide6.QtCore import QCoreApplication, QEventLoop, Qt
from PySide6.QtWidgets import QApplication, QInputDialog

from directory_commander_tux_tux.core import context_menu, file_styles, file_tags, file_type_colors, folder_formats, fsops, rename, settings_io
from directory_commander_tux_tux.core.config import Config
from directory_commander_tux_tux.core.listing import CONTENT_TYPES
from directory_commander_tux_tux.ui import theme
from directory_commander_tux_tux.ui.check_combo import KEY_ROLE
from directory_commander_tux_tux.ui.dialogs import PreferencesDialog
from directory_commander_tux_tux.ui.file_colors_pages import FileTagsPage, FileTypeColorsPage
from directory_commander_tux_tux.ui.file_view import COLUMN_INDEX, badge_meanings, row_badges
from directory_commander_tux_tux.ui.main_window import MainWindow
from directory_commander_tux_tux.ui.model import TagsRole


def xattr_works(folder) -> bool:
    if not hasattr(os, "setxattr"):
        return False
    probe = os.path.join(folder, ".probe")
    open(probe, "w").close()
    try:
        os.setxattr(probe, file_tags.XATTR, b"x")
        return True
    except OSError:
        return False
    finally:
        os.remove(probe)


# ---------------------------------------------------------------- colores por tipo

def test_type_color_groups_are_content_filter_groups():
    for key in file_type_colors.GROUPS:
        assert CONTENT_TYPES[key][1], key
    assert "ai" not in file_type_colors.GROUPS and "torrent_complete" not in file_type_colors.GROUPS


def test_clean_rules_drops_what_is_not_valid_and_keeps_the_order():
    rules = file_type_colors.clean([
        {"pattern": "@images", "light": "#AA0000"},
        {"pattern": "@no-existe", "light": "#00aa00"},
        {"pattern": "*.pdf ; *.PY,README*", "light": "#0000aa", "dark": "malo", "over_dim": True},
        {"pattern": "  ", "light": "#111111"},
        {"pattern": "*.bak", "light": "rojo"},
        "basura",
    ])
    assert rules == [{"pattern": "@images", "light": "#aa0000", "dark": "", "over_dim": False},
                     {"pattern": "*.pdf;*.PY;README*", "light": "#0000aa", "dark": "", "over_dim": True}]
    assert file_type_colors.clean("no es una lista") == []


def test_names_match_groups_and_patterns_first_rule_wins():
    colors = file_type_colors.TypeColors([
        {"pattern": "*.bak;README*", "light": "#111111"},
        {"pattern": "@images", "light": "#222222"},
        {"pattern": "*.png", "light": "#333333"},
    ])
    assert colors.match("foto.PNG") == ("#222222", False)  # el grupo va antes que *.png
    assert colors.match("readme.md") == ("#111111", False)  # sin distinguir mayúsculas
    assert colors.match("copia.png.bak") == ("#111111", False)
    assert colors.match("notas.txt") is None
    assert colors.match(".bashrc") is None  # un archivo oculto sin extensión no es «de tipo bashrc»
    assert colors.match("foto.png") == colors.match("FOTO.png")


def test_the_dark_theme_uses_its_own_color_or_a_readable_one():
    rule = {"pattern": "@code", "light": "#203040", "dark": "", "over_dim": False}
    dark = file_type_colors.TypeColors([rule], dark=True, background=theme.DARK.list_source, text=theme.DARK.text)
    color = dark.match("a.py")[0]
    assert color != "#203040" and file_type_colors.contrast(color, theme.DARK.list_source) >= file_type_colors.MIN_CONTRAST
    own = file_type_colors.TypeColors([{**rule, "dark": "#abcdef"}], dark=True, background=theme.DARK.list_source, text=theme.DARK.text)
    assert own.match("a.py")[0] == "#abcdef"
    light = file_type_colors.TypeColors([rule], dark=False, background=theme.LIGHT.list_source, text=theme.LIGHT.text)
    assert light.match("a.py")[0] == "#203040"


def test_default_rules_read_well_in_both_themes():
    for rule in file_type_colors.DEFAULT_RULES:
        assert file_type_colors.contrast(rule["light"], theme.LIGHT.list_source) >= file_type_colors.MIN_CONTRAST, rule
        assert file_type_colors.contrast(rule["dark"], theme.DARK.list_source) >= file_type_colors.MIN_CONTRAST, rule
    assert file_type_colors.clean(file_type_colors.DEFAULT_RULES) == file_type_colors.DEFAULT_RULES


def test_off_by_default_and_without_rules():
    config = {file_type_colors.KEY: file_type_colors.DEFAULT_RULES}
    assert file_type_colors.for_config(config, False, "#ffffff", "#000000") is None
    assert file_type_colors.for_config({**config, file_type_colors.ON_KEY: True}, False, "#ffffff", "#000000") is not None
    assert file_type_colors.for_config({file_type_colors.KEY: [], file_type_colors.ON_KEY: True}, False, "#ffffff", "#000000") is None


def test_matching_a_big_folder_is_fast():
    colors = file_type_colors.TypeColors(file_type_colors.DEFAULT_RULES + [{"pattern": "*.bak;~$*;README*", "light": "#111111"}])
    names = [f"archivo_{number}.{('jpg', 'py', 'txt', 'bak', 'zip')[number % 5]}" for number in range(50_000)]
    start = time.perf_counter()
    for _repaint in range(3):
        for name in names:
            colors.match(name)
    assert time.perf_counter() - start < 2.0


# ---------------------------------------------------------------- etiquetas: núcleo

def test_tag_names_and_definitions_are_cleaned():
    assert file_tags.clean_name("  Muy,  urgente ") == "Muy urgente"
    assert file_tags.clean_name(5) == ""
    assert file_tags.clean_tags(["A", "a", " ", "B,C"]) == ("A", "B C")
    assert file_tags.clean([{"name": "Rojo", "color": "#FF0000"}, {"name": "rojo", "color": "#00ff00"}, {"name": "", "color": "#000000"},
                            {"name": "Sin color", "color": "x"}]) == [{"name": "Rojo", "color": "#ff0000", "icon": ""}]
    assert file_tags.clean(file_tags.DEFAULT_TAGS) == file_tags.DEFAULT_TAGS


def test_tags_are_ordered_by_the_tag_list():
    defined = [{"name": "Primera", "color": "#111111"}, {"name": "Segunda", "color": "#222222"}]
    assert file_tags.ordered(("De otro programa", "segunda", "Primera"), defined) == ("Primera", "segunda", "De otro programa")
    palette = file_tags.colors(defined)
    assert file_tags.color_of("SEGUNDA", palette) == "#222222"
    assert file_tags.color_of("De otro programa", palette) == file_tags.UNKNOWN_COLOR


def test_no_tags_on_servers_or_inside_archives(tmp_path):
    assert file_tags.can_have_tags(str(tmp_path / "a.txt"))
    assert not file_tags.can_have_tags("sftp://servidor/a.txt")
    zipped = tmp_path / "x.zip"
    with zipfile.ZipFile(zipped, "w") as archive:
        archive.writestr("dentro.txt", "x")
    assert not file_tags.can_have_tags(str(zipped / "dentro.txt"))
    assert file_tags.can_have_tags(str(zipped))  # el comprimido mismo es un archivo más
    assert not file_tags.can_have_tags("")


def test_tags_go_in_the_file_attribute(tmp_path):
    if not xattr_works(tmp_path):
        pytest.skip("este sistema de archivos no admite atributos extendidos")
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")
    store = file_tags.TagStore(str(tmp_path / "db.json"))
    store.write(str(path), ("Importante", "Revisado"))
    assert os.getxattr(str(path), file_tags.XATTR) == b"Importante,Revisado"  # la convención de freedesktop: separadas por comas
    assert store.read(str(path)) == ("Importante", "Revisado")
    assert not (tmp_path / "db.json").exists()  # no hizo falta la lista propia
    store.discard([str(path)], "importante")
    assert store.read(str(path)) == ("Revisado",)
    store.write(str(path), ())
    with pytest.raises(OSError):
        os.getxattr(str(path), file_tags.XATTR)
    assert store.read(str(path)) == ()


def test_tags_written_by_another_program_are_read(tmp_path):
    if not xattr_works(tmp_path):
        pytest.skip("este sistema de archivos no admite atributos extendidos")
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")
    os.setxattr(str(path), file_tags.XATTR, "Trabajo, viaje ,,Trabajo".encode())
    assert file_tags.TagStore(None).read(str(path)) == ("Trabajo", "viaje")


def test_without_attributes_tags_go_in_the_own_list(tmp_path):
    database = tmp_path / "cfg" / file_tags.DB_NAME
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")
    store = file_tags.TagStore(str(database), use_xattr=False)
    store.add([str(path)], "Pendiente")
    store.add([str(path)], "pendiente")  # ya la tenía: no se repite
    assert store.read(str(path)) == ("Pendiente",)
    assert json.loads(database.read_text(encoding="utf-8")) == {os.path.normcase(str(path)): ["Pendiente"]}
    assert file_tags.TagStore(str(database), use_xattr=False).read(str(path)) == ("Pendiente",)  # sigue al volver a abrir
    store.write(str(path), ())
    assert json.loads(database.read_text(encoding="utf-8")) == {}


def test_a_file_system_without_attributes_falls_back_to_the_list(tmp_path, monkeypatch):
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")

    def unsupported(*_args):
        raise OSError(errno.ENOTSUP, "no admitido")

    monkeypatch.setattr(os, "setxattr", unsupported, raising=False)
    monkeypatch.setattr(os, "getxattr", unsupported, raising=False)
    store = file_tags.TagStore(str(tmp_path / "db.json"), use_xattr=True)
    store.write(str(path), ("Personal",))
    assert store.read(str(path)) == ("Personal",)
    assert (tmp_path / "db.json").exists()


def test_a_broken_list_does_not_stop_anything(tmp_path):
    database = tmp_path / "db.json"
    database.write_text("{roto", encoding="utf-8")
    assert file_tags.TagStore(str(database), use_xattr=False).read(str(tmp_path / "a.txt")) == ()


@pytest.fixture
def list_store(tmp_path):
    """La lista propia como único sitio, para comprobar que sigue a los archivos en cualquier sistema."""
    store = file_tags.use(str(tmp_path / "cfg" / file_tags.DB_NAME), use_xattr=False)
    yield store
    file_tags.use(None)


def test_the_own_list_follows_a_rename(tmp_path, list_store):
    path = tmp_path / "viejo.txt"
    path.write_text("x", encoding="utf-8")
    list_store.write(str(path), ("Revisado",))
    renamed = fsops.rename_one(str(path), "nuevo.txt")
    assert list_store.read(renamed) == ("Revisado",)
    assert list_store.read(str(path)) == ()


def test_the_own_list_follows_a_batch_rename(tmp_path, list_store):
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    list_store.write(str(tmp_path / "a.txt"), ("A",))
    list_store.write(str(tmp_path / "b.txt"), ("B",))
    assert rename.apply_renames(str(tmp_path), ["a.txt", "b.txt"], ["b.txt", "a.txt"]) == []  # se intercambian
    assert list_store.read(str(tmp_path / "a.txt")) == ("B",)
    assert list_store.read(str(tmp_path / "b.txt")) == ("A",)


def test_the_own_list_follows_copies_and_moves(tmp_path, list_store):
    source, target = tmp_path / "origen", tmp_path / "destino"
    (source / "sub").mkdir(parents=True)
    target.mkdir()
    (source / "sub" / "dentro.txt").write_text("x", encoding="utf-8")
    (source / "suelto.txt").write_text("y", encoding="utf-8")
    list_store.write(str(source / "sub" / "dentro.txt"), ("Dentro",))
    list_store.write(str(source / "sub"), ("Carpeta",))
    list_store.write(str(source / "suelto.txt"), ("Suelto",))
    assert fsops.transfer([str(source / "sub"), str(source / "suelto.txt")], str(target)).ok
    assert list_store.read(str(target / "sub" / "dentro.txt")) == ("Dentro",)
    assert list_store.read(str(target / "sub")) == ("Carpeta",)
    assert list_store.read(str(source / "suelto.txt")) == ("Suelto",)  # copiar no se las quita al original
    moved = tmp_path / "movido"
    moved.mkdir()
    assert fsops.transfer([str(source / "sub")], str(moved), move=True).ok
    assert list_store.read(str(moved / "sub" / "dentro.txt")) == ("Dentro",)
    assert list_store.read(str(source / "sub" / "dentro.txt")) == ()


def test_the_own_list_forgets_what_is_deleted(tmp_path, list_store):
    folder = tmp_path / "carpeta"
    folder.mkdir()
    (folder / "a.txt").write_text("x", encoding="utf-8")
    list_store.write(str(folder / "a.txt"), ("A",))
    assert fsops.delete_paths([str(folder)], permanent=True).ok
    folder.mkdir()
    (folder / "a.txt").write_text("otro", encoding="utf-8")
    assert list_store.read(str(folder / "a.txt")) == ()  # un archivo nuevo con el mismo nombre no hereda las del borrado


def test_a_copy_keeps_the_attribute(tmp_path):
    if not xattr_works(tmp_path):
        pytest.skip("este sistema de archivos no admite atributos extendidos")
    store = file_tags.use(str(tmp_path / "db.json"))
    try:
        (tmp_path / "origen").mkdir()
        (tmp_path / "destino").mkdir()
        path = tmp_path / "origen" / "a.txt"
        path.write_text("x", encoding="utf-8")
        store.write(str(path), ("Importante",))
        assert fsops.transfer([str(path)], str(tmp_path / "destino")).ok
        assert os.getxattr(str(tmp_path / "destino" / "a.txt"), file_tags.XATTR) == b"Importante"
    finally:
        file_tags.use(None)


def test_tag_problems_never_break_a_file_operation(tmp_path, monkeypatch):
    store = file_tags.use(str(tmp_path / "db.json"), use_xattr=False)
    try:
        monkeypatch.setattr(store, "moved", lambda *_a: (_ for _ in ()).throw(OSError("disco lleno")))
        path = tmp_path / "a.txt"
        path.write_text("x", encoding="utf-8")
        assert fsops.rename_one(str(path), "b.txt").endswith("b.txt")
    finally:
        file_tags.use(None)


# ---------------------------------------------------------------- configuración

def test_settings_travel_in_the_appearance_group():
    config = {"file_type_colors_on": True, "file_type_colors": [{"pattern": "*.bak", "light": "#123456"}, {"pattern": "", "light": "#000000"}],
              "file_tags": [{"name": "Uno", "color": "#ABCDEF"}], "file_tags_color_names": True}
    exported = settings_io.portable_settings(config, ["appearance"])
    assert set(config) <= set(exported)
    assert all(settings_io.group_of(key) == "appearance" for key in config)
    # Al importar se limpian como las demás.
    assert settings_io._sanitize("file_type_colors", config["file_type_colors"]) == [{"pattern": "*.bak", "light": "#123456", "dark": "", "over_dim": False}]
    assert settings_io._sanitize("file_tags", config["file_tags"]) == [{"name": "Uno", "color": "#abcdef", "icon": ""}]


def test_a_saved_default_file_menu_gets_the_tags_entry():
    previous = context_menu._PREVIOUS_DEFAULTS[context_menu.FILE][-1]
    order = context_menu.normalize_layout({"order": previous}, context_menu.FILE)["order"]
    assert order.index("Color de esta carpeta") == order.index("Estilo") - 1 == order.index("Etiquetas") - 2 == order.index("Añadir a la colección") - 3 == order.index("Atributos…") - 4


def test_tags_column_is_offered_outside_metadata():
    assert "tags" in folder_formats.OPTIONAL_COLUMNS and "tags" not in folder_formats.METADATA_COLUMNS
    assert folder_formats.OPTIONAL_COLUMNS.index("tags") < folder_formats.OPTIONAL_COLUMNS.index(folder_formats.METADATA_COLUMNS[0])


# ---------------------------------------------------------------- en la ventana

@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if predicate():
            return True
        time.sleep(0.005)
    return False


FILES = ("foto.png", "script.py", "notas.txt", "informe.pdf", ".oculto.png")


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    left, right = tmp_path / "izq", tmp_path / "der"
    left.mkdir()
    right.mkdir()
    (left / "carpeta.png").mkdir()  # una carpeta con nombre de imagen: no toma el color del tipo
    for name in FILES:
        (left / name).write_text(name, encoding="utf-8")
    if sys.platform == "win32":  # en Windows, el punto no lo oculta: hace falta el atributo
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(left / ".oculto.png"), 2)
    cfg = Config(str(tmp_path / "cfg"))
    for style in cfg["styles"]:
        if style["view"] == "list":
            style["view"] = "details"
    cfg["queue_notice"] = False
    cfg["show_hidden"] = True
    win = MainWindow(cfg, [str(left), str(right)])
    monkeypatch.setattr(win, "_confirm", lambda *a, **k: True)
    win.show()
    assert wait_until(lambda: win.groups[0].current.model.rowCount() == len(FILES) + 1)
    yield win
    win.jobs.cancel_all()
    win.jobs.pool.waitForDone(3000)
    win.close()
    win.deleteLater()
    QCoreApplication.processEvents()
    file_tags.use(None)
    file_styles.use(None)


def index_of(view, name, column="name"):
    model = view.model
    row = next(row for row in range(model.rowCount()) if model.entry(row) is not None and model.entry(row).name == name)
    return model.index(row, COLUMN_INDEX[column])


def foreground(view, name):
    color = index_of(view, name).data(Qt.ItemDataRole.ForegroundRole)
    return color.name() if color is not None else None


def turn_on_type_colors(window, rules=None):
    window.config[file_type_colors.ON_KEY] = True
    if rules is not None:
        window.config[file_type_colors.KEY] = rules
    window._apply_name_colors()


def test_type_colors_are_off_until_turned_on(window):
    view = window.source
    assert foreground(view, "foto.png") is None
    turn_on_type_colors(window)
    rules = {rule["pattern"]: rule for rule in file_type_colors.DEFAULT_RULES}
    shade = "dark" if theme.current().name == "dark" else "light"
    assert foreground(view, "foto.png") == rules["@images"][shade]
    assert foreground(view, "script.py") == rules["@code"][shade]
    assert foreground(view, "carpeta.png") == theme.current().dir_text  # las carpetas conservan el suyo
    assert foreground(view, ".oculto.png") == theme.current().dim  # lo oculto sigue atenuado
    assert index_of(view, "foto.png", "size").data(Qt.ItemDataRole.ForegroundRole) is None  # solo el nombre


def test_a_rule_can_also_color_hidden_files(window):
    turn_on_type_colors(window, [{"pattern": "*.png", "light": "#123456", "dark": "#654321", "over_dim": True}])
    expected = "#654321" if theme.current().name == "dark" else "#123456"
    assert foreground(window.source, ".oculto.png") == expected


def test_type_colors_follow_the_theme(window):
    turn_on_type_colors(window, [{"pattern": "*.pdf", "light": "#123456", "dark": "#fedcba"}])
    original = window.config.get("theme")
    try:
        for name, expected in (("light", "#123456"), ("dark", "#fedcba")):
            window.config["theme"] = name
            window.apply_theme()
            assert foreground(window.source, "informe.pdf") == expected
    finally:
        window.config["theme"] = original
        window.apply_theme()


def test_tagging_shows_dots_column_and_tooltip(window):
    view = window.source
    path = str(view.model.entry(index_of(view, "notas.txt").row()).path)
    window.tag_paths([path], "Revisado", True)
    window.tag_paths([path], "Importante", True)
    index = index_of(view, "notas.txt")
    colors = {tag["name"]: tag["color"] for tag in file_tags.DEFAULT_TAGS}
    icons = {tag["name"]: tag["icon"] for tag in file_tags.DEFAULT_TAGS}
    assert index.data(TagsRole) == (("Importante", colors["Importante"], icons["Importante"]), ("Revisado", colors["Revisado"], icons["Revisado"]))  # en el orden de la lista
    assert index_of(view, "notas.txt", "tags").data() == "Importante, Revisado"
    assert ("\x00exclamation", colors["Importante"]) in row_badges(index)  # su símbolo, en lugar del punto
    assert badge_meanings(index)[-2:] == ["Etiqueta: Importante", "Etiqueta: Revisado"]
    assert file_tags.store().read(path) == ("Revisado", "Importante")
    window.tag_paths([path], "Revisado", False)
    assert index_of(view, "notas.txt").data(TagsRole) == (("Importante", colors["Importante"], icons["Importante"]),)


def test_tags_are_read_again_with_the_folder(window):
    view = window.source
    path = os.path.join(view.path, "informe.pdf")
    file_tags.store().write(path, ("Personal",))  # como si lo hubiera hecho otro programa
    window.run_command("Go REFRESH")
    assert wait_until(lambda: index_of(view, "informe.pdf").data(TagsRole) == (("Personal", "#8e4ec6", "heart"),))


def test_filter_by_tag_and_by_type_together(window):
    view = window.source
    window.tag_paths([os.path.join(view.path, "notas.txt"), os.path.join(view.path, "foto.png")], "Pendiente", True)
    window.run_command("Set CONTENTTYPE=tag:pendiente")
    assert {entry.name for entry in view.model.entries} == {"carpeta.png", "notas.txt", "foto.png"}  # las carpetas siempre pasan
    window.run_command("Set CONTENTTYPE=documents,tag:Pendiente")
    assert {entry.name for entry in view.model.entries} == {"carpeta.png", "notas.txt"}
    assert window.content_box.checked_keys() == ("documents", "tag:Pendiente")
    window.run_command("Set CONTENTTYPE=none")
    assert view.model.rowCount() == len(FILES) + 1


def test_the_content_filter_offers_each_tag(window):
    keys = [window.content_box.model().item(row).data(KEY_ROLE) for row in range(window.content_box.model().rowCount())]
    assert [key for key in keys if str(key).startswith("tag:")] == ["tag:" + tag["name"] for tag in file_tags.DEFAULT_TAGS]


def test_tag_color_on_the_name_wins_over_the_type(window):
    view = window.source
    turn_on_type_colors(window)
    window.tag_paths([os.path.join(view.path, "foto.png")], "Importante", True)
    type_color = foreground(view, "foto.png")
    window.config[file_tags.COLOR_NAMES_KEY] = True
    window._apply_name_colors()
    assert foreground(view, "foto.png") == "#e5484d" != type_color
    code = next(rule for rule in file_type_colors.DEFAULT_RULES if rule["pattern"] == "@code")
    assert foreground(view, "script.py") == code["dark" if theme.current().name == "dark" else "light"]  # sin etiqueta: el de su tipo


def test_the_file_menu_puts_and_removes_tags(window, monkeypatch):
    view = window.source
    view.select_paths([os.path.join(view.path, "notas.txt"), os.path.join(view.path, "script.py")])
    menu = window.build_file_menu(view)
    tags_menu = next(action.menu() for action in menu.actions() if action.text() == "Etiquetas")
    texts = [action.text() for action in tags_menu.actions() if not action.isSeparator()]
    assert texts[:4] == [tag["name"] for tag in file_tags.DEFAULT_TAGS]
    assert texts[-2:] == ["Nueva etiqueta…", "Quitar todas las etiquetas"]
    next(action for action in tags_menu.actions() if action.text() == "Revisado").trigger()
    assert file_tags.store().read(os.path.join(view.path, "notas.txt")) == ("Revisado",)
    file_tags.store().write(os.path.join(view.path, "script.py"), ())
    menu = window.build_file_menu(view)
    tags_menu = next(action.menu() for action in menu.actions() if action.text() == "Etiquetas")
    partial = next(action for action in tags_menu.actions() if action.text() == "Revisado (algunos)")
    assert not partial.isChecked()
    partial.trigger()  # no la tenían todos: se la pone a todos
    assert file_tags.store().read(os.path.join(view.path, "script.py")) == ("Revisado",)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Cliente, A", True))
    next(action for action in tags_menu.actions() if action.text() == "Nueva etiqueta…").trigger()
    assert window.config[file_tags.KEY][-1]["name"] == "Cliente A"
    assert "Cliente A" in file_tags.store().read(os.path.join(view.path, "notas.txt"))


def test_every_view_mode_paints_with_tags_and_colors(window):
    view = window.source
    turn_on_type_colors(window)
    window.tag_paths([os.path.join(view.path, "foto.png")], "Importante", True)
    for mode in ("details", "list", "smallicons", "largeicons", "tiles", "thumbnails", "filmstrip"):
        view.set_view_mode(mode)
        QCoreApplication.processEvents()
        assert not view.grab().isNull(), mode


def test_preferences_pages_save_what_was_chosen(window, monkeypatch):
    page = FileTypeColorsPage(window.config)
    assert not page.enabled.isChecked() and page.list.count() == len(file_type_colors.DEFAULT_RULES)
    page.enabled.setChecked(True)
    page.add()
    page.patterns.setText("*.bak; ~$*")
    page.patterns.textEdited.emit(page.patterns.text())
    page.list.setCurrentRow(page.list.count() - 1)
    page.move(-1)
    page.apply_to(window.config)
    assert window.config[file_type_colors.ON_KEY] is True
    assert window.config[file_type_colors.KEY][-2]["pattern"] == "*.bak;~$*"

    tags_page = FileTagsPage(window.config)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Importante", True))
    tags_page.add()  # ya existe: no se repite
    assert tags_page.list.count() == len(file_tags.DEFAULT_TAGS)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Facturas", True))
    tags_page.add()
    tags_page.color_names.setChecked(True)
    tags_page.list.setCurrentRow(0)
    tags_page.remove()
    tags_page.apply_to(window.config)
    assert [tag["name"] for tag in window.config[file_tags.KEY]] == ["Pendiente", "Revisado", "Personal", "Facturas"]
    assert window.config[file_tags.COLOR_NAMES_KEY] is True


def test_preferences_dialog_applies_the_colors(window):
    dialog = PreferencesDialog(window.config)
    dialog.file_type_colors_page.enabled.setChecked(True)
    dialog.apply_to(window.config)
    dialog.close()
    window._preferences_changed()
    assert foreground(window.source, "informe.pdf") is not None


def test_the_tags_column_can_be_shown(window):
    view = window.source
    view.set_view_mode("details")
    assert view.details.isColumnHidden(COLUMN_INDEX["tags"])
    view.set_chosen_columns({"size", "tags"})
    assert not view.details.isColumnHidden(COLUMN_INDEX["tags"])
    window.tag_paths([os.path.join(view.path, "script.py")], "Pendiente", True)
    window.run_command("Set SORTBY=tags")
    assert view.model.entries[0].is_dir and [e.name for e in view.model.entries if not e.is_dir][0] == "script.py"


# ---------------------------------------------------------------- estilo propio de cada archivo

def test_styles_are_cleaned_to_one_form():
    assert file_styles.clean("BOLD, #E03131, italic, raro") == "#e03131,bold,italic"
    assert file_styles.clean(b"underline,bold") == "bold,underline"  # siempre en el mismo orden
    assert file_styles.clean({"color": "", "bold": True, "faded": True}) == "bold,faded"
    assert file_styles.clean("") == "" and file_styles.clean(None) == ""
    assert file_styles.parts("#123456,strike") == {"color": "#123456", "background": "", "bold": False, "italic": False, "underline": False, "strike": True, "faded": False}
    assert file_styles.with_color("bold", "#123456") == "#123456,bold"  # un color nuevo conserva la negrita
    assert file_styles.with_color("#123456,bold", "") == "bold"
    for _label, style in file_styles.PRESETS:
        assert file_styles.clean(style) == style


def test_style_goes_in_its_own_attribute(tmp_path):
    if not xattr_works(tmp_path):
        pytest.skip("este sistema de archivos no admite atributos extendidos")
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")
    store = file_styles.StyleStore(str(tmp_path / "db.json"))
    store.write(str(path), "#e03131,bold")
    assert os.getxattr(str(path), file_styles.XATTR) == b"#e03131,bold"
    assert store.read(str(path)) == "#e03131,bold"
    store.write(str(path), "")
    assert store.read(str(path)) == ""


def test_style_and_tags_follow_a_rename_together(tmp_path):
    tags = file_tags.use(str(tmp_path / "cfg" / file_tags.DB_NAME), use_xattr=False)
    styles = file_styles.use(str(tmp_path / "cfg" / file_styles.DB_NAME), use_xattr=False)
    try:
        path = tmp_path / "a.txt"
        path.write_text("x", encoding="utf-8")
        tags.write(str(path), ("Uno",))
        styles.write(str(path), "italic")
        renamed = fsops.rename_one(str(path), "b.txt")
        assert tags.read(renamed) == ("Uno",) and styles.read(renamed) == "italic"
        assert fsops.delete_paths([renamed], permanent=True).ok
        assert json.loads((tmp_path / "cfg" / file_styles.DB_NAME).read_text(encoding="utf-8")) == {}
    finally:
        file_tags.use(None)
        file_styles.use(None)


def font_of(view, name, column="name"):
    return index_of(view, name, column).data(Qt.ItemDataRole.FontRole)


def test_a_style_colors_and_changes_the_font(window):
    view = window.source
    path = os.path.join(view.path, "notas.txt")
    window.set_paths_style({path: "#e03131,bold,underline"})
    t = theme.current()
    assert foreground(view, "notas.txt") == file_type_colors.readable("#e03131", t.list_source, t.text)
    font = font_of(view, "notas.txt")
    assert font.bold() and font.underline() and not font.italic()
    assert font_of(view, "notas.txt", "size") is None and index_of(view, "notas.txt", "size").data(Qt.ItemDataRole.ForegroundRole) is None
    assert file_styles.store().read(path) == "#e03131,bold,underline"
    window.set_paths_style({path: ""})
    assert font_of(view, "notas.txt") is None and foreground(view, "notas.txt") is None


def test_a_style_wins_over_tag_and_type_but_bold_alone_keeps_them(window):
    view = window.source
    turn_on_type_colors(window)
    type_color = foreground(view, "foto.png")
    window.set_paths_style({os.path.join(view.path, "foto.png"): "bold"})
    assert foreground(view, "foto.png") == type_color and font_of(view, "foto.png").bold()
    window.set_paths_style({os.path.join(view.path, "foto.png"): "#2f9e44,bold"})
    window.config[file_tags.COLOR_NAMES_KEY] = True
    window._apply_name_colors()
    window.tag_paths([os.path.join(view.path, "foto.png")], "Importante", True)
    t = theme.current()
    assert foreground(view, "foto.png") == file_type_colors.readable("#2f9e44", t.list_source, t.text)
    window.set_paths_style({os.path.join(view.path, "foto.png"): "faded"})
    assert foreground(view, "foto.png") == t.dim
    window.set_paths_style({os.path.join(view.path, ".oculto.png"): "#2f6fd0"})  # puesto a mano: se ve aunque esté oculto
    assert foreground(view, ".oculto.png") == file_type_colors.readable("#2f6fd0", t.list_source, t.text)


def test_style_on_the_whole_row(window):
    view = window.source
    window.set_paths_style({os.path.join(view.path, "script.py"): "#9c36b5,italic"})
    window.config[file_styles.WHOLE_ROW_KEY] = True
    window._apply_name_colors()
    assert font_of(view, "script.py", "size").italic()
    assert index_of(view, "script.py", "modified").data(Qt.ItemDataRole.ForegroundRole) is not None


def test_styles_are_read_again_and_filtered(window):
    view = window.source
    file_styles.store().write(os.path.join(view.path, "informe.pdf"), "strike")
    window.run_command("Go REFRESH")
    assert wait_until(lambda: font_of(view, "informe.pdf") is not None and font_of(view, "informe.pdf").strikeOut())
    window.run_command("Set CONTENTTYPE=style:any")
    assert {entry.name for entry in view.model.entries} == {"carpeta.png", "informe.pdf"}
    assert "style:any" in [window.content_box.model().item(row).data(KEY_ROLE) for row in range(window.content_box.model().rowCount())]
    window.run_command("Set CONTENTTYPE=none")


def test_the_style_menu(window, monkeypatch):
    view = window.source
    first, second = os.path.join(view.path, "notas.txt"), os.path.join(view.path, "script.py")
    view.select_paths([first, second])
    styles_menu = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Estilo")
    texts = [action.text() for action in styles_menu.actions() if not action.isSeparator()]
    assert texts[:2] == ["Negrita", "Negrita azul"] and texts[-3:] == ["Otro color…", "Personalizar…", "Quitar el estilo"]
    assert next(action for action in styles_menu.actions() if action.text() == "Negrita roja").font().bold()
    next(action for action in styles_menu.actions() if action.text() == "Cursiva").trigger()
    assert file_styles.store().read(first) == "italic" == file_styles.store().read(second)
    styles_menu = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Estilo")
    assert next(action for action in styles_menu.actions() if action.text() == "Cursiva").isChecked()
    next(action for action in styles_menu.actions() if action.text() == "Verde").trigger()  # solo el color: la cursiva se queda
    assert file_styles.store().read(first) == "#2f9e44,italic"

    from directory_commander_tux_tux.ui import file_colors_pages
    monkeypatch.setattr(file_colors_pages.StyleDialog, "exec", lambda self: (self.flags["bold"].setChecked(True), self.use_color.setChecked(False), True)[-1])
    next(action for action in styles_menu.actions() if action.text() == "Personalizar…").trigger()
    assert file_styles.store().read(first) == "bold,italic"
    next(action for action in styles_menu.actions() if action.text() == "Quitar el estilo").trigger()
    assert file_styles.store().read(first) == ""


def test_style_dialog_builds_the_style(app):
    from directory_commander_tux_tux.ui.file_colors_pages import StyleDialog

    dialog = StyleDialog("#e03131,underline")
    assert dialog.style() == "#e03131,underline"
    dialog.flags["faded"].setChecked(True)
    dialog.use_color.setChecked(False)
    assert dialog.style() == "underline,faded"
    assert dialog.sample.font().underline()
    dialog.close()


def test_every_view_mode_paints_styles(window):
    view = window.source
    window.set_paths_style({os.path.join(view.path, "foto.png"): "#e03131,bold,italic,underline,strike"})
    for mode in ("details", "list", "smallicons", "largeicons", "tiles", "thumbnails", "filmstrip"):
        view.set_view_mode(mode)
        QCoreApplication.processEvents()
        assert not view.grab().isNull(), mode


# ---------------------------------------------------------------- estilos guardados con nombre

def test_saved_styles_are_cleaned_and_replaced_by_name():
    saved = file_styles.clean_saved([{"name": " Mi  estilo ", "style": "BOLD,#E03131"}, {"name": "mi estilo", "style": "italic"},
                                     {"name": "Vacío", "style": ""}, {"name": "", "style": "bold"}, "basura"])
    assert saved == [{"name": "Mi estilo", "style": "#e03131,bold"}]
    saved = file_styles.with_saved(saved, "MI ESTILO", "underline")  # mismo nombre: se cambia en su sitio, con el nombre de antes
    assert saved == [{"name": "Mi estilo", "style": "underline"}]
    assert file_styles.with_saved(saved, "Otro", "strike")[-1] == {"name": "Otro", "style": "strike"}
    assert settings_io._sanitize("file_saved_styles", [{"name": "A", "style": "bold"}, {"name": "B"}]) == [{"name": "A", "style": "bold"}]
    assert settings_io.group_of("file_saved_styles") == "appearance"


def test_saved_styles_come_first_in_the_menu(window):
    view = window.source
    window.config[file_styles.SAVED_KEY] = [{"name": "Urgente", "style": "#e03131,bold,underline"}, {"name": "Archivado", "style": "faded,italic"}]
    view.select_paths([os.path.join(view.path, "notas.txt")])
    styles_menu = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Estilo")
    entries = [action for action in styles_menu.actions()]
    assert [action.text() for action in entries[:3]] == ["Urgente", "Archivado", ""]  # y una línea antes de las de serie
    assert entries[0].font().underline() and entries[1].font().italic()
    entries[0].trigger()
    assert file_styles.store().read(os.path.join(view.path, "notas.txt")) == "#e03131,bold,underline"
    styles_menu = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Estilo")
    assert styles_menu.actions()[0].isChecked()


def test_customize_can_save_the_style_with_a_name(window, monkeypatch):
    from directory_commander_tux_tux.ui.file_colors_pages import StyleDialog

    view = window.source
    view.select_paths([os.path.join(view.path, "notas.txt")])

    def exec_and_save(self):
        self.flags["italic"].setChecked(True)
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Mi cursiva", True))
        assert self.save_button is not None
        self.save_button.click()
        return True

    monkeypatch.setattr(StyleDialog, "exec", exec_and_save)
    styles_menu = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Estilo")
    next(action for action in styles_menu.actions() if action.text() == "Personalizar…").trigger()
    assert window.config[file_styles.SAVED_KEY] == [{"name": "Mi cursiva", "style": "italic"}]
    assert file_styles.store().read(os.path.join(view.path, "notas.txt")) == "italic"
    assert Config(window.config.directory)[file_styles.SAVED_KEY] == [{"name": "Mi cursiva", "style": "italic"}]  # guardado en disco
    styles_menu = next(action.menu() for action in window.build_file_menu(view).actions() if action.text() == "Estilo")
    assert styles_menu.actions()[0].text() == "Mi cursiva"


def test_saved_styles_are_edited_in_preferences(window, monkeypatch):
    from directory_commander_tux_tux.ui.file_colors_pages import FileStylesPage, StyleDialog

    window.config[file_styles.SAVED_KEY] = [{"name": "Uno", "style": "bold"}]
    page = FileStylesPage(window.config)
    assert page.list.count() == 1 and page.list.item(0).font().bold()
    monkeypatch.setattr(StyleDialog, "exec", lambda self: (self.use_color.setChecked(True), self.color.set_value("#2f9e44"), True)[-1])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Dos", True))
    page.add()  # la ventana empieza en negrita
    assert page.list.count() == 2
    page.list.setCurrentRow(0)
    monkeypatch.setattr(StyleDialog, "exec", lambda self: (self.flags["bold"].setChecked(False), self.flags["strike"].setChecked(True), True)[-1])
    page.edit()
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("dos", True))
    page.rename()  # ya existe: no se cambia
    assert page.list.item(0).text() == "Uno"
    page.move(1)
    page.apply_to(window.config)
    assert window.config[file_styles.SAVED_KEY] == [{"name": "Dos", "style": "#2f9e44,bold"}, {"name": "Uno", "style": "strike"}]
    page.list.setCurrentRow(0)
    page.remove()
    page.apply_to(window.config)
    assert window.config[file_styles.SAVED_KEY] == [{"name": "Uno", "style": "strike"}]


def test_tag_icons_are_cleaned_and_old_defaults_get_theirs():
    # Guardadas antes de que hubiera iconos: las de serie toman el suyo; las demás, el punto.
    old = [{"name": "Importante", "color": "#e5484d"}, {"name": "Facturas", "color": "#123456"}]
    assert [tag["icon"] for tag in file_tags.clean(old)] == ["exclamation", ""]
    # Quitado a propósito o con un valor que no existe: el punto.
    assert file_tags.clean([{"name": "Importante", "color": "#e5484d", "icon": ""}])[0]["icon"] == ""
    assert file_tags.clean([{"name": "X", "color": "#e5484d", "icon": "<svg>"}])[0]["icon"] == ""
    assert file_tags.icons(file_tags.DEFAULT_TAGS) == {"importante": "exclamation", "pendiente": "clock", "revisado": "check", "personal": "heart"}
    assert file_tags.icon_of("REVISADO", file_tags.icons(file_tags.DEFAULT_TAGS)) == "check"
    assert file_tags.icon_of("Otra", {}) == ""


def test_every_tag_symbol_is_drawn_and_they_differ(app):
    from directory_commander_tux_tux.ui import tag_icons

    shapes = {}
    for icon in file_tags.ICONS:
        image = tag_icons.tag_pixmap(icon, "#e5484d", 24).toImage()
        opaque = [(x, y) for y in range(24) for x in range(24) if image.pixelColor(x, y).alpha() > 128]
        assert len(opaque) > 40, icon  # se ve algo
        shapes[icon] = frozenset(opaque)
        assert not tag_icons.tag_icon(icon, "#e5484d").isNull()
    assert len(set(shapes.values())) == len(file_tags.ICONS)
    assert not tag_icons.tag_icon("", "#e5484d").isNull()  # sin símbolo: el punto


def test_more_than_three_tags_show_a_count_with_the_rest_named():
    from directory_commander_tux_tux.ui.file_view import tag_badges

    tags = (("A", "#111111", "star"), ("B", "#222222", ""), ("C", "#333333", "flag"), ("D", "#444444", "eye"), ("E", "#555555", ""))
    assert tag_badges(tags) == [("\x00star", "#111111"), ("\x00", "#222222"), ("\x00flag", "#333333"), ("+2", "#8d8d8d")]

    class Index:
        def data(self, role):
            return tags if role == TagsRole else None

    assert badge_meanings(Index()) == ["Etiqueta: A", "Etiqueta: B", "Etiqueta: C", "También: D, E"]


def test_the_icon_of_a_tag_is_chosen_in_preferences(window):
    page = FileTagsPage(window.config)
    page.list.setCurrentRow(1)  # Pendiente
    menu = page.icon_menu()
    choices = [action for action in menu.actions() if not action.isSeparator()]
    assert len(choices) == len(file_tags.ICONS) + 1  # el punto y los símbolos
    assert [action.text() for action in choices if action.isChecked()] == ["Reloj"]
    next(action for action in choices if action.text() == "Estrella").trigger()
    page.list.setCurrentRow(0)
    page.set_icon("")
    page.apply_to(window.config)
    assert [tag["icon"] for tag in window.config[file_tags.KEY]][:2] == ["", "star"]
    window._apply_name_colors()
    path = str(window.source.model.entry(index_of(window.source, "notas.txt").row()).path)
    window.tag_paths([path], "Pendiente", True)
    assert index_of(window.source, "notas.txt").data(TagsRole) == (("Pendiente", "#f5a524", "star"),)


def test_a_style_can_have_a_background_behind_the_name(window):
    assert file_styles.clean("BG#FFD43B,#000000,bold,bg#zz") == "#000000,bg#ffd43b,bold"
    assert file_styles.parts("#ffffff,bg#e03131")["background"] == "#e03131"
    assert file_styles.with_color("bg#e03131,bold", "#123456") == "#123456,bg#e03131,bold"  # el fondo se conserva
    assert file_styles.text_on("#ffd43b") == "#000000" and file_styles.text_on("#2f6fd0") == "#ffffff"
    from directory_commander_tux_tux.ui.model import StyleBackgroundRole

    view = window.source
    path = str(view.model.entry(index_of(view, "notas.txt").row()).path)
    window.set_paths_style({path: "#ffffff,bg#e03131"})
    index = index_of(view, "notas.txt")
    assert index.data(StyleBackgroundRole).name() == "#e03131"
    assert index.data(Qt.ItemDataRole.ForegroundRole).name() == "#ffffff"  # tal cual, sin ajustarlo al tema
    assert index_of(view, "notas.txt", "size").data(StyleBackgroundRole) is None  # solo detrás del nombre
    window.set_paths_style({path: "bg#ffd43b"})
    assert index_of(view, "notas.txt").data(Qt.ItemDataRole.ForegroundRole).name() == "#000000"  # sin color: el que se lee
    view.model.set_styles_whole_row(True)
    window.set_paths_style({path: "#ffffff,bg#e03131"})
    assert index_of(view, "notas.txt", "size").data(StyleBackgroundRole) is None  # el fondo, solo detrás del nombre también así
    other = index_of(view, "notas.txt", "size").data(Qt.ItemDataRole.ForegroundRole)
    t = theme.current()  # sin fondo detrás, el blanco se ajusta al tema para que se lea
    assert other.name() == file_type_colors.readable("#ffffff", t.list_source, t.text)


def test_the_style_dialog_sets_the_background(app):
    from directory_commander_tux_tux.ui.file_colors_pages import StyleDialog, style_swatch

    dialog = StyleDialog("#ffffff,bg#e03131,bold")
    assert dialog.use_background.isChecked() and dialog.style() == "#ffffff,bg#e03131,bold"
    assert "#e03131" in dialog.sample.text()
    dialog.use_background.setChecked(False)
    assert dialog.style() == "#ffffff,bold"
    dialog.use_background.setChecked(True)
    dialog.use_color.setChecked(False)
    assert dialog.style() == "bg#e03131,bold"
    assert not style_swatch("bg#e03131").isNull() and style_swatch("").isNull()
    dialog.close()
