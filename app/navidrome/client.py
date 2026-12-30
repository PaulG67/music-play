"""Subsonic + native Navidrome HTTP client.

Discovery stays on YouTube Music. This client is only for the user's own
library: search/match, stream, playlists and a full-library scan after import.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from urllib.parse import urlencode

import httpx

from app.core.logging import logger
from app.navidrome import config, ids as nd_ids

CLIENT_NAME = "MusicPlay"
API_VERSION = "1.16.1"
_NATIVE_LOCK = threading.Lock()
_NATIVE_TOKENS: dict[str, str] = {}
_NATIVE_BLOCK_UNTIL: dict[str, float] = {}


class NavidromeError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _collection(body: dict, wrapper: str, item: str) -> list:
    """Subsonic JSON is inconsistent: one item is an object, many are a list,
    and some servers skip the wrapper entirely."""
    block = (body or {}).get(wrapper)
    if isinstance(block, list):
        return block
    if isinstance(block, dict):
        return _as_list(block.get(item))
    return _as_list((body or {}).get(item))


def _cover_url(cover_id: str | None) -> str | None:
    if not cover_id:
        return None
    return f"/api/navidrome/cover/{cover_id}"


def map_song(raw: dict, *, youtube_id: str | None = None) -> dict:
    # Playlist tracks expose the row number as id and the library song as mediaFileId.
    navidrome_id = str(raw.get("mediaFileId") or raw.get("id") or "")
    duration = raw.get("duration") or 0
    try:
        duration = int(duration)
    except (TypeError, ValueError):
        duration = 0
    track_id = youtube_id or nd_ids.wrap(navidrome_id)
    return {
        "id": track_id,
        "title": raw.get("title") or raw.get("name") or "",
        "artist": raw.get("artist") or raw.get("albumArtist") or "",
        "artist_id": nd_ids.wrap(str(raw.get("artistId") or "")) or None,
        "album": raw.get("album") or "",
        "album_id": nd_ids.wrap(str(raw.get("albumId") or "")) or None,
        "duration": duration,
        "thumbnail": _cover_url(raw.get("coverArt") or raw.get("albumId") or navidrome_id),
        "year": raw.get("year"),
        "track_no": raw.get("track") or raw.get("trackNumber"),
        "disc_no": raw.get("discNumber"),
        "genre": raw.get("genre"),
        "path": raw.get("path") or "",
        "suffix": raw.get("suffix") or "",
        "bitrate": _as_int(raw.get("bitRate") or raw.get("bitrate")),
        "navidromeId": navidrome_id,
        "missing": bool(raw.get("missing")),
        "inLibrary": True,
        "source": "navidrome" if not youtube_id else "both",
        "kind": "song",
    }


def map_album(raw: dict) -> dict:
    album_id = str(raw.get("id") or "")
    return {
        "id": nd_ids.wrap(album_id),
        "name": raw.get("name") or raw.get("title") or "",
        "title": raw.get("name") or raw.get("title") or "",
        "artist": raw.get("artist") or raw.get("albumArtist") or "",
        "artist_id": nd_ids.wrap(str(raw.get("artistId") or "")) or None,
        "thumbnail": _cover_url(raw.get("coverArt") or album_id),
        "year": raw.get("year"),
        "song_count": raw.get("songCount") or 0,
        "duration": raw.get("duration") or 0,
        "navidromeId": album_id,
        "source": "navidrome",
        "kind": "album",
        "inLibrary": True,
    }


def map_artist(raw: dict) -> dict:
    artist_id = str(raw.get("id") or "")
    return {
        "id": nd_ids.wrap(artist_id),
        "name": raw.get("name") or "",
        "title": raw.get("name") or "",
        "thumbnail": _cover_url(raw.get("coverArt") or artist_id),
        "album_count": raw.get("albumCount") or 0,
        "navidromeId": artist_id,
        "source": "navidrome",
        "kind": "artist",
        "inLibrary": True,
    }


def map_playlist(raw: dict) -> dict:
    playlist_id = str(raw.get("id") or "")
    return {
        "id": nd_ids.wrap(playlist_id),
        "name": raw.get("name") or "",
        "comment": raw.get("comment") or "",
        "song_count": raw.get("songCount") or 0,
        "duration": raw.get("duration") or 0,
        "thumbnail": _cover_url(raw.get("coverArt") or playlist_id),
        "navidromeId": playlist_id,
        "source": "navidrome",
        "kind": "playlist",
        "owner": raw.get("owner") or "",
    }


class NavidromeClient:
    def __init__(self, data: dict | None = None):
        self.data = data or config.load()
        self.base = (self.data.get("url") or "").rstrip("/")
        self.username = self.data.get("username") or ""
        self.password = self.data.get("password") or ""
        self._jwt: str | None = None
        self._http = httpx.Client(follow_redirects=True, timeout=httpx.Timeout(12.0, read=60.0))

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "NavidromeClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def ready(self) -> bool:
        return bool(self.base and self.username and self.password)

    def _auth_params(self) -> dict[str, str]:
        salt = secrets.token_hex(6)
        token = hashlib.md5((self.password + salt).encode("utf-8")).hexdigest()
        return {
            "u": self.username,
            "t": token,
            "s": salt,
            "v": API_VERSION,
            "c": CLIENT_NAME,
            "f": "json",
        }

    def rest_url(self, method: str, extra: dict | None = None) -> str:
        params = self._auth_params()
        if extra:
            for key, value in extra.items():
                if value is None or value == "":
                    continue
                params[key] = value
        endpoint = method if method.endswith(".view") else f"{method}.view"
        return f"{self.base}/rest/{endpoint}?{urlencode(params, doseq=True)}"

    def _rest(self, method: str, extra: dict | None = None) -> dict:
        if not self.ready:
            raise NavidromeError("Navidrome ist nicht konfiguriert", 400)
        url = self.rest_url(method, extra)
        try:
            response = self._http.get(url)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise NavidromeError(f"Navidrome nicht erreichbar: {exc}") from exc
        except ValueError as exc:
            raise NavidromeError("Navidrome lieferte keine JSON-Antwort") from exc

        body = payload.get("subsonic-response") or payload
        if body.get("status") != "ok":
            error = body.get("error") or {}
            raise NavidromeError(error.get("message") or "Navidrome-Fehler", 502)
        return body

    def ping(self) -> dict:
        body = self._rest("ping")
        return {
            "ok": True,
            "type": body.get("type") or "navidrome",
            "version": body.get("serverVersion") or body.get("version") or "",
        }

    def search(self, query: str, songs: int = 25, albums: int = 8, artists: int = 8) -> dict:
        body = self._rest(
            "search3",
            {
                "query": query,
                "songCount": songs,
                "albumCount": albums,
                "artistCount": artists,
            },
        )
        result = body.get("searchResult3") or {}
        return {
            "songs": [map_song(item) for item in _as_list(result.get("song"))],
            "albums": [map_album(item) for item in _as_list(result.get("album"))],
            "artists": [map_artist(item) for item in _as_list(result.get("artist"))],
        }

    def get_song(self, song_id: str) -> dict | None:
        mapped = None
        try:
            body = self._rest("getSong", {"id": song_id})
            raw = body.get("song")
            mapped = map_song(raw) if raw else None
        except NavidromeError as exc:
            logger.debug("getSong (Subsonic): {}", exc)
        has_path = bool(mapped and (mapped.get("path") or mapped.get("filePath")))
        if has_path:
            return mapped
        native = self._native_song(song_id)
        if native:
            native_path = str(native.get("path") or "").strip()
            if mapped is None:
                mapped = map_song(native)
            if native_path:
                mapped["filePath"] = native_path
                if not mapped.get("path"):
                    mapped["path"] = native_path
        return mapped

    def _native_song(self, song_id: str) -> dict | None:
        song_id = (song_id or "").strip()
        headers = self._native_headers()
        if not song_id or not headers:
            return None
        try:
            response = self._http.get(
                f"{self.base}/api/song/{song_id}",
                headers={**headers, "Accept": "application/json"},
                timeout=8.0,
            )
            response.raise_for_status()
            ctype = (response.headers.get("content-type") or "").lower()
            if "json" not in ctype or len(response.content) > 1_000_000:
                return None
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Navidrome /api/song/{} nicht lesbar: {}", song_id, exc)
            return None
        return payload if isinstance(payload, dict) else None

    def get_album(self, album_id: str) -> dict | None:
        body = self._rest("getAlbum", {"id": album_id})
        raw = body.get("album")
        if not raw:
            return None
        album = map_album(raw)
        album["tracks"] = [map_song(item) for item in _as_list(raw.get("song"))]
        album["song_count"] = len(album["tracks"])
        return album

    def get_artist(self, artist_id: str) -> dict | None:
        body = self._rest("getArtist", {"id": artist_id})
        raw = body.get("artist")
        if not raw:
            return None
        artist = map_artist(raw)
        artist["albums"] = [map_album(item) for item in _as_list(raw.get("album"))]
        songs: list[dict] = []
        for album in artist["albums"][:8]:
            detail = self.get_album(nd_ids.unwrap(album["id"]) or "")
            if detail:
                songs.extend(detail.get("tracks") or [])
        artist["top_songs"] = songs[:20]
        artist["related"] = []
        return artist

    def album_list(self, list_type: str = "recent", size: int = 24, offset: int = 0) -> list[dict]:
        body = self._rest("getAlbumList2", {"type": list_type, "size": size, "offset": offset})
        return [map_album(item) for item in _collection(body, "albumList2", "album")]

    def _native_headers(self) -> dict[str, str] | None:
        token = self.login_native()
        if not token:
            return None
        return {
            "x-nd-authorization": f"Bearer {token}",
            "Authorization": f"Bearer {token}",
        }

    def playlists(self) -> list[dict]:
        by_id: dict[str, dict] = {}
        try:
            body = self._rest("getPlaylists")
            for raw in _collection(body, "playlists", "playlist"):
                playlist_id = str(raw.get("id") or "")
                if playlist_id:
                    by_id[playlist_id] = raw
        except NavidromeError as exc:
            logger.debug("getPlaylists (Subsonic): {}", exc)
        # Native list can hang (login + pagination). Use it only as fallback, or
        # as a single extra page so the download picker stays fast.
        native_limit = 2000 if not by_id else 100
        for raw in self._native_playlists(timeout=8.0, page=100, limit=native_limit):
            playlist_id = str(raw.get("id") or "")
            if playlist_id:
                by_id[playlist_id] = raw
        mapped = [map_playlist(item) for item in by_id.values()]
        mapped.sort(key=lambda item: (item.get("name") or "").casefold())
        return mapped

    def _native_playlists(self, *, timeout: float = 10.0, page: int = 100, limit: int = 2000) -> list[dict]:
        headers = self._native_headers()
        if not headers:
            return []
        rows: list[dict] = []
        seen: set[str] = set()
        start = 0
        while start < limit:
            try:
                response = self._http.get(
                    f"{self.base}/api/playlist",
                    params={"_start": start, "_end": start + page},
                    headers={**headers, "Accept": "application/json"},
                    timeout=timeout,
                )
                response.raise_for_status()
                batch = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                if start == 0:
                    logger.warning("Navidrome /api/playlist nicht verfügbar: {}", exc)
                break
            if not isinstance(batch, list) or not batch:
                break
            new_rows = 0
            for raw in batch:
                playlist_id = str(raw.get("id") or "")
                if not playlist_id or playlist_id in seen:
                    continue
                seen.add(playlist_id)
                new_rows += 1
                rows.append(
                    {
                        "id": playlist_id,
                        "name": raw.get("name") or "",
                        "comment": raw.get("comment") or "",
                        "songCount": raw.get("songCount") or len(raw.get("tracks") or []) or 0,
                        "duration": raw.get("duration") or 0,
                        "owner": raw.get("ownerName") or raw.get("owner") or "",
                        "coverArt": raw.get("coverArtId") or raw.get("id"),
                    }
                )
            if new_rows == 0 or len(batch) < page:
                break
            start += page
        logger.info("Navidrome-Playlists nativ: {}", len(rows))
        return rows

    def get_playlist(self, playlist_id: str) -> dict | None:
        raw_id = nd_ids.unwrap(playlist_id) or playlist_id
        try:
            body = self._rest("getPlaylist", {"id": raw_id})
            raw = body.get("playlist")
            if raw:
                playlist = map_playlist(raw)
                playlist["tracks"] = [map_song(item) for item in _as_list(raw.get("entry"))]
                playlist["song_count"] = len(playlist["tracks"])
                return playlist
        except NavidromeError as exc:
            logger.debug("getPlaylist (Subsonic): {}", exc)
        return self._native_playlist(raw_id)

    def get_playlist_native(self, playlist_id: str) -> dict | None:
        return self._native_playlist(playlist_id)

    def _native_playlist(self, playlist_id: str) -> dict | None:
        playlist_id = nd_ids.unwrap(playlist_id) or playlist_id
        token = self.login_native()
        if not token:
            return None
        headers = {"x-nd-authorization": f"Bearer {token}"}
        try:
            meta = self._http.get(f"{self.base}/api/playlist/{playlist_id}", headers=headers, timeout=30.0)
            meta.raise_for_status()
            raw = meta.json() or {}
            entries = []
            start = 0
            page = 100
            while start < 5000:
                tracks_resp = self._http.get(
                    f"{self.base}/api/playlist/{playlist_id}/tracks",
                    params={"_start": start, "_end": start + page, "_sort": "id", "_order": "ASC"},
                    headers=headers,
                    timeout=30.0,
                )
                if not tracks_resp.is_success:
                    break
                batch = tracks_resp.json()
                if not isinstance(batch, list) or not batch:
                    break
                entries.extend(batch)
                if len(batch) < page:
                    break
                start += page
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Navidrome Playlist {} nativ nicht ladbar: {}", playlist_id, exc)
            return None
        if not isinstance(entries, list):
            entries = []
        playlist = map_playlist(
            {
                "id": str(raw.get("id") or playlist_id),
                "name": raw.get("name") or "",
                "comment": raw.get("comment") or "",
                "songCount": raw.get("songCount") or len(entries),
                "duration": raw.get("duration") or 0,
                "owner": raw.get("ownerName") or raw.get("owner") or "",
                "coverArt": raw.get("coverArtId") or raw.get("id") or playlist_id,
            }
        )
        playlist["tracks"] = [map_song(item) for item in entries]
        playlist["song_count"] = len(playlist["tracks"])
        return playlist

    def add_songs_to_playlist(self, playlist_id: str, song_ids: list[str]) -> None:
        raw_id = nd_ids.unwrap(playlist_id) or playlist_id
        ids = [nd_ids.unwrap(item) or item for item in song_ids if item]
        if not raw_id or not ids:
            return
        self._rest("updatePlaylist", {"playlistId": raw_id, "songIdToAdd": ids})

    def remove_songs_from_playlist(
        self,
        playlist_id: str,
        *,
        indexes: list[int] | None = None,
        song_ids: list[str] | None = None,
    ) -> None:
        raw_id = nd_ids.unwrap(playlist_id) or playlist_id
        if not raw_id:
            raise NavidromeError("Ungültige Playlist", 400)
        remove_indexes = [int(item) for item in (indexes or []) if item is not None]
        raw_songs = [nd_ids.unwrap(item) or item for item in (song_ids or []) if item]
        if not remove_indexes and raw_songs:
            playlist = self.get_playlist(raw_id) or {}
            wanted = set(raw_songs)
            for position, track in enumerate(playlist.get("tracks") or []):
                nid = str(track.get("navidromeId") or "")
                tid = str(track.get("id") or "").removeprefix("nd:")
                if nid in wanted or tid in wanted:
                    remove_indexes.append(position)
        if not remove_indexes:
            raise NavidromeError("Titel nicht in der Playlist", 404)
        self._rest("updatePlaylist", {"playlistId": raw_id, "songIndexToRemove": remove_indexes})

    def create_playlist(self, name: str, song_ids: list[str], playlist_id: str | None = None) -> str | None:
        form = dict(self._auth_params())
        raw_playlist_id = (nd_ids.unwrap(playlist_id) or playlist_id) if playlist_id else ""
        if raw_playlist_id:
            # Subsonic updates an existing playlist only via playlistId. `id` is ignored
            # and Navidrome then creates a second playlist with the same name.
            form["playlistId"] = raw_playlist_id
        form["name"] = name
        ids = []
        for song_id in song_ids:
            raw_song = nd_ids.unwrap(song_id) or song_id
            if raw_song:
                ids.append(raw_song)
        if ids:
            form["songId"] = ids
        try:
            # httpx 0.28 needs a mapping here. A list of tuples is treated as raw
            # bytes and raises "sequence item 1: expected a bytes-like object".
            response = self._http.post(f"{self.base}/rest/createPlaylist.view", data=form)
            response.raise_for_status()
            body = (response.json() or {}).get("subsonic-response") or {}
        except httpx.HTTPError as exc:
            raise NavidromeError(f"Playlist konnte nicht gespeichert werden: {exc}") from exc
        if body.get("status") != "ok":
            error = body.get("error") or {}
            raise NavidromeError(error.get("message") or "Playlist fehlgeschlagen")
        created = body.get("playlist") or {}
        saved_id = str(created.get("id") or raw_playlist_id or "")
        if raw_playlist_id and saved_id and saved_id != raw_playlist_id:
            raise NavidromeError("Playlist wurde neu angelegt statt aktualisiert")
        return saved_id or None

    def delete_playlist(self, playlist_id: str) -> None:
        raw_id = nd_ids.unwrap(playlist_id) or playlist_id
        headers = self._native_headers()
        last_error = None
        if headers:
            try:
                response = self._http.delete(
                    f"{self.base}/api/playlist/{raw_id}",
                    headers=headers,
                    timeout=30.0,
                )
                if response.status_code in {200, 202, 204, 404}:
                    return
                last_error = f"HTTP {response.status_code}: {response.text[:180]}"
            except httpx.HTTPError as exc:
                last_error = str(exc)
        try:
            self._rest("deletePlaylist", {"id": raw_id})
            return
        except NavidromeError as exc:
            last_error = str(exc)
        raise NavidromeError(f"Playlist konnte in Navidrome nicht gelöscht werden: {last_error or raw_id}")

    def start_scan(self) -> None:
        try:
            self._rest("startScan")
        except NavidromeError as exc:
            logger.warning("Navidrome-Scan konnte nicht gestartet werden: {}", exc)

    def scan_status(self) -> dict:
        try:
            body = self._rest("getScanStatus")
        except NavidromeError:
            return {"scanning": False, "count": 0}
        status = body.get("scanStatus") or {}
        return {"scanning": bool(status.get("scanning")), "count": status.get("count") or 0}

    def stream_url(self, song_id: str) -> str:
        return self.rest_url("stream", {"id": song_id, "format": "raw"})

    def cover_url(self, cover_id: str, size: int = 544) -> str:
        return self.rest_url("getCoverArt", {"id": cover_id, "size": size})

    def login_native(self) -> str | None:
        if self._jwt:
            return self._jwt
        cache_key = f"{self.base}|{self.username}"
        with _NATIVE_LOCK:
            cached = _NATIVE_TOKENS.get(cache_key)
            if cached:
                self._jwt = cached
                return cached
            blocked_until = _NATIVE_BLOCK_UNTIL.get(cache_key, 0.0)
        if time.time() < blocked_until:
            return None
        try:
            response = self._http.post(
                f"{self.base}/auth/login",
                json={"username": self.username, "password": self.password},
                headers={"Content-Type": "application/json"},
                timeout=8.0,
            )
            if response.status_code == 429:
                with _NATIVE_LOCK:
                    _NATIVE_BLOCK_UNTIL[cache_key] = time.time() + 20
                    cached = _NATIVE_TOKENS.get(cache_key)
                logger.warning("Navidrome-Login fehlgeschlagen: 429 Too Many Requests")
                if cached:
                    self._jwt = cached
                return cached
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Navidrome-Login fehlgeschlagen: {}", exc)
            return None
        token = payload.get("token") or (payload.get("data") or {}).get("token")
        if token:
            self._jwt = token
            with _NATIVE_LOCK:
                _NATIVE_TOKENS[cache_key] = token
                _NATIVE_BLOCK_UNTIL.pop(cache_key, None)
        else:
            logger.warning("Navidrome-Login ohne Token: {}", list(payload)[:8])
        return self._jwt

    def list_songs(self, limit: int = 20000, page: int = 500) -> list[dict]:
        """Pull the whole library via the native API when available."""
        token = self.login_native()
        if not token:
            return []

        songs: list[dict] = []
        start = 0
        headers = {"x-nd-authorization": f"Bearer {token}"}
        while start < limit:
            end = min(start + page, limit)
            try:
                response = self._http.get(
                    f"{self.base}/api/song",
                    params={"_start": start, "_end": end, "_sort": "title", "_order": "ASC"},
                    headers=headers,
                    timeout=30.0,
                )
                response.raise_for_status()
                batch = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                logger.debug("Navidrome /api/song nicht verfügbar: {}", exc)
                break
            if not isinstance(batch, list) or not batch:
                break
            for raw in batch:
                songs.append(
                    {
                        "id": str(raw.get("id") or ""),
                        "title": raw.get("title") or "",
                        "artist": raw.get("artist") or "",
                        "album": raw.get("album") or "",
                        "duration": int(raw.get("duration") or 0),
                        "path": raw.get("path") or "",
                        "albumId": raw.get("albumId"),
                        "artistId": raw.get("artistId"),
                        "coverArt": raw.get("coverArtId") or raw.get("albumId") or raw.get("id"),
                        "year": raw.get("year"),
                        "track": raw.get("trackNumber"),
                        "suffix": raw.get("suffix") or "",
                        "bitRate": raw.get("bitRate") or 0,
                        "missing": bool(raw.get("missing")),
                    }
                )
            if len(batch) < page:
                break
            start = end
        return songs
