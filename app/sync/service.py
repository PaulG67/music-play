"""Copy playlist membership between Music Play, Navidrome and Jellyfin."""

from __future__ import annotations

import threading
import time

from app.core import auth_store
from app.core.logging import logger
from app.db import repo
from app.db.database import session_scope
from app.hub import jobs as hub_jobs
from app.jellyfin import config as jellyfin_config
from app.jellyfin.client import JellyfinClient, JellyfinError
from app.navidrome import bridge as navidrome
from app.navidrome import config as navidrome_config
from app.navidrome import context as nd_context
from app.navidrome import ids as nd_ids
from app.navidrome import match as nd_match
from app.navidrome.client import NavidromeClient
from app.sync import config as sync_config
from app.sync.merge import membership_updates, merge_membership, playlist_slug, track_key

BACKENDS = ("musicplay", "navidrome", "jellyfin")
BACKEND_LABELS = {"musicplay": "Music Play", "navidrome": "Navidrome", "jellyfin": "Jellyfin"}
_mirror_lock = threading.Lock()
_mirror_active = False
_started_at = time.time()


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
        name = playlist.name
        local_id = playlist.id
    tracks = navidrome.hydrate_playlist(local_id)
    return name, tracks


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


def _find_jellyfin_playlist(name: str, target_id: str | None) -> str:
    if target_id:
        return str(target_id)
    with JellyfinClient() as client:
        existing = client.find_playlist_by_name(name)
        return str(existing["id"]) if existing else ""


def _ensure_jellyfin_playlist(name: str, target_id: str | None) -> str:
    found = _find_jellyfin_playlist(name, target_id)
    if found:
        return found
    with JellyfinClient() as client:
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


def available_backends(selected: list[str] | None = None) -> list[str]:
    wanted = [item.strip().casefold() for item in (selected or BACKENDS) if item]
    out = []
    for backend in BACKENDS:
        if backend not in wanted:
            continue
        if backend == "musicplay":
            out.append(backend)
        elif backend == "navidrome" and navidrome_config.configured():
            out.append(backend)
        elif backend == "jellyfin" and jellyfin_config.configured():
            out.append(backend)
    return out


class _Matchers:
    def __init__(self) -> None:
        self._library: list[dict] | None = None
        self._nd_ready = False
        self._jf: JellyfinClient | None = None
        self._mp_cache: dict[str, str] = {}
        self._nd_cache: dict[str, str] = {}
        self._jf_cache: dict[str, str] = {}

    def close(self) -> None:
        if self._jf is not None:
            self._jf.close()
            self._jf = None

    def library(self) -> list[dict]:
        if self._library is None:
            with session_scope() as session:
                by_id = {item["id"]: item for item in repo.library_tracks(session)}
                for playlist in repo.list_playlists(session):
                    for track in navidrome.hydrate_playlist(playlist.id):
                        by_id.setdefault(track["id"], track)
                self._library = list(by_id.values())
        return self._library

    def musicplay(self, track: dict) -> str:
        key = track_key(track)
        if not key:
            return ""
        if key in self._mp_cache:
            return self._mp_cache[key]
        found = nd_match.pick(track, self.library())
        if found and found.get("id"):
            self._mp_cache[key] = str(found["id"])
            return self._mp_cache[key]
        video_id = str(track.get("id") or "")
        if video_id.startswith("nd:"):
            self._mp_cache[key] = video_id
            return video_id
        navidrome_id = str(track.get("navidromeId") or "") or self.navidrome(track)
        if navidrome_id:
            wrapped = nd_ids.wrap(navidrome_id)
            self._mp_cache[key] = wrapped
            return wrapped
        self._mp_cache[key] = ""
        return ""

    def navidrome(self, track: dict) -> str:
        key = track_key(track)
        if not key:
            return ""
        if key in self._nd_cache:
            return self._nd_cache[key]
        if not navidrome_config.configured():
            self._nd_cache[key] = ""
            return ""
        nid = str(track.get("navidromeId") or "").replace("nd:", "")
        tid = str(track.get("id") or "")
        if nid:
            self._nd_cache[key] = nid
            return nid
        if tid.startswith("nd:"):
            value = nd_ids.unwrap(tid) or tid[3:]
            self._nd_cache[key] = value
            return value
        if not self._nd_ready:
            nd_match.refresh_index()
            self._nd_ready = True
        found = nd_match.find_in_index(track) or nd_match.find_live(track)
        value = ""
        if found and found.get("id"):
            value = str(nd_ids.unwrap(str(found["id"])) or found["id"]).replace("nd:", "")
        self._nd_cache[key] = value
        return value

    def jellyfin(self, track: dict) -> str:
        key = track_key(track)
        if not key:
            return ""
        if key in self._jf_cache:
            return self._jf_cache[key]
        if not jellyfin_config.configured():
            self._jf_cache[key] = ""
            return ""
        if str(track.get("source") or "") == "jellyfin" and track.get("id"):
            self._jf_cache[key] = str(track["id"])
            return self._jf_cache[key]
        if self._jf is None:
            self._jf = JellyfinClient()
        found = self._jf.find_track(track)
        self._jf_cache[key] = str(found.get("id") or "") if found else ""
        return self._jf_cache[key]

    def match(self, backend: str, track: dict) -> str:
        if backend == "musicplay":
            return self.musicplay(track)
        if backend == "navidrome":
            return self.navidrome(track)
        if backend == "jellyfin":
            return self.jellyfin(track)
        return ""


