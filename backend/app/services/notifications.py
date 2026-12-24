"""Persistent reminders queued in MySQL and delivered by a standalone worker.

The notifications table is both the user's inbox and the durable queue.  No model
is involved here: delivery only reads committed rows, preferences and time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import quote, urlparse
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.config import get_settings as get_app_settings
from app.core.config import load_vapid, web_push_readiness
from app.core.errors import APIError
from app.models.notifications import (
    Notification,
    UserPushSubscription,
    UserSetting,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = "Asia/Shanghai"
MAX_SCHEDULED_PER_USER = 50
DEFAULT_MAX_ATTEMPTS = 5
CLAIM_LEASE_SECONDS = 180
STATUSES = ("scheduled", "sent", "read", "cancelled", "failed")

# Web Push payload limits. These are deliberately much stricter than the 4KB
# push-service limit: lock-screen previews should never carry full reminder
# bodies or any structured/data content. The hard byte cap is a final guard.
PUSH_TITLE_MAX_CHARS = 80
PUSH_TITLE_MAX_BYTES = 240
PUSH_BODY_MAX_CHARS = 160
PUSH_BODY_MAX_BYTES = 480
MAX_PUSH_PAYLOAD_BYTES = 3072
PUSH_FALLBACK_TITLE = "一寸提醒"
PUSH_FALLBACK_BODY = "你设置的一寸提醒到时间了。"
PUSH_HIDDEN_TITLE = "一寸提醒"
PUSH_HIDDEN_BODY = "你有一条新的提醒，点击查看。"


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return (
        value.astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        raise APIError(400, "INVALID_TIMEZONE", "时区配置无效") from None


def _parse_date(value: date | str, field: str = "deliverOn") -> date:
    if isinstance(value, datetime):
        raise APIError(400, "VALIDATION_ERROR", "日期格式不正确", {field: "请使用 YYYY-MM-DD"})
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise APIError(400, "VALIDATION_ERROR", "日期格式不正确", {field: "请使用 YYYY-MM-DD"}) from None


def _parse_time(value: str, field: str = "localTime") -> time:
    if not isinstance(value, str):
        raise APIError(400, "VALIDATION_ERROR", "时间格式不正确", {field: "请使用 HH:mm"})
    try:
        parsed = time.fromisoformat(value.strip())
    except ValueError:
        raise APIError(400, "VALIDATION_ERROR", "时间格式不正确", {field: "请使用 HH:mm"}) from None
    if parsed.tzinfo is not None:
        raise APIError(400, "VALIDATION_ERROR", "时间格式不正确", {field: "请使用本地 HH:mm"})
    return parsed.replace(second=0, microsecond=0)


def _local_to_utc(local_date: date, local_time: time, tz: ZoneInfo) -> datetime:
    local = datetime.combine(local_date, local_time, tzinfo=tz)
    return local.astimezone(UTC).replace(tzinfo=None)


def _utc_to_local(value: datetime, tz: ZoneInfo) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(tz)


def _local_display(value: datetime, tz: ZoneInfo) -> str:
    return _utc_to_local(value, tz).strftime("%Y-%m-%d %H:%M")


def get_settings(db: Session, user_id: str) -> UserSetting:
    setting = db.get(UserSetting, user_id)
    if setting is None:
        setting = UserSetting(user_id=user_id)
        db.add(setting)
        db.flush()
    _zone(setting.timezone)
    return setting


def _quiet_bounds(setting: UserSetting) -> tuple[time, time] | None:
    if not setting.quiet_hours_enabled:
        return None
    if not setting.quiet_hours_start or not setting.quiet_hours_end:
        return None
    try:
        start = time.fromisoformat(setting.quiet_hours_start)
        end = time.fromisoformat(setting.quiet_hours_end)
    except ValueError:
        return None
    if start == end:
        return None
    return start, end


def _in_quiet_hours(local_dt: datetime, setting: UserSetting) -> bool:
    bounds = _quiet_bounds(setting)
    if bounds is None:
        return False
    start, end = bounds
    current = local_dt.time().replace(tzinfo=None)
    if start < end:
        return start <= current < end
    return current >= start or current < end


def quiet_hours_end_utc(local_dt: datetime, setting: UserSetting) -> datetime | None:
    """Return UTC naive time when the current quiet window ends."""
    bounds = _quiet_bounds(setting)
    if bounds is None or not _in_quiet_hours(local_dt, setting):
        return None
    _start, end = bounds
    tz = _zone(setting.timezone)
    candidate = datetime.combine(local_dt.date(), end.replace(tzinfo=None), tzinfo=tz)
    if candidate <= local_dt:
        candidate += timedelta(days=1)
    return candidate.astimezone(UTC).replace(tzinfo=None)


def _check_title(title: str) -> str:
    if not isinstance(title, str):
        raise APIError(400, "VALIDATION_ERROR", "提醒标题格式不正确", {"title": "请输入文字"})
    cleaned = title.strip()
    if not cleaned or len(cleaned) > 200:
        raise APIError(400, "VALIDATION_ERROR", "提醒标题需为 1～200 字", {"title": "提醒标题需为 1～200 字"})
    return cleaned


def _check_body(body: str | None) -> str:
    value = "" if body is None else str(body).strip()
    if len(value) > 2000:
        raise APIError(400, "VALIDATION_ERROR", "提醒正文最多 2000 字", {"body": "提醒正文最多 2000 字"})
    return value


def reminder_card_props(notification: Notification, now: datetime | None = None) -> dict[str, Any]:
    """Canonical props for the reminder_card registered assistant block."""
    now = now or utc_now()
    timezone = _zone(notification.timezone)
    display_status = notification.status
    actions: list[dict[str, Any]] = []
    if notification.status == "scheduled":
        actions = [
            {"name": "edit_notification", "label": "修改时间", "style": "default"},
            {"name": "cancel_notification", "label": "取消提醒", "style": "danger"},
        ]
    return {
        "notificationId": notification.id,
        "title": notification.title,
        "body": notification.body,
        "deliverAt": iso_utc(notification.deliver_at),
        "timezone": notification.timezone,
        "displayTime": _local_display(notification.deliver_at, timezone),
        "status": display_status,
        "version": notification.version,
        "actions": actions,
        "updatedAt": iso_utc(notification.updated_at),
    }


def reminder_card_block(notification: Notification, now: datetime | None = None) -> dict[str, Any]:
    # A stable id derived from the notification makes repeated serialization safe.
    return {
        "id": f"reminder-{notification.id}",
        "type": "reminder_card",
        "schemaVersion": 1,
        "props": reminder_card_props(notification, now),
    }


def notification_view(notification: Notification, now: datetime | None = None) -> dict[str, Any]:
    now = now or utc_now()
    payload = dict(notification.payload or {})
    payload["blocks"] = [reminder_card_block(notification, now)]
    return {
        "id": notification.id,
        "title": notification.title,
        "body": notification.body,
        "payload": payload,
        "deliverAt": iso_utc(notification.deliver_at),
        "timezone": notification.timezone,
        "displayTime": _local_display(notification.deliver_at, _zone(notification.timezone)),
        "status": notification.status,
        "version": notification.version,
        "createdAt": iso_utc(notification.created_at),
        "sentAt": iso_utc(notification.sent_at),
        "readAt": iso_utc(notification.read_at),
        "cancelledAt": iso_utc(notification.cancelled_at),
    }


def _dedupe(title: str, deliver_at: datetime, local_delivery: str) -> str:
    raw = f"{title}|{iso_utc(deliver_at)}|{local_delivery}".encode("utf-8")
    return "reminder:" + hashlib.sha256(raw).hexdigest()[:32]


def schedule_notification(
    db: Session,
    user_id: str,
    *,
    title: str,
    body: str | None = "",
    deliver_on: date | str,
    local_time: str,
    source_message_id: str | None = None,
    dedupe_key: str | None = None,
    assistant_message_id: str | None = None,
    now: datetime | None = None,
) -> tuple[Notification, bool]:
    """Create a one-off reminder. Returns (notification, deferred_for_quiet_hours).

    The caller owns commit/rollback so tool execution and its idempotency record
    can be committed atomically.
    """
    now = now or utc_now()
    cleaned_title = _check_title(title)
    cleaned_body = _check_body(body)
    local_date = _parse_date(deliver_on)
    parsed_time = _parse_time(local_time)
    setting = get_settings(db, user_id)
    if not setting.notifications_enabled:
        raise APIError(
            400,
            "NOTIFICATIONS_DISABLED",
            "你已关闭通知，请先开启后再设置提醒。",
        )
    tz = _zone(setting.timezone)
    requested_local = datetime.combine(local_date, parsed_time, tzinfo=tz)
    requested_utc = _local_to_utc(local_date, parsed_time, tz)
    if requested_utc <= now:
        raise APIError(
            400,
            "INVALID_DELIVERY_TIME",
            "提醒时间需要晚于现在，请换一个时间。",
            {"localTime": "请选择未来的时间"},
        )
    deferred = _in_quiet_hours(requested_local, setting)
    deliver_at = requested_utc
    if deferred:
        deliver_at = quiet_hours_end_utc(requested_local, setting) or requested_utc
    key = dedupe_key or _dedupe(cleaned_title, deliver_at, f"{local_date.isoformat()} {parsed_time.strftime('%H:%M')}")
    key = key.strip()[:128]
    existing = db.scalar(
        select(Notification).where(
            Notification.user_id == user_id,
            Notification.dedupe_key == key,
        )
    )
    if existing is not None:
        return existing, deferred
    scheduled_count = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user_id,
            Notification.status == "scheduled",
        )
    )
    if (scheduled_count or 0) >= MAX_SCHEDULED_PER_USER:
        raise APIError(
            409,
            "TOO_MANY_SCHEDULED_NOTIFICATIONS",
            "待发送的提醒较多，请先取消或等待部分提醒送达后再设置。",
        )
    notification = Notification(
        id=str(uuid4()),
        user_id=user_id,
        title=cleaned_title,
        body=cleaned_body,
        payload={},
        deliver_at=deliver_at,
        timezone=setting.timezone,
        status="scheduled",
        source_message_id=source_message_id,
        dedupe_key=key,
        version=1,
        created_at=now,
        updated_at=now,
    )
    db.add(notification)
    db.flush()
    notification.payload = {
        "blocks": [reminder_card_block(notification, now)],
        "deferredForQuietHours": deferred,
        "requestedDeliverAt": iso_utc(requested_utc),
    }
    db.flush()
    return notification, deferred


def list_notifications(
    db: Session,
    user_id: str,
    *,
    limit: int = 20,
    status: str | None = None,
    now: datetime | None = None,
) -> tuple[list[Notification], int]:
    limit = max(1, min(int(limit), 50))
    query = select(Notification).where(Notification.user_id == user_id)
    if status:
        if status not in STATUSES:
            raise APIError(400, "VALIDATION_ERROR", "通知状态不正确", {"status": "状态不存在"})
        query = query.where(Notification.status == status)
    rows = list(
        db.scalars(
            query.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit)
        )
    )
    unread = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user_id,
            Notification.status == "sent",
        )
    )
    return rows, int(unread or 0)


def get_notification(db: Session, user_id: str, notification_id: str) -> Notification:
    notification = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.user_id == user_id,
        )
    )
    if notification is None:
        raise APIError(404, "NOTIFICATION_NOT_FOUND", "提醒不存在")
    return notification


def _get_notification_for_update(
    db: Session, user_id: str, notification_id: str
) -> Notification | None:
    """Lock and re-read a notification, bypassing stale identity-map state.

    The row lock is held until the caller commits or rolls back. Cancel/edit
    paths use this so a worker delivering concurrently either sees the change
    before sending or the user sees the already-delivered terminal state.
    """
    return db.scalar(
        select(Notification)
        .where(
            Notification.id == notification_id,
            Notification.user_id == user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def cancel_notification(
    db: Session,
    user_id: str,
    notification_id: str,
    *,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> Notification:
    now = now or utc_now()
    notification = _get_notification_for_update(db, user_id, notification_id)
    if notification is None:
        raise APIError(404, "NOTIFICATION_NOT_FOUND", "提醒不存在")
    if notification.status == "cancelled":
        return notification
    if notification.status != "scheduled":
        raise APIError(
            409,
            "NOTIFICATION_NOT_CANCELLABLE",
            "这条提醒已经发送或结束，不能再取消。",
        )
    if (
        expected_version is not None
        and int(expected_version) != notification.version
    ):
        raise APIError(
            409,
            "VERSION_CONFLICT",
            "提醒状态已经变化，请刷新后再试。",
        )
    notification.status = "cancelled"
    notification.cancelled_at = now
    notification.updated_at = now
    notification.version += 1
    notification.claimed_at = None
    notification.next_attempt_at = None
    notification.payload = {
        **(notification.payload or {}),
        "blocks": [reminder_card_block(notification, now)],
    }
    db.flush()
    return notification


def update_notification(
    db: Session,
    user_id: str,
    notification_id: str,
    *,
    changes: dict[str, Any],
    expected_version: int | None = None,
    now: datetime | None = None,
) -> tuple[Notification, bool]:
    now = now or utc_now()
    notification = _get_notification_for_update(db, user_id, notification_id)
    if notification is None:
        raise APIError(404, "NOTIFICATION_NOT_FOUND", "提醒不存在")
    if notification.status != "scheduled":
        raise APIError(
            409,
            "NOTIFICATION_NOT_EDITABLE",
            "只有尚未发送的提醒可以修改。",
        )
    if expected_version is None:
        raise APIError(
            400,
            "VALIDATION_ERROR",
            "修改提醒需要提供版本号",
            {"expectedVersion": "请提供 expectedVersion"},
        )
    if (
        int(expected_version) != notification.version
    ):
        raise APIError(
            409,
            "VERSION_CONFLICT",
            "提醒已经变化，请刷新后再试。",
        )
    allowed = {"title", "body", "deliverOn", "localTime"}
    extra = set(changes) - allowed
    if extra or not changes:
        raise APIError(
            400,
            "VALIDATION_ERROR",
            "提醒修改内容不正确",
            {"changes": "只能修改标题、正文或提醒时间"},
        )
    setting = get_settings(db, user_id)
    if not setting.notifications_enabled:
        raise APIError(400, "NOTIFICATIONS_DISABLED", "你已关闭通知，请先开启后再修改提醒。")
    tz = _zone(setting.timezone)
    current_local = _utc_to_local(notification.deliver_at, tz)
    new_title = _check_title(changes["title"]) if "title" in changes else notification.title
    new_body = _check_body(changes["body"]) if "body" in changes else notification.body
    new_date = (
        _parse_date(changes["deliverOn"])
        if "deliverOn" in changes
        else current_local.date()
    )
    new_time = (
        _parse_time(changes["localTime"])
        if "localTime" in changes
        else current_local.time().replace(second=0, microsecond=0, tzinfo=None)
    )
    new_local = datetime.combine(new_date, new_time, tzinfo=tz)
    new_utc = _local_to_utc(new_date, new_time, tz)
    if new_utc <= now:
        raise APIError(400, "INVALID_DELIVERY_TIME", "提醒时间需要晚于现在，请换一个时间。")
    deferred = _in_quiet_hours(new_local, setting)
    deliver_at = quiet_hours_end_utc(new_local, setting) if deferred else new_utc
    deliver_at = deliver_at or new_utc
    notification.title = new_title
    notification.body = new_body
    notification.deliver_at = deliver_at
    notification.timezone = setting.timezone
    notification.version += 1
    notification.updated_at = now
    notification.claimed_at = None
    notification.next_attempt_at = None
    notification.payload = {
        **(notification.payload or {}),
        "deferredForQuietHours": deferred,
        "requestedDeliverAt": iso_utc(new_utc),
        "blocks": [reminder_card_block(notification, now)],
    }
    db.flush()
    return notification, deferred


def mark_notification_read(
    db: Session,
    user_id: str,
    notification_id: str,
    *,
    now: datetime | None = None,
) -> Notification:
    now = now or utc_now()
    notification = get_notification(db, user_id, notification_id)
    if notification.status == "read":
        return notification
    if notification.status != "sent":
        raise APIError(409, "NOTIFICATION_NOT_READABLE", "这条通知还不是可读的已发送通知。")
    notification.status = "read"
    notification.read_at = now
    notification.updated_at = now
    notification.version += 1
    notification.payload = {
        **(notification.payload or {}),
        "blocks": [reminder_card_block(notification, now)],
    }
    db.flush()
    return notification


def push_public_config(settings: Settings | None = None) -> dict[str, Any]:
    """Public, non-secret Web Push status for the authenticated config endpoint."""
    settings = settings or get_app_settings()
    enabled, public_key, _reason = web_push_readiness(settings)
    return {"enabled": enabled, "publicKey": public_key if enabled else None}


def push_health_status(settings: Settings | None = None) -> dict[str, Any]:
    """Safe operational status (no keys) for health/observability wiring."""
    settings = settings or get_app_settings()
    enabled, _public_key, reason = web_push_readiness(settings)
    return {"enabled": enabled, "reason": reason}


def _to_utc_naive(value: datetime | None) -> datetime | None:
    """Normalize an API supplied timestamp to the UTC-naive convention."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _clip_push_text(value: str, *, max_chars: int, max_bytes: int) -> str:
    """Collapse whitespace and truncate by both code points and UTF-8 bytes."""
    text = re.sub(r"\s+", " ", value or "").strip()
    if len(text) <= max_chars and len(text.encode("utf-8")) <= max_bytes:
        return text
    ellipsis = "…"
    ellipsis_bytes = len(ellipsis.encode("utf-8"))
    char_budget = max(0, max_chars - 1)
    byte_budget = max(0, max_bytes - ellipsis_bytes)
    kept: list[str] = []
    used_chars = 0
    used_bytes = 0
    for char in text:
        size = len(char.encode("utf-8"))
        if used_chars + 1 > char_budget or used_bytes + size > byte_budget:
            break
        kept.append(char)
        used_chars += 1
        used_bytes += size
    shortened = "".join(kept).rstrip()
    return f"{shortened}{ellipsis}" if shortened else ellipsis


