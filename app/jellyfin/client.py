"""Minimal Jellyfin client for playlist list/sync."""

from __future__ import annotations

import httpx

from urllib.parse import urlencode

from app.core.logging import logger
from app.core.settings import APP_NAME, APP_VERSION
from app.jellyfin import config
from app.jellyfin import ids as jf_ids
from app.navidrome import match as nd_match


class JellyfinError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _artist_name(raw: dict) -> str:
    for key in ("Artists", "ArtistItems", "AlbumArtists"):
        value = raw.get(key)
        if not isinstance(value, list) or not value:
            continue
        first = value[0]
        if isinstance(first, str) and first.strip():
            return first.strip()
        if isinstance(first, dict):
            name = str(first.get("Name") or first.get("name") or "").strip()
            if name:
                return name
    return str(raw.get("AlbumArtist") or raw.get("Artist") or "").strip()


def _map_audio(raw: dict) -> dict:
    raw_id = str(raw.get("Id") or "")
    return {
        "id": jf_ids.wrap(raw_id),
        "jellyfinId": raw_id,
        "title": str(raw.get("Name") or raw.get("title") or ""),
        "artist": _artist_name(raw),
        "album": str(raw.get("Album") or ""),
        "duration": int(raw.get("RunTimeTicks") or 0) // 10_000_000 if raw.get("RunTimeTicks") else 0,
        "source": "jellyfin",
        "kind": "song",
        "playlistItemId": str(raw.get("PlaylistItemId") or ""),
    }


def _is_playlist_item(raw: dict) -> bool:
    item_type = str(raw.get("Type") or raw.get("type") or "").casefold()
    return not item_type or item_type in {"playlist", "playlists"}


