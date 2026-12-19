# Plan: ordenar por separado las carpetas y los archivos

**Estado:** implementado. Sobre lo previsto:

- «Ordenar carpetas por» se añadió también a la lista del menú contextual configurable (`core/context_menu.py`).
- En la vista del equipo, las unidades siguen siempre la columna elegida.
- Al reordenar, la selección se queda en sus archivos. Antes se quedaba en la fila, también al ordenar por la cabecera.
- La versión de la configuración pasa a 28, por la migración del botón.

## Qué se quiere

Las carpetas y los archivos se pueden ordenar por criterios distintos. Por ejemplo, las carpetas por nombre y los archivos por fecha de modificación.

Un botón activa y desactiva este modo:

- **Activado:** cada grupo tiene su propio orden.
- **Desactivado:** es lo de hoy; las carpetas se ordenan igual que los archivos.

En los dos casos las carpetas siguen yendo antes que los archivos.

## Cómo funciona hoy

- `core/listing.py` → `sort_entries(entries, column, reverse, key)` separa las carpetas de los archivos, ordena cada grupo con la **misma** clave y sentido, y los une con las carpetas delante.
- `ui/model.py` guarda `_sort_column` y `_sort_reverse`. Llama a `sort_entries` en cuatro sitios:
  - al listar (líneas ~390 y ~394);
  - al expandir una carpeta (~569);
  - en `sort()` (~616 y ~617).
- La fuente de verdad es el **indicador de la cabecera** de la vista de detalles. `QHeaderView.sortIndicatorChanged` llama a `model.sort()`. Lo usan:
  - `ExtraCommands.current_sort`, `_sort_source` y `_set_sortreverse` (`Set SORTBY=…` y `Set SORTREVERSE=…`);
  - el menú «Ordenar por» del menú contextual (`main_window.py` ~5702) y del menú Ver.
- El orden también forma parte del formato de cada carpeta:
  - `core/folder_formats.py` guarda las claves `sort` y `reverse`;
  - `FileView.current_format` lo lee y `apply_format` lo aplica;
  - `set_default_sort` pone el de una pestaña nueva, tomado de `default_sort` y `default_sort_reverse`.
- Las vistas de miniaturas, lista y mosaicos usan el mismo modelo, así que heredan el orden sin tocar nada.

## Diseño

### Qué ordena cada cosa

- **La cabecera sigue mandando sobre los archivos.** Un clic en una columna ordena los archivos igual que ahora.
  - Si el modo separado está desactivado, ese orden también se aplica a las carpetas.
- **El orden de las carpetas** se elige con:
  - un submenú nuevo, «Ordenar carpetas por», con Nombre, Tamaño, Tipo, Modificación, Atributos e «Invertir el orden»;
  - el menú desplegable del botón.
  - Así la cabecera no tiene dos significados.
- **Columnas que no sirven para carpetas.** Las de metadatos (duración, resolución…) no tienen dato en una carpeta, y «Tipo» es igual para todas. Si se pide una de esas para las carpetas, se ordenan por nombre. El menú solo ofrece las columnas que tienen sentido.
  - El tamaño sí sirve: usa `effective_size`, que incluye los tamaños calculados.

### Dónde se guarda

- `config.json`:
  - `"separate_sort": false`: el modo, para todos los paneles. Es un interruptor como «Abrir los PDF con el visor interno».
  - `"default_folder_sort": "name"` y `"default_folder_sort_reverse": false`: el orden de las carpetas al abrir una pestaña.
- **Formato de carpeta:** dos claves opcionales nuevas, `folder_sort` y `folder_reverse`.
  - Una carpeta con el orden recordado recupera también el de sus subcarpetas.
  - Los formatos antiguos no las tienen, y entonces se usa el orden por defecto.
- **Estado de la pestaña:** el orden de las carpetas se guarda y se restaura igual que el de los archivos.

### Cómo se ve

- **Botón de la barra:** «Orden separado», con el comando `Set SEPARATESORT=Toggle`. Va marcado cuando el modo está activo. Su desplegable tiene:
  - «Ordenar por separado carpetas y archivos», que también se puede marcar;
  - «Ordenar carpetas por» → Nombre, Tamaño, Modificación, Atributos, e «Invertir el orden».
- **Icono nuevo** en `ui/icons.py`, `separatesort`: una carpeta y una hoja con flechas de orden distintas.
- **La cabecera** muestra el indicador de los archivos. Con el modo activo, su tooltip dice además «Carpetas: por nombre ↑», para que no haya dudas.
- **Barra de estado:** nada nuevo.

## Pasos

### 1. Núcleo (`core/listing.py`)

- Añadir `sort_entries(entries, column, reverse, key=None, folder_column=None, folder_reverse=None, folder_key=None)`.
  - Si `folder_column` es None, se comporta exactamente como ahora. Así las otras llamadas (`hover_card.py`, el árbol de `file_view.py` ~1396) no cambian.
  - Si llega, las carpetas se ordenan con su clave y su sentido.
- Añadir la constante `FOLDER_SORT_COLUMNS = ("name", "size", "modified", "attrs")`, y `folder_sort_column(column)`, que da "name" cuando la columna no vale para carpetas.

