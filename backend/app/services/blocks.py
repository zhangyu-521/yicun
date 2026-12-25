from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models.base import new_uuid, utc_now
from app.models.chat import AssistantBlock, ChatMessage
from app.models.goals import Goal
from app.models.notifications import Notification, PendingAction
from app.models.records import Record, RecordKind, RecordMetric
from app.schemas.blocks import (
    BLOCK_MODELS,
    BLOCK_SCHEMA_VERSION,
    BLOCK_TYPES,
    MAX_BLOCKS_PER_REPLY,
    MAX_BLOCK_PROPS_BYTES,
    MONTH_PATTERN,
    RECORD_CARD_CONTENT_MAX_LENGTH,
    CalendarProps,
    ChartProps,
    ConfirmProps,
    RecordCardProps,
    ReminderCardProps,
    StatCardProps,
    SuggestionChipsProps,
)
from app.schemas.records import canonical_decimal_str
from app.schemas.stats import StatsResult
from app.services import goals as goals_service
from app.services import kinds as kinds_service
from app.services import records as records_service
from app.services.time_utils import (
    format_local_display,
    format_utc,
    get_user_timezone,
    local_time_str,
)
from app.services.units import format_display_value, unit_label

logger = logging.getLogger(__name__)

ALLOWED_BLOCK_TYPES = BLOCK_TYPES
REFERENCE_BLOCK_TYPES = frozenset({"record_card", "reminder_card", "confirm", "goal_card"})
RECORD_CARD_TASKS_MAX_ITEMS = 20
RECORD_CARD_TASK_MAX_LENGTH = 200


class BlockValidationError(ValueError):
    """A non-sensitive, machine-readable block rejection reason."""

    def __init__(self, reason: str, message: str = "块数据无效") -> None:
        self.reason = reason
        self.message = message
        super().__init__(f"{reason}: {message}")


def _serialize_props(props: Mapping[str, Any]) -> str:
    try:
        return json.dumps(
            props,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        raise BlockValidationError("props_not_serializable", "块数据无法序列化") from None


def _validate_type(block_type: str, raw_props: Mapping[str, Any]) -> dict[str, Any]:
    model = BLOCK_MODELS.get(block_type)
    if model is None:
        raise BlockValidationError("unknown_block_type", "未注册的块类型")
    if not isinstance(raw_props, Mapping):
        raise BlockValidationError("invalid_props", "块 props 必须是对象")
    try:
        validated = model.model_validate(dict(raw_props))
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ()) if isinstance(part, str))
        raise BlockValidationError(
            "invalid_props",
            f"块字段校验失败：{location or 'props'}",
        ) from None
    dumped = validated.model_dump(by_alias=True, mode="json")
    encoded = _serialize_props(dumped).encode("utf-8")
    if len(encoded) > MAX_BLOCK_PROPS_BYTES:
        raise BlockValidationError("props_too_large", "块 props 序列化后超过 16KB")
    return dumped


def wrap_block(block_type: str, props: Mapping[str, Any]) -> dict[str, Any]:
    """Return the wire envelope for a block; caller must pass validated props."""
    return {
        "type": block_type,
        "schemaVersion": BLOCK_SCHEMA_VERSION,
        "props": dict(props),
    }


# ---------------------------------------------------------------------------
# Canonical builders
# ---------------------------------------------------------------------------

def record_card_tasks(record: Record) -> list[str]:
    """Return read-only task lines derived only from ``record.data["tasks"]``.

    Only string items are kept; each is stripped, blank items are dropped, the
    list is capped at 20 and each line at 200 characters.  Any other ``data``
    keys are never copied into the card.
    """
    data = record.data if isinstance(record.data, dict) else {}
    raw = data.get("tasks")
    if not isinstance(raw, list):
        return []
    tasks: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()[:RECORD_CARD_TASK_MAX_LENGTH].strip()
        if not text:
            continue
        tasks.append(text)
        if len(tasks) >= RECORD_CARD_TASKS_MAX_ITEMS:
            break
    return tasks


