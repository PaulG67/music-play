"""High-level Navidrome operations used by the web API and the streamer."""

from __future__ import annotations

import threading

from fastapi.concurrency import run_in_threadpool

from app.core.logging import logger
from app.db import repo
from app.db.database import session_scope
from app.navidrome import config
from app.navidrome import ids as nd_ids
from app.navidrome import match as nd_match
from app.navidrome.client import NavidromeClient, NavidromeError
from app.navidrome.importer import get_job, start_job, start_replace_job
from app.navidrome import quality as nd_quality
from app.services import catalog

_warmed = False
_warm_lock = threading.Lock()


def configured() -> bool:
    return config.configured()


def status() -> dict:
    view = config.public_view()
    empty = {
        **view,
        "reachable": False,
        "version": "",
        "indexed": 0,
        "playlistCount": 0,
        "error": "",
    }
    if not view["configured"]:
        return empty
    try:
        with NavidromeClient() as client:
            ping = client.ping()
            playlists = client.playlists()
        return {
            **view,
            "reachable": True,
            "version": ping.get("version") or "",
            "indexed": nd_match.index_size(),
            "playlistCount": len(playlists),
            "error": "",
        }
    except Exception as exc:
        logger.debug("Navidrome-Status: {}", exc)
        return {**empty, "error": str(exc)}


def test_connection(url: str, username: str, password: str) -> dict:
    trial = {
        **config.load(),
        "url": (url or "").rstrip("/"),
        "username": username,
        "password": password,
    }
    with NavidromeClient(trial) as client:
        ping = client.ping()
        names: list[str] = []
        count = 0
        try:
            playlists = client.playlists()
            count = len(playlists)
            names = [item.get("name") or "" for item in playlists[:8]]
        except Exception as exc:
            logger.debug("Playlists beim Verbindungstest: {}", exc)
        return {
            "ok": True,
            "reachable": True,
            "type": ping.get("type") or "navidrome",
            "version": ping.get("version") or "",
            "playlistCount": count,
            "playlists": names,
        }


def save_connection(payload: dict) -> dict:
    saved = config.save(payload)
    nd_match.refresh_index(force=True)
    return saved


def warm_index() -> None:
    global _warmed
    with _warm_lock:
        if _warmed or not config.configured():
            return
        _warmed = True
    threading.Thread(target=nd_match.refresh_index, kwargs={"force": True}, daemon=True, name="nd-index").start()


def reload_index() -> None:
    global _warmed
    if not config.configured():
        return
    with _warm_lock:
        _warmed = True
    threading.Thread(target=nd_match.refresh_index, kwargs={"force": True}, daemon=True, name="nd-index").start()


def enrich_items(items: list[dict], kind: str | None = None) -> list[dict]:
    if not items:
        return items
    songs = [item for item in items if (kind or item.get("kind") or "song") == "song"]
    if not songs or not config.configured():
        return items
    enriched = {id(orig): updated for orig, updated in zip(songs, nd_match.enrich(songs))}
    return [enriched.get(id(item), item) for item in items]


def navidrome_id_for(track: dict | str) -> str | None:
    if isinstance(track, str):
        if nd_ids.is_navidrome(track):
            return nd_ids.unwrap(track)
        with session_scope() as session:
            link = repo.get_navidrome_link(session, track)
        return link["navidrome_id"] if link else None

    if track.get("navidromeId"):
        return str(track["navidromeId"])
    video_id = track.get("id") or ""
    if nd_ids.is_navidrome(video_id):
        return nd_ids.unwrap(video_id)
    with session_scope() as session:
        link = repo.get_navidrome_link(session, video_id)
    return link["navidrome_id"] if link else None


def resolve_video(video_id: str) -> str | None:
    """Known mapping, or a live/index match against Navidrome."""
    found = navidrome_id_for(video_id)
    if found:
        return found
    if nd_ids.is_navidrome(video_id) or not config.configured():
        return nd_ids.unwrap(video_id)
    with session_scope() as session:
        track = repo.get_track(session, video_id)
    if not track:
        return None
    matched = nd_match.resolve(track)
    return str(matched["id"]) if matched and matched.get("id") else None


def stream_url(song_id: str) -> str:
    with NavidromeClient() as client:
        return client.stream_url(song_id)


def cover_url(cover_id: str, size: int = 544) -> str:
    with NavidromeClient() as client:
        return client.cover_url(cover_id, size)


async def library() -> dict:
    if not config.configured():
        return {"configured": False, "albums": [], "playlists": [], "recent": [], "artists": []}

    def load() -> dict:
        albums: list = []
        playlists: list = []
        recent: list = []
        errors: list[str] = []
        with NavidromeClient() as client:
            try:
                albums = client.album_list("recent", size=24)
            except Exception as exc:
                errors.append(str(exc))
                logger.warning("Navidrome-Alben: {}", exc)
            try:
                playlists = client.playlists()
            except Exception as exc:
                errors.append(str(exc))
                logger.warning("Navidrome-Playlists: {}", exc)
            try:
                recent = client.album_list("newest", size=12)
            except Exception as exc:
                logger.debug("Navidrome-Neuheiten: {}", exc)
        result = {
            "configured": True,
            "albums": albums,
            "playlists": playlists,
            "recent": recent,
            "artists": [],
        }
        if errors and not playlists:
            result["error"] = errors[0]
        return result

    try:
        return await run_in_threadpool(load)
    except Exception as exc:
        logger.warning("Navidrome-Bibliothek: {}", exc)
        return {"configured": True, "error": str(exc), "albums": [], "playlists": [], "recent": [], "artists": []}


