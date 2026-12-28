"""Missing Hub titles should come from a Usenet single, then from the album."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.hub import service


class HubMissingTitleImportTests(unittest.TestCase):
    def test_missing_title_uses_usenet_single_when_configured(self) -> None:
        with (
            patch.object(service.navidrome_config, "configured", return_value=True),
            patch.object(service.nd_match, "resolve", return_value=None),
            patch.object(service.usenet_config, "configured", return_value=True),
            patch.object(
                service,
                "_import_missing_via_usenet",
                return_value={"navidromeId": "nd-new", "artist": "Daft Punk", "title": "Aerodynamic"},
            ) as usenet_import,
            patch.object(service, "import_track") as youtube_import,
        ):
            result = service.import_one({"artist": "Daft Punk", "title": "Aerodynamic"})
        usenet_import.assert_called_once_with("Daft Punk", "Aerodynamic", "")
        youtube_import.assert_not_called()
        self.assertEqual(result["navidromeId"], "nd-new")
        self.assertFalse(result["skipped"])

    def test_existing_title_is_not_downloaded_again(self) -> None:
        with (
            patch.object(service.navidrome_config, "configured", return_value=True),
            patch.object(service.nd_match, "resolve", return_value={"id": "already", "title": "Aerodynamic", "artist": "Daft Punk"}),
            patch.object(service, "_import_missing_via_usenet") as usenet_import,
            patch.object(service, "import_track") as youtube_import,
        ):
            result = service.import_one({"artist": "Daft Punk", "title": "Aerodynamic"})
        usenet_import.assert_not_called()
        youtube_import.assert_not_called()
        self.assertTrue(result["skipped"])
        self.assertEqual(result["navidromeId"], "already")

    def test_missing_title_prefers_single_over_album(self) -> None:
        single = {
            "title": "Daft Punk - Aerodynamic SINGLE FLAC",
            "nzb_url": "https://indexer.test/single",
        }
        with (
            patch.object(service.usenet_download, "search_song", return_value=[single]) as search_song,
            patch.object(service.usenet_download, "search_album") as search_album,
            patch.object(service, "find_youtube_track") as youtube_lookup,
            patch.object(
                service.usenet_download,
                "grab_release",
                return_value={"navidromeId": "nd-single", "artist": "Daft Punk", "title": "Aerodynamic"},
            ) as grab,
        ):
            result = service._import_missing_via_usenet("Daft Punk", "Aerodynamic")
        search_song.assert_called_once_with("Daft Punk", "Aerodynamic", "", singles_only=True)
        search_album.assert_not_called()
        youtube_lookup.assert_not_called()
        self.assertEqual(grab.call_args.args[0]["nzbUrl"], "https://indexer.test/single")
        self.assertEqual(result["navidromeId"], "nd-single")

    def test_missing_title_falls_back_to_album_when_no_single(self) -> None:
        album = {
            "title": "Daft Punk - Discovery FLAC",
            "nzb_url": "https://indexer.test/album",
        }
        with (
            patch.object(service.usenet_download, "search_song", return_value=[]),
            patch.object(service, "find_youtube_track", return_value={"album": "Discovery"}) as youtube_lookup,
            patch.object(service.usenet_download, "search_album", return_value=[album]) as search_album,
            patch.object(
                service.usenet_download,
                "grab_release",
                return_value={"navidromeId": "nd-album", "artist": "Daft Punk", "title": "Aerodynamic"},
            ) as grab,
        ):
            result = service._import_missing_via_usenet("Daft Punk", "Aerodynamic")
        youtube_lookup.assert_called_once_with("Daft Punk", "Aerodynamic", "")
        search_album.assert_called_once_with("Daft Punk", "Discovery")
        self.assertEqual(grab.call_args.args[0]["nzbUrl"], "https://indexer.test/album")
        self.assertEqual(result["navidromeId"], "nd-album")

    def test_known_album_is_used_without_youtube_lookup(self) -> None:
        album = {
            "title": "Daft Punk - Discovery FLAC",
            "nzb_url": "https://indexer.test/album",
        }
        with (
            patch.object(service.usenet_download, "search_song", return_value=[]),
            patch.object(service, "find_youtube_track") as youtube_lookup,
            patch.object(service.usenet_download, "search_album", return_value=[album]) as search_album,
            patch.object(
                service.usenet_download,
                "grab_release",
                return_value={"navidromeId": "nd-album", "artist": "Daft Punk", "title": "Aerodynamic"},
            ),
        ):
            service._import_missing_via_usenet("Daft Punk", "Aerodynamic", "Discovery")
        youtube_lookup.assert_not_called()
        search_album.assert_called_once_with("Daft Punk", "Discovery")


if __name__ == "__main__":
    unittest.main()
