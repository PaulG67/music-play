"""Check every playlist for missing files, reuse a playable copy or download."""

from __future__ import annotations

import threading
import time

from app.core import auth_store
from app.core.logging import logger
from app.db import repo
from app.db.database import session_scope
from app.hub import jobs as hub_jobs
from app.hub.service import _hydrate_youtube, _import_missing_via_usenet
from app.navidrome import config as navidrome_config
from app.navidrome import context as nd_context
from app.navidrome import ids as nd_ids
from app.navidrome import match as nd_match
from app.navidrome.client import NavidromeClient
from app.navidrome.importer import import_track
from app.repair import config as repair_config
from app.usenet import config as usenet_config

_lock = threading.Lock()
_active = False
_started_at = time.time()


class RepairError(RuntimeError):
    pass


def song_id(track: dict | None) -> str:
    raw = str((track or {}).get("navidromeId") or (track or {}).get("id") or "")
    return nd_ids.unwrap(raw) or raw.removeprefix("nd:")


def _library_mounted() -> bool:
    try:
        return navidrome_config.music_dir().is_dir()
    except OSError:
        return False


def _reported_file_exists(song: dict) -> bool | None:
    relative = str(song.get("path") or "").replace("\\", "/").lstrip("/")
    if not relative:
        return None
    try:
        return (navidrome_config.music_dir() / relative).is_file()
    except OSError:
        return None


def file_missing(song: dict | None) -> bool:
    if not song:
        return True
    if song.get("missing"):
        return True
    if _library_mounted():
        exists = _reported_file_exists(song)
        if exists is False:
            return True
    return False


def _titles_close(left: str, right: str) -> bool:
    a, b = nd_match.fold(left), nd_match.fold(right)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def playable_copy(track: dict, *, exclude_id: str = "") -> dict | None:
    wanted_title = track.get("title") or ""
    wanted_artist = track.get("artist") or ""
    wanted_album = track.get("album") or ""
    ranked: list[tuple[tuple, dict]] = []
    for song in nd_match.indexed_songs():
        current_id = song_id(song)
        if not current_id or current_id == exclude_id:
            continue
        if file_missing(song):
            continue
        if not _titles_close(wanted_title, song.get("title") or ""):
            continue
        if wanted_artist and not nd_match.artists_match(wanted_artist, song.get("artist") or ""):
            continue
        exact_title = 1 if nd_match.fold(wanted_title) == nd_match.fold(song.get("title") or "") else 0
        album_match = 1 if wanted_album and nd_match.fold(wanted_album) == nd_match.fold(song.get("album") or "") else 0
        suffix = str(song.get("suffix") or "").lower()
        lossless = 1 if suffix in {"flac", "alac", "wav"} else 0
        bitrate = int(song.get("bitrate") or song.get("bitRate") or 0)
        ranked.append(((exact_title, album_match, lossless, bitrate), song))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked[0][1]


def _wait_for_playable(track: dict, *, exclude_id: str = "", timeout: float = 180.0) -> dict | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        nd_match.refresh_index(force=True)
        found = playable_copy(track, exclude_id=exclude_id)
        if found:
            return found
        time.sleep(4)
    return playable_copy(track, exclude_id=exclude_id)


def _download_missing(track: dict, *, exclude_id: str = "") -> dict:
    artist = (track.get("artist") or "").strip()
    title = (track.get("title") or "").strip()
    album = (track.get("album") or "").strip()
    if usenet_config.configured():
        _import_missing_via_usenet(artist, title, album)
    else:
        ytm_track = _hydrate_youtube(track)
        import_track(ytm_track)
    found = _wait_for_playable(track, exclude_id=exclude_id)
    if not found:
        raise RuntimeError(f"{artist} – {title} ist nach dem Download in Navidrome nicht spielbar.")
    found_id = song_id(found)
    return {**found, "navidromeId": found_id, "id": found_id}


def playlist_id(playlist: dict | None) -> str:
    raw = str((playlist or {}).get("navidromeId") or (playlist or {}).get("id") or "")
    return nd_ids.unwrap(raw) or raw.removeprefix("nd:")


def _navidrome_playlists() -> list[dict]:
    with NavidromeClient() as client:
        return client.playlists()


