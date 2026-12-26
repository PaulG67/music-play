"""Copy playlist membership between Music Play, Navidrome and Jellyfin."""

from __future__ import annotations

import threading

from app.core.logging import logger
from app.db import repo
from app.db.database import session_scope
from app.hub import jobs as hub_jobs
from app.jellyfin import config as jellyfin_config
from app.jellyfin.client import JellyfinClient, JellyfinError
from app.navidrome import bridge as navidrome
from app.navidrome import config as navidrome_config
from app.navidrome import ids as nd_ids
from app.navidrome import match as nd_match
from app.navidrome.client import NavidromeClient

BACKENDS = ("musicplay", "navidrome", "jellyfin")


class SyncError(RuntimeError):
    pass


def _local_playlists() -> list[dict]:
    with session_scope() as session:
        return [repo.playlist_summary(session, playlist) for playlist in repo.list_playlists(session)]


def catalog() -> dict:
    musicplay = [
        {"id": str(item["id"]), "name": item.get("name") or "", "song_count": item.get("song_count") or 0, "backend": "musicplay"}
        for item in _local_playlists()
    ]
    navidrome_lists: list[dict] = []
    jellyfin_lists: list[dict] = []
    errors: dict[str, str] = {}
    if navidrome_config.configured():
        try:
            with NavidromeClient() as client:
                for item in client.playlists():
                    navidrome_lists.append(
                        {
                            "id": str(item.get("navidromeId") or "").replace("nd:", "") or str(item.get("id") or "").replace("nd:", ""),
                            "name": item.get("name") or "",
                            "song_count": item.get("song_count") or 0,
                            "backend": "navidrome",
                        }
                    )
        except Exception as exc:
            errors["navidrome"] = str(exc)
    if jellyfin_config.configured():
        try:
            with JellyfinClient() as client:
                for item in client.playlists():
                    jellyfin_lists.append(
                        {
                            "id": item.get("id") or "",
                            "name": item.get("name") or "",
                            "song_count": item.get("song_count") or 0,
                            "backend": "jellyfin",
                        }
                    )
        except Exception as exc:
            errors["jellyfin"] = str(exc)
    return {
        "musicplay": musicplay,
        "navidrome": navidrome_lists,
        "jellyfin": jellyfin_lists,
        "errors": errors,
        "navidromeConfigured": navidrome_config.configured(),
        "jellyfinConfigured": jellyfin_config.configured(),
    }


def _tracks_musicplay(playlist_id: str) -> tuple[str, list[dict]]:
    with session_scope() as session:
        playlist = repo.get_playlist(session, int(playlist_id))
        if playlist is None:
            raise SyncError("Music-Play-Playlist nicht gefunden")
        tracks = repo.playlist_tracks(session, playlist.id)
        return playlist.name, tracks


def _tracks_navidrome(playlist_id: str) -> tuple[str, list[dict]]:
    with NavidromeClient() as client:
        playlist = client.get_playlist(nd_ids.unwrap(playlist_id) or playlist_id)
    if not playlist:
        raise SyncError("Navidrome-Playlist nicht gefunden")
    return playlist.get("name") or "", playlist.get("tracks") or []


def _tracks_jellyfin(playlist_id: str) -> tuple[str, list[dict]]:
    with JellyfinClient() as client:
        playlist = client.playlist(playlist_id)
    return playlist.get("name") or "", playlist.get("tracks") or []


def load_tracks(backend: str, playlist_id: str) -> tuple[str, list[dict]]:
    if backend == "musicplay":
        return _tracks_musicplay(playlist_id)
    if backend == "navidrome":
        return _tracks_navidrome(playlist_id)
    if backend == "jellyfin":
        return _tracks_jellyfin(playlist_id)
    raise SyncError("Unbekannte Quelle")


def _match_navidrome(track: dict) -> str:
    found = nd_match.resolve(track) or nd_match.find_live(track)
    if found and found.get("id"):
        return str(nd_ids.unwrap(str(found["id"])) or found["id"])
    return ""


def _match_jellyfin(track: dict) -> str:
    with JellyfinClient() as client:
        found = client.find_track(track)
    return str(found.get("id") or "") if found else ""


def _match_musicplay(track: dict) -> str:
    navidrome_id = str(track.get("navidromeId") or "")
    video_id = str(track.get("id") or "")
    if video_id.startswith("nd:"):
        return video_id
    with session_scope() as session:
        if navidrome_id:
            link = repo.navidrome_link_by_song(session, navidrome_id)
            if link and link.get("video_id"):
                return str(link["video_id"])
        if video_id and repo.get_track(session, video_id):
            return video_id
        if navidrome_id:
            return nd_ids.wrap(navidrome_id)
    if navidrome_id:
        return nd_ids.wrap(navidrome_id)
    return video_id


def _ensure_navidrome_playlist(name: str, target_id: str | None) -> str:
    if target_id:
        return nd_ids.unwrap(target_id) or target_id
    with NavidromeClient() as client:
        for item in client.playlists():
            if (item.get("name") or "").casefold() == name.casefold():
                return str(item.get("navidromeId") or "").replace("nd:", "")
        created = client.create_playlist(name, [])
    if not created:
        raise SyncError("Navidrome-Playlist konnte nicht angelegt werden")
    return created


def _ensure_jellyfin_playlist(name: str, target_id: str | None) -> str:
    with JellyfinClient() as client:
        if target_id:
            return target_id
        existing = client.find_playlist_by_name(name)
        if existing:
            return existing["id"]
        return client.create_playlist(name)


