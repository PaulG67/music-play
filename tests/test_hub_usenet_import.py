"""Missing Hub titles should come from a Usenet single, not a full album."""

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


if __name__ == "__main__":
    unittest.main()