### 2. Modelo (`ui/model.py`)

- Añadir `_folder_sort_column`, `_folder_sort_reverse` y `_separate_sort`.
- Añadir `set_folder_sort(column, reverse)` y `set_separate_sort(on)`. Las dos reordenan con el mismo camino que `sort()`: `layoutAboutToBeChanged`, reordenar `_all` y `_children`, y `layoutChanged`.
- Un helper `_sort_args()` devuelve los argumentos de carpetas, o None si el modo está desactivado. Las cuatro llamadas actuales a `sort_entries` lo usan, también en segundo plano: se capturan los valores antes de `run_bg`, como ya se hace con `column` y `reverse`.
- La selección y el archivo actual se conservan, como al reordenar hoy.

### 3. Vista (`ui/file_view.py`)

- Guardar `folder_sort` y `folder_reverse` en `FileView` y pasarlos al modelo.
- Añadir las claves a `current_format()`, `apply_format()` y `set_default_sort()`.
  - `set_default_sort` recibe también el orden de carpetas por defecto.
- Llamar a `remember_folder_view()` también cuando cambie el orden de las carpetas, no solo con `sortIndicatorChanged`.
- Añadir el tooltip de la cabecera.
- `core/folder_formats.py`:
  - añadir `folder_sort: str` y `folder_reverse: bool` a `_KEYS`;
  - `describe()` añade «carpetas por nombre» cuando hay orden separado.

### 4. Comandos (`ui/extra_commands.py`)

- `Set SEPARATESORT=Toggle|On|Off`, con `_turn()`, como los otros interruptores. Cambia la configuración y aplica el modo a los dos paneles.
- `Set FOLDERSORTBY=name|size|modified|attrs|sortlist`. `sortlist` abre el menú, como `SORTBY=sortlist`.
- `Set FOLDERSORTREVERSE=Toggle|On|Off`.
- Si se elige un orden de carpetas con el modo desactivado, se activa el modo: si alguien elige ese orden es porque lo quiere ver aplicado.
- Registrar los estados de marcado en el diccionario de `main_window.py` (~1894), para que el botón y los menús salgan marcados.

### 5. Menús y barra

- **Menú contextual** (`main_window.py` ~5702): debajo de «Ordenar por», añadir:
  - «Ordenar carpetas por» (el submenú);
  - «Ordenar por separado carpetas y archivos», que se puede marcar.
- **Menú Ver** (`main_window.py` ~144): «Ordenar carpetas por…» y el interruptor.
- **`core/config.py`:**
  - añadir `SEPARATE_SORT_COMMAND`;
  - añadir el botón a `DEFAULT_TOOLBAR`, junto a los de orden o al final del grupo de vista;
  - añadir una migración como la del botón de audio (~523), para meterlo en barras ya guardadas;
  - **actualizar las ~11 listas esperadas de las pruebas de migración**, que se rompieron la última vez.

### 6. Preferencias

- `ui/dialogs.py`, junto a «Orden inicial»:
  - casilla «Ordenar las carpetas por separado»;
  - combo «Carpetas por» y casilla «Al revés».
  - El tooltip actual («Las carpetas van siempre primero; dentro de cada tipo, por nombre») se ajusta.
- `core/settings_io.py`: tipos, grupo y valores permitidos de las tres claves nuevas (`default_folder_sort` ∈ `FOLDER_SORT_COLUMNS`).

### 7. Traducciones y documentos

- `en.json`: las cadenas nuevas, con `indent=2`, `ensure_ascii=False` y LF.
- `docs/ESTADO.md`: una fila nueva.
- Ayuda de comandos, si los `Set` se documentan en algún sitio.

## Pruebas

- **`tests/test_listing.py`**, para `sort_entries`:
  - sin `folder_column`, igual que ahora;
  - carpetas por nombre ↑ y archivos por fecha ↓;
  - carpetas al revés y archivos no;
  - una columna de metadatos para carpetas cae en nombre;
  - las carpetas siempre van primero.
- **Modelo:**
  - activar y desactivar el modo reordena sin perder la selección;
  - una carpeta expandida ordena sus hijos con el orden de carpetas;
  - ordenar por un metadato los archivos no mueve las carpetas.
- **Formato de carpeta:**
  - se guarda y se recupera `folder_sort`;
  - un formato antiguo sin la clave sigue funcionando.
- **Comandos:**
  - `SEPARATESORT` con Toggle, On y Off;
  - `FOLDERSORTBY` activa el modo;
  - el estado marcado del botón.
- **Migración:** el botón se añade una sola vez a una barra guardada.
- **Preferencias:** el diálogo guarda y carga las tres claves; también importar y exportar.
- **Suite completa** y regenerar `dist`.

## Fuera de este plan

- Un orden distinto por cada panel en lugar de uno para todos. El orden de las carpetas sí va por carpeta y por pestaña; solo el interruptor es global.
- Mezclar carpetas y archivos, sin las carpetas delante. Sería otro interruptor y se puede añadir después con la misma estructura.
- Clic en la cabecera con un modificador (por ejemplo Ctrl+clic) para ordenar las carpetas directamente. Se puede añadir más adelante si el menú se queda corto.
