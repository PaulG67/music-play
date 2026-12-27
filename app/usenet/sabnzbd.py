"""SABnzbd client: ping, categories and NZB handoff."""

from __future__ import annotations

from typing import Any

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
