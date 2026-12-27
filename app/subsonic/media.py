"""Audio and cover delivery.

Amperfy seeks and downloads for offline use, so byte-range support is
mandatory: partial requests must answer 206 with an accurate `Content-Range`.
"""

import asyncio
import hashlib
import re
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse

from app.core.logging import logger
from app.core.settings import settings
from app.jellyfin import config as jellyfin_config
from app.jellyfin import ids as jf_ids
from app.jellyfin.client import JellyfinClient, JellyfinError
from app.navidrome import bridge as navidrome
from app.navidrome import ids as nd_ids
from app.navidrome import match as nd_match
from app.ytm import client as ytm
from app.ytm import mapper, streams

CHUNK_SIZE = 256 * 1024
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")

_http = httpx.AsyncClient(
    follow_redirects=True,
    timeout=httpx.Timeout(30.0, read=120.0),
    headers={"User-Agent": "Mozilla/5.0 (compatible; Music-Play)"},
)
_prefetching: set[str] = set()
_prefetch_lock = asyncio.Lock()


async def aclose() -> None:
    await _http.aclose()


def parse_range(header: str | None, size: int | None) -> tuple[int, int | None] | None:
    if not header:
        return None
    match = RANGE_RE.search(header)
    if not match:
        return None

    raw_start, raw_end = match.group(1), match.group(2)
    if raw_start == "":
        if not raw_end or size is None:
            return None
        length = int(raw_end)
        return max(size - length, 0), size - 1

    start = int(raw_start)
    end = int(raw_end) if raw_end else (size - 1 if size else None)
    return start, end


# --------------------------------------------------------------------------
# Audio
# --------------------------------------------------------------------------


def _file_iterator(path: Path, start: int, end: int):
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = handle.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def content_disposition(filename: str) -> str:
    """HTTP headers are latin-1; keep an ASCII fallback plus RFC 5987 UTF-8 name."""
    raw = Path(filename or "track").name or "track"
    ascii_name = raw.encode("ascii", "replace").decode("ascii").replace("?", "_").replace('"', "")
    ascii_name = ascii_name or "track"
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(raw)}"


def serve_cached_file(entry: dict, range_header: str | None) -> Response:
    path: Path = entry["path"]
    size = path.stat().st_size
    common = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=86400",
        "Content-Disposition": content_disposition(path.name),
    }

    parsed = parse_range(range_header, size)
    if parsed is None:
        return FileResponse(path, media_type=entry["content_type"], headers=common)

    start, end = parsed
    end = min(end if end is not None else size - 1, size - 1)
    if start >= size:
        return Response(status_code=416, headers={**common, "Content-Range": f"bytes */{size}"})

    return StreamingResponse(
        _file_iterator(path, start, end),
        status_code=206,
        media_type=entry["content_type"],
        headers={
            **common,
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(end - start + 1),
        },
    )


async def _prefetch_to_cache(source: streams.StreamSource) -> None:
    """Pull the whole track into the disk cache in the background.

    The playing client only ever receives the proxied range it asked for; this
    just makes the *next* play (and Amperfy's offline download) instant.
    """
    target = settings.audio_cache_dir / f"{source.video_id}.{source.suffix}"
    partial = target.with_name(target.name + ".part")

    try:
        with partial.open("wb") as handle:
            async with _http.stream("GET", source.url) as upstream:
                if upstream.status_code >= 400:
                    raise RuntimeError(f"HTTP {upstream.status_code}")
                async for chunk in upstream.aiter_bytes(CHUNK_SIZE):
                    handle.write(chunk)
        partial.replace(target)
        await run_in_threadpool(
            streams.register_cached, source.video_id, target, source.content_type, source.suffix, source.bitrate
        )
        logger.debug("Titel {} im Cache abgelegt", source.video_id)
    except Exception as exc:
        logger.warning("Vorab-Caching von {} fehlgeschlagen: {}", source.video_id, exc)
        partial.unlink(missing_ok=True)
    finally:
        async with _prefetch_lock:
            _prefetching.discard(source.video_id)


