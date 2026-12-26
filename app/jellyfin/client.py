"""Minimal Jellyfin client for playlist list/sync."""

from __future__ import annotations

import httpx

from app.core.logging import logger
from app.core.settings import APP_NAME, APP_VERSION
from app.jellyfin import config
from app.navidrome import match as nd_match


class JellyfinError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _map_audio(raw: dict) -> dict:
    artists = raw.get("Artists") or []
    artist = ""
    if isinstance(artists, list) and artists:
        artist = str(artists[0] or "")
    if not artist:
        artist = str(raw.get("AlbumArtist") or raw.get("Artist") or "")
    return {
        "id": str(raw.get("Id") or ""),
        "title": str(raw.get("Name") or raw.get("title") or ""),
        "artist": artist,
        "album": str(raw.get("Album") or ""),
        "duration": int(raw.get("RunTimeTicks") or 0) // 10_000_000 if raw.get("RunTimeTicks") else 0,
        "source": "jellyfin",
        "kind": "song",
        "playlistItemId": str(raw.get("PlaylistItemId") or ""),
    }


def _map_playlist(raw: dict) -> dict:
    return {
        "id": str(raw.get("Id") or ""),
        "name": str(raw.get("Name") or ""),
        "song_count": int(raw.get("ChildCount") or raw.get("song_count") or 0),
        "source": "jellyfin",
        "kind": "playlist",
        "jellyfinId": str(raw.get("Id") or ""),
    }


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
        if self.user_id:
            return self.user_id
        try:
            me = self._get("/Users/Me")
            if isinstance(me, dict) and me.get("Id"):
                self.user_id = str(me["Id"])
                return self.user_id
        except JellyfinError:
            pass
        try:
            users = self._get("/Users")
        except JellyfinError:
            return self.user_id
        rows = users if isinstance(users, list) else []
        for user in rows:
            if user.get("Policy", {}).get("IsAdministrator"):
                self.user_id = str(user.get("Id") or "")
                if self.user_id:
                    return self.user_id
        if rows:
            self.user_id = str(rows[0].get("Id") or "")
        return self.user_id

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
        """Jellyfin hides playlists on /Items for many API keys; try user routes too."""
        user_id = self.resolve_user_id()
        found: dict[str, dict] = {}

        def ingest(raw_items) -> None:
            for item in raw_items or []:
                if not isinstance(item, dict) or not item.get("Id"):
                    continue
                mapped = _map_playlist(item)
                if mapped["id"]:
                    found[mapped["id"]] = mapped

        queries: list[tuple[str, dict]] = []
        if user_id:
            queries.append(
                (
                    f"/Users/{user_id}/Items",
                    {
                        "IncludeItemTypes": "Playlist",
                        "Recursive": "true",
                        "Fields": "ChildCount",
                        "SortBy": "SortName",
                    },
                )
            )
        queries.append(
            (
                "/Items",
                {
                    "IncludeItemTypes": "Playlist",
                    "Recursive": "true",
                    "Fields": "ChildCount",
                    "SortBy": "SortName",
                    **({"UserId": user_id} if user_id else {}),
                },
            )
        )

        errors: list[str] = []
        for path, params in queries:
            try:
                ingest(self._paged_items(path, params))
            except JellyfinError as exc:
                errors.append(f"{path}: {exc}")

        if user_id:
            try:
                views = self._items_page(f"/Users/{user_id}/Views")
                for view in views:
                    collection = str(view.get("CollectionType") or "").casefold()
                    name = str(view.get("Name") or "").casefold()
                    if collection not in {"playlists", "playlist"} and "playlist" not in name:
                        continue
                    view_id = str(view.get("Id") or "")
                    if not view_id:
                        continue
                    ingest(
                        self._paged_items(
                            f"/Users/{user_id}/Items",
                            {
                                "ParentId": view_id,
                                "IncludeItemTypes": "Playlist",
                                "Fields": "ChildCount",
                                "SortBy": "SortName",
                            },
                        )
                    )
            except JellyfinError as exc:
                errors.append(f"views: {exc}")

        if not found and errors:
            raise JellyfinError(errors[0])
        if not found:
            logger.warning("Jellyfin lieferte keine Playlists (User {})", user_id or "unbekannt")
        mapped = list(found.values())
        mapped.sort(key=lambda item: (item.get("name") or "").casefold())
        return mapped

    def playlist(self, playlist_id: str) -> dict:
        user_id = self.resolve_user_id()
        params = {"Fields": "Artists,Album,Path"}
        if user_id:
            params["UserId"] = user_id
        payload = self._get(f"/Playlists/{playlist_id}/Items", params)
        items = payload.get("Items") if isinstance(payload, dict) else payload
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
            "Fields": "Artists,Album",
        }
        if user_id:
            params["UserId"] = user_id
        payload = self._get("/Items", params)
        items = payload.get("Items") if isinstance(payload, dict) else payload
        return [_map_audio(item) for item in items or [] if isinstance(item, dict)]

    def find_track(self, track: dict) -> dict | None:
        query = " ".join(part for part in (track.get("artist"), track.get("title")) if part).strip()
        candidates = self.search_audio(query, limit=12)
        return nd_match.pick(track, candidates)

    def create_playlist(self, name: str) -> str:
        user_id = self.resolve_user_id()
        if not user_id:
            raise JellyfinError("Jellyfin-Benutzer-ID fehlt", 400)
        payload = self._post("/Playlists", json={"Name": name, "UserId": user_id, "MediaType": "Audio"})
        if isinstance(payload, dict):
            playlist_id = str(payload.get("Id") or payload.get("id") or "")
            if playlist_id:
                return playlist_id
        for playlist in self.playlists():
            if (playlist.get("name") or "").casefold() == name.casefold():
                return playlist["id"]
        raise JellyfinError("Jellyfin hat keine Playlist-ID zurückgegeben")

    def add_items(self, playlist_id: str, item_ids: list[str]) -> None:
        ids = [item for item in item_ids if item]
        if not ids:
            return
        user_id = self.resolve_user_id()
        self._post(f"/Playlists/{playlist_id}/Items", params={"Ids": ",".join(ids), "UserId": user_id})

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
