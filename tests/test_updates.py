"""Avisar de versiones nuevas: comparar versiones, entender la respuesta de GitHub, elegir el paquete, descargarlo y la ventana. Sin salir a la red."""
import io
import json
import os
import re

import pytest

from directory_commander_tux_tux import APP_ID, REPO_URL, __version__
from directory_commander_tux_tux.core import settings_io, updates
from directory_commander_tux_tux.core.fsops import Cancelled, ProgressSink
from tests.test_ui import app, tree, wait_until, window  # noqa: F401 - fixtures

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOWNLOAD = REPO_URL + "/releases/download/v9.9.9/"


def answer(version="9.9.9", **extra) -> dict:
    data = {"tag_name": f"v{version}", "html_url": f"{REPO_URL}/releases/tag/v{version}", "body": "## Novedades\n\n- Algo nuevo", "draft": False,
            "prerelease": False, "assets": [{"name": updates.package_name(updates.DEB, version), "browser_download_url": DOWNLOAD + "paquete.deb", "size": 5}]}
    data.update(extra)
    return data


class FakeAnswer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def test_versions_are_compared_as_numbers():
    assert updates.parse_version("v1.2.0") == ((1, 2, 0), False)
    assert updates.parse_version("1.2") == ((1, 2, 0), False)
    assert updates.parse_version("1.2.0-rc1") == ((1, 2, 0), True)
    assert updates.parse_version("1.2.0+build5") == ((1, 2, 0), False)
    assert updates.parse_version("nueva") is None and updates.parse_version(None) is None
    assert updates.is_newer("1.1.0", "1.0.0") and updates.is_newer("v1.0.10", "1.0.9") and updates.is_newer("2", "1.9.9")
    assert not updates.is_newer("1.0.0", "1.0.0") and not updates.is_newer("1.0", "1.0.0") and not updates.is_newer("0.9.9", "1.0.0")
    assert updates.is_newer("1.0.0", "1.0.0-rc2") and not updates.is_newer("1.0.0-rc2", "1.0.0")  # la de prueba va antes que la definitiva
    assert not updates.is_newer("basura", "1.0.0") and not updates.is_newer("1.1.0", "basura")


def test_the_github_answer_is_understood():
    release = updates.parse_release(answer())
    assert release.version == "9.9.9" and release.page.endswith("/releases/tag/v9.9.9") and "Algo nuevo" in release.notes
    assert release.asset(f"{APP_ID}_9.9.9_amd64.deb").size == 5 and release.asset("otro") is None
    # Una descarga de otro sitio no se acepta, ni una página de otro sitio.
    foreign = updates.parse_release(answer(html_url="https://ejemplo.com/x", assets=[{"name": "a", "browser_download_url": "https://ejemplo.com/a", "size": 3},
                                                                                    {"name": "b", "browser_download_url": DOWNLOAD + "b", "size": 0}, "basura"]))
    assert foreign.assets == () and foreign.page == updates.RELEASES_URL
    for bad in ({"tag_name": "latest"}, answer(draft=True), [], None):
        with pytest.raises(ValueError):
            updates.parse_release(bad)
    assert updates.parse_release(answer(body=None)).notes == ""


def test_fetching_asks_github_and_rejects_huge_answers():
    seen = []

    def opener(request, timeout):
        seen.append((request.full_url, request.get_header("User-agent"), timeout))
        return FakeAnswer(json.dumps(answer()).encode())

    assert updates.fetch_latest(opener).version == "9.9.9"
    assert seen == [(updates.API_URL, f"{APP_ID}/{__version__}", updates.TIMEOUT)]
    with pytest.raises(ValueError):
        updates.fetch_latest(lambda request, timeout: FakeAnswer(b" " * (updates.MAX_ANSWER + 1)))
    with pytest.raises(ValueError):
        updates.fetch_latest(lambda request, timeout: FakeAnswer(b"<html>"))


def test_tests_never_reach_the_network():
    with pytest.raises(pytest.fail.Exception):
        updates.fetch_latest()


@pytest.mark.parametrize("arguments, kind", [
    ({"frozen": False}, updates.SOURCE),
    ({"frozen": True, "platform": "win32", "portable": False}, updates.WINDOWS_SETUP),
    ({"frozen": True, "platform": "win32", "portable": True}, updates.WINDOWS_PORTABLE),
    ({"frozen": True, "platform": "linux", "portable": False, "environ": {"APPIMAGE": "/home/ana/dc.AppImage"}}, updates.APPIMAGE),
    ({"frozen": True, "platform": "linux", "portable": True, "environ": {}}, updates.LINUX_PORTABLE),
    ({"frozen": True, "platform": "linux", "portable": False, "environ": {}, "executable": f"/opt/{APP_ID}/{APP_ID}"}, updates.DEB),
    ({"frozen": True, "platform": "linux", "portable": False, "environ": {}, "executable": "/usr/local/dc/dc"}, updates.OTHER),
    ({"frozen": True, "platform": "darwin", "portable": True, "environ": {}}, updates.OTHER),  # sin paquete para macOS: solo se avisa
])
def test_how_it_is_installed(arguments, kind):
    assert updates.install_kind(**arguments) == kind


