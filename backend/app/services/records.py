from __future__ import annotations

import base64
import binascii
import json
from copy import deepcopy
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models.base import new_uuid, utc_now
from app.models.chat import ChatMessage
from app.models.records import Record, RecordKind, RecordMetric
from app.schemas.records import (
    METRIC_KEY_PATTERN,
    UNIT_CODE_PATTERN,
    MetricInput,
    RecordCreate,
    RecordUpdate,
)
from app.services import kinds as kinds_service
from app.services.time_utils import (
    combine_local,
    format_utc,
    get_user_timezone,
    local_date,
    local_time_str,
    parse_local_time,
)

import re

_METRIC_KEY_RE = re.compile(METRIC_KEY_PATTERN)
_UNIT_RE = re.compile(UNIT_CODE_PATTERN)

RecordStatusFilter = Literal["active", "voided", "all"]


def _validation_error(fields: dict[str, str], message: str = "记录数据校验失败") -> APIError:
    return APIError(400, "VALIDATION_ERROR", message, fields)


def _kind_display_name(kind: RecordKind | None, kind_code: str) -> str:
    if kind is not None and kind.name:
        return kind.name
    return kind_code


def _kind_primary_key(kind: RecordKind | None) -> str | None:
    if kind is None:
        return None
    schema = kind.schema_config or {}
    primary = schema.get("primary")
    if isinstance(primary, dict):
        key = primary.get("key")
        if isinstance(key, str) and key:
            return key
    return None


def _allowed_units(config: dict[str, Any]) -> list[str]:
    allowed: list[str] = []
    unit = config.get("unit")
    if isinstance(unit, str) and unit:
        allowed.append(unit)
    options = config.get("unitOptions")
    if isinstance(options, list):
        for option in options:
            if isinstance(option, str) and option and option not in allowed:
                allowed.append(option)
    return allowed


def _validate_declared_data_fields(
    kind: RecordKind | None, data: dict[str, Any]
) -> None:
    if kind is None:
        return
    schema = kind.schema_config or {}
    field_defs = schema.get("fields")
    if not isinstance(field_defs, list):
        return
    for definition in field_defs:
        if not isinstance(definition, dict):
            continue
        key = definition.get("key")
        if not isinstance(key, str) or not key:
            continue
        field_type = definition.get("type", "string")
        required = bool(definition.get("required", False))
        present = key in data and data[key] is not None
        if required and not present:
            raise _validation_error({f"data.{key}": "该明细为必填项"})
        if not present:
            continue
        value = data[key]
        if field_type == "string_list":
            if not isinstance(value, list) or len(value) > 30 or any(
                not isinstance(item, str) or len(item) > 100 for item in value
            ):
                raise _validation_error(
                    {f"data.{key}": "必须是字符串列表，最多 30 项、每项不超过 100 字符"}
                )
        elif field_type in {"text", "string"}:
            if not isinstance(value, str):
                raise _validation_error({f"data.{key}": "必须是字符串"})
            if len(value) > (4000 if field_type == "text" else 200):
                raise _validation_error({f"data.{key}": "文本过长"})
        elif field_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise _validation_error({f"data.{key}": "必须是数值"})
        elif field_type == "boolean":
            if not isinstance(value, bool):
                raise _validation_error({f"data.{key}": "必须是布尔值"})


