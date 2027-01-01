"""iOS Shazam share-sheet shortcut for Music Play."""

from __future__ import annotations

import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.hub import AddTrackRequest
from app.hub.shortcut import SHORTCUT_NAME, shortcut_bytes, shortcut_plist, signed_shortcut, workflow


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
        self.assertEqual(data["WFWorkflowImportQuestions"], [])
        dumped = shortcut_plist(
            tracks_url="https://music.example/api/tracks",
            token="secret-token",
            playlist_name="Shazam Finds",
        )
        self.assertIn(b"secret-token", dumped)
        self.assertIn(b"https://music.example/api/tracks", dumped)
        self.assertIn(b"Shazam Finds", dumped)
        self.assertIn(b"is.workflow.actions.downloadurl", dumped)
        self.assertNotIn(b"Token von Konfig", dumped)

    def test_xml_file_roundtrip(self) -> None:
        raw = shortcut_bytes(
            tracks_url="http://192.168.0.10:8090/api/tracks",
            token="secret-token",
            playlist_name="",
        )
        loaded = plistlib.loads(raw)
        self.assertEqual(loaded["WFWorkflowName"], "Add 2 MusikPlay")
        self.assertIn("WFShazamMediaContentItem", loaded["WFWorkflowInputContentItemClasses"])
        self.assertTrue(raw.lstrip().startswith(b"<?xml"))

    def test_signed_shortcut_uses_signer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("app.hub.shortcut.CONFIG_DIR", Path(tmp)),
                patch("app.hub.shortcut.sign_shortcut", return_value=b"AEA1signed-shortcut") as signer,
            ):
                signed = signed_shortcut(
                    tracks_url="https://music.example/api/tracks",
                    token="secret-token",
                    playlist_name="Shazam",
                )
                cached = signed_shortcut(
                    tracks_url="https://music.example/api/tracks",
                    token="secret-token",
                    playlist_name="Shazam",
                )
        self.assertEqual(signed, b"AEA1signed-shortcut")
        self.assertEqual(cached, b"AEA1signed-shortcut")
        self.assertEqual(signer.call_count, 1)
        unsigned = signer.call_args.args[0]
        self.assertTrue(unsigned.lstrip().startswith(b"<?xml"))
        self.assertIn(b"secret-token", unsigned)
        self.assertEqual(signer.call_args.args[1], SHORTCUT_NAME)

    def test_shortcut_payload_accepts_wrapped_text(self) -> None:
        payload = AddTrackRequest.model_validate({"text": {"string": "Song von Artist"}})
        self.assertEqual(payload.text, "Song von Artist")


if __name__ == "__main__":
    unittest.main()
