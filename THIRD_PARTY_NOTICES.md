# Componentes de terceros

El código de este repositorio se publica bajo la licencia MIT (archivo `LICENSE`). El repositorio no incluye el código ni los binarios de los componentes siguientes, pero los instaladores y las versiones portables sí llevan sus bibliotecas, sin modificar.

| Componente | Licencia | Dónde está su código |
|---|---|---|
| [Qt](https://www.qt.io/) y [PySide6 / Shiboken6](https://doc.qt.io/qtforpython/) | LGPL-3.0 (también GPL-2.0 o GPL-3.0) | https://code.qt.io/ |
| [FFmpeg](https://ffmpeg.org/), incluido con Qt Multimedia | LGPL | https://ffmpeg.org/download.html |
| [Python](https://www.python.org/) | PSF-2.0 | https://github.com/python/cpython |
| [Pygments](https://pygments.org/), para colorear el código | BSD-2-Clause | https://github.com/pygments/pygments |
| [Paramiko](https://www.paramiko.org/), para los paneles remotos por SFTP | LGPL-2.1 | https://github.com/paramiko/paramiko |
| [cryptography](https://cryptography.io/), que usa Paramiko | Apache-2.0 o BSD-3-Clause | https://github.com/pyca/cryptography |
| [bcrypt](https://github.com/pyca/bcrypt) y [PyNaCl](https://github.com/pyca/pynacl), que usa Paramiko | Apache-2.0 | https://github.com/pyca |
| [libsodium](https://libsodium.org/), incluido con PyNaCl | ISC | https://github.com/jedisct1/libsodium |
| [Invoke](https://www.pyinvoke.org/), que usa Paramiko | BSD-2-Clause | https://github.com/pyinvoke/invoke |
| [cffi](https://cffi.readthedocs.io/) y [pycparser](https://github.com/eliben/pycparser), que usan las anteriores | MIT-0 y BSD-3-Clause | https://github.com/python-cffi/cffi |
| [keyring](https://github.com/jaraco/keyring), para guardar las contraseñas SFTP en el llavero del sistema, con jaraco.classes, jaraco.context, jaraco.functools y more-itertools | MIT | https://github.com/jaraco/keyring |
| [pywin32-ctypes](https://github.com/enthought/pywin32-ctypes), que usa keyring (solo en Windows) | BSD-3-Clause | https://github.com/enthought/pywin32-ctypes |
| [SecretStorage](https://github.com/mitya57/secretstorage) y [jeepney](https://gitlab.com/takluyver/jeepney), que usa keyring (solo en Linux) | BSD-3-Clause y MIT | https://github.com/mitya57/secretstorage |
| [pyftpdlib](https://github.com/giampaolo/pyftpdlib), para compartir carpetas por FTP, con [pyasyncore](https://github.com/simonrob/pyasyncore) y [pyasynchat](https://github.com/simonrob/pyasynchat) | MIT; PSF-2.0 | https://github.com/giampaolo/pyftpdlib |
| [pypdfium2](https://github.com/pypdfium2-team/pypdfium2), para las miniaturas y la vista previa de los PDF | Apache-2.0 o BSD-3-Clause | https://github.com/pypdfium2-team/pypdfium2 |
| [PDFium](https://pdfium.googlesource.com/pdfium/), incluido con pypdfium2, con FreeType, HarfBuzz, ICU, libjpeg-turbo, OpenJPEG, libpng, libtiff, Little CMS, zlib y Abseil | BSD-3-Clause; cada biblioteca, la suya (sus textos, en la carpeta `licenses/pypdfium2` de los paquetes) | https://pdfium.googlesource.com/pdfium/ |
| [OpenSSL](https://www.openssl.org/), incluido con Python y Qt | Apache-2.0 | https://github.com/openssl/openssl |
| [Mesa](https://www.mesa3d.org/) (`opengl32sw.dll`, solo en Windows) | MIT | https://gitlab.freedesktop.org/mesa/mesa |
| Microsoft Visual C++ Runtime (solo en Windows) | Licencia de redistribución de Microsoft | — |

Los paquetes se generan con [PyInstaller](https://pyinstaller.org/), cuya licencia (GPL con una excepción) permite repartir lo que genera bajo cualquier licencia. En Linux, PyInstaller añade además las bibliotecas del sistema que necesita Qt, cada una con la licencia de su proyecto.

## Sustituir las bibliotecas

La LGPL permite sustituir estas bibliotecas por otras versiones compatibles. Los paquetes las llevan como archivos separados, en la carpeta `_internal` junto al programa: basta con reemplazarlas ahí. En un AppImage, primero hay que extraerlo con `--appimage-extract`.

Los textos de las licencias GNU están en la carpeta `licenses`, junto al programa, en los paquetes publicados, y en https://www.gnu.org/licenses/.
