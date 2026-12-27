"""Local Navidrome playback helpers for sanitized filenames and index ids."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.navidrome import artwork
from app.navidrome import match as nd_match
from app.subsonic.media import (
    _local_navidrome_file,
    _looks_like_audio,
    _merge_navidrome_track,
    content_disposition,
    serve_cached_file,
)


class FilenameMatchTests(unittest.TestCase):
    def test_pipe_in_title_matches_underscore_filename(self) -> None:
        title = "Rasputin (Boney M) – Epic Dark Gothic Orchestral | Epic Dark Gotham Style"
        stem = "Rasputin (Boney M) – Epic Dark Gothic Orchestral _ Epic Dark Gotham Style"
        self.assertEqual(artwork._filename_key(title), artwork._filename_key(stem))

    def test_guess_finds_sanitized_single(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "Elyan" / "Singles"
            folder.mkdir(parents=True)
            target = folder / "Rasputin (Boney M) – Epic Dark Gothic Orchestral _ Epic Dark Gotham Style.m4a"
            target.write_bytes(b"x" * 64)
            with (
                patch.object(artwork, "_music_root", return_value=root),
                patch.object(artwork.config, "import_root", return_value=root),
            ):
                found = artwork._guess_audio_path(
                    {
                        "artist": "Elyan",
                        "album": "[Unknown Album]",
                        "title": "Rasputin (Boney M) – Epic Dark Gothic Orchestral | Epic Dark Gotham Style",
                    }
                )
            self.assertEqual(found, target)


class IndexLookupTests(unittest.TestCase):
    def test_indexed_by_id_accepts_native_song_id(self) -> None:
        song = {"id": "6UI1n4hrcWnICMA5gNic0I", "title": "Rasputin", "path": "Elyan/Singles/x.m4a", "bitRate": 128}
        with nd_match._index_lock:
            previous = list(nd_match._index)
            nd_match._index = [song]
        try:
            found = nd_match.indexed_by_id("6UI1n4hrcWnICMA5gNic0I")
            self.assertIsNotNone(found)
            self.assertEqual(found["path"], "Elyan/Singles/x.m4a")
        finally:
            with nd_match._index_lock:
                nd_match._index = previous


class NavidromePathTests(unittest.TestCase):
    def test_empty_song_path_does_not_wipe_index_path(self) -> None:
        merged = _merge_navidrome_track(
            {"path": "Elyan/Singles/Rasputin.m4a", "title": "Rasputin"},
            {"path": "", "title": "Rasputin"},
            "abc",
        )
        self.assertEqual(merged["path"], "Elyan/Singles/Rasputin.m4a")

    def test_stored_navidrome_path_wins_over_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "Elyan" / "Singles"
            folder.mkdir(parents=True)
            target = folder / "Beat It (Michael Jackson) – Epic Dark Cinematic Orchestral _ Epic Gotham Style C.m4a"
            target.write_bytes(b"x" * 64)
            track = {
                "navidromeId": "beat-it",
                "title": "Beat It (Michael Jackson) – Epic Dark Cinematic Orchestral | Epic Gotham Style Cover",
                "artist": "Elyan",
                "album": "[Unknown Album]",
                "path": "Elyan/Singles/Beat It (Michael Jackson) – Epic Dark Cinematic Orchestral _ Epic Gotham Style C.m4a",
            }
            with (
                patch.object(artwork, "_music_root", return_value=root),
                patch.object(artwork.config, "import_root", return_value=root),
                patch.object(artwork, "NavidromeClient") as client,
            ):
                found = artwork.resolve_audio_path(track)
            self.assertEqual(found, target.resolve())
            client.assert_not_called()

    def test_sammlung_library_path_is_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "Sammlung" / "ABBA" / "Ring Ring (1973)"
            folder.mkdir(parents=True)
            target = folder / "ABBA - Ring Ring - 03 - Disillusion.flac"
            target.write_bytes(b"x" * 64)
            track = {
                "title": "Disillusion",
                "artist": "ABBA",
                "path": "ABBA/Ring Ring (1973)/ABBA - Ring Ring - 03 - Disillusion.flac",
            }
            with (
                patch.object(artwork, "_music_root", return_value=root),
                patch.object(artwork.config, "import_root", return_value=root),
            ):
                found = artwork.resolve_audio_path(track)
            self.assertEqual(found, target.resolve())

    def test_local_stream_uses_index_path_without_get_song(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "Elyan" / "Singles"
            folder.mkdir(parents=True)
            target = folder / "Rasputin (Boney M) – Epic Dark Gothic Orchestral _ Epic Dark Gotham Style.m4a"
            target.write_bytes(b"x" * 64)
            song = {
                "id": "6UI1n4hrcWnICMA5gNic0I",
                "navidromeId": "6UI1n4hrcWnICMA5gNic0I",
                "title": "Rasputin (Boney M) – Epic Dark Gothic Orchestral | Epic Dark Gotham Style",
                "artist": "Elyan",
                "path": "Elyan/Singles/Rasputin (Boney M) – Epic Dark Gothic Orchestral _ Epic Dark Gotham Style.m4a",
            }
            with nd_match._index_lock:
                previous = list(nd_match._index)
                nd_match._index = [song]
            try:
                with (
                    patch.object(artwork, "_music_root", return_value=root),
                    patch.object(artwork.config, "import_root", return_value=root),
                    patch("app.navidrome.client.NavidromeClient") as client,
                ):
                    found = _local_navidrome_file("nd:6UI1n4hrcWnICMA5gNic0I")
                self.assertEqual(found, target.resolve())
                client.assert_not_called()
            finally:
                with nd_match._index_lock:
                    nd_match._index = previous


class StreamTypeTests(unittest.TestCase):
    def test_mp4_containers_are_treated_as_audio(self) -> None:
        self.assertTrue(_looks_like_audio("audio/mp4"))
        self.assertTrue(_looks_like_audio("video/mp4"))
        self.assertTrue(_looks_like_audio("application/mp4"))
        self.assertFalse(_looks_like_audio("application/json"))

    def test_unicode_filename_headers_are_latin1(self) -> None:
        name = "Rasputin (Boney M) – Epic Dark Gothic Orchestral _ Epic Dark Gotham Style.m4a"
        header = content_disposition(name)
        header.encode("latin-1")
        self.assertIn("filename*=UTF-8''", header)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_bytes(b"x" * 128)
            response = serve_cached_file({"path": path, "content_type": "audio/mp4"}, "bytes=0-15")
            for key, value in response.headers.items():
                key.encode("latin-1")
                value.encode("latin-1")
            self.assertEqual(response.status_code, 206)


if __name__ == "__main__":
    unittest.main()
