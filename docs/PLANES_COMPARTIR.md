# Compartir una carpeta en la red

Tres planes para que otro equipo o el móvil vean una carpeta de este equipo. El plan 1 (base común, SFTP y FTP) está implementado, salvo FTPS (ver «Lo que quedó fuera»). El plan 2 (WebDAV) está implementado con un servidor propio, sin dependencias (ver «Cómo quedó»). El plan 3 está por hacer.

Orden recomendado:
1. **Base común + SFTP y FTP.** SFTP no añade dependencias; FTP usa `pyftpdlib`.
2. **WebDAV.** Con un solo servidor da una página para el navegador del móvil, sin apps, y una carpeta montable en Dolphin, macOS y Windows.
3. **Samba.** Para que una carpeta quede compartida siempre, aunque el programa no esté abierto.

Ninguno de los tres está pensado para internet. Para entrar desde fuera de casa, lo seguro es una VPN (Tailscale, WireGuard), con la que el servidor sigue siendo local.

---

## Plan 1 — Compartir por SFTP o FTP

### Cómo se usa

1. Clic derecho en una carpeta, o en el menú del panel: «Compartir esta carpeta en la red…».
2. En el diálogo se elige:
   - el protocolo: SFTP o FTP;
   - el puerto: 2222 o 2121, y si está ocupado, el siguiente libre;
   - el usuario y la contraseña: se genera una al azar, que se puede ver y copiar;
   - si es de solo lectura (lo normal) o se puede escribir.
3. El diálogo muestra la dirección de cada red del equipo (por ejemplo `sftp://usuario@192.168.0.10:2222`), un código QR y, en SFTP, la huella del servidor.
4. Mientras se comparte, la pestaña lleva un icono. En la lista «Carpetas compartidas» se ve quién está conectado y qué está transfiriendo, con botones para echar a alguien y para dejar de compartir.
5. Al cerrar el programa se pregunta si hay alguien conectado y luego se detiene todo. No queda nada en marcha en el sistema.

### Fases

1. **Base común** (`core/share_server.py`), que también usaría WebDAV:
   - Arranca y detiene el servidor en un hilo y avisa a Qt cuando alguien se conecta, transfiere o se va.
   - **Encierro en la carpeta:** cada ruta se resuelve con `realpath` y se rechaza si sale de la carpeta, ya sea con `..` o con un enlace simbólico que apunte fuera.
   - **Solo red local:** se rechazan las direcciones que no sean privadas (`ipaddress.is_private`).
   - **Contra adivinar contraseñas:** la contraseña se compara con `secrets.compare_digest`. Cada fallo añade una espera, y tras 5 fallos se bloquea esa dirección un rato.
   - Hay un máximo de conexiones a la vez.
2. **SFTP:**
   - Con paramiko, que el programa ya usa. Solo se acepta el subsistema SFTP: no hay terminal ni ejecución de órdenes.
   - La clave Ed25519 propia se guarda en la configuración con permisos 0600.
3. **FTP:**
   - Con `pyftpdlib`: permisos `elr` en solo lectura y `elradfmwMT` con escritura, y un rango de puertos pasivos.
   - FTP anónimo solo en solo lectura.
   - FTPS con un certificado hecho por el programa, si `pyftpdlib` lo permite sin dependencias nuevas.
4. **Código QR.**
5. **Interfaz:** el diálogo, el indicador, la lista de compartidas, una clave para el clic derecho, un botón para la barra, el comando `Share` y las traducciones.
6. **Cortafuegos:** en Linux, se detecta ufw o firewalld y se muestra la orden para abrir el puerto; el programa no la ejecuta. En Windows, el sistema pregunta la primera vez.
7. **Paquetes:** `pyftpdlib` en las dependencias, el `.deb`, el portable, la AppImage y el instalador de Windows.
8. **Pruebas:** servidores en 127.0.0.1 con los clientes FTP y SFTP del programa; solo lectura, escape con `../` y con enlaces, contraseña incorrecta, dirección pública rechazada y «Dejar de compartir». A mano: desde el móvil y desde Dolphin.