def _playlist_song_count(raw: dict) -> int:
    for key in ("ChildCount", "RecursiveItemCount", "CumulativeChildCount", "song_count"):
        try:
            value = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    counts = raw.get("ItemCounts")
    if isinstance(counts, dict):
        for key in ("SongCount", "TrackCount", "TotalItemCount"):
            try:
                value = int(counts.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
    return 0


def _map_playlist(raw: dict) -> dict | None:
    if not isinstance(raw, dict) or not _is_playlist_item(raw):
        return None
    playlist_id = str(raw.get("Id") or raw.get("ItemId") or raw.get("Item") or "")
    if not playlist_id:
        return None
    return {
        "id": playlist_id,
        "name": str(raw.get("Name") or ""),
        "song_count": _playlist_song_count(raw),
        "source": "jellyfin",
        "kind": "playlist",
        "jellyfinId": playlist_id,
    }


def _looks_like_playlists_view(view: dict) -> bool:
    collection = str(view.get("CollectionType") or "").casefold()
    name = str(view.get("Name") or "").casefold()
    if collection in {"playlists", "playlist"}:
        return True
    tokens = ("playlist", "wiedergabe", "liste de lecture", "lista de reproducción", "afspeellijst")
    return any(token in name for token in tokens)


class JellyfinClient:
    def __init__(self, data: dict | None = None):
        self.data = data or config.load()
        self.base = (self.data.get("url") or "").rstrip("/")
        self.api_key = self.data.get("api_key") or ""
        self.user_id = self.data.get("user_id") or ""
        self._http = httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(12.0, read=30.0),
            headers={
                "X-Emby-Token": self.api_key,
                "Authorization": (
                    f'MediaBrowser Client="{APP_NAME}", Device="MusicPlay", '
                    f'DeviceId="music-play", Version="{APP_VERSION}", Token="{self.api_key}"'
                ),
                "Accept": "application/json",
            },
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "JellyfinClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def ready(self) -> bool:
        return bool(self.base and self.api_key)

    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base}{path}"

    def _get(self, path: str, params: dict | None = None) -> dict | list:
        if not self.ready:
            raise JellyfinError("Jellyfin ist nicht konfiguriert", 400)
        try:
            response = self._http.get(self._url(path), params=params or {})
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Jellyfin nicht erreichbar: {exc}") from exc
        if response.status_code >= 400:
            raise JellyfinError(f"Jellyfin HTTP {response.status_code}", response.status_code)
        try:
            return response.json()
        except ValueError as exc:
            raise JellyfinError("Jellyfin-Antwort ist kein JSON") from exc

    def _post(self, path: str, *, params: dict | None = None, json: dict | None = None) -> dict | list | None:
        if not self.ready:
            raise JellyfinError("Jellyfin ist nicht konfiguriert", 400)
        try:
            response = self._http.post(self._url(path), params=params or {}, json=json)
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Jellyfin nicht erreichbar: {exc}") from exc
        if response.status_code >= 400:
            raise JellyfinError(f"Jellyfin HTTP {response.status_code}", response.status_code)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def _delete(self, path: str, *, params: dict | None = None) -> None:
        if not self.ready:
            raise JellyfinError("Jellyfin ist nicht konfiguriert", 400)
        try:
            response = self._http.delete(self._url(path), params=params or {})
        except httpx.HTTPError as exc:
            raise JellyfinError(f"Jellyfin nicht erreichbar: {exc}") from exc
        if response.status_code >= 400:
            raise JellyfinError(f"Jellyfin HTTP {response.status_code}", response.status_code)

    def ping(self) -> dict:
        payload = self._get("/System/Info/Public")
        if not isinstance(payload, dict):
            payload = {}
        return {"ok": True, "version": str(payload.get("Version") or "ok"), "server": str(payload.get("ServerName") or "")}

    def resolve_user_id(self) -> str:
        for user_id in self._candidate_user_ids():
            self.user_id = user_id
            return user_id
        return self.user_id

    def _candidate_user_ids(self) -> list[str]:
        ids: list[str] = []
        stored = str(self.data.get("user_id") or self.user_id or "")
        try:
            me = self._get("/Users/Me")
            mine = str((me or {}).get("Id") or "") if isinstance(me, dict) else ""
            if mine:
                ids.append(mine)
                self.user_id = mine
        except JellyfinError:
            pass
        if stored and stored not in ids:
            ids.append(stored)
        try:
            users = self._get("/Users")
            rows = users if isinstance(users, list) else []
            for user in rows:
                uid = str((user or {}).get("Id") or "")
                if uid and uid not in ids:
                    ids.append(uid)
        except JellyfinError:
            pass
        return ids[:24]

    def _items_page(self, path: str, params: dict | None = None) -> list:
        payload = self._get(path, params)
        items = payload.get("Items") if isinstance(payload, dict) else payload
        return [item for item in items or [] if isinstance(item, dict)]

    def _paged_items(self, path: str, params: dict | None = None, *, limit: int = 200) -> list:
        query = dict(params or {})
        query["Limit"] = str(limit)
        start = 0
        rows: list = []
        while start < 4000:
            query["StartIndex"] = str(start)
            try:
                payload = self._get(path, query)
            except JellyfinError as exc:
                if not rows:
                    raise
                logger.warning("Jellyfin-Liste abgebrochen ({}): {}", path, exc)
                break
            chunk = payload.get("Items") if isinstance(payload, dict) else payload
            chunk = [item for item in chunk or [] if isinstance(item, dict)]
            rows.extend(chunk)
            total = 0
            if isinstance(payload, dict):
                try:
                    total = int(payload.get("TotalRecordCount") or 0)
                except (TypeError, ValueError):
                    total = 0
            if not chunk or len(chunk) < limit or (total and len(rows) >= total):
                break
            start += len(chunk)
        return rows

    def playlists(self) -> list[dict]:
        """Playlists live in a per-user virtual folder; /Items is often empty."""
        found: dict[str, dict] = {}

        def ingest(raw_items) -> None:
            for item in raw_items or []:
                mapped = _map_playlist(item)
                if mapped and mapped["id"]:
                    found[mapped["id"]] = mapped

        def try_query(path: str, params: dict | None = None) -> None:
            nonlocal success
            try:
                ingest(self._paged_items(path, params))
                success = True
            except JellyfinError as exc:
                errors.append(f"{path}: {exc}")

        errors: list[str] = []
        success = False
        user_ids = self._candidate_user_ids()
        playlist_query = {
            "IncludeItemTypes": "Playlist",
            "Recursive": "true",
            "Fields": "ChildCount,RecursiveItemCount,CumulativeChildCount",
        }

        for user_id in user_ids:
            try_query(f"/Users/{user_id}/Items", playlist_query)
            try:
                hints = self._get(
                    "/Search/Hints",
                    {
                        "UserId": user_id,
                        "SearchTerm": "*",
                        "IncludeItemTypes": "Playlist",
                        "Limit": "200",
                    },
                )
                ingest((hints or {}).get("SearchHints") if isinstance(hints, dict) else hints)
            except JellyfinError as exc:
                errors.append(f"search {user_id}: {exc}")
            try:
                views = self._items_page(
                    f"/Users/{user_id}/Views",
                    {"IncludeHidden": "true", "IncludeExternalContent": "true"},
                )
            except JellyfinError as exc:
                errors.append(f"views {user_id}: {exc}")
                views = []
            likely = [view for view in views if _looks_like_playlists_view(view)]
            scan = likely or views
            for view in scan:
                view_id = str(view.get("Id") or "")
                if not view_id:
                    continue
                try_query(
                    f"/Users/{user_id}/Items",
                    {
                        "ParentId": view_id,
                        "IncludeItemTypes": "Playlist",
                        "Fields": "ChildCount,RecursiveItemCount,CumulativeChildCount",
                    },
                )
            if found:
                break

        try_query("/Items", {**playlist_query, **({"UserId": user_ids[0]} if user_ids else {})})

        if not found and errors and not success:
            raise JellyfinError(errors[0])
        if not found:
            logger.warning("Jellyfin lieferte keine Playlists (User {})", ",".join(user_ids) or "unbekannt")
        mapped = list(found.values())
        for item in mapped:
            if int(item.get("song_count") or 0) > 0:
                continue
            counted = self._playlist_item_count(item["id"])
            if counted:
                item["song_count"] = counted
        mapped.sort(key=lambda item: (item.get("name") or "").casefold())
        return mapped

    def _playlist_item_count(self, playlist_id: str) -> int:
        user_id = self.resolve_user_id()
        queries: list[tuple[str, dict]] = []
        base = {"Limit": "1"}
        if user_id:
            queries.append((f"/Playlists/{playlist_id}/Items", {**base, "UserId": user_id}))
            queries.append((f"/Users/{user_id}/Items", {"ParentId": playlist_id, "Limit": "1"}))
        queries.append((f"/Playlists/{playlist_id}/Items", dict(base)))
        for path, params in queries:
            try:
                payload = self._get(path, params)
            except JellyfinError:
                continue
            if not isinstance(payload, dict):
                continue
            try:
                total = int(payload.get("TotalRecordCount") or 0)
            except (TypeError, ValueError):
                total = 0
            if total > 0:
                return total
            items = payload.get("Items") or []
            if items:
                return len(items)
        return 0

    def playlist(self, playlist_id: str) -> dict:
        user_id = self.resolve_user_id()
        fields = "Artists,ArtistItems,Album,AlbumArtists,AlbumArtist,Path,PlaylistItemId"
        params = {"Fields": fields}
        if user_id:
            params["UserId"] = user_id
        items = []
        try:
            payload = self._get(f"/Playlists/{playlist_id}/Items", params)
            items = payload.get("Items") if isinstance(payload, dict) else payload
        except JellyfinError:
            items = []
        if not items and user_id:
            try:
                payload = self._get(
                    f"/Users/{user_id}/Items",
                    {"ParentId": playlist_id, "Fields": fields, "Limit": "2000"},
                )
                items = payload.get("Items") if isinstance(payload, dict) else payload
            except JellyfinError:
                items = []
        tracks = [_map_audio(item) for item in items or [] if isinstance(item, dict)]
        name = ""
        try:
            meta = self._get(f"/Items/{playlist_id}", {"UserId": user_id} if user_id else None)
            if isinstance(meta, dict):
                name = str(meta.get("Name") or "")
        except JellyfinError:
            pass
        return {"id": playlist_id, "name": name, "tracks": tracks, "song_count": len(tracks), "source": "jellyfin"}

    def search_audio(self, query: str, limit: int = 12) -> list[dict]:
        query = (query or "").strip()
        if not query:
            return []
        user_id = self.resolve_user_id()
        params = {
            "IncludeItemTypes": "Audio",
            "Recursive": "true",
            "SearchTerm": query,
            "Limit": str(limit),
            "Fields": "Artists,ArtistItems,Album,AlbumArtists,AlbumArtist",
        }
        paths: list[tuple[str, dict]] = []
        if user_id:
            paths.append((f"/Users/{user_id}/Items", dict(params)))
            paths.append(("/Items", {**params, "UserId": user_id}))
        else:
            paths.append(("/Items", params))
        for path, query_params in paths:
            try:
                payload = self._get(path, query_params)
            except JellyfinError:
                continue
            items = payload.get("Items") if isinstance(payload, dict) else payload
            mapped = [_map_audio(item) for item in items or [] if isinstance(item, dict)]
            if mapped:
                return mapped
        return []

    def audio_stream_url(self, item_id: str, *, transcode_mp3: bool = False) -> str:
        raw_id = jf_ids.unwrap(item_id) or (item_id or "").strip()
        if not raw_id:
            raise JellyfinError("Jellyfin-Titel-ID fehlt", 400)
        params = {"api_key": self.api_key}
        user_id = self.resolve_user_id()
        if user_id:
            params["UserId"] = user_id
        if transcode_mp3:
            params["AudioCodec"] = "mp3"
            path = f"/Audio/{raw_id}/stream.mp3"
        else:
            params["Static"] = "true"
            path = f"/Audio/{raw_id}/stream"
        return f"{self._url(path)}?{urlencode(params)}"

    def item(self, item_id: str) -> dict | None:
        raw_id = jf_ids.unwrap(item_id) or (item_id or "").strip()
        if not raw_id:
            return None
        user_id = self.resolve_user_id()
        paths = [f"/Users/{user_id}/Items/{raw_id}"] if user_id else []
        paths.append(f"/Items/{raw_id}")
        for path in paths:
            try:
                payload = self._get(path, {"Fields": "Artists,ArtistItems,Album,AlbumArtists,AlbumArtist"})
            except JellyfinError:
                continue
            if isinstance(payload, dict) and payload.get("Id"):
                return _map_audio(payload)
        return None

    def find_track(self, track: dict) -> dict | None:
        title = str(track.get("title") or "").strip()
        artist = str(track.get("artist") or "").strip()
        queries: list[str] = []
        combo = " ".join(part for part in (artist, title) if part).strip()
        if combo:
            queries.append(combo)
        if title and title.casefold() not in {item.casefold() for item in queries}:
            queries.append(title)
        seen: set[str] = set()
        candidates: list[dict] = []
        for query in queries:
            for item in self.search_audio(query, limit=12):
                item_id = str(item.get("id") or "")
                if not item_id or item_id in seen:
                    continue
                seen.add(item_id)
                candidates.append(item)
            found = nd_match.pick(track, candidates)
            if found:
                return found
        return nd_match.pick(track, candidates, artist_required=False)

    def create_playlist(self, name: str, item_ids: list[str] | None = None) -> str:
        user_id = self.resolve_user_id()
        if not user_id:
            raise JellyfinError("Jellyfin-Benutzer-ID fehlt", 400)
        ids = [jf_ids.unwrap(item) or item for item in (item_ids or []) if item]
        body: dict = {"Name": name, "UserId": user_id, "MediaType": "Audio"}
        if ids:
            body["Ids"] = ids
        payload = None
        try:
            payload = self._post("/Playlists", json=body)
        except JellyfinError:
            params = {"Name": name, "UserId": user_id, "MediaType": "Audio"}
            if ids:
                params["Ids"] = ",".join(ids)
            payload = self._post("/Playlists", params=params)
        if isinstance(payload, dict):
            playlist_id = str(payload.get("Id") or payload.get("id") or "")
            if playlist_id:
                return playlist_id
        for playlist in self.playlists():
            if (playlist.get("name") or "").casefold() == name.casefold():
                return playlist["id"]
        raise JellyfinError("Jellyfin hat keine Playlist-ID zurückgegeben")

    def add_items(self, playlist_id: str, item_ids: list[str]) -> None:
        ids = [jf_ids.unwrap(item) or item for item in item_ids if item]
        if not ids:
            return
        user_id = self.resolve_user_id()
        joined = ",".join(ids)
        param_attempts: list[dict] = []
        if user_id:
            param_attempts.extend(
                [
                    {"ids": joined, "userId": user_id},
                    {"ids": joined, "UserId": user_id},
                    {"Ids": joined, "userId": user_id},
                ]
            )
        param_attempts.append({"ids": joined})
        last_error: JellyfinError | None = None
        for params in param_attempts:
            try:
                self._post(f"/Playlists/{playlist_id}/Items", params=params)
                return
            except JellyfinError as exc:
                last_error = exc
        json_attempts: list[dict] = [{"Ids": ids}]
        if user_id:
            json_attempts.insert(0, {"Ids": ids, "UserId": user_id})
        for body in json_attempts:
            try:
                self._post(f"/Playlists/{playlist_id}/Items", json=body)
                return
            except JellyfinError as exc:
                last_error = exc
        if last_error:
            raise last_error

    def remove_items(self, playlist_id: str, entry_ids: list[str]) -> None:
        ids = [item for item in entry_ids if item]
        if not ids:
            return
        self._delete(f"/Playlists/{playlist_id}/Items", params={"EntryIds": ",".join(ids)})

    def find_playlist_by_name(self, name: str) -> dict | None:
        needle = (name or "").strip().casefold()
        if not needle:
            return None
        for playlist in self.playlists():
            if (playlist.get("name") or "").casefold() == needle:
                return playlist
        return None
