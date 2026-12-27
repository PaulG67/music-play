"""Jellyfin playback ids must stay distinct from YouTube ids."""

from __future__ import annotations

import unittest

from app.jellyfin import ids as jf_ids
from app.jellyfin.client import _map_audio


class JellyfinIdTests(unittest.TestCase):
    def test_wrap_and_unwrap(self) -> None:
        self.assertEqual(jf_ids.wrap("abc"), "jf:abc")
        self.assertEqual(jf_ids.unwrap("jf:abc"), "abc")
        self.assertIsNone(jf_ids.unwrap("7nVctvQVz0U"))

    def test_looks_like_jellyfin_guid(self) -> None:
        self.assertTrue(jf_ids.looks_like_id("a1b2c3d4e5f64789a1b2c3d4e5f64789"))
        self.assertTrue(jf_ids.looks_like_id("a1b2c3d4-e5f6-4789-a1b2-c3d4e5f64789"))
        self.assertFalse(jf_ids.looks_like_id("7nVctvQVz0U"))
        self.assertFalse(jf_ids.looks_like_id("nd:song1"))

    def test_mapped_audio_uses_prefixed_id(self) -> None:
        mapped = _map_audio({"Id": "aabbccddeeff00112233445566778899", "Name": "Song"})
        self.assertEqual(mapped["id"], "jf:aabbccddeeff00112233445566778899")
        self.assertEqual(mapped["jellyfinId"], "aabbccddeeff00112233445566778899")
        self.assertEqual(mapped["source"], "jellyfin")


if __name__ == "__main__":
    unittest.main()
