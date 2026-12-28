"""Shortcut imports must follow the playlist chosen in the app."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.hub import service


class ShortcutPlaylistTargetTests(unittest.TestCase):
    def test_shortcut_uses_saved_playlist_even_if_payload_names_another(self) -> None:
        with patch.object(
            service.hub_config,
            "load",
            return_value={"default_playlist_id": "local:12", "default_playlist_name": "2026"},
        ):
            add, playlist_id, name = service.resolve_playlist_target(
                target="playlist",
                playlist_id="",
                playlist_name="Shazam",
                from_shortcut=True,
            )
        self.assertTrue(add)
        self.assertEqual(playlist_id, "local:12")
        self.assertEqual(name, "2026")

    def test_manual_import_keeps_explicit_playlist(self) -> None:
        with patch.object(
            service.hub_config,
            "load",
            return_value={"default_playlist_id": "local:12", "default_playlist_name": "2026"},
        ):
            add, playlist_id, name = service.resolve_playlist_target(
                target="playlist",
                playlist_id="nd-other",
                playlist_name="",
                from_shortcut=False,
            )
        self.assertTrue(add)
        self.assertEqual(playlist_id, "nd-other")
        self.assertEqual(name, "")


if __name__ == "__main__":
    unittest.main()