def _merge_track(track: dict) -> dict:
    current_id = song_id(track)
    indexed = nd_match.indexed_by_id(current_id) if current_id else None
    merged = {**(track or {}), **(indexed or {})}
    merged["navidromeId"] = current_id
    merged["id"] = current_id
    if not indexed:
        # A bare row number is a playlist position, not a library song.
        merged["missing"] = not current_id.isdigit()
    else:
        merged["missing"] = bool((track or {}).get("missing") or indexed.get("missing"))
        if not merged.get("path"):
            merged["path"] = indexed.get("path") or track.get("path") or ""
        if not merged.get("title"):
            merged["title"] = indexed.get("title") or track.get("title") or ""
        if not merged.get("artist"):
            merged["artist"] = indexed.get("artist") or track.get("artist") or ""
    return merged


def _playlist_tracks(playlist_id: str) -> list[dict]:
    with NavidromeClient() as client:
        # Subsonic getPlaylist hides missing files. The native list is what Navidrome itself shows.
        playlist = client.get_playlist_native(playlist_id) or client.get_playlist(playlist_id) or {}
    return [_merge_track(track) for track in playlist.get("tracks") or []]


def _replace_navidrome_playlist(playlist_id: str, name: str, song_ids: list[str]) -> None:
    with NavidromeClient() as client:
        client.create_playlist(name, song_ids, playlist_id=playlist_id)


def scan_missing() -> list[dict]:
    if not navidrome_config.configured():
        return []
    nd_match.refresh_index()
    found: list[dict] = []
    for playlist in _navidrome_playlists():
        current_playlist_id = playlist_id(playlist)
        name = str(playlist.get("name") or "")
        if not current_playlist_id:
            continue
        for index, track in enumerate(_playlist_tracks(current_playlist_id), start=1):
            current_id = song_id(track)
            if not current_id or not file_missing(track):
                continue
            found.append(
                {
                    "backend": "navidrome",
                    "playlistId": current_playlist_id,
                    "playlist": name,
                    "position": index,
                    "songId": current_id,
                    "title": track.get("title") or "",
                    "artist": track.get("artist") or "",
                    "album": track.get("album") or "",
                    "path": track.get("path") or "",
                }
            )
    with session_scope() as session:
        for playlist in repo.list_playlists(session):
            for index, track_id in enumerate(repo.playlist_track_ids(session, playlist.id), start=1):
                current_id = nd_ids.unwrap(track_id) or ""
                if not current_id:
                    continue
                song = _merge_track(nd_match.indexed_by_id(current_id) or {"id": current_id, "navidromeId": current_id})
                if not file_missing(song):
                    continue
                found.append(
                    {
                        "backend": "musicplay",
                        "playlistId": str(playlist.id),
                        "playlist": playlist.name or "",
                        "position": index,
                        "songId": current_id,
                        "title": song.get("title") or "",
                        "artist": song.get("artist") or "",
                        "album": song.get("album") or "",
                        "path": song.get("path") or "",
                    }
                )
    return found


def _relink_navidrome(replacements: dict[str, str]) -> int:
    changed = 0
    for playlist in _navidrome_playlists():
        current_playlist_id = playlist_id(playlist)
        name = str(playlist.get("name") or "")
        tracks = _playlist_tracks(current_playlist_id)
        song_ids = [song_id(track) for track in tracks]
        updated = [replacements.get(item, item) for item in song_ids]
        if updated != song_ids:
            _replace_navidrome_playlist(current_playlist_id, name, updated)
            verified = [song_id(track) for track in _playlist_tracks(current_playlist_id)]
            if any(item in replacements for item in verified):
                raise RepairError(f"Playlist {name or current_playlist_id} enthält nach dem Speichern noch fehlende Titel.")
            changed += 1
    return changed


def _relink_local(replacements: dict[str, str]) -> int:
    changed = 0
    with session_scope() as session:
        for playlist in repo.list_playlists(session):
            current = repo.playlist_track_ids(session, playlist.id)
            updated = []
            dirty = False
            for track_id in current:
                raw = nd_ids.unwrap(track_id) or ""
                replacement = replacements.get(raw)
                if replacement:
                    updated.append(nd_ids.wrap(replacement))
                    dirty = True
                else:
                    updated.append(track_id)
            if dirty:
                repo.replace_playlist_tracks(session, playlist.id, updated)
                changed += 1
    return changed


