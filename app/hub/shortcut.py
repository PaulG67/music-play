"""Build the iOS share-sheet shortcut that Shazam lists under Send to."""

from __future__ import annotations

import plistlib
import uuid

SHORTCUT_NAME = "Add 2 MusikPlay"
SHORTCUT_FILENAME = f"{SHORTCUT_NAME}.shortcut"

_SHORTCUT_INPUT = {"Type": "ExtensionInput"}


def _uuid() -> str:
    return str(uuid.uuid4()).upper()


def _output(action_uuid: str, name: str) -> dict:
    return {"Type": "ActionOutput", "OutputUUID": action_uuid, "OutputName": name}


def _text(*parts) -> dict:
    string = ""
    ranges: dict[str, dict] = {}
    for part in parts:
        if isinstance(part, str):
            string += part
            continue
        ranges[f"{{{len(string)}, 1}}"] = part
        string += "\ufffc"
    value: dict = {"string": string}
    if ranges:
        value["attachmentsByRange"] = ranges
    return {"Value": value, "WFSerializationType": "WFTextTokenString"}


def _dictionary(items: dict[str, dict]) -> dict:
    return {
        "Value": {
            "WFDictionaryFieldValueItems": [
                {"WFItemType": 0, "WFKey": _text(key), "WFValue": value}
                for key, value in items.items()
            ]
        },
        "WFSerializationType": "WFDictionaryFieldValue",
    }


def _action(identifier: str, params: dict) -> dict:
    return {
        "WFWorkflowActionIdentifier": f"is.workflow.actions.{identifier}",
        "WFWorkflowActionParameters": params,
    }


def workflow(*, tracks_url: str, token: str, playlist_name: str) -> dict:
    text_uuid = _uuid()
    response_uuid = _uuid()
    shazam_text = _output(text_uuid, "Shazam-Text")
    playlist = (playlist_name or "").strip() or "Shazam"
    actions = [
        _action(
            "comment",
            {
                "WFCommentActionText": (
                    "Shazam → Senden an → Add 2 MusikPlay. "
                    "Sendet den erkannten Titel an Music Play."
                )
            },
        ),
        _action(
            "gettext",
            {
                "UUID": text_uuid,
                "CustomOutputName": "Shazam-Text",
                "WFTextActionText": _text(_SHORTCUT_INPUT),
            },
        ),
        _action(
            "downloadurl",
            {
                "UUID": response_uuid,
                "CustomOutputName": "Music Play",
                "WFURL": tracks_url,
                "WFHTTPMethod": "POST",
                "ShowHeaders": False,
                "WFHTTPBodyType": "JSON",
                "WFHTTPHeaders": _dictionary(
                    {
                        "Content-Type": _text("application/json"),
                        "X-MediaSync-Token": _text(token),
                    }
                ),
                "WFJSONValues": _dictionary(
                    {
                        "text": _text(shazam_text),
                        "new_playlist_name": _text(playlist),
                        "target": _text("playlist"),
                    }
                ),
            },
        ),
        _action(
            "notification",
            {
                "WFNotificationActionTitle": "Music Play",
                "WFNotificationActionBody": "Titel wird zu Music Play hinzugefügt.",
            },
        ),
    ]
    return {
        "WFWorkflowName": SHORTCUT_NAME,
        "WFWorkflowClientVersion": "2302.0.4",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {
            "WFWorkflowIconStartColor": 4292093695,
            "WFWorkflowIconGlyphNumber": 59458,
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": ["ActionExtension", "NCWidget", "WatchKit"],
        "WFQuickActionSurfaces": [],
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowInputContentItemClasses": [
            "WFShazamMediaContentItem",
            "WFiTunesProductContentItem",
            "WFMPMediaContentItem",
            "WFAppleMusicContentItem",
            "WFStringContentItem",
            "WFURLContentItem",
            "WFArticleContentItem",
            "WFRichTextContentItem",
            "WFSafariWebPageContentItem",
        ],
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowNoInputBehavior": {
            "Name": "WFWorkflowNoInputBehaviorAskForInput",
            "Parameters": {"WFWorkflowInputContentItemClass": "WFStringContentItem"},
        },
        "WFWorkflowActions": actions,
    }


def shortcut_bytes(*, tracks_url: str, token: str, playlist_name: str) -> bytes:
    return plistlib.dumps(
        workflow(tracks_url=tracks_url, token=token, playlist_name=playlist_name),
        fmt=plistlib.FMT_BINARY,
    )
