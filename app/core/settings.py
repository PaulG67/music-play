import os
import secrets
import unicodedata
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()

APP_NAME = "Music Play"
APP_VERSION = "1.10.50"
SUBSONIC_API_VERSION = "1.16.1"

CONFIG_DIR = Path(os.getenv("CONFIG_DIR", "/config"))
CACHE_DIR = Path(os.getenv("CACHE_DIR", "/cache"))
LOG_DIR = Path(os.getenv("LOG_DIR", "/logs"))

# Optional extra file in the Unraid config share. Existing Docker env wins.
load_dotenv(CONFIG_DIR / ".env")


def clean_secret(value: str | None) -> str:
    """Normalize Unraid/env/browser secrets so visually equal values match."""
    text = (value or "").replace("\x00", "").replace("\xa0", " ")
    for mark in ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060"):
        text = text.replace(mark, "")
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        text = text[1:-1].strip()
    return unicodedata.normalize("NFC", text)


def _env(name: str, default: str = "") -> str:
    """Read an env var, treating blank Unraid fields as unset.

    Unraid always injects template variables, even when the password box is
    empty. `os.getenv("SUBSONIC_PASSWORD", "musicplay")` would then return ""
    instead of the default, and login would reject every non-empty password.
    """
    raw = os.getenv(name)
    cleaned = clean_secret(raw) if raw is not None else ""
    return cleaned if cleaned else default


def _bool(name: str, default: bool) -> bool:
    return _env(name, str(default)).lower() in ("1", "true", "yes", "on")


def _session_secret() -> str:
    """Stable across restarts so browser sessions survive a container update."""
    from_env = os.getenv("SESSION_SECRET", "").strip()
    if from_env:
        return from_env

    secret_file = CONFIG_DIR / "session.secret"
    if secret_file.exists():
        try:
            os.chmod(secret_file, 0o600)
        except OSError:
            pass
        return secret_file.read_text(encoding="utf-8").strip()

    generated = secrets.token_urlsafe(48)
    secret_file.write_text(generated, encoding="utf-8")
    try:
        os.chmod(secret_file, 0o600)
    except OSError:
        pass
    return generated