async def _schedule_prefetch(source: streams.StreamSource) -> None:
    if not settings.cache_enabled:
        return
    async with _prefetch_lock:
        if source.video_id in _prefetching:
            return
        _prefetching.add(source.video_id)
    asyncio.create_task(_prefetch_to_cache(source))


async def _proxy(source: streams.StreamSource, range_header: str | None) -> Response:
    headers = {"Range": range_header} if range_header else {}
    upstream = await _http.send(
        _http.build_request("GET", source.url, headers=headers), stream=True
    )

    if upstream.status_code >= 400:
        await upstream.aclose()
        logger.error("Upstream lieferte {} für {}", upstream.status_code, source.video_id)
        return Response(status_code=502, content=b"Upstream nicht erreichbar")

    passthrough = {}
    for header in ("content-length", "content-range"):
        if header in upstream.headers:
            passthrough[header.title()] = upstream.headers[header]

    async def body():
        try:
            async for chunk in upstream.aiter_bytes(CHUNK_SIZE):
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        media_type=source.content_type,
        headers={
            **passthrough,
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=3600",
        },
    )


def _looks_like_audio(content_type: str | None) -> bool:
    ctype = (content_type or "").split(";")[0].strip().lower()
    if not ctype:
        return True
    if ctype.startswith("audio/"):
        return True
    return ctype in {
        "application/octet-stream",
        "binary/octet-stream",
        "application/ogg",
        "application/mp4",
        "video/mp4",
        "audio/x-m4a",
    }


async def _proxy_remote_audio(url: str, range_header: str | None, *, label: str) -> Response:
    headers = {"Range": range_header} if range_header else {}
    upstream = await _http.send(_http.build_request("GET", url, headers=headers), stream=True)
    content_type = upstream.headers.get("content-type")
    if upstream.status_code >= 400 or not _looks_like_audio(content_type):
        await upstream.aclose()
        logger.error("{} lieferte {} ({}) für Stream", label, upstream.status_code, content_type or "?")
        return Response(status_code=502, content=f"{label}-Stream fehlgeschlagen".encode("utf-8"))

    passthrough = {}
    for header in ("content-length", "content-range", "content-type", "accept-ranges"):
        if header in upstream.headers:
            passthrough[header.title()] = upstream.headers[header]

    async def body():
        try:
            async for chunk in upstream.aiter_bytes(CHUNK_SIZE):
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        media_type=passthrough.get("Content-Type", "audio/mpeg"),
        headers={
            **{k: v for k, v in passthrough.items() if k != "Content-Type"},
            "Accept-Ranges": passthrough.get("Accept-Ranges", "bytes"),
            "Cache-Control": "private, max-age=86400",
        },
    )


_LOCAL_AUDIO_TYPES = {
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "wav": "audio/wav",
    "webm": "audio/webm",
}


def _song_path(track: dict | None) -> str:
    if not track:
        return ""
    return str(track.get("path") or track.get("filePath") or "").strip()


def _merge_navidrome_track(base: dict, extra: dict | None, song_id: str) -> dict:
    merged = {**base, **(extra or {}), "navidromeId": song_id, "id": nd_ids.wrap(song_id)}
    if not _song_path(merged):
        path = _song_path(base) or _song_path(extra)
        if path:
            merged["path"] = path
            merged["filePath"] = path
    return merged


