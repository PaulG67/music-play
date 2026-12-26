"""Session or iPhone-shortcut token for Hub import APIs."""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from app.core import auth_store
from app.hub import config as hub_config


def extract_token(request: Request) -> str:
    header = (request.headers.get("x-mediasync-token") or request.headers.get("x-music-play-hub-token") or "").strip()
    if header:
        return header
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    return (
        request.query_params.get("mediasync_token")
        or request.query_params.get("hub_token")
        or ""
    ).strip()


def require_hub_access(request: Request) -> str:
    username = getattr(request.state, "session_user", None) or auth_store.resolve_user(None)
    if username:
        return username
    if hub_config.token_matches(extract_token(request)):
        return auth_store.username()
    raise HTTPException(status_code=401, detail="Nicht angemeldet")


def unauthorized_json(detail: str = "Nicht angemeldet") -> JSONResponse:
    """401 without WWW-Authenticate so iOS Shortcuts do not fail as Forbidden."""
    return JSONResponse(status_code=401, content={"detail": detail})
