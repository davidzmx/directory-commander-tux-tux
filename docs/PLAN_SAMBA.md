# Plan: compartir una carpeta con Samba (SMB)

**Estado:** plan, sin empezar; decidido lo que faltaba (ver al final), aplazado. Es el plan 3 de `PLANES_COMPARTIR.md`, más detallado.

## Qué es y en qué se distingue de lo que ya hay

Con SFTP, FTP y WebDAV el programa es el servidor: se comparte mientras está abierto y se deja de compartir al cerrarlo. Con Samba el
servidor es **del sistema** (`smbd` en Linux, el servicio «Servidor» en Windows): el programa solo le pide que comparta una carpeta, y esa
carpeta **sigue compartida aunque se cierre el programa o se reinicie el equipo**, hasta que se deje de compartir.

Es lo que usan las «carpetas compartidas» de Windows: se ven en «Red» del Explorador, en Dolphin (`smb://`), en el Finder y en casi
cualquier tele, reproductor o app de archivos del móvil.

El programa no puede ser su propio servidor SMB de forma fiable: SMB escucha en el puerto 445, que exige administrador, y Windows solo
sabe conectarse a ese puerto. Los servidores SMB en Python (impacket) son herramientas de pruebas de seguridad, incompletas.

## Lo que no hace

- **No ejecuta `sudo` ni pide la contraseña de administrador por su cuenta.** Lo que haya que preparar como administrador se explica y se
  da la orden con un botón para copiarla. En Windows, crear un recurso compartido sí necesita el aviso de Control de cuentas: lo lanza el
  sistema y lo acepta o no la persona.
- **No guarda ninguna contraseña.** Los usuarios y contraseñas son los de Samba (Linux) o las cuentas de Windows.
- **No ve quién está conectado.** `smbstatus` (Linux) y `Get-SmbSession` (Windows) necesitan administrador. El panel dice que está
  compartida, no quién la usa.
- **macOS, fuera.** Compartir por SMB en macOS se hace en Ajustes del Sistema › Compartir, y por órdenes (`sharing -a`) necesita
  administrador. En macOS solo se ofrecería abrir esos ajustes.

## Cómo se usa

1. Clic derecho en una carpeta (o en el menú del panel o de la pestaña): «Compartir esta carpeta en la red…» → «Con Samba (permanente)…».
2. El programa comprueba si el sistema está listo. Si falta algo, el diálogo dice qué y da las órdenes para copiarlas, y no deja seguir.
3. Si está listo, se elige:
   - el nombre del recurso: de serie, el de la carpeta, ajustado a lo que admite SMB;
   - un comentario, opcional;
   - solo lectura (de serie) o lectura y escritura;
   - si se permite entrar como invitado, sin contraseña (solo en Linux, y solo si el sistema lo admite): más adelante, ver «Decidido».
4. El diálogo enseña cómo conectarse: `\\equipo\recurso` en Windows, `smb://equipo/recurso` en Dolphin y el Finder.
5. La carpeta lleva el emblema de compartida en su pestaña y en la lista, y aparece en el panel «Carpetas compartidas» con «Samba
   (permanente)», junto a las de SFTP, FTP y WebDAV. Desde ahí, desde el clic derecho o desde el menú de la pestaña se deja de compartir.

## Linux: «usershares»

Es lo mismo que usan la pestaña «Compartir» de Dolphin y la de Nautilus: un usuario sin privilegios comparte con `net usershare`.

### Preparar el sistema (una vez, como administrador)

1. Instalar Samba: `sudo apt install samba` (crea la carpeta de usershares y el grupo `sambashare`).
2. Entrar en el grupo: `sudo usermod -aG sambashare $USER`, y volver a iniciar sesión.
3. Una contraseña de Samba, distinta de la de Linux: `sudo smbpasswd -a $USER`. Sin ella solo se puede compartir como invitado.
4. Para que Windows vea el equipo solo en «Red»: `sudo apt install wsdd` (Debian 12 lo trae). macOS y Linux lo ven con Avahi.
5. Si hay cortafuegos: `sudo ufw allow samba` o `sudo firewall-cmd --add-service=samba`.

