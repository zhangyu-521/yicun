from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models.base import new_uuid, utc_now
from app.models.notifications import Notification, PendingAction, ToolExecution
from app.models.records import Record
from app.schemas.assistant_actions import (
    ALLOWED_ASSISTANT_ACTIONS,
    AssistantActionRequest,
)
from app.services import blocks as blocks_service
from app.services import kinds as kinds_service
from app.services.notifications import reminder_card_block
from app.services import records as records_service
from app.services.time_utils import (
    format_local_display,
    format_utc,
    get_user_timezone,
)


def _now_utc(now: datetime | None) -> datetime:
    if now is None:
        return utc_now()
    if now.tzinfo is not None:
        return now.astimezone(UTC).replace(tzinfo=None)
    return now


def notification_to_dict(notification: Notification) -> dict[str, Any]:
    """Public notification representation for button action responses."""
    tz_name = notification.timezone or "Asia/Shanghai"
    try:
        display_time = format_local_display(notification.deliver_at, tz_name)
    except ValueError:
        display_time = format_local_display(notification.deliver_at, "Asia/Shanghai")
    return {
        "id": notification.id,
        "title": notification.title,
        "body": notification.body or "",
        # Reuse the same reminder_card shape as GET /notifications so an
        # action response can update every rendered card in place.
        "payload": {
            **(notification.payload or {}),
            "blocks": [reminder_card_block(notification)],
        },
        "deliverAt": format_utc(notification.deliver_at),
        "timezone": tz_name,
        "displayTime": display_time,
        "status": notification.status,
        "version": notification.version,
        "sourceMessageId": notification.source_message_id,
        "createdAt": format_utc(notification.created_at),
        "updatedAt": format_utc(notification.updated_at),
        "sentAt": format_utc(notification.sent_at),
        "readAt": format_utc(notification.read_at),
        "cancelledAt": format_utc(notification.cancelled_at),
    }


def _as_request(
    payload: AssistantActionRequest | Mapping[str, Any] | None,
    kwargs: dict[str, Any],
) -> AssistantActionRequest:
    if payload is None:
        return AssistantActionRequest(**kwargs)
    if isinstance(payload, AssistantActionRequest):
        if kwargs:
            raise TypeError("不能同时传入 AssistantActionRequest 与额外关键字参数")
        return payload
    if isinstance(payload, Mapping):
        merged = dict(payload)
        merged.update(kwargs)
        return AssistantActionRequest(**merged)
    raise TypeError("payload 必须是 AssistantActionRequest 或映射")


def _field_error(field: str, message: str) -> APIError:
    return APIError(400, "VALIDATION_ERROR", "请求参数校验失败", {field: message})


def _fingerprint(normalized: dict[str, Any]) -> str:
    raw = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _build_execution(
    *,
    user_id: str,
    action: str,
    client_action_id: str,
    arguments_hash: str,
    arguments_summary: dict[str, Any],
    result_resource_type: str,
    result_resource_id: str,
    result_payload: dict[str, Any],
    now: datetime,
) -> ToolExecution:
    return ToolExecution(
        id=new_uuid(),
        user_id=user_id,
        assistant_message_id=None,
        tool_name=f"action:{action}",
        idempotency_key=client_action_id,
        arguments_hash=arguments_hash,
        arguments_summary=arguments_summary,
        status="succeeded",
        result_resource_type=result_resource_type,
        result_resource_id=result_resource_id,
        result_payload=result_payload,
        error_code=None,
        error_message=None,
        created_at=now,
        updated_at=now,
    )


def _finalize(
    db: Session,
    *,
    user_id: str,
    action: str,
    request: AssistantActionRequest,
    normalized_args: dict[str, Any],
    arguments_hash: str,
    result_payload: dict[str, Any],
    result_resource_type: str,
    result_resource_id: str,
    now: datetime,
) -> dict[str, Any]:
    """Commit the fact change + idempotency record in one transaction."""
    execution = _build_execution(
        user_id=user_id,
        action=action,
        client_action_id=request.client_action_id,
        arguments_hash=arguments_hash,
        arguments_summary=normalized_args,
        result_resource_type=result_resource_type,
        result_resource_id=result_resource_id,
        result_payload=result_payload,
        now=now,
    )
    db.add(execution)
    try:
        db.flush()
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(ToolExecution).where(
                ToolExecution.user_id == user_id,
                ToolExecution.tool_name == f"action:{action}",
                ToolExecution.idempotency_key == request.client_action_id,
            )
        )
        if existing is not None and existing.arguments_hash == arguments_hash and existing.status == "succeeded":
            return {**existing.result_payload, "replayed": True}
        raise APIError(
            409,
            "ACTION_IDEMPOTENCY_CONFLICT",
            "重复的客户端动作 ID 对应了不同的操作，请刷新后重试",
        ) from None
    return {**result_payload, "replayed": False}


