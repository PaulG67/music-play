"""Shazam / CSV / YouTube parsing for the built-in Hub."""

from __future__ import annotations

import unittest

from app.hub.parse import (
    extract_youtube_url,
    looks_like_csv,
    parse_csv_text,
    parse_import_text,
    parse_shazam_many,
    parse_shazam_text,
    video_id_from_url,
)


class HubParseTests(unittest.TestCase):
    def test_shazam_von(self) -> None:
        track = parse_shazam_text("Midnight City von M83")
        self.assertEqual(track["title"], "Midnight City")
        self.assertEqual(track["artist"], "M83")

    def test_shazam_by_with_url(self) -> None:
        track = parse_shazam_text("Waterloo by ABBA https://www.shazam.com/track/1")
        self.assertEqual(track["title"], "Waterloo")
        self.assertEqual(track["artist"], "ABBA")

    def test_shazam_many_lines(self) -> None:
        tracks = parse_shazam_many("A von B\nC von D\n")
        self.assertEqual(len(tracks), 2)
        self.assertEqual(tracks[1]["title"], "C")

    def test_csv_soundiiz_headers(self) -> None:
        text = "Artist,Title,Album\nABBA,Waterloo,Waterloo\n"
        tracks = parse_csv_text(text)
        self.assertEqual(tracks[0]["artist"], "ABBA")
        self.assertEqual(tracks[0]["title"], "Waterloo")
        self.assertTrue(looks_like_csv(text))

    def test_youtube_url(self) -> None:
        url = "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RD"
        self.assertEqual(video_id_from_url(url), "dQw4w9WgXcQ")
        self.assertTrue(extract_youtube_url(f"hör dir das an {url}"))

    def test_import_auto_shazam(self) -> None:
        parsed = parse_import_text("Midnight City von M83")
        self.assertEqual(parsed["format"], "shazam")
        self.assertEqual(parsed["tracks"][0]["artist"], "M83")

    def test_import_auto_youtube(self) -> None:
        parsed = parse_import_text("https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(parsed["format"], "youtube")
        self.assertEqual(parsed["tracks"][0]["id"], "dQw4w9WgXcQ")


if __name__ == "__main__":
    unittest.main()
