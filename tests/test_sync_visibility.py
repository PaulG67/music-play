"""Playlist visibility filters for the Sync screen."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(tempfile.mkdtemp(prefix="music-play-sync-"))
for _name, _subdir in (("CONFIG_DIR", "config"), ("CACHE_DIR", "cache"), ("LOG_DIR", "logs")):
    path = _ROOT / _subdir
    path.mkdir(parents=True, exist_ok=True)
    os.environ[_name] = str(path)

from app.sync import config as sync_config


class SyncVisibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        sync_config._cache = None
        if sync_config.CONFIG_FILE.exists():
            sync_config.CONFIG_FILE.unlink()

    def test_default_shows_all(self) -> None:
        self.assertTrue(sync_config.is_visible("navidrome", "abc"))
        self.assertTrue(sync_config.is_visible("local", 1))

    def test_hide_source(self) -> None:
        sync_config.save({"show": {"navidrome": False, "local": True, "jellyfin": True, "youtube": True}})
        self.assertFalse(sync_config.is_visible("navidrome", "abc"))
        self.assertTrue(sync_config.is_visible("local", 1))

    def test_specific_ids(self) -> None:
        sync_config.save({"playlists": {"navidrome": ["pl-1", "pl-2"]}})
        self.assertTrue(sync_config.is_visible("navidrome", "pl-1"))
        self.assertFalse(sync_config.is_visible("navidrome", "pl-9"))


if __name__ == "__main__":
    unittest.main()
