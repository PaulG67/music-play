"""Hub import API — compatible with MediaSync iPhone Shortcuts on /api/tracks."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.logging import logger
from app.hub import config as hub_config
from app.hub import jobs as hub_jobs
from app.hub import parse as hub_parse
from app.hub import shortcut as hub_shortcut
from app.hub.auth import require_hub_access, unauthorized_json
from app.hub.service import playlist_choices, start_import
from app.navidrome import config as navidrome_config

router = APIRouter(prefix="/api", tags=["hub"])
alias_router = APIRouter(tags=["hub"])


class AddTrackRequest(BaseModel):
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    text: str | None = Field(default=None, description="Shazam-Share-Text, z. B. 'Title von Artist'")
    playlist_id: str | None = None
    new_playlist_name: str | None = None
    target: str = Field(default="playlist", description="playlist | library")
    async_mode: bool | None = Field(default=None, alias="async")
    youtube_url: str | None = None
    csv_text: str | None = None

    model_config = {"populate_by_name": True}

    @field_validator("artist", "title", "album", "text", "youtube_url", "csv_text", mode="before")
    @classmethod
    def coerce_shortcut_text(cls, value):
        if value is None or isinstance(value, str):
            return value
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, list):
            return "\n".join(str(item) for item in value if item not in (None, ""))
        if isinstance(value, dict):
            for key in ("string", "text", "value", "title", "name"):
                item = value.get(key)
                if item not in (None, ""):
                    return str(item)
        return str(value)

    @model_validator(mode="after")
    def require_track_or_text(self):
        has_title = bool((self.title or "").strip())
        has_text = bool((self.text or "").strip())
        has_youtube = bool((self.youtube_url or "").strip())
        has_csv = bool((self.csv_text or "").strip())
        if not has_title and not has_text and not has_youtube and not has_csv:
            raise ValueError("title, text, youtube_url oder csv_text ist erforderlich.")
        target = (self.target or "playlist").strip().casefold()
        if target not in {"playlist", "library"}:
            raise ValueError("target muss playlist oder library sein.")
        self.target = target
        return self


class ParseImportRequest(BaseModel):
    text: str
    format: str = "auto"
    filename: str | None = None


class BatchAddRequest(BaseModel):
    tracks: list[dict] | None = None
    csv_text: str | None = None
    playlist_id: str | None = None
    new_playlist_name: str | None = None
    target: str = "playlist"


def _tracks_from_payload(payload: AddTrackRequest) -> tuple[list[dict], bool]:
    from_shortcut = bool((payload.text or "").strip())
    title = (payload.title or "").strip()
    artist = (payload.artist or "").strip()
    album = (payload.album or "").strip()
    if (payload.csv_text or "").strip():
        return hub_parse.parse_csv_text(payload.csv_text), False
    if (payload.youtube_url or "").strip():
        video_id = hub_parse.video_id_from_url(payload.youtube_url) or ""
        return (
            [
                {
                    "artist": artist,
                    "title": title,
                    "album": album,
                    "youtube_url": payload.youtube_url.strip(),
                    "id": video_id,
                }
            ],
            False,
        )
    if title and artist:
        return ([{"artist": artist, "title": title, "album": album}], True)
    if (payload.text or "").strip():
        parsed = hub_parse.parse_import_text(payload.text)
        return parsed["tracks"], from_shortcut
    return ([{"artist": artist, "title": title, "album": album}], False)


def _ensure_navidrome() -> None:
    if not navidrome_config.configured():
        raise HTTPException(status_code=400, detail="Navidrome unter Konfig verbinden.")


@router.post("/tracks")
async def add_track(request: Request, payload: AddTrackRequest):
    try:
        require_hub_access(request)
    except HTTPException as exc:
        if exc.status_code == 401:
            return unauthorized_json()
        raise
    _ensure_navidrome()
    try:
        tracks, from_shortcut = _tracks_from_payload(payload)
        result = start_import(
            tracks,
            target=payload.target,
            playlist_id=payload.playlist_id,
            playlist_name=payload.new_playlist_name,
            from_shortcut=from_shortcut,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Hub-Import abgelehnt: {}", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content=result)


@router.post("/tracks/parse")
async def parse_import(request: Request, payload: ParseImportRequest):
    require_hub_access(request)
    try:
        parsed = hub_parse.parse_import_text(payload.text, payload.filename or "", payload.format or "auto")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    tracks = parsed["tracks"]
    return {
        "success": True,
        "format": parsed["format"],
        "count": len(tracks),
        "tracks": tracks,
    }


@router.post("/tracks/batch")
async def add_tracks_batch(request: Request, payload: BatchAddRequest):
    require_hub_access(request)
    _ensure_navidrome()
    try:
        if payload.tracks:
            tracks = [
                {
                    "artist": str(item.get("artist") or "").strip(),
                    "title": str(item.get("title") or "").strip(),
                    "album": str(item.get("album") or "").strip(),
                    "id": str(item.get("id") or item.get("videoId") or "").strip(),
                    "youtube_url": str(item.get("youtube_url") or "").strip(),
                }
                for item in payload.tracks
                if str(item.get("title") or "").strip() or str(item.get("youtube_url") or "").strip()
            ]
        else:
            tracks = hub_parse.parse_csv_text(payload.csv_text or "")
        result = start_import(
            tracks,
            target=payload.target or "playlist",
            playlist_id=payload.playlist_id,
            playlist_name=payload.new_playlist_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content=result)


@router.get("/tracks/jobs/last")
async def last_job(request: Request):
    require_hub_access(request)
    job = hub_jobs.snapshot(hub_jobs.last())
    if not job:
        raise HTTPException(status_code=404, detail="Kein Job")
    return job


@router.get("/tracks/jobs/{job_id}")
async def get_job(request: Request, job_id: str):
    require_hub_access(request)
    job = hub_jobs.snapshot(hub_jobs.get(job_id))
    if not job:
        raise HTTPException(status_code=404, detail="Job nicht gefunden")
    return job


def _public_origin(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if forwarded:
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        return f"{proto}://{forwarded}".rstrip("/")
    return str(request.base_url).rstrip("/")


@router.get("/hub")
async def hub_status(request: Request):
    require_hub_access(request)
    return {
        **hub_config.public_view(),
        "navidromeConfigured": navidrome_config.configured(),
        "jobs": [hub_jobs.snapshot(item) for item in hub_jobs.list_jobs()],
        "playlists": await playlist_choices(),
        "shortcutName": hub_shortcut.SHORTCUT_NAME,
        "tracksUrl": f"{_public_origin(request)}/api/tracks",
    }


@router.get("/hub/shortcut")
@router.get("/hub/shortcut/{filename}")
async def download_shortcut(request: Request, filename: str | None = None):
    try:
        require_hub_access(request)
    except HTTPException as exc:
        if exc.status_code == 401:
            return unauthorized_json()
        raise
    settings = hub_config.load()
    try:
        payload = await asyncio.to_thread(
            hub_shortcut.signed_shortcut,
            tracks_url=f"{_public_origin(request)}/api/tracks",
            token=str(settings.get("shortcut_token") or ""),
            playlist_name=str(settings.get("default_playlist_name") or "Shazam"),
        )
    except hub_shortcut.ShortcutSignError as exc:
        logger.warning("Kurzbefehl-Signatur fehlgeschlagen: {}", exc)
        return Response(content=str(exc), status_code=502, media_type="text/plain; charset=utf-8")
    name = hub_shortcut.SHORTCUT_FILENAME
    encoded = "Add%202%20MusikPlay.shortcut"
    return Response(
        content=payload,
        media_type="application/x-apple-shortcut",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"; filename*=UTF-8\'\'{encoded}',
            "Cache-Control": "no-store",
        },
    )


@router.put("/hub")
async def save_hub(request: Request, payload: dict = Body(...)):
    require_hub_access(request)
    saved = hub_config.save(payload)
    view = hub_config.public_view()
    logger.info("Hub-Einstellungen gespeichert")
    return {**view, "ok": True, "token": saved.get("shortcut_token") or ""}


@router.post("/hub/token")
async def rotate_hub_token(request: Request):
    require_hub_access(request)
    saved = hub_config.save({**hub_config.load(), "regenerate_token": True})
    return hub_config.public_view() | {"ok": True, "token": saved.get("shortcut_token") or ""}


@router.get("/hub/jobs")
async def list_hub_jobs(request: Request):
    require_hub_access(request)
    return {"jobs": [hub_jobs.snapshot(item) for item in hub_jobs.list_jobs()]}


async def _import_upload(request: Request, file: UploadFile, playlist_id: str | None, target: str | None):
    require_hub_access(request)
    _ensure_navidrome()
    raw = await file.read()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Datei zu groß (max. 2 MB).")
    text = raw.decode("utf-8-sig", errors="replace")
    filename = file.filename or "import.txt"
    try:
        parsed = hub_parse.parse_import_text(text, filename)
        result = start_import(
            parsed["tracks"],
            target=(target or "playlist"),
            playlist_id=playlist_id,
            from_shortcut=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content={**result, "format": parsed["format"], "count": len(parsed["tracks"])})


@router.post("/tracks/upload")
async def upload_tracks(
    request: Request,
    file: UploadFile = File(...),
    playlist_id: str | None = Form(None),
    target: str | None = Form(None),
):
    return await _import_upload(request, file, playlist_id, target)


@alias_router.post("/shazam/import")
async def shazam_import(
    request: Request,
    file: UploadFile = File(...),
    playlist_id: str | None = Form(None),
    target: str | None = Form(None),
):
    return await _import_upload(request, file, playlist_id, target)