### Lo que quedó fuera

- **FTPS:** `pyftpdlib` lo hace con pyOpenSSL, que sería otra dependencia.
- **Código QR:** al principio solo salía con la biblioteca `segno` instalada; ahora es una dependencia del programa, y sale siempre.
- **El comando** es `Set SHARE=Folder|Selected|Off|List`, en lugar de uno nuevo llamado `Share`.

---

## Plan 2 — WebDAV

### Cómo funciona

WebDAV es HTTP con órdenes de más:

| Orden | Para qué sirve |
| --- | --- |
| `PROPFIND` | listar |
| `GET` | descargar |
| `PUT` | subir |
| `DELETE` | borrar |
| `MKCOL` | crear carpeta |
| `COPY` y `MOVE` | copiar y mover |
| `LOCK` y `UNLOCK` | bloquear un archivo mientras se edita |

Como es HTTP, un solo servidor sirve para dos cosas:
- En el navegador del móvil o la tele se ve una página con la lista de archivos para descargarlos, sin instalar nada.
- Se puede montar como carpeta: en Dolphin (`webdav://192.168.0.10:8080/`), en el Finder de macOS («Conectarse al servidor»), en Windows Explorer («Conectar a unidad de red») y en Android con un explorador de archivos que admita WebDAV. La app Archivos del iPhone no monta WebDAV; hace falta otra app.

Los archivos se abren y se guardan directamente en el servidor, sin descargar ni volver a subir.

Peculiaridades de Windows:
- Explorer no acepta contraseña en texto plano (Basic) por HTTP. Hay que usar autenticación Digest, o HTTPS con un certificado en el que Windows confíe.
- De serie, Windows no deja bajar archivos de más de unos 50 MB por WebDAV. Es un ajuste del registro del propio Windows, y el programa lo avisaría.

### Fases

1. Dependencias nuevas, ambas en Python puro: WsgiDAV (el servidor WebDAV) y cheroot (el servidor HTTP que usa WsgiDAV).
2. Usa la base común del plan 1: encierro en la carpeta, red local, bloqueo tras fallos, avisos a Qt y la lista de compartidas.
3. Configuración de WsgiDAV: `FilesystemProvider(carpeta, readonly=...)`, usuario con Digest, página para el navegador, bloqueos y propiedades en memoria, y opción de ocultar los archivos ocultos.
4. HTTPS opcional, con un certificado propio generado con `cryptography`, que ya viene con paramiko. Se muestra la huella del certificado.
5. En el diálogo de compartir, WebDAV es un protocolo más, con puerto 8080. El QR lleva a la página del navegador.
6. Pruebas con `http.client`: `PROPFIND`, `GET`, `PUT` rechazado en solo lectura, autenticación, escape con `..` y con enlaces, y `LOCK`. A mano: Dolphin, el navegador del móvil y Windows.
7. Para después: que el programa también pueda abrir un servidor WebDAV en un panel, como hace con SFTP y FTP.

### Cómo quedó

- **Sin WsgiDAV.** Con sus dependencias eran siete paquetes (dos con partes compiladas). El servidor es propio, `core/share_webdav.py`, sobre `http.server` de la biblioteca estándar.
- Órdenes: OPTIONS, GET y HEAD (con rangos), PROPFIND (profundidad 0 o 1; la infinita se rechaza como dice la norma), PROPPATCH (aplica la fecha de modificación que manda Windows), PUT (también en trozos), DELETE, MKCOL, COPY, MOVE, LOCK y UNLOCK.
- Bloqueos: se conceden siempre y no se imponen; se recuerdan para poder refrescarlos.
- Autenticación: solo Digest (MD5, qop=auth), con nonces firmados que caducan a los cinco minutos; uno viejo se renueva sin contar como fallo. Sin HTTPS de momento.
- Anónimo: solo para leer, como en FTP; escribir sigue pidiendo la contraseña.
- Conectados: cada dirección que ha pedido algo en los últimos dos minutos. Echar a alguien cierra sus conexiones y bloquea su dirección cinco minutos.
- Los archivos ocultos se ven de serie; desde el diálogo se pueden quitar de las listas (también en SFTP y FTP).
- Abrir un servidor WebDAV en un panel está hecho: `core/webdav.py`, con `webdav://` y `webdavs://`.
- Falta: HTTPS en el servidor del programa, y probarlo con el Explorador de Windows, Dolphin, el Finder y un móvil.


