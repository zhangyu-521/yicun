"""Shared helpers for Web Push tests: in-memory VAPID test keys only.

No key material here is real or persisted; every pytest run generates a fresh
throwaway P-256 pair. Never reuse these values in any deployment.
"""

from __future__ import annotations

import base64
from typing import Any

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid

from app.core.config import Settings
from app.services import notifications as notification_service


def generate_vapid_keypair() -> tuple[str, str, str]:
    """Return ``(raw_private_b64, public_b64, private_pem)`` for a fresh key."""
    vapid = Vapid()
    vapid.generate_keys()
    public_raw = vapid.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    private_raw = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
    public_b64 = base64.urlsafe_b64encode(public_raw).rstrip(b"=").decode("ascii")
    private_b64 = base64.urlsafe_b64encode(private_raw).rstrip(b"=").decode("ascii")
    return private_b64, public_b64, vapid.private_pem().decode("ascii")


TEST_VAPID_PRIVATE_KEY, TEST_VAPID_PUBLIC_KEY, TEST_VAPID_PRIVATE_PEM = (
    generate_vapid_keypair()
)
# A second, unrelated pair used to prove mismatched keys keep push disabled.
OTHER_VAPID_PRIVATE_KEY, OTHER_VAPID_PUBLIC_KEY, _OTHER_PEM = generate_vapid_keypair()


def make_push_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "web_push_enabled": True,
        "vapid_public_key": TEST_VAPID_PUBLIC_KEY,
        "vapid_private_key": TEST_VAPID_PRIVATE_KEY,
        "vapid_subject": "mailto:push-tests@example.com",
        "web_push_ttl_seconds": 3600,
        "web_push_timeout_seconds": 10.0,
        "web_push_max_subscriptions_per_user": 10,
        "web_push_include_content": True,
    }
    values.update(overrides)
    return Settings(**values)


def enable_push(monkeypatch: Any, **overrides: Any) -> Settings:
    """Patch the service's settings accessor with a deterministic config."""
    settings = make_push_settings(**overrides)
    monkeypatch.setattr(notification_service, "get_app_settings", lambda: settings)
    return settings
