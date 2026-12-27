"""Newznab music parsing, NZB helpers and Usenet file picking."""

from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from app.usenet import download as usenet_download
from app.usenet import newznab


MUSIC_XML = """<?xml version="1.0"?>
<rss>
  <channel>
    <item>
      <title>Daft Punk - Aerodynamic SINGLE FLAC</title>
      <guid>guid-single</guid>
      <pubDate>Mon, 01 Jan 2024 00:00:00 +0000</pubDate>
      <enclosure url="https://indexer.test/nzb?id=1" length="1234" type="application/x-nzb"/>
      <newznab:attr xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/" name="artist" value="Daft Punk"/>
      <newznab:attr xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/" name="album" value="Aerodynamic"/>
      <newznab:attr xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/" name="category" value="3040"/>
    </item>
    <item>
      <title>Daft Punk - Discovery FLAC</title>
      <guid>guid-album</guid>
      <enclosure url="https://indexer.test/nzb?id=2&amp;apikey=secret" length="9999" type="application/x-nzb"/>
      <newznab:attr xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/" name="artist" value="Daft Punk"/>
      <newznab:attr xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/" name="album" value="Discovery"/>
    </item>
  </channel>
</rss>
"""


class UsenetParseTests(unittest.TestCase):
    def test_parse_music_release_single(self) -> None:
        parsed = newznab.parse_music_release("Daft Punk - Aerodynamic SINGLE FLAC")
        self.assertEqual(parsed["artist"], "Daft Punk")
        self.assertTrue(parsed["album"])

    def test_parse_feed_and_prefer_single(self) -> None:
        parsed = newznab.parse_feed(ET.fromstring(MUSIC_XML))
        items = [newznab._enrich_music_item(item) for item in parsed["items"]]
        self.assertEqual(len(items), 2)
        preferred, kind = newznab.prefer_song_releases(items, "Aerodynamic")
        self.assertEqual(kind, "single")
        self.assertEqual(preferred[0]["guid"], "guid-single")

    def test_strip_apikey(self) -> None:
        cleaned = newznab.strip_apikey("https://indexer.test/nzb?id=2&apikey=secret")
        self.assertNotIn("secret", cleaned)
        self.assertIn("id=2", cleaned)

    def test_music_item_matches_track_from_album_release(self) -> None:
        item = {"title": "Daft Punk - Discovery FLAC", "artist": "Daft Punk", "album": "Discovery"}
        self.assertTrue(newznab.music_item_matches_artist(item, "Daft Punk"))
        self.assertTrue(newznab.music_item_matches_track(item, "Aerodynamic", "Discovery"))


class UsenetPickTests(unittest.TestCase):
    def test_pick_matching_track_from_album_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "01 - One More Time.flac").write_bytes(b"fLaC" + b"\x00" * 32)
            wanted = folder / "03 - Aerodynamic.flac"
            wanted.write_bytes(b"fLaC" + b"\x00" * 32)
            picked = usenet_download.pick_audio_file(
                folder, {"title": "Aerodynamic", "artist": "Daft Punk"}
            )
            self.assertEqual(picked.name, wanted.name)

    def test_resolve_storage_maps_sab_complete_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "Daft Punk - Discovery"
            album.mkdir()
            (album / "track.flac").write_bytes(b"x")
            with patch("app.usenet.download.usenet_config.load", return_value={
                "download_dir": str(root),
                "sab_complete_dir": "/data/complete",
            }):
                found = usenet_download.resolve_storage_path("/data/complete/Daft Punk - Discovery")
            self.assertEqual(found, album.resolve())
