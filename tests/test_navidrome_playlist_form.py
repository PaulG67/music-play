"""Navidrome playlist writes must use form mappings, not raw tuple lists."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.navidrome.client import NavidromeClient, NavidromeError, map_song
from app.navidrome import bridge


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class PlaylistTrackIdTests(unittest.TestCase):
    def test_playlist_track_uses_media_file_id(self) -> None:
        mapped = map_song(
            {
                "id": "53",
                "mediaFileId": "5SzTEpoYRxbgAErJc892Jd",
                "title": "The Fate of Ophelia",
                "artist": "Taylor Swift",
                "missing": False,
            }
        )
        self.assertEqual(mapped["navidromeId"], "5SzTEpoYRxbgAErJc892Jd")
        self.assertFalse(mapped["missing"])


class CreatePlaylistFormTests(unittest.TestCase):
    def test_create_playlist_posts_mapping_with_repeated_song_ids(self) -> None:
        client = NavidromeClient(
            {"url": "http://navidrome.test", "username": "paul", "password": "secret"}
        )
        captured: dict = {}

        def fake_post(url, data=None):
            captured["url"] = url
            captured["data"] = data
            return _FakeResponse(
                {"subsonic-response": {"status": "ok", "playlist": {"id": "pl-1"}}}
            )

        client._http.post = fake_post  # type: ignore[method-assign]
        try:
            created = client.create_playlist("Shazam", ["song-a", "nd:song-b"])
        finally:
            client.close()

        self.assertEqual(created, "pl-1")
        self.assertIsInstance(captured["data"], dict)
        self.assertEqual(captured["data"]["name"], "Shazam")
        self.assertEqual(captured["data"]["songId"], ["song-a", "song-b"])
        self.assertEqual(captured["data"]["u"], "paul")

    def test_create_playlist_unwraps_prefixed_playlist_id(self) -> None:
        client = NavidromeClient(
            {"url": "http://navidrome.test", "username": "paul", "password": "secret"}
        )
        captured: dict = {}

        def fake_post(url, data=None):
            captured["data"] = data
            return _FakeResponse(
                {"subsonic-response": {"status": "ok", "playlist": {"id": "pl-1"}}}
            )

        client._http.post = fake_post  # type: ignore[method-assign]
        try:
            client.create_playlist("2026", ["song-a"], playlist_id="nd:pl-1")
        finally:
            client.close()

        self.assertEqual(captured["data"]["playlistId"], "pl-1")
        self.assertNotIn("id", captured["data"])

    def test_create_playlist_rejects_new_id_when_updating(self) -> None:
        client = NavidromeClient(
            {"url": "http://navidrome.test", "username": "paul", "password": "secret"}
        )

        def fake_post(url, data=None):
            return _FakeResponse(
                {"subsonic-response": {"status": "ok", "playlist": {"id": "pl-new"}}}
            )

        client._http.post = fake_post  # type: ignore[method-assign]
        try:
            with self.assertRaises(NavidromeError):
                client.create_playlist("1 Slow", ["song-a"], playlist_id="pl-1")
        finally:
            client.close()

    def test_named_playlist_reuses_existing_shazam_list(self) -> None:
        with (
            patch.object(bridge.config, "configured", return_value=True),
            patch.object(bridge, "find_playlist_id_by_name", return_value="existing-shazam"),
            patch.object(bridge, "NavidromeClient") as client_cls,
        ):
            client = MagicMock()
            client_cls.return_value.__enter__.return_value = client
            created = bridge.create_named_playlist("Shazam", ["wind"])

        self.assertEqual(created, "existing-shazam")
        client.add_songs_to_playlist.assert_called_once_with("existing-shazam", ["wind"])
        client.create_playlist.assert_not_called()


if __name__ == "__main__":
    unittest.main()
