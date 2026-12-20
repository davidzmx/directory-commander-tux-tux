# Colores por tipo de archivo

Hecho: `core/file_type_colors.py`, `ui/file_colors_pages.py` y `FileModel.name_color`. Lo que sigue es la propuesta con la que se hizo; las diferencias: los patrones también se pueden separar con «,», y si el archivo tiene etiqueta y está activado «Pintar el nombre del color de su etiqueta», manda la etiqueta. Lo de colorear toda la fila de detalles no se hizo.

## Qué hay ahora

La lista solo usa color para tres cosas: las carpetas van en su color, y los archivos ocultos y lo que git ignora van más tenues. El resto del texto sale en el color normal del tema (`ForegroundRole` en `ui/model.py`).

## Cómo funcionaría

- **Reglas por tipo.** Cada regla es un color y un patrón:
  - por grupo: imágenes, vídeo, audio, documentos, código o comprimidos (los grupos de `CONTENT_TYPES` en `core/listing.py`, que ya usa el «Filtro de contenido»);
  - por extensiones concretas: `*.pdf`, `*.py;*.js`;
  - por cualquier patrón de nombre: `*.bak`, `README*`, `~$*`.
- **Qué se colorea.** El nombre del archivo, en todas las vistas: lista, detalles, iconos y miniaturas. Opcionalmente, para después, toda la fila de detalles.
- **Qué manda.**
  - Los ocultos y lo que git ignora siguen tenues, para no perder ese aviso. La regla de tipo se aplica por encima solo si se marca en la regla.
  - Si un archivo encaja en varias reglas, manda la primera de la lista, que se puede reordenar.
- **Temas claro y oscuro.** Cada regla puede tener un color para cada tema. Si solo tiene uno, el programa lo aclara u oscurece para que se lea en el otro, como ya hace con los colores de los paneles.
- **Dónde se configura.** Una página en Preferencias, «Colores por tipo de archivo», con un juego inicial desactivado que se puede activar y editar. Viaja con la configuración, en el grupo Aspecto.

## Lo que cuesta

- Comprobar el patrón al pintar cada fila es barato, pero el resultado se guarda por nombre de archivo para que las carpetas con miles de archivos no se ralenticen.
- En los paneles de un servidor funciona igual, porque solo mira el nombre.

## Por dónde empezar

1. Núcleo sin Qt (`core/file_type_colors.py`): limpiar las reglas, comprobar un nombre contra ellas y elegir el color del tema.
2. `ui/model.py`: usar ese color en `ForegroundRole` para el nombre, con la caché por nombre.
3. La página de Preferencias, con la lista ordenable, el patrón, los dos colores y «también si está oculto o ignorado».
4. Exportar con la configuración (`core/settings_io.py`, grupo Aspecto).
5. Pruebas: patrones, grupos, orden de las reglas, ocultos e ignorados, los dos temas, y rapidez con una carpeta grande.