def _remember_musicplay_track(track_id: str, sample: dict) -> None:
    with session_scope() as session:
        if repo.get_track(session, track_id):
            return
    navidrome_id = str(sample.get("navidromeId") or nd_ids.unwrap(track_id) or "")
    if navidrome_id:
        navidrome.remember_song(navidrome_id, sample)
        wrapped = nd_ids.wrap(navidrome_id)
        if wrapped == track_id:
            return
    with session_scope() as session:
        if repo.get_track(session, track_id):
            return
        repo.upsert_track(
            session,
            {
                "id": track_id,
                "title": sample.get("title") or "",
                "artist": sample.get("artist") or "",
                "album": sample.get("album") or "",
                "duration": sample.get("duration") or 0,
                "thumbnail": sample.get("thumbnail") or None,
            },
        )


def _safe_tracks(backend: str, playlist_id: str) -> tuple[str, list[dict]]:
    try:
        return load_tracks(backend, playlist_id)
    except Exception as exc:
        logger.warning("Playlist {}/{} nicht lesbar: {}", backend, playlist_id, exc)
        return "", []


def _group_catalog(data: dict, backends: list[str]) -> dict[str, dict[str, dict]]:
    groups: dict[str, dict[str, dict]] = {}
    for backend in backends:
        for item in data.get(backend) or []:
            slug = playlist_slug(item.get("name"))
            if not slug:
                continue
            groups.setdefault(slug, {})[backend] = item
    return groups


def _display_name(group: dict[str, dict], slug: str) -> str:
    for backend in BACKENDS:
        item = group.get(backend)
        if item and item.get("name"):
            return str(item["name"])
    return slug


def _selected_slugs(groups: dict[str, dict], wanted_names: list[str] | None) -> list[str]:
    names = [str(item) for item in (wanted_names or []) if str(item).strip()]
    if not names or "all" in {item.strip().casefold() for item in names}:
        return sorted(groups)
    wanted = {playlist_slug(item) for item in names}
    return sorted(slug for slug in groups if slug in wanted)


def _track_label(track: dict, key: str) -> dict:
    title = str((track or {}).get("title") or "")
    artist = str((track or {}).get("artist") or "")
    if not title and "|" in key:
        artist, title = key.split("|", 1)
    return {"key": key, "title": title or "Titel", "artist": artist}


