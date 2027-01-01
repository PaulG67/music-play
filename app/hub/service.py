"""Resolve Shazam/CSV/YouTube titles and import them into Navidrome."""

from __future__ import annotations

import threading

from app.core.logging import logger
from app.db import repo
from app.db.database import session_scope
from app.hub import config as hub_config
from app.hub import jobs as hub_jobs
from app.hub import parse as hub_parse
from app.navidrome import bridge as navidrome
from app.navidrome import config as navidrome_config
from app.navidrome import ids as nd_ids
from app.navidrome import match as nd_match
from app.navidrome.importer import import_track
from app.sync import service as sync_service
from app.usenet import config as usenet_config
from app.usenet import download as usenet_download
from app.ytm import client as ytm


def _query(artist: str, title: str) -> str:
    return " ".join(part for part in (artist, title) if part).strip()


def find_youtube_track(artist: str, title: str, album: str = "") -> dict:
    query = _query(artist, title)
    if not query:
        raise ValueError("Artist oder Title fehlt.")
    songs = ytm.search(query, scope="songs", limit=10) or []
    needle = {"artist": artist, "title": title, "album": album}
    ranked: list[tuple[int, dict]] = []
    for song in songs:
        points = nd_match.score(needle, song)
        if points:
            ranked.append((points, song))
    if ranked:
        ranked.sort(key=lambda item: item[0], reverse=True)
        return ranked[0][1]
    if songs:
        return songs[0]
    raise ValueError(f"Kein YouTube-Treffer für {query}")


def _hydrate_youtube(track: dict) -> dict:
    video_id = (track.get("id") or track.get("videoId") or "").strip()
    url = (track.get("youtube_url") or "").strip()
    if not video_id and url:
        video_id = hub_parse.video_id_from_url(url) or ""
    artist = (track.get("artist") or "").strip()
    title = (track.get("title") or "").strip()
    album = (track.get("album") or "").strip()

    ytm_track = None
    if video_id:
        ytm_track = ytm.song(video_id)
    if ytm_track is None and (artist or title):
        ytm_track = find_youtube_track(artist, title, album)
    if ytm_track is None:
        raise ValueError("Titel nicht auf YouTube Music gefunden.")

    if artist:
        ytm_track["artist"] = artist
    if title:
        ytm_track["title"] = title
    if album:
        ytm_track["album"] = album
    return ytm_track


def resolve_playlist_target(
    *,
    target: str,
    playlist_id: str | None,
    playlist_name: str | None,
    from_shortcut: bool = False,
) -> tuple[bool, str, str]:
    add = (target or "playlist").strip().casefold() != "library"
    pid = (playlist_id or "").strip()
    name = (playlist_name or "").strip()
    if not add:
        return False, "", ""
    if pid in {"library", "none"}:
        return False, "", ""
    if from_shortcut:
        settings = hub_config.load()
        saved_id = (settings.get("default_playlist_id") or "").strip()
        saved_name = (settings.get("default_playlist_name") or "").strip()
        if saved_id or saved_name:
            pid, name = saved_id, saved_name
    if not pid and not name:
        settings = hub_config.load()
        pid = settings.get("default_playlist_id") or ""
        name = settings.get("default_playlist_name") or ""
    if not pid and not name:
        hint = (
            "Standard-Playlist für den Kurzbefehl unter Hub setzen."
            if from_shortcut
            else "playlist_id, neue Playlist oder Ziel „Nur Bibliothek“ wählen."
        )
        raise ValueError(hint)
    return True, pid, name


def import_one(
    track: dict,
    *,
    playlist_id: str = "",
    playlist_name: str = "",
    add_to_playlist: bool = False,
) -> dict:
    if not navidrome_config.configured():
        raise RuntimeError("Navidrome ist nicht konfiguriert")

    artist = (track.get("artist") or "").strip()
    title = (track.get("title") or "").strip()
    album = (track.get("album") or "").strip()
    lookup = {"artist": artist, "title": title, "album": album, "id": track.get("id") or track.get("videoId") or ""}
    existing = nd_match.resolve(lookup) if title or lookup["id"] else None
    skipped = False
    navidrome_id = ""
    video_id = str(lookup.get("id") or "")
    if existing and existing.get("id"):
        navidrome_id = str(existing["id"])
        skipped = True
        artist = existing.get("artist") or artist
        title = existing.get("title") or title
    elif usenet_config.configured():
        imported = _import_missing_via_usenet(artist, title, album)
        navidrome_id = str(imported.get("navidromeId") or imported.get("id") or "")
        artist = imported.get("artist") or artist
        title = imported.get("title") or title
    else:
        ytm_track = _hydrate_youtube(track)
        result = import_track(ytm_track)
        navidrome_id = str(result.get("navidromeId") or "")
        skipped = bool(result.get("skipped"))
        artist = ytm_track.get("artist") or artist
        title = ytm_track.get("title") or title
        video_id = str(ytm_track.get("id") or video_id)

    used_playlist = ""
    if navidrome_id:
        try:
            navidrome.remember_song(
                navidrome_id,
                {"title": title, "artist": artist, "album": album},
            )
        except Exception as exc:
            logger.debug("Lokale Titeldaten für {} nicht gespeichert: {}", navidrome_id, exc)
    if add_to_playlist and navidrome_id:
        used_playlist = _add_imported_song(navidrome_id, playlist_id, playlist_name)

    return {
        "success": True,
        "artist": artist,
        "title": title,
        "navidromeId": navidrome_id,
        "skipped": skipped,
        "playlistId": used_playlist,
        "videoId": video_id,
    }