def validate_record_payload_against_kind(
    kind: RecordKind | None,
    kind_code: str,
    *,
    primary_value: Decimal | None,
    primary_unit: str | None,
    metrics: list[tuple[str, Decimal, str]],
    data: dict[str, Any],
    field_prefix: str = "",
) -> None:
    """Validate kind-specific rules from schema_config (unknown kinds are generic)."""
    prefix = field_prefix
    primary_key = _kind_primary_key(kind)
    schema = kind.schema_config if kind is not None else {}
    primary_cfg = schema.get("primary") if isinstance(schema, dict) else None

    if (primary_value is None) != (primary_unit is None):
        raise _validation_error(
            {
                f"{prefix}primaryValue": "主数值与主单位必须同时提供或同时为空",
                f"{prefix}primaryUnit": "主数值与主单位必须同时提供或同时为空",
            }
        )

    if primary_value is not None:
        if not primary_value.is_finite():
            raise _validation_error({f"{prefix}primaryValue": "主数值必须是有限十进制数"})
        if primary_unit is None or not _UNIT_RE.fullmatch(primary_unit):
            raise _validation_error({f"{prefix}primaryUnit": "主单位必须是合法的单位代码"})
        if isinstance(primary_cfg, dict):
            allowed = _allowed_units(primary_cfg)
            if allowed and primary_unit not in allowed:
                raise _validation_error(
                    {f"{prefix}primaryUnit": f"主单位必须是 {'、'.join(allowed)} 之一"}
                )
        if kind_code == "expense" and primary_value < 0:
            raise _validation_error({f"{prefix}primaryValue": "支出金额不能为负数"})

    declared_metrics: dict[str, dict[str, Any]] = {}
    metrics_declared = False
    if isinstance(schema, dict) and isinstance(schema.get("metrics"), list):
        metrics_declared = True
        for item in schema["metrics"]:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                declared_metrics[item["key"]] = item

    seen: set[str] = set()
    for index, (key, value, unit) in enumerate(metrics):
        base = f"{prefix}metrics[{index}]."
        if key == "primary" or (primary_key is not None and key == primary_key):
            raise _validation_error(
                {f"{base}key": "额外指标不能重复记录主数值"}
            )
        if key in seen:
            raise _validation_error({f"{base}key": "同一记录内指标 key 不能重复"})
        seen.add(key)
        if not _METRIC_KEY_RE.fullmatch(key):
            raise _validation_error(
                {f"{base}key": "指标 key 只能使用小写字母、数字、下划线，且以字母开头"}
            )
        if not _UNIT_RE.fullmatch(unit):
            raise _validation_error({f"{base}unit": "指标单位必须是合法的单位代码"})
        if not value.is_finite():
            raise _validation_error({f"{base}value": "指标数值必须是有限十进制数"})
        if kind is not None and metrics_declared:
            declared = declared_metrics.get(key)
            if declared is None:
                raise _validation_error(
                    {f"{base}key": "该种类未在目录中登记此指标"}
                )
            declared_units = _allowed_units(declared)
            if declared_units and unit not in declared_units:
                raise _validation_error(
                    {f"{base}unit": f"指标单位必须是 {'、'.join(declared_units)} 之一"}
                )

    if kind_code == "expense":
        for index, (_key, value, _unit) in enumerate(metrics):
            if value < 0:
                raise _validation_error({f"{prefix}metrics[{index}].value": "金额指标不能为负数"})

    _validate_declared_data_fields(kind, data)


def _to_utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _normalize_reference_time(reference_time: datetime | None) -> datetime:
    if reference_time is None:
        return utc_now()
    if reference_time.tzinfo is not None:
        return _to_utc_naive(reference_time)


def resolve_occurred_at(
    *,
    occurred_on: date,
    local_time: str | None,
    reference_time: datetime,
    tz_name: str,
) -> tuple[datetime, date]:
    """Apply PRD 5.2: explicit time uses local conversion; date-only rules apply."""
    if local_time is not None:
        occurred_at = combine_local(occurred_on, parse_local_time(local_time), tz_name)
        computed = local_date(occurred_at, tz_name)
        if computed != occurred_on:
            raise _validation_error({"occurredOn": "本地日期与时间换算不一致，请检查时区"})
        return occurred_at, computed
    reference_local_date = local_date(reference_time, tz_name)
    if occurred_on == reference_local_date:
        occurred_at = reference_time
    else:
        occurred_at = combine_local(occurred_on, time(12, 0), tz_name)
    computed = local_date(occurred_at, tz_name)
    if computed != occurred_on:
        raise _validation_error({"occurredOn": "无法在用户时区中确定该日期，请检查时区"})
    return occurred_at, computed


def _format_occurred_at(value: datetime) -> str:
    return format_utc(value) or ""


def record_tags(record: Record) -> list[str]:
    """Readable tags for a record card: tags / exercises / category fallback."""
    data = record.data if isinstance(record.data, dict) else {}
    raw: Any = None
    if isinstance(data.get("tags"), list):
        raw = data["tags"]
    elif isinstance(data.get("exercises"), list):
        raw = data["exercises"]
    elif isinstance(record.category, str) and record.category.strip():
        raw = [record.category]
    tags: list[str] = []
    for item in raw or []:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        text = text[:64]
        if text not in tags:
            tags.append(text)
        if len(tags) >= 12:
            break
    return tags


def metrics_for_records(
    db: Session, record_ids: list[str]
) -> dict[str, list[RecordMetric]]:
    result: dict[str, list[RecordMetric]] = {rid: [] for rid in record_ids}
    if not record_ids:
        return result
    rows = db.scalars(
        select(RecordMetric)
        .where(RecordMetric.record_id.in_(record_ids))
        .order_by(RecordMetric.record_id.asc(), RecordMetric.metric_key.asc())
    )
    for row in rows:
        result.setdefault(row.record_id, []).append(row)
    return result


