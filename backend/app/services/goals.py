"""Goal service: CRUD with optimistic versioning and real-time progress.

Progress is never stored.  It is derived on read from the user's own active
records whose ``occurred_on`` falls inside the goal's current period, using
``Decimal`` arithmetic only (no floats).  All dates are the user's local
calendar dates via ``UserSetting.timezone``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models.base import new_uuid, utc_now
from app.models.goals import Goal
from app.models.records import Record
from app.schemas.goals import (
    GOAL_STATUS_FILTERS,
    GOAL_STATUSES,
    GoalCreate,
    GoalMetric,
    GoalUpdate,
    GoalView,
)
from app.schemas.records import canonical_decimal_str
from app.services import kinds as kinds_service
from app.services import stats as stats_service
from app.services.time_utils import format_utc, get_user_timezone, local_date
from app.services.units import canonical_unit_code

SIX_PLACES = Decimal("0.000001")
GOAL_NOT_FOUND_MESSAGE = "目标不存在"
GOAL_CONFLICT_MESSAGE = "目标已被修改，请刷新后重试"

# Semantic fallback for standard time units.  Builtin ``sleep`` offers
# hour/minute in its primary ``unitOptions`` but ships an empty
# ``unitConversions`` map, so a goal on minutes/hours must still be able to
# convert records without relying on a catalog edit.  Configured conversions
# always take precedence over these defaults.
_FALLBACK_UNIT_CONVERSIONS: dict[str, tuple[str, Decimal]] = {
    "hour": ("minute", Decimal(60)),
}

_STATUS_ORDER: dict[str, int] = {
    "active": 0,
    "paused": 1,
    "achieved": 2,
    "abandoned": 3,
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return utc_now()
    if now.tzinfo is not None:
        return now.astimezone(UTC).replace(tzinfo=None)
    return now


def _validation_error(fields: dict[str, str], message: str = "目标数据校验失败") -> APIError:
    return APIError(400, "VALIDATION_ERROR", message, fields)


def _quantize_six(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 60
        result = value.quantize(SIX_PLACES, rounding=ROUND_HALF_UP)
    return Decimal(0) if result == 0 else result


def _decimal_str(value: Decimal) -> str:
    return canonical_decimal_str(_quantize_six(value)) or "0"


def _as_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        parsed = Decimal(str(value))
    except Exception:
        return None
    return parsed if parsed.is_finite() else None


def _kind_unit_config(
    db: Session, kind_code: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the kind's (schema_config, stats_config) as plain dicts."""
    if not isinstance(kind_code, str) or not kind_code:
        return {}, {}
    kind = kinds_service.get_kind(db, kind_code)
    schema = (
        kind.schema_config
        if kind is not None and isinstance(kind.schema_config, dict)
        else {}
    )
    stats_config = (
        kind.stats_config
        if kind is not None and isinstance(kind.stats_config, dict)
        else {}
    )
    return schema, stats_config


def _unit_conversions(stats_config: dict[str, Any]) -> dict[str, tuple[str, Decimal]]:
    """Parse ``unitConversions`` with the stats service and canonicalize units.

    Both source and target keys are normalized (Chinese labels -> codes) so
    goal units written as 分钟/小时/元 resolve against the same catalog data.
    """
    parsed = stats_service.parse_unit_conversions(stats_config)
    conversions: dict[str, tuple[str, Decimal]] = {}
    for source, (target, factor) in parsed.items():
        source_code = canonical_unit_code(source)
        target_code = canonical_unit_code(target)
        if source_code and target_code:
            conversions[source_code] = (target_code, factor)
    return conversions


def _compatible_units(
    schema: dict[str, Any], stats_config: dict[str, Any]
) -> set[str]:
    """Canonical units accepted for a sum/average metric of this kind.

    Allowed: the primary unit, its ``unitOptions`` and both sides of every
    configured conversion (forward source and reverse target).
    """
    allowed: set[str] = set()
    primary = schema.get("primary")
    if isinstance(primary, dict):
        unit = primary.get("unit")
        if isinstance(unit, str) and unit.strip():
            allowed.add(unit)
        options = primary.get("unitOptions")
        if isinstance(options, list):
            allowed.update(
                item for item in options if isinstance(item, str) and item.strip()
            )
    for source, (target, _factor) in _unit_conversions(stats_config).items():
        allowed.add(source)
        allowed.add(target)
    return {code for code in (canonical_unit_code(unit) for unit in allowed) if code}