def test_package_names_are_the_ones_the_release_publishes():
    with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as source:
        workflow = source.read()
    published = re.search(r'for package in (.*?); do', workflow, re.DOTALL).group(1)
    published = {name.replace("$name", APP_ID).replace("${name}", APP_ID).replace("${version}", "1.2.3").replace("$version", "1.2.3")
                 for name in re.findall(r'"([^"]+)"', published)}
    kinds = (updates.WINDOWS_SETUP, updates.WINDOWS_PORTABLE, updates.LINUX_PORTABLE, updates.APPIMAGE, updates.DEB)
    assert {updates.package_name(kind, "1.2.3") for kind in kinds} == published
    assert updates.package_name(updates.SOURCE, "1.2.3") is None and updates.package_name(updates.OTHER, "1.2.3") is None


def test_when_to_check_and_when_to_tell():
    assert updates.is_due({}, now=1000) and updates.is_due({updates.LAST_CHECK_KEY: 0}, now=updates.CHECK_EVERY + 1)
    assert not updates.is_due({updates.LAST_CHECK_KEY: 1000}, now=1000 + 60)
    assert updates.is_due({updates.LAST_CHECK_KEY: 5000}, now=1000)  # el reloj ha ido hacia atrás: se comprueba
    assert not updates.is_due({updates.ENABLED_KEY: False}, now=1000)
    release = updates.parse_release(answer())
    assert updates.worth_telling(release, {}) and not updates.worth_telling(release, {updates.SKIPPED_KEY: "9.9.9"})
    assert updates.worth_telling(release, {updates.SKIPPED_KEY: "9.9.9"}, manual=True)  # buscada a mano, sí
    assert not updates.worth_telling(updates.parse_release(answer(__version__)), {}, manual=True)
    assert not updates.worth_telling(updates.parse_release(answer(prerelease=True)), {})


def test_download_writes_the_whole_file_or_nothing(tmp_path):
    asset = updates.Asset("p.deb", DOWNLOAD + "p.deb", 10)
    target = str(tmp_path / "p.deb")
    progress = []
    sink = ProgressSink(lambda done, total, name: progress.append(done))
    assert updates.download(asset, target, sink, opener=lambda request, timeout: FakeAnswer(b"0123456789"), chunk=4) == target
    assert (tmp_path / "p.deb").read_bytes() == b"0123456789" and progress == [4, 8, 10]
    os.remove(target)
    for content in (b"0123", b"0123456789AB"):  # cortado, o más grande de lo anunciado
        with pytest.raises(ValueError):
            updates.download(asset, target, opener=lambda request, timeout, c=content: FakeAnswer(c), chunk=4)
        assert os.listdir(tmp_path) == []
    sink.cancel()
    with pytest.raises(Cancelled):
        updates.download(asset, target, sink, opener=lambda request, timeout: FakeAnswer(b"0123456789"))
    assert os.listdir(tmp_path) == []


def test_an_existing_file_is_not_overwritten(tmp_path):
    assert updates.free_target(str(tmp_path), "p.tar.gz", 3) == (str(tmp_path / "p.tar.gz"), False)
    (tmp_path / "p.tar.gz").write_bytes(b"abc")
    assert updates.free_target(str(tmp_path), "p.tar.gz", 3) == (str(tmp_path / "p.tar.gz"), True)  # ya bajado
    assert updates.free_target(str(tmp_path), "p.tar.gz", 4) == (str(tmp_path / "p (1).tar.gz"), False)


def test_the_setting_travels_with_the_others():
    assert settings_io._GROUP_OF["check_updates"] == "behavior"
    assert updates.LAST_CHECK_KEY not in settings_io.SETTINGS_TYPES and updates.SKIPPED_KEY not in settings_io.SETTINGS_TYPES


# ------------------------------------------------------------------ en la ventana

