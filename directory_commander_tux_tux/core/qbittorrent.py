"""Estado local de descargas de qBittorrent, sin depender de Qt ni de la WebUI.

Lee los archivos que qBittorrent guarda en disco (`BT_backup/*.fastresume` + `*.torrent`
o la base de datos `torrents.db` de qBittorrent 4.6+/5.x), así que funciona tanto con
qBittorrent abierto como cerrado.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import threading
from dataclasses import dataclass

INCOMPLETE_SUFFIX = ".!qb"


@dataclass(frozen=True, slots=True)
class TorrentStatus:
    """Estado de un archivo o carpeta que pertenece a un torrent de qBittorrent."""
    completed: bool
    progress: float = 1.0  # 0.0 .. 1.0
    name: str = ""
    paused: bool = False
    is_dir: bool = False


# --- parser bencode (Python puro, sin dependencias externas) ---

class BencodeError(ValueError):
    """Datos bencode mal formados o incompletos."""


def bdecode(data: bytes | memoryview) -> object:
    """Decodifica un valor bencode completo."""
    view = memoryview(data)
    value, pos = _bdecode_at(view, 0)
    return value


def _bdecode_at(data: memoryview, pos: int) -> tuple[object, int]:
    if pos >= len(data):
        raise BencodeError("Fin inesperado de datos bencode")
    token = data[pos]
    if token == ord("i"):
        end = _find_byte(data, ord("e"), pos + 1)
        if end < 0:
            raise BencodeError("Entero sin cierre 'e'")
        try:
            return int(bytes(data[pos + 1:end])), end + 1
        except ValueError as exc:
            raise BencodeError("Entero no válido") from exc
    if token == ord("l"):
        pos += 1
        items = []
        while pos < len(data) and data[pos] != ord("e"):
            item, pos = _bdecode_at(data, pos)
            items.append(item)
        if pos >= len(data):
            raise BencodeError("Lista sin cierre 'e'")
        return items, pos + 1
    if token == ord("d"):
        pos += 1
        result = {}
        while pos < len(data) and data[pos] != ord("e"):
            key, pos = _bdecode_at(data, pos)
            if not isinstance(key, bytes):
                raise BencodeError("Clave de diccionario no binaria")
            val, pos = _bdecode_at(data, pos)
            result[key] = val
        if pos >= len(data):
            raise BencodeError("Diccionario sin cierre 'e'")
        return result, pos + 1
    if ord("0") <= token <= ord("9"):
        colon = _find_byte(data, ord(":"), pos)
        if colon < 0:
            raise BencodeError("Cadena sin ':'")
        try:
            length = int(bytes(data[pos:colon]))
        except ValueError as exc:
            raise BencodeError("Longitud de cadena no válida") from exc
        if length < 0:
            raise BencodeError("Longitud negativa")
        start = colon + 1
        end = start + length
        if end > len(data):
            raise BencodeError("Cadena truncada")
        return bytes(data[start:end]), end
    raise BencodeError(f"Token bencode desconocido en {pos}: {token!r}")


def _find_byte(data: memoryview, target: int, start: int) -> int:
    # bytes(data).find sería copiar todo el buffer; buscar sobre el objeto subyacente evita copias.
    obj = data.obj
    if isinstance(obj, (bytes, bytearray)):
        return obj.find(target, start)
    for i in range(start, len(data)):
        if data[i] == target:
            return i
    return -1


# --- rutas por defecto de qBittorrent ---

def default_data_dirs() -> list[str]:
    """Carpetas donde qBittorrent guarda `BT_backup` o `torrents.db` en este sistema."""
    dirs: list[str] = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            dirs.append(os.path.join(local, "qBittorrent"))
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            dirs.append(os.path.join(appdata, "qBittorrent"))
    elif sys.platform == "darwin":
        dirs.append(os.path.expanduser("~/Library/Application Support/qBittorrent"))
    else:
        xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        dirs.append(os.path.join(xdg, "qBittorrent"))
        dirs.append(os.path.expanduser("~/.var/app/org.qbittorrent.qBittorrent/data/qBittorrent"))
    return dirs


def resolve_sources(custom_dir: str = "") -> tuple[str | None, str | None]:
    """Localiza `(bt_backup_dir, torrents_db_path)` a partir de una ruta opcional o las predeterminadas."""
    candidates: list[str] = []
    if custom_dir and custom_dir.strip():
        chosen = os.path.expanduser(custom_dir.strip())
        candidates.append(chosen)
        parent = os.path.dirname(chosen.rstrip("/\\"))
        if parent and parent != chosen:
            candidates.append(parent)
    else:
        candidates.extend(default_data_dirs())

    bt_backup: str | None = None
    torrents_db: str | None = None
    for base in candidates:
        if not base or not os.path.isdir(base):
            continue
        if torrents_db is None:
            db = os.path.join(base, "torrents.db")
            if os.path.isfile(db):
                torrents_db = db
        if bt_backup is None:
            if os.path.basename(base.rstrip("/\\")).casefold() == "bt_backup":
                bt_backup = base
            else:
                sub = os.path.join(base, "BT_backup")
                if os.path.isdir(sub):
                    bt_backup = sub
        if bt_backup or torrents_db:
            break
    return bt_backup, torrents_db


def norm_path(path: str) -> str:
    """Normaliza una ruta para compararla de forma fiable en Windows y Linux."""
    return os.path.normcase(os.path.normpath(path))


def _decode_str(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="surrogateescape")
    return ""


def _decode_rel_parts(parts: list) -> list[str]:
    result: list[str] = []
    for part in parts:
        text = _decode_str(part).strip("/\\")
        if text and text not in (".", ".."):
            result.append(text)
    return result


# --- extracción de archivos y progreso desde fastresume + torrent ---

def _extract_files_from_info(info: dict) -> tuple[list[tuple[str, int, bool]], int]:
    """Devuelve `([(ruta_relativa, tamaño, es_padding), ...], piece_length)` a partir del diccionario `info`."""
    piece_length = info.get(b"piece length")
    if not isinstance(piece_length, int) or piece_length <= 0:
        piece_length = 0

    name = _decode_str(info.get(b"name.utf-8") or info.get(b"name")).strip("/\\")
    files_list = info.get(b"files")
    if isinstance(files_list, list):
        extracted: list[tuple[str, int, bool]] = []
        for item in files_list:
            if not isinstance(item, dict):
                continue
            length = item.get(b"length", 0)
            if not isinstance(length, int) or length < 0:
                length = 0
            raw_path = item.get(b"path.utf-8") or item.get(b"path")
            parts = _decode_rel_parts(raw_path) if isinstance(raw_path, list) else []
            attr = item.get(b"attr", b"")
            is_padding = isinstance(attr, bytes) and b"p" in attr
            rel = os.path.join(name, *parts) if name and parts else (os.path.join(*parts) if parts else name)
            extracted.append((rel, length, is_padding))
        return extracted, piece_length

    # Torrent v2 (`file tree`) si no hay `files` ni `length`
    file_tree = info.get(b"file tree")
    if isinstance(file_tree, dict) and b"length" not in info:
        extracted = []

        def walk(node: dict, prefix: list[str]) -> None:
            for key, child in node.items():
                if not isinstance(child, dict):
                    continue
                if key == b"":
                    length = child.get(b"length", 0)
                    if not isinstance(length, int) or length < 0:
                        length = 0
                    rel = os.path.join(name, *prefix) if name and prefix else os.path.join(*prefix)
                    extracted.append((rel, length, False))
                else:
                    part = _decode_str(key).strip("/\\")
                    if part and part not in (".", ".."):
                        walk(child, prefix + [part])

        walk(file_tree, [])
        return extracted, piece_length

    length = info.get(b"length", 0)
    if not isinstance(length, int) or length < 0:
        length = 0
    if name:
        return [(name, length, False)], piece_length
    return [], piece_length


def _parse_torrent_entry(
    fastresume_raw: bytes,
    torrent_raw: bytes | None,
    fallback_save_path: str = "",
    fallback_name: str = "",
) -> list[tuple[str, str, bool, float, str, bool]]:
    """Extrae entradas `(save_dir_norm, full_path, completed, progress, torrent_name, paused)` de un torrent."""
    try:
        resume = bdecode(fastresume_raw)
    except BencodeError:
        return []
    if not isinstance(resume, dict):
        return []

    save_path = _decode_str(resume.get(b"save_path")) or _decode_str(resume.get(b"qBt-savePath")) or fallback_save_path
    if not save_path:
        return []
    save_path = os.path.normpath(save_path)

    torrent_name = _decode_str(resume.get(b"qBt-name")) or fallback_name
    paused = bool(resume.get(b"paused", 0))
    completed_time = resume.get(b"completed_time", 0)
    if not isinstance(completed_time, int):
        completed_time = 0
    finished_time = resume.get(b"finished_time", 0)
    if not isinstance(finished_time, int):
        finished_time = 0
    torrent_marked_done = completed_time > 0 or finished_time > 0

    pieces_have = resume.get(b"pieces")
    if not isinstance(pieces_have, bytes):
        pieces_have = b""

    unfinished_pieces: set[int] = set()
    raw_unfinished = resume.get(b"unfinished")
    if isinstance(raw_unfinished, list):
        for entry in raw_unfinished:
            if isinstance(entry, dict) and isinstance(entry.get(b"piece"), int):
                unfinished_pieces.add(entry[b"piece"])

    file_priority = resume.get(b"file_priority")
    if not isinstance(file_priority, list):
        file_priority = []

    mapped_files = resume.get(b"mapped_files")
    if not isinstance(mapped_files, list):
        mapped_files = []

    files: list[tuple[str, int, bool]] = []
    piece_length = 0
    if torrent_raw:
        try:
            meta = bdecode(torrent_raw)
        except BencodeError:
            meta = None
        if isinstance(meta, dict):
            info = meta.get(b"info") if isinstance(meta.get(b"info"), dict) else meta
            if isinstance(info, dict):
                if not torrent_name:
                    torrent_name = _decode_str(info.get(b"name.utf-8") or info.get(b"name"))
                files, piece_length = _extract_files_from_info(info)

    # Si no tenemos el .torrent pero sí `mapped_files`, usamos esos nombres con el estado global del torrent.
    if not files and mapped_files:
        for mf in mapped_files:
            rel = _decode_str(mf).strip("/\\")
            if rel:
                files.append((rel, 0, False))

    # Último recurso si no hay .torrent ni mapped_files pero sí nombre y save_path.
    if not files and torrent_name:
        files = [(torrent_name, 0, False)]

    if not files:
        return []

    # Progreso global de respaldo cuando no se puede calcular por archivo (p. ej. sin piece_length).
    if pieces_have:
        total_p = len(pieces_have)
        done_p = sum(1 for i, b in enumerate(pieces_have) if b and i not in unfinished_pieces)
        global_progress = done_p / total_p if total_p else (1.0 if torrent_marked_done else 0.0)
        global_done = (done_p == total_p and total_p > 0) or (torrent_marked_done and done_p == total_p)
    else:
        global_done = torrent_marked_done
        global_progress = 1.0 if global_done else 0.0

    save_norm = norm_path(save_path)
    results: list[tuple[str, str, bool, float, str, bool]] = []
    offset = 0
    for idx, (default_rel, length, is_padding) in enumerate(files):
        file_start = offset
        offset += length
        if is_padding:
            continue
        if idx < len(file_priority) and file_priority[idx] == 0:
            continue  # archivo marcado como «No descargar» en qBittorrent

        rel = _decode_str(mapped_files[idx]).strip("/\\") if idx < len(mapped_files) else default_rel
        if not rel:
            continue
        full_path = os.path.normpath(os.path.join(save_path, rel))

        if piece_length > 0 and length > 0 and pieces_have:
            first_piece = file_start // piece_length
            last_piece = (file_start + length - 1) // piece_length
            if last_piece < len(pieces_have):
                total_fp = last_piece - first_piece + 1
                done_fp = sum(
                    1 for p in range(first_piece, last_piece + 1)
                    if pieces_have[p] and p not in unfinished_pieces
                )
                progress = done_fp / total_fp
                completed = done_fp == total_fp
            else:
                progress = global_progress
                completed = global_done
        elif length == 0 and piece_length > 0:
            completed = global_done
            progress = 1.0 if completed else global_progress
        else:
            progress = global_progress
            completed = global_done

        results.append((save_norm, full_path, completed, progress, torrent_name, paused))
    return results


# --- caché en memoria del índice local ---

_lock = threading.Lock()
_file_cache: dict[str, tuple[tuple[int, int, int, int], list[tuple[str, str, bool, float, str, bool]]]] = {}
_index_signature: tuple | None = None
_index_by_parent: dict[str, dict[str, TorrentStatus]] = {}


def clear_cache() -> None:
    """Limpia la caché interna (útil en pruebas o al cambiar la carpeta de datos)."""
    global _index_signature, _index_by_parent
    with _lock:
        _file_cache.clear()
        _index_signature = None
        _index_by_parent = {}


def _build_parent_index(records: list[tuple[str, str, bool, float, str, bool]]) -> dict[str, dict[str, TorrentStatus]]:
    """Agrupa archivos y sus carpetas padre (dentro de `save_path`) por carpeta contenedora normalizada."""
    by_parent: dict[str, dict[str, TorrentStatus]] = {}
    # Acumuladores para carpetas de torrents multifichero: {dir_norm: [completed_count, total_count, progress_sum, name, any_active]}
    dir_stats: dict[str, list] = {}

    for save_norm, full_path, completed, progress, name, paused in records:
        path_norm = norm_path(full_path)
        parent_norm = norm_path(os.path.dirname(full_path))
        status = TorrentStatus(completed=completed, progress=progress, name=name, paused=paused, is_dir=False)
        by_parent.setdefault(parent_norm, {})[path_norm] = status
        if not completed:
            # Si qBittorrent añade `.!qB` a los incompletos, en disco lleva ese sufijo.
            by_parent[parent_norm][norm_path(full_path + ".!qB")] = status

        # Subir por las carpetas del torrent hasta llegar a `save_norm` (sin incluir `save_norm`).
        cur = parent_norm
        cur_raw = os.path.dirname(full_path)
        while cur and cur != save_norm:
            parent_of_cur = norm_path(os.path.dirname(cur_raw))
            if parent_of_cur == cur:
                break
            stats = dir_stats.get(cur)
            if stats is None:
                dir_stats[cur] = [1 if completed else 0, 1, progress, name, not paused, parent_of_cur]
            else:
                if completed:
                    stats[0] += 1
                stats[1] += 1
                stats[2] += progress
                if not paused:
                    stats[4] = True
            cur = parent_of_cur
            cur_raw = os.path.dirname(cur_raw)

    for dir_norm, (done_count, total_count, prog_sum, name, any_active, parent_norm) in dir_stats.items():
        if total_count <= 0:
            continue
        folder_done = done_count == total_count
        folder_prog = 1.0 if folder_done else (prog_sum / total_count)
        # No sobrescribir si ya existe un archivo con la misma ruta.
        by_parent.setdefault(parent_norm, {}).setdefault(
            dir_norm,
            TorrentStatus(completed=folder_done, progress=folder_prog, name=name, paused=not any_active, is_dir=True),
        )
    return by_parent


def _read_from_sqlite(db_path: str) -> list[tuple[str, str, bool, float, str, bool]]:
    """Lee `torrents.db` en modo solo lectura."""
    records: list[tuple[str, str, bool, float, str, bool]] = []
    uri_path = db_path.replace("\\", "/")
    if sys.platform == "win32" and not uri_path.startswith("/"):
        uri_path = "/" + uri_path
    conn = None
    try:
        conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=0.5)
        cols = {row[1].lower() for row in conn.execute("PRAGMA table_info(torrents)")}
        if "libtorrent_resume_data" not in cols:
            return []
        select_cols = ["libtorrent_resume_data"]
        has_meta = "metadata" in cols
        has_save = "save_path" in cols
        has_name = "name" in cols
        if has_meta:
            select_cols.append("metadata")
        if has_save:
            select_cols.append("save_path")
        if has_name:
            select_cols.append("name")
        for row in conn.execute(f"SELECT {', '.join(select_cols)} FROM torrents"):
            idx = 0
            resume_raw = row[idx]
            idx += 1
            meta_raw = row[idx] if has_meta else None
            if has_meta:
                idx += 1
            save_path = row[idx] or "" if has_save else ""
            if has_save:
                idx += 1
            name = row[idx] or "" if has_name else ""
            if not isinstance(resume_raw, (bytes, bytearray)):
                continue
            meta_bytes = bytes(meta_raw) if isinstance(meta_raw, (bytes, bytearray)) else None
            records.extend(_parse_torrent_entry(bytes(resume_raw), meta_bytes, str(save_path), str(name)))
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    return records


def _read_from_bt_backup(bt_backup: str) -> list[tuple[str, str, bool, float, str, bool]]:
    """Lee todos los `*.fastresume` (+ `*.torrent` emparejado) de `BT_backup`, usando caché por archivo."""
    records: list[tuple[str, str, bool, float, str, bool]] = []
    seen: set[str] = set()
    try:
        entries = list(os.scandir(bt_backup))
    except OSError:
        return []

    by_stem_torrent: dict[str, tuple[str, int, int]] = {}
    fastresumes: list[tuple[str, str, int, int]] = []
    for item in entries:
        lower = item.name.casefold()
        if lower.endswith(".torrent"):
            try:
                st = item.stat()
            except OSError:
                continue
            by_stem_torrent[lower[:-8]] = (item.path, st.st_mtime_ns, st.st_size)
        elif lower.endswith(".fastresume"):
            try:
                st = item.stat()
            except OSError:
                continue
            fastresumes.append((lower[:-11], item.path, st.st_mtime_ns, st.st_size))

    for stem, fr_path, fr_mtime, fr_size in fastresumes:
        t_info = by_stem_torrent.get(stem)
        t_path, t_mtime, t_size = t_info if t_info else ("", 0, 0)
        sig = (fr_mtime, fr_size, t_mtime, t_size)
        seen.add(fr_path)
        cached = _file_cache.get(fr_path)
        if cached is not None and cached[0] == sig:
            records.extend(cached[1])
            continue
        try:
            with open(fr_path, "rb") as f:
                fr_raw = f.read()
        except OSError:
            continue
        t_raw = None
        if t_path:
            try:
                with open(t_path, "rb") as f:
                    t_raw = f.read()
            except OSError:
                t_raw = None
        parsed = _parse_torrent_entry(fr_raw, t_raw)
        _file_cache[fr_path] = (sig, parsed)
        records.extend(parsed)

    # Limpiar entradas borradas de la caché.
    stale = [k for k in _file_cache if k not in seen and os.path.dirname(k) == bt_backup]
    for k in stale:
        _file_cache.pop(k, None)
    return records


def _source_signature(bt_backup: str | None, torrents_db: str | None) -> tuple:
    sig_parts: list = [bt_backup or "", torrents_db or ""]
    if torrents_db:
        for suffix in ("", "-wal", "-shm"):
            p = torrents_db + suffix
            try:
                st = os.stat(p)
                sig_parts.append((suffix, st.st_mtime_ns, st.st_size))
            except OSError:
                pass
    if bt_backup:
        try:
            st = os.stat(bt_backup)
            items = []
            with os.scandir(bt_backup) as it:
                for item in it:
                    lower = item.name.casefold()
                    if lower.endswith((".fastresume", ".torrent")):
                        try:
                            ist = item.stat()
                            items.append((item.name, ist.st_mtime_ns, ist.st_size))
                        except OSError:
                            pass
            items.sort()
            sig_parts.append((st.st_mtime_ns, tuple(items)))
        except OSError:
            pass
    return tuple(sig_parts)


def load_index(custom_dir: str = "") -> dict[str, dict[str, TorrentStatus]]:
    """Carga (con caché) el índice completo `{carpeta_padre_norm: {ruta_norm: TorrentStatus}}`."""
    global _index_signature, _index_by_parent
    bt_backup, torrents_db = resolve_sources(custom_dir)
    if not bt_backup and not torrents_db:
        return {}

    sig = _source_signature(bt_backup, torrents_db)
    with _lock:
        if sig == _index_signature:
            return _index_by_parent

        records: list[tuple[str, str, bool, float, str, bool]] = []
        if torrents_db:
            records = _read_from_sqlite(torrents_db)
        if not records and bt_backup:
            records = _read_from_bt_backup(bt_backup)

        _index_by_parent = _build_parent_index(records)
        _index_signature = sig
        return _index_by_parent


def folder_states(folder_path: str, custom_dir: str = "") -> dict[str, TorrentStatus]:
    """Devuelve `{ruta_norm: TorrentStatus}` para los archivos y carpetas dentro de `folder_path` (y subcarpetas desplegadas)."""
    if not folder_path:
        return {}
    index = load_index(custom_dir)
    folder_norm = norm_path(folder_path)
    prefix = folder_norm.rstrip("/\\") + os.sep
    states: dict[str, TorrentStatus] = {}
    for parent_norm, entries in index.items():
        if parent_norm == folder_norm or parent_norm.startswith(prefix):
            states.update(entries)
    # Apoyo pasivo: si un archivo termina en .!qB y no estaba en el índice, marcarlo como incompleto.
    try:
        with os.scandir(folder_path) as it:
            for item in it:
                if item.name.casefold().endswith(INCOMPLETE_SUFFIX):
                    p_norm = norm_path(item.path)
                    if p_norm not in states:
                        states[p_norm] = TorrentStatus(completed=False, progress=0.0, name=item.name[:-4], paused=False, is_dir=False)
    except OSError:
        pass
    return states