def subscription_payload(
    notification: Notification, *, settings: Settings | None = None
) -> dict[str, Any]:
    """Build the small, privacy-safe Web Push payload for one notification.

    Only a truncated preview plus routing identifiers is sent. Structured blocks,
    source message ids, full bodies and any credentials never leave the server.
    """
    settings = settings or get_app_settings()
    if settings.web_push_include_content:
        title_source = notification.title.strip() or PUSH_FALLBACK_TITLE
        body_source = notification.body.strip() or PUSH_FALLBACK_BODY
    else:
        title_source = PUSH_HIDDEN_TITLE
        body_source = PUSH_HIDDEN_BODY
    title = _clip_push_text(
        title_source, max_chars=PUSH_TITLE_MAX_CHARS, max_bytes=PUSH_TITLE_MAX_BYTES
    )
    body = _clip_push_text(
        body_source, max_chars=PUSH_BODY_MAX_CHARS, max_bytes=PUSH_BODY_MAX_BYTES
    )
    encoded_id = quote(notification.id, safe="")
    url = f"/?notificationId={encoded_id}"
    return {
        "title": title,
        "body": body,
        "url": url,
        "tag": f"yicun-notification-{notification.id}",
        "notificationId": notification.id,
        "data": {"notificationId": notification.id, "url": url},
    }