@pytest.fixture
def ui(window, monkeypatch):  # noqa: F811
    from directory_commander_tux_tux.ui import updates as ui_updates
    from PySide6.QtWidgets import QMessageBox

    shown = {"dialogs": [], "info": [], "warnings": [], "opened": []}

    def exec_dialog(dialog):
        shown["dialogs"].append(dialog)
        dialog.choice = shown.get("choice", ui_updates.LATER)
        return 0

    monkeypatch.setattr(ui_updates.UpdateDialog, "exec", exec_dialog)
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, _title, text: shown["info"].append(text))
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: shown["warnings"].append(text))
    monkeypatch.setattr(ui_updates, "open_externally", lambda target: shown["opened"].append(target) or True)
    monkeypatch.setattr(ui_updates.UpdateChecker, "fetch", staticmethod(lambda: updates.parse_release(answer())))
    return window, shown, ui_updates


def test_checking_by_hand_shows_the_news(ui):
    window, shown, ui_updates = ui
    assert window.update_indicator.isHidden()
    assert window._command_actions["Help UPDATES"].text() == "Buscar actualizaciones…"
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["dialogs"])
    dialog = shown["dialogs"][0]
    assert "9.9.9" in dialog.findChild(ui_updates.QLabel).text() and "Algo nuevo" in dialog.notes.toPlainText()
    assert not window.update_indicator.isHidden() and window.update_indicator.text() == "Versión 9.9.9 disponible"
    assert window.config[updates.LAST_CHECK_KEY] > 0
    window.update_indicator.click()  # «Recordármelo más tarde»: el indicador sigue
    assert len(shown["dialogs"]) == 2 and not window.update_indicator.isHidden()
    shown["choice"] = ui_updates.SKIP
    window.update_indicator.click()
    assert window.update_indicator.isHidden() and window.config[updates.SKIPPED_KEY] == "9.9.9"


def test_up_to_date_and_offline(ui, monkeypatch):
    window, shown, ui_updates = ui
    monkeypatch.setattr(ui_updates.UpdateChecker, "fetch", staticmethod(lambda: updates.parse_release(answer(__version__))))
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["info"]) and shown["info"] == [f"Tienes la versión más reciente, {__version__}."]

    def offline():
        raise OSError("sin conexión")

    monkeypatch.setattr(ui_updates.UpdateChecker, "fetch", staticmethod(offline))
    window.config[updates.LAST_CHECK_KEY] = None
    window.updates.check(manual=False)  # al iniciar: sin aviso, y sin anotar la hora para volver a intentarlo
    assert wait_until(lambda: not window.updates.busy)
    assert shown["warnings"] == [] and window.config.get(updates.LAST_CHECK_KEY) is None
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["warnings"]) and "sin conexión" in shown["warnings"][0]


def test_the_automatic_check_only_runs_when_packaged_and_due(ui, monkeypatch):
    window, shown, ui_updates = ui
    checks = []
    monkeypatch.setattr(ui_updates, "FIRST_CHECK_DELAY_MS", 0)
    monkeypatch.setattr(window.updates, "check", lambda manual=True: checks.append(manual))
    window.updates.start(updates.SOURCE)
    window.updates.start(updates.DEB)
    assert wait_until(lambda: checks) and checks == [False]
    window.config[updates.ENABLED_KEY] = False
    window.updates.start(updates.DEB)
    wait_until(lambda: len(checks) > 1, timeout=0.3)
    assert checks == [False]


def test_download_goes_to_the_downloads_and_says_what_next(ui, monkeypatch, tmp_path):
    window, shown, ui_updates = ui
    folder = tmp_path / "descargas"
    folder.mkdir()
    monkeypatch.setattr(ui_updates, "download_folder", lambda kind: str(folder))
    monkeypatch.setattr(ui_updates.updates, "install_kind", lambda: updates.DEB)

    def fake_download(asset, target, sink=None):
        with open(target, "wb") as out:
            out.write(b"12345")
        return target

    monkeypatch.setattr(ui_updates.updates, "download", fake_download)
    shown["choice"] = ui_updates.DOWNLOAD
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["info"])
    package = os.path.join(str(folder), f"{APP_ID}_9.9.9_amd64.deb")
    assert os.path.isfile(package) and f"sudo apt install {package}" in shown["info"][0]
    assert wait_until(lambda: window.source.path == os.path.normpath(str(folder)))
    # Sin paquete para esta instalación: la página de la versión, en el navegador.
    monkeypatch.setattr(ui_updates.updates, "install_kind", lambda: updates.SOURCE)
    window.update_indicator.click()
    assert shown["dialogs"][-1].download_button.text() == "Abrir la página de la versión"
    assert shown["opened"] == [f"{REPO_URL}/releases/tag/v9.9.9"]


