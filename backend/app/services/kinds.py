from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import utc_now
from app.models.records import RecordKind
from app.services.time_utils import format_utc


def _catalog_entry(kind: RecordKind) -> dict[str, Any]:
    return {
        "code": kind.code,
        "name": kind.name,
        "schemaConfig": kind.schema_config or {},
        "statsConfig": kind.stats_config or {},
        "isBuiltin": kind.is_builtin,
        "version": kind.version,
        "createdAt": format_utc(kind.created_at),
        "updatedAt": format_utc(kind.updated_at),
    }


def _compact_entry(kind: RecordKind) -> dict[str, Any]:
    """Catalog summary shaped for the model / list_record_kinds tool."""
    schema = kind.schema_config or {}
    stats = kind.stats_config or {}
    return {
        "code": kind.code,
        "name": kind.name,
        "primary": schema.get("primary"),
        "metrics": schema.get("metrics", []),
        "fields": schema.get("fields", []),
        "categories": schema.get("categories", []),
        "defaultStats": stats,
    }


def get_kind(db: Session, code: str) -> RecordKind | None:
    return db.get(RecordKind, code)


def list_kinds(db: Session) -> list[RecordKind]:
    return list(db.scalars(select(RecordKind).order_by(RecordKind.code.asc())))


def list_kind_dicts(db: Session) -> list[dict[str, Any]]:
    return [_catalog_entry(kind) for kind in list_kinds(db)]


def kind_to_dict(kind: RecordKind) -> dict[str, Any]:
    return _catalog_entry(kind)


def list_compact_kinds(db: Session) -> list[dict[str, Any]]:
    return [_compact_entry(kind) for kind in list_kinds(db)]


# Builtin seeds are configuration data only. They are inserted lazily by the
# idempotent helper below and are never hard-coded as business branches.
BUILTIN_KIND_SEEDS: tuple[dict[str, Any], ...] = (
    {
        "code": "exercise",
        "name": "运动",
        "schema_config": {
            "primary": {
                "key": "duration_minutes",
                "label": "时长",
                "unit": "minute",
                "unitOptions": ["minute", "hour"],
            },
            "metrics": [
                {"key": "distance_km", "label": "距离", "unit": "km"},
                {"key": "calories", "label": "热量", "unit": "kcal"},
            ],
            "fields": [
                {"key": "exercises", "type": "string_list", "label": "运动项目", "required": False},
                {"key": "note", "type": "text", "label": "备注", "required": False},
            ],
            "categories": ["有氧", "力量", "拉伸"],
        },
        "stats_config": {
            "defaultMetric": "primary",
            "defaultAggregation": "sum",
            "defaultRange": "this_week",
            "supportedAggregations": ["sum", "average", "count", "min", "max"],
            "defaultChart": "bar",
            "unitConversions": {"hour": {"to": "minute", "factor": 60}},
        },
    },
    {
        "code": "expense",
        "name": "支出",
        "schema_config": {
            "primary": {
                "key": "amount",
                "label": "金额",
                "unit": "CNY",
                "unitOptions": ["CNY"],
            },
            "metrics": [],
            "fields": [
                {"key": "merchant", "type": "text", "label": "商家", "required": False},
                {"key": "note", "type": "text", "label": "备注", "required": False},
            ],
            "categories": ["零食", "餐饮", "交通", "购物", "居住", "其他"],
        },
        "stats_config": {
            "defaultMetric": "primary",
            "defaultAggregation": "sum",
            "defaultRange": "this_month",
            "supportedAggregations": ["sum", "average", "count", "min", "max"],
            "defaultChart": "bar",
            "unitConversions": {},
        },
    },
    {
        "code": "sleep",
        "name": "睡眠",
        "schema_config": {
            "primary": {
                "key": "duration_hours",
                "label": "时长",
                "unit": "hour",
                "unitOptions": ["hour", "minute"],
            },
            "metrics": [],
            "fields": [
                {"key": "note", "type": "text", "label": "备注", "required": False},
            ],
            "categories": [],
            "sleepAttribution": "wake_day",
        },
        "stats_config": {
            "defaultMetric": "primary",
            "defaultAggregation": "sum",
            "defaultRange": "this_week",
            "supportedAggregations": ["sum", "average", "count", "min", "max"],
            "defaultChart": "bar",
            "unitConversions": {},
        },
    },
    {
        "code": "reflection",
        "name": "感想",
        "schema_config": {
            # No primary value and no numeric metrics: a reflection is free text.
            "metrics": [],
            "fields": [
                {"key": "content", "type": "text", "label": "正文", "required": True},
            ],
            "categories": [],
        },
        "stats_config": {
            "defaultMetric": "primary",
            "defaultAggregation": "count",
            "defaultRange": "this_month",
            "supportedAggregations": ["count"],
            "defaultChart": "bar",
            "unitConversions": {},
        },
    },
)


def seed_builtin_kinds(db: Session, *, commit: bool = True) -> list[RecordKind]:
    """Idempotently insert builtin catalog rows; existing rows are never overwritten.

    Only call from tests, demo seed scripts or controlled migrations -- never
    automatically from application startup against a real production database.
    """
    now = utc_now()
    result: list[RecordKind] = []
    changed = False
    for seed in BUILTIN_KIND_SEEDS:
        existing = db.get(RecordKind, seed["code"])
        if existing is not None:
            result.append(existing)
            continue
        kind = RecordKind(
            code=seed["code"],
            name=seed["name"],
            schema_config=deepcopy(seed["schema_config"]),
            stats_config=deepcopy(seed["stats_config"]),
            is_builtin=True,
            version=1,
            created_at=now,
            updated_at=now,
        )
        db.add(kind)
        result.append(kind)
        changed = True
    if changed and commit:
        db.commit()
        for kind in result:
            db.refresh(kind)
    elif changed:
        db.flush()
    return result


# Backwards-friendly alias for callers that prefer "ensure".
ensure_builtin_kinds = seed_builtin_kinds
