# Directory Commander ~~Plus Plus~~ Tux Tux

**Español** | [English](README.en.md)

Gestor de archivos **multipanel, con terminales integradas y git**, para **Linux (KDE y GNOME)** y **Windows**. Escrito en Python con Qt 6 (PySide6).

![Cuatro paneles, cada uno con su terminal y su marco de color: tres en repositorios git del equipo y uno en un servidor por SFTP, con su terminal en ese servidor](docs/capturas/es/principal.png)

## Multipanel, terminales y git

### Hasta ocho paneles

- De uno a ocho paneles, uno junto al otro, uno encima del otro o en cuadrícula, cada uno con sus pestañas
- Cada panel puede mostrar u ocultar su propio árbol de carpetas, con el botón de su barra, igual que su terminal
- El clic derecho en una carpeta del árbol ofrece lo mismo que en la lista (abrir, copiar, papelera, color, estilo, etiquetas, propiedades…), sin tener que abrirla
- Los árboles muestran u ocultan las carpetas ocultas por su cuenta, con el botón del ojo junto a «Plegar todo» (`Set TREEHIDDEN=Toggle`): los paneles pueden seguir viéndolas aunque el árbol no
- Con más de dos paneles, cada uno va con su terminal y su árbol dentro de un marco de su color, más grueso el del panel activo, y si quieres, los demás atenuados. Se muestra y oculta con su botón de la barra de herramientas; a partir de cuántos paneles, el grosor, la atenuación y los colores se eligen en Preferencias
- El clic derecho en una zona vacía divide un panel, con otro debajo o a la derecha en la misma carpeta, y lo cierra cuando ya no hace falta
- Estilos para cambiar de disposición con un clic, que puedes editar o crear tú: mira [Estilos](#estilos-una-disposición-para-cada-tarea)
- Sesiones con nombre que guardan paneles, pestañas y terminales. Arriba a la derecha se cargan, se guardan y se empieza una nueva; se administran en Preferencias → Sesiones

![Ocho paneles en cuadrícula, cada uno con su marco de color y sus pestañas](docs/capturas/es/marcos.png)

![Cuatro paneles, cada uno con su propio árbol de carpetas y su terminal; el de abajo a la derecha, en un servidor](docs/capturas/es/arboles.png)

### Una terminal en cada panel

- Una terminal por panel, abajo o a la derecha, y una general. Son consolas de verdad: funcionan los programas interactivos, como `python`, `ssh` o `vim`
- Cada terminal sigue a su panel: al cambiar de carpeta escribe el `cd` por ti, salvo si hay un programa en marcha o has empezado a escribir una orden; en ese caso espera a que termines. Un botón de su barra activa o desactiva este seguimiento
- Cada una puede usar su propio intérprete, sin salir de la carpeta en la que está. En Windows, PowerShell, `cmd`, Git Bash, Cygwin, MSYS2, WSL u otro programa; en Linux, `bash`, `zsh`, `fish` y los demás que tengas instalados. El predeterminado se elige en Preferencias → General
- La de cada panel se abre con su botón o con `Ctrl+Shift+O`, y la general con el de la barra de herramientas o con `Ctrl+Shift+G`. Ocultarlas no termina lo que se esté ejecutando
- Un panel puede mostrar solo su terminal, en todo su sitio, con el botón de su barra o el clic derecho. No es origen ni destino, y su terminal no sigue a nadie salvo que se lo pidas, y entonces va con el panel activo. Su barra tiene un botón para volver a ver los archivos, en la carpeta en la que esté la terminal, y una X que cierra el panel. Siempre queda al menos un panel con archivos
- Al soltar archivos sobre una terminal se escriben sus rutas, entre comillas, sin ejecutar nada
- «Abrir terminal aquí» (Ctrl+Alt+T) abre la carpeta en un programa de terminal aparte. En Linux, cuál se elige en Preferencias → General → Programas, o una orden tuya con `{path}` en el lugar de la carpeta; en «Automático» respeta la elegida con `update-alternatives` en Debian y si no usa la del escritorio
- Los estilos «Vertical panel-terminal» y «Horizontal panel-terminal» ponen una terminal en lugar del segundo panel. En Preferencias también se puede hacer que, con los paneles en vertical, la general ocupe todo el ancho de la ventana

![Seis paneles: cinco con su terminal debajo, una de ellas en el servidor, y uno que muestra solo su terminal](docs/capturas/es/terminales.png)

### Git integrado

- Cada terminal cuya carpeta sea un repositorio muestra la rama activa y el usuario con el que se firmarán los commits, y permite cambiar de rama o crear otra. La rama también se ve en la barra de cada panel
- Botones para `status`, `add`, `unstage`, `commit`, `push`, `pull`, `fetch`, `diff` y `log`, que se escriben en esa misma terminal
- `add`, `unstage` y `commit` abren una ventana con los archivos y casillas, y muestran la orden que se va armando antes de enviarla
- La orden de cada botón se puede cambiar y se pueden añadir otras, en Preferencias → Barras de botones. El resto se configura en Preferencias → Integración con Git

![Un panel con las marcas de git de cada archivo y carpeta, y su terminal con la rama, el usuario y los botones de git](docs/capturas/es/git.png)

![La ventana de commit, con los archivos que se incluyen y la orden que se va a ejecutar](docs/capturas/es/commit.png)

### Paneles remotos por SFTP, FTP y FTPS, y terminales por SSH

- Cualquier panel puede mostrar una carpeta de un servidor: con el botón de su barra, el clic derecho o Archivo → Panel remoto (SFTP/FTP)…, se elige un perfil guardado o se escribe una conexión nueva. Su pestaña lleva el icono de un servidor, su IP entre paréntesis y un foquito verde que parpadea mientras la conexión sigue viva y desaparece si se pierde; el árbol de carpetas de ese panel lo lleva junto al servidor, y una terminal conectada por SSH, en su barra. Su barra tiene un botón para desconectarlo, que lo devuelve a donde estaba. Mientras está conectado, el de conectar se desactiva
- Se navega como en una carpeta del equipo, y se copia y mueve entre un panel remoto y uno local en los dos sentidos, o entre dos servidores, también arrastrando. Dentro de un mismo servidor SFTP con OpenSSH, copiar lo hace el propio servidor, sin pasar los datos por la red. Entre dos servidores SFTP, si en el perfil del de origen se marca «Copiar directamente desde este servidor a otros», este envía los archivos al otro con su `scp`, usando tu agente SSH solo mientras dura la copia; si no puede, se copia pasando por tu equipo y se dice por qué. Se crean carpetas y archivos, se renombra y se borra; en un servidor no hay papelera, así que borrar siempre es definitivo y siempre se confirma
- La terminal de un panel remoto se abre en el servidor, por la misma conexión, sigue a su panel como las demás y lleva la IP en su barra. Su árbol de carpetas también muestra las del servidor
- Cualquier terminal, también la general o la de un panel del equipo, puede abrirse en un servidor por SSH con el botón de conectar de su barra, que ofrece los perfiles y una conexión nueva. Conectada, su lista de intérpretes muestra el perfil y no se puede cambiar; para volver al intérprete del equipo está el botón de desconectar
- Los perfiles SSH/SFTP guardan servidor, puerto, usuario, contraseña o frase de la clave, clave privada o agente SSH, y carpeta inicial; se administran en Preferencias → SSH/SFTP/FTP, a la que lleva también Ajustes → Perfiles SSH/SFTP/FTP…. Al crear o editar uno, «Probar conexión» comprueba los datos sin guardar nada. «Duplicar…» crea uno nuevo con los mismos datos y el nombre «(copia)», para cambiar solo lo que haga falta; como la contraseña es del servidor, las copias del mismo servidor la comparten, y borrar una no la olvida mientras otro perfil la use. La contraseña se puede dar al crear el perfil, y no se vuelve a pedir. Va al llavero del sistema (KWallet o GNOME Keyring en Linux, el Administrador de credenciales en Windows), nunca a la configuración
- También por FTP: cada perfil elige su protocolo, SFTP (por SSH), FTPS (FTP cifrado con TLS, empezando como FTP en el puerto 21) o FTP sin cifrar, que avisa de que la contraseña y los archivos viajan a la vista. Con FTPS se comprueba el certificado del servidor; para uno propio con un certificado hecho por uno mismo, se puede desactivar en su perfil. Por FTP no hay terminal, ni claves privadas: solo contraseña. Se usan los listados MLSD del servidor y, si no los tiene, los de LIST al estilo de Unix o de Windows; si el servidor lo permite, una copia conserva la fecha del archivo
- También se conecta escribiendo la dirección en la barra de ruta, como en un navegador: `ftp://192.168.0.16:3721`, `sftp://usuario@servidor/carpeta` o `ftp://usuario:contraseña@servidor`. Si hay un perfil de ese servidor, se usa; si no, en FTP sin usuario se entra como anónimo (también en un perfil FTP con el usuario vacío), y si el servidor no lo acepta se abre la conexión nueva ya rellena para escribir el usuario y la contraseña. Lo escrito no se guarda como perfil, y la contraseña no queda en el historial
- Las sesiones guardan las pestañas remotas y, al cargarlas, vuelven a conectar con sus perfiles
- Si el servidor deja de responder, la ventana no se queda esperando: tras 20 segundos se avisa de que se ha perdido la conexión, y se vuelve a conectar al abrir otra carpeta
- Al salir con conexiones SSH/SFTP abiertas se avisa de que se cerrarán y se pide confirmarlo, aunque en las preferencias no se pida confirmar al salir
- La primera vez que se conecta a un servidor se muestra su huella y se pregunta si se confía en él; al aceptarla se añade a `~/.ssh/known_hosts`. Si la clave de un servidor conocido cambia, no se conecta
- En Preferencias → SSH/SFTP/FTP se elige si los archivos del servidor se abren con su programa (se descargan a una carpeta temporal y, al guardar un cambio, se sube preguntando antes o sin preguntar, según se elija; si mientras tanto el archivo cambió en el servidor, se pregunta siempre, para no perder ese cambio. Un Markdown del servidor se abre en el editor del programa) y si se muestran su vista previa y sus miniaturas, hasta un tamaño

![Un panel del equipo y otro en un servidor por SFTP, cada uno con su árbol y su terminal; la del panel remoto, en el servidor](docs/capturas/es/remoto.png)

![La terminal general conectada por SSH a un servidor, bajo dos paneles del equipo](docs/capturas/es/ssh.png)

### Compartir una carpeta en la red

- Una carpeta del equipo se puede compartir con el móvil u otro equipo de casa por SFTP o FTP, mientras el programa está abierto: clic derecho en el panel o en una carpeta → «Compartir esta carpeta en la red…», el botón de la barra del panel o Archivo → Compartir esta carpeta en la red…
- Se elige el protocolo, el puerto (2222 para SFTP, 2121 para FTP, o el siguiente libre) y el usuario; la contraseña se genera al azar. De serie es de solo lectura, y cada vez empieza así: permitir subir, cambiar y borrar hay que marcarlo. En FTP se puede permitir además entrar sin contraseña (anónimo), siempre solo para ver y descargar aunque se haya permitido escribir (eso vale solo para quien entra con la contraseña), y se avisa de que FTP no cifra
- Solo se ve esa carpeta: lo que esté fuera no existe, tampoco a través de un enlace. Solo se admiten conexiones de la red local (y de una VPN como Tailscale). Tras cinco contraseñas erróneas, esa dirección queda bloqueada cinco minutos. Por SFTP no hay terminal ni se ejecutan órdenes
- Perfiles para compartir: guardan protocolo, puerto, usuario, contraseña (en el llavero del sistema), si se puede escribir y si se permite anónimo. Se crean en Preferencias → Compartir en la red o con «Guardar como perfil» en el diálogo. Con perfiles, «Compartir esta carpeta en la red…» es un submenú con ellos (los que dejan escribir lo dicen): se comparte con un clic, sin preguntar nada, y el móvil puede guardar los datos porque no cambian. `Set SHARE="nombre del perfil"` hace lo mismo desde un botón. Se exportan con la configuración, sin sus contraseñas
- El panel lateral Carpetas compartidas (Ver → Carpetas compartidas, Herramientas → Carpetas compartidas o el indicador de arriba; se abre solo al compartir y se cierra solo al dejar de compartir la última carpeta; en Preferencias → Compartir en la red se elige si va en un panel lateral o en una ventana aparte) muestra las direcciones para conectarse: primero la del nombre del equipo (`equipo.local`), que sigue valiendo aunque cambie la IP, así que es la que conviene guardar en el móvil; luego una por red (wifi, cable, VPN; sin las de máquinas virtuales ni contenedores). En Linux, el nombre lo anuncia Avahi: si no está, se dice cómo instalarlo. Algunas apps de móvil no saben buscar nombres `.local`; con ellas, la IP. Muestra también el usuario, la contraseña, la huella del servidor SFTP, quién está conectado y qué está descargando o subiendo, y lo que ha pasado. Desde ahí se copia la dirección o la contraseña, se desconecta a alguien o se deja de compartir. Si en Linux hay un cortafuegos activo (ufw o firewalld), se muestra la orden para abrir el puerto; el programa no la ejecuta
- Mientras se comparte, arriba a la derecha, junto a las sesiones, se ve «Compartiendo 1 carpeta» y cuántos hay conectados, con el icono en verde; al pulsarlo se abre Carpetas compartidas. La pestaña de una carpeta compartida lleva también el icono de compartir, en verde, como el foquito de las conexiones. Al salir se deja de compartir, y si hay alguien conectado se pide confirmarlo
- La clave del servidor SFTP se crea la primera vez y se guarda en la configuración, así que su huella no cambia de una vez a otra

## Estilos: una disposición para cada tarea

Un estilo es una forma de colocar la ventana: paneles, árboles de carpetas, visor, metadatos, vista y terminales. Se cambia de uno a otro con un clic en la barra de estilos.

**Los que trae el programa son solo un punto de partida: se pueden editar, duplicar, renombrar y eliminar, y crear los tuyos.** Se hace en Preferencias → Estilos o con el botón «Nuevo estilo…» del final de la barra. El editor muestra un esquema de cómo quedará la ventana, y se elige qué estilos se ven en la barra y en qué orden.

| | |
|---|---|
| **Comandante**: los dos paneles clásicos, con varias pestañas en cada uno<br>[![Estilo Comandante](docs/capturas/es/comandante.png)](docs/capturas/es/comandante.png) | **Vertical doble árbol**: un árbol de carpetas para cada panel, aquí en el tema claro<br>[![Estilo Vertical doble árbol](docs/capturas/es/doble-arbol.png)](docs/capturas/es/doble-arbol.png) |
| **Vertical panel-terminal**: un panel y su terminal, uno junto al otro, con git<br>[![Estilo Vertical panel-terminal](docs/capturas/es/git.png)](docs/capturas/es/git.png) | **Imágenes**: miniaturas y un visor al lado<br>[![Estilo Imágenes](docs/capturas/es/imagenes.png)](docs/capturas/es/imagenes.png) |
| **Tira de Fotogramas**: un visor grande sobre una tira de imágenes<br>[![Estilo Tira de Fotogramas](docs/capturas/es/tira.png)](docs/capturas/es/tira.png) | **Un estilo propio**: dos paneles, visor y metadatos<br>[![Un estilo propio](docs/capturas/es/estilo-propio.png)](docs/capturas/es/estilo-propio.png) |

Los cuatro paneles del principio de esta página también son un estilo propio. Este es el editor, con el estilo propio de arriba abierto:

![El editor de estilos, con un esquema de la ventana](docs/capturas/es/editor-estilos.png)

## Estado: versión 1.0

Primera versión estable. Desarrollado para uso personal. Lo que cambia en cada versión está en [docs/versiones](docs/versiones).


## Qué más incluye

- Interfaz con menú, barra de herramientas, fila de estilos, barra «Localización», árbol y barra propia en cada panel
- Tema oscuro, claro o según el escritorio, con iconos propios y fondo distinto para origen y destino
- Comparar dos archivos, de un panel o de dos: si son idénticos, las diferencias de un texto con diff, dos imágenes lado a lado con lo distinto en rojo o un comparador externo de los que haya instalados (Kompare, Meld, KDiff3, WinMerge…). Se configura en Preferencias → Comparar archivos
- Administrador de archivos del sistema, reversible, en Preferencias → Administrador de archivos: en Windows sustituye al Explorador para las carpetas del disco, con excepciones y Win+E, y en Linux usa `xdg-mime`. También se deshace con `directory-commander-tux-tux --restore-file-manager`
- Visor y metadatos con su botón cada uno; en Preferencias → General se elige cuál va arriba cuando se ven los dos
- El visor colorea el código de cientos de lenguajes (con Pygments), muestra un Markdown formateado o su código, y un JSON ordenado y coloreado, como árbol desplegable (con `{ }`, `[ ]` y «clave : valor», como los visores de JSON de la web) o tal cual. Un JSON también se abre en su propia ventana, con búsqueda por clave o valor y copiar el valor o su ruta (`pages[0].nodes[1].type`)
- Editor de Markdown con doble vista: el texto a la izquierda y cómo queda a la derecha, al momento, con botones para negrita, cursiva, código, enlaces, títulos, listas y citas. Los Markdown se abren en él (o con la aplicación del sistema, en Preferencias → General), y también con «Editar» en el visor o «Editar Markdown» en el clic derecho. Guarda en UTF-8 con los saltos de línea que tenía el archivo
- Uso del disco (Herramientas, o el clic derecho en una carpeta): sus carpetas y archivos de mayor a menor y un mapa de cuadros, uno por archivo, de área proporcional a su tamaño y de color según su tipo. Lo elegido en uno se marca en el otro, un doble clic en el mapa entra en una carpeta, y «Mostrar en el panel» lleva hasta él. Un doble clic en un archivo de la lista lo abre con su programa. Desde el mapa o la lista (también con su clic derecho) se envía a la papelera (Supr) o se elimina sin papelera (Mayús+Supr), y lo que queda se recalcula sin volver a analizar. No entra en otros discos montados dentro y cuenta una vez los enlaces duros
- Marcas de git en la lista: M modificado, A añadido, U sin seguimiento, R renombrado, C en conflicto; una carpeta con cambios dentro lleva un punto, y lo que git ignora se ve más tenue. Al pasar el ratón por una marca se dice qué significa. Se activan en Preferencias → Integración con Git
- Vistas de detalles, lista, iconos, mosaicos, miniaturas y tira de fotogramas
  - En detalles, todas las columnas se ensanchan arrastrando su borde, también el nombre, y los anchos se recuerdan. Mientras no se cambie a mano, el nombre ocupa el espacio libre; el clic derecho en la cabecera lo vuelve a ajustar al panel o ajusta cada columna a su contenido
  - Columnas de metadatos, en el submenú Metadatos del clic derecho en la cabecera o con `Set COLUMNS=…`: dimensiones, duración, fecha de captura, cámara, artista, álbum, título y tasa de bits. Se leen en segundo plano solo de las fotos, vídeos y canciones del equipo, y solo mientras se ven; se puede ordenar por cualquiera de ellas. Como las demás columnas, son parte del formato de la carpeta
  - En lista, cada columna mide lo que su nombre más largo, hasta un máximo (50 caracteres de serie, configurable en Preferencias → General, o sin límite). Un nombre más largo se recorta por el medio con «…» y se ve entero al pasar el ratón
  - El tamaño de las miniaturas se elige en Preferencias → General, de 64 a 256 píxeles
  - Zoom: Ctrl + rueda del ratón sobre el panel, o Ctrl++, Ctrl+- y Ctrl+0 (Ver → Ampliar, Reducir, Tamaño normal), agranda o encoge los iconos de la vista y las filas con ellos; la letra, solo si se marca en Preferencias → General → Vistas y miniaturas («agrandar también la letra»). Vale solo para la pestaña en que se hace, y cada vista tiene el suyo; se guarda con las pestañas en una sesión con nombre. En miniaturas cambia el tamaño de sus miniaturas. En el árbol de carpetas, Ctrl + rueda (o Ctrl++, Ctrl+- y Ctrl+0 con el foco en él) amplía ese árbol, y su tamaño se recuerda al cerrar el programa
  - Los vídeos muestran cuatro fotogramas repartidos a lo largo del vídeo y su duración, o uno solo, o su icono (Preferencias → General). Los saca FFmpeg, en segundo plano, alrededor de un segundo por vídeo, y se recuerdan mientras el programa está abierto
  - Las carpetas muestran dentro sus primeras imágenes, hasta cuatro (se puede desactivar)
- Imágenes y vídeos generados con IA: una marca P si llevan en sus metadatos el prompt y otra W si llevan el flujo (workflow), en todas las vistas: sobre la miniatura o el icono grande, y detrás del nombre en lista y detalles. Están ocultas de serie: se muestran y ocultan con el botón «Marcas de IA» de la barra (o en Ver), y en Preferencias → General se elige si se ven las dos o solo una. La descripción emergente y la tarjeta al pasar el ratón dicen con qué programa y qué modelo se generó, y el panel de metadatos muestra el programa, el prompt entero, el negativo, el modelo (en ComfyUI, el checkpoint que carga el nodo conectado a la entrada «model» del muestreador, pasando por los LoRA, que también se muestran), los pasos, la semilla y si lleva el flujo, con sus nodos. Se reconocen ComfyUI (PNG, WebP y vídeo), Automatic1111, Forge, Fooocus, SwarmUI, InvokeAI, NovelAI y Midjourney
- Carpetas desplegables dentro de la lista, carpetas siempre primero y, de serie, por tipo (se elige en Preferencias → Vistas y miniaturas; el orden por nombre es natural: «foto2» antes que «foto10»), filtro rápido, filtro de contenido por varios tipos a la vez y vista plana
- Cada carpeta recuerda su vista y su orden (se puede desactivar en Preferencias → General). Una carpeta sin nada recordado sigue la vista de la pestaña, y dos pestañas pueden mostrar la misma carpeta de forma distinta: se recuerda lo último que se eligió
- Estado por panel: selección y totales, bytes y medidor de disco
- Copiar, mover y eliminar en segundo plano, con progreso, cancelación, detección de colisiones y deshacer. Opcionalmente, cada copia se vuelve a leer del disco y se compara con el original (BLAKE2b): si no son iguales, se descarta y, al mover, el original se conserva (Preferencias → General, o «Copiar a destino y comprobar la copia» en el botón Copiar)
- Visor de imágenes en ventana propia, panel de metadatos, atributos y enlaces
- Convertir, girar y redimensionar imágenes; dividir y unir archivos; copiar solo lo más reciente
- Barras que se pueden mover: se arrastran por su asa a otra fila, a otro borde o junto a otra barra, y la posición se recuerda. También se pueden bloquear
- Tarjeta al dejar el ratón sobre un archivo: miniatura, dimensiones, duración, códecs, etiquetas y portada
- Doble clic en la barra de pestañas para abrir una nueva
- «Duplicar pestaña» (clic derecho en la pestaña) abre la copia justo a la derecha de la original; se puede desactivar en Preferencias → Pestañas, y entonces va al final
- La `x` de cada pestaña se pone roja al pasar el ratón
- Colores por carpeta: clic derecho en el panel, o en una carpeta de la lista, → Color de esta carpeta (o `Set FOLDERCOLOR=#46a758`). La pestaña lleva una raya de ese color y el panel una franja bajo su barra; el marco sigue diciendo cuál es el origen y cuál el destino. Además, su icono va teñido de ese color en la lista, el árbol y su pestaña (solo el de esa carpeta, no el de sus subcarpetas; se puede desactivar). De serie el color vale solo para esa carpeta; con «También sus subcarpetas» vale para todo lo que hay debajo, y manda la carpeta más cercana. Se revisan, cambian y quitan en Preferencias → Colores → Colores por carpeta, y viajan con la configuración (grupo Aspecto)
- Colores por tipo de archivo: el nombre de cada archivo del color de su tipo (imágenes, vídeo, audio, documentos, comprimidos, código) o de un patrón como `*.bak;README*`, con un color para cada tema. Se activan y se editan en Preferencias → Colores → Colores por tipo de archivo
- Etiquetas: clic derecho en los archivos → Etiquetas. Se ven junto al nombre con su icono (estrella, bandera, reloj…; o un punto de su color si no tiene) y en la columna «Etiquetas», y se filtran con el filtro de contenido (también junto con un tipo: «documentos con la etiqueta Revisado»). En Linux se guardan en el propio archivo (`user.xdg.tags`), así que viajan con él; en Windows, en una lista junto a la configuración. Se definen en Preferencias → Colores → Etiquetas
- Estilo propio de un archivo o carpeta: clic derecho → Estilo. Negrita, cursiva, subrayado, tachado o atenuado, con o sin color y con o sin un fondo detrás del nombre (combinaciones listas como «Negrita roja» o «Blanco sobre rojo», solo un color, o a medida). Los estilos a medida se pueden guardar con nombre desde «Personalizar…» o en Preferencias → Colores → Estilo por archivo, y salen los primeros en el menú. Manda sobre el color de la etiqueta y el del tipo; en detalles puede aplicarse a toda la fila (Preferencias → Colores → Estilo por archivo). Se guarda como las etiquetas, y el filtro de contenido tiene «Con estilo propio»
- Al dejar el ratón sobre una pestaña se ve su ruta y una miniatura de cómo está su panel (se desactiva en Preferencias → Pestañas → Opciones)
- Se selecciona pulsando el nombre; pulsar fuera quita la selección. Para volver a la fila completa: `Set FULLROWSELECT=Toggle` o el menú Ver
- Abrir con un clic, opcional (Preferencias → General): un clic abre el archivo o la carpeta, y al pasar el ratón su icono se convierte en un + que lo añade a la selección (− lo quita); en las miniaturas, el + va en su esquina. Ctrl, Mayús y el rectángulo de selección siguen funcionando igual. Con el visor o los metadatos abiertos, muestran el archivo bajo el ratón, salvo vídeos y audio, que empezarían a sonar; al salir vuelven a lo seleccionado
- Salir pide confirmación; se puede desactivar en Preferencias → General
- Barra de estado general abajo de la ventana: el archivo bajo el ratón o lo seleccionado en el panel activo, el espacio libre con su porcentaje y el tamaño del disco, y los avisos. También dice, del archivo bajo el ratón o del único seleccionado, su fecha y, de una imagen, sus dimensiones; de un vídeo, sus dimensiones y su duración; de un audio, su duración; si hay un filtro activo o se ven los ocultos, y el avance de las copias y movimientos en curso. Mientras se ve, el espacio libre va solo en ella, salvo en un panel con una carpeta de otro disco, que muestra el suyo (se elige en Preferencias → General: solo esos, todos o ninguno). Se quita en Preferencias → General; sin ella, los avisos van en la fila de estado del panel activo y el espacio libre en la de cada panel
- Los archivos se abren con la aplicación predeterminada del sistema; en Linux, con `xdg-open`, sin la ventana del escritorio que pregunta con qué aplicación abrirlos
- En Windows, la ruta empieza por «Este equipo», que muestra las unidades agrupadas por tipo (SSD, HDD, otras, extraíbles, ópticas y de red), con capacidad, espacio libre, barra de uso y sistema de archivos
- Árbol de carpetas con secciones: Inicio (Home en Linux), Favoritos y las unidades (el sistema de archivos en Linux). En Linux, además, Dispositivos, como en el panel de lugares del escritorio: los discos y particiones que se pueden abrir, sin las del arranque, la recuperación de Windows ni el intercambio. Los montados llevan una barra con lo ocupado, igual que «Sistema de archivos», y su descripción emergente dice el dispositivo, el sistema de archivos, dónde está montado, el tamaño, lo ocupado y lo libre; un clic en uno sin montar lo monta y lo abre. Se monta como lo hace el escritorio, con UDisks por D-Bus: si el sistema exige la contraseña, la pide él en su propia ventana. Su menú permite desmontarlo y quitar con seguridad un USB. Lo que se conecta o se monta desde otro programa aparece solo. Al desmontar o quitar un dispositivo, también desde otro programa, se cierran las pestañas que estaban dentro (la única de su panel pasa a la carpeta personal); en Windows, al quitar una unidad, sus pestañas van a «Este equipo» sin cerrarse
- Clic derecho sobre un nombre: menú de ese archivo o carpeta. Clic derecho en cualquier otro sitio: menú de la carpeta abierta, sin cambiar la selección. También con la tecla de menú o `Mayús+F10`
- Diseños y grupos de pestañas guardados, barra de favoritos, carpetas recientes y frecuentes, bloqueo de navegación y casillas de selección
- Papelera del sistema y portapapeles compatible con Explorer, Dolphin y Nautilus
- Arrastrar archivos y carpetas entre carpetas, paneles y el árbol: en la misma unidad mueve y a otra copia (Mayús obliga a mover y Ctrl a copiar). Arrastrar con el botón derecho pregunta qué hacer: copiar, mover, crear un acceso directo o las opciones de otros programas, como en cualquier explorador. Soltar una carpeta en la barra de pestañas la abre en una pestaña nueva
- Ventana de progreso al copiar o mover: elemento actual, total, tiempos, gráfica de velocidad, omitir, pausar y modo desatendido
- Renombrado en lote con vista previa: texto, comodines, regex, numeración `[#]`, mayúsculas y presets
- ZIP, TAR y variantes: se abren con el programa del sistema o, según las preferencias, se navegan como carpetas (solo lectura). Extracción, y creación de ZIP y, en Linux, también de TAR.GZ
- Buscar archivos por nombre, texto, tipo, fecha, hora y tamaño, en varias carpetas, subcarpetas y comprimidos, con exclusiones; el texto, también dentro de los documentos de Word, Excel, PowerPoint, OpenDocument y PDF; también en las carpetas de un servidor SFTP o FTP conectado: con el `find` y el `grep` del propio servidor si los tiene, o pidiendo cada carpeta; el texto, en ese caso, descargando los archivos si se pide. Mientras busca se ve en qué carpeta va. Tiene reglas avanzadas Y/O, plantillas e historial. Se muestra en una ventana aparte, en una o dos columnas, o abajo en la ventana principal, y los resultados se abren en una pestaña nueva, como una carpeta más
- Sincronizar dos carpetas y localizar duplicados
- Información al pasar el ratón por archivos y carpetas
- Los menús contextuales incluyen las opciones de otros programas instalados: en Windows, las del sistema; en Linux, las de los menús de servicio de KDE. Los menús se pueden ordenar y recortar en las preferencias
- «Abrir con» en el menú de un archivo: en Windows, el del sistema; en Linux, los programas instalados para ese tipo de archivo
- Tamaño de carpetas, hashes (MD5, SHA-1, SHA-256, SHA-512, BLAKE2b) y visor de imágenes y texto (las imágenes pueden abrirse en el visor interno o en la aplicación del sistema)
- Recorte en el visor de imágenes: se selecciona una parte con el ratón y se guarda como una imagen nueva
- Reproducción de vídeo y audio en el visor, con barra de posición, volumen y reproducción automática opcional
- Visor de vídeo en ventana propia: los mismos controles, fotograma a fotograma y guardar un fotograma como PNG (los vídeos pueden abrirse en él o en la aplicación del sistema, y «Abrir con» ofrece siempre la otra opción)
- Editor de audio en ventana propia (MP3, WAV, FLAC, OGG, Opus, M4A y los demás que lea Qt): la forma de onda con zoom, la carátula y las etiquetas, segmentos que se marcan arrastrando sobre la onda o con I y O y se repiten en bucle, velocidad y lista de reproducción. Los segmentos se exportan unidos o cada uno en su archivo, numerados como pistas, o se quitan del audio; «Dividir aquí» (S) corta un segmento en dos, y las pistas de una grabación larga se detectan por sus silencios. Siempre se guarda en un archivo nuevo, con las etiquetas y la carátula, recodificando o, para cortar más rápido y sin perder calidad, copiando tal cual. Convierte a MP3 (tasa fija o variable), M4A, OGG, Opus, FLAC y WAV (16 o 24 bits), con su frecuencia y sus canales, desde el editor o con el clic derecho en el panel (Audio → Convertir…, varios a la vez, como un trabajo más), y saca el audio de los vídeos. Efectos que no tocan el archivo hasta exportar, con deshacer y «Escuchar el resultado»: volumen, normalizar a −14, −16 o −23 LUFS, fundidos dibujados sobre la onda, velocidad sin cambiar el tono, quitar los silencios de los extremos, añadir silencio e invertir. Con la lista de reproducción, «Unir…» junta sus archivos, en su orden, en uno solo, aunque tengan distinto formato, frecuencia o canales. La forma de onda la calcula FFmpeg y se guarda en caché; sin él, el audio se oye igual. Como los vídeos, se abre en él o en la aplicación del sistema
- Visor de PDF en ventana propia (o la aplicación del sistema, a elegir en «Abrir los PDF con»): páginas seguidas, miniaturas que se ajustan al ancho de su panel y marcan la parte que se ve, zoom, ir a página, buscar mientras se escribe, y seleccionar texto arrastrando para copiarlo o, con la mano, mover la página. Permite firmar con la imagen de una firma («Mis firmas»), que se coloca, se mueve y se cambia de tamaño en una o en todas las páginas, y se guarda en una copia sin tocar el original. No es una firma electrónica con certificado
- Exportar e importar favoritos y configuración en archivos JSON
- Barras personalizables: en Preferencias, o con clic derecho en una barra → Personalizar…, se elige qué botones muestra cada una y en qué orden, también en la barra de estilos, que termina con un botón «Nuevo estilo…»
- Favoritos con ramas: botón en cada panel para añadir la carpeta (`Ctrl+D`), eligiendo nombre y rama, o abrir cualquier favorito. Se editan en Preferencias → Rutas frecuentes, donde también se configuran las carpetas recientes, el historial y los favoritos inteligentes, las carpetas más usadas según los puntos que da cada acción
- Panel de metadatos con su propio botón: los datos los lee [ExifTool](https://exiftool.org/), que hay que instalar aparte (12.24 o posterior) e indicar en Preferencias → General si no está en el PATH. Sin él, se ven solo los datos básicos del archivo
- Idiomas: español, inglés, francés, alemán, portugués de Brasil e italiano, y se pueden añadir más con un archivo, sin tocar el programa ([cómo traducirlo](docs/TRADUCIR.md)). Las traducciones al francés, alemán, portugués e italiano están hechas con IA y aún no las ha revisado nadie nativo: las correcciones son bienvenidas
- Los colores de los paneles se eligen entre varias combinaciones, o creando las tuyas, en Preferencias → General
- Barra de pestañas configurable: botón y doble clic de nueva pestaña, posición en cualquier lado, tamaños, menú `»` o varias filas, etiquetas y formas de cerrar

## Ejecutar desde el código

Requiere Python 3.12 o posterior.

Windows:

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -e .
.venv\Scripts\python -m directory_commander_tux_tux
```

Linux, instalación para el usuario actual con entrada en el menú de KDE o GNOME:

```bash
sh packaging/linux/install.sh
```

## Instaladores y versión portable

Los paquetes de cada versión se publican en la página de versiones del repositorio. Para generarlos uno mismo, quedan en `dist/`. No incluyen ExifTool. PyInstaller no compila de forma cruzada, así que cada uno se genera en su sistema:

```bash
python -m pip install -e ".[dev]"
```

```bash
python packaging/build.py all
```

| Sistema | Paquete | Qué hace falta | Cómo se usa |
|---|---|---|---|
| Windows | `…-windows-setup.exe` | [Inno Setup 6](https://jrsoftware.org/isinfo.php) | Instalador. No pide permisos de administrador y se desinstala desde Windows |
| Windows | `…-windows-portable.zip` | Nada más | Se descomprime en cualquier carpeta o memoria USB |
| Linux | `…_amd64.deb` | Nada más | `sudo apt install ./archivo.deb` |
| Linux | `…-x86_64.AppImage` | [appimagetool](https://github.com/AppImage/appimagetool) | Se le dan permisos de ejecución y se abre, sin instalar |
| Linux | `…-linux-portable.tar.gz` | Nada más | Se descomprime en cualquier carpeta |
| macOS (chip de Apple) | `…-macos-arm64.dmg` | macOS (`iconutil`, `hdiutil`) | Se abre y se arrastra la app a Aplicaciones. Aún en pruebas y sin firma de Apple: la primera vez hay que abrirla con clic derecho → Abrir (o en Ajustes del Sistema → Privacidad y seguridad → Abrir igualmente). No se actualiza sola: solo avisa |
| macOS (Intel) | `…-macos-x86_64.dmg` | macOS en un Mac Intel (`iconutil`, `hdiutil`) | Igual que el de chip de Apple: se abre y se arrastra la app a Aplicaciones. Aún en pruebas y sin firma de Apple: la primera vez hay que abrirla con clic derecho → Abrir (o en Ajustes del Sistema → Privacidad y seguridad → Abrir igualmente). No se actualiza sola: solo avisa |

También se pueden generar por partes con `exe`, `portable`, `installer` y `appimage`. Al subir una etiqueta `v*` a GitHub, el flujo `.github/workflows/release.yml` genera todos y los publica.

### Avisos de versiones nuevas

Los paquetes preguntan a GitHub por la última versión publicada al iniciar, como mucho una vez al día y en segundo plano; también se puede buscar a mano en Ayuda → Buscar actualizaciones…. Solo se consulta a GitHub, que ve la dirección IP; no se envía nada más. Si hay una más nueva, aparece un aviso en la esquina del menú; al pulsarlo se ven sus novedades y se puede descargar el paquete de la misma forma de instalación (instalador, portable, AppImage o `.deb`), omitir esa versión o dejarlo para luego. El paquete se guarda en Descargas (la AppImage, junto a la actual), el panel va a él y se comprueba con las sumas SHA-256 que se publican con cada versión; si no coincide, se borra. Después, según la instalación:

- **Instalador de Windows:** «Instalar ahora» cierra el programa y abre el instalador.
- **Portable:** se descomprime junto a la versión actual, que no se toca, y pregunta si copiar la carpeta `config` a la nueva y si abrirla y cerrar esta. La anterior la borras tú cuando veas que la nueva va bien.
- **AppImage y `.deb`:** dice cómo terminar; el `.deb` necesita `sudo apt install`, que el programa no ejecuta.

Desde el código no se consulta al iniciar. Se desactiva en Preferencias → General.

Para que llegue el aviso, cada versión necesita su `__version__` en `directory_commander_tux_tux/__init__.py` y su etiqueta `v*` con el mismo número; el flujo comprueba que coincidan y publica `SHA256SUMS.txt` junto a los paquetes.

### Versión portable

La versión portable guarda su configuración en la carpeta `config`, junto al programa, y no deja nada en la configuración del usuario. Lo que la activa es el archivo `portable.txt` que lleva dentro: si se borra, usa la del usuario. No puede ser el administrador de archivos del sistema, porque se puede mover de sitio.

## Audio y vídeo

Los datos de MP4, MOV, M4A, MKV, WebM, AVI, MP3, FLAC y WAV se leen sin ninguna dependencia. Para ver fotogramas de los vídeos (en la tarjeta y en las miniaturas) y leer otros formatos, como OGG, hace falta FFmpeg: se busca en el `PATH` o en la carpeta indicada en Ajustes → Preferencias. Sin FFmpeg, los vídeos muestran sus datos con un icono en lugar del fotograma.

## Favoritos y configuración en JSON

Los favoritos se exportan e importan desde el menú Favoritos; al importar se añaden sin duplicar.

La configuración, desde el menú Ajustes. Al exportar se marcan los grupos que se quieren llevar, y se propone un nombre de archivo con la fecha y la hora (`configuracion_2026-11-04_09-05.json`), que se puede cambiar; al importar, cuáles de los que trae el archivo se aplican. Lo marcado sustituye a lo que había y se aplica al momento. Los grupos son aspecto (también el ancho de la terminal general), barras, menús contextuales, favoritos, recientes, comportamiento, visor y reproductor, diseños con grupos de pestañas, sesiones y los ajustes de las pestañas, búsqueda, renombrar, integración Git y SSH/SFTP.

- **SSH/SFTP**: los perfiles y, si se marcan, las claves de sus servidores en `~/.ssh/known_hosts` y las contraseñas guardadas. Las contraseñas van cifradas con una clave (scrypt y AES-256-GCM), que se pide al importar, o en texto plano, con un aviso. Al importarlas se guardan en el llavero del sistema. De las claves de los servidores se añaden las que falten; si ya hay otra para ese servidor, se deja la que había.
- **Entre equipos y sistemas**: el archivo guarda el sistema y la carpeta personal de origen. Al importar, las rutas dentro de esa carpeta (favoritos, sesiones, diseños, la clave de un perfil…) pasan a la carpeta personal de este equipo, también de Windows a Linux y al revés.

No viajan nunca la sesión abierta, las carpetas recientes, las visitas que cuentan los favoritos inteligentes, el tamaño y la posición de las ventanas ni el administrador de archivos predeterminado: son de cada equipo. Tampoco los programas (el intérprete y la orden de la terminal, las carpetas de FFmpeg y ExifTool, el programa git y sus órdenes y el comparador): se ejecutarían en el otro equipo, y sus rutas dependen de cada sistema.

```json
{
  "format": "directory-commander-tux-tux-favorites",
  "version": 1,
  "favorites": [{ "label": "Fotos", "path": "/home/ana/Fotos" }]
}
```

Los botones de una barra pueden ejecutar programas con `Run`: importa solo configuraciones de confianza.

## Comandos

Cada botón, menú y atajo ejecuta un comando de texto, que también se puede escribir en la línea de comandos
(`Ctrl+Shift+P`). La barra de herramientas se define en `toolbar` dentro de `config.json`
(`%APPDATA%\DirectoryCommanderTuxTux` o `~/.config/directory-commander-tux-tux`).

```text
Go UP | BACK | FORWARD | ROOT | HOME | REFRESH | TABNEW | TABCLOSE | SWAP | DEST | /desktop | /downloads | "ruta"
Go NEWTAB[=nofocus] FROMSEL | DRIVEBUTTONS | TABGROUPSAVE | TABGROUPLIST
Copy [MOVE] [HERE] [TO="ruta"] [AS] [DUPLICATE] [MAKELINK=softlink|hardlink] [CREATEFOLDER="nombre"]
Copy UPDATEALL | UPDATEEXISTING | ADDTOARCHIVE | ARCHIVE=single | EXTRACT
Delete [NORECYCLE] [QUIET]        Undo [REDO]
CreateFolder [NAME="{date|yyyy-MM-dd} {time|HH-mm-ss}"] [ZIP]      CreateFile [NAME="nombre"]
FileType NEW=.txt | NEWMENU | CONTEXTMENU
Rename [ADVANCED] [PRESET=nombre|!list]
Select ALL | NONE | INVERT | RESELECT | SIMILAR | PATTERN=*.jpg | TOCHECKS | FROMCHECKS
Select SOURCETODEST=in|notin[,noext] [DESELECTNOMATCH]      Select DESTTOSOURCE=in|notin
Set DUAL=Off|Vertical|Horizontal|Toggle  STYLE="Vertical doble panel"  CONTENTTYPE=images  DARKMODE=Toggle
Set VIEW=Details|List|SmallIcons|LargeIcons|Tiles|Thumbnails|FilmStrip  VIEW=Cycle,List,Details
Set SORTBY=name|size|type|modified|attr|sortlist  SORTREVERSE=On|Off  FRIENDLYDATES=off|today|normal
Set FLATVIEW=Toggle  HIDDEN=Toggle  TREEHIDDEN=Toggle  TREE=Toggle  PANETREE=Toggle  TERMINALPANE=On|Off  PANEFRAMES=Toggle  VIEWPANE=Toggle  METAPANE=Toggle  TERMINAL=Toggle  GENERALTERMINAL=Toggle  CMDLINE=Toggle  FILTER=Show
Set SFTP=Menu|Off|"nombre del perfil"
Set SHARE=Folder|Selected|Off|List|Toggle|"nombre del perfil"
Set FOLDERCOLOR=#rrggbb|Off|Menu
Set NAVLOCK=Toggle  CHECKBOXMODE=Toggle  EXPANDABLEFOLDERS=Toggle  GRIDLINESH=Toggle  STATUSBAR=Toggle  STATE=Source|Dest
Set DELRECYCLEBIN=Toggle  DELRECYCLECONFIRM=Toggle  UTILITY=Find|Sync|Dupe|Jobs|Log|Off[,Toggle]
Set LOCKBARS=Toggle  HOVERINFO=Toggle
Image CONVERT[=png] [ROTATE=90] [WIDTH=n] [HEIGHT=n] [PRESERVEASPECTRATIO] [HERE] [REPLACE] [PRESERVEDATE] [ADDSUFFIX]
Show [SLIDESHOW] [FULLSCREEN]     SetAttr [MODIFIED=now]         Split      Join      Find      Play
Print FOLDER [TO=clip]            Recent [CLEAR]                 Close [PROGRAM=confirm]
Prefs [LAYOUTSAVE] [LAYOUTLIST] [LAYOUTEDIT] [EXPORT] [IMPORT] [SFTP]
Toolbar NAME="Favorites Bar" TOGGLE | LIST | RESETDEFAULTS
Clipboard COPY | CUT | PASTE | COPYNAMES[=nopaths]
GetSizes [HASH=sha256]            Archive        Extract        Properties
Compare FILES
Favorites ADD | IMPORT | EXPORT | MENU | EDIT | SMART                     CLI DOSPROMPT
Run programa --opcion {filepath} {allfilepath} {sourcepath} {destpath}
https://direccion/que/abrir
```

Una instrucción con un argumento que no se entiende no se ejecuta: `Copy SENDMAIL` se rechaza en lugar de
comportarse como un `Copy` normal.

Un botón puede tener varias líneas. `@keydown:none`, `@keydown:shift` y similares eligen qué bloque se ejecuta según las teclas pulsadas, y `@confirm:pregunta` pide confirmación.

`Run` no usa un shell: los marcadores se sustituyen después de separar los argumentos, de modo que
un nombre de archivo nunca se interpreta como parte del comando.

## Atajos principales

| Atajo | Acción | Atajo | Acción |
| --- | --- | --- | --- |
| `F2` / `Ctrl+F2` | Renombrar / avanzado | `F6` / `Mayús+F6` | Copiar / mover a destino |
| `F3` | Visor | `F7` | Nueva carpeta |
| `F4` / `Ctrl+L` | Escribir ruta | `F5` / `Ctrl+R` | Actualizar |
| `Supr` / `Mayús+Supr` | Papelera / definitivo | `Ctrl+Z` / `Ctrl+Y` | Deshacer / rehacer |
| `Ctrl+F` | Filtrar | `Ctrl+Shift+F` | Buscar archivos |
| `Ctrl+S` | Seleccionar por patrón | `Ctrl+D` | Añadir a favoritos |
| `Ctrl+T` / `Ctrl+W` | Abrir / cerrar pestaña | `Ctrl+1` a `Ctrl+6` | Cambiar de vista |
| `Alt+←` / `Alt+→` / `Alt+↑` | Atrás / adelante / subir | `Retroceso` | Subir |
| `→` / `←` en una carpeta | Desplegar / plegar | `Ctrl+Alt+T` | Terminal en otra ventana |
| `Ctrl+Shift+O` | Terminal del panel | `Ctrl+Shift+G` | Terminal general |

En el visor de imágenes: `←` `→` cambian de imagen, `+` `-` zoom, `0` ajustar, `1` tamaño real, `F` pantalla completa, `S` presentación y `Esc` cerrar.

## Licencia

[MIT](LICENSE). El programa usa Qt for Python y, para reproducir vídeo y audio, FFmpeg, cada uno con su propia licencia (LGPL). Los paquetes llevan estas y otras bibliotecas de terceros: la lista está en [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). [ExifTool](https://exiftool.org/) no forma parte del programa: se instala aparte, con su propia licencia.

## Desarrollo

```bash
python -m pytest tests -q
```

La prueba de la papelera real se omite por defecto, porque deja un archivo en ella. Para ejecutarla, define `DETUX_REAL_TRASH=1`.

`directory_commander_tux_tux/core` no depende de Qt. `directory_commander_tux_tux/ui` contiene la interfaz.
