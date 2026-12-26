"""iOS Shazam share-sheet shortcut for Music Play."""

from __future__ import annotations

import plistlib
import unittest

from app.hub.shortcut import SHORTCUT_NAME, shortcut_bytes, workflow


class HubShortcutTests(unittest.TestCase):
    def test_named_share_sheet_shortcut(self) -> None:
        data = workflow(
            tracks_url="https://music.example/api/tracks",
            token="secret-token",
            playlist_name="Shazam Finds",
        )
        self.assertEqual(data["WFWorkflowName"], SHORTCUT_NAME)
        self.assertIn("ActionExtension", data["WFWorkflowTypes"])
        self.assertIn("WFShazamMediaContentItem", data["WFWorkflowInputContentItemClasses"])
        dumped = plistlib.dumps(data)
        self.assertIn(b"secret-token", dumped)
        self.assertIn(b"https://music.example/api/tracks", dumped)
        self.assertIn(b"Shazam Finds", dumped)
        self.assertIn(b"is.workflow.actions.downloadurl", dumped)

    def test_binary_file_roundtrip(self) -> None:
        raw = shortcut_bytes(
            tracks_url="http://192.168.0.10:8090/api/tracks",
            token="abc",
            playlist_name="",
        )
        loaded = plistlib.loads(raw)
        self.assertEqual(loaded["WFWorkflowName"], "Add 2 MusikPlay")
        self.assertIn("WFShazamMediaContentItem", loaded["WFWorkflowInputContentItemClasses"])


if __name__ == "__main__":
    unittest.main()
