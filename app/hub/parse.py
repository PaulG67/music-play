"""Parse Shazam share text, CSV playlists, and YouTube URLs."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from urllib.parse import parse_qs, urlparse

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}

_ARTIST_KEYS = (
    "artist",
    "artists",
    "artist name",
    "artist names",
    "artist name(s)",
    "primary artist",
    "primary artists",
    "track artist",
    "track artists",
    "album artist",
    "performer",
    "künstler",
    "kuenstler",
    "interpret",
)
_TITLE_KEYS = (
    "song",
    "title",
    "track",
    "name",
    "track name",
    "track title",
    "song name",
    "song title",
    "titel",
)
_ALBUM_KEYS = (
    "album",
    "album name",
    "album title",
    "release",
    "release name",
    "release title",
    "collection",
    "collection name",
)


def parse_shazam_text(text: str) -> dict:
    """Parse Shazam share/export text: 'Title von Artist' or 'Title by Artist'."""

    value = (text or "").strip()
    if not value:
        raise ValueError("Shazam-Text ist leer.")

    for line in value.splitlines():
        line = line.strip()
        if line:
            value = line
            break

    if "http://" in value or "https://" in value:
        value = re.split(r"https?://", value, maxsplit=1)[0].strip()

    for separator in (" von ", " by "):
        if separator in value:
            title, artist = value.rsplit(separator, 1)
            title = title.strip()
            artist = artist.strip()
            if title and artist:
                return {"artist": artist, "title": title, "album": ""}

    raise ValueError(
        "Ungültiges Shazam-Format. Erwartet: 'Title von Artist' oder 'Title by Artist'."
    )


def parse_shazam_many(text: str) -> list[dict]:
    tracks: list[dict] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("http://") or line.startswith("https://"):
            continue
        try:
            tracks.append(parse_shazam_text(line))
        except ValueError:
            continue
    if tracks:
        return tracks
    return [parse_shazam_text(text)]


def _norm_key(key: str) -> str:
    normalized = unicodedata.normalize("NFKD", key or "").casefold()
    return "".join(character for character in normalized if character.isalnum())


def _pick(row: dict[str, str], candidates: tuple[str, ...]) -> str:
    normalized = {_norm_key(k): (v or "").strip() for k, v in row.items()}
    for candidate in candidates:
        value = normalized.get(_norm_key(candidate))
        if value:
            return value
    return ""


def parse_csv_text(content: str) -> list[dict]:
    text = (content or "").lstrip("\ufeff")
    if not text.strip():
        raise ValueError("CSV ist leer.")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV ohne Kopfzeile.")

    tracks: list[dict] = []
    for row in reader:
        if not row:
            continue
        artist = _pick(row, _ARTIST_KEYS)
        title = _pick(row, _TITLE_KEYS)
        album = _pick(row, _ALBUM_KEYS)
        if not artist and not title:
            continue
        if not artist or not title:
            raise ValueError(
                "CSV braucht Spalten Artist und Song/Title "
                f"(Zeile unvollständig: {artist!r} / {title!r})."
            )
        tracks.append({"artist": artist, "title": title, "album": album})

    if not tracks:
        raise ValueError("Keine Titel in der CSV gefunden. Erwartet: Spalten Artist + Song (oder Title).")
    return tracks


def looks_like_csv(text: str) -> bool:
    first = next((line.strip() for line in (text or "").splitlines() if line.strip()), "").lower()
    if "," not in first and ";" not in first:
        return False
    return any(
        key in first
        for key in ("artist", "song", "title", "track", "album", "künstler", "titel", "interpret")
    )


def video_id_from_url(url: str) -> str | None:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in _YOUTUBE_HOSTS and "youtube.com" not in host:
        return None

    if host in {"youtu.be", "www.youtu.be"}:
        video_id = parsed.path.lstrip("/").split("/")[0]
        return video_id if _VIDEO_ID_RE.match(video_id or "") else None

    query = parse_qs(parsed.query)
    video_ids = query.get("v") or []
    if video_ids:
        video_id = video_ids[0]
        return video_id if _VIDEO_ID_RE.match(video_id) else None

    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live", "watch"}:
        video_id = parts[1]
        return video_id if _VIDEO_ID_RE.match(video_id) else None
    return None


def extract_youtube_url(text: str) -> str | None:
    value = (text or "").strip()
    if not value:
        return None
    for line in value.splitlines():
        line = line.strip()
        if line:
            value = line
            break
    match = re.search(r"https?://[^\s]+", value)
    candidate = match.group(0).rstrip(".,);]") if match else value
    if video_id_from_url(candidate):
        return candidate
    return None


def parse_import_text(text: str, filename: str = "", fmt: str = "auto") -> dict:
    raw = (text or "").strip()
    if not raw:
        raise ValueError("Text ist leer.")

    kind = (fmt or "auto").strip().lower()
    name = (filename or "").lower()

    youtube = extract_youtube_url(raw)
    if kind == "auto" and youtube and not looks_like_csv(raw):
        try:
            parse_shazam_text(raw)
        except ValueError:
            video_id = video_id_from_url(youtube) or ""
            return {
                "format": "youtube",
                "tracks": [{"artist": "", "title": "", "album": "", "youtube_url": youtube, "id": video_id}],
            }

    if kind == "auto":
        if name.endswith(".csv") or looks_like_csv(raw):
            kind = "csv"
        elif youtube and not any(sep in raw for sep in (" von ", " by ")):
            kind = "youtube"
        else:
            kind = "shazam"

    if kind == "csv":
        tracks = parse_csv_text(raw)
        return {"format": "csv", "tracks": tracks}

    if kind == "youtube":
        url = youtube or extract_youtube_url(raw)
        video_id = video_id_from_url(url or "") or ""
        if not video_id:
            raise ValueError("Keine gültige YouTube-URL.")
        return {
            "format": "youtube",
            "tracks": [{"artist": "", "title": "", "album": "", "youtube_url": url or "", "id": video_id}],
        }

    tracks = parse_shazam_many(raw)
    return {"format": "shazam", "tracks": tracks}
