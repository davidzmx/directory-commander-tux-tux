import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if os.environ.get("DCTT_TEST_FFMPEG") == "1":  # para probar con el motor de vídeo del programa empaquetado
    import directory_commander_tux_tux

    directory_commander_tux_tux.use_ffmpeg_media_backend()

import pytest  # noqa: E402 - la plataforma de Qt debe fijarse antes de cargarlo

from directory_commander_tux_tux.core import i18n  # noqa: E402


@pytest.fixture(autouse=True)
def source_language_again():
    """`app.main` fija el idioma del sistema: sin esto, en un equipo en inglés las pruebas siguientes verían los textos traducidos."""
    yield
    i18n.set_language(i18n.SOURCE_CODE)


@pytest.fixture(autouse=True)
def no_real_devices(monkeypatch):
    """Los discos de este equipo no deben cambiar lo que ven las pruebas, ni ninguna prueba montarlos: las que los usan dan los suyos."""
    from directory_commander_tux_tux.core import devices

    monkeypatch.setattr(devices, "list_devices", lambda: [])
    monkeypatch.setattr(devices, "_run", lambda argv, timeout: pytest.fail(f"Una prueba intentó ejecutar {argv[0]}"))
    from directory_commander_tux_tux.ui import udisks

    monkeypatch.setattr(udisks.UDisks, "bus", lambda self: None)  # sin el bus del sistema: se usa `devices`, que cada prueba sustituye


@pytest.fixture(autouse=True)
def no_real_waveform_cache(monkeypatch, tmp_path_factory):
    """Las formas de onda que calcula el editor de audio van a una carpeta de la prueba, no a la caché de este equipo."""
    from directory_commander_tux_tux.core import waveform

    monkeypatch.setattr(waveform, "CACHE_FOLDER", str(tmp_path_factory.mktemp("formas-de-onda")))


@pytest.fixture(autouse=True)
def no_real_programs(monkeypatch):
    """Abrir un archivo pasa por QDesktopServices, que cada prueba sustituye por lo que necesita: nunca por xdg-open, que abriría el programa de verdad."""
    from directory_commander_tux_tux.ui import open_external

    monkeypatch.setattr(open_external, "_use_xdg_open", lambda: False)


@pytest.fixture(autouse=True)
def no_real_service_menus(monkeypatch):
    """Las opciones de otros programas de este escritorio no deben cambiar los menús de las pruebas, ni ninguna prueba lanzarlas."""
    from directory_commander_tux_tux.core import service_menus

    monkeypatch.setattr(service_menus, "installed", lambda: [])
    monkeypatch.setattr(service_menus, "_launch", lambda argv, cwd: pytest.fail(f"Una prueba intentó ejecutar {argv[0]}"))


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Ninguna prueba pregunta a GitHub ni descarga nada: las de las versiones nuevas dan su propia respuesta."""
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, *a, **k: pytest.fail(f"Una prueba intentó abrir {getattr(request, 'full_url', request)}"))


@pytest.fixture
def qapp_for_gc():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def destroy_windows():
    """Una ventana viva ralentiza las demás: cada hoja de estilos nueva vuelve a pulirlas todas."""
    yield
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    for widget in app.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


@pytest.fixture(autouse=True)
def no_leftover_tag_store():
    """Cada ventana apunta las etiquetas a la lista de su configuración: al acabar la prueba, ninguna operación debe seguir usándola."""
    yield
    from directory_commander_tux_tux.core import file_collections, file_styles, file_tags

    file_tags.use(None)
    file_styles.use(None)
    file_collections.register(None)


EXIT_WAIT_SECONDS = 120


def pytest_unconfigure(config):
    """Acabadas las pruebas, Python aún espera a los hilos que sigan trabajando, también los de Qt. Si alguno no termina, en vez de quedarse
    colgado hasta que el CI lo corte, se escribe dónde está cada hilo y se sale con error."""
    import faulthandler
    import sys

    faulthandler.dump_traceback_later(EXIT_WAIT_SECONDS, exit=True, file=sys.__stderr__)
