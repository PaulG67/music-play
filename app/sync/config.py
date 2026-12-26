"""Which playlists from which server appear in Music Play."""

from __future__ import annotations

import json
import threading

from app.core.settings import CONFIG_DIR, clean_secret
from app.sync.merge import playlist_slug

CONFIG_FILE = CONFIG_DIR / "sync.json"
_lock = threading.Lock()
_cache: dict | None = None
SOURCES = ("local", "navidrome", "jellyfin", "youtube")
MIRROR_BACKENDS = ("musicplay", "navidrome", "jellyfin")


def _defaults() -> dict:
    return {
        "show": {"local": True, "navidrome": True, "jellyfin": True, "youtube": True},
        "playlists": {"local": ["all"], "navidrome": ["all"], "jellyfin": ["all"], "youtube": ["all"]},
        "mirror": {
            "backends": list(MIRROR_BACKENDS),
            "playlists": ["all"],
            "interval_minutes": 0,
            "propagate_removals": False,
            "last_run": 0,
        },
        "snapshots": {},
    }


def _clean_id_list(selected) -> list[str]:
    if selected == "all":
        return ["all"]
    if not isinstance(selected, list):
        return ["all"]
    cleaned = [clean_secret(str(item)) for item in selected if clean_secret(str(item))]
    return cleaned or ["all"]


def _normalize_mirror(raw) -> dict:
    data = _defaults()["mirror"]
    incoming = raw if isinstance(raw, dict) else {}
    backends = incoming.get("backends")
    if isinstance(backends, list):
        cleaned = [item for item in backends if str(item).strip().casefold() in MIRROR_BACKENDS]
        cleaned = [str(item).strip().casefold() for item in cleaned]
        if cleaned:
            data["backends"] = cleaned
    data["playlists"] = _clean_id_list(incoming.get("playlists"))
    try:
        minutes = int(incoming.get("interval_minutes") if incoming.get("interval_minutes") is not None else incoming.get("intervalMinutes") or 0)
    except (TypeError, ValueError):
        minutes = 0
    data["interval_minutes"] = max(0, min(minutes, 24 * 60))
    if "propagate_removals" in incoming:
        data["propagate_removals"] = bool(incoming.get("propagate_removals"))
    elif "propagateRemovals" in incoming:
        data["propagate_removals"] = bool(incoming.get("propagateRemovals"))
    try:
        data["last_run"] = float(incoming.get("last_run") or incoming.get("lastRun") or 0)
    except (TypeError, ValueError):
        data["last_run"] = 0
    return data


def _normalize_snapshots(raw) -> dict[str, list[str]]:
    incoming = raw if isinstance(raw, dict) else {}
    out: dict[str, list[str]] = {}
    for name, keys in incoming.items():
        slug = playlist_slug(str(name))
        if not slug or not isinstance(keys, list):
            continue
        out[slug] = [str(item) for item in keys if str(item).strip()]
    return out


def _normalize(raw: dict | None) -> dict:
    data = _defaults()
    incoming = raw if isinstance(raw, dict) else {}
    show = incoming.get("show") if isinstance(incoming.get("show"), dict) else {}
    playlists = incoming.get("playlists") if isinstance(incoming.get("playlists"), dict) else {}
    for source in SOURCES:
        if source in show:
            data["show"][source] = bool(show[source])
        if source in playlists:
            data["playlists"][source] = _clean_id_list(playlists.get(source))
    data["mirror"] = _normalize_mirror(incoming.get("mirror"))
    data["snapshots"] = _normalize_snapshots(incoming.get("snapshots"))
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
    current = load()
    incoming = payload if isinstance(payload, dict) else {}
    merged = {**current, **incoming}
    if "mirror" in incoming and isinstance(incoming.get("mirror"), dict):
        merged["mirror"] = {**(current.get("mirror") or {}), **incoming["mirror"]}
    if "snapshots" in incoming and isinstance(incoming.get("snapshots"), dict):
        merged["snapshots"] = {**(current.get("snapshots") or {}), **incoming["snapshots"]}
    data = _normalize(merged)
    with _lock:
        _write_unlocked(data)
        _cache = dict(data)
        return dict(data)


def public_view() -> dict:
    data = load()
    return {"show": data["show"], "playlists": data["playlists"], "mirror": public_mirror()}


def public_mirror() -> dict:
    data = load()["mirror"]
    return {
        "backends": list(data.get("backends") or MIRROR_BACKENDS),
        "playlists": list(data.get("playlists") or ["all"]),
        "intervalMinutes": int(data.get("interval_minutes") or 0),
        "propagateRemovals": bool(data.get("propagate_removals", False)),
        "lastRun": data.get("last_run") or 0,
    }


def save_mirror(payload: dict) -> dict:
    return save({"mirror": payload if isinstance(payload, dict) else {}})


def snapshot_for(name: str) -> list[str] | None:
    slug = playlist_slug(name)
    snaps = load().get("snapshots") or {}
    if slug not in snaps:
        return None
    return list(snaps[slug])


def save_snapshot(name: str, keys: list[str]) -> None:
    slug = playlist_slug(name)
    if not slug:
        return
    save({"snapshots": {slug: [item for item in keys if item]}})


def mark_mirror_run() -> None:
    import time

    save({"mirror": {"last_run": time.time()}})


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