### Qué se comprueba (sin administrador)

| Comprobación | Cómo | Si falla |
| --- | --- | --- |
| Samba instalado | `net` y `testparm` en el PATH, y `smbd` en marcha (`systemctl is-active smbd`) | Orden 1 |
| Usershares activados | `testparm -s --parameter-name="usershare max shares"` mayor que 0, y la carpeta `usershare path` existe | Explicar el ajuste de `smb.conf` |
| Permiso para crearlos | escribir en `usershare path` (en la práctica, pertenecer a `sambashare`: `os.getgroups()`) | Orden 2 |
| Solo carpetas propias | `usershare owner only` (sí, de serie): la carpeta debe ser del usuario | Avisar antes de intentarlo |
| Invitados | `usershare allow guests` | Ocultar la casilla de invitado |
| Contraseña de Samba | no se puede saber sin administrador (`pdbedit` lo necesita) | Recordarlo siempre, con la orden 3 |
| Que se vea en la red | `wsdd` instalado o en marcha | Orden 4, como aviso, no bloquea |
| Cortafuegos | lo que ya hace `firewall_hint` para el resto, con el servicio `samba` | Orden 5, como aviso |

### Las órdenes

- Crear: `net usershare add NOMBRE RUTA "COMENTARIO" Everyone:R guest_ok=n` (con escritura, `Everyone:F`; con invitado, `guest_ok=y`).
  Se lanza con una lista de argumentos, nunca por el intérprete: ni comillas ni sustituciones.
- Listar: `net usershare info --long`, en formato INI: `[nombre]`, `path=`, `comment=`, `usershare_acl=`, `guest_ok=`.
- Quitar: `net usershare delete NOMBRE`.
- Los errores de `net` salen en texto (por ejemplo, que la carpeta no es del usuario, o que los usershares están desactivados): se
  muestran tal cual, con una explicación cuando se reconocen.

### Permisos de la carpeta

Samba entra en la carpeta como el usuario que se conecta: con la contraseña de Samba del propio usuario, como él; como invitado, como
`nobody`. En Debian 12 la carpeta personal es `0700`, así que **un invitado no llega a nada dentro de ella**. El diálogo lo comprueba (que
`nobody` pueda atravesar cada carpeta de la ruta y leer la compartida) y lo avisa antes de compartir; no cambia permisos por su cuenta.

## Windows

- **Listar:** `Get-SmbShare` funciona sin administrador (comprobado aquí). Se leen nombre y ruta, sin los especiales (`C$`, `ADMIN$`,
  `IPC$`), para el emblema y el panel.
- **Crear y quitar:** `New-SmbShare -Name … -Path … -ReadAccess|-FullAccess <Todos>` y `Remove-SmbShare -Force` necesitan
  administrador. Se lanzan con `Start-Process powershell -Verb RunAs`: sale el aviso del Control de cuentas. El resultado se recoge en un
  archivo temporal, porque el proceso elevado no devuelve su salida.
- **«Todos»** se pone por su SID (`S-1-1-0`) traducido al nombre del sistema: en un Windows en español no se llama `Everyone`.
- **Usuarios:** las cuentas de Windows. El invitado viene desactivado en las versiones actuales: no se ofrece.
- **Permisos NTFS:** además de los del recurso, la carpeta debe dejar leer (o escribir) a quien entre. El diálogo avisa si los del
  recurso piden escritura y la carpeta no la da a «Usuarios autenticados»; no los cambia.
- **Red pública:** con el perfil de red «Público», Windows bloquea el uso compartido de archivos (este equipo lo tiene así). Se lee con
  `Get-NetConnectionProfile` y se avisa de cambiarlo a «Privado» en la configuración de Windows; el programa no lo cambia.
- **Alternativa más simple, si se prefiere:** no crear nada y abrir la pestaña «Compartir» de las propiedades de la carpeta, que es del
  sistema. Entonces el programa solo leería los recursos (emblema y panel).

## Estructura

### `core/smb_shares.py` (sin Qt)

