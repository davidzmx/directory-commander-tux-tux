# Visor de PDF con firma por imagen

Plan para ver los PDF en una ventana propia del programa y firmarlos colocando la imagen de una firma.

## Lo que ya hay

- **PDFium está dentro del programa.** `pypdfium2` (5.15) ya es una dependencia y `ui/pdf_render.py` lo usa para las miniaturas, la vista previa y la tarjeta al pasar el ratón, con un candado porque PDFium no admite dos hilos a la vez. No hace falta ninguna biblioteca nueva, ni en Windows ni en Linux, y los paquetes ya lo llevan.
- **PDFium también escribe.** Se comprobó con una prueba: crear una imagen dentro de una página (`PdfImage`), colocarla con una matriz, regenerar el contenido de la página y guardar el documento. Un PNG con fondo transparente conserva la transparencia: debajo se ve la página.
- **El patrón de los otros visores.** El de JSON y el editor de Markdown se abren en su ventana desde `_open_file`, con una opción «Abrir … con» en Preferencias. Los de imagen, vídeo y audio tienen además un botón en la barra para cambiar entre el visor interno y la aplicación del sistema.

## Cómo se usa

1. Doble clic en un PDF: se abre en el visor, si en Preferencias «Abrir los PDF con» está en «el visor del programa». Clic derecho → «Abrir en el visor de PDF» lo abre ahí aunque esté elegida la aplicación del sistema, y también «Firmar PDF…».
2. Se lee como en cualquier visor: páginas seguidas con desplazamiento, miniaturas a un lado, ajustar al ancho o a la página, zoom con Ctrl + rueda, ir a una página, buscar texto y girar la vista.
3. **Firmar:**
   - El botón «Firmar» despliega «Mis firmas». La primera vez se añade una: se elige una imagen (PNG, JPG o la foto o el escaneo de una firma en papel).
   - Al añadirla se puede **quitar el fondo** (lo casi blanco pasa a ser transparente, para que no tape el texto) y se **recorta** a lo dibujado. Se guarda una copia en la carpeta de configuración, así que el original puede borrarse.
   - Se elige la firma y aparece pegada al ratón, semitransparente. Un clic la deja en la página.
   - Ya colocada, se mueve arrastrándola y se cambia de tamaño por las esquinas, sin deformarla (con Mayús, libre). Supr la quita y Ctrl+Z deshace.
   - Se pueden poner varias: en distintas páginas, o «En todas las páginas» para unas iniciales en el mismo sitio de cada una.
4. **Guardar:** «Guardar firmado…» propone `nombre (firmado).pdf` junto al original, que no se toca. Se puede sobrescribir el original, pero solo eligiéndolo y con confirmación. Si se cierra con firmas sin guardar, se pregunta.

## Detalles que importan

- **Coordenadas.** Lo que se ve en pantalla se pasa a puntos del PDF teniendo en cuenta el origen abajo a la izquierda, el giro de la página (`/Rotate`) y una CropBox que no empiece en (0, 0). Es el punto con más riesgo de error: una firma que aparece en otro sitio o girada. Necesita pruebas con páginas giradas y recortadas.
- **Calidad de la firma.** La imagen se guarda a su resolución original, no a la de pantalla. Un JPG va tal cual, sin volver a comprimirlo; un PNG va sin pérdida y con su transparencia.
- **La firma queda en el contenido de la página**, como lo impreso, y no como una anotación que cualquier visor deja quitar con un clic.
- **Guardado incremental.** PDFium puede añadir los cambios al final del archivo, dejando intacto todo lo anterior. Así, si el PDF ya trae firmas digitales de otros, siguen ahí: los programas dirán que el documento se modificó después de firmarlas, pero no que estén rotas. Si el guardado incremental da problemas con algún PDF, se guarda completo.
- **PDF con contraseña.** Se pide la contraseña para verlo. Firmar uno cifrado queda para después de comprobar qué hace PDFium al guardarlo: si quitara la protección, se avisa o no se permite.
- **Formularios.** Los campos rellenables se dibujan (PDFium lo hace iniciando su entorno de formularios); rellenarlos no entra en este plan.
- **De un comprimido o de un servidor.** Se abre una copia temporal, como con los demás visores. Al firmar se guarda en una carpeta del equipo, que se pregunta.
- **El hilo de la interfaz.** Las páginas se dibujan en segundo plano, solo las que se ven y a la escala del zoom, con el mismo candado que las miniaturas. Un PDF de cientos de páginas se abre enseguida.

## Una firma con imagen no es una firma electrónica

Pegar la imagen de una firma deja el documento como si se hubiera firmado a mano y escaneado. Sirve para muchos trámites, pero **no** es una firma electrónica con certificado (la e.firma del SAT, un .p12/.pfx), que demuestra quién firmó y que el documento no cambió después.

Se podría añadir más adelante, como plan aparte, con `pyHanko` (licencia MIT, una dependencia nueva): elegir el certificado, poner la imagen como su aspecto visible y firmar. No forma parte de este plan, y el visor lo dirá en la ayuda del botón para que nadie lo confunda.

## Fases

1. **Núcleo sin Qt (`core/pdf_sign.py`).** Recibe el PDF, las firmas colocadas (página, rectángulo en puntos e imagen) y el archivo de salida, y escribe con PDFium. Incluye el paso de coordenadas con giro y CropBox. Pruebas: dibujar la página resultante y comprobar que la firma está en su sitio y con transparencia; páginas giradas 90, 180 y 270 grados y recortadas; el original sin tocar; el guardado incremental.
2. **Mis firmas (`core/signatures.py` y su diálogo).** Añadir, quitar fondo, recortar, renombrar y borrar. Se guardan en la carpeta de configuración. Viajan con «Exportar configuración» solo si se marca expresamente, porque son datos personales.
3. **Visor (`ui/pdf_viewer.py`).** Ventana con desplazamiento continuo, dibujo en segundo plano de lo visible, zoom, miniaturas, ir a página, buscar texto (`PdfTextPage`) y girar. Se integra en `_open_file`, el clic derecho, Preferencias («Abrir los PDF con»), la orden `Set OPENPDF=viewer|system|Toggle` y, si se quiere, un botón en la barra junto a los de abrir imágenes, audio y vídeos.
4. **Firmar en el visor.** Colocar, mover, cambiar de tamaño, quitar, deshacer, «en todas las páginas», «Guardar firmado…» y el aviso al cerrar sin guardar.
5. **Más adelante, si se pide:** dibujar la firma con el ratón o una tableta, imprimir, y la firma con certificado (plan aparte). Seleccionar y copiar texto ya está hecho.

Las fases 1 y 2 se pueden hacer a la vez; la 4 necesita las tres anteriores.

## Lo que cuesta

- Sin dependencias nuevas.
- Fase 1: pequeña-mediana; lo delicado son las coordenadas.
- Fase 2: pequeña.
- Fase 3: mediana; es la más larga, por la cantidad de controles de un visor.
- Fase 4: mediana.
- Traducciones al inglés de todos los textos nuevos, y una fila en `docs/ESTADO.md`.
