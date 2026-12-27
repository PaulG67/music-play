"""Public Usenet/SABnzbd status for Konfig and quality search."""

from __future__ import annotations

from app.usenet import config as usenet_config
from app.usenet import newznab
from app.usenet import sabnzbd


def status() -> dict:
    view = usenet_config.public_view()
    indexer_ok = False
    sab_ok = False
    indexer_error = ""
    sab_error = ""
    sab_version = ""
    categories: list[str] = []
    data = usenet_config.load()
    if usenet_config.indexer_ready():
        try:
            caps = newznab.fetch_caps(data["indexer_url"], data["indexer_api_key"])
            indexer_ok = True
            view["indexerTitle"] = caps.get("title") or ""
        except Exception as exc:
            indexer_error = str(exc)
    if usenet_config.sab_ready():
        try:
            ping = sabnzbd.ping(data["sabnzbd_url"], data["sabnzbd_api_key"])
            sab_ok = True
            sab_version = ping.get("version") or ""
            categories = ping.get("categories") or []
        except Exception as exc:
            sab_error = str(exc)
    return {
        **view,
        "indexerReachable": indexer_ok,
        "sabnzbdReachable": sab_ok,
        "indexerError": indexer_error,
        "sabnzbdError": sab_error,
        "sabnzbdVersion": sab_version,
        "categories": categories,
        "reachable": bool(indexer_ok and sab_ok),
    }
