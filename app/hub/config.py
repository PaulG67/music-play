"""Hub import settings: default playlist for iPhone shortcuts and API token."""

from __future__ import annotations

import json
import secrets
import threading

import hashlib
import hmac

from app.core.settings import CONFIG_DIR, clean_secret

CONFIG_FILE = CONFIG_DIR / "hub.json"
_lock = threading.Lock()
_cache: dict | None = None


def _defaults() -> dict:
    return {
        "default_playlist_id": "",
        "default_playlist_name": "",
        "shortcut_token": "",
    }


def _write_unlocked(data: dict) -> None:
    payload = {
        "default_playlist_id": data.get("default_playlist_id") or "",
        "default_playlist_name": data.get("default_playlist_name") or "",
        "shortcut_token": data.get("shortcut_token") or "",
    }
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_unlocked() -> dict:
    global _cache
    if _cache is not None:
        return dict(_cache)
    data = _defaults()
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data["default_playlist_id"] = clean_secret(str(loaded.get("default_playlist_id") or ""))
                data["default_playlist_name"] = clean_secret(str(loaded.get("default_playlist_name") or ""))
                data["shortcut_token"] = clean_secret(str(loaded.get("shortcut_token") or ""))
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    if not data["shortcut_token"]:
        data["shortcut_token"] = secrets.token_urlsafe(24)
        try:
            _write_unlocked(data)
        except OSError:
            pass
    _cache = dict(data)
    return dict(_cache)


def load() -> dict:
    with _lock:
        return _read_unlocked()


def _payload_text(payload: dict, *keys: str, fallback: str = "") -> str:
    for key in keys:
        if key in payload and payload[key] is not None:
            return clean_secret(str(payload[key]))
    return fallback


def save(payload: dict) -> dict:
    global _cache
    current = load()
    data = {
        "default_playlist_id": _payload_text(
            payload, "default_playlist_id", "defaultPlaylistId", fallback=current.get("default_playlist_id") or ""
        ),
        "default_playlist_name": _payload_text(
            payload, "default_playlist_name", "defaultPlaylistName", fallback=current.get("default_playlist_name") or ""
        ),
        "shortcut_token": current.get("shortcut_token") or secrets.token_urlsafe(24),
    }
    if payload.get("regenerate_token"):
        data["shortcut_token"] = secrets.token_urlsafe(24)
    with _lock:
        _write_unlocked(data)
        _cache = dict(data)
        return dict(data)


def public_view() -> dict:
    data = load()
    token = data.get("shortcut_token") or ""
    return {
        "defaultPlaylistId": data.get("default_playlist_id") or "",
        "defaultPlaylistName": data.get("default_playlist_name") or "",
        "shortcutToken": token,
        "tokenSet": bool(token),
    }


def token_matches(value: str | None) -> bool:
    expected = load().get("shortcut_token") or ""
    offered = clean_secret(value or "")
    if not expected or not offered:
        return False
    digest = hashlib.sha256
    left = digest(expected.encode("utf-8")).digest()
    right = digest(offered.encode("utf-8")).digest()
    return hmac.compare_digest(left, right)
