from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models.records import Record, RecordMetric, RecordKind
from app.schemas.records import canonical_decimal_str
from app.schemas.stats import (
    Aggregation,
    GroupBy,
    StatsBucket,
    StatsFilters,
    StatsQuery,
    StatsRange,
    StatsResult,
)
from app.services import kinds as kinds_service
from app.services.time_utils import (
    day_end_exclusive_utc,
    day_start_utc,
    format_utc,
    get_zone,
    get_user_timezone,
    utc_now,
)
from app.services.units import format_display_value, unit_label

SIX_PLACES = Decimal("0.000001")
MAX_BUCKETS = 62
MAX_RANGE_DAYS_NONE = 3660

AGGREGATION_LABELS: dict[str, str] = {
    "sum": "合计",
    "average": "平均",
    "min": "最小值",
    "max": "最大值",
    "count": "记录数",
}


def _quantize(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 60
        result = value.quantize(SIX_PLACES, rounding=ROUND_HALF_UP)
    return Decimal(0) if result == 0 else result


def _decimal_str(value: Decimal) -> str:
    return canonical_decimal_str(_quantize(value)) or "0"


def _bucket_meta(day: date, group_by: GroupBy) -> tuple[str, str, date, date]:
    if group_by == "day":
        return day.isoformat(), day.isoformat(), day, day
    if group_by == "week":
        monday = day - timedelta(days=day.weekday())
        iso_year, iso_week, _ = monday.isocalendar()
        key = f"{iso_year}-W{iso_week:02d}"
        sunday = monday + timedelta(days=6)
        return key, key, monday, sunday
    if group_by == "month":
        first = date(day.year, day.month, 1)
        if day.month == 12:
            next_first = date(day.year + 1, 1, 1)
        else:
            next_first = date(day.year, day.month + 1, 1)
        last = next_first - timedelta(days=1)
        key = f"{day.year:04d}-{day.month:02d}"
        return key, key, first, last
    raise ValueError(f"unsupported group_by: {group_by}")


def _bucket_count(start: date, end: date, group_by: GroupBy) -> int:
    if group_by == "day":
        return (end - start).days + 1
    if group_by == "week":
        first_monday = start - timedelta(days=start.weekday())
        last_monday = end - timedelta(days=end.weekday())
        return (last_monday - first_monday).days // 7 + 1
    if group_by == "month":
        return (end.year - start.year) * 12 + (end.month - start.month) + 1
    return 1


def _as_query(
    params: StatsQuery | Mapping[str, Any] | None, kwargs: dict[str, Any]
) -> StatsQuery:
    if params is None:
        return StatsQuery(**kwargs)
    if isinstance(params, StatsQuery):
        if kwargs:
            raise TypeError("不能同时传入 StatsQuery 与额外关键字参数")
        return params
    if isinstance(params, Mapping):
        merged = dict(params)
        merged.update(kwargs)
        return StatsQuery(**merged)
    raise TypeError("params 必须是 StatsQuery 或映射")


def _metric_definition(
    kind: RecordKind | None, metric: str
) -> tuple[str | None, dict[str, Any] | None]:
    """Return (configured label, config dict) for primary or an extra metric."""
    if kind is None:
        return None, None
    schema = kind.schema_config or {}
    if metric == "primary":
        primary = schema.get("primary")
        if isinstance(primary, dict):
            label = primary.get("label")
            return (label if isinstance(label, str) and label else None), primary
        return None, None
    metrics = schema.get("metrics")
    if isinstance(metrics, list):
        for item in metrics:
            if isinstance(item, dict) and item.get("key") == metric:
                label = item.get("label")
                return (label if isinstance(label, str) and label else None), item
    return None, None


def _parse_conversions(stats_config: dict[str, Any]) -> dict[str, tuple[str, Decimal]]:
    raw = stats_config.get("unitConversions") if isinstance(stats_config, dict) else None
    result: dict[str, tuple[str, Decimal]] = {}
    if not isinstance(raw, dict):
        return result
    for source, spec in raw.items():
        if not isinstance(source, str) or not isinstance(spec, dict):
            continue
        target = spec.get("to")
        factor_raw = spec.get("factor")
        if not isinstance(target, str) or not target:
            continue
        try:
            if isinstance(factor_raw, bool):
                raise InvalidOperation
            factor = Decimal(str(factor_raw))
        except (InvalidOperation, ValueError, TypeError):
            raise APIError(
                500,
                "STATS_CONFIG_INVALID",
                "该种类的单位换算配置无效，暂时无法统计",
            ) from None
        if not factor.is_finite() or factor <= 0:
            raise APIError(
                500,
                "STATS_CONFIG_INVALID",
                "该种类的单位换算配置无效，暂时无法统计",
            )
        result[source] = (target, factor)
    return result


def parse_unit_conversions(
    stats_config: Mapping[str, Any] | None,
) -> dict[str, tuple[str, Decimal]]:
    """Public view of the catalog ``unitConversions`` parser.

    Other services (e.g. goals) reuse the exact same parsing/validation rules
    instead of maintaining a second interpretation of the kind config.
    """
    if not isinstance(stats_config, Mapping):
        return {}
    return _parse_conversions(dict(stats_config))


def _aggregate(values: list[Decimal], aggregation: Aggregation) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 60
        if aggregation == "sum":
            total = Decimal(0)
            for value in values:
                total += value
            return total
        if aggregation == "average":
            total = Decimal(0)
            for value in values:
                total += value
            return total / Decimal(len(values))
        if aggregation == "min":
            return min(values)
        if aggregation == "max":
            return max(values)
    raise ValueError(f"unsupported aggregation: {aggregation}")


def _format_structured(
    value: Decimal,
    aggregation: Aggregation,
    unit: str | None,
) -> str:
    numeric = _decimal_str(value) if aggregation != "count" else canonical_decimal_str(value) or "0"
    parsed = Decimal(numeric)
    return format_display_value(parsed, unit)


def query_stats(
    db: Session,
    user_id: str,
    params: StatsQuery | Mapping[str, Any] | None = None,
    *,
    now: datetime | None = None,
    **kwargs: Any,
) -> StatsResult:
    """Compute user-scoped, active-only aggregates with parameterized ORM queries.

    All inputs are strictly validated by StatsQuery; raw SQL/table/column/function
    names are never accepted. Timezone grouping uses the user's IANA timezone.
    """
    query = _as_query(params, kwargs)
    tz_name = get_user_timezone(db, user_id)
    tz = get_zone(tz_name)
    generated = utc_now()
    if now is not None:
        generated = (
            now.astimezone(UTC).replace(tzinfo=None) if now.tzinfo is not None else now
        )

    # Range size guard: reject oversized ranges instead of returning huge charts.
    bucket_count = _bucket_count(query.occurred_on_from, query.occurred_on_to, query.group_by)
    if query.group_by == "none":
        range_days = (query.occurred_on_to - query.occurred_on_from).days + 1
        if range_days > MAX_RANGE_DAYS_NONE:
            raise APIError(
                400,
                "STATS_RANGE_TOO_LARGE",
                f"统计时间范围过大（{range_days} 天），请缩小范围至 {MAX_RANGE_DAYS_NONE} 天以内",
            )
    elif bucket_count > MAX_BUCKETS:
        raise APIError(
            400,
            "STATS_RANGE_TOO_LARGE",
            f"统计范围过大，按当前分组会产生 {bucket_count} 个桶（最多 {MAX_BUCKETS} 个）；请缩小范围或改用更粗的分组",
        )

    kind = kinds_service.get_kind(db, query.kind) if query.kind else None
    schema_config = kind.schema_config if kind is not None and isinstance(kind.schema_config, dict) else {}
    stats_config = kind.stats_config if kind is not None and isinstance(kind.stats_config, dict) else {}
    default_chart = stats_config.get("defaultChart", "bar")
    if default_chart not in {"bar", "line", "pie"}:
        default_chart = "bar"

    aggregation: Aggregation = query.aggregation
    metric = query.metric
    range_label = "range"
    filters = StatsFilters(kind=query.kind, category=query.category)
    # The local date boundaries are translated to UTC instants in the user's tz.
    start_utc = day_start_utc(query.occurred_on_from, tz_name)
    end_utc = day_end_exclusive_utc(query.occurred_on_to, tz_name)

    base_conditions = [
        Record.user_id == user_id,
        Record.status == "active",
        Record.deleted_at.is_(None),
        Record.occurred_at >= start_utc,
        Record.occurred_at < end_utc,
        Record.occurred_on >= query.occurred_on_from,
        Record.occurred_on <= query.occurred_on_to,
    ]
    if query.kind is not None:
        base_conditions.append(Record.kind == query.kind)
    if query.category is not None:
        base_conditions.append(Record.category == query.category)

    rows: list[tuple[date, Decimal | None, str | None]]
    if aggregation == "count":
        statement = select(Record.occurred_on).where(*base_conditions)
        raw_rows = db.execute(statement).all()
        rows = [(row[0], None, None) for row in raw_rows]
    elif metric == "primary":
        statement = select(
            Record.occurred_on, Record.primary_value, Record.primary_unit
        ).where(
            *base_conditions,
            Record.primary_value.is_not(None),
            Record.primary_unit.is_not(None),
        )
        raw_rows = db.execute(statement).all()
        rows = [(row[0], row[1], row[2]) for row in raw_rows]
    else:
        statement = (
            select(
                Record.occurred_on,
                RecordMetric.numeric_value,
                RecordMetric.unit,
            )
            .join(RecordMetric, RecordMetric.record_id == Record.id)
            .where(
                *base_conditions,
                RecordMetric.metric_key == metric,
            )
        )
        raw_rows = db.execute(statement).all()
        rows = [(row[0], row[1], row[2]) for row in raw_rows]

    # Normalize legacy/naive SQLite values to Decimal explicitly.
    normalized_rows: list[tuple[date, Decimal, str]] = []
    for occurred_on, numeric, unit in rows:
        if occurred_on is None:
            continue
        if aggregation == "count":
            # Count contributes every active matching record, even without values.
            normalized_rows.append((occurred_on, Decimal(0), "record"))
            continue
        if numeric is None:
            continue
        value = numeric if isinstance(numeric, Decimal) else Decimal(str(numeric))
        if unit is None:
            continue
        normalized_rows.append((occurred_on, value, str(unit)))

    primary_label, primary_cfg = _metric_definition(kind, metric)
    kind_name = kind.name if kind is not None else None
    metric_label = (
        primary_label
        if primary_label
        else ("主数值" if metric == "primary" else metric)
    )

    if aggregation == "count":
        distinct_days = query.count_distinct == "day"
        metric_label = "活跃天数" if distinct_days else "记录数"
        empty = len(normalized_rows) == 0
        active_days = len({row[0] for row in normalized_rows})
        if empty:
            message = "该时间范围内没有符合条件的记录"
            return StatsResult(
                metric=metric,
                metricLabel=metric_label,
                kindName=kind_name,
                aggregation=aggregation,
                countDistinct=query.count_distinct,
                groupBy=query.group_by,
                filters=filters,
                value=None,
                displayValue="暂无数据",
                unit=None,
                unitLabel=None,
                recordCount=0,
                activeDays=0,
                empty=True,
                message=message,
                timezone=tz_name,
                range=StatsRange(from_=query.occurred_on_from.isoformat(), to=query.occurred_on_to.isoformat()),
                generatedAt=format_utc(generated) or "",
                defaultChart=default_chart,
                buckets=[],
            )
        unit_code = "day" if distinct_days else "record"
        grouped: dict[str, list[tuple[date, Decimal, str]]] = defaultdict(list)
        for row in normalized_rows:
            key = "all" if query.group_by == "none" else _bucket_meta(row[0], query.group_by)[0]
            grouped[key].append(row)
        buckets: list[StatsBucket] = []
        for key in sorted(grouped):
            bucket_rows = grouped[key]
            bucket_days = len({r[0] for r in bucket_rows})
            count_value = bucket_days if distinct_days else len(bucket_rows)
            if query.group_by == "none":
                label, from_text, to_text = "合计", query.occurred_on_from.isoformat(), query.occurred_on_to.isoformat()
            else:
                _key, label, first, last = _bucket_meta(bucket_rows[0][0], query.group_by)
                from_text, to_text = first.isoformat(), last.isoformat()
            buckets.append(
                StatsBucket(
                    key=key,
                    label=label,
                    from_=from_text,
                    to=to_text,
                    value=str(count_value),
                    displayValue=_format_structured(Decimal(count_value), aggregation, unit_code),
                    recordCount=len(bucket_rows),
                    activeDays=bucket_days,
                )
            )
        total_value = active_days if distinct_days else len(normalized_rows)
        return StatsResult(
            metric=metric,
            metricLabel=metric_label,
            kindName=kind_name,
            aggregation=aggregation,
            countDistinct=query.count_distinct,
            groupBy=query.group_by,
            filters=filters,
            value=str(total_value),
            displayValue=_format_structured(Decimal(total_value), aggregation, unit_code),
            unit=unit_code,
            unitLabel=unit_label(unit_code),
            recordCount=len(normalized_rows),
            activeDays=active_days,
            empty=False,
            message=None,
            timezone=tz_name,
            range=StatsRange(from_=query.occurred_on_from.isoformat(), to=query.occurred_on_to.isoformat()),
            generatedAt=format_utc(generated) or "",
            defaultChart=default_chart,
            buckets=buckets,
        )

    # Non-count aggregation over a primary or additional metric.
    conversions = _parse_conversions(stats_config)

    def convert(value: Decimal, unit: str) -> tuple[Decimal, str]:
        if unit in conversions:
            target, factor = conversions[unit]
            with localcontext() as ctx:
                ctx.prec = 60
                return value * factor, target
        return value, unit

    converted_rows: list[tuple[date, Decimal, str]] = []
    target_units: set[str] = set()
    for occurred_on, value, unit in normalized_rows:
        converted, target = convert(value, unit)
        converted_rows.append((occurred_on, converted, target))
        target_units.add(target)
    if len(target_units) > 1:
        codes = "、".join(sorted(target_units))
        raise APIError(
            400,
            "STATS_INCOMPATIBLE_UNITS",
            f"所选记录使用了无法合并的单位（{codes}），请缩小范围或统一单位后再统计",
            {"unit": f"单位不一致：{codes}"},
        )

    # Expected unit for empty results comes from catalog stats/units config only.
    expected_unit: str | None = None
    expected_cfg: dict[str, Any] | None = None
    if metric == "primary":
        expected_cfg = primary_cfg
    else:
        _label, expected_cfg = _metric_definition(kind, metric)
    if isinstance(expected_cfg, dict):
        candidate = expected_cfg.get("unit")
        if isinstance(candidate, str) and candidate:
            if candidate in conversions:
                expected_unit = conversions[candidate][0]
            else:
                expected_unit = candidate

    active_days = len({row[0] for row in converted_rows})
    if not converted_rows:
        message = "该时间范围内没有可统计的有效记录"
        return StatsResult(
            metric=metric,
            metricLabel=metric_label,
            kindName=kind_name,
            aggregation=aggregation,
            countDistinct=None,
            groupBy=query.group_by,
            filters=filters,
            value=None,
            displayValue="暂无数据",
            unit=expected_unit,
            unitLabel=unit_label(expected_unit),
            recordCount=0,
            activeDays=0,
            empty=True,
            message=message,
            timezone=tz_name,
            range=StatsRange(from_=query.occurred_on_from.isoformat(), to=query.occurred_on_to.isoformat()),
            generatedAt=format_utc(generated) or "",
            defaultChart=default_chart,
            buckets=[],
        )

    unit = next(iter(target_units))
    label = unit_label(unit)
    grouped = defaultdict(list)
    for row in converted_rows:
        key = "all" if query.group_by == "none" else _bucket_meta(row[0], query.group_by)[0]
        grouped[key].append(row)

    buckets = []
    for key in sorted(grouped):
        bucket_rows = grouped[key]
        values = [row[1] for row in bucket_rows]
        aggregated = _quantize(_aggregate(values, aggregation))
        if query.group_by == "none":
            b_label, from_text, to_text = "合计", query.occurred_on_from.isoformat(), query.occurred_on_to.isoformat()
        else:
            _key, b_label, first, last = _bucket_meta(bucket_rows[0][0], query.group_by)
            from_text, to_text = first.isoformat(), last.isoformat()
        buckets.append(
            StatsBucket(
                key=key,
                label=b_label,
                from_=from_text,
                to=to_text,
                value=canonical_decimal_str(aggregated) or "0",
                displayValue=format_display_value(aggregated, unit),
                recordCount=len(bucket_rows),
                activeDays=len({r[0] for r in bucket_rows}),
            )
        )

    overall = _quantize(_aggregate([row[1] for row in converted_rows], aggregation))
    return StatsResult(
        metric=metric,
        metricLabel=metric_label,
        kindName=kind_name,
        aggregation=aggregation,
        countDistinct=None,
        groupBy=query.group_by,
        filters=filters,
        value=canonical_decimal_str(overall) or "0",
        displayValue=format_display_value(overall, unit),
        unit=unit,
        unitLabel=label,
        recordCount=len(converted_rows),
        activeDays=active_days,
        empty=False,
        message=None,
        timezone=tz_name,
        range=StatsRange(from_=query.occurred_on_from.isoformat(), to=query.occurred_on_to.isoformat()),
        generatedAt=format_utc(generated) or "",
        defaultChart=default_chart,
        buckets=buckets,
    )
