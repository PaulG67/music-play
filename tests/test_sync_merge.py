"""Keep-everywhere playlist membership merge."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(tempfile.mkdtemp(prefix="music-play-sync-merge-"))
for _name, _subdir in (("CONFIG_DIR", "config"), ("CACHE_DIR", "cache"), ("LOG_DIR", "logs")):
    path = _ROOT / _subdir
    path.mkdir(parents=True, exist_ok=True)
    os.environ[_name] = str(path)

from app.sync import config as sync_config
from app.sync.merge import membership_updates, merge_membership, playlist_slug, track_key


class MergeMembershipTests(unittest.TestCase):
    def test_first_sync_is_union(self) -> None:
        desired = merge_membership(None, [["a", "b"], ["b", "c"], []], removals=True)
        self.assertEqual(desired, ["a", "b", "c"])

    def test_add_on_one_server(self) -> None:
        desired = merge_membership(["a", "b"], [["a", "b", "c"], ["a", "b"], ["a", "b"]], removals=True)
        self.assertEqual(desired, ["a", "b", "c"])

    def test_remove_on_one_server(self) -> None:
        desired = merge_membership(["a", "b"], [["b"], ["a", "b"], ["a", "b"]], removals=True)
        self.assertEqual(desired, ["b"])

    def test_missing_server_does_not_wipe(self) -> None:
        desired = merge_membership(["a", "b"], [["a", "b"]], removals=True)
        self.assertEqual(desired, ["a", "b"])

    def test_removals_off_keeps_deleted(self) -> None:
        desired = merge_membership(["a", "b"], [["b"], ["a", "b"]], removals=False)
        self.assertEqual(desired, ["a", "b"])

    def test_membership_updates_skips_drops_when_adding_only(self) -> None:
        to_add, to_drop = membership_updates({"a", "b"}, ["a", "c"], removals=False)
        self.assertEqual(to_add, ["c"])
        self.assertEqual(to_drop, [])

    def test_membership_updates_drops_when_confirmed(self) -> None:
        to_add, to_drop = membership_updates({"a", "b"}, ["a", "c"], removals=True)
        self.assertEqual(to_add, ["c"])
        self.assertEqual(set(to_drop), {"b"})

    def test_track_key_folds_noise(self) -> None:
        self.assertEqual(
            track_key({"artist": "Artist", "title": "Song (Official Video)"}),
            track_key({"artist": "artist", "title": "song"}),
        )

    def test_playlist_slug(self) -> None:
        self.assertEqual(playlist_slug("  Epic Dark Gothic "), playlist_slug("epic dark gothic"))


class MirrorConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        sync_config._cache = None
        if sync_config.CONFIG_FILE.exists():
            sync_config.CONFIG_FILE.unlink()

    def test_defaults(self) -> None:
        view = sync_config.public_mirror()
        self.assertEqual(view["intervalMinutes"], 0)
        self.assertFalse(view["propagateRemovals"])
        self.assertIn("musicplay", view["backends"])

    def test_save_mirror_keeps_visibility(self) -> None:
        sync_config.save({"show": {"navidrome": False}})
        sync_config.save_mirror({"interval_minutes": 15, "backends": ["musicplay", "navidrome"]})
        self.assertFalse(sync_config.is_visible("navidrome", "x"))
        self.assertEqual(sync_config.public_mirror()["intervalMinutes"], 15)

    def test_snapshot_roundtrip(self) -> None:
        self.assertIsNone(sync_config.snapshot_for("Mix"))
        sync_config.save_snapshot("Mix", ["a|b", "c|d"])
        self.assertEqual(sync_config.snapshot_for("mix"), ["a|b", "c|d"])


if __name__ == "__main__":
    unittest.main()
