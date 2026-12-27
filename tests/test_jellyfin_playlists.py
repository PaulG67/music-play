"""Jellyfin playlist listing must use user routes, not only /Items."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.jellyfin.client import JellyfinClient, JellyfinError


class JellyfinPlaylistListTests(unittest.TestCase):
    def client(self) -> JellyfinClient:
        return JellyfinClient({"url": "http://jellyfin.test", "api_key": "token", "user_id": "user-1"})

    def test_uses_user_items_when_global_items_empty(self) -> None:
        def fake_get(path, params=None):
            if path == "/Users/user-1/Items" and (params or {}).get("IncludeItemTypes") == "Playlist" and not (params or {}).get("ParentId"):
                return {"Items": [{"Id": "pl-1", "Name": "Mix", "ChildCount": 4}], "TotalRecordCount": 1}
            if path == "/Items":
                return {"Items": [], "TotalRecordCount": 0}
            if path == "/Users/user-1/Views":
                return {"Items": []}
            return {"Items": []}

        with patch.object(JellyfinClient, "_get", side_effect=fake_get):
            rows = self.client().playlists()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Mix")
        self.assertEqual(rows[0]["id"], "pl-1")

    def test_playlists_view_fallback(self) -> None:
        def fake_get(path, params=None):
            params = params or {}
            if path == "/Users/user-1/Views":
                return {"Items": [{"Id": "view-pl", "Name": "Playlists", "CollectionType": "playlists"}]}
            if path == "/Users/user-1/Items" and params.get("ParentId") == "view-pl":
                return {"Items": [{"Id": "pl-2", "Name": "2015", "ChildCount": 49}]}
            if path in {"/Items", "/Users/user-1/Items"}:
                return {"Items": []}
            return {"Items": []}

        with patch.object(JellyfinClient, "_get", side_effect=fake_get):
            rows = self.client().playlists()
        names = [item["name"] for item in rows]
        self.assertIn("2015", names)

    def test_prefers_users_me(self) -> None:
        seen = []

        def fake_get(path, params=None):
            seen.append(path)
            if path == "/Users/Me":
                return {"Id": "me-9"}
            return []

        client = JellyfinClient({"url": "http://jellyfin.test", "api_key": "token", "user_id": "admin-old"})
        with patch.object(JellyfinClient, "_get", side_effect=fake_get):
            self.assertEqual(client.resolve_user_id(), "me-9")
        self.assertIn("/Users/Me", seen)

    def test_german_playlists_view(self) -> None:
        def fake_get(path, params=None):
            params = params or {}
            if path == "/Users/user-1/Views":
                return {"Items": [{"Id": "view-pl", "Name": "Wiedergabelisten", "CollectionType": ""}]}
            if path == "/Users/user-1/Items" and params.get("ParentId") == "view-pl":
                return {"Items": [{"Id": "pl-de", "Name": "Mix", "Type": "Playlist", "ChildCount": 2}]}
            return {"Items": []}

        with patch.object(JellyfinClient, "_get", side_effect=fake_get):
            rows = self.client().playlists()
        self.assertEqual(rows[0]["id"], "pl-de")

    def test_other_user_when_stored_user_empty(self) -> None:
        def fake_get(path, params=None):
            params = params or {}
            if path == "/Users":
                return [{"Id": "user-1"}, {"Id": "user-2", "Name": "paul"}]
            if path == "/Users/user-2/Items" and params.get("IncludeItemTypes") == "Playlist" and not params.get("ParentId"):
                return {"Items": [{"Id": "pl-u2", "Name": "From Paul", "Type": "Playlist"}]}
            return {"Items": []}

        with patch.object(JellyfinClient, "_get", side_effect=fake_get):
            rows = self.client().playlists()
        self.assertEqual(rows[0]["name"], "From Paul")

    def test_empty_without_hard_fail_is_empty_list(self) -> None:
        with patch.object(JellyfinClient, "_get", return_value={"Items": []}):
            self.assertEqual(self.client().playlists(), [])

    def test_raises_when_every_route_fails(self) -> None:
        with patch.object(JellyfinClient, "_get", side_effect=JellyfinError("HTTP 401", 401)):
            with self.assertRaises(JellyfinError):
                self.client().playlists()

    def test_counts_items_when_childcount_is_zero(self) -> None:
        def fake_get(path, params=None):
            params = params or {}
            if path == "/Users/user-1/Items" and params.get("IncludeItemTypes") == "Playlist" and not params.get("ParentId"):
                return {"Items": [{"Id": "pl-gothic", "Name": "Epic Dark Gothic", "Type": "Playlist", "ChildCount": 0}]}
            if path == "/Playlists/pl-gothic/Items":
                return {"Items": [{"Id": "t1", "Name": "Track"}], "TotalRecordCount": 12}
            return {"Items": []}

        with patch.object(JellyfinClient, "_get", side_effect=fake_get):
            rows = self.client().playlists()
        self.assertEqual(rows[0]["name"], "Epic Dark Gothic")
        self.assertEqual(rows[0]["song_count"], 12)

    def test_find_track_accepts_jellyfin_hit_without_artist(self) -> None:
        def fake_get(path, params=None):
            params = params or {}
            if path == "/Users/user-1/Items" and params.get("SearchTerm"):
                return {"Items": [{"Id": "jf-1", "Name": "Darkest Hour", "Type": "Audio"}]}
            return {"Items": []}

        with patch.object(JellyfinClient, "_get", side_effect=fake_get):
            found = self.client().find_track({"title": "Darkest Hour", "artist": "Some Band"})
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], "jf:jf-1")
        self.assertEqual(found["jellyfinId"], "jf-1")


if __name__ == "__main__":
    unittest.main()