def _load_group_state(group: dict[str, dict], backends: list[str]) -> tuple[dict[str, dict], list[list[str]], dict[str, dict]]:
    samples: dict[str, dict] = {}
    currents: list[list[str]] = []
    per: dict[str, dict] = {}
    for backend in backends:
        item = group.get(backend)
        if not item:
            continue
        _title, tracks = _safe_tracks(backend, str(item.get("id") or ""))
        keys: list[str] = []
        for track in tracks:
            key = track_key(track)
            if not key:
                continue
            keys.append(key)
            samples.setdefault(key, track)
        currents.append(keys)
        per[backend] = {"id": str(item.get("id") or ""), "keys": keys}
    return samples, currents, per


def _apply_musicplay(name: str, playlist_id: str | None, desired: list[str], samples: dict[str, dict], matchers: _Matchers, removals: bool) -> dict:
    dest = _ensure_musicplay_playlist(name, playlist_id)
    current_tracks = navidrome.hydrate_playlist(dest)
    with session_scope() as session:
        current_ids = repo.playlist_track_ids(session, dest)
    key_by_id = {track["id"]: track_key(track) for track in current_tracks}
    have: dict[str, str] = {}
    for track in current_tracks:
        key = track_key(track)
        if key:
            have.setdefault(key, track["id"])
    desired_set = set(desired)
    ordered: list[str] = []
    seen: set[str] = set()
    for track_id in current_ids:
        key = key_by_id.get(track_id)
        if removals and key and key not in desired_set:
            continue
        if track_id in seen:
            continue
        ordered.append(track_id)
        seen.add(track_id)
    present_keys = {key_by_id.get(track_id) for track_id in ordered if key_by_id.get(track_id)}
    added = missing = 0
    for key in desired:
        if key in present_keys:
            continue
        existing = have.get(key)
        if existing and existing not in seen:
            ordered.append(existing)
            seen.add(existing)
            present_keys.add(key)
            continue
        sample = samples.get(key) or {}
        found = matchers.musicplay(sample)
        if found:
            _remember_musicplay_track(found, sample)
        if not found:
            missing += 1
            continue
        if found in seen:
            present_keys.add(key)
            continue
        ordered.append(found)
        seen.add(found)
        present_keys.add(key)
        added += 1
    removed = 0 if not removals else len([track_id for track_id in current_ids if track_id not in seen])
    with session_scope() as session:
        repo.replace_playlist_tracks(session, dest, ordered)
    return {"added": added, "removed": removed, "missing": missing, "playlistId": str(dest)}


def _apply_navidrome(name: str, playlist_id: str | None, desired: list[str], samples: dict[str, dict], matchers: _Matchers, removals: bool) -> dict:
    dest = _ensure_navidrome_playlist(name, playlist_id)
    _, tracks = _safe_tracks("navidrome", dest)
    present: set[str] = set()
    for index, track in enumerate(tracks):
        key = track_key(track)
        if key:
            present.add(key)
    to_add, to_drop = membership_updates(present, desired, removals=removals)
    indexes = [
        index
        for index, track in enumerate(tracks)
        if track_key(track) in set(to_drop)
    ]
    if indexes:
        navidrome.remove_songs_from_playlist(dest, indexes=sorted(set(indexes), reverse=True))
        present -= set(to_drop)
    new_ids: list[str] = []
    missing = 0
    for key in to_add:
        found = matchers.navidrome(samples.get(key) or {})
        if found:
            new_ids.append(found)
            present.add(key)
        else:
            missing += 1
    if new_ids:
        navidrome.add_songs_to_playlist(dest, new_ids)
    return {"added": len(new_ids), "removed": len(indexes), "missing": missing, "playlistId": dest}


