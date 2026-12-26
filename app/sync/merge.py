"""Merge playlist membership so a change on any server lands everywhere."""

from __future__ import annotations

from app.navidrome import match as nd_match


def playlist_slug(name: str | None) -> str:
    return (name or "").strip().casefold()


def track_key(track: dict | None) -> str:
    if not isinstance(track, dict):
        return ""
    title = nd_match.fold(str(track.get("title") or ""))
    artist = nd_match.fold(str(track.get("artist") or ""))
    if not title:
        return ""
    return f"{artist}|{title}"


def merge_membership(
    snapshot: list[str] | None,
    currents: list[list[str]],
    *,
    removals: bool = True,
) -> list[str]:
    """Three-way merge of canonical track keys.

    Backends that do not yet have the playlist must be omitted from ``currents``
    so an uncreated list is not treated as “user deleted everything”.
    First sync (no snapshot) is a union. Later, a key added on any side is
    added everywhere; a key removed on any side is removed everywhere.
    """
    sequences = [list(item) for item in currents if item is not None]
    if snapshot is None:
        seen: set[str] = set()
        out: list[str] = []
        for sequence in sequences:
            for key in sequence:
                if key and key not in seen:
                    seen.add(key)
                    out.append(key)
        return out

    snap_list = [key for key in snapshot if key]
    snap_set = set(snap_list)
    added: list[str] = []
    added_set: set[str] = set()
    removed: set[str] = set()
    for sequence in sequences:
        current = {key for key in sequence if key}
        for key in sequence:
            if key and key not in snap_set and key not in added_set:
                added.append(key)
                added_set.add(key)
        if removals:
            removed |= snap_set - current

    out = []
    seen = set()
    for key in snap_list:
        if key in removed or key in seen:
            continue
        out.append(key)
        seen.add(key)
    for key in added:
        if key in removed or key in seen:
            continue
        out.append(key)
        seen.add(key)
    return out


def membership_updates(have: set[str], desired: list[str], *, removals: bool) -> tuple[list[str], list[str]]:
    """Keys to add and, if requested, keys to drop."""
    have_set = {key for key in have if key}
    desired_list = [key for key in desired if key]
    desired_set = set(desired_list)
    to_add = [key for key in desired_list if key not in have_set]
    to_drop = [key for key in have_set if key not in desired_set] if removals else []
    return to_add, to_drop
