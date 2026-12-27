"""Newznab indexer and SABnzbd settings, stored in the config share.

API keys are encrypted on disk.
"""

from __future__ import annotations

import json
import threading

from app.core import secret_box
from app.core.settings import CONFIG_DIR, clean_secret, settings

CONFIG_FILE = CONFIG_DIR / "usenet.json"
_lock = threading.Lock()
_cache: dict | None = None


def _defaults() -> dict:
    return {
        "indexer_url": (getattr(settings, "usenet_indexer_url", "") or "").rstrip("/"),
        "indexer_api_key": clean_secret(getattr(settings, "usenet_indexer_api_key", "") or ""),
        "sabnzbd_url": (getattr(settings, "sabnzbd_url", "") or "").rstrip("/"),
        "sabnzbd_api_key": clean_secret(getattr(settings, "sabnzbd_api_key", "") or ""),
        "sabnzbd_category": clean_secret(getattr(settings, "sabnzbd_category", "") or ""),
    }


def _normalize_url(value: str) -> str:
    return clean_secret(value).rstrip("/")


def _write_unlocked(data: dict) -> None:
    payload = {
        "indexer_url": data.get("indexer_url") or "",
        "indexer_api_key": secret_box.seal(data.get("indexer_api_key") or ""),
        "sabnzbd_url": data.get("sabnzbd_url") or "",
        "sabnzbd_api_key": secret_box.seal(data.get("sabnzbd_api_key") or ""),
        "sabnzbd_category": data.get("sabnzbd_category") or "",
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
                if loaded.get("indexer_url") is not None:
                    data["indexer_url"] = _normalize_url(str(loaded.get("indexer_url") or ""))
                if loaded.get("indexer_api_key") is not None:
                    stored = str(loaded.get("indexer_api_key") or "")
                    data["indexer_api_key"] = secret_box.unseal(stored)
                    migrate = migrate or secret_box.needs_migration(stored)
                if loaded.get("sabnzbd_url") is not None:
                    data["sabnzbd_url"] = _normalize_url(str(loaded.get("sabnzbd_url") or ""))
                if loaded.get("sabnzbd_api_key") is not None:
                    stored = str(loaded.get("sabnzbd_api_key") or "")
                    data["sabnzbd_api_key"] = secret_box.unseal(stored)
                    migrate = migrate or secret_box.needs_migration(stored)
                if loaded.get("sabnzbd_category") is not None:
                    data["sabnzbd_category"] = clean_secret(str(loaded.get("sabnzbd_category") or ""))
                if loaded.get("download_dir") is not None or loaded.get("sab_complete_dir") is not None:
                    migrate = True
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    elif data.get("indexer_api_key") or data.get("sabnzbd_api_key"):
        migrate = True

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


def save(payload: dict) -> dict:
    global _cache
    current = load()
    indexer_key = payload.get("indexer_api_key")
    if indexer_key is None or indexer_key == "":
        indexer_key = current.get("indexer_api_key") or ""
    sab_key = payload.get("sabnzbd_api_key")
    if sab_key is None or sab_key == "":
        sab_key = current.get("sabnzbd_api_key") or ""
    data = {
        "indexer_url": _normalize_url(str(payload.get("indexer_url") if payload.get("indexer_url") is not None else current.get("indexer_url") or "")),
        "indexer_api_key": clean_secret(str(indexer_key or "")),
        "sabnzbd_url": _normalize_url(str(payload.get("sabnzbd_url") if payload.get("sabnzbd_url") is not None else current.get("sabnzbd_url") or "")),
        "sabnzbd_api_key": clean_secret(str(sab_key or "")),
        "sabnzbd_category": clean_secret(
            str(payload.get("sabnzbd_category") if payload.get("sabnzbd_category") is not None else current.get("sabnzbd_category") or "")
        ),
    }
    with _lock:
        _write_unlocked(data)
        _cache = dict(data)
    return dict(data)


def configured() -> bool:
    data = load()
    return bool(
        data.get("indexer_url")
        and data.get("indexer_api_key")
        and data.get("sabnzbd_url")
        and data.get("sabnzbd_api_key")
    )


def indexer_ready() -> bool:
    data = load()
    return bool(data.get("indexer_url") and data.get("indexer_api_key"))


def sab_ready() -> bool:
    data = load()
    return bool(data.get("sabnzbd_url") and data.get("sabnzbd_api_key"))


def public_view() -> dict:
    data = load()
    return {
        "configured": configured(),
        "indexerUrl": data.get("indexer_url") or "",
        "indexerKeySet": bool(data.get("indexer_api_key")),
        "sabnzbdUrl": data.get("sabnzbd_url") or "",
        "sabnzbdKeySet": bool(data.get("sabnzbd_api_key")),
        "sabnzbdCategory": data.get("sabnzbd_category") or "",
    }
