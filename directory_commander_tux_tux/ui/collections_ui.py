"""Las colecciones en la ventana (ver docs/PLAN_COLECCIONES.md): el árbol, los menús, añadir, quitar, buscar lo que falta y el comando
`Collection`. Mezcla de la ventana principal, como `extra_commands`."""
from __future__ import annotations

import os

from PySide6.QtCore import QObject, QPoint, QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QMenu, QMessageBox

from ..core import commands, file_collections
from ..core.file_collections import CollectionStore
from ..core.i18n import tr
from ..core.listing import collection_name, collection_path, get_results, is_collection, is_results, results_name
from .icons import themed


class _Notifier(QObject):
    """Los cambios llegan también desde los hilos de las copias y los borrados: la señal los lleva al de la ventana."""
    changed = Signal()


class CollectionCommands:
    def _setup_collections(self) -> None:
        self._collections_notifier = _Notifier(self)
        self._collections_notifier.changed.connect(self._collections_changed)
        self.collections = CollectionStore(self.config, on_change=self._collections_notifier.changed.emit)
        self._renamed_collections: dict[str, str] = {}  # nombre anterior (en minúsculas) → nuevo, hasta que los paneles lo sigan
        file_collections.register(self.collections)

    def _dispose_collections(self) -> None:
        if file_collections.registered() is getattr(self, "collections", None):
            file_collections.register(None)

    def _collections_changed(self) -> None:
        """Se guarda, el árbol se rehace y se vuelven a leer los paneles que muestran una colección."""
        self._save_config()
        self._rebuild_collections()
        for view in self.all_views():
            if is_collection(view.path):
                name = collection_name(view.path)
                if self.collections.find(name) is not None:
                    view.refresh()
                elif name.casefold() in self._renamed_collections:
                    view.navigate(collection_path(self._renamed_collections[name.casefold()]))  # se le cambió el nombre
                else:
                    view.navigate(view.previous_path or os.path.expanduser("~"))  # se eliminó la que mostraba

    def _rebuild_collections(self) -> None:
        names = self.collections.names()
        for tree in self.all_trees():
            tree.set_collections(names)

    # ---------------------------------------------------------------- crear y añadir
    def _ask_collection_name(self, title: str, current: str = "") -> str | None:
        """Un nombre válido y libre, o None si se cancela."""
        while True:
            name = self._ask_text(title, tr("Nombre de la colección:"), current)
            if name is None:
                return None
            if not file_collections.valid_name(name):
                QMessageBox.warning(self, title, tr("El nombre no puede estar vacío ni llevar {chars}", chars='< > / \\ : " | ? *'))
            elif self.collections.find(name) is not None and name.casefold() != current.casefold():
                QMessageBox.warning(self, title, tr("Ya hay una colección llamada «{name}».", name=name))
            else:
                return name
            current = name

    def new_collection(self, paths=()) -> str | None:
        name = self._ask_collection_name(tr("Nueva colección"))
        if name is None:
            return None
        self.collections.create(name)
        if paths:
            self.add_to_collection(name, paths)
        return name

    def add_to_collection(self, name: str, paths) -> int:
        """Añade lo que se pueda; lo de un servidor o de dentro de un comprimido, no, y se dice."""
        paths = list(paths)
        if self.collections.find(name) is None:
            self.collections.create(name)
        name = self.collections.find(name)
        added = self.collections.add(name, paths)
        refused = sum(1 for path in paths if not file_collections.can_hold(path))
        message = tr("Añadidos a «{name}»: {count}", name=name, count=added)
        if refused:
            message += " · " + tr("{count} no (de un servidor o de dentro de un comprimido)", count=refused)
        self.statusBar().showMessage(message, 6000)
        return added

    def add_collection_menu(self, menu: QMenu, paths: list[str]) -> None:
        """«Añadir a la colección»: las que hay y una nueva."""
        holdable = [path for path in paths if file_collections.can_hold(path)]
        sub = menu.addMenu(themed("collection"), tr("Añadir a la colección"))
        sub.setEnabled(bool(holdable))
        for name in self.collections.names():
            sub.addAction(name, lambda n=name: self.add_to_collection(n, holdable))
        if self.collections.names():
            sub.addSeparator()
        sub.addAction(themed("plus"), tr("Nueva colección…"), lambda: QTimer.singleShot(0, lambda: self.new_collection(holdable)))

    # ---------------------------------------------------------------- dentro de una colección
    def remove_from_collection(self, view, entries=None) -> int:
        if not is_collection(view.path):
            return 0
        entries = view.selected_entries() if entries is None else entries
        removed = self.collections.remove(collection_name(view.path), [entry.path for entry in entries])
        self.statusBar().showMessage(tr("Quitados de la colección: {count} (los archivos no se han tocado)", count=removed), 6000)
        return removed

    def remove_missing(self, view) -> int:
        if not is_collection(view.path):
            return 0
        return self.remove_from_collection(view, [entry for entry in view.model.entries if entry.missing])

    def locate_missing(self, view, entry) -> bool:
        """Elige dónde está ahora lo que faltaba y cambia la referencia. Sin extensión se pregunta por una carpeta."""
        start = os.path.dirname(entry.path)
        while start and not os.path.isdir(start) and os.path.dirname(start) != start:
            start = os.path.dirname(start)
        title = tr("¿Dónde está ahora «{name}»?", name=entry.name)
        if os.path.splitext(entry.name)[1]:
            found, _filter = QFileDialog.getOpenFileName(self, title, start)
        else:
            found = QFileDialog.getExistingDirectory(self, title, start)
        if not found:
            return False
        if not self.collections.replace(collection_name(view.path), entry.path, os.path.normpath(found)):
            QMessageBox.warning(self, title, tr("Ese elemento ya está en la colección."))
            return False
        return True

    def add_collection_entry_actions(self, menu: QMenu, view, entries) -> None:
        """En el menú de lo seleccionado, si el panel muestra una colección."""
        if not is_collection(view.path):
            return
        menu.addAction(themed("delete"), tr("Quitar de la colección"), lambda: self.remove_from_collection(view, entries))
        missing = [entry for entry in entries if entry.missing]
        if len(missing) == 1:
            menu.addAction(themed("search"), tr("Buscar dónde está…"), lambda: self.locate_missing(view, missing[0]))
        if any(entry.missing for entry in view.model.entries):
            menu.addAction(tr("Quitar los que faltan"), lambda: self.remove_missing(view))

    # ---------------------------------------------------------------- el árbol
    def build_collection_menu(self, view, name: str) -> QMenu:
        """Clic derecho en una colección del árbol, o en su sección (`name` vacío)."""
        menu = QMenu(self)
        if name:
            path = collection_path(name)
            menu.addAction(themed("goforward"), tr("Abrir"), lambda: view.navigate(path))
            menu.addAction(themed("plus"), tr("Abrir en una pestaña nueva"), lambda: self._open_in_new_tab(view, path))
            menu.addSeparator()
            menu.addAction(themed("rename"), tr("Renombrar colección…"), lambda: QTimer.singleShot(0, lambda: self.rename_collection(name)))
            menu.addAction(themed("delete"), tr("Eliminar colección…"), lambda: QTimer.singleShot(0, lambda: self.delete_collection(name)))
            menu.addSeparator()
        menu.addAction(themed("plus"), tr("Nueva colección…"), lambda: QTimer.singleShot(0, self.new_collection))
        return menu

    def show_collection_menu(self, view, name: str, where: QPoint) -> None:
        if view is not None:
            self.build_collection_menu(view, name).exec(where)

    def _open_in_new_tab(self, view, path: str) -> None:
        group = next((group for group in self.groups if view in group.views()), self.groups[self.active_side])
        group.add_tab(path, after=view)

    def rename_collection(self, name: str) -> None:
        new = self._ask_collection_name(tr("Renombrar colección"), name)
        if new is None or new == name:
            return
        self._renamed_collections[name.casefold()] = new  # los paneles que la muestran la siguen al nombre nuevo
        self.collections.rename(name, new)

    def delete_collection(self, name: str) -> None:
        if self._confirm(tr("¿Eliminar la colección «{name}»?\nSolo se elimina la lista: los archivos siguen donde están.", name=name)):
            self.collections.delete(name)

    def save_results_as_collection(self, results: str) -> str | None:
        """«Guardar como colección…» de unos resultados de búsqueda."""
        paths = get_results(results_name(results) if is_results(results) else results)
        name = self._ask_collection_name(tr("Guardar como colección"), results_name(results) if is_results(results) else "")
        if name is None:
            return None
        self.collections.create(name)
        self.add_to_collection(name, paths)
        return name

    # ---------------------------------------------------------------- el comando
    def _cmd_collection(self, cmd: commands.Command) -> None:
        """NEW=nombre crea una; ADD=nombre añade lo seleccionado; REMOVE quita lo seleccionado de la colección abierta;
        MISSING=Remove quita de ella lo que ya no está."""
        view = self.source
        if cmd.has("NEW") or cmd.get("NEW") is not None:
            name = (cmd.get("NEW") or "").strip()
            if not name:
                self.new_collection()
            elif self.collections.find(name) is None:
                self.collections.create(name)
        elif cmd.has("ADD") or cmd.get("ADD") is not None:
            paths = [entry.path for entry in view.selected_entries()]
            name = (cmd.get("ADD") or "").strip()
            if name:
                self.add_to_collection(name, paths)
            else:
                self.new_collection(paths)
        elif cmd.has("REMOVE"):
            self.remove_from_collection(view)
        elif (cmd.get("MISSING") or "").lower() == "remove":
            self.remove_missing(view)
        else:
            raise ValueError(tr("Collection necesita NEW, ADD, REMOVE o MISSING=Remove"))