def _local_navidrome_file(song_id: str) -> Path | None:
    """Find the file on the shared music mount from Navidrome's stored path."""
    from app.navidrome import artwork
    from app.navidrome.client import NavidromeClient

    raw = nd_ids.unwrap(song_id) or (song_id or "").strip()
    if not raw:
        return None
    track: dict = {"navidromeId": raw, "id": nd_ids.wrap(raw)}
    indexed = nd_match.indexed_by_id(raw)
    if not indexed or not _song_path(indexed):
        nd_match.refresh_index()
        indexed = nd_match.indexed_by_id(raw)
    if indexed:
        track = _merge_navidrome_track(track, indexed, raw)
    if not _song_path(track):
        try:
            with NavidromeClient() as client:
                song = client.get_song(raw)
            track = _merge_navidrome_track(track, song, raw)
        except Exception as exc:
            logger.debug("Navidrome-Song {} für lokalen Stream nicht lesbar: {}", raw, exc)
    try:
        path = artwork.resolve_audio_path(track)
    except Exception as exc:
        logger.debug("Lokaler Pfad für {} nicht auflösbar: {}", raw, exc)
        return None
    if path is not None and path.is_file():
        return path
    return None


def serve_local_audio(path: Path, range_header: str | None) -> Response:
    suffix = path.suffix.lower().lstrip(".")
    return serve_cached_file(
        {"path": path, "content_type": _LOCAL_AUDIO_TYPES.get(suffix, "audio/mpeg")},
        range_header,
    )


async def stream_navidrome(request: Request, song_id: str) -> Response:
    range_header = request.headers.get("range")
    local = await run_in_threadpool(_local_navidrome_file, song_id)
    if local is not None:
        logger.debug("Spiele {} lokal von {}", song_id, local)
        return serve_local_audio(local, range_header)
    try:
        url = await run_in_threadpool(navidrome.stream_url, song_id)
    except Exception as exc:
        logger.error("Navidrome-Stream für {} nicht auflösbar: {}", song_id, exc)
        return Response(status_code=502, content=b"Navidrome nicht erreichbar")
    return await _proxy_remote_audio(url, range_header, label="Navidrome")


def _jellyfin_stream_url(song_id: str, transcode_mp3: bool = False) -> str:
    with JellyfinClient() as client:
        return client.audio_stream_url(song_id, transcode_mp3=transcode_mp3)


def _jellyfin_item(song_id: str) -> dict | None:
    with JellyfinClient() as client:
        return client.item(song_id)


async def stream_jellyfin(request: Request, song_id: str) -> Response:
    range_header = request.headers.get("range")
    try:
        url = await run_in_threadpool(_jellyfin_stream_url, song_id, False)
    except Exception as exc:
        logger.error("Jellyfin-Stream für {} nicht auflösbar: {}", song_id, exc)
        return Response(status_code=502, content=b"Jellyfin nicht erreichbar")
    response = await _proxy_remote_audio(url, range_header, label="Jellyfin")
    if response.status_code < 400:
        return response
    try:
        mp3_url = await run_in_threadpool(_jellyfin_stream_url, song_id, True)
    except Exception as exc:
        logger.error("Jellyfin-MP3 für {} nicht auflösbar: {}", song_id, exc)
        return response
    return await _proxy_remote_audio(mp3_url, range_header, label="Jellyfin")


async def _fallback_from_meta(request: Request, track: dict) -> Response | None:
    title = str((track or {}).get("title") or "").strip()
    artist = str((track or {}).get("artist") or "").strip()
    if not title:
        return None
    sample = {"title": title, "artist": artist, "album": (track or {}).get("album") or ""}
    try:
        found = await run_in_threadpool(nd_match.resolve, sample)
    except Exception:
        found = None
    if found and found.get("id"):
        nd_response = await stream_navidrome(request, str(found["id"]))
        if nd_response.status_code < 400:
            return nd_response
    query = " ".join(part for part in (artist, title) if part).strip()
    try:
        hits = await run_in_threadpool(ytm.search, query, "songs", 5)
    except Exception:
        hits = []
    for hit in hits or []:
        video_id = str(hit.get("id") or "")
        if video_id and not nd_ids.is_navidrome(video_id) and not jf_ids.is_jellyfin(video_id):
            return await _stream_youtube(request, video_id)
    return None


def _cover_response(data: bytes, media_type: str) -> Response:
    return Response(
        data,
        media_type=media_type,
        headers={"Cache-Control": "no-cache, max-age=0, must-revalidate"},
    )


