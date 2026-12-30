"""Playlist missing-track repair: reuse a playable copy before downloading."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_ROOT = Path(tempfile.mkdtemp(prefix="music-play-repair-"))
for _name, _subdir in (("CONFIG_DIR", "config"), ("CACHE_DIR", "cache"), ("LOG_DIR", "logs")):
    path = _ROOT / _subdir
    path.mkdir(parents=True, exist_ok=True)
    os.environ[_name] = str(path)

from app.navidrome import match as nd_match
from app.repair import config as repair_config
from app.repair import service as repair_service


MISSING = {
    "id": "missing-1",
    "navidromeId": "missing-1",
    "title": "The Fate of Ophelia",
    "artist": "Taylor Swift",
    "album": "The Life of a Showgirl",
    "path": "Taylor Swift/The Life of a Showgirl/The Fate of Ophelia.mp3",
    "suffix": "mp3",
    "bitrate": 256,
    "missing": True,
}
FLAC = {
    "id": "flac-1",
    "navidromeId": "flac-1",
    "title": "The Fate of Ophelia",
    "artist": "Taylor Swift",
    "album": "The Life of a Showgirl",
    "path": "Taylor Swift/The Life Of A Showgirl/The Fate Of Ophelia.flac",
    "suffix": "flac",
    "bitrate": 1745,
    "missing": False,
}
MP3 = {
    "id": "mp3-1",
    "navidromeId": "mp3-1",
    "title": "The Fate of Ophelia",
    "artist": "Taylor Swift",
    "album": "The Life of a Showgirl",
    "path": "YouTube/Taylor Swift/The Life of a Showgirl/The Fate of Ophelia.mp3",
    "suffix": "mp3",
    "bitrate": 256,
    "missing": False,
}


class RepairConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        repair_config._cache = None
        if repair_config.CONFIG_FILE.exists():
            repair_config.CONFIG_FILE.unlink()

    def test_default_is_manual(self) -> None:
        self.assertEqual(repair_config.public_view()["intervalMinutes"], 0)

    def test_save_weekly(self) -> None:
        saved = repair_config.save({"intervalMinutes": 10080})
        self.assertEqual(saved["intervalMinutes"], 10080)

    def test_unknown_interval_falls_back_to_manual(self) -> None:
        saved = repair_config.save({"intervalMinutes": 15})
        self.assertEqual(saved["intervalMinutes"], 0)


class RepairMatchTests(unittest.TestCase):
    def test_playlist_row_number_is_not_a_missing_song(self) -> None:
        with patch.object(repair_service.nd_match, "indexed_by_id", return_value=None):
            merged = repair_service._merge_track({"id": "53", "navidromeId": "53", "title": "Patient Zero"})
        self.assertFalse(merged["missing"])

    def test_missing_flag_counts_as_missing(self) -> None:
        self.assertTrue(repair_service.file_missing(MISSING))
        self.assertFalse(repair_service.file_missing(FLAC))

    def test_playable_copy_prefers_flac(self) -> None:
        with (
            patch.object(repair_service.nd_match, "indexed_songs", return_value=[MISSING, MP3, FLAC]),
            patch.object(repair_service, "_library_mounted", return_value=False),
        ):
            found = repair_service.playable_copy(MISSING, exclude_id="missing-1")
        self.assertEqual(found["navidromeId"], "flac-1")

    def test_pick_prefers_playable_copy(self) -> None:
        found = nd_match.pick(MISSING, [MISSING, FLAC])
        self.assertEqual(found["id"], "flac-1")


class RepairRunTests(unittest.TestCase):
    def test_relinks_without_download_when_copy_exists(self) -> None:
        replacements = {}

        def capture(mapping):
            replacements.update(mapping)
            return 1

        with (
            patch.object(repair_service.navidrome_config, "configured", return_value=True),
            patch.object(repair_service.nd_match, "refresh_index", return_value=3),
            patch.object(
                repair_service,
                "scan_missing",
                return_value=[
                    {
                        "songId": "missing-1",
                        "title": MISSING["title"],
                        "artist": MISSING["artist"],
                        "album": MISSING["album"],
                    }
                ],
            ),
            patch.object(repair_service, "playable_copy", return_value=FLAC),
            patch.object(repair_service, "_download_missing") as download,
            patch.object(repair_service, "_relink_navidrome", side_effect=capture),
            patch.object(repair_service, "_relink_local", return_value=0),
            patch.object(repair_service.repair_config, "mark_run"),
        ):
            summary = repair_service.run_repair()
        download.assert_not_called()
        self.assertEqual(summary["restored"], 1)
        self.assertEqual(summary["downloaded"], 0)
        self.assertEqual(replacements["missing-1"], "flac-1")

    def test_playlist_tracks_read_native_list_with_missing_files(self) -> None:
        client = unittest.mock.MagicMock()
        client.get_playlist_native.return_value = {"tracks": [MISSING]}
        client.get_playlist.return_value = {"tracks": [FLAC]}
        with (
            patch.object(repair_service, "NavidromeClient") as client_cls,
            patch.object(repair_service.nd_match, "indexed_by_id", return_value=MISSING),
        ):
            client_cls.return_value.__enter__.return_value = client
            tracks = repair_service._playlist_tracks("pl-2026")
        client.get_playlist_native.assert_called_once_with("pl-2026")
        client.get_playlist.assert_not_called()
        self.assertTrue(tracks[0]["missing"])
        self.assertEqual(tracks[0]["navidromeId"], "missing-1")

    def test_scan_uses_raw_navidrome_playlist_id(self) -> None:
        seen = []

        def fake_tracks(current_id):
            seen.append(current_id)
            return [MISSING]

        with (
            patch.object(repair_service.navidrome_config, "configured", return_value=True),
            patch.object(repair_service.nd_match, "refresh_index", return_value=1),
            patch.object(
                repair_service,
                "_navidrome_playlists",
                return_value=[{"id": "nd:pl-2026", "navidromeId": "pl-2026", "name": "2026"}],
            ),
            patch.object(repair_service, "_playlist_tracks", side_effect=fake_tracks),
            patch.object(repair_service, "session_scope", return_value=MagicMock()),
            patch.object(repair_service.repo, "list_playlists", return_value=[]),
        ):
            found = repair_service.scan_missing()
        self.assertEqual(seen, ["pl-2026"])
        self.assertEqual(found[0]["playlistId"], "pl-2026")
        self.assertEqual(found[0]["title"], MISSING["title"])

    def test_downloads_when_no_playable_copy_exists(self) -> None:
        with (
            patch.object(repair_service.navidrome_config, "configured", return_value=True),
            patch.object(repair_service.nd_match, "refresh_index", return_value=1),
            patch.object(
                repair_service,
                "scan_missing",
                return_value=[
                    {
                        "songId": "missing-1",
                        "title": "Unknown Song",
                        "artist": "Unknown Artist",
                        "album": "",
                    }
                ],
            ),
            patch.object(repair_service, "playable_copy", return_value=None),
            patch.object(
                repair_service,
                "_download_missing",
                return_value={"navidromeId": "new-1", "id": "new-1"},
            ) as download,
            patch.object(repair_service, "_relink_navidrome", return_value=1),
            patch.object(repair_service, "_relink_local", return_value=0),
            patch.object(repair_service.repair_config, "mark_run"),
        ):
            summary = repair_service.run_repair()
        download.assert_called_once()
        self.assertEqual(summary["downloaded"], 1)
        self.assertEqual(summary["restored"], 0)


if __name__ == "__main__":
    unittest.main()