def _web_push_status(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _send_web_push(
    subscription: UserPushSubscription, payload: dict[str, Any]
) -> tuple[bool, str]:
    """Best-effort optional Web Push. Missing config/dependency is not fatal.

    Failure details are short, non-sensitive codes only: endpoints, keys and
    push-service response bodies are never logged or persisted.
    """
    settings = get_app_settings()
    enabled, _public_key, reason = web_push_readiness(settings)
    if not enabled:
        return False, reason or "push_not_configured"
    try:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return False, "push_payload_invalid"
    if len(data.encode("utf-8")) > MAX_PUSH_PAYLOAD_BYTES:
        return False, "push_payload_too_large"
    try:
        from pywebpush import webpush  # type: ignore[import-not-found]
    except ImportError:
        return False, "push_dependency_unavailable"
    try:
        vapid = load_vapid(settings.vapid_private_key)
    except Exception:
        return False, "push_invalid_vapid_key"
    # pywebpush mutates the claims dict (aud/exp), so always pass a fresh one.
    claims = {"sub": settings.vapid_subject.strip()}
    try:
        webpush(
            subscription_info={
                "endpoint": subscription.endpoint,
                "keys": {
                    "p256dh": subscription.p256dh_key,
                    "auth": subscription.auth_secret,
                },
            },
            data=data,
            vapid_private_key=vapid,
            vapid_claims=claims,
            ttl=settings.web_push_ttl_seconds,
            timeout=settings.web_push_timeout_seconds,
        )
        return True, "delivered"
    except Exception as exc:
        status = _web_push_status(exc)
        if status in (404, 410):
            # Only an explicitly gone endpoint is deactivated. 401/403/429/5xx
            # can be transient or operator misconfiguration and must not wipe
            # otherwise valid subscriptions.
            subscription.is_active = False
            subscription.updated_at = utc_now()
            return False, "subscription_gone"
        if status == 401:
            return False, "push_unauthorized"
        if status == 403:
            return False, "push_forbidden"
        if status == 429:
            return False, "push_rate_limited"
        if status is not None and 500 <= status <= 599:
            return False, f"push_server_error:{status}"
        if status is not None:
            return False, f"push_http_error:{status}"
        return False, f"push_failed:{type(exc).__name__}"[:80]


def _active_push_subscriptions(
    db: Session, user_id: str, *, now: datetime
) -> list[UserPushSubscription]:
    return list(
        db.scalars(
            select(UserPushSubscription)
            .where(
                UserPushSubscription.user_id == user_id,
                UserPushSubscription.is_active.is_(True),
                or_(
                    UserPushSubscription.expires_at.is_(None),
                    UserPushSubscription.expires_at > now,
                ),
            )
            .order_by(UserPushSubscription.created_at, UserPushSubscription.id)
            .with_for_update()
        )
    )


def register_push_subscription(
    db: Session,
    user_id: str,
    *,
    endpoint: str,
    p256dh: str,
    auth: str,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> UserPushSubscription:
    """Register or reactivate a browser push endpoint; never returned to the model.

    Registration is refused while Web Push is not fully configured so the DB
    never accumulates subscriptions that can never receive a push.
    """
    settings = get_app_settings()
    enabled, _public_key, _reason = web_push_readiness(settings)
    if not enabled:
        raise APIError(
            503,
            "PUSH_NOT_CONFIGURED",
            "Web Push 尚未启用，暂时无法登记推送订阅。",
        )
    now = now or utc_now()
    endpoint = (endpoint or "").strip()
    p256dh = (p256dh or "").strip()
    auth = (auth or "").strip()
    parsed = urlparse(endpoint)
    if (
        not endpoint.startswith("https://")
        or len(endpoint) > 2048
        or parsed.scheme != "https"
        or not parsed.netloc
    ):
        raise APIError(400, "VALIDATION_ERROR", "推送订阅地址无效", {"endpoint": "请使用 HTTPS 推送地址"})
    if not p256dh or len(p256dh) > 255 or not auth or len(auth) > 255:
        raise APIError(400, "VALIDATION_ERROR", "推送订阅密钥无效")
    expires = _to_utc_naive(expires_at)
    if expires is not None and expires <= now:
        raise APIError(
            400,
            "VALIDATION_ERROR",
            "推送订阅过期时间无效",
            {"expiresAt": "过期时间需要晚于当前时间"},
        )
    digest = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()
    row = db.scalar(select(UserPushSubscription).where(UserPushSubscription.endpoint_hash == digest))
    if row is not None and row.user_id != user_id:
        # An endpoint belongs to one browser installation. Do not let a different
        # account silently take over the subscription.
        raise APIError(409, "PUSH_ENDPOINT_CONFLICT", "该浏览器推送订阅已被其他账号使用，请重新订阅。")

    active_rows = list(
        db.scalars(
            select(UserPushSubscription)
            .where(
                UserPushSubscription.user_id == user_id,
                UserPushSubscription.is_active.is_(True),
            )
            .with_for_update()
        )
    )
    for stale in active_rows:
        if stale.expires_at is not None and stale.expires_at <= now:
            stale.is_active = False
            stale.updated_at = now
    active_rows = [item for item in active_rows if item.is_active]
    limit = max(1, min(int(settings.web_push_max_subscriptions_per_user), 50))
    already_active = row is not None and row.is_active and row in active_rows
    if not already_active and len(active_rows) >= limit:
        raise APIError(
            409,
            "PUSH_SUBSCRIPTION_LIMIT",
            f"推送订阅数量已达上限（{limit} 个），请先在旧设备上关闭通知后再试。",
        )

    if row is None:
        row = UserPushSubscription(
            user_id=user_id,
            endpoint=endpoint,
            endpoint_hash=digest,
            p256dh_key=p256dh,
            auth_secret=auth,
            expires_at=expires,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        row.p256dh_key = p256dh
        row.auth_secret = auth
        row.expires_at = expires
        row.is_active = True
        row.updated_at = now
    db.flush()
    return row


def deactivate_push_subscription(db: Session, user_id: str, endpoint: str) -> int:
    digest = hashlib.sha256((endpoint or "").strip().encode("utf-8")).hexdigest()
    rows = list(
        db.scalars(
            select(UserPushSubscription).where(
                UserPushSubscription.user_id == user_id,
                UserPushSubscription.endpoint_hash == digest,
            )
        )
    )
    now = utc_now()
    deactivated = 0
    for row in rows:
        if row.is_active:
            row.is_active = False
            row.updated_at = now
            deactivated += 1
    db.flush()
    return deactivated


def claim_due_notifications(
    db: Session,
    *,
    now: datetime | None = None,
    limit: int = 20,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> list[Notification]:
    """Atomically claim due reminders for this worker lease."""
    now = now or utc_now()
    limit = max(1, min(int(limit), 100))
    stale_before = now - timedelta(seconds=CLAIM_LEASE_SECONDS)
    rows = list(
        db.scalars(
            select(Notification)
            .where(
                Notification.status == "scheduled",
                Notification.deliver_at <= now,
                Notification.attempt_count < max_attempts,
                or_(
                    Notification.next_attempt_at.is_(None),
                    Notification.next_attempt_at <= now,
                ),
                or_(
                    Notification.claimed_at.is_(None),
                    Notification.claimed_at < stale_before,
                ),
            )
            .order_by(Notification.deliver_at, Notification.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    for row in rows:
        row.claimed_at = now
        row.attempt_count += 1
        row.updated_at = now
    if rows:
        db.commit()
    return rows


def deliver_claimed_notification(
    db: Session,
    notification: Notification,
    *,
    now: datetime | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    push_sender: Callable[[UserPushSubscription, dict[str, Any]], tuple[bool, str]] | None = None,
) -> str:
    """Deliver one previously claimed row. Returns ``sent/deferred/cancelled/retry/failed``.

    The in-app notification is represented by the row itself. Web Push is an
    optional additional channel and never cancels an in-app delivery.

    Before doing any work the row is re-read under ``SELECT ... FOR UPDATE`` and
    checked against the status/version observed at claim time. That lock is held
    until the caller commits the terminal state, so a concurrent cancel/edit
    either commits first (and this delivery is abandoned without sending) or
    waits and then sees the delivered state.
    """
    now = now or utc_now()
    claimed_id = notification.id
    claimed_version = notification.version
    locked = db.scalar(
        select(Notification)
        .where(Notification.id == claimed_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked is None:
        return "cancelled"
    if locked.status != "scheduled" or locked.version != claimed_version:
        # Cancelled, edited/rescheduled or already finished by another worker
        # after this claim: never send a push and never overwrite that state.
        return "cancelled"
    notification = locked
    setting = get_settings(db, notification.user_id)
    if not setting.notifications_enabled:
        notification.status = "cancelled"
        notification.cancelled_at = now
        notification.claimed_at = None
        notification.next_attempt_at = None
        notification.updated_at = now
        notification.version += 1
        notification.payload = {
            **(notification.payload or {}),
            "systemCancelledReason": "notifications_disabled",
            "blocks": [reminder_card_block(notification, now)],
        }
        db.flush()
        return "cancelled"
    tz = _zone(notification.timezone)
    local_now = _utc_to_local(now, tz)
    if _in_quiet_hours(local_now, setting):
        next_at = quiet_hours_end_utc(local_now, setting) or (now + timedelta(minutes=5))
        notification.claimed_at = None
        notification.next_attempt_at = max(next_at, now + timedelta(seconds=1))
        notification.updated_at = now
        db.flush()
        return "deferred"
    if notification.attempt_count > max_attempts:
        notification.status = "failed"
        notification.failed_at = now
        notification.claimed_at = None
        notification.next_attempt_at = None
        notification.last_error = "max_attempts_exceeded"
        notification.updated_at = now
        notification.version += 1
        db.flush()
        return "failed"

    # In-app is always available for an authorized reminder. Persist it first;
    # Web Push failure cannot undo this fact.
    channel_results = dict(notification.channel_results or {})
    channel_results["in_app"] = {"status": "delivered", "at": iso_utc(now)}
    push_error: str | None = None
    app_settings = get_app_settings()
    push_enabled, _public_key, push_reason = web_push_readiness(app_settings)
    if not push_enabled:
        channel_results["web_push"] = {
            "status": "skipped",
            "detail": push_reason or "push_not_configured",
        }
    else:
        subscriptions = _active_push_subscriptions(db, notification.user_id, now=now)
        if not subscriptions:
            channel_results["web_push"] = {
                "status": "skipped",
                "detail": "no_subscription",
            }
        else:
            # Fan out to every active device; one failing endpoint (or a single
            # success) must not stop delivery to the remaining devices.
            payload = subscription_payload(notification, settings=app_settings)
            sender = push_sender or _send_web_push
            results: list[dict[str, Any]] = []
            delivered = 0
            for subscription in subscriptions:
                try:
                    ok, detail = sender(subscription, payload)
                except Exception as exc:  # one bad sender must not block other devices
                    ok, detail = False, f"push_failed:{type(exc).__name__}"
                ok = bool(ok)
                detail = str(detail or "")[:80]
                if not ok and detail == "subscription_gone":
                    subscription.is_active = False
                    subscription.updated_at = now
                results.append(
                    {"subscriptionId": subscription.id, "ok": ok, "detail": detail}
                )
                if ok:
                    delivered += 1
            attempted = len(results)
            if delivered == attempted:
                push_status = "delivered"
                push_detail = "delivered"
            elif delivered:
                push_status = "partial"
                push_detail = f"delivered_{delivered}_of_{attempted}"
            else:
                push_status = "failed"
                push_detail = results[0]["detail"] if results else "missing_result"
                push_error = push_detail or "push_failed"
            channel_results["web_push"] = {
                "status": push_status,
                "detail": push_detail,
                "at": iso_utc(now),
                "attempted": attempted,
                "delivered": delivered,
                "results": results,
            }

    notification.status = "sent"
    notification.sent_at = now
    notification.claimed_at = None
    notification.next_attempt_at = None
    notification.last_error = push_error[:255] if push_error else None
    notification.channel_results = channel_results
    notification.updated_at = now
    notification.version += 1
    notification.payload = {
        **(notification.payload or {}),
        "blocks": [reminder_card_block(notification, now)],
    }
    db.flush()
    return "sent"


def run_worker_once(
    db: Session,
    *,
    now: datetime | None = None,
    limit: int = 20,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    push_sender: Callable[[UserPushSubscription, dict[str, Any]], tuple[bool, str]] | None = None,
) -> dict[str, int]:
    now = now or utc_now()
    claimed = claim_due_notifications(
        db, now=now, limit=limit, max_attempts=max_attempts
    )
    summary = {"claimed": len(claimed), "sent": 0, "deferred": 0, "cancelled": 0, "retry": 0, "failed": 0}
    for notification in claimed:
        try:
            outcome = deliver_claimed_notification(
                db,
                notification,
                now=now,
                max_attempts=max_attempts,
                push_sender=push_sender,
            )
        except Exception:
            db.rollback()
            row = db.get(Notification, notification.id)
            if row is not None:
                row.claimed_at = None
                row.next_attempt_at = now + timedelta(seconds=min(300, 15 * max(1, row.attempt_count)))
                row.last_error = "delivery_worker_error"
                if row.attempt_count >= max_attempts:
                    row.status = "failed"
                    row.failed_at = now
                db.commit()
            summary["retry"] += 1
            continue
        db.commit()
        summary[outcome if outcome in summary else "retry"] += 1
    return summary


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "claim_due_notifications",
    "cancel_notification",
    "deactivate_push_subscription",
    "deliver_claimed_notification",
    "get_notification",
    "get_settings",
    "iso_utc",
    "list_notifications",
    "mark_notification_read",
    "notification_view",
    "push_health_status",
    "push_public_config",
    "register_push_subscription",
    "reminder_card_block",
    "reminder_card_props",
    "run_worker_once",
    "schedule_notification",
    "subscription_payload",
    "update_notification",
]