def get_record(db: Session, user_id: str, record_id: str) -> Record:
    record = db.get(Record, record_id)
    if record is None or record.user_id != user_id:
        raise APIError(404, "RECORD_NOT_FOUND", "记录不存在")
    return record


def _normalize_filters(
    *,
    kind: str | None,
    kind_code: str | None,
) -> str | None:
    return kind_code if kind_code is not None else kind


def _encode_cursor(record: Record) -> str:
    raw = json.dumps(
        {"occurredAt": _format_occurred_at(record.occurred_at), "id": record.id},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        occurred_at = datetime.strptime(payload["occurredAt"], "%Y-%m-%dT%H:%M:%S.%fZ")
        record_id = payload["id"]
        if not isinstance(record_id, str) or not record_id:
            raise ValueError
        return occurred_at, record_id
    except (KeyError, ValueError, TypeError, binascii.Error, UnicodeError):
        raise APIError(400, "INVALID_CURSOR", "分页游标无效，请重新加载列表") from None


def list_records(
    db: Session,
    user_id: str,
    *,
    kind: str | None = None,
    category: str | None = None,
    occurred_on_from: date | None = None,
    occurred_on_to: date | None = None,
    status: RecordStatusFilter = "active",
    limit: int = 20,
    cursor: str | None = None,
) -> tuple[list[Record], str | None]:
    """List the current user's records newest-first with an opaque cursor."""
    if limit < 1 or limit > 50:
        raise _validation_error({"limit": "limit 必须在 1 到 50 之间"})
    if status not in {"active", "voided", "all"}:
        raise _validation_error({"status": "status 必须是 active、voided 或 all"})
    if occurred_on_from and occurred_on_to and occurred_on_from > occurred_on_to:
        raise _validation_error({"occurredOnFrom": "开始日期不能晚于结束日期"})
    stmt = select(Record).where(Record.user_id == user_id)
    if status != "all":
        stmt = stmt.where(Record.status == status)
    if kind is not None:
        stmt = stmt.where(Record.kind == kind)
    if category is not None:
        stmt = stmt.where(Record.category == category)
    if occurred_on_from is not None:
        stmt = stmt.where(Record.occurred_on >= occurred_on_from)
    if occurred_on_to is not None:
        stmt = stmt.where(Record.occurred_on <= occurred_on_to)
    if cursor:
        cursor_time, cursor_id = _decode_cursor(cursor)
        stmt = stmt.where(
            (Record.occurred_at < cursor_time)
            | ((Record.occurred_at == cursor_time) & (Record.id < cursor_id))
        )
    stmt = stmt.order_by(Record.occurred_at.desc(), Record.id.desc()).limit(limit + 1)
    rows = list(db.scalars(stmt))
    next_cursor: str | None = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = _encode_cursor(rows[-1])
    return rows, next_cursor


def _validate_source_message(
    db: Session, user_id: str, source_message_id: str | None
) -> ChatMessage | None:
    if source_message_id is None:
        return None
    message = db.get(ChatMessage, source_message_id)
    if message is None or message.user_id != user_id:
        raise _validation_error(
            {"sourceMessageId": "来源消息不存在或不属于当前用户"}
        )
    return message


def create_record(
    db: Session,
    user_id: str,
    payload: RecordCreate,
    *,
    source_message_id: str | None = None,
    reference_time: datetime | None = None,
    require_source: bool = True,
    commit: bool = True,
) -> Record:
    """Create a generic record + optional metrics atomically for the current user.

    source_message_id is passed by the trusted tool/calling layer (never by the
    model). AI writes must carry it; future non-chat imports may opt out with
    require_source=False.
    """
    if require_source and not source_message_id:
        raise _validation_error({"sourceMessageId": "AI 写入必须关联来源消息"})
    source_message = _validate_source_message(db, user_id, source_message_id)
    input_snapshot = payload.model_dump()
    # Validate against the kind catalog first so no partial row is flushed.
    kind = kinds_service.get_kind(db, payload.kind)
    validate_record_payload_against_kind(
        kind,
        payload.kind,
        primary_value=payload.primary_value,
        primary_unit=payload.primary_unit,
        metrics=[(m.key, m.value, m.unit) for m in payload.metrics],
        data=payload.data,
    )
    if payload.primary_value is not None and payload.primary_unit is None:
        raise _validation_error({"primaryUnit": "提供主数值时必须同时提供主单位"})
    if payload.primary_value is None and payload.primary_unit is not None:
        raise _validation_error({"primaryValue": "提供主单位时必须同时提供主数值"})

    tz_name = get_user_timezone(db, user_id)
    now = utc_now()
    anchor = reference_time or (source_message.created_at if source_message else now)
    anchor = _to_utc_naive(anchor)
    occurred_at, occurred_on = resolve_occurred_at(
        occurred_on=payload.occurred_on,
        local_time=payload.local_time,
        reference_time=anchor,
        tz_name=tz_name,
    )

    record = Record(
        id=new_uuid(),
        user_id=user_id,
        kind=payload.kind,
        occurred_at=occurred_at,
        occurred_on=occurred_on,
        title=payload.title,
        category=payload.category,
        primary_value=payload.primary_value,
        primary_unit=payload.primary_unit,
        data=deepcopy(payload.data),
        source_message_id=source_message_id,
        status="active",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(record)
    try:
        db.flush()
        for metric in payload.metrics:
            db.add(
                RecordMetric(
                    record_id=record.id,
                    metric_key=metric.key,
                    numeric_value=metric.value,
                    unit=metric.unit,
                    created_at=now,
                    updated_at=now,
                )
            )
        db.flush()
    except Exception:
        db.rollback()
        raise
    if commit:
        db.commit()
        db.refresh(record)
    return record


def update_record(
    db: Session,
    user_id: str,
    record_id: str,
    payload: RecordUpdate,
    *,
    reference_time: datetime | None = None,
    commit: bool = True,
) -> Record:
    """Patch an active record with optimistic version checking."""
    record = get_record(db, user_id, record_id)
    if record.status != "active":
        raise APIError(
            409,
            "RECORD_VOIDED",
            "已撤销的记录不能修改，请重新记录",
        )
    if record.version != payload.expected_version:
        raise APIError(
            409,
            "RECORD_VERSION_CONFLICT",
            "记录已被修改，请刷新后重试",
            {"expectedVersion": f"当前版本为 {record.version}，期望版本为 {payload.expected_version}"},
        )
    fields = payload.model_fields_set
    data_fields = fields - {"expected_version"}
    if not data_fields:
        return record

    tz_name = get_user_timezone(db, user_id)
    now = utc_now()
    kind = kinds_service.get_kind(db, record.kind)
    existing_metrics = metrics_for_records(db, [record.id]).get(record.id, [])
    existing_metric_tuples = [
        (m.metric_key, Decimal(m.numeric_value), m.unit) for m in existing_metrics
    ]

    new_title = payload.title if "title" in fields else record.title
    if new_title is None or not new_title.strip():
        raise _validation_error({"title": "标题不能为空"})
    new_title = new_title.strip()
    if len(new_title) > 200:
        raise _validation_error({"title": "标题不能超过 200 字符"})

    if "category" in fields:
        new_category = payload.category
        if new_category is not None:
            new_category = new_category.strip() or None
    else:
        new_category = record.category

    new_primary_value = (
        payload.primary_value if "primary_value" in fields else record.primary_value
    )
    new_primary_unit = (
        payload.primary_unit if "primary_unit" in fields else record.primary_unit
    )
    if (new_primary_value is None) != (new_primary_unit is None):
        raise _validation_error(
            {
                "primaryValue": "主数值与主单位必须同时提供或同时清空",
                "primaryUnit": "主数值与主单位必须同时提供或同时清空",
            }
        )

    new_data = (
        deepcopy(payload.data) if "data" in fields and payload.data is not None else deepcopy(record.data)
    )

    if "metrics" in fields:
        if payload.metrics is None:
            raise _validation_error({"metrics": "metrics 不能为 null，清空请传 []"})
        new_metrics: list[tuple[str, Decimal, str]] = [
            (m.key, m.value, m.unit) for m in payload.metrics
        ]
    else:
        new_metrics = existing_metric_tuples

    validate_record_payload_against_kind(
        kind,
        record.kind,
        primary_value=new_primary_value,
        primary_unit=new_primary_unit,
        metrics=new_metrics,
        data=new_data,
    )

    new_occurred_at = record.occurred_at
    new_occurred_on = record.occurred_on
    if "occurred_on" in fields or "local_time" in fields:
        if "occurred_on" in fields:
            if payload.occurred_on is None:
                raise _validation_error({"occurredOn": "occurredOn 不能为 null"})
            target_day = payload.occurred_on
            if payload.local_time is not None:
                new_occurred_at, new_occurred_on = resolve_occurred_at(
                    occurred_on=target_day,
                    local_time=payload.local_time,
                    reference_time=reference_time or now,
                    tz_name=tz_name,
                )
            else:
                anchor = reference_time or now
                anchor = _to_utc_naive(anchor)
                new_occurred_at, new_occurred_on = resolve_occurred_at(
                    occurred_on=target_day,
                    local_time=None,
                    reference_time=anchor,
                    tz_name=tz_name,
                )
        elif payload.local_time is not None:
            new_occurred_at, new_occurred_on = resolve_occurred_at(
                occurred_on=record.occurred_on,
                local_time=payload.local_time,
                reference_time=reference_time or now,
                tz_name=tz_name,
            )

    record.title = new_title
    record.category = new_category
    record.primary_value = new_primary_value
    record.primary_unit = new_primary_unit
    record.data = new_data
    record.occurred_at = new_occurred_at
    record.occurred_on = new_occurred_on
    record.version = record.version + 1
    record.updated_at = now

    try:
        if "metrics" in fields:
            db.execute(delete(RecordMetric).where(RecordMetric.record_id == record.id))
            db.flush()
            for key, value, unit in new_metrics:
                db.add(
                    RecordMetric(
                        record_id=record.id,
                        metric_key=key,
                        numeric_value=value,
                        unit=unit,
                        created_at=now,
                        updated_at=now,
                    )
                )
        db.add(record)
        db.flush()
    except Exception:
        db.rollback()
        raise
    if commit:
        db.commit()
        db.refresh(record)
    return record


def void_record(
    db: Session,
    user_id: str,
    record_id: str,
    *,
    expected_version: int | None = None,
    reason: str | None = None,
    commit: bool = True,
    now: datetime | None = None,
) -> Record:
    """Soft-void an active record. Repeated void returns the current voided state.

    Metrics and source_message_id are preserved for audit; the version increments
    once. Voiding is irreversible in P0 (no restore path).
    """
    record = get_record(db, user_id, record_id)
    if record.status == "voided":
        return record
    if expected_version is not None and record.version != expected_version:
        raise APIError(
            409,
            "RECORD_VERSION_CONFLICT",
            "记录已被修改，请刷新后重试",
            {"expectedVersion": f"当前版本为 {record.version}，期望版本为 {expected_version}"},
        )
    now = now or utc_now()
    record.status = "voided"
    record.deleted_at = now
    record.updated_at = now
    record.version = record.version + 1
    try:
        db.add(record)
        db.flush()
    except Exception:
        db.rollback()
        raise
    if commit:
        db.commit()
        db.refresh(record)
    return record


def record_full_dict(
    record: Record,
    *,
    kind: RecordKind | None,
    metrics: list[RecordMetric] | None = None,
    tz_name: str = "Asia/Shanghai",
) -> dict[str, Any]:
    """Full editable record representation (camelCase)."""
    metric_rows = metrics if metrics is not None else []
    data = record.data if isinstance(record.data, dict) else {}
    return {
        "id": record.id,
        "kind": record.kind,
        "kindName": _kind_display_name(kind, record.kind),
        "title": record.title,
        "occurredOn": record.occurred_on.isoformat(),
        "occurredAt": _format_occurred_at(record.occurred_at),
        "localTime": local_time_str(record.occurred_at, tz_name),
        "category": record.category,
        "primaryValue": canonical_decimal_or_none(record.primary_value),
        "primaryUnit": record.primary_unit,
        "data": deepcopy(data),
        "metrics": [
            {
                "key": row.metric_key,
                "value": canonical_decimal_or_none(row.numeric_value),
                "unit": row.unit,
            }
            for row in metric_rows
        ],
        "status": record.status,
        "version": record.version,
        "sourceMessageId": record.source_message_id,
        "createdAt": _format_occurred_at(record.created_at),
        "updatedAt": _format_occurred_at(record.updated_at),
        "deletedAt": format_utc(record.deleted_at),
    }


def canonical_decimal_or_none(value: Decimal | None) -> str | None:
    from app.schemas.records import canonical_decimal_str

    return canonical_decimal_str(value)


def get_record_full(
    db: Session, user_id: str, record_id: str
) -> tuple[Record, dict[str, Any]]:
    record = get_record(db, user_id, record_id)
    kind = kinds_service.get_kind(db, record.kind)
    metrics = metrics_for_records(db, [record.id]).get(record.id, [])
    tz_name = get_user_timezone(db, user_id)
    return record, record_full_dict(
        record, kind=kind, metrics=metrics, tz_name=tz_name
    )
