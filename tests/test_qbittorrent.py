"""Pruebas del lector local de qBittorrent, marcas, filtro y selección de completados."""
from __future__ import annotations

import os
import sqlite3
import time

import pytest
from PySide6.QtWidgets import QApplication

from directory_commander_tux_tux.core import qbittorrent
from directory_commander_tux_tux.core.config import Config, TORRENT_MARKS_COMMAND
from directory_commander_tux_tux.ui.dialogs import PreferencesDialog
from directory_commander_tux_tux.ui.file_view import badge_meanings, row_badges, torrent_badges
from directory_commander_tux_tux.ui.main_window import MainWindow
from directory_commander_tux_tux.ui.model import TorrentRole


def _bencode(obj) -> bytes:
    if isinstance(obj, int):
        return f"i{obj}e".encode("ascii")
    if isinstance(obj, bytes):
        return f"{len(obj)}:".encode("ascii") + obj
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
        return f"{len(raw)}:".encode("ascii") + raw
    if isinstance(obj, list):
        return b"l" + b"".join(_bencode(item) for item in obj) + b"e"
    if isinstance(obj, dict):
        items = []
        for k, v in sorted(obj.items(), key=lambda kv: kv[0] if isinstance(kv[0], bytes) else kv[0].encode("utf-8")):
            kb = k if isinstance(k, bytes) else k.encode("utf-8")
            items.append(_bencode(kb) + _bencode(v))
        return b"d" + b"".join(items) + b"e"
    raise TypeError(type(obj))


def _write_bt_torrent(bt_backup: str, infohash: str, save_dir: str, info: dict, resume_extra: dict) -> None:
    os.makedirs(bt_backup, exist_ok=True)
    torrent_data = _bencode({b"info": info})
    resume = {b"save_path": save_dir.encode("utf-8"), **resume_extra}
    with open(os.path.join(bt_backup, f"{infohash}.torrent"), "wb") as f:
        f.write(torrent_data)
    with open(os.path.join(bt_backup, f"{infohash}.fastresume"), "wb") as f:
        f.write(_bencode(resume))


@pytest.fixture(autouse=True)
def _clean_qb_cache():
    qbittorrent.clear_cache()
    yield
    qbittorrent.clear_cache()


def test_bdecode_roundtrip_and_errors():
    sample = {b"name": b"archivo.mkv", b"size": 12345, b"list": [1, b"abc", {b"k": -7}]}
    assert qbittorrent.bdecode(_bencode(sample)) == sample
    with pytest.raises(qbittorrent.BencodeError):
        qbittorrent.bdecode(b"i123")
    with pytest.raises(qbittorrent.BencodeError):
        qbittorrent.bdecode(b"99:short")


