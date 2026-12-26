"""Derived weekly review statistics for the in-app weekly review.

Everything except the read marker (``WeeklyReviewSeen``) and the optional
cached LLM commentary (``WeeklyReviewCommentary``) is computed on read from
the current user's active ``records`` whose ``occurred_on`` falls in the user's
local ISO week (Monday..Sunday). No snapshots are stored and no LLM is called
while reading a review: editing or voiding a record is reflected on the next
read, and a cached commentary is attached only while its input fingerprint
still matches.

The only persisted state is "this user opened this completed week's review"
plus that read-through commentary cache; neither feeds back into statistics.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models.records import Record, RecordKind
from app.models.weekly_reviews import WeeklyReviewSeen
from app.schemas.records import canonical_decimal_str
from app.services import goals as goals_service
from app.services.time_utils import format_utc, get_user_timezone, local_date, utc_now
from app.services.units import format_money

logger = logging.getLogger(__name__)

KNOWN_KINDS = frozenset({"expense", "exercise", "sleep", "work_log"})
SIX_PLACES = Decimal("0.000001")
ONE_PLACE = Decimal("0.1")
NOT_FOUND_MESSAGE = "该周没有可回顾的记录"


# ---------------------------------------------------------------------------
# Small numeric helpers (all Decimal, never float)
# ---------------------------------------------------------------------------


def _normalize_now(now: datetime | None) -> datetime:
    """Return the UTC-naive instant used for week boundaries and seen_at."""
    if now is None:
        return utc_now()
    if now.tzinfo is not None:
        return now.astimezone(UTC).replace(tzinfo=None)
    return now


def _as_decimal(value: Any) -> Decimal | None:
    """Normalize SQLite/MySQL numeric values to a finite Decimal."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        parsed = value
    else:
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    return parsed if parsed.is_finite() else None