def _album_name_for_track(artist: str, title: str, album: str = "") -> str:
    known = (album or "").strip()
    if known:
        return known
    try:
        ytm_track = find_youtube_track(artist, title, album)
    except Exception as exc:
        logger.debug("Hub: Albumname über YouTube Music nicht gefunden: {}", exc)
        return ""
    return str(ytm_track.get("album") or "").strip()


def _import_missing_via_usenet(artist: str, title: str, album: str = "") -> dict:
    if not title:
        raise RuntimeError("Titel fehlt")
    logger.info("Hub: suche Usenet-Single für {} – {}", artist, title)
    items = usenet_download.search_song(artist, title, album, singles_only=True)
    release_kind = "single"
    if not items:
        album_name = _album_name_for_track(artist, title, album)
        if album_name:
            logger.info("Hub: kein Single, suche Usenet-Album {} – {}", artist, album_name)
            items = usenet_download.search_album(artist, album_name)
            album = album or album_name
            release_kind = "album"
    if not items:
        raise RuntimeError(
            f"Kein Usenet-Single und kein Album für {artist} – {title} gefunden."
        )
    best = items[0]
    candidate = {
        "nzbUrl": best.get("nzb_url") or best.get("nzbUrl") or "",
        "release": best.get("title") or title,
        "title": title,
        "artist": artist,
        "album": album,
        "match": best,
        "kind": release_kind,
    }
    song = {"artist": artist, "title": title, "album": album}
    return usenet_download.grab_release(candidate, song, expect_upgrade=False)


def _local_playlist_id(playlist_id: str) -> int | None:
    raw = (playlist_id or "").strip()
    if not raw.startswith("local:"):
        return None
    number = raw[6:]
    if number.isdigit():
        return int(number)
    return None


def _append_local_playlist(playlist_id: int, navidrome_id: str) -> str:
    try:
        track_id = navidrome.remember_song(navidrome_id) or nd_ids.wrap(navidrome_id)
    except Exception as exc:
        logger.debug("Lokale Titeldaten für {} nicht gespeichert: {}", navidrome_id, exc)
        track_id = nd_ids.wrap(navidrome_id)
    with session_scope() as session:
        playlist = repo.get_playlist(session, playlist_id)
        if playlist is None:
            raise RuntimeError("Playlist nicht gefunden")
        existing = repo.playlist_track_ids(session, playlist_id)
        if track_id not in existing and navidrome_id not in existing:
            repo.append_playlist_tracks(session, playlist_id, [track_id])
        remote = str(playlist.navidrome_id or "")
        name = playlist.name or ""
    if remote:
        navidrome.add_songs_to_playlist(remote, [navidrome_id])
    elif name:
        created = navidrome.create_named_playlist(name, [navidrome_id])
        if created:
            with session_scope() as session:
                repo.set_playlist_navidrome_id(session, playlist_id, created)
            remote = created
    return remote or f"local:{playlist_id}"


def _add_imported_song(navidrome_id: str, playlist_id: str, playlist_name: str) -> str:
    local_id = _local_playlist_id(playlist_id)
    if local_id is not None:
        return _append_local_playlist(local_id, navidrome_id)
    if playlist_id:
        raw = nd_ids.unwrap(playlist_id) or playlist_id
        navidrome.add_songs_to_playlist(raw, [navidrome_id])
        return raw
    if playlist_name:
        return navidrome.create_named_playlist(playlist_name, [navidrome_id]) or ""
    return ""