def test_bt_backup_single_and_multifile_and_skipped(tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    bt_backup = tmp_path / "qBittorrent" / "BT_backup"

    # 1) Torrent de un archivo completado y pausado
    done_file = downloads / "pelicula.mkv"
    done_file.write_bytes(b"x" * 2048)
    _write_bt_torrent(
        str(bt_backup),
        "aaaa",
        str(downloads),
        {b"name": b"pelicula.mkv", b"length": 2048, b"piece length": 1024, b"pieces": b"\x00" * 40},
        {b"pieces": b"\x01\x01", b"completed_time": 1700000000, b"paused": 1},
    )

    # 2) Torrent de un archivo incompleto (1 de 2 piezas) con sufijo .!qB en disco
    inc_file = downloads / "en_curso.iso.!qB"
    inc_file.write_bytes(b"y" * 1024)
    _write_bt_torrent(
        str(bt_backup),
        "bbbb",
        str(downloads),
        {b"name": b"en_curso.iso", b"length": 2048, b"piece length": 1024, b"pieces": b"\x00" * 40},
        {b"pieces": b"\x01\x00", b"paused": 0},
    )

    # 3) Torrent multicarpeta: 2 archivos descargados + 1 omitido (file_priority=0) => carpeta completa
    pack_dir = downloads / "SerieS01"
    pack_dir.mkdir()
    ep1 = pack_dir / "ep1.mkv"
    ep2 = pack_dir / "ep2.mkv"
    ep1.write_bytes(b"a" * 1024)
    ep2.write_bytes(b"b" * 1024)
    _write_bt_torrent(
        str(bt_backup),
        "cccc",
        str(downloads),
        {
            b"name": b"SerieS01",
            b"piece length": 1024,
            b"pieces": b"\x00" * 60,
            b"files": [
                {b"length": 1024, b"path": [b"ep1.mkv"]},
                {b"length": 1024, b"path": [b"ep2.mkv"]},
                {b"length": 1024, b"path": [b"extras.mkv"]},
            ],
        },
        {b"pieces": b"\x01\x01\x00", b"file_priority": [1, 1, 0], b"paused": 0},
    )

    # 4) Archivo normal ajeno a qBittorrent
    normal = downloads / "notas.txt"
    normal.write_text("hola", encoding="utf-8")

    # 5) Archivo pasivo .!qB sin fastresume
    passive = downloads / "otro.zip.!qB"
    passive.write_bytes(b"z")

    states = qbittorrent.folder_states(str(downloads), str(bt_backup))
    st_done = states[qbittorrent.norm_path(str(done_file))]
    assert st_done.completed is True and st_done.paused is True and st_done.progress == 1.0

    st_inc = states[qbittorrent.norm_path(str(inc_file))]
    assert st_inc.completed is False and st_inc.progress == pytest.approx(0.5)

    st_pack = states[qbittorrent.norm_path(str(pack_dir))]
    assert st_pack.completed is True and st_pack.is_dir is True

    assert qbittorrent.norm_path(str(normal)) not in states

    st_passive = states[qbittorrent.norm_path(str(passive))]
    assert st_passive.completed is False and st_passive.progress == 0.0


def test_sqlite_torrents_db_backend(tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    done_file = downloads / "album.flac"
    done_file.write_bytes(b"f" * 1024)

    qb_dir = tmp_path / "qBittorrent"
    qb_dir.mkdir()
    db_path = qb_dir / "torrents.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE torrents (torrent_id INTEGER PRIMARY KEY, name TEXT, save_path TEXT, libtorrent_resume_data BLOB, metadata BLOB)"
    )
    info = {b"name": b"album.flac", b"length": 1024, b"piece length": 1024, b"pieces": b"\x00" * 20}
    resume = {b"save_path": str(downloads).encode("utf-8"), b"pieces": b"\x01", b"completed_time": 1700000100}
    conn.execute(
        "INSERT INTO torrents (name, save_path, libtorrent_resume_data, metadata) VALUES (?, ?, ?, ?)",
        ("album.flac", str(downloads), _bencode(resume), _bencode({b"info": info})),
    )
    conn.commit()
    conn.close()

    states = qbittorrent.folder_states(str(downloads), str(qb_dir))
    st = states[qbittorrent.norm_path(str(done_file))]
    assert st.completed is True and st.name == "album.flac"


def _pump(until, timeout: float = 5.0) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if until():
            return
        time.sleep(0.02)
    raise AssertionError("Tiempo agotado esperando condición en la interfaz")


def test_ui_marks_filter_select_and_preferences(tmp_path):
    QApplication.instance() or QApplication([])
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    bt_backup = tmp_path / "qb_data" / "BT_backup"

    f_done = downloads / "terminado.mkv"
    f_done.write_bytes(b"1" * 1024)
    f_inc = downloads / "bajando.mkv"
    f_inc.write_bytes(b"2" * 1024)
    f_plain = downloads / "normal.txt"
    f_plain.write_text("texto", encoding="utf-8")

    _write_bt_torrent(
        str(bt_backup),
        "1111",
        str(downloads),
        {b"name": b"terminado.mkv", b"length": 1024, b"piece length": 1024, b"pieces": b"\x00" * 20},
        {b"pieces": b"\x01", b"completed_time": 1700000000, b"paused": 1},
    )
    _write_bt_torrent(
        str(bt_backup),
        "2222",
        str(downloads),
        {b"name": b"bajando.mkv", b"length": 2048, b"piece length": 1024, b"pieces": b"\x00" * 40},
        {b"pieces": b"\x01\x00", b"paused": 0},
    )

    cfg = Config(str(tmp_path / "cfg"))
    cfg["qbittorrent_dir"] = str(bt_backup)
    win = MainWindow(cfg)
    try:
        # Por defecto las marcas de qBittorrent están desactivadas
        assert win.config.get("show_torrent_marks") is False
        assert win.source.model.torrent_marks is False

        win.source.navigate(str(downloads))
        _pump(lambda: len(win.source.model.entries) == 3)

        # Activar marcas con el comando
        win.run_command(TORRENT_MARKS_COMMAND)
        assert win.config["show_torrent_marks"] is True
        _pump(lambda: win.source.model.shown_torrent_state(
            next(e for e in win.source.model.entries if e.name == "terminado.mkv")
        ) is not None)

        row_done = win.source.model.row_of(str(f_done))
        row_inc = win.source.model.row_of(str(f_inc))
        idx_done = win.source.model.index(row_done, 0)
        idx_inc = win.source.model.index(row_inc, 0)

        # Con torrent_mark_kinds="completed" solo se marca el completado
        assert idx_done.data(TorrentRole) is not None
        assert idx_inc.data(TorrentRole) is None
        assert torrent_badges(idx_done.data(TorrentRole)) == [("✓", "#2ea043")]
        assert row_badges(idx_done) == [("✓", "#2ea043")]
        assert any("qBittorrent" in m for m in badge_meanings(idx_done))

        # Filtrar solo los completos
        win.run_command("Set CONTENTTYPE=torrent_complete")
        _pump(lambda: [e.name for e in win.source.model.entries] == ["terminado.mkv"])

        # Quitar filtro y seleccionar solo los torrents completados
        win.run_command("Set CONTENTTYPE=off")
        _pump(lambda: len(win.source.model.entries) == 3)

        win.run_command("Select TORRENT=complete")
        assert [e.name for e in win.source.selected_entries()] == ["terminado.mkv"]

        # Preferencias: activar modo "both" y comprobar persistencia
        dlg = PreferencesDialog(win.config, parent=win)
        try:
            assert dlg.torrent_marks.isChecked() is True
            assert dlg.qbittorrent_dir.text() == str(bt_backup)
            dlg.torrent_mark_kinds.setCurrentIndex(dlg.torrent_mark_kinds.findData("both"))
            dlg.torrent_marks.setChecked(False)
            dlg.apply()
            assert win.config["show_torrent_marks"] is False
            assert win.config["torrent_mark_kinds"] == "both"
        finally:
            dlg.close()
    finally:
        win.close()