def _quantize_six(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 60
        result = value.quantize(SIX_PLACES, rounding=ROUND_HALF_UP)
    return Decimal(0) if result == 0 else result


def _plain(value: Decimal) -> str:
    """Minutes/hours string without insignificant trailing zeros."""
    return canonical_decimal_str(_quantize_six(value)) or "0"


def _conversion_factor(
    kind: RecordKind | None, source_unit: str, target_unit: str
) -> Decimal | None:
    """Read ``stats_config.unitConversions[source].factor`` when it targets unit."""
    if kind is None or not isinstance(kind.stats_config, dict):
        return None
    raw = kind.stats_config.get("unitConversions")
    if not isinstance(raw, dict):
        return None
    spec = raw.get(source_unit)
    if not isinstance(spec, dict) or spec.get("to") != target_unit:
        return None
    factor_raw = spec.get("factor")
    if isinstance(factor_raw, bool):
        return None
    try:
        factor = Decimal(str(factor_raw))
    except (InvalidOperation, ValueError):
        return None
    if not factor.is_finite() or factor <= 0:
        return None
    return factor


# ---------------------------------------------------------------------------
# Per-section statistics (pure over already-fetched records)
# ---------------------------------------------------------------------------


def _expense_stats(rows: list[Record]) -> tuple[int, Decimal]:
    """Return (expense record count, sum of non-null primary values)."""
    count = 0
    total = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 60
        for record in rows:
            if record.kind != "expense":
                continue
            count += 1
            value = _as_decimal(record.primary_value)
            if value is not None:
                total += value
    return count, total


def _exercise_minutes(rows: list[Record], kind: RecordKind | None) -> Decimal:
    """Convert exercise primary values to minutes using kind unitConversions."""
    total = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 60
        for record in rows:
            if record.kind != "exercise":
                continue
            value = _as_decimal(record.primary_value)
            if value is None:
                continue
            unit = record.primary_unit or ""
            if unit == "minute":
                total += value
                continue
            factor = _conversion_factor(kind, unit, "minute")
            if factor is None and unit == "hour":
                # Builtin exercise config maps hour -> minute with factor 60;
                # keep that documented default even if the catalog row is absent.
                factor = Decimal(60)
            if factor is None:
                # Unknown unit without a configured conversion: count the
                # record but never fabricate a minutes value.
                continue
            total += value * factor
    return total


def _exercise_stats(
    rows: list[Record], kind: RecordKind | None
) -> tuple[int, Decimal]:
    count = sum(1 for record in rows if record.kind == "exercise")
    return count, _exercise_minutes(rows, kind)


def _sleep_hours(record: Record, kind: RecordKind | None) -> Decimal | None:
    """Convert one sleep primary value to hours; None when not usable."""
    value = _as_decimal(record.primary_value)
    if value is None:
        return None
    unit = record.primary_unit or ""
    if unit == "hour":
        return value
    with localcontext() as ctx:
        ctx.prec = 60
        factor = _conversion_factor(kind, unit, "hour")
        if factor is not None:
            return value * factor
        if unit == "minute":
            return value / Decimal(60)
    return None


def _average_hours(hours: list[Decimal]) -> str:
    with localcontext() as ctx:
        ctx.prec = 60
        total = Decimal(0)
        for value in hours:
            total += value
        average = (total / Decimal(len(hours))).quantize(
            ONE_PLACE, rounding=ROUND_HALF_UP
        )
    return canonical_decimal_str(average) or "0"


def _sleep_stats(
    rows: list[Record], kind: RecordKind | None
) -> tuple[int, str | None]:
    """Return (nights with a usable value, average hours rounded to 1 decimal)."""
    hours: list[Decimal] = []
    for record in rows:
        if record.kind != "sleep":
            continue
        converted = _sleep_hours(record, kind)
        if converted is not None:
            hours.append(converted)
    if not hours:
        return 0, None
    return len(hours), _average_hours(hours)


def _worklog_stats(rows: list[Record]) -> tuple[int, int]:
    """Return (work log entries, count of non-empty string data.tasks items)."""
    entries = 0
    tasks = 0
    for record in rows:
        if record.kind != "work_log":
            continue
        entries += 1
        data = record.data if isinstance(record.data, dict) else {}
        items = data.get("tasks")
        if isinstance(items, list):
            tasks += sum(
                1 for item in items if isinstance(item, str) and item.strip() != ""
            )
    return entries, tasks


def _other_kinds(
    rows: list[Record], kind_names: dict[str, str]
) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for record in rows:
        if record.kind in KNOWN_KINDS:
            continue
        counts[record.kind] = counts.get(record.kind, 0) + 1
    items = [
        {"kind": kind, "name": kind_names.get(kind) or kind, "count": count}
        for kind, count in counts.items()
    ]
    items.sort(key=lambda item: (-item["count"], item["name"], item["kind"]))
    return items


def _daily(rows: list[Record], week_start: date) -> list[dict[str, Any]]:
    """Seven entries Monday..Sunday with all-record counts and expense sums."""
    records_by_day = [0] * 7
    expense_by_day = [Decimal(0)] * 7
    with localcontext() as ctx:
        ctx.prec = 60
        for record in rows:
            offset = (record.occurred_on - week_start).days
            if offset < 0 or offset > 6:
                continue
            records_by_day[offset] += 1
            if record.kind == "expense":
                value = _as_decimal(record.primary_value)
                if value is not None:
                    expense_by_day[offset] += value
    return [
        {
            "date": (week_start + timedelta(days=offset)).isoformat(),
            "records": records_by_day[offset],
            "expenseTotal": format_money(expense_by_day[offset]),
        }
        for offset in range(7)
    ]


def _build_summary(
    *,
    expense_total: Decimal,
    exercise_count: int,
    exercise_minutes: Decimal,
    sleep_nights: int,
    sleep_average: str | None,
    work_entries: int,
    work_tasks: int,
    other_kinds: list[dict[str, Any]],
    record_count: int,
) -> str:
    """Deterministic one-sentence Chinese summary; only mentions sections with data.

    The wording is week-relative ("这一周你…"), never "上周": the same review
    object is reused for the current review and for history entries.
    """
    clauses: list[str] = []
    if expense_total > 0:
        clauses.append(f"花了 ¥{format_money(expense_total)}")
    if exercise_count > 0:
        if exercise_minutes > 0:
            clauses.append(
                f"锻炼了 {exercise_count} 次、共 {_plain(exercise_minutes)} 分钟"
            )
        else:
            clauses.append(f"锻炼了 {exercise_count} 次")
    if sleep_nights > 0 and sleep_average is not None:
        clauses.append(f"睡了 {sleep_nights} 晚、平均 {sleep_average} 小时")
    if work_entries > 0:
        clauses.append(f"写了 {work_entries} 条工作日志、记下 {work_tasks} 项任务")
    if other_kinds:
        parts = "、".join(
            f"{item['name']} {item['count']} 条" for item in other_kinds
        )
        clauses.append(f"还记录了{parts}")
    if not clauses:
        # Only zero-value expense/exercise records: still a valid, gentle sentence.
        return f"这一周你记下了 {record_count} 条记录。"
    return "这一周你" + "，".join(clauses) + "。"


# ---------------------------------------------------------------------------
# Public service API
# ---------------------------------------------------------------------------


def last_completed_week_start(today_local: date) -> date:
    """Monday of the most recent fully completed local ISO week."""
    this_monday = today_local - timedelta(days=today_local.weekday())
    return this_monday - timedelta(days=7)


def _active_records(
    db: Session, user_id: str, start: date, end: date
) -> list[Record]:
    statement = (
        select(Record)
        .where(
            Record.user_id == user_id,
            Record.status == "active",
            Record.deleted_at.is_(None),
            Record.occurred_on >= start,
            Record.occurred_on <= end,
        )
        .order_by(Record.occurred_on.asc(), Record.id.asc())
    )
    return list(db.scalars(statement))


def _kind_catalog(
    db: Session, codes: set[str]
) -> tuple[dict[str, str], RecordKind | None, RecordKind | None]:
    names: dict[str, str] = {}
    exercise_kind: RecordKind | None = None
    sleep_kind: RecordKind | None = None
    if not codes:
        return names, exercise_kind, sleep_kind
    for kind in db.scalars(select(RecordKind).where(RecordKind.code.in_(codes))):
        names[kind.code] = kind.name
        if kind.code == "exercise":
            exercise_kind = kind
        elif kind.code == "sleep":
            sleep_kind = kind
    return names, exercise_kind, sleep_kind


def build_weekly_review(
    db: Session,
    user_id: str,
    week_start: date,
    *,
    tz_name: str,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Build one completed week's review for the given user, or None when empty.

    Only ``status='active'`` records of ``user_id`` with ``occurred_on`` inside
    [week_start, week_start + 6 days] are counted. The previous week is computed
    with the same rules purely for neutral comparisons.
    """
    # Week boundaries come from the caller. Goal progress is derived on read
    # for the reviewed week (the week's Sunday is the reference day), never a
    # stored snapshot and never the caller's current week. ``now`` is still
    # honoured for the seen marker and service-call determinism.
    stamp = _normalize_now(now) if now is not None else utc_now()
    # Guard against date arithmetic overflow for pathological inputs such as
    # 0001-01-01 (a Monday accepted by FastAPI's date parser). Such a week can
    # never contain records and must behave like any other empty/invalid week.
    if week_start < date.min + timedelta(days=7) or week_start > date.max - timedelta(days=6):
        return None
    week_end = week_start + timedelta(days=6)
    previous_start = week_start - timedelta(days=7)
    previous_end = week_start - timedelta(days=1)

    rows = _active_records(db, user_id, previous_start, week_end)
    current_rows = [
        record for record in rows if week_start <= record.occurred_on <= week_end
    ]
    if not current_rows:
        return None
    previous_rows = [
        record
        for record in rows
        if previous_start <= record.occurred_on <= previous_end
    ]

    kind_names, exercise_kind, sleep_kind = _kind_catalog(
        db, {record.kind for record in rows}
    )

    expense_count, expense_total = _expense_stats(current_rows)
    prev_expense_count, prev_expense_total = _expense_stats(previous_rows)
    exercise_count, exercise_minutes = _exercise_stats(current_rows, exercise_kind)
    prev_exercise_count, prev_exercise_minutes = _exercise_stats(
        previous_rows, exercise_kind
    )
    sleep_nights, sleep_average = _sleep_stats(current_rows, sleep_kind)
    prev_sleep_nights, prev_sleep_average = _sleep_stats(previous_rows, sleep_kind)
    work_entries, work_tasks = _worklog_stats(current_rows)
    other_kinds = _other_kinds(current_rows, kind_names)
    daily = _daily(current_rows, week_start)

    summary = _build_summary(
        expense_total=expense_total,
        exercise_count=exercise_count,
        exercise_minutes=exercise_minutes,
        sleep_nights=sleep_nights,
        sleep_average=sleep_average,
        work_entries=work_entries,
        work_tasks=work_tasks,
        other_kinds=other_kinds,
        record_count=len(current_rows),
    )

    seen = db.get(WeeklyReviewSeen, (user_id, week_start))

    expense: dict[str, Any] = {
        "total": format_money(expense_total),
        "currency": "CNY",
        "count": expense_count,
        "previous": (
            {
                "total": format_money(prev_expense_total),
                "count": prev_expense_count,
            }
            if prev_expense_count > 0
            else None
        ),
    }
    exercise: dict[str, Any] = {
        "count": exercise_count,
        "minutes": _plain(exercise_minutes),
        "previous": (
            {
                "count": prev_exercise_count,
                "minutes": _plain(prev_exercise_minutes),
            }
            if prev_exercise_count > 0
            else None
        ),
    }
    sleep: dict[str, Any] | None = None
    if sleep_nights > 0 and sleep_average is not None:
        sleep = {
            "nights": sleep_nights,
            "averageHours": sleep_average,
            "previous": (
                {
                    "nights": prev_sleep_nights,
                    "averageHours": prev_sleep_average,
                }
                if prev_sleep_nights > 0 and prev_sleep_average is not None
                else None
            ),
        }

    review: dict[str, Any] = {
        "weekStart": week_start.isoformat(),
        "weekEnd": week_end.isoformat(),
        "timezone": tz_name,
        "summary": summary,
        "expense": expense,
        "exercise": exercise,
        "sleep": sleep,
        "workLog": (
            {"entries": work_entries, "tasks": work_tasks}
            if work_entries > 0
            else None
        ),
        "otherKinds": other_kinds,
        "daily": daily,
        "goals": goals_service.weekly_goal_progress_items(
            db, user_id, now=stamp, tz_name=tz_name, week_end=week_end
        ),
        "seenAt": format_utc(seen.seen_at) if seen is not None else None,
    }
    review["commentary"] = _cached_commentary_for_review(db, user_id, week_start, review)
    return review


def _cached_commentary_for_review(
    db: Session,
    user_id: str,
    week_start: date,
    review: dict[str, Any],
) -> dict[str, Any] | None:
    """Attach the cached LLM commentary, read-only and never calling a model.

    The cached row is used only when its fingerprint matches the current review
    data; otherwise (stale or absent) the field is ``null``.  Any failure in
    this optional add-on must not break the review itself.
    """
    try:
        # Imported locally to avoid a module-level cycle with the commentary
        # service, which builds its input from ``build_weekly_review``.
        from app.services import weekly_review_commentary as commentary_service

        _data, fingerprint = commentary_service.build_commentary_input(review)
        return commentary_service.get_cached_commentary(
            db, user_id, week_start, fingerprint
        )
    except Exception as exc:  # pragma: no cover - defensive; review stays usable
        logger.warning(
            "weekly review commentary cache read failed error_class=%s",
            type(exc).__name__,
        )
        return None


def get_current_review(
    db: Session, user_id: str, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """Review for the most recently completed local ISO week, or None if empty."""
    stamp = _normalize_now(now)
    tz_name = get_user_timezone(db, user_id)
    week_start = last_completed_week_start(local_date(stamp, tz_name))
    return build_weekly_review(
        db, user_id, week_start, tz_name=tz_name, now=stamp
    )


def list_reviews(
    db: Session,
    user_id: str,
    *,
    limit: int = 12,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Most recent ``limit`` completed weeks that have active records, newest first."""
    if limit <= 0:
        return []
    stamp = _normalize_now(now)
    tz_name = get_user_timezone(db, user_id)
    current_week = last_completed_week_start(local_date(stamp, tz_name))
    last_sunday = current_week + timedelta(days=6)

    # Only weeks that contain at least one active record can produce a review;
    # derive candidate week starts from distinct recorded local days so gaps
    # (empty weeks) never consume the caller's limit.
    days = db.scalars(
        select(Record.occurred_on)
        .where(
            Record.user_id == user_id,
            Record.status == "active",
            Record.deleted_at.is_(None),
            Record.occurred_on <= last_sunday,
        )
        .distinct()
    )
    candidate_weeks = sorted(
        {day - timedelta(days=day.weekday()) for day in days if day is not None},
        reverse=True,
    )

    reviews: list[dict[str, Any]] = []
    for week_start in candidate_weeks:
        if week_start > current_week:
            continue
        review = build_weekly_review(
            db, user_id, week_start, tz_name=tz_name, now=stamp
        )
        if review is None:
            continue
        reviews.append(review)
        if len(reviews) >= limit:
            break
    return reviews


def _review_not_found() -> APIError:
    return APIError(404, "WEEKLY_REVIEW_NOT_FOUND", NOT_FOUND_MESSAGE)


def mark_seen(
    db: Session,
    user_id: str,
    week_start: date,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Idempotently mark one completed, non-empty week as seen for this user only.

    The first ``seen_at`` wins: an existing marker is returned unchanged. A
    concurrent insert that loses the primary-key race is rolled back and the
    stored marker is re-read.
    """
    stamp = _normalize_now(now)
    tz_name = get_user_timezone(db, user_id)

    if isinstance(week_start, datetime):
        week_start = week_start.date()
    if not isinstance(week_start, date) or week_start.weekday() != 0:
        raise _review_not_found()
    current_week = last_completed_week_start(local_date(stamp, tz_name))
    if week_start > current_week:
        raise _review_not_found()

    review = build_weekly_review(
        db, user_id, week_start, tz_name=tz_name, now=stamp
    )
    if review is None:
        raise _review_not_found()

    existing = db.get(WeeklyReviewSeen, (user_id, week_start))
    if existing is None:
        db.add(
            WeeklyReviewSeen(
                user_id=user_id,
                week_start=week_start,
                seen_at=stamp,
                created_at=stamp,
            )
        )
        try:
            db.commit()
        except IntegrityError:
            # Another request inserted the marker first; keep its original time.
            db.rollback()
        existing = db.get(WeeklyReviewSeen, (user_id, week_start))

    if existing is not None:
        review["seenAt"] = format_utc(existing.seen_at)
    return review