def _replay_payload(
    existing: ToolExecution,
    user_id: str,
    action: str,
    arguments_hash: str,
) -> dict[str, Any]:
    if existing.arguments_hash != arguments_hash:
        raise APIError(
            409,
            "ACTION_IDEMPOTENCY_CONFLICT",
            "重复的客户端动作 ID 对应了不同的操作，请刷新后重试",
        )
    if existing.status != "succeeded":
        raise APIError(
            409,
            "ACTION_IN_PROGRESS",
            "该操作正在处理中，请稍后重试",
        )
    return {**existing.result_payload, "replayed": True}


def _void_record_action(
    db: Session,
    user_id: str,
    request: AssistantActionRequest,
    now: datetime,
) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    if not request.target_id:
        raise _field_error("targetId", "撤销记录必须提供 targetId")
    record = records_service.get_record(db, user_id, request.target_id)
    was_active = record.status == "active"
    updated = records_service.void_record(
        db,
        user_id,
        record.id,
        expected_version=request.expected_version,
        commit=False,
        now=now,
    )
    tz_name = get_user_timezone(db, user_id)
    kind = kinds_service.get_kind(db, updated.kind)
    metrics = records_service.metrics_for_records(db, [updated.id]).get(updated.id, [])
    full = records_service.record_full_dict(
        updated, kind=kind, metrics=metrics, tz_name=tz_name
    )
    card = blocks_service.record_card_props(
        updated, kind=kind, metrics=metrics, tz_name=tz_name
    )
    payload = {
        "action": "void_record",
        "status": "succeeded",
        "applied": was_active,
        "recordId": updated.id,
        "record": full,
        "card": card,
        "block": blocks_service.wrap_block("record_card", card),
    }
    normalized = {
        "action": "void_record",
        "recordId": updated.id,
        "expectedVersion": request.expected_version,
    }
    return payload, normalized, "record", updated.id


def _cancel_notification_action(
    db: Session,
    user_id: str,
    request: AssistantActionRequest,
    now: datetime,
) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    notification_id = request.notification_id or request.target_id
    if not notification_id:
        raise _field_error("notificationId", "取消提醒必须提供 notificationId")
    notification = db.get(Notification, notification_id)
    if notification is None or notification.user_id != user_id:
        raise APIError(404, "NOTIFICATION_NOT_FOUND", "提醒不存在")
    was_scheduled = notification.status == "scheduled"
    if notification.status == "scheduled":
        if request.expected_version is not None and notification.version != request.expected_version:
            raise APIError(
                409,
                "NOTIFICATION_VERSION_CONFLICT",
                "提醒已被修改，请刷新后重试",
                {"expectedVersion": f"当前版本为 {notification.version}"},
            )
        # Atomic conditional transition: a worker delivering at the same instant
        # either updates first (rowcount 0 -> "already sent") or sees cancelled.
        statement = update(Notification).where(
            Notification.id == notification.id,
            Notification.user_id == user_id,
            Notification.status == "scheduled",
        )
        if request.expected_version is not None:
            statement = statement.where(Notification.version == request.expected_version)
        claim = db.execute(
            statement.values(
                status="cancelled",
                cancelled_at=now,
                updated_at=now,
                version=Notification.version + 1,
            ).execution_options(synchronize_session=False)
        )
        if claim.rowcount != 1:
            db.rollback()
            fresh = db.get(Notification, notification.id)
            if fresh is None or fresh.user_id != user_id:
                raise APIError(404, "NOTIFICATION_NOT_FOUND", "提醒不存在")
            if fresh.status in {"sent", "read"}:
                raise APIError(409, "NOTIFICATION_ALREADY_SENT", "提醒已发送，无法取消")
            if fresh.status == "failed":
                raise APIError(409, "NOTIFICATION_NOT_CANCELLABLE", "该提醒投递失败，无需取消")
            if fresh.status == "scheduled":
                raise APIError(
                    409,
                    "NOTIFICATION_VERSION_CONFLICT",
                    "提醒已被修改，请刷新后重试",
                    {"expectedVersion": f"当前版本为 {fresh.version}"},
                )
            notification = fresh
            was_scheduled = False
        else:
            db.refresh(notification)
    elif notification.status in {"sent", "read"}:
        raise APIError(409, "NOTIFICATION_ALREADY_SENT", "提醒已发送，无法取消")
    elif notification.status == "failed":
        raise APIError(409, "NOTIFICATION_NOT_CANCELLABLE", "该提醒投递失败，无需取消")
    # already cancelled -> idempotent current state, no version bump.
    card = blocks_service.reminder_card_props(notification)
    public = notification_to_dict(notification)
    payload = {
        "action": "cancel_notification",
        "status": "succeeded",
        "applied": was_scheduled,
        "notificationId": notification.id,
        "notification": public,
        "card": card,
        "block": blocks_service.wrap_block("reminder_card", card),
    }
    normalized = {
        "action": "cancel_notification",
        "notificationId": notification.id,
        "expectedVersion": request.expected_version,
    }
    return payload, normalized, "notification", notification.id


