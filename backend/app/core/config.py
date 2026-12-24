import base64
import importlib.util
import logging
import os
from functools import lru_cache
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "FastAPI Backend"
    mysql_host: str = "localhost"
    mysql_port: int = 3306
    mysql_user: str = "root"
    mysql_password: str = ""
    mysql_database: str = "fastapi_db"
    jwt_secret: str = "dev-only-change-me-1234567890abcd"
    seed_demo_data: bool = True
    # LLM provider selection: empty = rule provider unless a key is configured.
    llm_provider: str = ""
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_timeout_seconds: float = 30.0
    # Optional total chat deadline override (seconds); chat.py also falls back to
    # the CHAT_DEADLINE_SECONDS process env and its 75s default.
    chat_deadline_seconds: float | None = None
    # Optional Web Push. Disabled unless explicitly enabled with a complete VAPID
    # key pair; in-app notifications never depend on this channel.
    web_push_enabled: bool = False
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@example.com"
    web_push_ttl_seconds: int = Field(default=3600, ge=0, le=2_419_200)
    web_push_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    web_push_max_subscriptions_per_user: int = Field(default=10, ge=1, le=50)
    web_push_include_content: bool = True

    def mysql_url(self, include_database: bool = True) -> URL:
        return URL.create(
            "mysql+pymysql",
            username=self.mysql_user,
            password=self.mysql_password,
            host=self.mysql_host,
            port=self.mysql_port,
            database=self.mysql_database if include_database else None,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


_last_readiness_log: tuple[bool, str | None] | None = None


def _pywebpush_available() -> bool:
    try:
        return importlib.util.find_spec("pywebpush") is not None
    except (ImportError, ValueError):
        return False


def load_vapid(private_key: str) -> Any:
    """Load a VAPID private key from raw base64url, DER base64, PEM or a file.

    ``pywebpush`` accepts a ``Vapid`` instance directly, which lets us support
    single-line PEM values from env files in addition to the raw key format.
    """
    from py_vapid import Vapid  # type: ignore[import-not-found]

    key = (private_key or "").strip()
    if "BEGIN" in key:
        # Env files often carry a PEM key on one line with escaped newlines.
        key = key.replace("\\n", "\n")
        return Vapid.from_pem(key.encode("utf-8"))
    # Only existing files are treated as paths: Vapid.from_file() would silently
    # generate (and write) a new key when the path does not exist.
    if len(key) < 1024 and os.path.isfile(key):
        return Vapid.from_file(private_key_file=key)
    return Vapid.from_string(key)


def _vapid_public_raw(vapid: Any) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return vapid.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )


def _b64url_no_padding(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_vapid_public_key(value: str) -> bytes:
    key = value.strip()
    if "BEGIN PUBLIC KEY" in key:
        from cryptography.hazmat.primitives import serialization

        key = key.replace("\\n", "\n")
        loaded = serialization.load_pem_public_key(key.encode("utf-8"))
        return loaded.public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    padded = key + "=" * (-len(key) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _log_readiness_once(enabled: bool, reason: str | None) -> None:
    global _last_readiness_log
    state = (enabled, reason)
    if state == _last_readiness_log:
        return
    _last_readiness_log = state
    if enabled:
        logger.info("web push ready (VAPID key pair configured)")
    else:
        logger.info("web push disabled: %s", reason)


def web_push_readiness(settings: Settings) -> tuple[bool, str | None, str | None]:
    """Return ``(enabled, public_key, reason)`` without ever exposing secrets.

    ``enabled`` is true only when the operator opted in AND the VAPID key pair is
    complete, well-formed and matching, and ``pywebpush`` can be imported. The
    returned public key is the canonical unpadded base64url form the browser
    needs for ``pushManager.subscribe({applicationServerKey})``.
    """
    if not settings.web_push_enabled:
        return _readiness_result(False, None, "disabled")
    public_key = (settings.vapid_public_key or "").strip()
    private_key = (settings.vapid_private_key or "").strip()
    subject = (settings.vapid_subject or "").strip()
    if not public_key:
        return _readiness_result(False, None, "missing_public_key")
    if not private_key:
        return _readiness_result(False, None, "missing_private_key")
    if not (subject.startswith("mailto:") or subject.startswith("https://")):
        return _readiness_result(False, None, "invalid_subject")
    if not _pywebpush_available():
        return _readiness_result(False, None, "dependency_unavailable")
    try:
        vapid = load_vapid(private_key)
        derived = _vapid_public_raw(vapid)
        configured = _decode_vapid_public_key(public_key)
    except Exception:
        return _readiness_result(False, None, "invalid_keys")
    if derived != configured:
        return _readiness_result(False, None, "key_mismatch")
    return _readiness_result(True, _b64url_no_padding(derived), None)


def _readiness_result(
    enabled: bool, public_key: str | None, reason: str | None
) -> tuple[bool, str | None, str | None]:
    _log_readiness_once(enabled, reason)
    return enabled, public_key, reason
