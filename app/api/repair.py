"""Playlist missing-track check and restore."""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from app.api.web import _require_session
from app.hub import jobs as hub_jobs
from app.repair import config as repair_config
from app.repair import service as repair_service

router = APIRouter(prefix="/api", tags=["repair"])


@router.get("/repair")
async def repair_status(request: Request, scan: bool = True):
    _require_session(request)
    missing = []
    error = ""
    if scan:
        try:
            missing = await run_in_threadpool(repair_service.scan_missing)
        except Exception as exc:
            error = str(exc)
    return {
        **repair_config.public_view(),
        "missing": missing,
        "missingCount": len(missing),
        "error": error,
        "jobs": [hub_jobs.snapshot(item) for item in hub_jobs.list_jobs() if item.get("type") == "playlist_repair"],
    }


@router.put("/repair")
async def save_repair(request: Request, payload: dict = Body(...)):
    _require_session(request)
    return {"ok": True, **repair_config.save(payload or {})}


@router.post("/repair/run")
async def run_repair(request: Request):
    _require_session(request)
    try:
        return repair_service.start_repair()
    except repair_service.RepairError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