def _load_pending(
    db: Session, user_id: str, request: AssistantActionRequest
) -> PendingAction:
    confirm_id = request.confirm_id or request.target_id
    if not confirm_id:
        raise _field_error("confirmId", "必须提供 confirmId")
    pending = db.get(PendingAction, confirm_id)
    if pending is None or pending.user_id != user_id:
        raise APIError(404, "CONFIRM_NOT_FOUND", "待确认操作不存在")
    return pending


def _expire_pending(db: Session, pending: PendingAction, now: datetime) -> None:
    if pending.status == "pending" and pending.expires_at <= now:
        pending.status = "expired"
        pending.updated_at = now
        pending.version = pending.version + 1
        db.add(pending)
        db.commit()
        db.refresh(pending)


def _confirm_pending_action(
    db: Session,
    user_id: str,
    request: AssistantActionRequest,
    now: datetime,
) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    pending = _load_pending(db, user_id, request)
    if pending.status == "pending" and pending.expires_at <= now:
        db.execute(
            update(PendingAction)
            .where(
                PendingAction.id == pending.id,
                PendingAction.user_id == user_id,
                PendingAction.status == "pending",
                PendingAction.expires_at <= now,
            )
            .values(status="expired", updated_at=now, version=PendingAction.version + 1)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        raise APIError(409, "CONFIRM_EXPIRED", "该确认已过期，未执行任何操作，请重新发起")
    if pending.status in {"executed", "confirmed"}:
        raise APIError(409, "CONFIRM_ALREADY_PROCESSED", "该确认已处理，无需重复操作")
    if pending.status == "cancelled":
        raise APIError(409, "CONFIRM_CANCELLED", "该确认已取消，无需重复操作")
    if pending.status == "expired":
        raise APIError(409, "CONFIRM_EXPIRED", "该确认已过期，未执行任何操作，请重新发起")
    if pending.action != "batch_void_records":
        raise APIError(409, "CONFIRM_UNSUPPORTED", "该确认动作暂不支持执行")

    target_ids = pending.target_ids if isinstance(pending.target_ids, list) else []
    expected_versions = (
        pending.expected_versions if isinstance(pending.expected_versions, dict) else {}
    )
    if not target_ids or len(target_ids) > 20:
        raise APIError(409, "CONFIRM_TARGET_CHANGED", "确认目标已变化，未执行任何撤销，请重新发起")

    # Atomically claim the pending action. Concurrent confirm/cancel requests
    # serialize on this row update; only one can observe rowcount == 1.
    claim = db.execute(
        update(PendingAction)
        .where(
            PendingAction.id == pending.id,
            PendingAction.user_id == user_id,
            PendingAction.status == "pending",
            PendingAction.version == pending.version,
            PendingAction.expires_at > now,
        )
        .values(
            status="executed",
            executed_at=now,
            updated_at=now,
            version=PendingAction.version + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        db.rollback()
        fresh = db.get(PendingAction, pending.id)
        if fresh is None or fresh.user_id != user_id:
            raise APIError(404, "CONFIRM_NOT_FOUND", "待确认操作不存在")
        if fresh.status == "pending" and fresh.expires_at <= now:
            db.execute(
                update(PendingAction)
                .where(
                    PendingAction.id == fresh.id,
                    PendingAction.status == "pending",
                    PendingAction.expires_at <= now,
                )
                .values(status="expired", updated_at=now, version=PendingAction.version + 1)
                .execution_options(synchronize_session=False)
            )
            db.commit()
            raise APIError(409, "CONFIRM_EXPIRED", "该确认已过期，未执行任何操作，请重新发起")
        if fresh.status == "cancelled":
            raise APIError(409, "CONFIRM_CANCELLED", "该确认已取消，无需重复操作")
        if fresh.status == "expired":
            raise APIError(409, "CONFIRM_EXPIRED", "该确认已过期，未执行任何操作，请重新发起")
        raise APIError(409, "CONFIRM_ALREADY_PROCESSED", "该确认已处理，无需重复操作")
    db.refresh(pending)

    records: list[Record] = []
    for record_id in target_ids:
        record = db.get(Record, record_id) if isinstance(record_id, str) else None
        expected = expected_versions.get(record_id)
        if (
            record is None
            or record.user_id != user_id
            or record.status != "active"
            or not isinstance(expected, int)
            or isinstance(expected, bool)
            or record.version != expected
        ):
            raise APIError(
                409,
                "CONFIRM_TARGET_CHANGED",
                "部分记录已发生变化或已撤销，本次未执行任何撤销，请重新发起",
            )
        records.append(record)

    tz_name = get_user_timezone(db, user_id)
    for record in records:
        changed = db.execute(
            update(Record)
            .where(
                Record.id == record.id,
                Record.user_id == user_id,
                Record.status == "active",
                Record.version == record.version,
            )
            .values(
                status="voided",
                deleted_at=now,
                updated_at=now,
                version=Record.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            # Raising here rolls back the claim and all other target voids.
            raise APIError(
                409,
                "CONFIRM_TARGET_CHANGED",
                "部分记录已发生变化或已撤销，本次未执行任何撤销，请重新发起",
            )
        db.refresh(record)
    db.flush()

    metrics_map = records_service.metrics_for_records(db, [r.id for r in records])
    full_records: list[dict[str, Any]] = []
    cards: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    for record in records:
        kind = kinds_service.get_kind(db, record.kind)
        metrics = metrics_map.get(record.id, [])
        full_records.append(
            records_service.record_full_dict(
                record, kind=kind, metrics=metrics, tz_name=tz_name
            )
        )
        card = blocks_service.record_card_props(
            record, kind=kind, metrics=metrics, tz_name=tz_name
        )
        cards.append(card)
        blocks.append(blocks_service.wrap_block("record_card", card))
    confirm = blocks_service.confirm_props(pending, now=now)
    payload = {
        "action": "confirm_pending_action",
        "status": "succeeded",
        "applied": True,
        "confirmId": pending.id,
        "confirm": confirm,
        "block": blocks_service.wrap_block("confirm", confirm),
        "recordIds": [r.id for r in records],
        "records": full_records,
        "cards": cards,
        "blocks": blocks,
    }
    normalized = {"action": "confirm_pending_action", "confirmId": pending.id}
    return payload, normalized, "pending_action", pending.id


def _cancel_pending_action(
    db: Session,
    user_id: str,
    request: AssistantActionRequest,
    now: datetime,
) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    pending = _load_pending(db, user_id, request)
    if pending.status in {"executed", "confirmed"}:
        raise APIError(409, "CONFIRM_ALREADY_PROCESSED", "该确认已处理，无法取消")
    was_pending = False
    if pending.status == "pending":
        if pending.expires_at <= now:
            db.execute(
                update(PendingAction)
                .where(
                    PendingAction.id == pending.id,
                    PendingAction.user_id == user_id,
                    PendingAction.status == "pending",
                    PendingAction.expires_at <= now,
                )
                .values(status="expired", updated_at=now, version=PendingAction.version + 1)
                .execution_options(synchronize_session=False)
            )
            db.refresh(pending)
        else:
            claim = db.execute(
                update(PendingAction)
                .where(
                    PendingAction.id == pending.id,
                    PendingAction.user_id == user_id,
                    PendingAction.status == "pending",
                    PendingAction.version == pending.version,
                    PendingAction.expires_at > now,
                )
                .values(
                    status="cancelled",
                    updated_at=now,
                    version=PendingAction.version + 1,
                )
                .execution_options(synchronize_session=False)
            )
            if claim.rowcount == 1:
                was_pending = True
                db.refresh(pending)
            else:
                db.rollback()
                fresh = db.get(PendingAction, pending.id)
                if fresh is None or fresh.user_id != user_id:
                    raise APIError(404, "CONFIRM_NOT_FOUND", "待确认操作不存在")
                if fresh.status in {"executed", "confirmed"}:
                    raise APIError(409, "CONFIRM_ALREADY_PROCESSED", "该确认已处理，无法取消")
                pending = fresh
    # already cancelled / expired -> idempotent current state, no facts touched.
    confirm = blocks_service.confirm_props(pending, now=now)
    payload = {
        "action": "cancel_pending_action",
        "status": "succeeded",
        "applied": was_pending,
        "confirmId": pending.id,
        "confirm": confirm,
        "block": blocks_service.wrap_block("confirm", confirm),
    }
    normalized = {"action": "cancel_pending_action", "confirmId": pending.id}
    return payload, normalized, "pending_action", pending.id


def execute_assistant_action(
    db: Session,
    user_id: str,
    payload: AssistantActionRequest | Mapping[str, Any] | None = None,
    *,
    now: datetime | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute an allowed button action with ownership, state and replay checks.

    Returns the response ``data`` payload. Replaying the same clientActionId with
    the same action/target returns the stored canonical result (``replayed`` true)
    without repeating any side effect. Reusing the id with a different target
    raises 409 ACTION_IDEMPOTENCY_CONFLICT. Facts + audit row commit atomically.
    """
    request = _as_request(payload, kwargs)
    action = request.action
    if action not in ALLOWED_ASSISTANT_ACTIONS:
        raise APIError(
            400,
            "UNSUPPORTED_ACTION",
            "不支持该操作",
            {"action": "只能使用服务端允许的动作"},
        )
    stamp = _now_utc(now)
    handler = {
        "void_record": _void_record_action,
        "cancel_notification": _cancel_notification_action,
        "confirm_pending_action": _confirm_pending_action,
        "cancel_pending_action": _cancel_pending_action,
    }[action]
    tool_name = f"action:{action}"
    # Normalize the target and check replays before any handler runs, so a
    # confirmed/executed pending action can still be replayed by the same
    # clientActionId without being rejected as "already processed".
    if action == "void_record":
        if not request.target_id:
            raise _field_error("targetId", "撤销记录必须提供 targetId")
        normalized_args: dict[str, Any] = {
            "action": action,
            "recordId": request.target_id,
            "expectedVersion": request.expected_version,
        }
    elif action == "cancel_notification":
        notification_id = request.notification_id or request.target_id
        if not notification_id:
            raise _field_error("notificationId", "取消提醒必须提供 notificationId")
        normalized_args = {
            "action": action,
            "notificationId": notification_id,
            "expectedVersion": request.expected_version,
        }
    else:
        confirm_id = request.confirm_id or request.target_id
        if not confirm_id:
            raise _field_error("confirmId", "必须提供 confirmId")
        normalized_args = {"action": action, "confirmId": confirm_id}
        if request.expected_version is not None:
            normalized_args["expectedVersion"] = request.expected_version
    arguments_hash = _fingerprint(normalized_args)
    existing = db.scalar(
        select(ToolExecution).where(
            ToolExecution.user_id == user_id,
            ToolExecution.tool_name == tool_name,
            ToolExecution.idempotency_key == request.client_action_id,
        )
    )
    if existing is not None:
        return _replay_payload(existing, user_id, action, arguments_hash)

    try:
        result_payload, _normalized, resource_type, resource_id = handler(
            db, user_id, request, stamp
        )
        return _finalize(
            db,
            user_id=user_id,
            action=action,
            request=request,
            normalized_args=normalized_args,
            arguments_hash=arguments_hash,
            result_payload=result_payload,
            result_resource_type=resource_type,
            result_resource_id=resource_id,
            now=stamp,
        )
    except APIError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


execute_action = execute_assistant_action