def run_repair(*, progress=None) -> dict:
    if not navidrome_config.configured():
        raise RepairError("Navidrome ist nicht konfiguriert")
    nd_match.refresh_index(force=True)
    missing = scan_missing()
    unique: dict[str, dict] = {}
    for item in missing:
        unique.setdefault(item["songId"], item)
    replacements: dict[str, str] = {}
    restored = downloaded = failed = 0
    results = []
    total = max(len(unique), 1)
    for index, (missing_id, item) in enumerate(unique.items(), start=1):
        label = f"{item.get('artist') or ''} – {item.get('title') or ''}".strip(" –")
        if callable(progress):
            progress(index, total, label or "Titel")
        try:
            copy = playable_copy(item, exclude_id=missing_id)
            action = "relink"
            if copy:
                new_id = song_id(copy)
                restored += 1
            else:
                downloaded_song = _download_missing(item, exclude_id=missing_id)
                new_id = song_id(downloaded_song)
                action = "download"
                downloaded += 1
            if not new_id or new_id == missing_id:
                raise RuntimeError("Keine spielbare Datei gefunden")
            replacements[missing_id] = new_id
            results.append({**item, "success": True, "action": action, "replacementId": new_id})
        except Exception as exc:
            failed += 1
            logger.warning("Playlist-Reparatur fehlgeschlagen ({}): {}", label, exc)
            results.append({**item, "success": False, "error": str(exc)})
    playlists = 0
    if replacements:
        playlists += _relink_navidrome(replacements)
        playlists += _relink_local(replacements)
    summary = {
        "missing": len(missing),
        "unique": len(unique),
        "restored": restored,
        "downloaded": downloaded,
        "failed": failed,
        "playlists": playlists,
        "results": results,
    }
    repair_config.mark_run(
        {
            "missing": summary["missing"],
            "restored": restored,
            "downloaded": downloaded,
            "failed": failed,
            "playlists": playlists,
        }
    )
    return summary


def start_repair() -> dict:
    global _active
    if not navidrome_config.configured():
        raise RepairError("Navidrome unter Konfig verbinden.")
    with _lock:
        if _active:
            raise RepairError("Eine Prüfung läuft bereits.")
        _active = True
    try:
        job_id = hub_jobs.create(
            {
                "type": "playlist_repair",
                "artist": "",
                "title": "Fehlende Playlist-Titel",
                "total": 1,
            }
        )
    except Exception:
        with _lock:
            _active = False
        raise

    def worker() -> None:
        global _active
        token = nd_context.bind(auth_store.navidrome_credentials(auth_store.username()))
        hub_jobs.update(job_id, status="running", message="Playlists werden geprüft")
        try:
            def progress(current: int, total: int, label: str) -> None:
                hub_jobs.update(job_id, current=current, total=total, message=f"{current}/{total} {label}")

            summary = run_repair(progress=progress)
            message = (
                f"{summary['missing']} fehlend, {summary['restored']} verknüpft, "
                f"{summary['downloaded']} geladen"
                + (f", {summary['failed']} fehlgeschlagen" if summary["failed"] else "")
            )
            hub_jobs.update(
                job_id,
                status="error" if summary["failed"] and not (summary["restored"] or summary["downloaded"]) else "done",
                message=message,
                results=summary["results"],
                current=summary["unique"],
                total=max(summary["unique"], 1),
                error=None if not summary["failed"] else message,
            )
        except Exception as exc:
            logger.error("Playlist-Reparatur abgebrochen: {}", exc)
            hub_jobs.update(job_id, status="error", error=str(exc), message=str(exc))
        finally:
            nd_context.reset(token)
            with _lock:
                _active = False

    threading.Thread(target=worker, daemon=True, name=f"playlist-repair-{job_id}").start()
    return {
        "success": True,
        "status": "accepted",
        "job_id": job_id,
        "message": "Prüfung gestartet. Fehlende Playlist-Titel werden gesucht und wiederhergestellt.",
    }


def _tick() -> None:
    if not navidrome_config.configured():
        return
    cfg = repair_config.load()
    minutes = int(cfg.get("interval_minutes") or 0)
    if minutes <= 0:
        return
    last = float(cfg.get("last_run") or 0)
    origin = last or _started_at
    if time.time() - origin < minutes * 60:
        return
    if _active:
        return
    start_repair()


def _loop() -> None:
    while True:
        time.sleep(45)
        try:
            _tick()
        except RepairError:
            pass
        except Exception as exc:
            logger.warning("Playlist-Reparatur im Hintergrund: {}", exc)


def start_background() -> None:
    threading.Thread(target=_loop, daemon=True, name="playlist-repair").start()