def _resolve_conversion(
    source_unit: str | None,
    target_unit: str | None,
    conversions: dict[str, tuple[str, Decimal]],
) -> tuple[Decimal, bool] | None:
    """Resolve source -> target as ``(factor, multiply)``; None when impossible.

    Same canonical unit is the identity.  A configured source->target pair
    multiplies by its factor; a configured target->source pair divides by it.
    """
    source = canonical_unit_code(source_unit)
    target = canonical_unit_code(target_unit)
    if source is None or target is None:
        return None
    if source == target:
        return Decimal(1), True
    spec = conversions.get(source)
    if spec is not None and spec[0] == target:
        return spec[1], True
    spec = conversions.get(target)
    if spec is not None and spec[0] == source:
        return spec[1], False
    fallback = _FALLBACK_UNIT_CONVERSIONS.get(source)
    if fallback is not None and fallback[0] == target:
        return fallback[1], True
    fallback = _FALLBACK_UNIT_CONVERSIONS.get(target)
    if fallback is not None and fallback[0] == source:
        return fallback[1], False
    return None


def _convert_primary_value(
    value: Decimal,
    source_unit: str | None,
    target_unit: str | None,
    conversions: dict[str, tuple[str, Decimal]],
) -> Decimal | None:
    """Convert one record value to the goal unit with Decimal precision only."""
    resolved = _resolve_conversion(source_unit, target_unit, conversions)
    if resolved is None:
        return None
    factor, multiply = resolved
    if factor == 1 and multiply:
        return value
    with localcontext() as ctx:
        ctx.prec = 60
        return value * factor if multiply else value / factor


def goal_not_found() -> APIError:
    return APIError(404, "GOAL_NOT_FOUND", GOAL_NOT_FOUND_MESSAGE)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def get_goal(db: Session, user_id: str, goal_id: str) -> Goal:
    """Return one goal owned by ``user_id`` or raise the uniform 404."""
    goal = db.get(Goal, goal_id) if isinstance(goal_id, str) and goal_id else None
    if goal is None or goal.user_id != user_id:
        raise goal_not_found()
    return goal


def list_goals(
    db: Session,
    user_id: str,
    *,
    status: str = "all",
) -> list[Goal]:
    """List the user's goals: active first, then newest first within a status."""
    if status not in GOAL_STATUS_FILTERS:
        raise _validation_error({"status": "status 必须是 all/active/paused/achieved/abandoned"})
    statement = select(Goal).where(Goal.user_id == user_id)
    if status != "all":
        statement = statement.where(Goal.status == status)
    statement = statement.order_by(
        case(_STATUS_ORDER, value=Goal.status, else_=9),
        Goal.created_at.desc(),
        Goal.id.desc(),
    )
    return list(db.scalars(statement))


# ---------------------------------------------------------------------------
# Progress: pure time-period and Decimal logic
# ---------------------------------------------------------------------------


def _metric_period(
    goal: Goal, today: date, *, historical: bool = False
) -> tuple[date, date]:
    """Metric period anchored on ``today`` (the local "as of" date).

    In historical mode (weekly-review goals) ``today`` is the reviewed week's
    Sunday.  A ``none`` goal is then capped at that reference day so records
    after the reviewed week can never leak in; a future ``target_on`` is only
    honoured for live GoalView progress.
    """
    recurrence = goal.recurrence
    if recurrence == "weekly":
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    if recurrence == "monthly":
        start = today.replace(day=1)
        if today.month == 12:
            next_first = date(today.year + 1, 1, 1)
        else:
            next_first = date(today.year, today.month + 1, 1)
        return start, next_first - timedelta(days=1)
    # recurrence == "none": the whole goal window, ending today without a deadline.
    if historical:
        end = goal.target_on or today
        return goal.start_on, min(end, today)
    return goal.start_on, goal.target_on or today