def record_card_content(record: Record) -> str:
    """Return read-only reflection prose derived only from ``data["content"]``.

    Only ``kind == "reflection"`` records expose prose.  The value is stripped,
    capped at 2000 characters for the card, and every other ``data`` key (or a
    non-string/non-reflection ``content``) is ignored so arbitrary record data
    can never leak into the card.
    """
    if record.kind != "reflection":
        return ""
    data = record.data if isinstance(record.data, dict) else {}
    raw = data.get("content")
    if not isinstance(raw, str):
        return ""
    return raw.strip()[:RECORD_CARD_CONTENT_MAX_LENGTH].strip()


def record_card_props(
    record: Record,
    *,
    kind: RecordKind | None = None,
    metrics: Sequence[RecordMetric] = (),
    tz_name: str = "Asia/Shanghai",
) -> dict[str, Any]:
    """Build canonical record_card props from trusted database rows only."""
    kind_name = kind.name if kind is not None and kind.name else record.kind
    schema = kind.schema_config if kind is not None and isinstance(kind.schema_config, dict) else {}
    metric_labels: dict[str, str] = {}
    raw_metrics_cfg = schema.get("metrics")
    if isinstance(raw_metrics_cfg, list):
        for item in raw_metrics_cfg:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                label = item.get("label")
                if isinstance(label, str) and label:
                    metric_labels[item["key"]] = label

    primary: dict[str, Any] | None = None
    if record.primary_value is not None and record.primary_unit is not None:
        primary = {
            "value": canonical_decimal_str(record.primary_value) or "0",
            "unit": record.primary_unit,
            "display": format_display_value(Decimal(record.primary_value), record.primary_unit),
        }
    metric_props: list[dict[str, Any]] = []
    for row in sorted(metrics, key=lambda m: m.metric_key):
        value = Decimal(row.numeric_value)
        metric_props.append(
            {
                "key": row.metric_key,
                "label": metric_labels.get(row.metric_key, row.metric_key),
                "value": canonical_decimal_str(value) or "0",
                "unit": row.unit,
                "display": format_display_value(value, row.unit),
            }
        )
    if record.status == "active":
        actions = [
            {"name": "edit_record", "label": "修改", "style": "default"},
            {"name": "void_record", "label": "撤销", "style": "danger"},
        ]
    else:
        actions = []
    raw = {
        "id": record.id,
        "recordId": record.id,
        "kind": record.kind,
        "kindName": kind_name,
        "title": record.title,
        "tags": records_service.record_tags(record),
        "occurredOn": record.occurred_on.isoformat(),
        "category": record.category,
        "primary": primary,
        "metrics": metric_props,
        "tasks": record_card_tasks(record),
        "content": record_card_content(record),
        "status": record.status,
        "version": record.version,
        "updatedAt": format_utc(record.updated_at),
        "actions": actions,
    }
    return _validate_type("record_card", raw)


