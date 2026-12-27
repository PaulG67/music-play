"""Local cover fallback after embedding artwork into library files."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.navidrome import artwork
from app.subsonic import media


JPEG = b"\xff\xd8\xff" + (b"\x00" * 40) + b"\xff\xd9"


class CoverDisplayTests(unittest.TestCase):
    def setUp(self) -> None:
        artwork.invalidate_local_cover_cache()
        artwork._RECENT_COVERS.clear()

    def test_folder_cover_is_read_from_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            audio = folder / "song.mp3"
            audio.write_bytes(b"ID3")
            (folder / "cover.jpg").write_bytes(JPEG)
            self.assertEqual(artwork.cover_bytes_for_audio(audio), JPEG)

    def test_recent_embed_is_served_without_navidrome(self) -> None:
        artwork.remember_cover(JPEG, "song-1", "nd:song-1")
        self.assertEqual(artwork.local_cover_bytes("song-1"), JPEG)
        self.assertEqual(artwork.local_cover_bytes("nd:song-1"), JPEG)

    def test_cover_lookup_strips_navidrome_hash(self) -> None:
        self.assertEqual(
            artwork._cover_lookup_ids("mf-abc_deadbeef"),
            ["mf-abc_deadbeef", "mf-abc", "abc_deadbeef", "abc"],
        )
        self.assertEqual(artwork._cover_lookup_ids("nd:al-99"), ["al-99", "99"])

    def test_cover_media_type(self) -> None:
        self.assertEqual(artwork.cover_media_type(JPEG), "image/jpeg")
        self.assertEqual(artwork.cover_media_type(b"\x89PNG\r\n\x1a\nxxxx"), "image/png")


class CoverFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_navidrome_cover_falls_back_to_local_file(self) -> None:
        with (
            patch.object(media.navidrome, "cover_url", return_value="http://navidrome.test/cover"),
            patch.object(media._http, "get", new=AsyncMock(side_effect=RuntimeError("offline"))),
            patch("app.navidrome.artwork.local_cover_bytes", return_value=JPEG),
        ):
            response = await media.fetch_navidrome_cover("song-1", prefer_local=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, JPEG)
        self.assertEqual(response.media_type, "image/jpeg")


if __name__ == "__main__":
    unittest.main()