def _apply_jellyfin(name: str, playlist_id: str | None, desired: list[str], samples: dict[str, dict], matchers: _Matchers, removals: bool) -> dict:
    dest = _find_jellyfin_playlist(name, playlist_id)
    tracks: list[dict] = []
    if dest:
        _, tracks = _safe_tracks("jellyfin", dest)
    present: set[str] = set()
    entry_by_key: dict[str, str] = {}
    for track in tracks:
        key = track_key(track)
        if not key:
            continue
        present.add(key)
        entry = str(track.get("playlistItemId") or "")
        if entry:
            entry_by_key.setdefault(key, entry)
    to_add, to_drop = membership_updates(present, desired, removals=removals)
    new_ids: list[str] = []
    missing = 0
    for key in to_add:
        found = matchers.jellyfin(samples.get(key) or {})
        if found:
            new_ids.append(found)
            present.add(key)
        else:
            missing += 1
    if not dest:
        if not new_ids:
            return {"added": 0, "removed": 0, "missing": missing, "playlistId": ""}
        with JellyfinClient() as client:
            dest = client.create_playlist(name, new_ids)
            if client._playlist_item_count(dest) > 0:
                return {"added": len(new_ids), "removed": 0, "missing": missing, "playlistId": dest}
    drop = [entry_by_key[key] for key in to_drop if entry_by_key.get(key)]
    if drop:
        with JellyfinClient() as client:
            client.remove_items(dest, drop)
    if new_ids:
        with JellyfinClient() as client:
            client.add_items(dest, new_ids)
    return {"added": len(new_ids), "removed": len(drop), "missing": missing, "playlistId": dest}


def _apply_backend(backend: str, name: str, playlist_id: str | None, desired: list[str], samples: dict[str, dict], matchers: _Matchers, removals: bool) -> dict:
    if backend == "musicplay":
        return _apply_musicplay(name, playlist_id, desired, samples, matchers, removals)
    if backend == "navidrome":
        return _apply_navidrome(name, playlist_id, desired, samples, matchers, removals)
    if backend == "jellyfin":
        return _apply_jellyfin(name, playlist_id, desired, samples, matchers, removals)
    raise SyncError("Unbekanntes Ziel")


def mirror_one(*, name: str, group: dict[str, dict], backends: list[str], matchers: _Matchers, removals: bool) -> dict:
    samples, currents, per = _load_group_state(group, backends)
    snapshot = sync_config.snapshot_for(name)
    desired = merge_membership(snapshot, currents, removals=removals)
    results = []
    added = removed = missing = 0
    for backend in backends:
        target_id = str((per.get(backend) or {}).get("id") or "") or None
        try:
            result = _apply_backend(backend, name, target_id, desired, samples, matchers, removals)
            results.append({"backend": backend, **result})
            added += int(result.get("added") or 0)
            removed += int(result.get("removed") or 0)
            missing += int(result.get("missing") or 0)
        except Exception as exc:
            logger.warning("Playlist-Abgleich {} auf {} fehlgeschlagen: {}", name, backend, exc)
            results.append({"backend": backend, "success": False, "error": str(exc)})
    sync_config.save_snapshot(name, desired)
    return {
        "success": True,
        "name": name,
        "added": added,
        "removed": removed,
        "missing": missing,
        "count": len(desired),
        "results": results,
    }


def plan_mirror(*, backends: list[str] | None = None, names: list[str] | None = None) -> dict:
    cfg = sync_config.load().get("mirror") or {}
    selected = available_backends(backends if backends is not None else cfg.get("backends"))
    if len(selected) < 2:
        raise SyncError("Mindestens zwei Server brauchen eine Verbindung (Music Play plus Navidrome oder Jellyfin).")
    wanted_names = [str(item) for item in (names if names is not None else cfg.get("playlists") or ["all"]) if str(item).strip()]
    token = nd_context.bind(auth_store.navidrome_credentials(auth_store.username()))
    try:
        data = catalog()
        groups = _group_catalog(data, selected)
        slugs = _selected_slugs(groups, wanted_names)
        if not slugs:
            raise SyncError("Keine Playlists zum Abgleichen.")
        additions: list[dict] = []
        removals: list[dict] = []
        for slug in slugs:
            display = _display_name(groups[slug], slug)
            samples, currents, per = _load_group_state(groups[slug], selected)
            snapshot = sync_config.snapshot_for(display)
            desired_add = set(merge_membership(snapshot, currents, removals=False))
            desired_drop = set(merge_membership(snapshot, currents, removals=True))
            for backend in selected:
                have = set((per.get(backend) or {}).get("keys") or [])
                label = BACKEND_LABELS.get(backend, backend)
                for key in desired_add:
                    if key in have:
                        continue
                    sample = samples.get(key) or {}
                    additions.append({"playlist": display, "backend": backend, "backendLabel": label, **_track_label(sample, key)})
                for key in have:
                    if key in desired_drop:
                        continue
                    sample = samples.get(key) or {}
                    removals.append({"playlist": display, "backend": backend, "backendLabel": label, **_track_label(sample, key)})
        return {
            "backends": selected,
            "playlistCount": len(slugs),
            "addCount": len(additions),
            "removeCount": len(removals),
            "additions": additions[:40],
            "removals": removals[:40],
        }
    finally:
        nd_context.reset(token)


