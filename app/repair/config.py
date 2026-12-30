"""Interval for playlist missing-track checks."""

from __future__ import annotations

import json
import threading
import time

from app.core.settings import CONFIG_DIR

CONFIG_FILE = CONFIG_DIR / "repair.json"
_lock = threading.Lock()
_cache: dict | None = None

ALLOWED_MINUTES = {0, 1440, 4320, 10080, 20160}


def _defaults() -> dict:
    return {
        "interval_minutes": 0,
        "last_run": 0.0,
        "last_result": {},
    }


def _normalize(raw: dict | None) -> dict:
    data = _defaults()
    incoming = raw if isinstance(raw, dict) else {}
    try:
        minutes = int(incoming.get("interval_minutes") if incoming.get("interval_minutes") is not None else incoming.get("intervalMinutes") or 0)
    except (TypeError, ValueError):
        minutes = 0
    data["interval_minutes"] = minutes if minutes in ALLOWED_MINUTES else 0
    try:
        data["last_run"] = float(incoming.get("last_run") or incoming.get("lastRun") or 0)
    except (TypeError, ValueError):
        data["last_run"] = 0.0
    result = incoming.get("last_result") or incoming.get("lastResult") or {}
    data["last_result"] = result if isinstance(result, dict) else {}
    return data


def load() -> dict:
    global _cache
    with _lock:
        if _cache is not None:
            return dict(_cache)
        data = _defaults()
        if CONFIG_FILE.exists():
            try:
                loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                data = _normalize(loaded if isinstance(loaded, dict) else {})
            except (OSError, json.JSONDecodeError, TypeError):
                data = _defaults()
        _cache = data
        return dict(data)


def save(payload: dict | None) -> dict:
    global _cache
    current = load()
    incoming = payload if isinstance(payload, dict) else {}
    merged = {
        **current,
        "interval_minutes": incoming.get("interval_minutes", incoming.get("intervalMinutes", current.get("interval_minutes"))),
    }
    data = _normalize(merged)
    data["last_run"] = current.get("last_run") or 0
    data["last_result"] = current.get("last_result") or {}
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _cache = data
    return public_view()


def mark_run(result: dict | None = None) -> None:
    global _cache
    data = load()
    data["last_run"] = time.time()
    data["last_result"] = result or {}
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _cache = data


def public_view() -> dict:
    data = load()
    return {
        "intervalMinutes": int(data.get("interval_minutes") or 0),
        "lastRun": float(data.get("last_run") or 0),
        "lastResult": data.get("last_result") or {},
    }
