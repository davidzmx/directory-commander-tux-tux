# Plan: colecciones (carpetas virtuales)

**Estado:** implementado, con las tres decisiones propuestas. Sobre lo previsto:

- El módulo se llama `core/file_collections.py` (como `file_tags`), para no confundirse con `collections` de Python.
- «Buscar dónde está…» abre un selector de archivo (o de carpeta, si el nombre no tiene extensión) en la carpeta de antes, en lugar de una búsqueda.
- Al renombrar una colección, los paneles que la muestran siguen al nombre nuevo; al eliminarla, vuelven a la carpeta anterior.
- «Quitar de la colección» no tiene tecla: está en el clic derecho y en el comando `Collection REMOVE`.
- Probado con pruebas automáticas; falta probarlo a mano.

## Qué son

Una colección es una lista con nombre de archivos y carpetas que están en sitios distintos, y que en un panel se ve como una carpeta.
Los archivos no se mueven ni se copian: la colección solo recuerda dónde están. Sirve para reunir lo de un trámite repartido entre
Descargas y el Escritorio, las fotos elegidas para un álbum sin sacarlas de sus carpetas, o los archivos de un proyecto con los que se
trabaja cada día.

## Lo que ya hay y se aprovecha

- **La vista de resultados de búsqueda** (`listing.results_path`, `<resultados:nombre>`): ya muestra en un panel archivos de muchas
  carpetas, con la columna «Ubicación», y la ventana ya sabe que no es una carpeta (no se crea nada dentro, no se copia en ella, el árbol no
  la sigue). Las colecciones son su versión permanente y hecha a mano.
- **El aviso de lo que hace el propio programa** (`core/file_attributes.py`): las copias, los movimientos, los cambios de nombre y los
  borrados avisan a los almacenes registrados (lo usan las etiquetas y los estilos). Una colección se registra igual y sigue a sus archivos.
- **Exportar e importar** (`settings_io`): cambia la carpeta personal de quien exportó por la de este equipo en todas las rutas de la
  configuración. Las de las colecciones también, sin hacer nada más.

## Decisiones (propuestas)

1. **Soltar o pegar en una colección añade una referencia, no copia.** Una colección no tiene carpeta propia donde copiar. Lo mismo al
   arrastrar desde otro programa.
2. **Una lista plana**, sin colecciones dentro de colecciones. Se puede añadir después sin cambiar cómo se guardan.
3. **Solo archivos de este equipo** (también de unidades de red montadas). Nada de servidores remotos (SFTP, FTP, WebDAV) ni de dentro de
   comprimidos: solo se abren con su conexión o su comprimido abiertos, y la colección se llenaría de elementos que no se pueden usar.

## Cómo se usa

- **Crear:** «Nueva colección…» en el árbol (clic derecho en la sección «Colecciones») o en el menú Archivo. También al añadir:
  seleccionar → clic derecho → «Añadir a la colección» → una que exista o «Nueva colección…».
- **Añadir:** además del menú, arrastrando archivos o carpetas a la colección en el árbol o a su panel. Desde una búsqueda, «Guardar como
  colección…» guarda los resultados.
- **Ver:** las colecciones forman una sección del árbol, debajo de Favoritos. Al abrir una, el panel la muestra con la columna «Ubicación»
  y su pestaña lleva un icono propio. Las pestañas de una colección se guardan y se restauran con la sesión (las de resultados, no).
- **Trabajar:** abrir, vista previa, copiar a otro panel, renombrar, etiquetas y propiedades funcionan como en una carpeta: son los archivos
  de verdad. Abrir una carpeta de la colección entra en la carpeta real.
- **Quitar y borrar no son lo mismo:**
  - «Quitar de la colección» solo la saca de la lista; el archivo no se toca.
  - Borrar (Supr) borra el archivo de verdad, con la confirmación de siempre, y por eso también sale de la colección.
  - Eliminar una colección (desde el árbol) borra la lista, nunca los archivos, y lo dice al preguntar.
