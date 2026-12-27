"""Search Usenet for a song and hand the NZB to SABnzbd."""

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
    return {
        "ok": True,
        "handedOff": True,
        "nzoId": nzo_id,
        "category": category,
        "release": release,
        "title": song.get("title") or "",
        "navidromeId": song.get("navidromeId") or song.get("id") or "",
        "bitrate": int(song.get("bitrate") or 0),
    }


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