class Settings(BaseModel):
    app_name: str = APP_NAME
    app_version: str = APP_VERSION

    subsonic_user: str = _env("SUBSONIC_USER", "musicplay")
    subsonic_password: str = _env("SUBSONIC_PASSWORD", "musicplay")
    session_secret: str = ""

    server_url: str = os.getenv("SERVER_URL", "").rstrip("/")

    database_url: str = os.getenv("DATABASE_URL", f"sqlite:///{CONFIG_DIR / 'music-play.db'}")
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()

    ytm_language: str = os.getenv("YTM_LANGUAGE", "de")
    ytm_location: str = os.getenv("YTM_LOCATION", "CH")
    ytm_auth_file: str = os.getenv("YTM_AUTH_FILE", "")

    stream_mode: str = os.getenv("STREAM_MODE", "proxy").lower()
    cache_enabled: bool = _bool("CACHE_ENABLED", True)
    cache_max_gb: float = float(os.getenv("CACHE_MAX_GB", "10"))
    transcode_to_aac: bool = _bool("TRANSCODE_TO_AAC", True)

    ytdlp_player_clients: str = os.getenv("YTDLP_PLAYER_CLIENTS", "")
    ytdlp_cookie_file: str = os.getenv("YTDLP_COOKIE_FILE", "")

    # Lyrics translation: "none", "libretranslate" or "openai" (any
    # OpenAI-compatible endpoint, e.g. Ollama or LM Studio).
    translate_provider: str = os.getenv("TRANSLATE_PROVIDER", "none").lower()
    translate_url: str = os.getenv("TRANSLATE_URL", "").rstrip("/")
    translate_api_key: str = os.getenv("TRANSLATE_API_KEY", "")
    translate_model: str = os.getenv("TRANSLATE_MODEL", "gpt-4o-mini")
    translate_target: str = os.getenv("TRANSLATE_TARGET", "")

    return_youtube_dislike: bool = _bool("RETURN_YOUTUBE_DISLIKE", True)
    sponsorblock_enabled: bool = _bool("SPONSORBLOCK", True)

    navidrome_url: str = os.getenv("NAVIDROME_URL", "").rstrip("/")
    navidrome_user: str = _env("NAVIDROME_USER", "")
    navidrome_password: str = _env("NAVIDROME_PASSWORD", "")
    navidrome_music_dir: str = os.getenv("NAVIDROME_MUSIC_DIR", "/music")
    navidrome_music_host: str = _env("NAVIDROME_MUSIC_HOST", "/mnt/user/music")
    navidrome_import_folder: str = _env("NAVIDROME_IMPORT_FOLDER", "YouTube")

    mediasync_url: str = os.getenv("MEDIASYNC_URL", "").rstrip("/")
    mediasync_user: str = _env("MEDIASYNC_USER", "")
    mediasync_password: str = _env("MEDIASYNC_PASSWORD", "")
    musikat_url: str = os.getenv("MUSIKAT_URL", "").rstrip("/")
    usenet_indexer_url: str = os.getenv("USENET_INDEXER_URL", "").rstrip("/")
    usenet_indexer_api_key: str = _env("USENET_INDEXER_API_KEY", "")
    sabnzbd_url: str = os.getenv("SABNZBD_URL", "").rstrip("/")
    sabnzbd_api_key: str = _env("SABNZBD_API_KEY", "")
    sabnzbd_category: str = _env("SABNZBD_CATEGORY", "")
    usenet_download_dir: str = _env("USENET_DOWNLOAD_DIR", "/downloads")
    sabnzbd_complete_dir: str = _env("SABNZBD_COMPLETE_DIR", "/downloads")
    jellyfin_url: str = os.getenv("JELLYFIN_URL", "").rstrip("/")
    jellyfin_api_key: str = _env("JELLYFIN_API_KEY", "")
    jellyfin_user_id: str = _env("JELLYFIN_USER_ID", "")

    # OpenID Connect (Pocket ID, Authentik, Authelia, …)
    oidc_issuer: str = os.getenv("OIDC_ISSUER", "").rstrip("/")
    oidc_client_id: str = _env("OIDC_CLIENT_ID", "")
    oidc_client_secret: str = _env("OIDC_CLIENT_SECRET", "")
    oidc_redirect_uri: str = os.getenv("OIDC_REDIRECT_URI", "").rstrip("/")
    oidc_display_name: str = _env("OIDC_DISPLAY_NAME", "OIDC")
    oidc_auth_mode: str = os.getenv("OIDC_AUTH_MODE", "password")
    oidc_internal_networks: str = os.getenv(
        "OIDC_INTERNAL_NETWORKS",
        "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8,::1/128",
    )
    oidc_scopes: str = os.getenv("OIDC_SCOPES", "openid profile email")
    oidc_username_claim: str = os.getenv("OIDC_USERNAME_CLAIM", "preferred_username")

    metadata_ttl: int = int(os.getenv("METADATA_TTL", "3600"))
    stream_url_margin: int = int(os.getenv("STREAM_URL_MARGIN", "600"))

    @property
    def translate_language(self) -> str:
        return self.translate_target or self.ytm_language or "de"

    @property
    def translation_enabled(self) -> bool:
        return self.translate_provider in ("libretranslate", "openai") and bool(self.translate_url)

    @property
    def audio_cache_dir(self) -> Path:
        return CACHE_DIR / "audio"

    @property
    def cover_cache_dir(self) -> Path:
        return CACHE_DIR / "covers"


for _directory in (CONFIG_DIR, CACHE_DIR, LOG_DIR):
    _directory.mkdir(parents=True, exist_ok=True)

settings = Settings(
    session_secret=_session_secret(),
    subsonic_user=_env("SUBSONIC_USER", "musicplay"),
    subsonic_password=_env("SUBSONIC_PASSWORD", "musicplay"),
)

settings.audio_cache_dir.mkdir(parents=True, exist_ok=True)
settings.cover_cache_dir.mkdir(parents=True, exist_ok=True)