def start_mirror(
    *,
    backends: list[str] | None = None,
    names: list[str] | None = None,
    propagate_removals: bool | None = None,
) -> dict:
    global _mirror_active
    cfg = sync_config.load().get("mirror") or {}
    selected = available_backends(backends if backends is not None else cfg.get("backends"))
    if len(selected) < 2:
        raise SyncError("Mindestens zwei Server brauchen eine Verbindung (Music Play plus Navidrome oder Jellyfin).")
    removals = bool(propagate_removals)
    wanted_names = [str(item) for item in (names if names is not None else cfg.get("playlists") or ["all"]) if str(item).strip()]
    with _mirror_lock:
        if _mirror_active:
            raise SyncError("Ein Abgleich läuft bereits.")
        _mirror_active = True
    try:
        job_id = hub_jobs.create(
            {
                "type": "playlist_sync",
                "artist": "",
                "title": "Untereinander abgleichen",
                "total": 1,
                "source": "+".join(selected),
                "target": "all",
            }
        )
    except Exception:
        with _mirror_lock:
            _mirror_active = False
        raise

    def worker() -> None:
        try:
            run_mirror(
                backends=selected,
                names=wanted_names,
                propagate_removals=removals,
                job_id=job_id,
                already_locked=True,
            )
        except Exception as exc:
            hub_jobs.update(job_id, status="error", error=str(exc), message=str(exc))
        finally:
            with _mirror_lock:
                _mirror_active = False

    threading.Thread(target=worker, daemon=True, name=f"playlist-mirror-{job_id}").start()
    return {
        "success": True,
        "status": "accepted",
        "job_id": job_id,
        "mode": "mirror",
        "message": "Abgleich gestartet. Änderungen an einer Stelle landen auf allen verbundenen Servern.",
    }


def _playlist_selected(name: str, wanted_names: list[str] | None) -> bool:
    names = [str(item) for item in (wanted_names or []) if str(item).strip()]
    if not names or "all" in {item.strip().casefold() for item in names}:
        return True
    return playlist_slug(name) in {playlist_slug(item) for item in names}