async def playlist_catalog() -> dict:
    """Playlists only — used by the download picker so the library scan cannot stall it."""
    if not config.configured():
        return {"configured": False, "playlists": []}

    def load() -> list:
        with NavidromeClient() as client:
            return client.playlists()

    try:
        playlists = await run_in_threadpool(load)
        return {"configured": True, "playlists": playlists}
    except Exception as exc:
        logger.warning("Navidrome-Playlists: {}", exc)
        return {"configured": True, "error": str(exc), "playlists": []}


async def search(query: str, limit: int = 20) -> dict:
    if not query.strip() or not config.configured():
        return {"songs": [], "albums": [], "artists": []}

    def load() -> dict:
        with NavidromeClient() as client:
            return client.search(query, songs=limit, albums=8, artists=8)

    try:
        return await run_in_threadpool(load)
    except NavidromeError as exc:
        logger.debug("Navidrome-Suche: {}", exc)
        return {"songs": [], "albums": [], "artists": []}


async def get_album(album_id: str) -> dict | None:
    raw = nd_ids.unwrap(album_id) or album_id
    def load() -> dict | None:
        with NavidromeClient() as client:
            return client.get_album(raw)

    try:
        return await run_in_threadpool(load)
    except NavidromeError:
        return None


async def get_artist(artist_id: str) -> dict | None:
    raw = nd_ids.unwrap(artist_id) or artist_id
    def load() -> dict | None:
        with NavidromeClient() as client:
            return client.get_artist(raw)

    try:
        return await run_in_threadpool(load)
    except NavidromeError:
        return None


async def get_playlist(playlist_id: str) -> dict | None:
    raw = nd_ids.unwrap(playlist_id) or playlist_id
    def load() -> dict | None:
        with NavidromeClient() as client:
            return client.get_playlist(raw)

    try:
        return await run_in_threadpool(load)
    except NavidromeError:
        return None


def _navidrome_song_ids(tracks: list[dict]) -> list[str]:
    ids = []
    for track in nd_match.enrich(tracks, live_limit=12):
        song_id = track.get("navidromeId")
        if song_id:
            ids.append(str(song_id))
    return ids


def remember_song(navidrome_id: str, song: dict | None = None) -> str:
    """Store a Navidrome song in the local tracks table so playlists can show it."""
    raw = nd_ids.unwrap(navidrome_id) or (navidrome_id or "").strip()
    if not raw:
        return ""
    track_id = nd_ids.wrap(raw)
    payload = dict(song or {})
    with session_scope() as session:
        existing = repo.get_track(session, track_id)
    if existing and str(existing.get("title") or "").strip() and not str(payload.get("title") or "").strip():
        return track_id
    if not str(payload.get("title") or "").strip() and config.configured():
        try:
            with NavidromeClient() as client:
                fetched = client.get_song(raw) or {}
            payload = {**fetched, **{key: value for key, value in payload.items() if value not in (None, "", 0)}}
        except Exception as exc:
            logger.debug("Navidrome-Titel {} nicht geladen: {}", raw, exc)
    payload["id"] = track_id
    if str(payload.get("title") or "").strip() or str(payload.get("artist") or "").strip():
        with session_scope() as session:
            repo.upsert_track(session, payload)
    return track_id


def hydrate_track_ids(track_ids: list[str]) -> None:
    wanted = [str(item) for item in track_ids if str(item).strip()]
    if not wanted:
        return
    with session_scope() as session:
        known = repo.get_tracks(session, wanted)
    missing = [nd_ids.unwrap(track_id) for track_id in wanted if track_id not in known]
    missing = [item for item in missing if item]
    if not missing or not config.configured():
        return
    try:
        with NavidromeClient() as client:
            for raw in missing:
                song = client.get_song(raw)
                if song:
                    remember_song(raw, song)
    except Exception as exc:
        logger.debug("Playlist-Titel konnten nicht nachgeladen werden: {}", exc)


def hydrate_playlist(playlist_id: int) -> list[dict]:
    with session_scope() as session:
        ids = repo.playlist_track_ids(session, playlist_id)
    hydrate_track_ids(ids)
    with session_scope() as session:
        return repo.playlist_tracks(session, playlist_id)


def playlist_name(playlist_id: str) -> str:
    raw = (playlist_id or "").strip()
    if raw.startswith("local:"):
        number = raw[6:]
        if number.isdigit():
            with session_scope() as session:
                playlist = repo.get_playlist(session, int(number))
                return str(playlist.name or "") if playlist else ""
        return ""
    remote = nd_ids.unwrap(raw) or raw
    if not remote or not config.configured():
        return ""
    try:
        with NavidromeClient() as client:
            found = client.get_playlist(remote) or {}
        return str(found.get("name") or "")
    except Exception as exc:
        logger.debug("Playlistname {} nicht lesbar: {}", remote, exc)
        return ""


