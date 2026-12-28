"""Newznab client for music search and NZB download.

Search, category handling and NZB fetch follow the book-import indexer client,
limited to music categories.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

USER_AGENT = "MusicPlay/1.10"
MUSIC_FORMATS = {
    "all": ("3010", "3020", "3040", "3050"),
    "mp3": ("3010",),
    "lossless": ("3040",),
    "video": ("3020",),
    "other": ("3050",),
}
AUDIOBOOK_MARKERS = ("audiobook", "hörbuch", "hoerbuch")
MUSIC_YEAR_RE = re.compile(r"(?:^|[^\d])((?:19|20)\d{2})(?:[^\d]|$)")
MUSIC_QUERY_STOPWORDS = {"von", "by", "vom", "from"}
ARTIST_FEAT_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+", re.I)
ARTIST_AMP_RE = re.compile(r"\s+&\s+")
ARTIST_COMMA_RE = re.compile(r"\s*,\s*")


class IndexerError(Exception):
    """Fehler vom Indexer oder bei der Verbindung."""


def api_url(base_url: str) -> str:
    base = (base_url or "").rstrip("/")
    if base.endswith("/api"):
        return base
    return base + "/api"


def fetch_caps(base_url: str, api_key: str = "") -> dict[str, Any]:
    params = {"t": "caps"}
    if api_key:
        params["apikey"] = api_key
    root = _get_xml(api_url(base_url), params)
    _raise_if_error(root)
    searching = {}
    search_el = _first(root, "searching")
    if search_el is not None:
        for child in list(search_el):
            searching[_local(child.tag)] = {
                "available": (child.attrib.get("available") or "").lower() == "yes",
                "params": [part.strip() for part in (child.attrib.get("supportedParams") or "").split(",") if part.strip()],
            }
    categories = []
    cats_el = _first(root, "categories")
    if cats_el is not None:
        for cat in _children(cats_el, "category"):
            categories.append(
                {
                    "id": cat.attrib.get("id") or "",
                    "name": cat.attrib.get("name") or "",
                    "subcats": [
                        {"id": sub.attrib.get("id") or "", "name": sub.attrib.get("name") or ""}
                        for sub in _children(cat, "subcat")
                    ],
                }
            )
    limits = _first(root, "limits")
    server = _first(root, "server")
    return {
        "title": (server.attrib.get("title") if server is not None else "") or "",
        "max_limit": int((limits.attrib.get("max") if limits is not None else 100) or 100),
        "default_limit": int((limits.attrib.get("default") if limits is not None else 50) or 50),
        "searching": searching,
        "categories": categories,
        "music_categories": music_categories(categories),
        "music_search": bool(((searching.get("music-search") or searching.get("audio-search") or {}).get("available"))),
    }


def music_categories(categories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for cat in categories:
        name = (cat.get("name") or "").lower()
        cid = str(cat.get("id") or "")
        if cid.startswith("3") or name == "audio" or name.startswith("audio "):
            result.append(cat)
    return result


def music_formats_for(caps: dict[str, Any], audio_format: str) -> list[str]:
    wanted = MUSIC_FORMATS.get(audio_format) or MUSIC_FORMATS["all"]
    music = caps.get("music_categories") or music_categories(caps.get("categories") or [])
    ids: list[str] = []
    for cat in music:
        for sub in cat.get("subcats") or []:
            sid = str(sub.get("id") or "")
            sname = (sub.get("name") or "").lower()
            if any(marker in sname for marker in AUDIOBOOK_MARKERS):
                continue
            if sid in wanted or (
                audio_format == "all" and sid.startswith("30") and sid not in {"3030", "3130", "3230", "3330"}
            ):
                ids.append(sid)
        cid = str(cat.get("id") or "")
        if not ids and cid:
            ids.append(cid)
    return _unique(ids or list(wanted))


def parse_music_release(title: str) -> dict[str, str]:
    text = (title or "").replace("_", " ").replace("–", "-").replace("—", "-").strip()
    year = ""
    year_match = MUSIC_YEAR_RE.search(text)
    if year_match:
        year = year_match.group(1)
    cleaned = re.sub(r"\.(WEB|FLAC|MP3|CD|VINYL|REPACK|PROPER|READNFO|INTERNAL).*$", "", text, flags=re.I)
    cleaned = cleaned.replace(".", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    artist = ""
    album = ""
    track = ""
    if " - " in cleaned:
        left, right = cleaned.split(" - ", 1)
        artist = left.strip(" -")
        album = re.sub(r"\((?:19|20)\d{2}\)", "", right).strip(" -")
    elif "-" in cleaned:
        parts = [part.strip() for part in cleaned.split("-") if part.strip()]
        if len(parts) >= 2:
            artist = parts[0]
            album = parts[1]
    album = _clean_music_album(album)
    artist = re.sub(r"\s+", " ", artist).strip(" -")
    if re.search(r"\bSINGLE\b", text, re.I) and album:
        track = album
    if not album:
        album = _clean_music_album(cleaned)
    return {"artist": artist, "album": album, "track": track, "year": year, "raw": text}


def _clean_music_album(value: str) -> str:
    album = value or ""
    album = re.sub(r"\((?:19|20)\d{2}\)", "", album)
    album = re.sub(r"\[[^\]]*\]", "", album)
    album = re.sub(r"\((?:WEB|FLAC|MP3|CD|VINYL)\)", "", album, flags=re.I)
    album = re.sub(r"\([A-Z0-9]{3,12}\)", "", album)
    album = re.sub(r"\(?\s*\d+\s*bit[^)]*kHz\)?", "", album, flags=re.I)
    album = re.sub(
        r"\b(?:FLAC|MP3|WEB|CD|VINYL|REPACK|PROPER|SINGLE|READNFO|INTERNAL|\d+\s*BIT)\b",
        "",
        album,
        flags=re.I,
    )
    album = album.replace("-", " ")
    album = re.sub(r"\(\s*\)", "", album)
    album = re.sub(r"\s+", " ", album).strip(" -.")
    album = re.sub(r"\s+(?:19|20)\d{2}(?:\s+[A-Z0-9]{2,8})?$", "", album)
    return album.strip(" -.")


def search_music(
    base_url: str,
    api_key: str,
    caps: dict[str, Any],
    query: str = "",
    artist: str = "",
    album: str = "",
    track: str = "",
    audio_format: str = "all",
    offset: int = 0,
    limit: int = 50,
) -> dict[str, Any]:
    if not api_key:
        raise IndexerError("Indexer-API-Key fehlt")
    cats = music_formats_for(caps, audio_format or "all")
    limit = max(1, min(int(limit or 50), int(caps.get("max_limit") or 100), 100))
    offset = max(0, int(offset or 0))
    searching = caps.get("searching") or {}
    music_search = searching.get("music-search") or searching.get("audio-search") or {}
    params_supported = set(music_search.get("params") or [])
    use_music = bool(music_search.get("available", True))
    search_type = "music" if use_music else "search"

    fields = {
        "artist": (artist or "").strip(),
        "album": (album or "").strip(),
        "track": (track or "").strip(),
    }
    query = (query or "").strip()
    artist_names = artist_search_names(fields["artist"]) or [fields["artist"]]
    last_error = None
    parsed = {"items": [], "total": 0, "offset": offset}
    used: dict[str, str] = {}
    combined = ""
    got_response = False
    for artist_name in artist_names:
        attempts: list[dict[str, str]] = []
        specific_fields = dict(fields)
        specific_fields["artist"] = artist_name
        specific = {
            key: value
            for key, value in specific_fields.items()
            if value and (not params_supported or key in params_supported)
        }
        if specific and use_music:
            attempt = {"t": search_type, **specific}
            if query:
                attempt["q"] = query
            attempts.append(attempt)
        combined = " ".join(part for part in [query, artist_name, fields["album"], fields["track"]] if part)
        if combined:
            if use_music:
                attempts.append({"t": search_type, "q": combined})
            attempts.append({"t": "search", "q": combined})
        elif not attempts:
            attempts.append({"t": search_type})
            if use_music:
                attempts.append({"t": "search"})

        used = attempts[0]
        for attempt in attempts:
            used = attempt
            try:
                parsed = _run_search(base_url, api_key, attempt, cats, offset, limit)
                got_response = True
            except IndexerError as exc:
                last_error = exc
                continue
            if parsed["items"] or not combined:
                break
        if parsed["items"] or not fields["artist"]:
            break
    if last_error and not got_response and not parsed.get("items") and combined:
        raise last_error

    items = [_enrich_music_item(item) for item in parsed["items"]]
    items = [item for item in items if not _is_audiobook(item)]
    items = sorted(items, key=_listed_sort_key, reverse=True)
    return {
        "items": items,
        "total": parsed.get("total") or len(items),
        "offset": offset,
        "limit": limit,
        "categories": cats,
        "query": combined,
        "search": used,
    }


def music_results_match(
    items: list[dict[str, Any]],
    query: str = "",
    artist: str = "",
    album: str = "",
    track: str = "",
) -> bool:
    if album:
        return bool(items)
    if not items:
        return False
    wanted_artist = _fold_music(artist)
    wanted_track = _fold_music(track)
    tokens = [
        token
        for token in re.findall(r"[a-z0-9äöüß]+", (query or "").lower())
        if len(token) > 2 and token not in MUSIC_QUERY_STOPWORDS
    ]
    if not wanted_artist and not wanted_track and not tokens:
        return True
    for item in items:
        blob = _fold_music(
            " ".join(str(item.get(key) or "") for key in ("title", "artist", "album", "track", "booktitle"))
        )
        if wanted_artist and wanted_artist not in blob:
            primary = _fold_music(primary_music_artist(artist))
            if not primary or primary not in blob:
                continue
        if wanted_track and wanted_track not in blob:
            continue
        if tokens and not all(_fold_music(token) in blob for token in tokens):
            continue
        return True
    return False


def music_item_is_single(item: dict[str, Any], track: str) -> bool:
    wanted = _fold_music(track)
    if not wanted:
        return False
    title = str(item.get("title") or "")
    parsed = parse_music_release(title)
    parsed_track = _fold_music(str(item.get("track") or parsed.get("track") or ""))
    album = _fold_music(str(item.get("album") or parsed.get("album") or ""))
    blob = _fold_music(
        " ".join(str(item.get(key) or "") for key in ("title", "artist", "album", "track", "booktitle"))
    )
    if wanted not in blob and parsed_track != wanted and album != wanted:
        return False
    if parsed_track and (parsed_track == wanted or wanted in parsed_track or parsed_track in wanted):
        return True
    if re.search(r"\bSINGLE\b", title, re.I):
        return True
    return bool(album and album == wanted)


def prefer_song_releases(items: list[dict[str, Any]], track: str) -> tuple[list[dict[str, Any]], str]:
    rows = list(items or [])
    singles = [item for item in rows if music_item_is_single(item, track)]
    if singles:
        return singles, "single"
    if rows:
        return rows, "song"
    return [], "song"


def _fold_music(value: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", "", (value or "").lower())


def primary_music_artist(artist: str) -> str:
    names = artist_search_names(artist)
    if len(names) > 1:
        return names[1]
    return names[0] if names else (artist or "").strip()


def artist_search_names(artist: str) -> list[str]:
    text = re.sub(r"\s+", " ", (artist or "").strip())
    if not text:
        return []
    names = [text]
    no_feat = ARTIST_FEAT_RE.split(text, maxsplit=1)[0].strip(" -,&")
    if no_feat and no_feat not in names:
        names.append(no_feat)
    for pattern in (ARTIST_AMP_RE, ARTIST_COMMA_RE):
        head = pattern.split(no_feat, maxsplit=1)[0].strip(" -,&")
        if head and head not in names and len(head) >= 2:
            names.append(head)
    return names


def music_item_matches_artist(item: dict[str, Any], artist: str) -> bool:
    wanted = _fold_music(artist)
    primary = _fold_music(primary_music_artist(artist))
    if not wanted and not primary:
        return True
    blob = _fold_music(
        " ".join(str(item.get(key) or "") for key in ("title", "artist", "album", "author", "booktitle"))
    )
    return bool((wanted and wanted in blob) or (primary and primary in blob))


def music_item_matches_album(item: dict[str, Any], album: str) -> bool:
    wanted = _fold_music(album)
    if not wanted:
        return False
    item_album = _fold_music(str(item.get("album") or ""))
    if item_album and (wanted in item_album or item_album in wanted):
        return True
    blob = _fold_music(
        " ".join(str(item.get(key) or "") for key in ("title", "artist", "album", "track", "booktitle"))
    )
    return wanted in blob


def music_item_matches_track(item: dict[str, Any], track: str, album: str = "") -> bool:
    wanted = _fold_music(track)
    if not wanted:
        return True
    blob = _fold_music(
        " ".join(str(item.get(key) or "") for key in ("title", "artist", "album", "track", "booktitle"))
    )
    if wanted in blob:
        return True
    wanted_album = _fold_music(album)
    item_album = _fold_music(str(item.get("album") or ""))
    return bool(wanted_album and item_album and (wanted_album in item_album or item_album in wanted_album))


def _enrich_music_item(item: dict[str, Any]) -> dict[str, Any]:
    row = dict(item)
    parsed = parse_music_release(row.get("title") or "")
    row["artist"] = row.get("artist") or parsed.get("artist") or ""
    row["album"] = row.get("album") or parsed.get("album") or ""
    row["track"] = row.get("track") or parsed.get("track") or ""
    row["year"] = row.get("year") or parsed.get("year") or ""
    row["media"] = "music"
    return row


def _is_audiobook(item: dict[str, Any]) -> bool:
    category = (item.get("category") or "").lower()
    ids = [str(value) for value in (item.get("category_ids") or [])]
    if any(marker in category for marker in AUDIOBOOK_MARKERS):
        return True
    return any(value.endswith("030") and value.startswith("3") for value in ids)


def download_nzb(url: str, api_key: str, timeout: int = 45) -> tuple[bytes, str]:
    if not url:
        raise IndexerError("Keine NZB-Adresse vorhanden")
    target = _with_apikey(url, api_key)
    data, headers = _get_bytes(target, timeout=timeout)
    filename = _filename_from_headers(headers) or "download.nzb"
    if not _looks_like_nzb(data):
        text = data[:300].decode("utf-8", errors="replace")
        if "<error" in text.lower():
            try:
                root = ET.fromstring(data)
                _raise_if_error(root)
            except ET.ParseError:
                pass
        raise IndexerError("Indexer hat keine NZB-Datei geliefert")
    if not filename.lower().endswith(".nzb"):
        filename += ".nzb"
    return data, filename


def nzb_filename(title: str, fallback: str = "titel") -> str:
    text = re.sub(r"[^\w.\- äöüÄÖÜß]+", "_", title or fallback, flags=re.UNICODE).strip(" ._")
    text = re.sub(r"\s+", " ", text)
    if not text:
        text = fallback
    if not text.lower().endswith(".nzb"):
        text += ".nzb"
    return text[:180]


def strip_apikey(url: str) -> str:
    parsed = urlparse(url or "")
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key.lower() not in {"apikey", "api_key", "r"}]
    return urlunparse(parsed._replace(query=urlencode(query)))


def parse_feed(root: ET.Element) -> dict[str, Any]:
    channel = _first(root, "channel")
    if channel is None:
        channel = root
    response = None
    for child in list(channel):
        if _local(child.tag) == "response":
            response = child
            break
    items = [parse_item(item) for item in _children(channel, "item")]
    total = len(items)
    offset = 0
    if response is not None:
        try:
            total = int(response.attrib.get("total") or total)
        except ValueError:
            total = len(items)
        try:
            offset = int(response.attrib.get("offset") or 0)
        except ValueError:
            offset = 0
    return {"items": items, "total": total, "offset": offset, "ok": True}


def parse_item(item: ET.Element) -> dict[str, Any]:
    attrs = _attrs(item)
    enclosure = None
    for child in list(item):
        if _local(child.tag) == "enclosure":
            enclosure = child
            break
    title = _child_text(item, "title")
    guid = _child_text(item, "guid") or _child_text(item, "link") or title
    nzb_url = ""
    size = _to_int(attrs.get("size"))
    if enclosure is not None:
        nzb_url = enclosure.attrib.get("url") or ""
        size = size or _to_int(enclosure.attrib.get("length"))
    if not nzb_url:
        nzb_url = _child_text(item, "link")
    pub = _parse_date(_child_text(item, "pubDate") or attrs.get("usenetdate") or "")
    published = _parse_date(attrs.get("publishdate") or "")
    year = attrs.get("year") or (str(published.year) if published else "")
    category_ids = attrs.get("category_ids") or ([attrs["category"]] if attrs.get("category") else [])
    return {
        "guid": guid,
        "title": title,
        "year": year or attrs.get("year") or "",
        "artist": attrs.get("artist") or attrs.get("author") or "",
        "album": attrs.get("album") or attrs.get("booktitle") or "",
        "genre": attrs.get("genre") or "",
        "track": attrs.get("track") or "",
        "category": _child_text(item, "category") or "",
        "category_ids": category_ids if isinstance(category_ids, list) else [category_ids],
        "size": size,
        "grabs": _to_int(attrs.get("grabs")),
        "files": _to_int(attrs.get("files")),
        "pubdate": pub.isoformat() if pub else "",
        "publishdate": published.isoformat() if published else "",
        "nzb_url": nzb_url,
        "description": _plain_text(_child_text(item, "description")),
    }


def _run_search(
    base_url: str,
    api_key: str,
    attempt: dict[str, str],
    cats: list[str],
    offset: int,
    limit: int,
) -> dict[str, Any]:
    params = {
        "apikey": api_key,
        "extended": "1",
        "limit": str(limit),
        "offset": str(offset),
        "cat": ",".join(cats),
        **attempt,
    }
    root = _get_xml(api_url(base_url), params)
    _raise_if_error(root)
    return parse_feed(root)


def _listed_sort_key(item: dict[str, Any]) -> tuple:
    return (_parse_iso(item.get("pubdate")), item.get("title") or "")


def _parse_iso(value: str) -> datetime:
    if not value:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return datetime.fromtimestamp(0, tz=timezone.utc)


def _parse_date(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except (TypeError, ValueError, IndexError):
        pass
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y"):
        try:
            parsed = datetime.strptime(text[:19] if fmt != "%Y" else text[:4], fmt)
            return parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _attrs(item: ET.Element) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    categories: list[str] = []
    for child in item.iter():
        if _local(child.tag) != "attr":
            continue
        name = (child.attrib.get("name") or "").strip().lower()
        value = child.attrib.get("value") or ""
        if not name:
            continue
        if name == "category":
            categories.append(value)
        else:
            attrs[name] = value
    if categories:
        attrs["category"] = categories[0]
        attrs["category_ids"] = categories
    return attrs


def _get_xml(url: str, params: dict[str, str]) -> ET.Element:
    data, _headers = _get_bytes(url + "?" + urlencode(params))
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        snippet = data[:180].decode("utf-8", errors="replace")
        raise IndexerError(f"Indexer-Antwort ist kein XML: {snippet}") from exc


def _get_bytes(url: str, timeout: int = 30) -> tuple[bytes, dict[str, str]]:
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": USER_AGENT, "Accept": "*/*"}) as client:
            response = client.get(url)
            response.raise_for_status()
            headers = {key: value for key, value in response.headers.items()}
            return response.content, headers
    except httpx.HTTPStatusError as exc:
        raise IndexerError(f"Indexer antwortet mit HTTP {exc.response.status_code}") from exc
    except httpx.TimeoutException as exc:
        raise IndexerError("Indexer antwortet nicht") from exc
    except httpx.HTTPError as exc:
        raise IndexerError(f"Indexer nicht erreichbar: {exc}") from exc


def _raise_if_error(root: ET.Element) -> None:
    if _local(root.tag) == "error":
        code = root.attrib.get("code") or ""
        description = root.attrib.get("description") or "Unbekannter Indexer-Fehler"
        raise IndexerError(f"{description} ({code})" if code else description)
    error = _first(root, "error")
    if error is not None:
        code = error.attrib.get("code") or ""
        description = error.attrib.get("description") or "Unbekannter Indexer-Fehler"
        raise IndexerError(f"{description} ({code})" if code else description)


def _with_apikey(url: str, api_key: str) -> str:
    if not api_key:
        return url
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if "apikey" not in query and "r" not in query:
        query["apikey"] = api_key
        parsed = parsed._replace(query=urlencode(query))
        return urlunparse(parsed)
    return url


def _filename_from_headers(headers: dict[str, str]) -> str:
    disposition = headers.get("Content-Disposition") or headers.get("content-disposition") or ""
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disposition, re.I)
    if match:
        return match.group(1).strip()
    return ""


def _looks_like_nzb(data: bytes) -> bool:
    head = data[:400].lstrip().lower()
    return b"<nzb" in head or (head.startswith(b"<?xml") and b"nzb" in data[:2000].lower())


def _plain_text(value: str) -> str:
    text = value or ""
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _child_text(element: ET.Element, name: str) -> str:
    child = _first(element, name)
    if child is None or child.text is None:
        return ""
    return child.text.strip()


def _first(element: ET.Element, name: str) -> ET.Element | None:
    wanted = name.lower()
    for child in list(element):
        if _local(child.tag) == wanted:
            return child
    if _local(element.tag) == wanted:
        return element
    return None


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    wanted = name.lower()
    return [child for child in list(element) if _local(child.tag) == wanted]


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1].lower()


def _to_int(value: Any) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _unique(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result
