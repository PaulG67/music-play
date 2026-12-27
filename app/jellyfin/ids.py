"""Local ids for Jellyfin tracks so they never collide with YouTube ids."""

from __future__ import annotations

import re

PREFIX = "jf:"
_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def wrap(jellyfin_id: str | None) -> str:
    value = (jellyfin_id or "").strip()
    if not value:
        return ""
    if value.startswith(PREFIX):
        return value
    return f"{PREFIX}{value}"


def unwrap(value: str | None) -> str | None:
    text = (value or "").strip()
    if text.startswith(PREFIX):
        return text[len(PREFIX) :] or None
    return None


def looks_like_id(value: str | None) -> bool:
    text = (unwrap(value) or value or "").strip()
    return bool(_HEX32.match(text) or _GUID.match(text))


def is_jellyfin(value: str | None) -> bool:
    return bool(unwrap(value)) or looks_like_id(value)
