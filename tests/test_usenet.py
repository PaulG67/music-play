"""Newznab music parsing, NZB helpers and SABnzbd handoff."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET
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
        self.assertTrue(newznab.music_item_matches_album(item, "Discovery"))
        self.assertFalse(newznab.music_item_matches_album(item, "Homework"))


class UsenetGrabTests(unittest.TestCase):
    def test_grab_release_hands_nzb_to_sab_with_category(self) -> None:
        candidate = {
            "nzbUrl": "https://indexer.test/nzb?id=1",
            "release": "Daft Punk - Aerodynamic SINGLE FLAC",
            "title": "Aerodynamic",
        }
        song = {"title": "Aerodynamic", "artist": "Daft Punk", "bitrate": 128, "navidromeId": "abc"}
        with (
            patch("app.usenet.download.usenet_config.configured", return_value=True),
            patch(
                "app.usenet.download.usenet_config.load",
                return_value={
                    "indexer_api_key": "idx",
                    "sabnzbd_url": "http://sab.test",
                    "sabnzbd_api_key": "sab",
                    "sabnzbd_category": "music",
                },
            ),
            patch("app.usenet.download.newznab.download_nzb", return_value=(b"<nzb/>", "a.nzb")),
            patch("app.usenet.download.sabnzbd.add_nzb", return_value={"nzo_ids": ["nzo-1"]}) as add_nzb,
            patch("app.usenet.download.sabnzbd.wait_for_completion", return_value={"status": "Completed"}) as wait_sab,
            patch(
                "app.usenet.download.wait_for_library_upgrade",
                return_value={"title": "Aerodynamic", "bitrate": 1411, "suffix": "flac", "path": "/music/a.flac"},
            ) as wait_lib,
        ):
            result = usenet_download.grab_release(candidate, song)
        add_nzb.assert_called_once()
        wait_sab.assert_called_once()
        wait_lib.assert_called_once()
        self.assertEqual(add_nzb.call_args.kwargs.get("category") or add_nzb.call_args[0][4], "music")
        self.assertTrue(result["replaced"])
        self.assertEqual(result["nzoId"], "nzo-1")
        self.assertEqual(result["bitrate"], 1411)
        self.assertEqual(result["category"], "music")

    def test_search_song_singles_only_skips_album_releases(self) -> None:
        items = [
            {
                "title": "Daft Punk - Discovery FLAC",
                "artist": "Daft Punk",
                "album": "Discovery",
                "track": "",
                "nzb_url": "https://indexer.test/album",
            },
            {
                "title": "Daft Punk - Aerodynamic SINGLE FLAC",
                "artist": "Daft Punk",
                "album": "Aerodynamic",
                "track": "Aerodynamic",
                "nzb_url": "https://indexer.test/single",
            },
        ]
        with (
            patch("app.usenet.download.usenet_config.indexer_ready", return_value=True),
            patch(
                "app.usenet.download.usenet_config.load",
                return_value={"indexer_url": "https://indexer.test", "indexer_api_key": "idx"},
            ),
            patch("app.usenet.download._caps", return_value={}),
            patch("app.usenet.download.newznab.search_music", return_value={"items": items}),
        ):
            found = usenet_download.search_song("Daft Punk", "Aerodynamic", singles_only=True)
        self.assertEqual(len(found), 1)
        self.assertIn("SINGLE", found[0]["title"])

    def test_search_album_prefers_flac_album_release(self) -> None:
        items = [
            {
                "title": "Daft Punk - Discovery MP3",
                "artist": "Daft Punk",
                "album": "Discovery",
                "track": "",
                "nzb_url": "https://indexer.test/album-mp3",
                "grabs": 40,
            },
            {
                "title": "Daft Punk - Discovery FLAC",
                "artist": "Daft Punk",
                "album": "Discovery",
                "track": "",
                "nzb_url": "https://indexer.test/album-flac",
                "grabs": 8,
            },
            {
                "title": "Daft Punk - Homework FLAC",
                "artist": "Daft Punk",
                "album": "Homework",
                "track": "",
                "nzb_url": "https://indexer.test/other-album",
                "grabs": 90,
            },
        ]
        with (
            patch("app.usenet.download.usenet_config.indexer_ready", return_value=True),
            patch(
                "app.usenet.download.usenet_config.load",
                return_value={"indexer_url": "https://indexer.test", "indexer_api_key": "idx"},
            ),
            patch("app.usenet.download._caps", return_value={}),
            patch("app.usenet.download.newznab.search_music", return_value={"items": items}),
        ):
            found = usenet_download.search_album("Daft Punk", "Discovery")
        self.assertEqual(len(found), 2)
        self.assertIn("FLAC", found[0]["title"])
        self.assertTrue(all("Discovery" in item["album"] for item in found))

    def test_grab_new_song_waits_for_library_title(self) -> None:
        candidate = {
            "nzbUrl": "https://indexer.test/nzb?id=1",
            "release": "Daft Punk - Aerodynamic SINGLE FLAC",
            "title": "Aerodynamic",
        }
        song = {"title": "Aerodynamic", "artist": "Daft Punk"}
        with (
            patch("app.usenet.download.usenet_config.configured", return_value=True),
            patch(
                "app.usenet.download.usenet_config.load",
                return_value={
                    "indexer_api_key": "idx",
                    "sabnzbd_url": "http://sab.test",
                    "sabnzbd_api_key": "sab",
                    "sabnzbd_category": "music",
                },
            ),
            patch("app.usenet.download.newznab.download_nzb", return_value=(b"<nzb/>", "a.nzb")),
            patch("app.usenet.download.sabnzbd.add_nzb", return_value={"nzo_ids": ["nzo-1"]}),
            patch("app.usenet.download.sabnzbd.wait_for_completion", return_value={"status": "Completed"}),
            patch("app.usenet.download.wait_for_library_upgrade") as wait_upgrade,
            patch(
                "app.usenet.download.wait_for_library_song",
                return_value={"id": "new-1", "navidromeId": "new-1", "title": "Aerodynamic", "bitrate": 980, "suffix": "flac"},
            ) as wait_song,
        ):
            result = usenet_download.grab_release(candidate, song, expect_upgrade=False)
        wait_upgrade.assert_not_called()
        wait_song.assert_called_once()
        self.assertFalse(result["replaced"])
        self.assertEqual(result["navidromeId"], "new-1")

    def test_library_upgraded_when_bitrate_rises(self) -> None:
        before = {"bitrate": 128, "fileBitrate": 128, "suffix": "mp3", "path": "/music/a.mp3", "size": 100, "mtime": 1}
        after = {"bitrate": 1411, "fileBitrate": 980, "suffix": "flac", "path": "/music/a.flac", "size": 800, "mtime": 9}
        self.assertTrue(usenet_download.library_upgraded(before, after))
        self.assertFalse(usenet_download.library_upgraded(before, before))
