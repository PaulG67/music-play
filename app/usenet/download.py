"""Search Usenet for a song, grab the NZB, wait for SABnzbd, pick the audio file."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from mutagen import File as MutagenFile

from app.core.logging import logger
from app.core.settings import CACHE_DIR
from app.navidrome import match as nd_match
from app.usenet import config as usenet_config
from app.usenet import newznab
from app.usenet import sabnzbd

AUDIO_EXTS = {".flac", ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".wma", ".aiff", ".alac"}
_LOSSLESS = 1411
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


def download_track(candidate: dict, song: dict, progress=None) -> Path:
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
    note("Übergebe NZB an SABnzbd …")
    added = sabnzbd.add_nzb(
        data["sabnzbd_url"],
        data["sabnzbd_api_key"],
        filename,
        payload,
        category=data.get("sabnzbd_category") or "",
    )
    nzo_id = str((added.get("nzo_ids") or [""])[0])
    note("Warte auf SABnzbd …")
    slot = sabnzbd.wait_for_completion(
        data["sabnzbd_url"],
        data["sabnzbd_api_key"],
        nzo_id,
        progress=progress,
    )
    storage = str(slot.get("storage") or slot.get("path") or "")
    folder = resolve_storage_path(storage)
    note("Suche den Titel in den fertigen Dateien …")
    produced = pick_audio_file(folder, song)
    staged = _stage_copy(produced, song)
    note(f"Gefunden: {produced.name}")
    return staged


def resolve_storage_path(storage: str) -> Path:
    if not storage or not str(storage).strip():
        raise RuntimeError("SABnzbd hat keinen Download-Pfad gemeldet")
    data = usenet_config.load()
    root = Path(data.get("download_dir") or "/downloads")
    if not root.is_dir():
        raise RuntimeError(
            f"Download-Ordner nicht eingehängt: {root}. "
            "Denselben Complete-Ordner wie SABnzbd in Music Play einhängen."
        )
    root = root.resolve()
    storage_path = Path(str(storage).strip())
    sab_root = Path(data.get("sab_complete_dir") or "/downloads")
    candidate: Path | None = None
    try:
        rel = storage_path.resolve().relative_to(sab_root.resolve())
        candidate = root / rel
    except (ValueError, OSError):
        candidate = None
    if candidate is None or not candidate.exists():
        direct = Path(str(storage).strip())
        if direct.exists():
            candidate = direct
    if candidate is None or not candidate.exists():
        fallback = root / storage_path.name
        if fallback.exists():
            candidate = fallback
    if candidate is None or not candidate.exists():
        raise RuntimeError(
            f"Fertiger Download nicht gefunden: {storage}. "
            "Unter Konfig den lokalen Download-Ordner und den SABnzbd-Complete-Pfad prüfen."
        )
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        if not str(resolved).startswith(str(root)):
            raise RuntimeError("Download-Pfad liegt außerhalb des eingehängten Ordners") from exc
    return resolved


def pick_audio_file(folder: Path, song: dict) -> Path:
    files = _audio_files(folder)
    if not files:
        raise RuntimeError("SABnzbd hat keine Audiodatei entpackt")
    title = str(song.get("title") or "")
    artist = str(song.get("artist") or "")
    scored: list[tuple[int, int, Path]] = []
    for path in files:
        tags = _tags(path)
        score = 0
        file_title = tags.get("title") or path.stem
        file_artist = tags.get("artist") or ""
        if title and nd_match.titles_match(title, file_title):
            score += 6
        elif title and nd_match.fold(title) and nd_match.fold(title) in nd_match.fold(path.stem):
            score += 4
        if artist and file_artist and nd_match.artists_match(artist, file_artist):
            score += 3
        elif artist and nd_match.fold(artist) and nd_match.fold(artist) in nd_match.fold(str(path)):
            score += 1
        bitrate = int(tags.get("bitrate") or 0)
        if path.suffix.lower() == ".flac":
            bitrate = max(bitrate, _LOSSLESS)
        scored.append((score, bitrate, path))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    best_score, _bitrate, best = scored[0]
    if len(files) == 1:
        return best
    if best_score < 4:
        raise RuntimeError(
            "Im Usenet-Download war der gewählte Titel nicht eindeutig. "
            "Bitte ein Single-Release oder ein Album mit passendem Dateinamen wählen."
        )
    return best


def _audio_files(folder: Path) -> list[Path]:
    if folder.is_file() and folder.suffix.lower() in AUDIO_EXTS:
        return [folder]
    found: list[Path] = []
    if not folder.is_dir():
        return found
    for path in folder.rglob("*"):
        if path.is_file() and path.suffix.lower() in AUDIO_EXTS:
            found.append(path)
    return found


def _tags(path: Path) -> dict:
    info = {"title": "", "artist": "", "bitrate": 0}
    try:
        audio = MutagenFile(path)
    except Exception:
        audio = None
    if audio is None:
        return info
    tags = getattr(audio, "tags", None) or {}
    info["title"] = _tag_text(tags, "title", "TIT2", "\xa9nam")
    info["artist"] = _tag_text(tags, "artist", "TPE1", "\xa9ART")
    bitrate = getattr(getattr(audio, "info", None), "bitrate", 0) or 0
    try:
        info["bitrate"] = int(bitrate) // 1000 if int(bitrate) > 10000 else int(bitrate)
    except (TypeError, ValueError):
        info["bitrate"] = 0
    return info


def _tag_text(tags, *keys: str) -> str:
    for key in keys:
        value = None
        try:
            value = tags.get(key)
        except Exception:
            value = None
        if value is None:
            continue
        if isinstance(value, list) and value:
            value = value[0]
        text = str(getattr(value, "text", value) or "").strip()
        if isinstance(getattr(value, "text", None), list) and value.text:
            text = str(value.text[0]).strip()
        if text:
            return text
    return ""


def _stage_copy(produced: Path, song: dict) -> Path:
    dest_dir = CACHE_DIR / "usenet"
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = str(int(time.time()))
    safe = "".join(ch if ch.isalnum() or ch in " ._-" else "_" for ch in (song.get("title") or produced.stem))[:60]
    dest = dest_dir / f"{stamp}-{safe}{produced.suffix.lower()}"
    shutil.copy2(produced, dest)
    return dest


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