async def fetch_navidrome_cover(cover_id: str, size: int = 544, prefer_local: bool = False) -> Response:
    from app.navidrome import artwork

    async def local_cover() -> Response | None:
        local = await run_in_threadpool(artwork.local_cover_bytes, cover_id)
        if not local:
            return None
        return _cover_response(local, artwork.cover_media_type(local))

    if prefer_local:
        found = await local_cover()
        if found is not None:
            return found
    try:
        url = await run_in_threadpool(navidrome.cover_url, cover_id, size)
        response = await _http.get(url)
        response.raise_for_status()
        if response.content:
            return _cover_response(
                response.content,
                response.headers.get("content-type", "image/jpeg"),
            )
    except Exception as exc:
        logger.debug("Navidrome-Cover {} nicht abrufbar: {}", cover_id, exc)
    found = await local_cover()
    if found is not None:
        return found
    return Response(
        status_code=404,
        content=b"Kein Cover",
        headers={"Cache-Control": "no-cache, max-age=0, must-revalidate"},
    )


async def _stream_youtube(request: Request, video_id: str) -> Response:
    range_header = request.headers.get("range")
    entry = await run_in_threadpool(streams.cached_entry, video_id)
    if entry:
        return serve_cached_file(entry, range_header)

    source = await run_in_threadpool(streams.resolve_source, video_id)
    if source is None:
        return Response(status_code=404, content=b"Titel nicht abspielbar")

    if source.needs_transcode:
        path = await run_in_threadpool(streams.transcode_to_m4a, source)
        if path is not None:
            entry = await run_in_threadpool(streams.cached_entry, video_id)
            if entry:
                return serve_cached_file(entry, range_header)

    if settings.stream_mode == "redirect":
        return RedirectResponse(source.url, status_code=302)

    await _schedule_prefetch(source)
    return await _proxy(source, range_header)


async def stream_track(request: Request, video_id: str) -> Response:
    jellyfin_song = jf_ids.unwrap(video_id)
    if not jellyfin_song and jellyfin_config.configured() and jf_ids.looks_like_id(video_id):
        jellyfin_song = video_id
    if jellyfin_song:
        response = await stream_jellyfin(request, jellyfin_song)
        if response.status_code < 400:
            return response
        try:
            meta = await run_in_threadpool(_jellyfin_item, jellyfin_song)
        except (JellyfinError, Exception):
            meta = None
        fallback = await _fallback_from_meta(request, meta or {})
        if fallback is not None:
            return fallback
        return Response(status_code=404, content=b"Titel nicht abspielbar")

    navidrome_song = nd_ids.unwrap(video_id)
    youtube_id = "" if navidrome_song else video_id
    if not navidrome_song:
        navidrome_song = await run_in_threadpool(navidrome.resolve_video, video_id)
    if navidrome_song:
        response = await stream_navidrome(request, navidrome_song)
        if response.status_code < 400:
            return response
        if not youtube_id:
            return response

    if youtube_id:
        return await _stream_youtube(request, youtube_id)
    return Response(status_code=404, content=b"Titel nicht abspielbar")


# --------------------------------------------------------------------------
# Cover art
# --------------------------------------------------------------------------


async def fetch_cover(url: str, size: int | None = None) -> Response:
    sized_url = mapper.upscale_thumbnail(url, size or 544) or url
    digest = hashlib.sha1(sized_url.encode("utf-8")).hexdigest()
    path = settings.cover_cache_dir / f"{digest}.jpg"

    if path.exists():
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=604800"})

    try:
        response = await _http.get(sized_url)
        response.raise_for_status()
    except Exception as exc:
        logger.debug("Cover {} nicht abrufbar: {}", sized_url, exc)
        return Response(status_code=404, content=b"Kein Cover")

    path.write_bytes(response.content)
    return Response(
        response.content,
        media_type=response.headers.get("content-type", "image/jpeg"),
        headers={"Cache-Control": "public, max-age=604800"},
    )
