"""SABnzbd client: ping, categories, NZB handoff, queue and history."""

from __future__ import annotations

import time
from typing import Any, Callable

import httpx

USER_AGENT = "MusicPlay/1.10"


class SabnzbdError(Exception):
    """Fehler von SABnzbd oder bei der Verbindung."""


def sab_api_url(base_url: str) -> str:
    base = (base_url or "").rstrip("/")
    if base.endswith("/api"):
        return base
    if base.endswith("/sabnzbd"):
        return base + "/api"
    return base + "/api"


def ping(base_url: str, api_key: str) -> dict[str, Any]:
    data = _get_json(base_url, api_key, {"mode": "version"})
    cats = categories(base_url, api_key)
    return {"ok": True, "version": data.get("version") or "", "categories": cats}


def categories(base_url: str, api_key: str) -> list[str]:
    data = _get_json(base_url, api_key, {"mode": "get_cats"})
    cats = data.get("categories") or []
    result = []
    for item in cats:
        name = str(item).strip()
        if name and name not in result:
            result.append(name)
    if "*" not in result:
        result.insert(0, "*")
    return result


def add_nzb(
    base_url: str,
    api_key: str,
    filename: str,
    payload: bytes,
    category: str = "",
) -> dict[str, Any]:
    if not payload:
        raise SabnzbdError("Keine NZB-Datei zum Übergeben")
    if not api_key:
        raise SabnzbdError("SABnzbd-API-Key fehlt")
    params = {
        "mode": "addfile",
        "apikey": api_key,
        "output": "json",
        "nzbname": filename,
    }
    if category:
        params["cat"] = category
    try:
        with httpx.Client(timeout=45.0, headers={"User-Agent": USER_AGENT}) as client:
            response = client.post(
                sab_api_url(base_url),
                params=params,
                files={"nzbfile": (filename, payload, "application/x-nzb")},
            )
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        raise SabnzbdError(f"SABnzbd antwortet mit HTTP {exc.response.status_code}") from exc
    except httpx.TimeoutException as exc:
        raise SabnzbdError("SABnzbd antwortet nicht") from exc
    except httpx.HTTPError as exc:
        raise SabnzbdError(f"SABnzbd nicht erreichbar: {exc}") from exc
    except ValueError as exc:
        raise SabnzbdError("SABnzbd hat keine gültige Antwort geliefert") from exc
    if not isinstance(data, dict):
        raise SabnzbdError("SABnzbd-Antwort ist ungültig")
    if data.get("status") is False or data.get("status") == "false":
        raise SabnzbdError(str(data.get("error") or "SABnzbd hat die Datei nicht angenommen"))
    if data.get("error"):
        raise SabnzbdError(str(data["error"]))
    ids = data.get("nzo_ids") or []
    if not ids:
        raise SabnzbdError("SABnzbd hat keine Auftragsnummer zurückgegeben")
    return data


def queue_slot(base_url: str, api_key: str, nzo_id: str) -> dict[str, Any] | None:
    data = _get_json(base_url, api_key, {"mode": "queue"})
    for slot in (data.get("queue") or {}).get("slots") or []:
        if str(slot.get("nzo_id") or "") == nzo_id:
            return slot
    return None


def history_slot(base_url: str, api_key: str, nzo_id: str) -> dict[str, Any] | None:
    data = _get_json(base_url, api_key, {"mode": "history", "nzo_ids": nzo_id, "limit": "20"})
    slots = (data.get("history") or {}).get("slots") or []
    for slot in slots:
        if str(slot.get("nzo_id") or "") == nzo_id:
            return slot
    return None


def wait_for_completion(
    base_url: str,
    api_key: str,
    nzo_id: str,
    *,
    timeout: float = 1500.0,
    poll: float = 4.0,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        slot = history_slot(base_url, api_key, nzo_id)
        if slot is not None:
            status = str(slot.get("status") or "").casefold()
            if status == "completed":
                if callable(progress):
                    progress("Download in SABnzbd abgeschlossen")
                return slot
            if status == "failed":
                raise SabnzbdError(
                    "SABnzbd-Download fehlgeschlagen: "
                    + str(slot.get("fail_message") or "unbekannter Fehler")
                )
        queued = queue_slot(base_url, api_key, nzo_id)
        if callable(progress):
            if queued:
                percent = str(queued.get("percentage") or "").strip()
                state = str(queued.get("status") or "").strip()
                name = queued.get("filename") or queued.get("name") or "Usenet"
                bits = [f"SABnzbd lädt {name}"]
                if percent:
                    bits.append(f"{percent}%")
                elif state:
                    bits.append(state)
                progress(" · ".join(bits))
            else:
                progress("Warte auf SABnzbd …")
        time.sleep(poll)
    raise SabnzbdError("SABnzbd braucht zu lange für den Download")


def _get_json(base_url: str, api_key: str, params: dict[str, str]) -> dict[str, Any]:
    if not base_url:
        raise SabnzbdError("SABnzbd-URL fehlt")
    if not api_key:
        raise SabnzbdError("SABnzbd-API-Key fehlt")
    query = {"output": "json", "apikey": api_key, **params}
    try:
        with httpx.Client(timeout=20.0, headers={"User-Agent": USER_AGENT}) as client:
            response = client.get(sab_api_url(base_url), params=query)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        raise SabnzbdError(f"SABnzbd antwortet mit HTTP {exc.response.status_code}") from exc
    except httpx.TimeoutException as exc:
        raise SabnzbdError("SABnzbd antwortet nicht") from exc
    except httpx.HTTPError as exc:
        raise SabnzbdError(f"SABnzbd nicht erreichbar: {exc}") from exc
    except ValueError as exc:
        raise SabnzbdError("SABnzbd hat keine gültige Antwort geliefert") from exc
    if isinstance(data, dict) and data.get("error"):
        raise SabnzbdError(str(data["error"]))
    if not isinstance(data, dict):
        raise SabnzbdError("SABnzbd-Antwort ist ungültig")
    return data
