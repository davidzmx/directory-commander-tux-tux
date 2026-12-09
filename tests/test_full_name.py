"""En detalles, el nombre seleccionado que no cabe en su columna se ve entero, por encima de las de al lado."""
from PySide6.QtCore import QItemSelectionModel
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures

LONG = "informe_trimestral_de_ventas_de_la_region_norte_version_definitiva.txt"


def _select(view, name):
    model = view.model
    row = next(r for r in range(model.rowCount()) if model.entry(r) is not None and model.entry(r).name == name)
    view.details.selectionModel().select(model.index(row, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
    return row


def test_a_selected_name_that_does_not_fit_is_shown_whole(window, tree):
    left, _right = tree
    (left / LONG).write_text("x", encoding="utf-8")
    view = window.source
    view.set_view_mode("details")
    window.run_command("Go REFRESH")
    assert wait_until(lambda: any(view.model.entry(r) and view.model.entry(r).name == LONG for r in range(view.model.rowCount())))
    details = view.details
    details.setColumnWidth(0, 160)  # que no quepa
    row = _select(view, LONG)
    box = details.full_name_box(row)
    name_cell = details.visualRect(view.model.index(row, 0))
    assert box is not None and box.right() > name_cell.right()  # pasa por encima de las columnas siguientes
    assert box.width() >= details.fontMetrics().horizontalAdvance(LONG) or box.right() == details.viewport().rect().right()
    image = details.viewport().grab().toImage()
    covered = image.pixelColor(name_cell.right() + 20, box.top() + 2)  # en la columna de al lado, arriba, donde no hay letras
    assert covered != details.palette().color(details.palette().ColorRole.Base)  # tapada con el color de la selección
    assert image.pixelColor(name_cell.right() + 20, box.bottom() + 6) == details.palette().color(details.palette().ColorRole.Base)  # la fila siguiente, no
    short_row = _select(view, "a.txt")
    assert details.full_name_box(short_row) is None  # cabe: nada que hacer
    details.setColumnWidth(0, 900)
    assert details.full_name_box(_select(view, LONG)) is None


def test_in_list_mode_too_and_the_overflow_is_repainted(window, tree, monkeypatch):
    from PySide6.QtCore import QRect
    left, _right = tree
    (left / LONG).write_text("x", encoding="utf-8")
    view = window.source
    view.set_view_mode("list")
    view.thumbs.name_limit = 12  # columnas estrechas: el nombre largo no cabe
    window.run_command("Go REFRESH")
    model = view.model
    assert wait_until(lambda: any(model.entry(r) and model.entry(r).name == LONG for r in range(model.rowCount())))
    view.thumbs.finish_layout()
    updated = []
    original = view.thumbs.viewport().update
    monkeypatch.setattr(view.thumbs.viewport(), "update", lambda *args: (updated.append(args), original(*args)))
    row = next(r for r in range(model.rowCount()) if model.entry(r) and model.entry(r).name == LONG)
    index = model.index(row, 0)
    view.thumbs.selectionModel().select(index, QItemSelectionModel.SelectionFlag.ClearAndSelect)
    box = view.thumbs.full_name_box(index)
    cell = view.thumbs.visualRect(index)
    assert box is not None and box.right() > cell.right()
    # Hasta el borde (o la lista entera): al quitar la selección tiene que volver a verse lo que tapaba.
    assert any(not args or (isinstance(args[0], QRect) and args[0].right() >= view.thumbs.viewport().width() - 1) for args in updated)
    short = next(r for r in range(model.rowCount()) if model.entry(r) and model.entry(r).name == "a.txt")
    assert view.thumbs.full_name_box(model.index(short, 0)) is None


def test_in_list_mode_several_selected_names_stay_cut(window, tree, monkeypatch):
    from directory_commander_tux_tux.ui import file_view
    left, _right = tree
    other = LONG.replace("norte", "sur__")
    for name in (LONG, other):
        (left / name).write_text("x", encoding="utf-8")
    view = window.source
    view.set_view_mode("list")
    view.thumbs.name_limit = 12
    window.run_command("Go REFRESH")
    model = view.model
    assert wait_until(lambda: sum(1 for r in range(model.rowCount()) if model.entry(r) and model.entry(r).name in (LONG, other)) == 2)
    view.thumbs.finish_layout()
    painted = []
    monkeypatch.setattr(file_view, "paint_full_name", lambda painter, widget, box, name: painted.append(name))
    rows = [r for r in range(model.rowCount()) if model.entry(r) and model.entry(r).name in (LONG, other)]
    selection = view.thumbs.selectionModel()
    selection.select(model.index(rows[0], 0), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    view.thumbs.viewport().grab()
    assert painted == [model.entry(rows[0]).display_name]  # uno solo: entero, como en otros exploradores
    painted.clear()
    selection.select(model.index(rows[1], 0), QItemSelectionModel.SelectionFlag.Select)
    view.thumbs.viewport().grab()
    assert painted == []  # varios: cortados, sin montarse unos sobre otros


def test_the_list_uses_the_name_width_chosen_in_details(window, tree, monkeypatch):
    from PySide6.QtCore import Qt
    left, _right = tree
    (left / LONG).write_text("x", encoding="utf-8")
    view = window.source
    view.set_list_name_limit(12)  # en la lista, columnas de pocos caracteres
    view.set_view_mode("list")
    window.run_command("Go REFRESH")
    model, items = view.model, view.thumbs
    assert wait_until(lambda: any(model.entry(r) and model.entry(r).name == LONG for r in range(model.rowCount())))
    index = model.index(next(r for r in range(model.rowCount()) if model.entry(r) and model.entry(r).name == LONG), 0)
    items.finish_layout()
    cut = items.visualRect(index).width()
    assert view.name_is_cut(index)
    view.set_view_mode("details")
    wide = items.fontMetrics().horizontalAdvance(LONG) + 60
    monkeypatch.setattr("directory_commander_tux_tux.ui.file_view.QApplication.mouseButtons", lambda: Qt.MouseButton.LeftButton)
    view.details.setColumnWidth(0, wide)  # como al arrastrar el borde del nombre
    monkeypatch.undo()
    view.set_view_mode("list")
    items.finish_layout()
    assert wait_until(lambda: items.visualRect(index).width() > cut) and not view.name_is_cut(index)  # ya se ve entero
    view.set_view_mode("details")
    view.fit_name_to_pane()  # el nombre vuelve a ajustarse al panel: la lista, a su límite
    view.set_view_mode("list")
    items.finish_layout()
    assert wait_until(lambda: items.visualRect(index).width() == cut) and view.name_is_cut(index)
