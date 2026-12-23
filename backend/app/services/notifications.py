"""Persistent reminders queued in MySQL and delivered by a standalone worker.

The notifications table is both the user's inbox and the durable queue.  No model
is involved here: delivery only reads committed rows, preferences and time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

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


def cancel_notification(
    db: Session,
    user_id: str,
    notification_id: str,
    *,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> Notification:
    now = now or utc_now()
    notification = get_notification(db, user_id, notification_id)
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
    notification = get_notification(db, user_id, notification_id)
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


def subscription_payload(notification: Notification) -> dict[str, Any]:
    return {
        "title": notification.title,
        "body": notification.body or "你设置的一寸提醒到时间了。",
        "url": "/",
        "tag": f"yicun-notification-{notification.id}",
        "data": {"notificationId": notification.id},
    }


def _send_web_push(subscription: UserPushSubscription, payload: dict[str, Any]) -> tuple[bool, str]:
    """Best-effort optional Web Push. Missing config/dependency is not fatal."""
    private_key = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    subject = os.getenv("VAPID_SUBJECT", "").strip() or "mailto:admin@example.com"
    if not private_key:
        return False, "push_not_configured"
    try:
        from pywebpush import WebPushException, webpush  # type: ignore[import-not-found]
    except ImportError:
        return False, "push_dependency_unavailable"
    try:
        webpush(
            subscription_info={
                "endpoint": subscription.endpoint,
                "keys": {
                    "p256dh": subscription.p256dh_key,
                    "auth": subscription.auth_secret,
                },
            },
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=private_key,
            vapid_claims={"sub": subject},
            timeout=10,
        )
        return True, "delivered"
    except Exception as exc:  # don't leak endpoint/keys into logs
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (404, 410, 403):
            subscription.is_active = False
        return False, f"push_failed:{type(exc).__name__}"[:80]


def register_push_subscription(
    db: Session,
    user_id: str,
    *,
    endpoint: str,
    p256dh: str,
    auth: str,
    expires_at: datetime | None = None,
) -> UserPushSubscription:
    """Register or reactivate a browser push endpoint; never returned to the model."""
    endpoint = (endpoint or "").strip()
    p256dh = (p256dh or "").strip()
    auth = (auth or "").strip()
    if not endpoint.startswith("https://") or len(endpoint) > 2048:
        raise APIError(400, "VALIDATION_ERROR", "推送订阅地址无效", {"endpoint": "请使用 HTTPS 推送地址"})
    if not p256dh or len(p256dh) > 255 or not auth or len(auth) > 255:
        raise APIError(400, "VALIDATION_ERROR", "推送订阅密钥无效")
    digest = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()
    row = db.scalar(select(UserPushSubscription).where(UserPushSubscription.endpoint_hash == digest))
    if row is not None and row.user_id != user_id:
        # An endpoint belongs to one browser installation. Do not let a different
        # account silently take over the subscription.
        raise APIError(409, "PUSH_ENDPOINT_CONFLICT", "该浏览器推送订阅已被其他账号使用，请重新订阅。")
    now = utc_now()
    if row is None:
        row = UserPushSubscription(
            user_id=user_id,
            endpoint=endpoint,
            endpoint_hash=digest,
            p256dh_key=p256dh,
            auth_secret=auth,
            expires_at=expires_at,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        row.p256dh_key = p256dh
        row.auth_secret = auth
        row.expires_at = expires_at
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
    for row in rows:
        row.is_active = False
        row.updated_at = now
    db.flush()
    return len(rows)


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
    """
    now = now or utc_now()
    notification = db.get(Notification, notification.id) or notification
    if notification.status != "scheduled":
        notification.claimed_at = None
        db.flush()
        return "cancelled"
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
    push_result: tuple[bool, str] | None = None
    subscriptions = list(
        db.scalars(
            select(UserPushSubscription).where(
                UserPushSubscription.user_id == notification.user_id,
                UserPushSubscription.is_active.is_(True),
                or_(
                    UserPushSubscription.expires_at.is_(None),
                    UserPushSubscription.expires_at > now,
                ),
            )
        )
    )
    if subscriptions:
        sender = push_sender or _send_web_push
        for subscription in subscriptions:
            ok, detail = sender(subscription, subscription_payload(notification))
            push_result = (ok, detail)
            if ok:
                break
        channel_results["web_push"] = {
            "status": "delivered" if push_result and push_result[0] else "failed",
            "detail": push_result[1] if push_result else "missing_result",
            "at": iso_utc(now),
        }
    else:
        channel_results["web_push"] = {"status": "skipped", "detail": "no_subscription"}

    notification.status = "sent"
    notification.sent_at = now
    notification.claimed_at = None
    notification.next_attempt_at = None
    notification.last_error = None if not push_result or push_result[0] else push_result[1]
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
    "register_push_subscription",
    "reminder_card_block",
    "reminder_card_props",
    "run_worker_once",
    "schedule_notification",
    "update_notification",
]
