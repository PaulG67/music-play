"""Resolve Shazam/CSV/YouTube titles and import them into Navidrome."""

from __future__ import annotations

import threading

from app.core.logging import logger
from app.hub import config as hub_config
from app.hub import jobs as hub_jobs
from app.hub import parse as hub_parse
from app.navidrome import bridge as navidrome
from app.navidrome import config as navidrome_config
from app.navidrome import match as nd_match
from app.navidrome.importer import import_track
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

    ytm_track = _hydrate_youtube(track)
    existing = nd_match.resolve(ytm_track)
    skipped = False
    navidrome_id = ""
    if existing and existing.get("id"):
        navidrome_id = str(existing["id"])
        skipped = True
    else:
        result = import_track(ytm_track)
        navidrome_id = str(result.get("navidromeId") or "")
        skipped = bool(result.get("skipped"))

    used_playlist = ""
    if add_to_playlist and navidrome_id:
        if playlist_name and not playlist_id:
            created = navidrome.create_named_playlist(playlist_name, [navidrome_id])
            used_playlist = created or ""
        elif playlist_id:
            navidrome.add_songs_to_playlist(playlist_id, [navidrome_id])
            used_playlist = playlist_id

    return {
        "success": True,
        "artist": ytm_track.get("artist") or track.get("artist") or "",
        "title": ytm_track.get("title") or track.get("title") or "",
        "navidromeId": navidrome_id,
        "skipped": skipped,
        "playlistId": used_playlist,
        "videoId": ytm_track.get("id") or "",
    }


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