- `SmbShare(name, path, comment, writable, guest)`.
- `status() -> SmbStatus`: lo que falta para poder compartir, como una lista de avisos con su orden (si la hay), y si bloquean.
- `list_shares() -> list[SmbShare]`, `add(share)`, `remove(name)`.
- `valid_name(name)` y `suggest_name(folder, taken)`: hasta 80 caracteres, sin `\/[]:|<>+=;,*?"%`, sin espacios al final, sin repetir
  uno existente (sin distinguir mayúsculas).
- Dos implementaciones: `_Linux` (`net`, `testparm`) y `_Windows` (PowerShell); en macOS, ninguna.
- Toda orden con lista de argumentos, tiempo máximo y salida en UTF-8; nada pasa por un intérprete.

### Interfaz (`ui/smb_share.py` y lo que ya hay)

- **Diálogo «Compartir con Samba»:** comprobaciones arriba (con botón «Copiar» en cada orden y «Volver a comprobar»), y debajo nombre,
  comentario y escritura (el invitado, más adelante). «Compartir» solo se activa sin avisos que bloqueen.
- **Menú «Compartir esta carpeta en la red…»:** con Samba disponible (Linux con `net`, o Windows), una opción más,
  «Con Samba (permanente)…», separada de SFTP, FTP y WebDAV.
- **Panel «Carpetas compartidas»:** las de Samba con su nombre de recurso, las direcciones para conectarse, «Permanente: sigue compartida
  al cerrar el programa» y el botón de dejar de compartir. Sin lista de conectados (ver «Lo que no hace»).
- **Emblema:** el mismo icono que ya llevan las pestañas de carpetas compartidas; también en el árbol de carpetas, porque estas duran.
- **Dejar de compartir:** el clic derecho de la carpeta y el menú de la pestaña ya lo ofrecen para las otras: se amplía a Samba
  (`stop_sharing` decide si es de SFTP/FTP/WebDAV o de Samba). En Windows pide el Control de cuentas.
- **Al cerrar el programa:** no pregunta por las de Samba ni las detiene; lo dice una vez, al compartir.
- **Mantener la lista al día:** se vuelve a leer al abrir el panel, al compartir o dejar de compartir y, en Linux, cuando cambia la
  carpeta `usershare path` (`QFileSystemWatcher`). Así se ven también las compartidas desde Dolphin u otro programa.
- **Comando:** `Set SHARE=Samba` (comparte la carpeta del panel activo con el diálogo) y `Set SHARE=Off`, que ya existe, también para Samba.

## Fases

1. **`core/smb_shares.py` en Linux:** comprobaciones, listar, crear y quitar, nombres válidos. Pruebas con un `net` y un `testparm` falsos
   (scripts de Python puestos en el PATH de la prueba que guardan los recursos en un JSON): nunca se toca el sistema real.
2. **Diálogo y menú en Linux,** con los avisos y las órdenes para copiar.
3. **Panel, emblema y dejar de compartir;** relectura al cambiar la carpeta de usershares.
4. **Windows:** listar con `Get-SmbShare`, crear y quitar con elevación, aviso de red pública. Pruebas con PowerShell simulado (se
   comprueban las órdenes que se lanzarían, sin elevar de verdad).
5. **Traducciones, `docs/ESTADO.md`, y la página de comandos.**
6. **A mano:** en Linux con Samba instalado (preparar con las órdenes, compartir, entrar desde Windows y desde el móvil, dejar de
   compartir; también una carpeta compartida desde Dolphin). En Windows, aceptar el Control de cuentas y entrar desde otro equipo.

## Decidido

1. **Windows:** el programa crea y quita el recurso, con el aviso del Control de cuentas (`Start-Process powershell -Verb RunAs`). Si
   no se puede, el diálogo ofrece abrir la pestaña «Compartir» de las propiedades de la carpeta.
2. **Invitado en Linux:** fuera para empezar; solo con usuario y contraseña de Samba. Se puede añadir después, con el aviso de los permisos.
3. **macOS:** solo se ofrece abrir Ajustes del Sistema › Compartir.