- **Lo que ya no está:** si se movió o se borró fuera del programa, se ve tachado y apagado, con el motivo en la descripción. Clic derecho:
  «Quitar los que faltan» o «Buscar dónde está…», que abre una búsqueda por su nombre en su carpeta de antes y, al elegir el bueno,
  cambia la referencia. Lo que mueve o renombra el propio programa se actualiza solo.

## Estructura

### `core/collections.py` (sin Qt)

- `Collection(name, paths)` y las funciones para crear, renombrar, eliminar, añadir (sin repetidos, comparando rutas normalizadas; en
  Windows, sin distinguir mayúsculas), quitar y reemplazar una ruta.
- Se guardan en la configuración, clave `collections`: `[{"name": ..., "paths": [...]}]`, en el orden en que se crearon. Se limpia al leer
  (sin nombres repetidos ni rutas vacías), como los favoritos.
- `CollectionStore`: se registra en `file_attributes` y sigue lo que hace el programa: `moved` cambia la ruta (y las de dentro, si era una
  carpeta), `removed` quita la referencia, `copied` no hace nada (la copia es otro archivo).
- Límite de elementos por colección (unos 5.000), para que una colección enorme no deje el panel esperando.

### Ruta virtual

- `<colección:nombre>`, junto a la de resultados en `listing`. Una función nueva, `is_virtual(path)` (resultados o colección), sustituye a
  `is_results` donde lo que importa es «esto no es una carpeta» (unas treinta comprobaciones: crear dentro, copiar en ella, el árbol, git,
  el título de la pestaña, la terminal…). `is_results` se queda donde es solo de búsquedas (recargar mientras se busca).
- Listar una colección no deja fuera lo que falta, al contrario que los resultados: lo devuelve marcado (`Entry.missing`), y el modelo lo
  pinta tachado. Para no quedarse parado con una unidad de red caída, se comprueba con tiempo límite, como `path_states`.

### Interfaz

- **Árbol:** sección «Colecciones» con un nodo por colección; soltar en una añade. Clic derecho: abrir, abrir en una pestaña nueva,
  renombrar, eliminar.
- **Panel de una colección:** soltar o pegar añade referencias; «Quitar de la colección» en el clic derecho y en una barra propia mientras
  se ve una colección; crear carpetas o archivos, desactivado (como en resultados).
- **Menú de archivos:** «Añadir a la colección» con un submenú (las colecciones y «Nueva colección…»), configurable como las demás
  opciones del menú.
- **Búsqueda:** «Guardar como colección…» en el panel de resultados.
- **Comandos:** `Collection NEW="nombre"`, `Collection ADD="nombre"` (lo seleccionado), `Collection REMOVE` (lo seleccionado, de la
  colección abierta), `Collection MISSING=Remove`, y `Go "<colección:nombre>"` como cualquier otra ruta.
- **Exportar e importar:** en el grupo «Favoritos».

## Fases

1. **`core/collections.py`** con su almacén y sus pruebas: añadir sin repetir, quitar, renombrar, seguir un movimiento y un cambio de
   nombre (también de una carpeta que contiene elementos), quitar lo borrado, limpiar lo leído.
2. **Ruta virtual y `is_virtual`:** la lista con lo que falta marcado; repasar cada `is_results` y decidir si pasa a `is_virtual`.
   Pruebas de que en una colección no se crea nada ni se copia «dentro».
3. **Árbol y panel:** la sección, abrir, soltar para añadir, quitar, eliminar; el aspecto de lo que falta y «Buscar dónde está…».
4. **Menús, comandos y búsqueda:** «Añadir a la colección», `Collection …`, «Guardar como colección…».
5. **Sesiones, exportar e importar,** traducciones, `docs/ESTADO.md` y la ayuda de los comandos.
6. **A mano:** crear una colección con archivos de tres carpetas, abrirla, mover uno desde el programa y otro desde fuera, borrar uno, y
   cerrar y abrir el programa.

## Por decidir

Las tres decisiones de arriba, si se prefiere otra cosa; y si «Quitar de la colección» debe tener una tecla (Supr ya es borrar).