async def playlist_choices() -> list[dict]:
    choices: list[dict] = []
    seen_remote: set[str] = set()
    with session_scope() as session:
        for playlist in repo.list_playlists(session):
            remote = str(playlist.navidrome_id or "").strip()
            if remote:
                seen_remote.add(remote)
            choices.append(
                {
                    "id": f"local:{playlist.id}",
                    "name": playlist.name or "Playlist",
                    "source": "local",
                    "navidromeId": remote,
                }
            )
    if navidrome_config.configured():
        catalog = await navidrome.playlist_catalog()
        for raw in catalog.get("playlists") or []:
            remote = str(raw.get("navidromeId") or nd_ids.unwrap(raw.get("id")) or "").strip()
            name = str(raw.get("name") or "").strip()
            if not remote or not name or remote in seen_remote:
                continue
            seen_remote.add(remote)
            choices.append(
                {
                    "id": remote,
                    "name": name,
                    "source": "navidrome",
                    "navidromeId": remote,
                }
            )
    choices.sort(key=lambda item: ((item.get("name") or "").casefold(), item.get("source") or ""))
    return choices


def start_import(
    tracks: list[dict],
    *,
    target: str = "playlist",
    playlist_id: str | None = None,
    playlist_name: str | None = None,
    from_shortcut: bool = False,
) -> dict:
    if not tracks:
        raise ValueError("Keine Titel zum Import.")
    add, pid, name = resolve_playlist_target(
        target=target,
        playlist_id=playlist_id,
        playlist_name=playlist_name,
        from_shortcut=from_shortcut,
    )
    first = tracks[0]
    job_id = hub_jobs.create(
        {
            "artist": first.get("artist") or "",
            "title": first.get("title") or "",
            "total": len(tracks),
            "target": "playlist" if add else "library",
            "playlist_id": pid,
            "playlist_name": name,
            "from_shortcut": from_shortcut,
        }
    )

    def worker() -> None:
        results = []
        hub_jobs.update(job_id, status="running", message="Import läuft")
        try:
            current_pid = pid
            current_name = name
            for index, track in enumerate(tracks, start=1):
                label = f"{track.get('artist') or ''} – {track.get('title') or ''}".strip(" –")
                hub_jobs.update(
                    job_id,
                    current=index,
                    message=f"{index}/{len(tracks)} {label or 'Titel'}",
                    artist=track.get("artist") or "",
                    title=track.get("title") or "",
                )
                try:
                    result = import_one(
                        track,
                        playlist_id=current_pid,
                        playlist_name=current_name if index == 1 else "",
                        add_to_playlist=add,
                    )
                    if result.get("playlistId") and not current_pid:
                        current_pid = result["playlistId"]
                        current_name = ""
                        try:
                            hub_config.save(
                                {
                                    **hub_config.load(),
                                    "default_playlist_id": current_pid,
                                    "default_playlist_name": name or hub_config.load().get("default_playlist_name") or "",
                                }
                            )
                        except Exception as exc:
                            logger.debug("Hub-Playlist-ID nicht gespeichert: {}", exc)
                    results.append(result)
                except Exception as exc:
                    logger.warning("Hub-Import fehlgeschlagen ({}): {}", label, exc)
                    results.append(
                        {
                            "success": False,
                            "artist": track.get("artist") or "",
                            "title": track.get("title") or "",
                            "error": str(exc),
                        }
                    )
            failed = sum(1 for item in results if not item.get("success"))
            status = "error" if failed == len(results) else "done"
            message = (
                f"{len(results) - failed} importiert"
                + (f", {failed} fehlgeschlagen" if failed else "")
            )
            if add and failed < len(results):
                sync_name = (current_name or name or "").strip() or navidrome.playlist_name(current_pid)
                if sync_name:
                    hub_jobs.update(job_id, message=f"Playlist {sync_name} wird abgeglichen")
                    try:
                        sync_service.sync_playlist_now(sync_name)
                    except Exception as exc:
                        logger.warning("Playlist-Abgleich nach Import fehlgeschlagen: {}", exc)
            hub_jobs.update(
                job_id,
                status=status,
                results=results,
                current=len(tracks),
                message=message,
                error=None if status == "done" else message,
                playlist_id=current_pid,
            )
        except Exception as exc:
            logger.error("Hub-Job {} abgebrochen: {}", job_id, exc)
            hub_jobs.update(job_id, status="error", error=str(exc), message=str(exc), results=results)

    threading.Thread(target=worker, daemon=True, name=f"hub-import-{job_id}").start()
    return {
        "success": True,
        "status": "accepted",
        "job_id": job_id,
        "total": len(tracks),
        "message": f"Import gestartet: {len(tracks)} Titel.",
    }