def sync_playlist(playlist_id: int) -> str | None:
    if not config.configured():
        return None
    with session_scope() as session:
        playlist = repo.get_playlist(session, playlist_id)
        if playlist is None:
            return None
        name = playlist.name
        remote_id = playlist.navidrome_id
    tracks = hydrate_playlist(playlist_id)

    song_ids = _navidrome_song_ids(tracks)
    with NavidromeClient() as client:
        created = client.create_playlist(name, song_ids, playlist_id=remote_id)
    if created:
        with session_scope() as session:
            repo.set_playlist_navidrome_id(session, playlist_id, created)
    return created


def add_songs_to_playlist(playlist_id: str, song_ids: list[str]) -> None:
    if not config.configured():
        raise NavidromeError("Navidrome ist nicht konfiguriert", 400)
    with NavidromeClient() as client:
        client.add_songs_to_playlist(playlist_id, song_ids)


def remove_songs_from_playlist(
    playlist_id: str,
    *,
    indexes: list[int] | None = None,
    song_ids: list[str] | None = None,
) -> None:
    if not config.configured():
        raise NavidromeError("Navidrome ist nicht konfiguriert", 400)
    with NavidromeClient() as client:
        client.remove_songs_from_playlist(playlist_id, indexes=indexes, song_ids=song_ids)


def find_playlist_id_by_name(name: str) -> str:
    needle = (name or "").strip().casefold()
    if not needle or not config.configured():
        return ""
    with NavidromeClient() as client:
        for playlist in client.playlists():
            if (playlist.get("name") or "").strip().casefold() == needle:
                return str(playlist.get("navidromeId") or nd_ids.unwrap(playlist.get("id")) or "")
    return ""


def create_named_playlist(name: str, song_ids: list[str]) -> str | None:
    if not config.configured():
        raise NavidromeError("Navidrome ist nicht konfiguriert", 400)
    existing = find_playlist_id_by_name(name)
    with NavidromeClient() as client:
        if existing:
            client.add_songs_to_playlist(existing, song_ids)
            return existing
        return client.create_playlist(name, song_ids)


def delete_remote_playlist(navidrome_id: str | None) -> None:
    if not navidrome_id or not config.configured():
        return
    try:
        with NavidromeClient() as client:
            client.delete_playlist(navidrome_id)
    except NavidromeError as exc:
        logger.warning("Navidrome-Playlist nicht gelöscht: {}", exc)


def delete_navidrome_playlist(playlist_id: str) -> None:
    raw = nd_ids.unwrap(playlist_id) or playlist_id
    if not raw:
        raise NavidromeError("Ungültige Playlist", 400)
    if not config.configured():
        raise NavidromeError("Navidrome ist nicht konfiguriert", 400)
    with NavidromeClient() as client:
        client.delete_playlist(raw)
    with session_scope() as session:
        for playlist in repo.list_playlists(session):
            if str(playlist.navidrome_id or "") == str(raw):
                repo.delete_playlist(session, playlist.id)


async def import_tracks(video_ids: list[str]) -> list[dict]:
    tracks = await catalog.get_songs(video_ids)
    by_id = {track["id"]: track for track in tracks}
    jobs = []
    for video_id in video_ids:
        track = by_id.get(video_id)
        if not track:
            continue
        jobs.append(start_job(track))
    return jobs


def job(job_id: str) -> dict | None:
    return get_job(job_id)


async def song_details(song_id: str) -> dict | None:
    raw = nd_ids.unwrap(song_id) or song_id
    if not raw or not config.configured():
        return None

    def load() -> dict | None:
        from app.navidrome import artwork

        with NavidromeClient() as client:
            song = client.get_song(raw)
        if not song:
            return None
        dest = artwork.resolve_audio_path({**song, "navidromeId": raw})
        relative = artwork.library_relative_path({**song, "navidromeId": raw}, dest)
        reported = str(song.get("filePath") or song.get("path") or "").strip()
        return {
            **song,
            "navidromeId": raw,
            "filePath": reported,
            "relativePath": relative,
            "localPath": str(dest) if dest is not None else "",
            "localFound": bool(dest is not None and dest.is_file()),
            "musicRoot": str(config.music_dir()),
        }

    try:
        return await run_in_threadpool(load)
    except NavidromeError as exc:
        logger.debug("Navidrome-Titelinfo: {}", exc)
        return None


def search_quality(track: dict) -> dict:
    return nd_quality.search_quality(track)


def replace_quality(
    navidrome_id: str,
    video_id: str = "",
    format_id: str | None = None,
    *,
    source: str = "ytm",
    candidate: dict | None = None,
) -> dict:
    return start_replace_job(
        navidrome_id,
        video_id,
        format_id,
        source=source,
        candidate=candidate,
    )
