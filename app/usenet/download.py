"""Search Usenet for a song, hand the NZB to SABnzbd, then verify the library upgrade."""

from __future__ import annotations

import time

from app.core.logging import logger
from app.usenet import config as usenet_config
from app.usenet import newznab
from app.usenet import sabnzbd

_CAPS: dict = {"at": 0.0, "data": None}


def search_song(artist: str, title: str, album: str = "") -> list[dict]:
    if not usenet_config.indexer_ready():
        return []
    data = usenet_config.load()
    caps = _caps(data["indexer_url"], data["indexer_api_key"])
    found = newznab.search_music(
        data["indexer_url"],
        data["indexer_api_key"],
        caps,
        artist=artist,
        track=title,
        album="",
        limit=40,
    )
    items = [
        item
        for item in found.get("items") or []
        if newznab.music_item_matches_artist(item, artist) and newznab.music_item_matches_track(item, title, album)
    ]
    if not items:
        items = [
            item
            for item in found.get("items") or []
            if newznab.music_item_matches_artist(item, artist)
        ]
    preferred, _kind = newznab.prefer_song_releases(items, title)
    ranked = preferred or items
    ranked.sort(key=_release_rank, reverse=True)
    return ranked[:12]


def grab_release(candidate: dict, song: dict, progress=None) -> dict:
    if not usenet_config.configured():
        raise RuntimeError("Usenet und SABnzbd sind unter Konfig nicht vollständig eingerichtet")
    data = usenet_config.load()
    match = candidate.get("match") if isinstance(candidate.get("match"), dict) else {}
    nzb_url = str(candidate.get("nzbUrl") or match.get("nzb_url") or match.get("nzbUrl") or "").strip()
    release = str(candidate.get("release") or match.get("title") or candidate.get("title") or song.get("title") or "titel")
    if not nzb_url:
        raise RuntimeError("Kein NZB-Link für diesen Usenet-Treffer")

    def note(text: str) -> None:
        logger.info("Usenet: {}", text)
        if callable(progress):
            progress(text)

    note("Lade NZB vom Indexer …")
    payload, _filename = newznab.download_nzb(nzb_url, data["indexer_api_key"])
    filename = newznab.nzb_filename(release)
    category = data.get("sabnzbd_category") or ""
    note("Übergebe NZB an SABnzbd …")
    added = sabnzbd.add_nzb(
        data["sabnzbd_url"],
        data["sabnzbd_api_key"],
        filename,
        payload,
        category=category,
    )
    nzo_id = str((added.get("nzo_ids") or [""])[0])
    note("SABnzbd hat den Auftrag angenommen")
    note("Prüfe den Download in SABnzbd …")
    sabnzbd.wait_for_completion(
        data["sabnzbd_url"],
        data["sabnzbd_api_key"],
        nzo_id,
        progress=progress,
    )
    note("Download abgeschlossen. Prüfe, ob die Datei in Navidrome ersetzt wurde …")
    upgraded = wait_for_library_upgrade(song, progress=progress)
    return {
        "ok": True,
        "handedOff": False,
        "replaced": True,
        "nzoId": nzo_id,
        "category": category,
        "release": release,
        "title": upgraded.get("title") or song.get("title") or "",
        "navidromeId": song.get("navidromeId") or song.get("id") or "",
        "bitrate": int(upgraded.get("bitrate") or 0),
        "previousBitrate": int(song.get("bitrate") or 0),
        "suffix": upgraded.get("suffix") or "",
        "path": upgraded.get("path") or "",
    }


def library_snapshot(song: dict) -> dict:
    from app.navidrome import artwork
    from app.navidrome.importer import _probe_file_bitrate

    path_text = str(song.get("path") or song.get("filePath") or "")
    local = None
    try:
        local = artwork.resolve_audio_path(song)
    except Exception:
        local = None
    size = 0
    mtime = 0.0
    file_bitrate = 0
    suffix = str(song.get("suffix") or "")
    if local is not None and local.is_file():
        stat = local.stat()
        size = int(stat.st_size)
        mtime = float(stat.st_mtime)
        file_bitrate = int(_probe_file_bitrate(local) or 0)
        suffix = local.suffix.lower().lstrip(".") or suffix
        path_text = str(local)
    return {
        "bitrate": int(song.get("bitrate") or file_bitrate or 0),
        "fileBitrate": file_bitrate,
        "path": path_text,
        "suffix": suffix,
        "size": size,
        "mtime": mtime,
    }