def test_the_preference(app):  # noqa: F811
    from directory_commander_tux_tux.ui.dialogs import PreferencesDialog
    config = {"check_updates": True}
    dialog = PreferencesDialog(config)
    assert dialog.check_updates.isChecked()
    dialog.check_updates.setChecked(False)
    dialog.apply_to(config)
    assert config["check_updates"] is False


# ------------------------------------------------------------------ fase 2: sumas, instalador y portable

def portable_package(tmp_path, system="linux", version="9.9.9") -> str:
    from tests.test_packaging import build, fake_app
    return build.make_portable(fake_app(tmp_path / "construir"), str(tmp_path / "paquetes"), system, version)


def test_the_release_publishes_the_sums():
    with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as source:
        workflow = source.read()
    assert f"sha256sum -- * > {updates.SUMS_NAME}" in workflow


def test_sums_are_read_and_checked(tmp_path):
    good = "a" * 64
    assert updates.parse_sums(f"{good}  p.deb\n{'B' * 64} *p.zip\nbasura\n") == {"p.deb": good, "p.zip": "b" * 64}
    package = tmp_path / "p.deb"
    package.write_bytes(b"12345")
    real = updates.sha256_of(str(package))
    assert updates.verify(str(package), "p.deb", {"p.deb": real}) is True
    assert updates.verify(str(package), "p.deb", None) is False and updates.verify(str(package), "p.deb", {"otro": real}) is False
    with pytest.raises(updates.ChecksumMismatch):
        updates.verify(str(package), "p.deb", {"p.deb": good})
    assert not package.exists()  # uno dañado no se queda a mano


def test_the_sums_come_with_the_release():
    assert updates.fetch_sums(updates.parse_release(answer())) is None  # las versiones de antes no las tienen
    with_sums = answer(assets=[{"name": updates.SUMS_NAME, "browser_download_url": DOWNLOAD + updates.SUMS_NAME, "size": 80}])
    seen = []

    def opener(request, timeout):
        seen.append(request.full_url)
        return FakeAnswer(("c" * 64 + "  p.deb\n").encode())

    assert updates.fetch_sums(updates.parse_release(with_sums), opener) == {"p.deb": "c" * 64}
    assert seen == [DOWNLOAD + updates.SUMS_NAME]


@pytest.mark.parametrize("system", ["linux", "windows"])
def test_the_portable_is_unpacked_next_to_the_current_one(tmp_path, system):
    package = portable_package(tmp_path, system)
    parent = tmp_path / "programas"
    parent.mkdir()
    folder = updates.extract_portable(package, str(parent))
    assert folder == str(parent / f"{APP_ID}-9.9.9-{system}-portable")
    assert (parent / os.path.basename(folder) / "portable.txt").is_file() and sorted(os.listdir(parent)) == [os.path.basename(folder)]
    if system == "linux" and os.name != "nt":
        assert os.access(updates.portable_executable(folder, "linux"), os.X_OK)  # conserva el permiso de ejecución
    with pytest.raises(FileExistsError):  # no se pisa
        updates.extract_portable(package, str(parent))


def test_a_bad_package_leaves_nothing(tmp_path):
    import tarfile
    import zipfile
    parent = tmp_path / "programas"
    parent.mkdir()
    escape = tmp_path / "escapa.zip"
    with zipfile.ZipFile(escape, "w") as archive:
        archive.writestr("nueva/bien.txt", "x")
        archive.writestr("../fuera.txt", "x")
    two = tmp_path / "dos.tar.gz"
    with tarfile.open(two, "w:gz") as archive:
        for name in ("una/a.txt", "otra/b.txt"):
            info = tarfile.TarInfo(name)
            archive.addfile(info, io.BytesIO(b""))
    link = tmp_path / "enlace.tar.gz"
    with tarfile.open(link, "w:gz") as archive:
        info = tarfile.TarInfo("nueva/enlace")
        info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archive.addfile(info)
    for package in (escape, two, link):
        with pytest.raises((ValueError, tarfile.TarError)):
            updates.extract_portable(str(package), str(parent))
        assert os.listdir(parent) == []
    assert not (tmp_path / "fuera.txt").exists()


def test_the_config_is_copied_not_moved(tmp_path):
    source = tmp_path / "vieja" / "config"
    (source / "share").mkdir(parents=True)
    (source / "config.json").write_text("{}")
    (source / "share" / "clave").write_text("k")
    new = tmp_path / "nueva"
    new.mkdir()
    assert updates.copy_config(str(source), str(new)) == str(new / "config")
    assert (new / "config" / "share" / "clave").read_text() == "k" and (source / "config.json").exists()


