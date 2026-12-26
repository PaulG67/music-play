"""In-memory Hub import jobs (same idea as Navidrome importer jobs)."""

from __future__ import annotations

import threading
import time
import uuid

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_last_id = ""
_MAX = 80


def create(meta: dict | None = None) -> str:
    global _last_id
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "status": "queued",
        "error": None,
        "message": "",
        "current": 0,
        "total": 1,
        "results": [],
        "createdAt": time.time(),
        **(meta or {}),
    }
    with _lock:
        _jobs[job_id] = job
        _last_id = job_id
        extra = list(_jobs.keys())[:-_MAX]
        for old in extra:
            _jobs.pop(old, None)
    return job_id


def update(job_id: str, **fields) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        job.update(fields)


def get(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def last() -> dict | None:
    with _lock:
        job = _jobs.get(_last_id)
        return dict(job) if job else None


def list_jobs(limit: int = 30) -> list[dict]:
    with _lock:
        items = list(_jobs.values())
    items.sort(key=lambda item: item.get("createdAt") or 0, reverse=True)
    return [dict(item) for item in items[:limit]]


def snapshot(job: dict | None) -> dict | None:
    if not job:
        return None
    return {
        "id": job.get("id"),
        "job_id": job.get("id"),
        "status": job.get("status"),
        "success": job.get("status") == "done",
        "error": job.get("error"),
        "message": job.get("message") or "",
        "current": job.get("current") or 0,
        "total": job.get("total") or 1,
        "artist": job.get("artist") or "",
        "title": job.get("title") or "",
        "results": job.get("results") or [],
        "playlistId": job.get("playlist_id") or "",
        "playlistName": job.get("playlist_name") or "",
        "target": job.get("target") or "",
    }