def build_record_card(
    db: Session,
    record: Record,
    *,
    user_id: str | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Query catalog/metrics and return canonical record_card props for a record."""
    owner = user_id if user_id is not None else record.user_id
    kind = kinds_service.get_kind(db, record.kind)
    metrics = records_service.metrics_for_records(db, [record.id]).get(record.id, [])
    tz = tz_name or get_user_timezone(db, owner)
    return record_card_props(record, kind=kind, metrics=metrics, tz_name=tz)


def build_record_card_block(
    db: Session,
    record: Record,
    *,
    user_id: str | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    return wrap_block("record_card", build_record_card(db, record, user_id=user_id, tz_name=tz_name))


GOAL_CARD_GOAL_KEYS = (
    "id",
    "title",
    "type",
    "status",
    "startOn",
    "targetOn",
    "recurrence",
    "metric",
    "progress",
    "createdAt",
    "updatedAt",
    "version",
)


def goal_card_props(goal_view: Mapping[str, Any]) -> dict[str, Any]:
    """Build canonical goal_card props from a trusted GoalView dict.

    The card carries a compact GoalView subset (``description`` and
    ``milestones`` are not rendered by the card and are left out so props stay
    inside the 16KB block cap).  Extra keys are dropped, never trusted.
    """
    goal = goal_view.get("goal") if isinstance(goal_view.get("goal"), Mapping) else goal_view
    raw = {"goal": {key: goal.get(key) for key in GOAL_CARD_GOAL_KEYS}}
    return _validate_type("goal_card", raw)


def build_goal_card_block(goal_view: Mapping[str, Any]) -> dict[str, Any]:
    return wrap_block("goal_card", goal_card_props(goal_view))


def build_goal_card(
    db: Session,
    goal: Goal,
    *,
    now: datetime | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Query live progress for a goal row and return canonical goal_card props."""
    view = goals_service.goal_view(db, goal, now=now, tz_name=tz_name)
    return goal_card_props(view)


def build_goal_card_block_for_goal(
    db: Session,
    goal: Goal,
    *,
    now: datetime | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    return wrap_block(
        "goal_card", build_goal_card(db, goal, now=now, tz_name=tz_name)
    )


def reminder_card_props(
    notification: Notification,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build canonical reminder_card props from a trusted Notification row."""
    tz_name = notification.timezone or "Asia/Shanghai"
    try:
        display_time = format_local_display(notification.deliver_at, tz_name)
    except ValueError:
        display_time = format_local_display(notification.deliver_at, "Asia/Shanghai")
    if notification.status == "scheduled":
        actions = [
            {"name": "edit_notification", "label": "修改时间", "style": "default"},
            {"name": "cancel_notification", "label": "取消提醒", "style": "danger"},
        ]
    else:
        actions = []
    raw = {
        "notificationId": notification.id,
        "title": notification.title,
        "body": notification.body or "",
        "deliverAt": format_utc(notification.deliver_at),
        "timezone": tz_name,
        "displayTime": display_time,
        "status": notification.status,
        "version": notification.version,
        "actions": actions,
    }
    return _validate_type("reminder_card", raw)


def build_reminder_card_block(notification: Notification) -> dict[str, Any]:
    return wrap_block("reminder_card", reminder_card_props(notification))


def confirm_props(
    pending: PendingAction,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build canonical confirm props; an expired pending action renders expired."""
    current = now or utc_now()
    if current.tzinfo is not None:
        current = current.replace(tzinfo=None)
    effective_status = pending.status
    if pending.status == "pending" and pending.expires_at <= current:
        effective_status = "expired"
    if pending.action == "batch_void_records":
        title = "确认撤销记录"
        confirm_label = "确认撤销"
        if not pending.summary:
            summary = f"将一次撤销 {len(pending.target_ids)} 条记录"
        else:
            summary = pending.summary
    else:
        title = "请确认操作"
        confirm_label = "确认"
        summary = pending.summary or "该操作需要你的确认"
    raw = {
        "confirmId": pending.id,
        "title": title,
        "summary": summary,
        "confirmLabel": confirm_label,
        "cancelLabel": "取消",
        "expiresAt": format_utc(pending.expires_at),
        "status": effective_status,
    }
    return _validate_type("confirm", raw)


def build_confirm_block(pending: PendingAction, *, now: datetime | None = None) -> dict[str, Any]:
    return wrap_block("confirm", confirm_props(pending, now=now))


def suggestion_chips_props(
    suggestions: Iterable[Mapping[str, Any] | tuple[str, str] | list[str]],
) -> dict[str, Any]:
    items: list[dict[str, str]] = []
    for item in suggestions:
        if isinstance(item, Mapping):
            items.append({"label": item.get("label"), "prompt": item.get("prompt")})
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            items.append({"label": item[0], "prompt": item[1]})
        else:
            raise BlockValidationError("invalid_props", "suggestion 必须是 {label,prompt}")
    return _validate_type("suggestion_chips", {"suggestions": items})


def build_suggestion_chips_block(
    suggestions: Iterable[Mapping[str, Any] | tuple[str, str] | list[str]],
) -> dict[str, Any]:
    return wrap_block("suggestion_chips", suggestion_chips_props(suggestions))


# ---------------------------------------------------------------------------
# DB-aware validation / canonicalization
# ---------------------------------------------------------------------------

def _reference_id(props: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = props.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _goal_reference_id(props: Mapping[str, Any]) -> str | None:
    goal = props.get("goal")
    if isinstance(goal, Mapping):
        value = goal.get("id")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return _reference_id(props, "goalId", "id")


def validate_or_build_block(
    block_type: str,
    props: Any,
    *,
    db: Session | None = None,
    user_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate props strictly and return canonical props.

    When db + user_id are supplied, reference blocks (record_card, reminder_card,
    confirm, goal_card) ignore model-supplied display fields and are rebuilt
    exclusively from the current user's database rows. Missing/foreign references
    are rejected uniformly with BlockValidationError("reference_not_found").
    """
    if not isinstance(block_type, str) or block_type not in BLOCK_MODELS:
        raise BlockValidationError("unknown_block_type", "未注册的块类型")
    if not isinstance(props, Mapping):
        raise BlockValidationError("invalid_props", "块 props 必须是对象")
    raw: Mapping[str, Any] = props
    if db is not None and user_id is not None and block_type in REFERENCE_BLOCK_TYPES:
        if block_type == "record_card":
            record_id = _reference_id(props, "recordId", "id")
            if record_id is None:
                raise BlockValidationError("missing_reference", "record_card 缺少 recordId")
            record = db.get(Record, record_id)
            if record is None or record.user_id != user_id:
                raise BlockValidationError("reference_not_found", "引用记录不存在")
            raw = build_record_card(db, record, user_id=user_id)
        elif block_type == "reminder_card":
            notification_id = _reference_id(props, "notificationId", "id")
            if notification_id is None:
                raise BlockValidationError("missing_reference", "reminder_card 缺少 notificationId")
            notification = db.get(Notification, notification_id)
            if notification is None or notification.user_id != user_id:
                raise BlockValidationError("reference_not_found", "引用提醒不存在")
            raw = reminder_card_props(notification)
        elif block_type == "goal_card":
            goal_id = _goal_reference_id(props)
            if goal_id is None:
                raise BlockValidationError("missing_reference", "goal_card 缺少 goal.id")
            goal = db.get(Goal, goal_id)
            if goal is None or goal.user_id != user_id:
                raise BlockValidationError("reference_not_found", "引用目标不存在")
            raw = {"goal": goals_service.goal_card_goal(db, goal, now=now)}
        else:
            confirm_id = _reference_id(props, "confirmId", "id")
            if confirm_id is None:
                raise BlockValidationError("missing_reference", "confirm 缺少 confirmId")
            pending = db.get(PendingAction, confirm_id)
            if pending is None or pending.user_id != user_id:
                raise BlockValidationError("reference_not_found", "待确认动作不存在")
            raw = confirm_props(pending, now=now)
    return _validate_type(block_type, raw)


def build_block(
    block_type: str,
    props: Any,
    *,
    db: Session | None = None,
    user_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate/canonicalize props and return a full block envelope."""
    normalized = validate_or_build_block(block_type, props, db=db, user_id=user_id, now=now)
    return wrap_block(block_type, normalized)


def sanitize_blocks(
    raw_blocks: Any,
    *,
    db: Session | None = None,
    user_id: str | None = None,
    max_blocks: int = MAX_BLOCKS_PER_REPLY,
    model_proposed: bool = False,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Drop unknown/invalid blocks while keeping valid ones (max 8 by default).

    For untrusted model-proposed blocks pass model_proposed=True (or use
    sanitize_model_blocks): stat_card/chart/calendar snapshots are rejected and
    reference blocks are rebuilt from the database. Logs only block type/index and
    a non-sensitive reason code, never raw props or user content.
    """
    if not isinstance(raw_blocks, (list, tuple)):
        return []
    limit = max(1, min(int(max_blocks), MAX_BLOCKS_PER_REPLY))
    result: list[dict[str, Any]] = []
    for index, item in enumerate(raw_blocks):
        if len(result) >= limit:
            logger.warning("dropped assistant block index=%s reason=max_blocks_exceeded", index)
            continue
        safe_type = "invalid"
        try:
            if not isinstance(item, Mapping):
                raise BlockValidationError("invalid_block", "块必须是对象")
            block_type = item.get("type")
            props = item.get("props")
            if isinstance(block_type, str) and block_type in BLOCK_MODELS:
                safe_type = block_type
            if not isinstance(block_type, str) or block_type not in BLOCK_MODELS:
                raise BlockValidationError("unknown_block_type", "未注册的块类型")
            if model_proposed and block_type in {"stat_card", "chart", "calendar"}:
                raise BlockValidationError("snapshot_block_not_allowed", "模型不能直接提供统计快照块")
            schema_version = item.get("schemaVersion", BLOCK_SCHEMA_VERSION)
            if schema_version != BLOCK_SCHEMA_VERSION:
                raise BlockValidationError("unsupported_schema_version", "不兼容的块协议版本")
            if not isinstance(props, Mapping):
                raise BlockValidationError("invalid_props", "块 props 必须是对象")
            normalized = validate_or_build_block(
                block_type, props, db=db, user_id=user_id, now=now
            )
            result.append(wrap_block(block_type, normalized))
        except BlockValidationError as exc:
            logger.warning(
                "dropped assistant block index=%s type=%s reason=%s",
                index,
                safe_type,
                exc.reason,
            )
            continue
    return result


def sanitize_model_blocks(
    raw_blocks: Any,
    *,
    db: Session | None,
    user_id: str | None,
    max_blocks: int = MAX_BLOCKS_PER_REPLY,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    return sanitize_blocks(
        raw_blocks,
        db=db,
        user_id=user_id,
        max_blocks=max_blocks,
        model_proposed=True,
        now=now,
    )


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def _verify_assistant_message(db: Session, user_id: str, message_id: str) -> ChatMessage:
    message = db.get(ChatMessage, message_id)
    if message is None or message.user_id != user_id:
        raise APIError(404, "MESSAGE_NOT_FOUND", "消息不存在")
    if message.role != "assistant":
        raise APIError(400, "INVALID_MESSAGE", "结构化块只能属于助手消息")
    return message


def create_assistant_block(
    db: Session,
    user_id: str,
    message_id: str,
    position: int,
    block_type: str,
    props: Any,
    *,
    commit: bool = True,
    now: datetime | None = None,
) -> AssistantBlock:
    """Validate and persist one canonical block for an owned assistant message."""
    _verify_assistant_message(db, user_id, message_id)
    if not isinstance(position, int) or isinstance(position, bool) or position < 0:
        raise APIError(400, "VALIDATION_ERROR", "块位置必须是非负整数", {"position": "必须是非负整数"})
    try:
        normalized = validate_or_build_block(
            block_type, props, db=db, user_id=user_id, now=now
        )
    except BlockValidationError as exc:
        raise APIError(
            400,
            "INVALID_BLOCK",
            "该内容块无效，已拒绝保存",
            {"block": exc.reason},
        ) from None
    duplicate = db.scalar(
        select(AssistantBlock.id).where(
            AssistantBlock.message_id == message_id,
            AssistantBlock.position == position,
        )
    )
    if duplicate is not None:
        raise APIError(409, "BLOCK_POSITION_CONFLICT", "该消息的块位置已被占用")
    stamp = utc_now()
    block = AssistantBlock(
        id=new_uuid(),
        user_id=user_id,
        message_id=message_id,
        position=position,
        type=block_type,
        props=normalized,
        created_at=stamp,
        updated_at=stamp,
    )
    db.add(block)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise APIError(409, "BLOCK_POSITION_CONFLICT", "该消息的块位置已被占用") from None
    if commit:
        db.commit()
        db.refresh(block)
    return block


def persist_blocks(
    db: Session,
    user_id: str,
    message_id: str,
    blocks: Iterable[Mapping[str, Any]],
    *,
    commit: bool = True,
    now: datetime | None = None,
) -> list[AssistantBlock]:
    """Validate and persist already-built blocks in order; rolls back on any error.

    Unlike sanitize_blocks, this is for trusted serverside blocks: any invalid
    block aborts the whole batch so persisted replies never contain bad blocks.
    """
    _verify_assistant_message(db, user_id, message_id)
    rows: list[AssistantBlock] = []
    stamp = utc_now()
    try:
        positions = set(
            db.scalars(
                select(AssistantBlock.position).where(
                    AssistantBlock.message_id == message_id
                )
            )
        )
        for position, item in enumerate(blocks):
            if not isinstance(item, Mapping):
                raise BlockValidationError("invalid_block", "块必须是对象")
            block_type = item.get("type")
            props = item.get("props")
            if not isinstance(block_type, str):
                raise BlockValidationError("unknown_block_type", "未注册的块类型")
            normalized = validate_or_build_block(
                block_type, props, db=db, user_id=user_id, now=now
            )
            if position in positions:
                raise BlockValidationError("position_conflict", "块位置已被占用")
            row = AssistantBlock(
                id=new_uuid(),
                user_id=user_id,
                message_id=message_id,
                position=position,
                type=block_type,
                props=normalized,
                created_at=stamp,
                updated_at=stamp,
            )
            db.add(row)
            rows.append(row)
        db.flush()
    except BlockValidationError as exc:
        db.rollback()
        raise APIError(400, "INVALID_BLOCK", "内容块无效，已拒绝保存", {"block": exc.reason}) from None
    except IntegrityError:
        db.rollback()
        raise APIError(409, "BLOCK_POSITION_CONFLICT", "该消息的块位置已被占用") from None
    except Exception:
        db.rollback()
        raise
    if commit:
        db.commit()
        for row in rows:
            db.refresh(row)
    return rows


def list_blocks_for_message(
    db: Session, user_id: str, message_id: str
) -> list[AssistantBlock]:
    message = db.get(ChatMessage, message_id)
    if message is None or message.user_id != user_id:
        raise APIError(404, "MESSAGE_NOT_FOUND", "消息不存在")
    return list(
        db.scalars(
            select(AssistantBlock)
            .where(
                AssistantBlock.user_id == user_id,
                AssistantBlock.message_id == message_id,
            )
            .order_by(AssistantBlock.position.asc())
        )
    )


def block_to_dict(block: AssistantBlock) -> dict[str, Any]:
    return {
        "id": block.id,
        "type": block.type,
        "schemaVersion": BLOCK_SCHEMA_VERSION,
        "props": block.props,
    }


# ---------------------------------------------------------------------------
# Stats-backed snapshot blocks (stat_card / chart / calendar)
# ---------------------------------------------------------------------------

def _stats_to_dict(stats: StatsResult | Mapping[str, Any] | Any) -> dict[str, Any]:
    if isinstance(stats, StatsResult):
        return stats.to_dict()
    if isinstance(stats, Mapping):
        return dict(stats)
    to_dict = getattr(stats, "to_dict", None)
    if callable(to_dict):
        return dict(to_dict())
    model_dump = getattr(stats, "model_dump", None)
    if callable(model_dump):
        return dict(model_dump(by_alias=True, mode="json"))
    raise BlockValidationError("invalid_stats", "统计结果无效")


def _period_from_stats(stats: Mapping[str, Any]) -> dict[str, str]:
    range_info = stats.get("range") or {}
    return {
        "from": range_info.get("from", ""),
        "to": range_info.get("to", ""),
        "timezone": stats.get("timezone", "Asia/Shanghai"),
    }


def _title_prefix(stats: Mapping[str, Any]) -> str:
    filters = stats.get("filters") or {}
    category = filters.get("category")
    if isinstance(category, str) and category:
        return category
    kind_name = stats.get("kindName")
    if isinstance(kind_name, str) and kind_name:
        return kind_name
    kind = filters.get("kind")
    if isinstance(kind, str) and kind:
        return kind
    return ""


def _aggregation_base(stats: Mapping[str, Any]) -> str:
    aggregation = stats.get("aggregation")
    metric_label = stats.get("metricLabel") or "记录数"
    if aggregation == "count":
        return "活跃天数" if stats.get("countDistinct") == "day" else "记录数"
    if aggregation == "sum":
        return f"{metric_label}合计"
    if aggregation == "average":
        return f"平均{metric_label}"
    if aggregation == "min":
        return f"{metric_label}最小值"
    if aggregation == "max":
        return f"{metric_label}最大值"
    return str(metric_label)


def stat_card_props(
    stats: StatsResult | Mapping[str, Any],
    *,
    title: str | None = None,
) -> dict[str, Any]:
    s = _stats_to_dict(stats)
    prefix = _title_prefix(s)
    base = _aggregation_base(s)
    computed_title = title or (f"{prefix} · {base}" if prefix else base)
    empty = bool(s.get("empty"))
    record_count = int(s.get("recordCount", 0))
    active_days = int(s.get("activeDays", 0))
    if empty:
        subtitle = s.get("message") or "暂无数据"
    else:
        subtitle = f"共 {record_count} 条有效记录，分布在 {active_days} 天"
    raw = {
        "title": computed_title,
        "value": s.get("value"),
        "displayValue": s.get("displayValue") or "暂无数据",
        "unit": s.get("unit"),
        "unitLabel": s.get("unitLabel"),
        "metric": s.get("metric") or "primary",
        "metricLabel": s.get("metricLabel") or "记录数",
        "aggregation": s.get("aggregation") or "count",
        "countDistinct": s.get("countDistinct"),
        "period": _period_from_stats(s),
        "generatedAt": s.get("generatedAt"),
        "subtitle": subtitle,
        "recordCount": record_count,
        "activeDays": active_days,
        "empty": empty,
        "message": s.get("message") if empty else None,
    }
    return _validate_type("stat_card", raw)


def build_stat_card_block(
    stats: StatsResult | Mapping[str, Any], *, title: str | None = None
) -> dict[str, Any]:
    return wrap_block("stat_card", stat_card_props(stats, title=title))


def chart_props(
    stats: StatsResult | Mapping[str, Any],
    *,
    chart_type: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    s = _stats_to_dict(stats)
    if chart_type is None:
        candidate = s.get("defaultChart", "bar")
        chart_type = candidate if candidate in {"bar", "line", "pie"} else "bar"
    if chart_type not in {"bar", "line", "pie"}:
        raise BlockValidationError("invalid_chart_type", "chartType 必须是 bar、line 或 pie")
    empty = bool(s.get("empty"))
    prefix = _title_prefix(s)
    metric_label = s.get("metricLabel") or "记录数"
    if chart_type == "pie":
        chart_base = f"{metric_label}占比"
    elif chart_type == "line":
        chart_base = f"{metric_label}趋势"
    elif s.get("groupBy") == "none":
        chart_base = f"{metric_label}合计"
    else:
        chart_base = f"{metric_label}分布"
    computed_title = title or (f"{prefix} · {chart_base}" if prefix else chart_base)
    labels: list[str] = []
    points: list[dict[str, str]] = []
    for bucket in s.get("buckets") or []:
        value = bucket.get("value")
        if value is None:
            continue
        label = str(bucket.get("label") or bucket.get("key") or "")
        labels.append(label)
        points.append(
            {
                "label": label,
                "value": value,
                "displayValue": str(bucket.get("displayValue") or value),
            }
        )
    if not empty and not points:
        # Defensive: a non-empty stats result with no plottable buckets is empty.
        empty = True
    raw = {
        "chartType": chart_type,
        "title": computed_title,
        "labels": labels,
        "series": [
            {
                "name": metric_label,
                "unit": s.get("unit"),
                "data": points,
            }
        ],
        "unit": s.get("unit"),
        "unitLabel": s.get("unitLabel"),
        "metric": s.get("metric") or "primary",
        "metricLabel": metric_label,
        "aggregation": s.get("aggregation") or "count",
        "period": _period_from_stats(s),
        "generatedAt": s.get("generatedAt"),
        "total": s.get("value") if not empty else None,
        "empty": empty,
        "message": (s.get("message") or "暂无可绘制的数据") if empty else None,
        "recordCount": int(s.get("recordCount", 0)) if not empty else 0,
    }
    return _validate_type("chart", raw)


def build_chart_block(
    stats: StatsResult | Mapping[str, Any],
    *,
    chart_type: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    return wrap_block("chart", chart_props(stats, chart_type=chart_type, title=title))


def _calendar_level(value: Decimal, max_abs: Decimal) -> int:
    if value == 0 or max_abs == 0:
        return 1
    ratio = abs(value) / max_abs
    if ratio <= Decimal("0.25"):
        return 1
    if ratio <= Decimal("0.5"):
        return 2
    if ratio <= Decimal("0.75"):
        return 3
    return 4


def calendar_props(
    stats: StatsResult | Mapping[str, Any],
    *,
    month: str | None = None,
) -> dict[str, Any]:
    s = _stats_to_dict(stats)
    if s.get("groupBy") != "day":
        raise BlockValidationError("calendar_requires_day_buckets", "日历块需要按日分组的统计结果")
    if month is None:
        month = str((s.get("range") or {}).get("from", ""))[:7]
    if not isinstance(month, str) or not MONTH_PATTERN.fullmatch(month):
        raise BlockValidationError("invalid_month", "month 必须是 YYYY-MM")
    empty_stats = bool(s.get("empty"))
    unit = s.get("unit")
    aggregation = s.get("aggregation") or "count"
    raw_buckets = [
        b for b in (s.get("buckets") or []) if str(b.get("key", "")).startswith(month) and b.get("value") is not None
    ]
    parsed: list[tuple[dict[str, Any], Decimal]] = []
    for bucket in raw_buckets:
        try:
            numeric = Decimal(str(bucket["value"]))
        except Exception:
            continue
        parsed.append((bucket, numeric))
    max_abs = max((abs(value) for _bucket, value in parsed), default=Decimal(0))
    days: list[dict[str, Any]] = []
    for bucket, value in parsed:
        day_date = str(bucket.get("key") or bucket.get("label"))
        try:
            date.fromisoformat(day_date)
        except ValueError:
            continue
        display = str(bucket.get("displayValue") or format_display_value(value, unit))
        days.append(
            {
                "date": day_date,
                "value": str(bucket.get("value")),
                "display": display,
                "level": _calendar_level(value, max_abs),
            }
        )
    days.sort(key=lambda item: item["date"])
    empty = not days
    record_count = sum(int(bucket.get("recordCount", 0)) for bucket, _v in parsed)
    legend = [
        {"level": 0, "label": "无记录"},
        {"level": 1, "label": "较少"},
        {"level": 2, "label": "中等"},
        {"level": 3, "label": "较多"},
        {"level": 4, "label": "最多"},
    ]
    raw = {
        "month": month,
        "timezone": s.get("timezone", "Asia/Shanghai"),
        "metric": s.get("metric") or "primary",
        "metricLabel": s.get("metricLabel") or "记录数",
        "unit": unit,
        "unitLabel": s.get("unitLabel"),
        "aggregation": aggregation,
        "days": days,
        "legend": legend,
        "generatedAt": s.get("generatedAt"),
        "empty": empty,
        "message": (s.get("message") or "该月份没有记录") if empty else None,
        "recordCount": 0 if empty else (record_count if not empty_stats else record_count),
    }
    if empty_stats:
        raw["recordCount"] = 0
    return _validate_type("calendar", raw)


def build_calendar_block(
    stats: StatsResult | Mapping[str, Any],
    *,
    month: str | None = None,
) -> dict[str, Any]:
    return wrap_block("calendar", calendar_props(stats, month=month))


def build_stats_blocks(
    stats: StatsResult | Mapping[str, Any],
    *,
    chart_type: str | None = None,
    include_calendar: bool | None = None,
    stat_title: str | None = None,
    chart_title: str | None = None,
) -> list[dict[str, Any]]:
    """Build suggested canonical stat_card + chart (+ calendar) blocks from query_stats."""
    s = _stats_to_dict(stats)
    blocks: list[dict[str, Any]] = [
        wrap_block("stat_card", stat_card_props(stats, title=stat_title))
    ]
    group_by = s.get("groupBy", "none")
    if group_by in {"day", "week", "month"}:
        blocks.append(
            wrap_block(
                "chart",
                chart_props(stats, chart_type=chart_type, title=chart_title),
            )
        )
    range_from = str((s.get("range") or {}).get("from", ""))
    range_to = str((s.get("range") or {}).get("to", ""))
    same_month = bool(range_from) and range_from[:7] == range_to[:7]
    want_calendar = include_calendar if include_calendar is not None else (
        group_by == "day" and same_month
    )
    if want_calendar:
        if group_by != "day":
            raise BlockValidationError("calendar_requires_day_buckets", "日历块需要按日分组的统计结果")
        blocks.append(wrap_block("calendar", calendar_props(stats, month=range_from[:7])))
    return blocks
