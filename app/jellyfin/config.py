"""Jellyfin URL and API key, stored in the config share."""

from __future__ import annotations

import json
import threading

from app.core import secret_box
from app.core.settings import CONFIG_DIR, clean_secret, settings

CONFIG_FILE = CONFIG_DIR / "jellyfin.json"
_lock = threading.Lock()
_cache: dict | None = None


def _defaults() -> dict:
    return {
        "url": clean_secret(getattr(settings, "jellyfin_url", "") or "").rstrip("/"),
        "api_key": clean_secret(getattr(settings, "jellyfin_api_key", "") or ""),
        "user_id": clean_secret(getattr(settings, "jellyfin_user_id", "") or ""),
    }


def _write_unlocked(data: dict) -> None:
    payload = {
        "url": data.get("url") or "",
        "api_key": secret_box.seal(data.get("api_key") or ""),
        "user_id": data.get("user_id") or "",
    }
    secret_box.write_private_file(CONFIG_FILE, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _read_unlocked() -> dict:
    global _cache
    if _cache is not None:
        return dict(_cache)
    data = _defaults()
    migrate = False
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data["url"] = clean_secret(str(loaded.get("url") or "")).rstrip("/")
                stored = str(loaded.get("api_key") or "")
                data["api_key"] = secret_box.unseal(stored) if stored else ""
                migrate = bool(stored) and secret_box.needs_migration(stored)
                data["user_id"] = clean_secret(str(loaded.get("user_id") or ""))
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    if migrate:
        try:
            _write_unlocked(data)
        except OSError:
            pass
    _cache = dict(data)
    return dict(_cache)


def load() -> dict:
    with _lock:
        return _read_unlocked()


def configured() -> bool:
    data = load()
    return bool(data.get("url") and data.get("api_key"))


def save(payload: dict) -> dict:
    global _cache
    current = load()
    api_key = payload.get("api_key")
    if api_key is None:
        api_key = current.get("api_key") or ""
    data = {
        "url": clean_secret(str(payload.get("url") or "")).rstrip("/"),
        "api_key": clean_secret(str(api_key or "")),
        "user_id": clean_secret(str(payload.get("user_id") or current.get("user_id") or "")),
    }
    with _lock:
        _write_unlocked(data)
        _cache = dict(data)
        return dict(data)


def public_view() -> dict:
    data = load()
    return {
        "configured": configured(),
        "url": data.get("url") or "",
        "userId": data.get("user_id") or "",
        "apiKeySet": bool(data.get("api_key")),
    }