def _ensure_musicplay_playlist(name: str, target_id: str | None) -> int:
    if target_id:
        return int(target_id)
    with session_scope() as session:
        for playlist in repo.list_playlists(session):
            if (playlist.name or "").casefold() == name.casefold():
                return int(playlist.id)
        created = repo.create_playlist(session, name, [])
        session.flush()
        return int(created.id)


def _existing_navidrome_ids(playlist_id: str) -> set[str]:
    with NavidromeClient() as client:
        playlist = client.get_playlist(playlist_id) or {}
    return {
        str(track.get("navidromeId") or nd_ids.unwrap(track.get("id")) or "")
        for track in playlist.get("tracks") or []
        if track.get("navidromeId") or track.get("id")
    }


def _existing_jellyfin_ids(playlist_id: str) -> set[str]:
    with JellyfinClient() as client:
        playlist = client.playlist(playlist_id)
    return {str(track.get("id") or "") for track in playlist.get("tracks") or [] if track.get("id")}


def _existing_musicplay_ids(playlist_id: int) -> set[str]:
    with session_scope() as session:
        return set(repo.playlist_track_ids(session, playlist_id))


def copy_one(*, source: str, source_id: str, target: str, target_id: str | None = None) -> dict:
    source = (source or "").strip().casefold()
    target = (target or "").strip().casefold()
    if source not in BACKENDS or target not in BACKENDS:
        raise SyncError("Quelle und Ziel müssen Music Play, Navidrome oder Jellyfin sein.")
    if source == target:
        raise SyncError("Quelle und Ziel dürfen nicht gleich sein.")
    if target == "navidrome" and not navidrome_config.configured():
        raise SyncError("Navidrome ist nicht konfiguriert")
    if (source == "jellyfin" or target == "jellyfin") and not jellyfin_config.configured():
        raise SyncError("Jellyfin ist nicht konfiguriert")

    name, tracks = load_tracks(source, source_id)
    added = skipped = missing = 0
    errors: list[str] = []
    matched_ids: list[str] = []

    for track in tracks:
        try:
            if target == "navidrome":
                found = _match_navidrome(track)
            elif target == "jellyfin":
                found = _match_jellyfin(track)
            else:
                found = _match_musicplay(track)
        except Exception as exc:
            errors.append(str(exc))
            missing += 1
            continue
        if found:
            matched_ids.append(found)
        else:
            missing += 1

    if target == "navidrome":
        playlist_id = _ensure_navidrome_playlist(name, target_id)
        existing = _existing_navidrome_ids(playlist_id)
        new_ids = [item for item in matched_ids if item not in existing]
        skipped = len(matched_ids) - len(new_ids)
        if new_ids:
            navidrome.add_songs_to_playlist(playlist_id, new_ids)
        added = len(new_ids)
        dest = playlist_id
    elif target == "jellyfin":
        playlist_id = _ensure_jellyfin_playlist(name, target_id)
        existing = _existing_jellyfin_ids(playlist_id)
        new_ids = [item for item in matched_ids if item not in existing]
        skipped = len(matched_ids) - len(new_ids)
        if new_ids:
            with JellyfinClient() as client:
                client.add_items(playlist_id, new_ids)
        added = len(new_ids)
        dest = playlist_id
    else:
        playlist_id = _ensure_musicplay_playlist(name, target_id)
        existing = _existing_musicplay_ids(playlist_id)
        new_ids = [item for item in matched_ids if item not in existing]
        skipped = len(matched_ids) - len(new_ids)
        if new_ids:
            with session_scope() as session:
                repo.append_playlist_tracks(session, playlist_id, new_ids)
        added = len(new_ids)
        dest = str(playlist_id)

    return {
        "success": True,
        "source": source,
        "target": target,
        "name": name,
        "added": added,
        "skipped": skipped,
        "missing": missing,
        "playlistId": dest,
        "errors": errors[:8],
    }


def start_sync(*, source: str, source_ids: list[str], target: str) -> dict:
    ids = [item for item in (source_ids or []) if str(item).strip()]
    if not ids:
        raise SyncError("Mindestens eine Playlist wählen.")
    job_id = hub_jobs.create(
        {
            "type": "playlist_sync",
            "artist": "",
            "title": f"{len(ids)} Playlists",
            "total": len(ids),
            "source": source,
            "target": target,
        }
    )

    def worker() -> None:
        results = []
        hub_jobs.update(job_id, status="running", message="Sync läuft")
        try:
            for index, playlist_id in enumerate(ids, start=1):
                hub_jobs.update(job_id, current=index, message=f"{index}/{len(ids)}")
                try:
                    results.append(copy_one(source=source, source_id=playlist_id, target=target))
                except Exception as exc:
                    logger.warning("Playlist-Sync {} → {} fehlgeschlagen: {}", source, target, exc)
                    results.append({"success": False, "error": str(exc), "source": source, "target": target})
            failed = sum(1 for item in results if not item.get("success"))
            added = sum(int(item.get("added") or 0) for item in results)
            status = "error" if failed == len(results) else "done"
            message = f"{len(results) - failed} Playlists, {added} Titel ergänzt"
            if failed:
                message += f", {failed} fehlgeschlagen"
            hub_jobs.update(job_id, status=status, results=results, message=message, error=None if status == "done" else message)
        except Exception as exc:
            hub_jobs.update(job_id, status="error", error=str(exc), message=str(exc), results=results)

    threading.Thread(target=worker, daemon=True, name=f"playlist-sync-{job_id}").start()
    return {"success": True, "status": "accepted", "job_id": job_id, "total": len(ids), "message": f"Sync gestartet: {len(ids)} Playlists."}
