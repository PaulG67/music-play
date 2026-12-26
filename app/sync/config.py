"""Which playlists from which server appear in Music Play."""

from __future__ import annotations

import json
import threading

from app.core.settings import CONFIG_DIR, clean_secret

CONFIG_FILE = CONFIG_DIR / "sync.json"
_lock = threading.Lock()
_cache: dict | None = None
SOURCES = ("local", "navidrome", "jellyfin", "youtube")


def _defaults() -> dict:
    return {
        "show": {"local": True, "navidrome": True, "jellyfin": True, "youtube": True},
        "playlists": {"local": ["all"], "navidrome": ["all"], "jellyfin": ["all"], "youtube": ["all"]},
    }


def _normalize(raw: dict | None) -> dict:
    data = _defaults()
    incoming = raw if isinstance(raw, dict) else {}
    show = incoming.get("show") if isinstance(incoming.get("show"), dict) else {}
    playlists = incoming.get("playlists") if isinstance(incoming.get("playlists"), dict) else {}
    for source in SOURCES:
        if source in show:
            data["show"][source] = bool(show[source])
        selected = playlists.get(source)
        if isinstance(selected, list):
            cleaned = [clean_secret(str(item)) for item in selected if clean_secret(str(item))]
            data["playlists"][source] = cleaned or ["all"]
        elif selected == "all":
            data["playlists"][source] = ["all"]
    return data


def _write_unlocked(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_unlocked() -> dict:
    global _cache
    if _cache is not None:
        return dict(_cache)
    data = _defaults()
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            data = _normalize(loaded)
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    _cache = dict(data)
    return dict(_cache)


def load() -> dict:
    with _lock:
        return _read_unlocked()


def save(payload: dict) -> dict:
    global _cache
    data = _normalize({**load(), **payload})
    with _lock:
        _write_unlocked(data)
        _cache = dict(data)
        return dict(data)


def public_view() -> dict:
    data = load()
    return {"show": data["show"], "playlists": data["playlists"]}


def is_visible(source: str, playlist_id: str | int | None) -> bool:
    data = load()
    source = (source or "").strip().casefold()
    if source not in SOURCES:
        return True
    if not data["show"].get(source, True):
        return False
    selected = data["playlists"].get(source) or ["all"]
    if "all" in selected:
        return True
    return str(playlist_id or "") in {str(item) for item in selected}


def filter_entries(source: str, items: list[dict], id_key: str = "id") -> list[dict]:
    return [item for item in items if is_visible(source, item.get(id_key) or item.get("navidromeId") or item.get("jellyfinId"))]
