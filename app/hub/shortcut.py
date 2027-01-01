"""Build and sign the iOS share-sheet shortcut that Shazam lists under Send to."""

from __future__ import annotations

import hashlib
import json
import plistlib

import httpx

from app.core.settings import CONFIG_DIR

SHORTCUT_NAME = "Add 2 MusikPlay"
SHORTCUT_FILENAME = f"{SHORTCUT_NAME}.shortcut"
HUBSIGN_URL = "https://hubsign.routinehub.services/sign"
SHORTCUTY_URL = "https://sign.shortcuty.app/sign"

_SHORTCUT_INPUT = {"Type": "ExtensionInput"}


class ShortcutSignError(RuntimeError):
    """Der Kurzbefehl konnte nicht signiert werden."""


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


def workflow(*, tracks_url: str, playlist_name: str) -> dict:
    token_uuid = "A1B2C3D4-1111-4111-8111-000000000001"
    text_uuid = "A1B2C3D4-1111-4111-8111-000000000002"
    response_uuid = "A1B2C3D4-1111-4111-8111-000000000003"
    token_text = _output(token_uuid, "Token")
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
                "UUID": token_uuid,
                "CustomOutputName": "Token",
                "WFTextActionText": "",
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
                        "X-MediaSync-Token": _text(token_text),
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
        "WFWorkflowImportQuestions": [
            {
                "ActionIndex": 1,
                "Category": "Parameter",
                "DefaultValue": "",
                "ParameterKey": "WFTextActionText",
                "Text": "Token von Konfig → iPhone · Shazam einfügen",
            }
        ],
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


def shortcut_bytes(*, tracks_url: str, playlist_name: str) -> bytes:
    return shortcut_plist(tracks_url=tracks_url, playlist_name=playlist_name)


def shortcut_plist(*, tracks_url: str, playlist_name: str) -> bytes:
    return plistlib.dumps(
        workflow(tracks_url=tracks_url, playlist_name=playlist_name),
        fmt=plistlib.FMT_XML,
    )


def signed_shortcut(*, tracks_url: str, playlist_name: str) -> bytes:
    unsigned = shortcut_plist(tracks_url=tracks_url, playlist_name=playlist_name)
    cache = _cache_path(unsigned)
    if cache.is_file():
        data = cache.read_bytes()
        if data.startswith(b"AEA1"):
            return data
    signed = sign_shortcut(unsigned, SHORTCUT_NAME)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(signed)
    except OSError:
        pass
    return signed


def sign_shortcut(unsigned: bytes, name: str) -> bytes:
    errors: list[str] = []
    for signer in (_sign_hubsign, _sign_shortcuty):
        try:
            signed = signer(unsigned, name)
        except Exception as exc:
            errors.append(str(exc))
            continue
        if signed.startswith(b"AEA1"):
            return signed
        errors.append("Die Signaturantwort war kein signierter Kurzbefehl.")
    detail = errors[-1] if errors else "unbekannt"
    raise ShortcutSignError("Der Kurzbefehl konnte nicht signiert werden: " + detail)


def _cache_path(unsigned: bytes):
    digest = hashlib.sha256(unsigned).hexdigest()[:16]
    return CONFIG_DIR / f"ios-shortcut-{digest}.shortcut"


def _sign_hubsign(unsigned: bytes, name: str) -> bytes:
    return _post_json(
        HUBSIGN_URL,
        {"shortcutName": name, "shortcut": unsigned.decode("utf-8")},
        extra_headers={
            "Origin": "https://routinehub.co",
            "Referer": "https://routinehub.co/",
            "User-Agent": "cherri/1.3.2",
        },
    )


def _sign_shortcuty(unsigned: bytes, name: str) -> bytes:
    return _post_json(
        SHORTCUTY_URL,
        {"shortcutName": name, "shortcut": unsigned.decode("utf-8")},
        extra_headers={"User-Agent": "Music-Play"},
    )


def _post_json(url: str, payload: dict, extra_headers: dict[str, str]) -> bytes:
    headers = {"Content-Type": "application/json", "Accept": "application/octet-stream"}
    headers.update(extra_headers)
    try:
        response = httpx.post(url, content=json.dumps(payload), headers=headers, timeout=45.0)
    except httpx.HTTPError as exc:
        raise ShortcutSignError(str(exc)) from exc
    if response.status_code != 200:
        raise ShortcutSignError(f"{url} antwortete mit {response.status_code}")
    return response.content
