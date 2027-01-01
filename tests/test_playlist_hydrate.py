"""Playlist tracks from Navidrome must stay visible in Music Play."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(tempfile.mkdtemp(prefix="music-play-hydrate-"))
for _name, _subdir in (("CONFIG_DIR", "config"), ("CACHE_DIR", "cache"), ("LOG_DIR", "logs")):
    path = _ROOT / _subdir
    path.mkdir(parents=True, exist_ok=True)
    os.environ[_name] = str(path)

from app.db import repo
from app.db.database import init_db, session_scope
from app.navidrome import bridge as navidrome
from app.sync import config as sync_config
from app.sync import service as sync_service


class PlaylistHydrateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def setUp(self) -> None:
        sync_config._cache = None
        if sync_config.CONFIG_FILE.exists():
            sync_config.CONFIG_FILE.unlink()

    def test_remember_song_makes_navidrome_track_visible(self) -> None:
        song_id = f"moon-{uuid.uuid4().hex[:12]}"
        with session_scope() as session:
            playlist = repo.create_playlist(session, "2026", [])
            session.flush()
            playlist_id = playlist.id
            repo.append_playlist_tracks(session, playlist_id, [f"nd:{song_id}"])
            hidden = repo.playlist_tracks(session, playlist_id)
        self.assertEqual(hidden, [])

        navidrome.remember_song(song_id, {"title": "Moonlight Shadow", "artist": "Mike Oldfield"})
        with session_scope() as session:
            visible = repo.playlist_tracks(session, playlist_id)
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["title"], "Moonlight Shadow")
        self.assertEqual(visible[0]["artist"], "Mike Oldfield")

    def test_hydrate_playlist_loads_missing_navidrome_metadata(self) -> None:
        song_id = f"hydrate-{uuid.uuid4().hex[:12]}"
        with session_scope() as session:
            playlist = repo.create_playlist(session, "Hydrate", [f"nd:{song_id}"])
            session.flush()
            playlist_id = playlist.id

        with (
            patch.object(navidrome.config, "configured", return_value=True),
            patch.object(navidrome, "NavidromeClient") as client_cls,
        ):
            client = client_cls.return_value.__enter__.return_value
            client.get_song.return_value = {
                "id": f"nd:{song_id}",
                "title": "Big in Japan",
                "artist": "Alphaville",
                "album": "Forever Young",
            }
            tracks = navidrome.hydrate_playlist(playlist_id)

        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["title"], "Big in Japan")
        client.get_song.assert_called_once_with(song_id)

    def test_apply_musicplay_hydrates_track_already_in_playlist(self) -> None:
        song_id = f"keep-{uuid.uuid4().hex[:12]}"
        with session_scope() as session:
            playlist = repo.create_playlist(session, "Mirror", [f"nd:{song_id}"])
            session.flush()
            playlist_id = playlist.id

        def fake_hydrate(local_id: int) -> list[dict]:
            navidrome.remember_song(song_id, {"title": "Moonlight Shadow", "artist": "Mike Oldfield"})
            with session_scope() as session:
                return repo.playlist_tracks(session, local_id)

        matchers = sync_service._Matchers()
        try:
            with patch.object(sync_service.navidrome, "hydrate_playlist", side_effect=fake_hydrate):
                result = sync_service._apply_musicplay(
                    "Mirror",
                    str(playlist_id),
                    ["mike oldfield|moonlight shadow"],
                    {"mike oldfield|moonlight shadow": {"title": "Moonlight Shadow", "artist": "Mike Oldfield", "navidromeId": song_id}},
                    matchers,
                    False,
                )
        finally:
            matchers.close()

        self.assertEqual(result["missing"], 0)
        with session_scope() as session:
            tracks = repo.playlist_tracks(session, playlist_id)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["title"], "Moonlight Shadow")

    def test_sync_playlist_now_follows_saved_playlist_selection(self) -> None:
        sync_config.save({"mirror": {"backends": ["musicplay", "navidrome"], "playlists": ["2026"]}})
        with (
            patch.object(sync_service, "available_backends", return_value=["musicplay", "navidrome"]),
            patch.object(sync_service, "run_mirror", return_value={"success": True}) as run_mirror,
        ):
            skipped = sync_service.sync_playlist_now("Party")
            started = sync_service.sync_playlist_now("2026")
        self.assertIsNone(skipped)
        self.assertEqual(started, {"success": True})
        run_mirror.assert_called_once()
        self.assertEqual(run_mirror.call_args.kwargs["names"], ["2026"])


if __name__ == "__main__":
    unittest.main()
