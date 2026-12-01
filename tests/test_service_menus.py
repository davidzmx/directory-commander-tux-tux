import os
import tarfile

import pytest

from directory_commander_tux_tux.core import archive
from directory_commander_tux_tux.core.service_menus import ServiceAction, ServiceMenu, applies, command_lines, load

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Los menús de servicio de KDE son de Linux")


def write(folder, name, text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


def environ(tmp_path):
    return {"XDG_DATA_HOME": str(tmp_path / "home"), "XDG_DATA_DIRS": str(tmp_path / "system"), "LANG": "es_MX.UTF-8"}


def action(exec_line, **extra):
    return ServiceAction(key="x.desktop/a", label="Acción", icon="icono", exec_line=exec_line, program="p", **extra)


def test_reads_the_actions_with_their_names_in_the_language_and_skips_what_cannot_run(tmp_path):
    write(tmp_path / "system" / "kio" / "servicemenus", "comparar.desktop", """[Desktop Entry]
Type=Service
MimeType=inode/directory;application/octet-stream;
X-KDE-RequiredNumberOfUrls=2
X-KDE-Submenu=Herramientas
Actions=comparar;falta;

[Desktop Action comparar]
Name=Compare
Name[es]=Comparar
Icon=kompare
Exec=sh -c true

[Desktop Action falta]
Name=No instalado
Exec=programa-que-no-existe %F
""")
    write(tmp_path / "system" / "kio" / "servicemenus", "remoto.desktop", """[Desktop Entry]
Type=Service
MimeType=all/all;
X-KDE-Protocols=sftp,smb
Actions=a;

[Desktop Action a]
Name=Solo en red
Exec=sh
""")
    write(tmp_path / "system" / "kio" / "servicemenus", "dbus.desktop", """[Desktop Entry]
Type=Service
MimeType=all/all;
X-KDE-ShowIfRunning=org.kde.algo
Actions=a;

[Desktop Action a]
Name=Si está abierto
Exec=sh
""")
    actions = load(environ(tmp_path))
    assert [(a.key, a.label, a.icon, a.submenu, a.counts) for a in actions] == \
        [("comparar.desktop/comparar", "Comparar", "kompare", "Herramientas", {2})]


def test_a_file_in_the_personal_folder_replaces_the_one_of_the_system(tmp_path):
    entry = """[Desktop Entry]
Type=Service
MimeType=all/all;
Actions=a;

[Desktop Action a]
Name={name}
Exec=sh
"""
    write(tmp_path / "system" / "kio" / "servicemenus", "igual.desktop", entry.format(name="Del sistema"))
    write(tmp_path / "home" / "kservices5" / "ServiceMenus", "igual.desktop", entry.format(name="Mío"))
    assert [a.label for a in load(environ(tmp_path))] == ["Mío"]


def test_the_types_decide_for_which_files_an_option_shows():
    text = ({"text/plain", "application/octet-stream"}, False)
    image = ({"image/png", "application/octet-stream"}, False)
    folder = ({"inode/directory"}, True)
    assert applies(action("p", mimes=["all/all"]), [text, folder])
    assert not applies(action("p", mimes=["all/allfiles"]), [text, folder])
    assert applies(action("p", mimes=["image/*"]), [image]) and not applies(action("p", mimes=["image/*"]), [text])
    assert not applies(action("p", mimes=["application/octet-stream"], excluded=["image/png"]), [image])
    assert applies(action("p", mimes=["all/all"], counts={2}), [text, image])
    assert not applies(action("p", mimes=["all/all"], counts={2}), [text])
    assert not applies(action("p", mimes=["all/all"], maximum=1), [text, image])


def test_codes_are_replaced_inside_their_quotes_so_no_name_runs_as_an_order():
    nasty = "/tmp/a b's $(rm -rf ~).txt"
    assert command_lines(action('"/opt/p" %F'), [nasty, "/tmp/c"]) == [["/opt/p", nasty, "/tmp/c"]]
    assert command_lines(action("p --one %f"), [nasty, "/tmp/c"]) == [["p", "--one", nasty], ["p", "--one", "/tmp/c"]]
    assert command_lines(action("p \"%u\""), ["/tmp/a b"]) == [["p", "file:///tmp/a%20b"]]
    assert command_lines(action("p 'abrir(\"%f\")'"), [nasty]) == [["p", f'abrir("{nasty}")']]
    assert command_lines(action("p %i %c 100%%"), ["/x"]) == [["p", "--icon", "icono", "Acción", "100%"]]
    assert command_lines(action("p -c %U >/dev/null"), [nasty]) == \
        [["sh", "-c", "p -c 'file:///tmp/a%20b%27s%20%24%28rm%20-rf%20~%29.txt' >/dev/null"]]


def test_redirections_run_through_the_shell_with_the_names_quoted(tmp_path):
    import subprocess

    target = tmp_path / "salida.txt"
    odd = str(tmp_path / "con 'comillas' y $HOME")
    argv = command_lines(action(f"printf %%s %f >{target}"), [odd])[0]
    subprocess.run(argv, check=True)
    assert target.read_text() == odd


def test_menu_puts_the_options_like_kde_and_runs_the_chosen_one():
    launched = []
    actions = [action("p %F", mimes=["all/all"]), ServiceAction(key="b.desktop/b", label="Arriba", icon="", exec_line="q %f", program="q", top_level=True),
               ServiceAction(key="c.desktop/c", label="En grupo", icon="", exec_line="r %F", program="r", submenu="Grupo", top_level=True)]
    menu = ServiceMenu(actions, ["/x/uno", "/x/dos"], launch=lambda argv, cwd: launched.append((argv, cwd)))
    items = menu.items()
    assert [(i.label, bool(i.submenu)) for i in items] == [("Arriba", False), ("Grupo", True), ("Acciones", True)]
    assert [i.label for i in menu.read_menu(items[1].submenu)] == ["En grupo"]
    assert menu.invoke(items[0].command)
    assert launched == [(["q", "/x/uno"], "/x"), (["q", "/x/dos"], "/x")]


def test_tar_gz_is_not_left_half_written_when_cancelled(tmp_path):
    source = tmp_path / "grande.bin"
    source.write_bytes(b"x" * (3 * 1024 * 1024))
    target = tmp_path / "salida.tar.gz"

    class Stop(Exception):
        pass

    def cancel(_size):
        raise Stop

    with pytest.raises(Stop):
        archive.create_tar_gz([str(source)], str(target), cancel)
    assert not target.exists() and not list(tmp_path.glob("*.detuxpart"))


def test_tar_gz_keeps_the_permissions(tmp_path):
    script = tmp_path / "script.sh"
    script.write_text("echo hola", encoding="utf-8")
    script.chmod(0o750)
    target = tmp_path / "s.tar.gz"
    archive.create_tar_gz([str(script)], str(target))
    with tarfile.open(target) as tar:
        assert tar.getmember("script.sh").mode & 0o777 == 0o750