@pytest.fixture
def phase2(ui, monkeypatch, tmp_path):
    window, shown, ui_updates = ui
    folder = tmp_path / "descargas"
    folder.mkdir()
    shown.update(asked=[], launched=[], closed=[], answers=[])
    monkeypatch.setattr(ui_updates, "download_folder", lambda kind: str(folder))
    monkeypatch.setattr(ui_updates.UpdateChecker, "ask", lambda self, text, yes, no: shown["asked"].append(text) or (shown["answers"].pop(0) if shown["answers"] else True))
    monkeypatch.setattr(ui_updates.UpdateChecker, "launch", staticmethod(lambda program, cwd: shown["launched"].append(program) or True))
    monkeypatch.setattr(window, "close", lambda: shown["closed"].append(True) or True)
    shown["choice"] = ui_updates.DOWNLOAD

    def serve(kind, content: bytes, sums=None):
        name = updates.package_name(kind, "9.9.9")
        monkeypatch.setattr(ui_updates.updates, "install_kind", lambda: kind)
        release = answer(assets=[{"name": name, "browser_download_url": DOWNLOAD + name, "size": len(content)}])
        monkeypatch.setattr(ui_updates.UpdateChecker, "fetch", staticmethod(lambda: updates.parse_release(release)))
        monkeypatch.setattr(ui_updates.updates, "fetch_sums", lambda _release: sums)

        def fake_download(asset, target, sink=None):
            with open(target, "wb") as out:
                out.write(content)
            return target

        monkeypatch.setattr(ui_updates.updates, "download", fake_download)
        return os.path.join(str(folder), name)

    return window, shown, ui_updates, serve


def test_the_installer_is_checked_and_opened(phase2):
    import hashlib
    window, shown, _ui_updates, serve = phase2
    package = serve(updates.WINDOWS_SETUP, b"instalador", {updates.package_name(updates.WINDOWS_SETUP, "9.9.9"): hashlib.sha256(b"instalador").hexdigest()})
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["launched"])
    assert "comprobado (SHA-256)" in shown["asked"][0] and shown["launched"] == [package] and shown["closed"] == [True]


def test_a_wrong_sum_deletes_the_download(phase2):
    window, shown, _ui_updates, serve = phase2
    package = serve(updates.WINDOWS_SETUP, b"instalador", {updates.package_name(updates.WINDOWS_SETUP, "9.9.9"): "0" * 64})
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["warnings"])
    assert "SHA-256 no coincide" in shown["warnings"][0] and not os.path.exists(package) and shown["launched"] == [] and shown["asked"] == []


def test_without_sums_it_says_so_and_waits(phase2):
    window, shown, _ui_updates, serve = phase2
    serve(updates.WINDOWS_SETUP, b"instalador")
    shown["answers"] = [False]  # «Más tarde»
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["asked"])
    assert "no publica sumas SHA-256" in shown["asked"][0] and shown["launched"] == [] and shown["closed"] == []


def test_the_portable_is_unpacked_and_the_config_copied(phase2, monkeypatch, tmp_path):
    window, shown, ui_updates, serve = phase2
    with open(portable_package(tmp_path), "rb") as source:
        content = source.read()
    serve(updates.LINUX_PORTABLE, content)
    programs = tmp_path / "programas"
    current = programs / f"{APP_ID}-1.0.0-linux-portable"
    (current / "config").mkdir(parents=True)
    (current / "config" / "config.json").write_text('{"theme": "light"}')
    monkeypatch.setattr(ui_updates.updates, "program_folder", lambda: str(current))
    monkeypatch.setattr(ui_updates, "config_dir", lambda: str(current / "config"))
    window.run_command("Help UPDATES")
    assert wait_until(lambda: shown["launched"], timeout=10)
    new = programs / f"{APP_ID}-9.9.9-linux-portable"
    assert (new / "config" / "config.json").read_text() == '{"theme": "light"}' and (current / "config" / "config.json").exists()
    assert shown["launched"] == [updates.portable_executable(str(new))] and shown["closed"] == [True]
    assert [text.split("?")[0].split("\n")[-1] for text in shown["asked"]] == [
        f"¿Descomprimir la versión nueva junto a la actual, en {programs}", "¿Copiar tu configuración a la nueva versión", "¿Abrirla y cerrar esta"]
    # Si ya está descomprimida, no se pisa: lo dice y no sigue.
    shown.update(asked=[], launched=[])
    window.update_indicator.click()
    assert wait_until(lambda: shown["warnings"], timeout=10)
    assert "Ya existe" in shown["warnings"][0] and shown["launched"] == []