def _metric_current(
    db: Session,
    user_id: str,
    config: dict[str, Any],
    start: date,
    end: date,
) -> str:
    """Aggregate the user's active records for the configured kind/period.

    ``sum``/``average`` convert each record's ``primary_unit`` into the goal's
    ``metric.unit`` (same unit, configured forward/reverse factor, or the
    hour/minute fallback) and skip records that cannot be converted.  They are
    never silently added at face value.  ``count`` ignores units entirely.
    """
    aggregation = config.get("aggregation")
    conditions = [
        Record.user_id == user_id,
        Record.status == "active",
        Record.deleted_at.is_(None),
        Record.kind == config.get("kind"),
        Record.occurred_on >= start,
        Record.occurred_on <= end,
    ]
    if aggregation == "count":
        # Every active matching record counts, with or without a primary value.
        total_count = db.scalar(select(func.count()).select_from(Record).where(*conditions))
        return str(int(total_count or 0))

    if aggregation not in {"sum", "average"}:
        return "0"
    if start > end:
        return "0"
    _schema, stats_config = _kind_unit_config(db, config.get("kind"))
    conversions = _unit_conversions(stats_config)
    raw_target = config.get("unit")
    target_unit = raw_target if isinstance(raw_target, str) else ""
    rows = db.execute(
        select(Record.primary_value, Record.primary_unit).where(
            *conditions,
            Record.primary_value.is_not(None),
            Record.primary_unit.is_not(None),
        )
    ).all()
    values: list[Decimal] = []
    for value_raw, unit_raw in rows:
        value = _as_decimal(value_raw)
        if value is None or not isinstance(unit_raw, str) or not unit_raw.strip():
            continue
        converted = _convert_primary_value(value, unit_raw, target_unit, conversions)
        if converted is None:
            # Unconvertible record: excluded from both sum and average (the
            # average denominator is the number of converted records only).
            continue
        values.append(converted)
    if not values:
        return "0"
    with localcontext() as ctx:
        ctx.prec = 60
        total = Decimal(0)
        for value in values:
            total += value
        if aggregation == "average":
            total = total / Decimal(len(values))
    return _decimal_str(total)


def _metric_progress(
    db: Session,
    user_id: str,
    goal: Goal,
    today: date,
    *,
    historical: bool = False,
) -> dict[str, Any]:
    config = goal.metric_config if isinstance(goal.metric_config, dict) else {}
    start, end = _metric_period(goal, today, historical=historical)
    current_text = _metric_current(db, user_id, config, start, end)
    target_decimal = _as_decimal(config.get("target"))
    target_text = canonical_decimal_str(target_decimal) if target_decimal is not None else "0"
    target_text = target_text or "0"
    comparator = config.get("comparator") if config.get("comparator") in {"gte", "lte"} else "gte"

    current = _as_decimal(current_text) or Decimal(0)
    target = _as_decimal(target_text) or Decimal(0)
    if comparator == "lte":
        achieved = current <= target
    else:
        achieved = current >= target

    if target == 0:
        if comparator == "gte":
            # Spec: a zero "at least" target is already met and shows 100%.
            achieved = True
            percent = 100
        else:
            percent = 100 if current <= 0 else 0
    else:
        with localcontext() as ctx:
            ctx.prec = 60
            raw_percent = (current / target) * Decimal(100)
            rounded = int(raw_percent.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        percent = max(0, min(100, rounded))

    return {
        "current": current_text,
        "target": target_text,
        "unit": str(config.get("unit") or ""),
        "comparator": comparator,
        "achieved": achieved,
        "percent": percent,
        "periodStart": start.isoformat(),
        "periodEnd": end.isoformat(),
    }


def _milestone_progress(goal: Goal) -> dict[str, Any]:
    items = goal.milestones if isinstance(goal.milestones, list) else []
    total = len(items)
    done = sum(
        1
        for item in items
        if isinstance(item, dict) and item.get("done") is True
    )
    if total <= 0:
        percent = 0
    else:
        with localcontext() as ctx:
            ctx.prec = 60
            raw_percent = (Decimal(done) / Decimal(total)) * Decimal(100)
            percent = max(
                0,
                min(100, int(raw_percent.quantize(Decimal("1"), rounding=ROUND_HALF_UP))),
            )
    return {
        "current": str(done),
        "target": str(total),
        "unit": "项",
        "comparator": "gte",
        "achieved": total > 0 and done == total,
        "percent": percent,
        "periodStart": None,
        "periodEnd": None,
    }


def _open_progress() -> dict[str, Any]:
    return {
        "current": None,
        "target": None,
        "unit": None,
        "comparator": None,
        "achieved": None,
        "percent": None,
        "periodStart": None,
        "periodEnd": None,
    }


def compute_progress(
    db: Session,
    user_id: str,
    goal: Goal,
    *,
    today: date,
    historical: bool = False,
) -> dict[str, Any]:
    """Derive the GoalView.progress object for one goal at the given local day.

    Live GoalView/list calls use ``historical=False`` with today's local date.
    Weekly-review items pass the reviewed week's Sunday as ``today`` with
    ``historical=True`` so the period is anchored on that week instead.
    """
    if goal.goal_type == "metric":
        return _metric_progress(db, user_id, goal, today, historical=historical)
    if goal.goal_type == "milestones":
        return _milestone_progress(goal)
    return _open_progress()


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


def _metric_view(goal: Goal) -> dict[str, Any] | None:
    if goal.goal_type != "metric":
        return None
    config = goal.metric_config if isinstance(goal.metric_config, dict) else {}
    target_raw = _as_decimal(config.get("target"))
    return {
        "kind": config.get("kind"),
        "aggregation": config.get("aggregation"),
        "unit": config.get("unit"),
        "comparator": config.get("comparator"),
        "target": canonical_decimal_str(target_raw) if target_raw is not None else "0",
    }


def _milestones_view(goal: Goal) -> list[dict[str, Any]] | None:
    if goal.goal_type != "milestones":
        return None
    items = goal.milestones if isinstance(goal.milestones, list) else []
    return [
        {
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or ""),
            "done": item.get("done") is True,
        }
        for item in items
        if isinstance(item, dict)
    ]


