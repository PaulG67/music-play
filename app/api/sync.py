"""Playlist visibility and Music Play ↔ Navidrome ↔ Jellyfin sync."""

from __future__ import annotations

from functools import partial

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.api.web import _require_session
from app.hub import jobs as hub_jobs
from app.jellyfin import config as jellyfin_config
from app.jellyfin.client import JellyfinClient, JellyfinError
from app.sync import config as sync_config
from app.sync import service as sync_service

router = APIRouter(prefix="/api", tags=["sync"])


@router.get("/sync")
async def sync_status(request: Request):
    _require_session(request)
    view = jellyfin_config.public_view()
    reachable = False
    version = ""
    error = ""
    if view["configured"]:
        try:
            with JellyfinClient() as client:
                ping = client.ping()
            reachable = True
            version = ping.get("version") or ""
        except Exception as exc:
            error = str(exc)
    catalog = await run_in_threadpool(sync_service.catalog)
    view_sync = sync_config.public_view()
    return {
        "visibility": view_sync,
        "mirror": view_sync.get("mirror") or sync_config.public_mirror(),
        "jellyfin": {**view, "reachable": reachable, "version": version, "error": error},
        "catalog": catalog,
        "jobs": [hub_jobs.snapshot(item) for item in hub_jobs.list_jobs() if (item.get("type") == "playlist_sync")],
    }


@router.put("/sync/visibility")
async def save_visibility(request: Request, payload: dict = Body(...)):
    _require_session(request)
    saved = sync_config.save(payload)
    return {"ok": True, **sync_config.public_view(), "saved": saved}


@router.put("/jellyfin")
async def save_jellyfin(request: Request, payload: dict = Body(...)):
    _require_session(request)
    saved = jellyfin_config.save(payload)
    ping = {"ok": False}
    error = ""
    if jellyfin_config.configured():
        try:
            with JellyfinClient(saved) as client:
                ping = client.ping()
                user_id = client.resolve_user_id()
                if user_id and user_id != saved.get("user_id"):
                    saved = jellyfin_config.save({**saved, "user_id": user_id, "api_key": None})
        except JellyfinError as exc:
            error = str(exc)
        except Exception as exc:
            error = str(exc)
    return {
        **jellyfin_config.public_view(),
        "ok": bool(ping.get("ok")),
        "reachable": bool(ping.get("ok")),
        "version": ping.get("version") or "",
        "error": error,
    }


@router.post("/jellyfin/test")
async def test_jellyfin(request: Request, payload: dict | None = Body(None)):
    _require_session(request)
    payload = payload or {}
    stored = jellyfin_config.load()
    trial = {
        "url": (payload.get("url") or stored.get("url") or "").rstrip("/"),
        "api_key": payload.get("api_key") or stored.get("api_key") or "",
        "user_id": payload.get("user_id") or stored.get("user_id") or "",
    }
    with JellyfinClient(trial) as client:
        ping = client.ping()
        playlists = []
        try:
            playlists = client.playlists()
        except Exception:
            pass
    return {"ok": True, **ping, "playlistCount": len(playlists)}


@router.get("/jellyfin/playlists")
async def jellyfin_playlists(request: Request):
    _require_session(request)
    if not jellyfin_config.configured():
        return {"configured": False, "playlists": []}
    try:
        with JellyfinClient() as client:
            playlists = client.playlists()
        return {"configured": True, "playlists": playlists}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/jellyfin/playlist/{playlist_id}")
async def jellyfin_playlist(request: Request, playlist_id: str):
    _require_session(request)
    try:
        with JellyfinClient() as client:
            return client.playlist(playlist_id)
    except JellyfinError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/sync/plan")
async def plan_sync(request: Request, payload: dict = Body(None)):
    _require_session(request)
    payload = payload or {}
    backends = payload.get("backends")
    names = payload.get("names") or payload.get("playlists")
    try:
        return await run_in_threadpool(
            partial(
                sync_service.plan_mirror,
                backends=list(backends) if isinstance(backends, list) else None,
                names=list(names) if isinstance(names, list) else None,
            )
        )
    except sync_service.SyncError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/sync/mirror")
async def save_mirror(request: Request, payload: dict = Body(...)):
    _require_session(request)
    saved = sync_config.save_mirror(payload or {})
    return {"ok": True, "mirror": sync_config.public_mirror(), "saved": saved}


@router.post("/sync/run")
async def run_sync(request: Request, payload: dict = Body(...)):
    _require_session(request)
    payload = payload or {}
    mode = str(payload.get("mode") or "").strip().casefold()
    one_way = mode == "copy" or (mode != "mirror" and payload.get("source") and payload.get("target"))
    try:
        if one_way:
            source = str(payload.get("source") or "").strip()
            target = str(payload.get("target") or "").strip()
            source_ids = payload.get("source_ids") or payload.get("sourceIds") or []
            if payload.get("source_id"):
                source_ids = [payload.get("source_id"), *source_ids]
            result = sync_service.start_sync(source=source, source_ids=[str(item) for item in source_ids], target=target)
        else:
            backends = payload.get("backends")
            names = payload.get("names") or payload.get("playlists")
            removals = payload.get("propagate_removals")
            if removals is None:
                removals = payload.get("propagateRemovals")
            result = sync_service.start_mirror(
                backends=list(backends) if isinstance(backends, list) else None,
                names=list(names) if isinstance(names, list) else None,
                propagate_removals=bool(removals),
            )
    except sync_service.SyncError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content=result)