def library_upgraded(before: dict, after: dict) -> bool:
    old_bitrate = int(before.get("fileBitrate") or before.get("bitrate") or 0)
    new_bitrate = int(after.get("fileBitrate") or after.get("bitrate") or 0)
    if new_bitrate and old_bitrate and new_bitrate > old_bitrate + 8:
        return True
    old_suffix = str(before.get("suffix") or "").lower()
    new_suffix = str(after.get("suffix") or "").lower()
    if new_suffix and old_suffix and new_suffix != old_suffix and new_bitrate >= old_bitrate:
        return True
    file_changed = (
        (after.get("path") and before.get("path") and after.get("path") != before.get("path"))
        or (
            int(after.get("size") or 0)
            and int(before.get("size") or 0)
            and int(after["size"]) != int(before["size"])
        )
        or float(after.get("mtime") or 0) > float(before.get("mtime") or 0) + 1
    )
    return bool(file_changed and new_bitrate and old_bitrate and new_bitrate > old_bitrate)


def wait_for_library_upgrade(song: dict, progress=None, timeout: float = 600.0) -> dict:
    from app.navidrome.client import NavidromeClient

    nd_id = str(song.get("navidromeId") or song.get("id") or "").strip()
    if not nd_id:
        raise RuntimeError("Navidrome-Id fehlt")
    before = library_snapshot(song)
    deadline = time.time() + timeout
    last_scan = 0.0
    latest = dict(song)
    while time.time() < deadline:
        try:
            with NavidromeClient() as client:
                if time.time() - last_scan > 20:
                    try:
                        client.start_scan()
                    except Exception as exc:
                        logger.debug("Navidrome-Scan nach Usenet: {}", exc)
                    last_scan = time.time()
                current = client.get_song(nd_id) or {}
        except Exception as exc:
            logger.debug("Navidrome nach Usenet nicht lesbar: {}", exc)
            current = {}
        latest = {**latest, **current, "navidromeId": nd_id} if current else {**latest, "navidromeId": nd_id}
        after = library_snapshot(latest)
        if library_upgraded(before, after):
            bitrate = int(after.get("fileBitrate") or after.get("bitrate") or 0)
            if callable(progress):
                progress(f"Neue Qualität vorhanden · {bitrate} kbps" if bitrate else "Neue Qualität vorhanden")
            latest["bitrate"] = bitrate or int(latest.get("bitrate") or 0)
            latest["suffix"] = after.get("suffix") or latest.get("suffix") or ""
            latest["path"] = after.get("path") or latest.get("path") or ""
            return latest
        if callable(progress):
            progress("Download fertig. Warte auf die ersetzte Datei in Navidrome …")
        time.sleep(4)
    after = library_snapshot(latest)
    shown = int(after.get("fileBitrate") or after.get("bitrate") or 0)
    previous = int(before.get("fileBitrate") or before.get("bitrate") or 0)
    raise RuntimeError(
        "SABnzbd ist fertig, aber die Datei in Navidrome wurde noch nicht ersetzt"
        + (f" (vorher {previous} kbps, jetzt {shown} kbps)" if previous or shown else "")
        + "."
    )


def _caps(base_url: str, api_key: str) -> dict:
    now = time.time()
    if _CAPS["data"] is not None and now - float(_CAPS["at"] or 0) < 300:
        return _CAPS["data"]
    try:
        caps = newznab.fetch_caps(base_url, api_key)
    except newznab.IndexerError:
        caps = {
            "max_limit": 100,
            "searching": {"music-search": {"available": True, "params": ["artist", "album", "track"]}},
            "categories": [],
            "music_categories": [],
        }
    _CAPS["at"] = now
    _CAPS["data"] = caps
    return caps


def _release_rank(item: dict) -> tuple:
    title = str(item.get("title") or "")
    text = title.casefold()
    lossless = 1 if any(token in text for token in ("flac", "lossless", "alac", "wav")) else 0
    single = 1 if newznab.music_item_is_single(item, str(item.get("track") or "")) or "single" in text else 0
    grabs = int(item.get("grabs") or 0)
    return (lossless, single, grabs)
