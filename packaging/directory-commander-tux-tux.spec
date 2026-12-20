# Genera dist/directory-commander-tux-tux en el sistema donde se ejecuta (PyInstaller no compila de forma cruzada):
#   python packaging/build.py exe
# En macOS, además, la aplicación «Directory Commander Tux Tux.app».
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

analysis = Analysis(
    [os.path.join(SPECPATH, "run_directory_commander_tux_tux.py")],
    pathex=[ROOT],
    # Qt Multimedia se importa al abrir el primer archivo; los llaveros de keyring, según el sistema, al guardar una contraseña SFTP.
    hiddenimports=["PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "keyring.backends.SecretService", "keyring.backends.kwallet",
                   "keyring.backends.Windows", "keyring.backends.macOS", "keyring.backends.chainer", "keyring.backends.fail"],
    datas=[(os.path.join(ROOT, "directory_commander_tux_tux", "resources"), "directory_commander_tux_tux/resources"),
           (os.path.join(ROOT, "directory_commander_tux_tux", "languages"), "directory_commander_tux_tux/languages")],
    excludes=["tkinter", "PySide6.QtQml", "PySide6.QtQuick"],
)
pyz = PYZ(analysis.pure)
icon = os.path.join(SPECPATH, "macos", "app.icns") if sys.platform == "darwin" else os.path.join(SPECPATH, "windows", "app.ico")
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="directory-commander-tux-tux", console=False, icon=icon)
collected = COLLECT(exe, analysis.binaries, analysis.datas, name="directory-commander-tux-tux")
if sys.platform == "darwin":
    sys.path.insert(0, ROOT)
    from directory_commander_tux_tux import APP_NAME, __version__

    BUNDLE(collected, name=f"{APP_NAME}.app", icon=icon, bundle_identifier="io.github.davidzmx.directory-commander-tux-tux",
           info_plist={"CFBundleName": APP_NAME, "CFBundleDisplayName": APP_NAME, "CFBundleShortVersionString": __version__,
                       "CFBundleVersion": __version__, "NSHighResolutionCapable": True, "LSMinimumSystemVersion": "12.0",
                       "NSRequiresAquaSystemAppearance": False})  # sigue el tema claro u oscuro del sistema