def _build_goal_view(
    db: Session, goal: Goal, *, today: date, historical: bool = False
) -> dict[str, Any]:
    raw = {
        "id": goal.id,
        "title": goal.title,
        "description": goal.description,
        "type": goal.goal_type,
        "status": goal.status,
        "startOn": goal.start_on.isoformat(),
        "targetOn": goal.target_on.isoformat() if goal.target_on is not None else None,
        "recurrence": goal.recurrence,
        "metric": _metric_view(goal),
        "milestones": _milestones_view(goal),
        "progress": compute_progress(
            db, goal.user_id, goal, today=today, historical=historical
        ),
        "createdAt": format_utc(goal.created_at),
        "updatedAt": format_utc(goal.updated_at),
        "version": goal.version,
    }
    return GoalView.model_validate(raw).model_dump(by_alias=True)


def goal_view(
    db: Session,
    goal: Goal,
    *,
    now: datetime | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Return the canonical GoalView (camelCase dict) with live progress."""
    stamp = _normalize_now(now)
    tz = tz_name or get_user_timezone(db, goal.user_id)
    today = local_date(stamp, tz)
    return _build_goal_view(db, goal, today=today)


def list_goal_views(
    db: Session,
    user_id: str,
    *,
    status: str = "all",
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    stamp = _normalize_now(now)
    tz = get_user_timezone(db, user_id)
    today = local_date(stamp, tz)
    goals = list_goals(db, user_id, status=status)
    return [_build_goal_view(db, goal, today=today) for goal in goals]


def goal_card_goal(
    db: Session,
    goal: Goal,
    *,
    now: datetime | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Compact GoalView subset carried inside a goal_card block.

    ``description`` and ``milestones`` are excluded on purpose so the card
    always stays below the 16KB block props cap; the card only renders title,
    type, status, progress and target date.
    """
    view = goal_view(db, goal, now=now, tz_name=tz_name)
    return {
        key: view[key]
        for key in (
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
    }


def weekly_goal_progress_items(
    db: Session,
    user_id: str,
    *,
    now: datetime | None = None,
    tz_name: str | None = None,
    week_end: date | None = None,
) -> list[dict[str, Any]]:
    """Active goals as GoalProgressItem for weekly reviews (oldest first).

    ``week_end`` is the reviewed week's Sunday.  When provided, every goal's
    progress is computed against that historical week instead of "now":

    * weekly  -> the reviewed week's Monday..Sunday;
    * monthly -> the natural month containing ``week_end``;
    * none    -> ``start_on..min(target_on or week_end, week_end)``.

    Only ``status='active'`` goals owned by the user with
    ``start_on <= week_end`` are included, so goals created after the reviewed
    week never show up in its review.  Omitting ``week_end`` keeps the previous
    behaviour of anchoring on the user's local today.
    """
    stamp = _normalize_now(now)
    tz = tz_name or get_user_timezone(db, user_id)
    today = local_date(stamp, tz)
    reference = week_end or today
    historical = week_end is not None
    goals = list(
        db.scalars(
            select(Goal)
            .where(
                Goal.user_id == user_id,
                Goal.status == "active",
                Goal.start_on <= reference,
            )
            .order_by(Goal.created_at.asc(), Goal.id.asc())
        )
    )
    items: list[dict[str, Any]] = []
    for goal in goals:
        view = _build_goal_view(
            db, goal, today=reference, historical=historical
        )
        items.append(
            {
                "id": view["id"],
                "title": view["title"],
                "type": view["type"],
                "status": view["status"],
                "progress": view["progress"],
                "targetOn": view["targetOn"],
            }
        )
    return items


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def _validate_metric_kind(db: Session, metric: GoalMetric) -> None:
    """count works for any legal kind; sum/average need a primary value config."""
    if metric.aggregation == "count":
        return
    kind = kinds_service.get_kind(db, metric.kind)
    schema = kind.schema_config if kind is not None and isinstance(kind.schema_config, dict) else {}
    primary = schema.get("primary")
    if not isinstance(primary, dict) or not primary:
        raise _validation_error(
            {
                "metric.kind": (
                    f"记录种类 {metric.kind} 没有主数值配置，"
                    "不能用于 sum/average 目标；可改用 count"
                )
            },
            "目标指标配置无效",
        )


def _validate_metric_unit(db: Session, metric: GoalMetric) -> None:
    """sum/average units must match the kind's primary unit (or a known alias).

    Accepted: the primary unit, its ``unitOptions`` and both sides of every
    ``unitConversions`` entry.  Chinese display labels (分钟/小时/元…) are
    accepted as aliases of their canonical codes.  ``count`` is unaffected.
    """
    if metric.aggregation == "count":
        return
    schema, stats_config = _kind_unit_config(db, metric.kind)
    allowed = _compatible_units(schema, stats_config)
    if canonical_unit_code(metric.unit) in allowed:
        return
    options = "、".join(sorted(allowed)) or "无"
    raise _validation_error(
        {
            "metric.unit": (
                f"单位「{metric.unit}」与记录种类 {metric.kind} 的主值单位不兼容"
                f"（可用单位：{options}）"
            )
        },
        "目标指标配置无效",
    )


def _metric_config(metric: GoalMetric) -> dict[str, Any]:
    return {
        "kind": metric.kind,
        "aggregation": metric.aggregation,
        "unit": metric.unit,
        "comparator": metric.comparator,
        "target": metric.target,
    }


def _normalize_milestones(items: list[Any] | None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items or []:
        milestone_id = item.id or new_uuid()
        if milestone_id in seen:
            raise _validation_error({"milestones": "里程碑 id 不能重复"})
        seen.add(milestone_id)
        result.append(
            {
                "id": milestone_id,
                "title": item.title,
                "done": bool(item.done),
            }
        )
    return result


def create_goal(
    db: Session,
    user_id: str,
    payload: GoalCreate,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> Goal:
    """Create an active goal for the token user; validation is strict."""
    stamp = _normalize_now(now)
    tz = get_user_timezone(db, user_id)
    today = local_date(stamp, tz)

    title = payload.title.strip()
    if not title:
        raise _validation_error({"title": "标题不能为空"})
    start_on = payload.startOn or today
    target_on = payload.targetOn
    if target_on is not None and target_on < start_on:
        raise _validation_error({"targetOn": "目标日期不能早于开始日期"})

    goal_type = payload.type
    recurrence = payload.recurrence or "none"
    if goal_type != "metric" and recurrence != "none":
        raise _validation_error({"recurrence": "milestones/open 类型的目标周期必须为 none"})

    metric_config: dict[str, Any] | None = None
    milestones: list[dict[str, Any]] | None = None
    if goal_type == "metric":
        if payload.metric is None:
            raise _validation_error({"metric": "metric 类型的目标必须提供 metric"})
        _validate_metric_kind(db, payload.metric)
        _validate_metric_unit(db, payload.metric)
        metric_config = _metric_config(payload.metric)
    elif goal_type == "milestones":
        if not payload.milestones:
            raise _validation_error({"milestones": "milestones 类型的目标必须提供至少一个里程碑"})
        if payload.metric is not None:
            raise _validation_error({"metric": "milestones 类型的目标不能设置 metric"})
        milestones = _normalize_milestones(payload.milestones)
    else:
        if payload.metric is not None:
            raise _validation_error({"metric": "open 类型的目标不能设置 metric"})
        if payload.milestones is not None:
            raise _validation_error({"milestones": "open 类型的目标不能设置 milestones"})

    goal = Goal(
        id=new_uuid(),
        user_id=user_id,
        title=title,
        description=payload.description,
        goal_type=goal_type,
        status="active",
        start_on=start_on,
        target_on=target_on,
        recurrence=recurrence,
        metric_config=metric_config,
        milestones=milestones,
        version=1,
        created_at=stamp,
        updated_at=stamp,
    )
    db.add(goal)
    try:
        db.flush()
    except Exception:
        db.rollback()
        raise
    if commit:
        db.commit()
        db.refresh(goal)
    return goal


def update_goal(
    db: Session,
    user_id: str,
    goal_id: str,
    payload: GoalUpdate,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> Goal:
    """Patch a goal with optional optimistic version checking.

    The goal's ``type`` is immutable.  Metric config and the milestone array are
    replaced as a whole when supplied; provided milestone ids are preserved.
    """
    stamp = _normalize_now(now)
    goal = get_goal(db, user_id, goal_id)
    if payload.expectedVersion is not None and payload.expectedVersion != goal.version:
        raise APIError(
            409,
            "GOAL_VERSION_CONFLICT",
            GOAL_CONFLICT_MESSAGE,
            {
                "expectedVersion": (
                    f"当前版本为 {goal.version}，期望版本为 {payload.expectedVersion}"
                )
            },
        )
    fields = payload.model_fields_set - {"expectedVersion"}
    if not fields:
        raise _validation_error({"changes": "至少需要修改一个字段"})

    goal_type = goal.goal_type

    new_title = goal.title
    if "title" in fields:
        if payload.title is None or not payload.title.strip():
            raise _validation_error({"title": "标题不能为空"})
        new_title = payload.title.strip()
        if len(new_title) > 200:
            raise _validation_error({"title": "标题不能超过 200 字符"})

    new_description = goal.description
    if "description" in fields:
        new_description = payload.description

    new_status = goal.status
    if "status" in fields:
        if payload.status not in GOAL_STATUSES:
            raise _validation_error({"status": "status 不合法"})
        new_status = payload.status

    new_start_on = goal.start_on
    if "startOn" in fields:
        if payload.startOn is None:
            raise _validation_error({"startOn": "startOn 不能为 null"})
        new_start_on = payload.startOn

    new_target_on = goal.target_on
    if "targetOn" in fields:
        new_target_on = payload.targetOn
    if new_target_on is not None and new_target_on < new_start_on:
        raise _validation_error({"targetOn": "目标日期不能早于开始日期"})

    new_recurrence = goal.recurrence
    if "recurrence" in fields:
        if payload.recurrence is None:
            raise _validation_error({"recurrence": "recurrence 不能为 null"})
        new_recurrence = payload.recurrence
    if goal_type != "metric" and new_recurrence != "none":
        raise _validation_error({"recurrence": "milestones/open 类型的目标周期必须为 none"})

    new_metric_config = goal.metric_config
    if "metric" in fields:
        if goal_type != "metric":
            if payload.metric is not None:
                raise _validation_error({"metric": "仅 metric 类型的目标可设置 metric"})
        else:
            if payload.metric is None:
                raise _validation_error({"metric": "metric 类型的目标必须提供 metric"})
            _validate_metric_kind(db, payload.metric)
            _validate_metric_unit(db, payload.metric)
            new_metric_config = _metric_config(payload.metric)

    new_milestones = goal.milestones
    if "milestones" in fields:
        if goal_type != "milestones":
            if payload.milestones is not None:
                raise _validation_error(
                    {"milestones": "仅 milestones 类型的目标可设置 milestones"}
                )
        else:
            if not payload.milestones:
                raise _validation_error(
                    {"milestones": "milestones 类型的目标必须提供至少一个里程碑"}
                )
            new_milestones = _normalize_milestones(payload.milestones)

    goal.title = new_title
    goal.description = new_description
    goal.status = new_status
    goal.start_on = new_start_on
    goal.target_on = new_target_on
    goal.recurrence = new_recurrence
    goal.metric_config = new_metric_config
    goal.milestones = new_milestones
    goal.version = goal.version + 1
    goal.updated_at = stamp
    db.add(goal)
    try:
        db.flush()
    except Exception:
        db.rollback()
        raise
    if commit:
        db.commit()
        db.refresh(goal)
    return goal


__all__ = [
    "GOAL_NOT_FOUND_MESSAGE",
    "compute_progress",
    "create_goal",
    "get_goal",
    "goal_card_goal",
    "goal_not_found",
    "goal_view",
    "list_goal_views",
    "list_goals",
    "update_goal",
    "weekly_goal_progress_items",
]
