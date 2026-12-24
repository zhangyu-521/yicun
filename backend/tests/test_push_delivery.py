"""Web Push delivery, payload, subscription and cancel/delivery race tests."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.core import config as app_config
from app.core.config import Settings, web_push_readiness
from app.core.errors import APIError
from app.db.session import Base
from app.models import chat as _chat  # noqa: F401
from app.models import notifications as _notifications  # noqa: F401
from app.models import records as _records  # noqa: F401
from app.models import user as _user  # noqa: F401
from app.models.notifications import Notification, UserPushSubscription
from app.models.user import User
from app.services import notifications as service
from push_helpers import (
    OTHER_VAPID_PUBLIC_KEY,
    TEST_VAPID_PRIVATE_KEY,
    TEST_VAPID_PRIVATE_PEM,
    TEST_VAPID_PUBLIC_KEY,
    enable_push,
    make_push_settings,
)

STAMP = datetime(2026, 12, 22, 12, 0, 0)
DUE_AT = datetime(2026, 12, 23, 13, 0, 0)  # 21:00 in Asia/Shanghai
DUE_NOW = datetime(2026, 12, 23, 13, 0, 1)


def _attach_sqlite_fk(engine) -> None:
    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


@pytest.fixture()
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _attach_sqlite_fk(engine)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    for uid in ("user-a", "user-b"):
        session.add(
            User(
                id=uid,
                username=uid,
                password_hash="pbkdf2_sha256$1$c2FsdA==$ZGlnZXN0",
                display_name=uid,
            )
        )
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def temp_dir():
    # Avoid pytest's tmp_path: under sandboxed runs tempfile.gettempdir() can
    # fall back to the repo cwd, which would leave untracked pytest-of-* folders.
    with tempfile.TemporaryDirectory(prefix="yicun-push-test-") as directory:
        yield Path(directory)


@pytest.fixture()
def file_sessions(temp_dir):
    """Two independent sessions on a file DB, to reproduce stale identity maps."""
    engine = create_engine(
        f"sqlite:///{(temp_dir / 'push-race.db').as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 10},
        poolclass=NullPool,
    )
    _attach_sqlite_fk(engine)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as setup:
        for uid in ("user-a", "user-b"):
            setup.add(
                User(
                    id=uid,
                    username=uid,
                    password_hash="pbkdf2_sha256$1$c2FsdA==$ZGlnZXN0",
                    display_name=uid,
                )
            )
        setup.commit()
    try:
        yield engine, factory
    finally:
        engine.dispose()


@pytest.fixture()
def push_enabled(monkeypatch) -> Settings:
    return enable_push(monkeypatch)


def _make_notification(
    db: Session,
    *,
    user_id: str = "user-a",
    title: str = "该记账了",
    body: str = "别忘了记账",
    status: str = "scheduled",
    deliver_at: datetime | None = None,
    payload: dict | None = None,
    **overrides,
) -> Notification:
    values = {
        "id": str(uuid4()),
        "user_id": user_id,
        "title": title,
        "body": body,
        "payload": payload if payload is not None else {},
        "deliver_at": deliver_at or DUE_AT,
        "timezone": "Asia/Shanghai",
        "status": status,
        "source_message_id": None,
        "dedupe_key": str(uuid4()),
        "version": 1,
        "attempt_count": 0,
        "channel_results": {},
        "created_at": STAMP,
        "updated_at": STAMP,
        "sent_at": STAMP if status in {"sent", "read"} else None,
        "read_at": STAMP if status == "read" else None,
        "cancelled_at": STAMP if status == "cancelled" else None,
        "failed_at": STAMP if status == "failed" else None,
    }
    values.update(overrides)
    notification = Notification(**values)
    db.add(notification)
    db.commit()
    return notification


def _make_subscription(
    db: Session,
    *,
    user_id: str = "user-a",
    endpoint: str | None = None,
    p256dh: str = "p256dh-key-material",
    auth: str = "auth-secret-material",
    expires_at: datetime | None = None,
    is_active: bool = True,
    created_at: datetime = STAMP,
) -> UserPushSubscription:
    endpoint = endpoint or f"https://push.example.test/sub/{uuid4()}"
    row = UserPushSubscription(
        id=str(uuid4()),
        user_id=user_id,
        endpoint=endpoint,
        endpoint_hash=hashlib.sha256(endpoint.encode("utf-8")).hexdigest(),
        p256dh_key=p256dh,
        auth_secret=auth,
        expires_at=expires_at,
        is_active=is_active,
        created_at=created_at,
        updated_at=created_at,
    )
    db.add(row)
    db.commit()
    return row


def _enable_quiet_hours(db: Session, user_id: str, start: str, end: str) -> None:
    setting = service.get_settings(db, user_id)
    setting.quiet_hours_enabled = True
    setting.quiet_hours_start = start
    setting.quiet_hours_end = end
    db.commit()


def _push_url(notification_id: str) -> str:
    return f"/?notificationId={notification_id}"


# ---------------------------------------------------------------------------
# Configuration / VAPID readiness
# ---------------------------------------------------------------------------


def test_web_push_readiness_requires_complete_matching_config(monkeypatch):
    assert web_push_readiness(make_push_settings(web_push_enabled=False)) == (
        False,
        None,
        "disabled",
    )
    assert web_push_readiness(make_push_settings(vapid_public_key="")) == (
        False,
        None,
        "missing_public_key",
    )
    assert web_push_readiness(make_push_settings(vapid_private_key="")) == (
        False,
        None,
        "missing_private_key",
    )
    assert web_push_readiness(
        make_push_settings(vapid_subject="admin@example.com")
    ) == (False, None, "invalid_subject")
    assert web_push_readiness(
        make_push_settings(vapid_private_key="not-a-vapid-key")
    ) == (False, None, "invalid_keys")
    assert web_push_readiness(
        make_push_settings(vapid_public_key=OTHER_VAPID_PUBLIC_KEY)
    ) == (False, None, "key_mismatch")

    enabled, public_key, reason = web_push_readiness(make_push_settings())
    assert (enabled, reason) == (True, None)
    assert public_key == TEST_VAPID_PUBLIC_KEY

    # Padding is tolerated and normalized to the browser's unpadded base64url.
    padded = TEST_VAPID_PUBLIC_KEY + "=" * (-len(TEST_VAPID_PUBLIC_KEY) % 4)
    assert web_push_readiness(make_push_settings(vapid_public_key=padded)) == (
        True,
        TEST_VAPID_PUBLIC_KEY,
        None,
    )

    # Without the optional encoder dependency push must not advertise itself.
    monkeypatch.setattr(app_config, "_pywebpush_available", lambda: False)
    assert web_push_readiness(make_push_settings()) == (
        False,
        None,
        "dependency_unavailable",
    )


def test_vapid_pem_and_escaped_pem_private_keys_are_supported(temp_dir):
    pem = make_push_settings(vapid_private_key=TEST_VAPID_PRIVATE_PEM)
    assert web_push_readiness(pem) == (True, TEST_VAPID_PUBLIC_KEY, None)
    single_line = TEST_VAPID_PRIVATE_PEM.replace("\n", "\\n")
    escaped = make_push_settings(vapid_private_key=single_line)
    assert web_push_readiness(escaped) == (True, TEST_VAPID_PUBLIC_KEY, None)

    key_file = temp_dir / "vapid_private.pem"
    key_file.write_text(TEST_VAPID_PRIVATE_PEM, encoding="utf-8")
    from_file = make_push_settings(vapid_private_key=str(key_file))
    assert web_push_readiness(from_file) == (True, TEST_VAPID_PUBLIC_KEY, None)

    # A missing path must be rejected, never silently turned into a new key file.
    missing_path = temp_dir / "does-not-exist.pem"
    missing = make_push_settings(vapid_private_key=str(missing_path))
    assert web_push_readiness(missing) == (False, None, "invalid_keys")
    assert not missing_path.exists()


def test_push_health_status_is_safe_and_logs_state_without_secrets(
    push_enabled, caplog, monkeypatch
):
    assert service.push_health_status() == {"enabled": True, "reason": None}
    mismatch = make_push_settings(vapid_public_key=OTHER_VAPID_PUBLIC_KEY)
    status = service.push_health_status(mismatch)
    assert status == {"enabled": False, "reason": "key_mismatch"}
    serialized = json.dumps(status)
    assert TEST_VAPID_PRIVATE_KEY not in serialized
    assert TEST_VAPID_PUBLIC_KEY not in serialized

    monkeypatch.setattr(app_config, "_last_readiness_log", None)
    with caplog.at_level(logging.INFO, logger="app.core.config"):
        service.push_health_status(mismatch)
        service.push_health_status()
    text = "\n".join(record.message for record in caplog.records)
    assert "web push disabled: key_mismatch" in text
    assert "web push ready" in text
    assert TEST_VAPID_PRIVATE_KEY not in text


def test_web_push_settings_are_loadable_from_dotenv(temp_dir, monkeypatch):
    for name in (
        "WEB_PUSH_ENABLED",
        "VAPID_PUBLIC_KEY",
        "VAPID_PRIVATE_KEY",
        "VAPID_SUBJECT",
    ):
        monkeypatch.delenv(name, raising=False)
    env_file = temp_dir / "push.env"
    env_file.write_text(
        "\n".join(
            [
                "WEB_PUSH_ENABLED=true",
                f"VAPID_PUBLIC_KEY={TEST_VAPID_PUBLIC_KEY}",
                f"VAPID_PRIVATE_KEY={TEST_VAPID_PRIVATE_KEY}",
                "VAPID_SUBJECT=mailto:dotenv-tests@example.com",
                "WEB_PUSH_TTL_SECONDS=900",
                "WEB_PUSH_TIMEOUT_SECONDS=4",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    settings = Settings(_env_file=env_file)
    assert settings.web_push_enabled is True
    assert settings.web_push_ttl_seconds == 900
    assert settings.web_push_timeout_seconds == 4
    assert web_push_readiness(settings) == (True, TEST_VAPID_PUBLIC_KEY, None)


# ---------------------------------------------------------------------------
# Payload privacy and size limits
# ---------------------------------------------------------------------------


def test_subscription_payload_is_truncated_and_contains_only_safe_fields(
    db: Session, push_enabled
):
    secret_body = "内" * 1000 + "\n\nUNIQUE_BODY_SECRET_MARKER"
    notification = _make_notification(
        db,
        title="标" * 200,
        body=secret_body,
        payload={
            "blocks": [
                {"type": "reminder_card", "props": {"body": "BLOCK_SECRET_MARKER"}}
            ],
            "sourceMessageId": "SOURCE_SECRET_MARKER",
        },
        source_message_id=None,
    )
    payload = service.subscription_payload(notification)
    serialized = json.dumps(payload, ensure_ascii=False)

    assert set(payload) == {"title", "body", "url", "tag", "notificationId", "data"}
    assert set(payload["data"]) == {"notificationId", "url"}
    assert payload["notificationId"] == notification.id
    assert payload["data"] == {
        "notificationId": notification.id,
        "url": _push_url(notification.id),
    }
    assert payload["url"] == _push_url(notification.id)
    assert payload["tag"] == f"yicun-notification-{notification.id}"

    assert payload["title"] == "标" * 79 + "…"
    assert len(payload["title"]) == service.PUSH_TITLE_MAX_CHARS == 80
    assert len(payload["title"].encode("utf-8")) == service.PUSH_TITLE_MAX_BYTES == 240
    assert payload["body"] == "内" * 159 + "…"
    assert len(payload["body"]) == service.PUSH_BODY_MAX_CHARS == 160
    assert len(payload["body"].encode("utf-8")) == service.PUSH_BODY_MAX_BYTES == 480
    assert "\n" not in serialized
    for forbidden in (
        "BLOCK_SECRET_MARKER",
        "SOURCE_SECRET_MARKER",
        "UNIQUE_BODY_SECRET_MARKER",
        "blocks",
        "sourceMessageId",
        "endpoint",
        "p256dh",
        "auth",
        "vapid",
    ):
        assert forbidden not in serialized
    assert len(serialized.encode("utf-8")) <= service.MAX_PUSH_PAYLOAD_BYTES
    assert len(serialized.encode("utf-8")) < 4096
def test_subscription_payload_respects_utf8_byte_caps_for_emoji(db: Session, push_enabled):
    notification = _make_notification(db, title="😀" * 80, body="😀" * 200)
    payload = service.subscription_payload(notification)
    title, body = payload["title"], payload["body"]
    assert title.endswith("…") and len(title) <= 80
    assert len(title.encode("utf-8")) <= 240
    assert body.endswith("…") and len(body) <= 160
    assert len(body.encode("utf-8")) <= 480
    serialized = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    assert len(serialized) <= 3072 and len(serialized) < 4096


def test_subscription_payload_collapses_whitespace_and_uses_fallbacks(
    db: Session, push_enabled
):
    notification = _make_notification(db, title="  标题\n第一行  ", body=" 第一行\n\n第二行\t结尾  ")
    payload = service.subscription_payload(notification)
    assert payload["title"] == "标题 第一行"
    assert payload["body"] == "第一行 第二行 结尾"

    empty = _make_notification(db, title="提醒", body="")
    assert service.subscription_payload(empty)["body"] == service.PUSH_FALLBACK_BODY


def test_subscription_payload_can_hide_content_but_keeps_routing(
    db: Session, monkeypatch
):
    enable_push(monkeypatch, web_push_include_content=False)
    notification = _make_notification(
        db, title="银行密码提醒", body="完整私密内容 PRIVATE_BODY_MARKER"
    )
    payload = service.subscription_payload(notification)
    serialized = json.dumps(payload, ensure_ascii=False)
    assert payload["title"] == service.PUSH_HIDDEN_TITLE
    assert payload["body"] == service.PUSH_HIDDEN_BODY
    assert "PRIVATE_BODY_MARKER" not in serialized
    assert "银行密码" not in serialized
    assert payload["notificationId"] == notification.id
    assert payload["url"] == _push_url(notification.id)
    assert payload["tag"] == f"yicun-notification-{notification.id}"


# ---------------------------------------------------------------------------
# _send_web_push: Settings, TTL/timeout, failure classification
# ---------------------------------------------------------------------------


def test_send_web_push_uses_settings_for_vapid_ttl_timeout_and_payload(
    db: Session, monkeypatch
):
    enable_push(
        monkeypatch,
        web_push_ttl_seconds=1800,
        web_push_timeout_seconds=3.5,
        vapid_subject="mailto:ops@example.com",
    )
    import pywebpush

    captured: dict = {}

    def fake_webpush(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(status_code=201)

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    subscription = _make_subscription(db)
    notification = _make_notification(db, title="提醒标题", body="提醒正文")
    payload = service.subscription_payload(notification)

    ok, detail = service._send_web_push(subscription, payload)
    assert (ok, detail) == (True, "delivered")
    assert captured["ttl"] == 1800
    assert captured["timeout"] == 3.5
    assert captured["vapid_claims"] == {"sub": "mailto:ops@example.com"}
    # A parsed Vapid key object (not a raw string) is handed to pywebpush.
    assert not isinstance(captured["vapid_private_key"], str)
    assert captured["subscription_info"] == {
        "endpoint": subscription.endpoint,
        "keys": {
            "p256dh": subscription.p256dh_key,
            "auth": subscription.auth_secret,
        },
    }
    assert json.loads(captured["data"]) == payload
    assert "push.example.test" not in detail and "p256dh" not in detail


def test_send_web_push_reads_settings_not_process_environment(db: Session, monkeypatch):
    # Valid VAPID values in os.environ must not enable push when Settings says no.
    monkeypatch.setenv("WEB_PUSH_ENABLED", "true")
    monkeypatch.setenv("VAPID_PUBLIC_KEY", TEST_VAPID_PUBLIC_KEY)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", TEST_VAPID_PRIVATE_KEY)
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:env@example.com")
    enable_push(monkeypatch, web_push_enabled=False)
    import pywebpush

    def _should_not_send(**_kwargs):
        raise AssertionError("webpush must not be called when Settings disables it")

    monkeypatch.setattr(pywebpush, "webpush", _should_not_send)
    subscription = _make_subscription(db)
    assert service._send_web_push(subscription, {"title": "t", "body": "b"}) == (
        False,
        "disabled",
    )


class FakeWebPushError(Exception):
    def __init__(self, status_code: int | None = None, message: str = "push failed"):
        super().__init__(message)
        self.status_code = status_code


@pytest.mark.parametrize(
    ("status", "expected_detail", "expected_active"),
    [
        (404, "subscription_gone", False),
        (410, "subscription_gone", False),
        (401, "push_unauthorized", True),
        (403, "push_forbidden", True),
        (429, "push_rate_limited", True),
        (500, "push_server_error:500", True),
        (503, "push_server_error:503", True),
        (400, "push_http_error:400", True),
        (None, "push_failed:FakeWebPushError", True),
    ],
)
def test_send_web_push_only_deactivates_on_404_or_410(
    db: Session,
    push_enabled,
    monkeypatch,
    status,
    expected_detail,
    expected_active,
):
    import pywebpush

    def boom(**_kwargs):
        raise FakeWebPushError(status)

    monkeypatch.setattr(pywebpush, "webpush", boom)
    subscription = _make_subscription(db)
    ok, detail = service._send_web_push(subscription, {"title": "t", "body": "b"})
    assert (ok, detail) == (False, expected_detail)
    assert subscription.is_active is expected_active
    assert "push.example.test" not in detail
    assert "p256dh" not in detail


def test_send_web_push_handles_real_webpush_exception_and_hides_response_text(
    db: Session, push_enabled, monkeypatch
):
    import pywebpush
    from pywebpush import WebPushException

    class FakeResponse:
        status_code = 410
        text = "LEAKY response body endpoint https://push.example.test/sub/secret"

    def boom(**_kwargs):
        raise WebPushException("gone", response=FakeResponse())

    monkeypatch.setattr(pywebpush, "webpush", boom)
    subscription = _make_subscription(db)
    ok, detail = service._send_web_push(subscription, {"title": "t", "body": "b"})
    assert (ok, detail) == (False, "subscription_gone")
    assert subscription.is_active is False
    assert "LEAKY" not in detail and "secret" not in detail


def test_send_web_push_never_leaks_exception_message_or_endpoint(
    db: Session, push_enabled, monkeypatch
):
    import pywebpush

    subscription = _make_subscription(db)

    def boom(**_kwargs):
        raise RuntimeError(
            f"endpoint={subscription.endpoint} p256dh={subscription.p256dh_key}"
        )

    monkeypatch.setattr(pywebpush, "webpush", boom)
    ok, detail = service._send_web_push(subscription, {"title": "t", "body": "b"})
    assert (ok, detail) == (False, "push_failed:RuntimeError")
    assert subscription.is_active is True
    assert "push.example.test" not in detail and "p256dh" not in detail


def test_send_web_push_rejects_oversized_payload_without_calling_push_service(
    db: Session, push_enabled, monkeypatch
):
    import pywebpush

    calls: list = []
    monkeypatch.setattr(pywebpush, "webpush", lambda **kwargs: calls.append(kwargs))
    subscription = _make_subscription(db)
    ok, detail = service._send_web_push(subscription, {"title": "t", "body": "x" * 4000})
    assert (ok, detail) == (False, "push_payload_too_large")
    assert calls == []


def test_real_pywebpush_encrypts_signs_and_classifies_http_status(
    db: Session, push_enabled, monkeypatch
):
    """Exercise the real pywebpush 2.5.0 code path, intercepting only HTTP."""
    import os

    import pywebpush
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    public_raw = private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    p256dh = base64.urlsafe_b64encode(public_raw).rstrip(b"=").decode("ascii")
    auth = base64.urlsafe_b64encode(os.urandom(16)).rstrip(b"=").decode("ascii")
    notification = _make_notification(db, title="真实推送", body="正文内容")
    payload = service.subscription_payload(notification)

    captured: dict = {}

    def fake_post(url, timeout=None, **kwargs):
        captured.update(url=url, timeout=timeout, **kwargs)
        return SimpleNamespace(status_code=201, text="", reason="Created", headers={})

    monkeypatch.setattr(pywebpush.requests, "post", fake_post)
    accepted = _make_subscription(
        db, endpoint="https://push.example.test/send/accepted", p256dh=p256dh, auth=auth
    )
    assert service._send_web_push(accepted, payload) == (True, "delivered")
    assert captured["url"] == accepted.endpoint
    assert captured["timeout"] == 10.0
    assert captured["headers"]["TTL"] == "3600"
    assert captured["headers"]["Content-Encoding"] == "aes128gcm"
    assert "Authorization" in captured["headers"]
    # Encrypted body is larger than the plaintext JSON and is not the raw JSON.
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(captured["data"]) > len(plain)
    assert "真实推送".encode("utf-8") not in captured["data"]

    # A real HTTP 410 from pywebpush's exception path deactivates only that row.
    def fake_post_410(url, timeout=None, **kwargs):
        return SimpleNamespace(
            status_code=410, text="Gone secret body", reason="Gone", headers={}
        )

    monkeypatch.setattr(pywebpush.requests, "post", fake_post_410)
    gone = _make_subscription(
        db, endpoint="https://push.example.test/send/gone", p256dh=p256dh, auth=auth
    )
    assert service._send_web_push(gone, payload) == (False, "subscription_gone")
    assert gone.is_active is False

    def fake_post_403(url, timeout=None, **kwargs):
        return SimpleNamespace(
            status_code=403, text="Forbidden secret body", reason="Forbidden", headers={}
        )

    monkeypatch.setattr(pywebpush.requests, "post", fake_post_403)
    forbidden = _make_subscription(
        db,
        endpoint="https://push.example.test/send/forbidden",
        p256dh=p256dh,
        auth=auth,
    )
    assert service._send_web_push(forbidden, payload) == (False, "push_forbidden")
    assert forbidden.is_active is True

    def fake_post_500(url, timeout=None, **kwargs):
        return SimpleNamespace(
            status_code=500,
            text="Internal secret body",
            reason="Server Error",
            headers={},
        )

    monkeypatch.setattr(pywebpush.requests, "post", fake_post_500)
    broken = _make_subscription(
        db, endpoint="https://push.example.test/send/broken", p256dh=p256dh, auth=auth
    )
    assert service._send_web_push(broken, payload) == (False, "push_server_error:500")
    assert broken.is_active is True


# ---------------------------------------------------------------------------
# Delivery fan-out / channel bookkeeping
# ---------------------------------------------------------------------------


def test_delivery_fans_out_to_every_active_device_and_records_results(
    db: Session, push_enabled
):
    first = _make_subscription(db, endpoint="https://push.example.test/sub/first")
    gone = _make_subscription(db, endpoint="https://push.example.test/sub/gone")
    crash = _make_subscription(db, endpoint="https://push.example.test/sub/crash")
    forbidden = _make_subscription(db, endpoint="https://push.example.test/sub/forbidden")
    expired = _make_subscription(
        db,
        endpoint="https://push.example.test/sub/expired",
        expires_at=DUE_NOW - timedelta(seconds=1),
    )
    inactive = _make_subscription(
        db, endpoint="https://push.example.test/sub/inactive", is_active=False
    )
    other_user = _make_subscription(
        db, user_id="user-b", endpoint="https://push.example.test/sub/other-user"
    )
    others = {expired.id, inactive.id, other_user.id}
    notification = _make_notification(db)

    calls: list[tuple[str, dict]] = []

    def sender(subscription, payload):
        calls.append((subscription.id, payload))
        if subscription.id == first.id:
            return True, "delivered"
        if subscription.id == gone.id:
            subscription.is_active = False
            return False, "subscription_gone"
        if subscription.id == crash.id:
            raise RuntimeError("sender exploded")
        return False, "push_forbidden"

    summary = service.run_worker_once(db, now=DUE_NOW, push_sender=sender)
    assert summary["claimed"] == 1 and summary["sent"] == 1
    assert {call[0] for call in calls} == {first.id, gone.id, crash.id, forbidden.id}
    assert calls[0][1] is calls[-1][1]  # one payload built per notification
    assert len(calls) == 4 and not (others & {call[0] for call in calls})

    db.expire_all()
    notification = db.get(Notification, notification.id)
    assert notification.status == "sent"
    assert notification.sent_at == DUE_NOW
    assert notification.version == 2
    assert notification.attempt_count == 1
    assert notification.last_error is None
    assert notification.channel_results["in_app"]["status"] == "delivered"
    web_push = notification.channel_results["web_push"]
    assert web_push["status"] == "partial"
    assert web_push["attempted"] == 4 and web_push["delivered"] == 1
    assert web_push["detail"] == "delivered_1_of_4"
    by_id = {item["subscriptionId"]: item for item in web_push["results"]}
    assert by_id[first.id] == {"subscriptionId": first.id, "ok": True, "detail": "delivered"}
    assert by_id[gone.id]["ok"] is False and by_id[gone.id]["detail"] == "subscription_gone"
    assert by_id[crash.id]["detail"] == "push_failed:RuntimeError"
    assert by_id[forbidden.id]["detail"] == "push_forbidden"

    persisted = json.dumps(notification.channel_results, ensure_ascii=False)
    for forbidden_text in (
        "push.example.test",
        "p256dh-key-material",
        "auth-secret-material",
        "/first",
        "/gone",
    ):
        assert forbidden_text not in persisted

    assert db.get(UserPushSubscription, first.id).is_active is True
    assert db.get(UserPushSubscription, gone.id).is_active is False
    assert db.get(UserPushSubscription, crash.id).is_active is True
    assert db.get(UserPushSubscription, forbidden.id).is_active is True
    assert db.get(UserPushSubscription, expired.id).is_active is True
    assert db.get(UserPushSubscription, inactive.id).is_active is False
    assert db.get(UserPushSubscription, other_user.id).is_active is True

    # The notification was marked sent: a second worker pass sends nothing.
    second = service.run_worker_once(db, now=DUE_NOW, push_sender=sender)
    assert second["claimed"] == 0 and len(calls) == 4


def test_delivery_all_push_failures_still_send_in_app_and_record_error(
    db: Session, push_enabled
):
    first = _make_subscription(db, endpoint="https://push.example.test/sub/one")
    second = _make_subscription(db, endpoint="https://push.example.test/sub/two")
    notification = _make_notification(db)
    calls: list[str] = []

    def sender(subscription, _payload):
        calls.append(subscription.id)
        return False, "push_forbidden"

    summary = service.run_worker_once(db, now=DUE_NOW, push_sender=sender)
    assert summary["sent"] == 1
    db.expire_all()
    row = db.get(Notification, notification.id)
    assert row.status == "sent" and row.sent_at == DUE_NOW
    assert row.channel_results["in_app"]["status"] == "delivered"
    web_push = row.channel_results["web_push"]
    assert web_push["status"] == "failed"
    assert web_push["attempted"] == 2 and web_push["delivered"] == 0
    assert web_push["detail"] == "push_forbidden"
    assert row.last_error == "push_forbidden"
    assert set(calls) == {first.id, second.id}
    # A 403-style failure is not a reason to deactivate subscriptions.
    assert db.get(UserPushSubscription, first.id).is_active is True
    assert db.get(UserPushSubscription, second.id).is_active is True
    assert "push.example.test" not in json.dumps(row.channel_results, ensure_ascii=False)


def test_delivery_real_sender_only_deactivates_the_410_endpoint(
    db: Session, monkeypatch
):
    enable_push(monkeypatch)
    gone = _make_subscription(db, endpoint="https://push.example.test/sub/gone")
    forbidden = _make_subscription(db, endpoint="https://push.example.test/sub/forbidden")
    notification = _make_notification(db)
    import pywebpush

    calls: list[str] = []

    def fake_webpush(**kwargs):
        endpoint = kwargs["subscription_info"]["endpoint"]
        calls.append(endpoint)
        if endpoint.endswith("/gone"):
            raise FakeWebPushError(410)
        raise FakeWebPushError(403)

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    summary = service.run_worker_once(db, now=DUE_NOW)
    assert summary["sent"] == 1
    assert set(calls) == {gone.endpoint, forbidden.endpoint}
    db.expire_all()
    assert db.get(UserPushSubscription, gone.id).is_active is False
    assert db.get(UserPushSubscription, forbidden.id).is_active is True
    row = db.get(Notification, notification.id)
    by_id = {
        item["subscriptionId"]: item for item in row.channel_results["web_push"]["results"]
    }
    assert by_id[gone.id]["detail"] == "subscription_gone"
    assert by_id[forbidden.id]["detail"] == "push_forbidden"
    # No device accepted the push, so the channel is failed; only the 410 device
    # was deactivated, the 403 one stays active for a later retry.
    assert row.channel_results["web_push"]["status"] == "failed"
    assert row.last_error in {"subscription_gone", "push_forbidden"}


def test_delivery_skips_push_when_disabled_or_unconfigured_but_sends_in_app(
    db: Session, monkeypatch
):
    subscription = _make_subscription(db)
    calls: list = []

    def sender(_subscription, _payload):
        calls.append(1)
        return True, "delivered"

    monkeypatch.setattr(
        service, "get_app_settings", lambda: make_push_settings(web_push_enabled=False)
    )
    first = _make_notification(db)
    summary = service.run_worker_once(db, now=DUE_NOW, push_sender=sender)
    assert summary["sent"] == 1
    assert calls == []
    row = db.get(Notification, first.id)
    assert row.channel_results["web_push"] == {"status": "skipped", "detail": "disabled"}
    assert row.last_error is None
    assert row.status == "sent"
    assert db.get(UserPushSubscription, subscription.id).is_active is True

    # Misconfigured/mismatched VAPID is reported as skipped too, never as sent.
    monkeypatch.setattr(
        service,
        "get_app_settings",
        lambda: make_push_settings(vapid_public_key=OTHER_VAPID_PUBLIC_KEY),
    )
    second = _make_notification(db)
    summary = service.run_worker_once(db, now=DUE_NOW, push_sender=sender)
    assert summary["sent"] == 1
    assert calls == []
    row = db.get(Notification, second.id)
    assert row.channel_results["web_push"] == {
        "status": "skipped",
        "detail": "key_mismatch",
    }


def test_delivery_with_enabled_push_but_no_subscriptions_is_skipped(
    db: Session, push_enabled
):
    notification = _make_notification(db)
    summary = service.run_worker_once(db, now=DUE_NOW)
    assert summary["sent"] == 1
    row = db.get(Notification, notification.id)
    assert row.channel_results["web_push"] == {
        "status": "skipped",
        "detail": "no_subscription",
    }
    assert row.last_error is None


def test_delivery_checks_dnd_before_any_push(db: Session, push_enabled):
    _enable_quiet_hours(db, "user-a", "20:00", "23:00")
    # 12:00 UTC = 20:00 Asia/Shanghai, inside the quiet window.
    notification = _make_notification(db, deliver_at=datetime(2026, 12, 23, 12, 0, 0))
    _make_subscription(db)
    calls: list = []

    def sender(_subscription, _payload):
        calls.append(1)
        return True, "delivered"

    due_now = datetime(2026, 12, 23, 12, 0, 5)
    summary = service.run_worker_once(db, now=due_now, push_sender=sender)
    assert summary["claimed"] == 1 and summary["deferred"] == 1
    assert calls == []
    row = db.get(Notification, notification.id)
    assert row.status == "scheduled"
    assert row.sent_at is None
    assert row.next_attempt_at == datetime(2026, 12, 23, 15, 0, 0)  # 23:00 local


def test_delivery_checks_notifications_disabled_before_any_push(db: Session, push_enabled):
    setting = service.get_settings(db, "user-a")
    setting.notifications_enabled = False
    db.commit()
    notification = _make_notification(db)
    _make_subscription(db)
    calls: list = []

    def sender(_subscription, _payload):
        calls.append(1)
        return True, "delivered"

    summary = service.run_worker_once(db, now=DUE_NOW, push_sender=sender)
    assert summary["cancelled"] == 1
    assert calls == []
    row = db.get(Notification, notification.id)
    assert row.status == "cancelled"
    assert row.payload["systemCancelledReason"] == "notifications_disabled"


def test_attempt_budget_allows_last_attempt_and_fails_over_budget(db: Session, push_enabled):
    last_attempt = _make_notification(db, attempt_count=4)
    summary = service.run_worker_once(db, now=DUE_NOW)
    assert summary["sent"] == 1
    db.expire_all()
    assert db.get(Notification, last_attempt.id).attempt_count == 5

    exhausted = _make_notification(db, attempt_count=5)
    second = service.run_worker_once(db, now=DUE_NOW)
    assert second["claimed"] == 0
    assert db.get(Notification, exhausted.id).status == "scheduled"

    # Defensive branch: a row handed to delivery already over its budget fails
    # without sending anything or turning into `sent`.
    over = _make_notification(db, attempt_count=6)
    outcome = service.deliver_claimed_notification(db, over, now=DUE_NOW)
    db.commit()
    assert outcome == "failed"
    row = db.get(Notification, over.id)
    assert row.status == "failed"
    assert row.failed_at == DUE_NOW
    assert row.last_error == "max_attempts_exceeded"
    assert row.sent_at is None
    assert row.version == 2


# ---------------------------------------------------------------------------
# Cancel / edit vs. delivery races
# ---------------------------------------------------------------------------


def test_cancelled_after_claim_is_not_pushed_or_overwritten(file_sessions, monkeypatch):
    enable_push(monkeypatch)
    _engine, factory = file_sessions
    with factory() as s1:
        service.get_settings(s1, "user-a")
        s1.commit()
        subscription = _make_subscription(s1)
        notification = _make_notification(s1)
        claimed = service.claim_due_notifications(s1, now=DUE_NOW)
        assert [row.id for row in claimed] == [notification.id]
        # s1's identity map now holds the claimed row (status=scheduled, version=1).

        with factory() as s2:
            cancelled = service.cancel_notification(
                s2, "user-a", notification.id, now=DUE_NOW
            )
            s2.commit()
            assert cancelled.status == "cancelled" and cancelled.version == 2

        pushed: list[str] = []

        def sender(sub, _payload):
            pushed.append(sub.id)
            return True, "delivered"

        outcome = service.deliver_claimed_notification(
            s1, claimed[0], now=DUE_NOW, push_sender=sender
        )
        s1.commit()
        assert outcome == "cancelled"
        assert pushed == []
        # The stale object must have been refreshed, not trusted from the identity map.
        assert claimed[0].status == "cancelled"
        assert claimed[0].sent_at is None

        with factory() as check:
            fresh = check.get(Notification, notification.id)
            assert fresh.status == "cancelled"
            assert fresh.version == 2
            assert fresh.sent_at is None
            assert fresh.attempt_count == 1
            assert "in_app" not in (fresh.channel_results or {})
            assert fresh.cancelled_at == DUE_NOW
            assert check.get(UserPushSubscription, subscription.id).is_active is True


def test_edit_after_claim_invalidates_stale_delivery_and_reschedules(
    file_sessions, monkeypatch
):
    enable_push(monkeypatch)
    _engine, factory = file_sessions
    with factory() as s1:
        service.get_settings(s1, "user-a")
        s1.commit()
        _make_subscription(s1)
        notification = _make_notification(s1)
        claimed = service.claim_due_notifications(s1, now=DUE_NOW)
        assert len(claimed) == 1 and claimed[0].version == 1

        with factory() as s2:
            updated, deferred = service.update_notification(
                s2,
                "user-a",
                notification.id,
                changes={"title": "改过的标题"},
                expected_version=1,
                now=STAMP,
            )
            s2.commit()
            assert updated.version == 2 and deferred is False

        first_payloads: list[dict] = []

        def first_sender(_sub, payload):
            first_payloads.append(payload)
            return True, "delivered"

        outcome = service.deliver_claimed_notification(
            s1, claimed[0], now=DUE_NOW, push_sender=first_sender
        )
        s1.commit()
        assert outcome == "cancelled"
        assert first_payloads == []
        with factory() as check:
            fresh = check.get(Notification, notification.id)
            assert fresh.status == "scheduled"
            assert fresh.title == "改过的标题"
            assert fresh.version == 2
            assert fresh.sent_at is None
            assert fresh.claimed_at is None
            assert fresh.attempt_count == 1

        # The edited reminder remains deliverable; the next cycle sends the new title.
        second_payloads: list[dict] = []

        def second_sender(_sub, payload):
            second_payloads.append(payload)
            return True, "delivered"

        summary = service.run_worker_once(s1, now=DUE_NOW, push_sender=second_sender)
        s1.commit()
        assert summary["sent"] == 1
        assert len(second_payloads) == 1
        assert second_payloads[0]["title"] == "改过的标题"
        assert second_payloads[0]["notificationId"] == notification.id
        with factory() as check:
            fresh = check.get(Notification, notification.id)
            assert fresh.status == "sent" and fresh.version == 3
            assert fresh.attempt_count == 2


def test_deliver_cancel_and_edit_request_row_level_locks(db: Session, push_enabled, monkeypatch):
    seen: list = []
    original_scalar = db.scalar

    def spy(statement, *args, **kwargs):
        seen.append(getattr(statement, "_for_update_arg", None))
        return original_scalar(statement, *args, **kwargs)

    monkeypatch.setattr(db, "scalar", spy)

    due = _make_notification(db)
    claimed = service.claim_due_notifications(db, now=DUE_NOW)
    assert len(claimed) == 1
    seen.clear()
    service.deliver_claimed_notification(db, claimed[0], now=DUE_NOW)
    db.commit()
    assert any(arg is not None for arg in seen), "delivery must re-read the row FOR UPDATE"
    assert db.get(Notification, due.id).status == "sent"

    cancellable = _make_notification(db)
    seen.clear()
    service.cancel_notification(db, "user-a", cancellable.id, now=DUE_NOW)
    db.commit()
    assert any(arg is not None for arg in seen), "cancel must lock the notification row"

    editable = _make_notification(db)
    seen.clear()
    service.update_notification(
        db,
        "user-a",
        editable.id,
        changes={"title": "新标题"},
        expected_version=1,
        now=STAMP,
    )
    db.commit()
    assert any(arg is not None for arg in seen), "edit must lock the notification row"


# ---------------------------------------------------------------------------
# Subscription registration rules (service layer)
# ---------------------------------------------------------------------------


def test_register_push_subscription_requires_ready_config(db: Session, monkeypatch):
    for overrides in (
        {"web_push_enabled": False},
        {"vapid_public_key": OTHER_VAPID_PUBLIC_KEY},
        {"vapid_private_key": ""},
        {"vapid_subject": "not-a-valid-subject"},
    ):
        enable_push(monkeypatch, **overrides)
        with pytest.raises(APIError) as exc:
            service.register_push_subscription(
                db,
                "user-a",
                endpoint="https://push.example.test/sub/blocked",
                p256dh="p256dh-key",
                auth="auth-key",
            )
        assert exc.value.status_code == 503
        assert exc.value.code == "PUSH_NOT_CONFIGURED"
    assert db.scalar(select(func.count()).select_from(UserPushSubscription)) == 0


def test_register_push_subscription_enforces_limit_and_cleans_expired(
    db: Session, monkeypatch
):
    enable_push(monkeypatch, web_push_max_subscriptions_per_user=2)
    first = service.register_push_subscription(
        db,
        "user-a",
        endpoint="https://push.example.test/sub/1",
        p256dh="p1",
        auth="a1",
        now=DUE_NOW,
    )
    second = service.register_push_subscription(
        db,
        "user-a",
        endpoint="https://push.example.test/sub/2",
        p256dh="p2",
        auth="a2",
        now=DUE_NOW,
    )
    db.commit()
    with pytest.raises(APIError) as exc:
        service.register_push_subscription(
            db,
            "user-a",
            endpoint="https://push.example.test/sub/3",
            p256dh="p3",
            auth="a3",
            now=DUE_NOW,
        )
    assert exc.value.status_code == 409
    assert exc.value.code == "PUSH_SUBSCRIPTION_LIMIT"
    db.rollback()

    # Re-posting an active endpoint updates in place, it does not add a row.
    updated = service.register_push_subscription(
        db,
        "user-a",
        endpoint=first.endpoint,
        p256dh="p1-rotated",
        auth="a1-rotated",
        now=DUE_NOW,
    )
    db.commit()
    assert updated.p256dh_key == "p1-rotated"
    assert db.scalar(select(func.count()).select_from(UserPushSubscription)) == 2

    # An expired active row frees its slot and is deactivated on registration.
    db.expire_all()
    second_row = db.get(UserPushSubscription, second.id)
    second_row.expires_at = DUE_NOW - timedelta(seconds=1)
    db.commit()
    third = service.register_push_subscription(
        db,
        "user-a",
        endpoint="https://push.example.test/sub/3",
        p256dh="p3",
        auth="a3",
        now=DUE_NOW,
    )
    db.commit()
    db.expire_all()
    assert db.get(UserPushSubscription, second.id).is_active is False
    assert db.get(UserPushSubscription, third.id).is_active is True

    # Deactivation is account-scoped and reports only rows actually changed.
    assert service.deactivate_push_subscription(db, "user-b", first.endpoint) == 0
    assert service.deactivate_push_subscription(db, "user-a", first.endpoint) == 1
    assert service.deactivate_push_subscription(db, "user-a", first.endpoint) == 0


def test_register_push_subscription_normalizes_expiry_to_utc_naive(
    db: Session, monkeypatch
):
    enable_push(monkeypatch)
    aware = datetime(2099, 1, 1, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    row = service.register_push_subscription(
        db,
        "user-a",
        endpoint="https://push.example.test/sub/tz",
        p256dh="p",
        auth="a",
        expires_at=aware,
        now=DUE_NOW,
    )
    db.commit()
    assert row.expires_at == datetime(2099, 1, 1, 0, 0, 0)
    assert row.expires_at.tzinfo is None

    with pytest.raises(APIError) as exc:
        service.register_push_subscription(
            db,
            "user-a",
            endpoint="https://push.example.test/sub/past",
            p256dh="p",
            auth="a",
            expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
            now=DUE_NOW,
        )
    assert exc.value.status_code == 400
    assert exc.value.code == "VALIDATION_ERROR"
    assert "expiresAt" in exc.value.fields
    db.rollback()


def test_register_push_subscription_validates_endpoint(db: Session, monkeypatch):
    enable_push(monkeypatch)
    for endpoint in (
        "http://push.example.test/sub/insecure",
        "https://",
        "https:///no-host",
        "https://push.example.test/" + "x" * 2048,
    ):
        with pytest.raises(APIError) as exc:
            service.register_push_subscription(
                db,
                "user-a",
                endpoint=endpoint,
                p256dh="p",
                auth="a",
                now=DUE_NOW,
            )
        assert exc.value.status_code == 400
        assert exc.value.code == "VALIDATION_ERROR"
    assert db.scalar(select(func.count()).select_from(UserPushSubscription)) == 0