def run_mirror(
    *,
    backends: list[str] | None = None,
    names: list[str] | None = None,
    propagate_removals: bool | None = None,
    job_id: str | None = None,
    already_locked: bool = False,
) -> dict:
    global _mirror_active
    cfg = sync_config.load().get("mirror") or {}
    selected = available_backends(backends if backends is not None else cfg.get("backends"))
    if len(selected) < 2:
        raise SyncError("Mindestens zwei Server brauchen eine Verbindung (Music Play plus Navidrome oder Jellyfin).")
    removals = bool(cfg.get("propagate_removals") if propagate_removals is None else propagate_removals)
    wanted_names = [str(item) for item in (names if names is not None else cfg.get("playlists") or ["all"]) if str(item).strip()]
    if not already_locked:
        with _mirror_lock:
            if _mirror_active:
                raise SyncError("Ein Abgleich läuft bereits.")
            _mirror_active = True
    token = nd_context.bind(auth_store.navidrome_credentials(auth_store.username()))
    matchers = _Matchers()
    results = []
    if job_id:
        hub_jobs.update(job_id, status="running", message="Playlists werden abgeglichen")
    try:
        data = catalog()
        groups = _group_catalog(data, selected)
        slugs = _selected_slugs(groups, wanted_names)
        if job_id:
            hub_jobs.update(job_id, total=max(len(slugs), 1))
        if not slugs:
            raise SyncError("Keine Playlists zum Abgleichen.")
        for index, slug in enumerate(slugs, start=1):
            display = _display_name(groups[slug], slug)
            if job_id:
                hub_jobs.update(job_id, current=index, message=f"{index}/{len(slugs)} · {display}")
            try:
                results.append(
                    mirror_one(
                        name=display,
                        group=groups[slug],
                        backends=selected,
                        matchers=matchers,
                        removals=removals,
                    )
                )
            except Exception as exc:
                logger.warning("Playlist-Abgleich '{}' fehlgeschlagen: {}", display, exc)
                results.append({"success": False, "name": display, "error": str(exc)})
        failed = sum(1 for item in results if not item.get("success"))
        added = sum(int(item.get("added") or 0) for item in results)
        removed = sum(int(item.get("removed") or 0) for item in results)
        status = "error" if failed == len(results) else "done"
        message = f"{len(results) - failed} Playlists, {added} ergänzt, {removed} entfernt"
        if failed:
            message += f", {failed} fehlgeschlagen"
        if job_id:
            hub_jobs.update(job_id, status=status, results=results, message=message, error=None if status == "done" else message)
        sync_config.mark_mirror_run()
        return {"success": status == "done", "results": results, "message": message, "added": added, "removed": removed}
    except Exception as exc:
        if job_id:
            hub_jobs.update(job_id, status="error", error=str(exc), message=str(exc), results=results)
        raise
    finally:
        matchers.close()
        nd_context.reset(token)
        if not already_locked:
            with _mirror_lock:
                _mirror_active = False


def sync_playlist_now(name: str) -> dict | None:
    """Mirror one playlist immediately using the saved sync settings."""
    display = (name or "").strip()
    if not display:
        return None
    cfg = sync_config.load().get("mirror") or {}
    selected = available_backends(cfg.get("backends"))
    if len(selected) < 2:
        return None
    if not _playlist_selected(display, cfg.get("playlists") or ["all"]):
        return None
    deadline = time.time() + 90
    while True:
        with _mirror_lock:
            busy = _mirror_active
        if not busy:
            break
        if time.time() >= deadline:
            logger.warning("Playlist-Abgleich für {} wartet zu lange auf den laufenden Sync", display)
            return None
        time.sleep(0.4)
    try:
        return run_mirror(
            backends=selected,
            names=[display],
            propagate_removals=bool(cfg.get("propagate_removals")),
        )
    except SyncError as exc:
        if "läuft bereits" in str(exc):
            return sync_playlist_now(display)
        logger.warning("Playlist-Abgleich für {} fehlgeschlagen: {}", display, exc)
        return None
    except Exception as exc:
        logger.warning("Playlist-Abgleich für {} fehlgeschlagen: {}", display, exc)
        return None


def _tick_mirror() -> None:
    cfg = sync_config.load().get("mirror") or {}
    minutes = int(cfg.get("interval_minutes") or 0)
    if minutes <= 0:
        return
    last = float(cfg.get("last_run") or 0)
    origin = last or _started_at
    if time.time() - origin < minutes * 60:
        return
    if _mirror_active:
        return
    start_mirror(propagate_removals=False)


def _mirror_loop() -> None:
    while True:
        time.sleep(45)
        try:
            _tick_mirror()
        except SyncError:
            pass
        except Exception as exc:
            logger.warning("Playlist-Abgleich im Hintergrund: {}", exc)


def start_background() -> None:
    threading.Thread(target=_mirror_loop, daemon=True, name="playlist-mirror").start()