---

## Plan 3 — Samba

Plan detallado, con lo comprobado y lo que falta decidir: `PLAN_SAMBA.md`.

### Cómo funciona

SMB es lo que usan las «carpetas compartidas» de Windows. El servidor lo pone el sistema (`smbd` en Linux, el servicio «Servidor» en Windows) y escucha en el puerto 445, que exige administrador. Windows solo sabe conectarse a ese puerto. Por eso el programa no puede ser su propio servidor SMB de forma fiable: los servidores SMB en Python (impacket) son herramientas de pruebas de seguridad, incompletas.

Lo que sí puede hacer es pedir al sistema que comparta la carpeta:

- **Linux, con «usershares»:**
  - `net usershare add NOMBRE RUTA COMENTARIO PERMISOS guest_ok=n` comparte una carpeta sin ser root. Es lo mismo que usa la pestaña «Compartir» de Dolphin.
  - Hay que preparar el sistema una sola vez, como administrador:
    - instalar el servidor: `sudo apt install samba`, que crea la carpeta de usershares y el grupo `sambashare`;
    - meter al usuario en ese grupo: `sudo usermod -aG sambashare $USER`, y volver a iniciar sesión;
    - darle una contraseña de Samba, distinta de la de Linux: `sudo smbpasswd -a $USER`. Sin ella, solo se puede compartir con acceso de invitado.
  - Es permanente: el recurso sigue compartido aunque se cierre el programa o se reinicie, al contrario que los planes 1 y 2.
  - Para que Windows lo vea solo en la red hace falta `wsdd`; macOS y Linux lo ven con Avahi.
- **Windows:**
  - Compartir con `New-SmbShare` pide elevación de administrador: aparece el aviso del Control de cuentas.
  - Los usuarios son las cuentas de Windows. El acceso de invitado viene desactivado en las versiones actuales.
  - Lo más sencillo es abrir la pestaña «Compartir» de las propiedades de la carpeta, que ya es del sistema.

### Fases

1. **`core/smb_shares.py`:**
   - Detectar en Linux si está `smbd`, la ruta de usershares (`testparm -s --parameter-name="usershare path"`), si el usuario pertenece al grupo y si ya tiene contraseña de Samba.
   - Listar los recursos con `net usershare info --long`, y añadirlos y quitarlos.
   - En Windows, lo mismo con `Get-SmbShare`, `New-SmbShare` y `Remove-SmbShare`, elevando con «runas».
2. **Diálogo «Compartir con Samba…»:** el nombre del recurso, validado, y un comentario; solo lectura o lectura y escritura; si se permite invitado. Si falta preparar algo, explica qué y muestra las órdenes con un botón para copiarlas. El programa no ejecuta `sudo` por su cuenta.
3. **Indicador:** un emblema en las carpetas compartidas, «Dejar de compartir» en el clic derecho, y las compartidas de Samba también en la lista «Carpetas compartidas».
4. **Avisos:** el cortafuegos (puerto 445), que la carpeta debe tener permisos de lectura para el usuario, y que el recurso sigue compartido al cerrar el programa.
5. **Pruebas:** con un `net` y un `testparm` falsos puestos en el `PATH` de la prueba, para no tocar nunca el sistema real; el análisis de sus salidas; en Windows, las órdenes simuladas. La verificación real necesita instalar Samba con `sudo`.
