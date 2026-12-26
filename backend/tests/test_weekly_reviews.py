"""Weekly review backend tests: service statistics, API contract and migration.

Covers design spec section 8 backend items 1-14. All databases are SQLite
in-memory via ``helpers_records``; no real MySQL or models are touched.
"""

from __future__ import annotations

import ast
import io
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import Date, select
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

import app.models  # noqa: F401
from app.core.errors import APIError
from app.db.session import Base
from app.main import app
from app.models import WeeklyReviewSeen
from app.models.records import RecordKind
from app.schemas.records import RecordUpdate
from app.services import records as records_service
from app.services import weekly_reviews as service
from app.services.time_utils import local_date, utc_now
from helpers_records import (
    auth_headers,
    client,
    database,
    make_record,
    seed_kinds,
    set_user_timezone,
)

# Monday 10:00 in Asia/Shanghai: the most recently completed week is 12-14..20.
NOW = datetime(2026, 12, 21, 2, 0, 0)
WEEK_START = date(2026, 12, 14)
WEEK_END = date(2026, 12, 20)
PREV_WEEK_START = date(2026, 12, 7)

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    BACKEND_DIR
    / "migrations"
    / "versions"
    / "20261224_0005_weekly_review_seen.py"
)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _add_record(
    db,
    day,
    *,
    kind: str = "expense",
    value: str | None = "10",
    unit: str | None = "CNY",
    user_id: str = "user-1",
    title: str | None = None,
    data: dict | None = None,
    local_time: str | None = None,
):
    overrides: dict = {
        "kind": kind,
        "occurredOn": day.isoformat() if isinstance(day, date) else day,
        "primaryValue": value,
        "primaryUnit": unit,
        "title": title or f"{kind} {day}",
    }
    if data is not None:
        overrides["data"] = data
    if local_time is not None:
        overrides["localTime"] = local_time
    return make_record(db, user_id=user_id, **overrides)


def _add_kind(db, code: str, name: str) -> None:
    db.add(
        RecordKind(
            code=code,
            name=name,
            schema_config={},
            stats_config={},
            is_builtin=False,
            version=1,
        )
    )
    db.commit()


def _assert_not_found(db, user_id: str, week_start: date, *, now=NOW) -> None:
    with pytest.raises(APIError) as exc_info:
        service.mark_seen(db, user_id, week_start, now=now)
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "WEEKLY_REVIEW_NOT_FOUND"


def _current_week(tz_name: str = "Asia/Shanghai") -> date:
    """The completed week the API considers current at real ``utc_now()``."""
    return service.last_completed_week_start(local_date(utc_now(), tz_name))


# ---------------------------------------------------------------------------
# 1. Week boundary, ISO week and user timezone
# ---------------------------------------------------------------------------


def test_last_completed_week_start_monday_sunday_month_and_year() -> None:
    assert service.last_completed_week_start(date(2026, 12, 21)) == date(2026, 12, 14)
    assert service.last_completed_week_start(date(2026, 12, 22)) == date(2026, 12, 14)
    assert service.last_completed_week_start(date(2026, 12, 27)) == date(2026, 12, 14)
    # Sunday still belongs to the week in progress, so "last completed" is older.
    assert service.last_completed_week_start(date(2026, 12, 20)) == date(2026, 12, 7)
    # Cross-month and cross-year weeks.
    assert service.last_completed_week_start(date(2026, 6, 1)) == date(2026, 5, 25)
    assert service.last_completed_week_start(date(2027, 1, 4)) == date(2026, 12, 28)
    assert service.last_completed_week_start(date(2026, 12, 28)) == date(2026, 12, 21)


def test_current_review_uses_user_timezone_week_boundaries(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        set_user_timezone(db, "user-1", "UTC")
        set_user_timezone(db, "user-2", "Asia/Shanghai")
        # user-1 (UTC): 12-13 is in 12-07..13, 12-14 is in 12-14..20.
        _add_record(db, "2026-12-13", value="5")
        _add_record(db, "2026-12-14", value="10")
        # user-2 (Shanghai): Sunday 12-20 belongs to 12-14..20.
        _add_record(db, "2026-12-20", value="7", user_id="user-2")

        # 2026-12-20 23:30 UTC is Sunday in UTC/LA but Monday 07:30 in Shanghai.
        sunday_utc = datetime(2026, 12, 20, 23, 30, 0)
        review_u1 = service.get_current_review(db, "user-1", now=sunday_utc)
        assert review_u1 is not None
        assert (review_u1["weekStart"], review_u1["weekEnd"]) == (
            "2026-12-07",
            "2026-12-13",
        )
        assert review_u1["expense"]["total"] == "5.00"
        assert review_u1["timezone"] == "UTC"
        review_u2 = service.get_current_review(db, "user-2", now=sunday_utc)
        assert review_u2 is not None
        assert (review_u2["weekStart"], review_u2["weekEnd"]) == (
            "2026-12-14",
            "2026-12-20",
        )
        assert review_u2["expense"]["total"] == "7.00"
        assert review_u2["timezone"] == "Asia/Shanghai"

        # Monday 00:30 UTC: UTC user has switched to 12-14..20.
        monday_utc = datetime(2026, 12, 21, 0, 30, 0)
        review_u1 = service.get_current_review(db, "user-1", now=monday_utc)
        assert review_u1 is not None
        assert review_u1["weekStart"] == "2026-12-14"
        assert review_u1["expense"]["total"] == "10.00"

        # America/Los_Angeles: 12-21 06:00 UTC is still Sunday 22:00 there.
        set_user_timezone(db, "user-1", "America/Los_Angeles")
        before_la_monday = datetime(2026, 12, 21, 6, 0, 0)
        review = service.get_current_review(db, "user-1", now=before_la_monday)
        assert review is not None
        assert review["weekStart"] == "2026-12-07"
        assert review["timezone"] == "America/Los_Angeles"
        # 12-21 08:00 UTC is exactly Monday 00:00 in Los Angeles.
        at_la_monday = datetime(2026, 12, 21, 8, 0, 0)
        review = service.get_current_review(db, "user-1", now=at_la_monday)
        assert review is not None
        assert review["weekStart"] == "2026-12-14"

        # An aware ``now`` is normalized to UTC before local-date conversion.
        aware = datetime(2026, 12, 21, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        review = service.get_current_review(db, "user-2", now=aware)
        assert review is not None
        assert review["weekStart"] == "2026-12-14"


# ---------------------------------------------------------------------------
# 2. Ownership, status and occurred_on boundaries
# ---------------------------------------------------------------------------


def test_membership_only_self_active_and_boundary_days(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-13", value="5")  # Sunday before
        _add_record(db, "2026-12-14", value="10")  # Monday boundary
        _add_record(db, "2026-12-20", value="20")  # Sunday boundary
        _add_record(db, "2026-12-21", value="40")  # Monday after
        voided = _add_record(db, "2026-12-16", value="99")
        records_service.void_record(db, "user-1", voided.id)
        voided_other = _add_record(db, "2026-12-17", kind="reading", value=None, unit=None)
        records_service.void_record(db, "user-1", voided_other.id)
        _add_record(db, "2026-12-15", value="77", user_id="user-2")

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["weekStart"] == "2026-12-14"
        assert review["weekEnd"] == "2026-12-20"
        assert review["expense"]["count"] == 2
        assert review["expense"]["total"] == "30.00"
        assert review["expense"]["previous"] == {"total": "5.00", "count": 1}
        assert review["otherKinds"] == []
        assert review["summary"] == "这一周你花了 ¥30.00。"
        daily = review["daily"]
        assert [entry["records"] for entry in daily] == [1, 0, 0, 0, 0, 0, 1]
        assert [entry["expenseTotal"] for entry in daily] == [
            "10.00", "0.00", "0.00", "0.00", "0.00", "0.00", "20.00",
        ]
        # Reading a review never persists a snapshot or a seen marker.
        assert list(db.scalars(select(WeeklyReviewSeen))) == []

        # The other user's review only contains their own record.
        other = service.get_current_review(db, "user-2", now=NOW)
        assert other is not None
        assert other["expense"]["total"] == "77.00"
        assert other["expense"]["count"] == 1
        assert other["expense"]["previous"] is None


# ---------------------------------------------------------------------------
# 3. Expense: Decimal precision, count, zero structure
# ---------------------------------------------------------------------------


def test_expense_decimal_precision_count_and_zero_structure(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="0.1")
        _add_record(db, "2026-12-17", value="0.2")
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        # Decimal arithmetic, not float: 0.1 + 0.2 is exactly 0.30.
        assert review["expense"]["total"] == "0.30"
        assert review["expense"]["currency"] == "CNY"
        assert review["expense"]["count"] == 2
        assert review["summary"] == "这一周你花了 ¥0.30。"

        # A record without a primary value still counts as an expense record.
        _add_record(db, "2026-12-18", value=None, unit=None)
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["expense"]["total"] == "0.30"
        assert review["expense"]["count"] == 3

        # format_money rounds half up to two places: 0.30 + 12.345 = 12.645.
        _add_record(db, "2026-12-19", value="12.345")
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["expense"]["total"] == "12.65"
        assert review["expense"]["count"] == 4
        assert review["summary"] == "这一周你花了 ¥12.65。"
        by_date = {entry["date"]: entry for entry in review["daily"]}
        assert by_date["2026-12-16"]["expenseTotal"] == "0.10"
        assert by_date["2026-12-17"]["expenseTotal"] == "0.20"
        assert by_date["2026-12-18"]["expenseTotal"] == "0.00"
        assert by_date["2026-12-19"]["expenseTotal"] == "12.35"

        # No expense records: zero-value structure is still present.
        _add_record(
            db, "2026-12-16", kind="exercise", value="30", unit="minute",
            user_id="user-2",
        )
        other = service.get_current_review(db, "user-2", now=NOW)
        assert other is not None
        assert other["expense"] == {
            "total": "0.00",
            "currency": "CNY",
            "count": 0,
            "previous": None,
        }
        assert other["summary"] == "这一周你锻炼了 1 次、共 30 分钟。"


# ---------------------------------------------------------------------------
# 4. Exercise: minute/hour conversion, count without value, zero structure
# ---------------------------------------------------------------------------


def test_exercise_minute_hour_conversion_and_zero_structure(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-14", kind="exercise", value="30", unit="minute")
        _add_record(db, "2026-12-15", kind="exercise", value="45.5", unit="minute")
        _add_record(db, "2026-12-16", kind="exercise", value="1", unit="hour")
        _add_record(db, "2026-12-17", kind="exercise", value="0.5", unit="hour")
        _add_record(db, "2026-12-18", kind="exercise", value=None, unit=None)

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        # 30 + 45.5 + 60 + 30 = 165.5 minutes; the value-less record only counts.
        assert review["exercise"] == {
            "count": 5,
            "minutes": "165.5",
            "previous": None,
        }
        assert review["summary"] == "这一周你锻炼了 5 次、共 165.5 分钟。"

        # The hour->minute factor comes from the kind's stats_config.
        kind = db.get(RecordKind, "exercise")
        assert kind is not None
        kind.stats_config = {
            **(kind.stats_config or {}),
            "unitConversions": {"hour": {"to": "minute", "factor": 45}},
        }
        db.commit()
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        # 30 + 45.5 + 45 + 22.5 = 143.
        assert review["exercise"]["minutes"] == "143"
        assert review["exercise"]["count"] == 5

        # No exercise records: zero-value structure is still present.
        _add_record(db, "2026-12-16", value="12", user_id="user-2")
        other = service.get_current_review(db, "user-2", now=NOW)
        assert other is not None
        assert other["exercise"] == {
            "count": 0,
            "minutes": "0",
            "previous": None,
        }
        assert other["summary"] == "这一周你花了 ¥12.00。"


# ---------------------------------------------------------------------------
# 5. Sleep: hour/minute conversion, half-up average, null when no data
# ---------------------------------------------------------------------------


def test_sleep_conversion_average_rounding_and_null(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-14", kind="sleep", value="7", unit="hour")
        _add_record(db, "2026-12-15", kind="sleep", value="7.5", unit="hour")
        _add_record(db, "2026-12-16", kind="sleep", value="450", unit="minute")
        _add_record(db, "2026-12-17", kind="sleep", value=None, unit=None)

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        # (7 + 7.5 + 7.5) / 3 = 7.333... -> 7.3; the value-less record is skipped.
        assert review["sleep"] == {
            "nights": 3,
            "averageHours": "7.3",
            "previous": None,
        }
        assert review["summary"] == "这一周你睡了 3 晚、平均 7.3 小时。"

        # 7.2 and 7.3 average to 7.25 -> ROUND_HALF_UP gives 7.3 (not banker's 7.2).
        _add_record(db, "2026-12-14", kind="sleep", value="7.2", unit="hour", user_id="user-2")
        _add_record(db, "2026-12-15", kind="sleep", value="7.3", unit="hour", user_id="user-2")
        other = service.get_current_review(db, "user-2", now=NOW)
        assert other is not None
        assert other["sleep"] == {
            "nights": 2,
            "averageHours": "7.3",
            "previous": None,
        }

        # No sleep records at all in a week -> sleep is null.
        _add_record(db, "2026-12-01", value="8")
        older = service.build_weekly_review(
            db, "user-1", date(2026, 11, 30), tz_name="Asia/Shanghai", now=NOW
        )
        assert older is not None
        assert older["sleep"] is None
        assert older["summary"] == "这一周你花了 ¥8.00。"

        # Sleep records exist but none has a usable numeric value -> null.
        _add_record(db, "2026-11-18", kind="sleep", value=None, unit=None)
        no_values = service.build_weekly_review(
            db, "user-1", date(2026, 11, 16), tz_name="Asia/Shanghai", now=NOW
        )
        assert no_values is not None
        assert no_values["sleep"] is None
        assert no_values["summary"] == "这一周你记下了 1 条记录。"


# ---------------------------------------------------------------------------
# 6. Work log: entries and non-empty string data.tasks items
# ---------------------------------------------------------------------------


def test_work_log_entries_and_tasks_counting(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(
            db, "2026-12-14", kind="work_log", value=None, unit=None,
            data={"tasks": ["写周报", "  ", "", 5, None, "整理桌面"]},
        )
        _add_record(
            db, "2026-12-15", kind="work_log", value=None, unit=None,
            data={"tasks": ["开会"]},
        )
        _add_record(db, "2026-12-16", kind="work_log", value=None, unit=None, data={})
        _add_record(
            db, "2026-12-17", kind="work_log", value=None, unit=None,
            data={"tasks": "not-a-list"},
        )

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        # Only non-empty strings count: "写周报", "整理桌面", "开会" = 3.
        assert review["workLog"] == {"entries": 4, "tasks": 3}
        assert review["summary"] == "这一周你写了 4 条工作日志、记下 3 项任务。"
        assert review["expense"] == {
            "total": "0.00", "currency": "CNY", "count": 0, "previous": None,
        }
        assert review["exercise"] == {"count": 0, "minutes": "0", "previous": None}
        assert review["sleep"] is None
        assert review["otherKinds"] == []

        # No work_log records in a week -> workLog is null.
        _add_record(db, "2026-12-01", value="8")
        older = service.build_weekly_review(
            db, "user-1", date(2026, 11, 30), tz_name="Asia/Shanghai", now=NOW
        )
        assert older is not None
        assert older["workLog"] is None


# ---------------------------------------------------------------------------
# 7. Other kinds: catalog name fallback, sorting, exclusion of known kinds
# ---------------------------------------------------------------------------


def test_other_kinds_names_fallback_sorting_and_exclusions(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _add_kind(db, "travel", "旅行")
        _add_kind(db, "alpha", "Alpha")
        _add_kind(db, "beta", "Beta")

        _add_record(db, "2026-12-14", kind="reading", value=None, unit=None)
        _add_record(db, "2026-12-15", kind="reading", value=None, unit=None)
        _add_record(db, "2026-12-16", kind="mystery", value=None, unit=None)
        _add_record(db, "2026-12-17", kind="mystery", value=None, unit=None)
        _add_record(db, "2026-12-18", kind="travel", value=None, unit=None)
        _add_record(db, "2026-12-19", kind="alpha", value=None, unit=None)
        _add_record(db, "2026-12-20", kind="beta", value=None, unit=None)
        # The four known sections must never leak into otherKinds.
        _add_record(db, "2026-12-14", value="10")
        _add_record(db, "2026-12-14", kind="exercise", value="30", unit="minute")
        _add_record(db, "2026-12-14", kind="sleep", value="7", unit="hour")
        _add_record(
            db, "2026-12-14", kind="work_log", value=None, unit=None,
            data={"tasks": ["a", "b"]},
        )
        # Voided other-kind records are not counted.
        voided = _add_record(db, "2026-12-15", kind="reading", value=None, unit=None)
        records_service.void_record(db, "user-1", voided.id)

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["otherKinds"] == [
            {"kind": "mystery", "name": "mystery", "count": 2},
            {"kind": "reading", "name": "阅读", "count": 2},
            {"kind": "alpha", "name": "Alpha", "count": 1},
            {"kind": "beta", "name": "Beta", "count": 1},
            {"kind": "travel", "name": "旅行", "count": 1},
        ]
        assert {item["kind"] for item in review["otherKinds"]}.isdisjoint(
            {"expense", "exercise", "sleep", "work_log"}
        )
        assert review["summary"] == (
            "这一周你花了 ¥10.00，锻炼了 1 次、共 30 分钟，睡了 1 晚、平均 7 小时，"
            "写了 1 条工作日志、记下 2 项任务，"
            "还记录了mystery 2 条、阅读 2 条、Alpha 1 条、Beta 1 条、旅行 1 条。"
        )

        # No other kinds in a week -> empty list.
        _add_record(db, "2026-12-01", value="8")
        older = service.build_weekly_review(
            db, "user-1", date(2026, 11, 30), tz_name="Asia/Shanghai", now=NOW
        )
        assert older is not None
        assert older["otherKinds"] == []


# ---------------------------------------------------------------------------
# 8. Previous-week comparison
# ---------------------------------------------------------------------------


def test_previous_week_comparison_and_nulls(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # Current week 12-14..20.
        _add_record(db, "2026-12-14", value="20")
        _add_record(db, "2026-12-15", value="10")
        _add_record(db, "2026-12-16", kind="exercise", value="1", unit="hour")
        _add_record(db, "2026-12-17", kind="exercise", value="30", unit="minute")
        _add_record(db, "2026-12-18", kind="sleep", value="7.2", unit="hour")
        _add_record(db, "2026-12-19", kind="sleep", value="7.8", unit="hour")
        # Previous week 12-07..13.
        _add_record(db, "2026-12-07", value="5.50")
        _add_record(db, "2026-12-08", value="4.50")
        _add_record(db, "2026-12-09", kind="exercise", value="0.5", unit="hour")
        _add_record(db, "2026-12-10", kind="sleep", value="6.5", unit="hour")
        _add_record(db, "2026-12-11", kind="sleep", value="6.9", unit="hour")
        _add_record(db, "2026-12-12", kind="sleep", value="7.3", unit="hour")

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["expense"]["previous"] == {"total": "10.00", "count": 2}
        assert review["exercise"]["previous"] == {"count": 1, "minutes": "30"}
        assert review["sleep"]["previous"] == {"nights": 3, "averageHours": "6.9"}
        assert review["summary"] == (
            "这一周你花了 ¥30.00，锻炼了 2 次、共 90 分钟，睡了 2 晚、平均 7.5 小时。"
        )

        # Current-week data but an empty previous week -> every previous is null.
        _add_record(db, "2026-12-16", value="12", user_id="user-2")
        other = service.get_current_review(db, "user-2", now=NOW)
        assert other is not None
        assert other["expense"]["previous"] is None
        assert other["exercise"]["previous"] is None
        assert other["sleep"] is None

        # A previous-week section with data is reported even when the current
        # week has none for that section (neutral comparison only).
        _add_record(db, "2026-12-01", value="8")
        _add_record(db, "2026-11-24", kind="exercise", value="20", unit="minute")
        older = service.build_weekly_review(
            db, "user-1", date(2026, 11, 30), tz_name="Asia/Shanghai", now=NOW
        )
        assert older is not None
        assert older["expense"]["previous"] is None
        assert older["exercise"]["count"] == 0
        assert older["exercise"]["minutes"] == "0"
        assert older["exercise"]["previous"] == {"count": 1, "minutes": "20"}
        assert older["sleep"] is None


# ---------------------------------------------------------------------------
# 9. Daily seven-day footprint
# ---------------------------------------------------------------------------


def test_daily_seven_days_records_and_expense_totals(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-14", value="10.5")
        _add_record(db, "2026-12-14", kind="exercise", value="1", unit="hour")
        _add_record(db, "2026-12-16", kind="reading", value=None, unit=None)
        _add_record(db, "2026-12-20", value="20.25")
        _add_record(db, "2026-12-20", kind="sleep", value="7", unit="hour")
        # Outside the week and voided records never appear in daily.
        _add_record(db, "2026-12-13", value="99")
        _add_record(db, "2026-12-21", value="88")
        voided = _add_record(db, "2026-12-15", value="77")
        records_service.void_record(db, "user-1", voided.id)

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        daily = review["daily"]
        assert len(daily) == 7
        assert [entry["date"] for entry in daily] == [
            f"2026-12-{day}" for day in range(14, 21)
        ]
        assert [entry["records"] for entry in daily] == [2, 0, 1, 0, 0, 0, 2]
        assert [entry["expenseTotal"] for entry in daily] == [
            "10.50", "0.00", "0.00", "0.00", "0.00", "0.00", "20.25",
        ]
        assert all(
            set(entry) == {"date", "records", "expenseTotal"} for entry in daily
        )
        assert sum(entry["records"] for entry in daily) == 5


# ---------------------------------------------------------------------------
# 10. Empty weeks
# ---------------------------------------------------------------------------


def test_empty_week_returns_no_current_review_and_no_history(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # Only a record in the week still in progress (12-21..27).
        _add_record(db, "2026-12-22", value="12")

        assert service.get_current_review(db, "user-1", now=NOW) is None
        assert service.list_reviews(db, "user-1", now=NOW) == []
        assert service.get_current_review(db, "user-2", now=NOW) is None
        _assert_not_found(db, "user-1", WEEK_START)
        _assert_not_found(db, "user-1", PREV_WEEK_START)

        # Once the completed week has an active record, the review appears.
        _add_record(db, "2026-12-18", value="12")
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["expense"]["total"] == "12.00"
        reviews = service.list_reviews(db, "user-1", now=NOW)
        assert [item["weekStart"] for item in reviews] == ["2026-12-14"]


# ---------------------------------------------------------------------------
# 11. History: limit, newest first, only non-empty weeks, seenAt
# ---------------------------------------------------------------------------


def test_history_limit_order_skips_empty_weeks_and_carries_seen_at(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="10")
        _add_record(db, "2026-12-18", value="20")
        _add_record(db, "2026-12-09", value="5")
        _add_record(db, "2026-11-25", kind="exercise", value="30", unit="minute")
        _add_record(db, "2026-11-11", kind="sleep", value="7.5", unit="hour")
        _add_record(
            db, "2026-10-28", kind="work_log", value=None, unit=None,
            data={"tasks": ["a", "b"]},
        )
        # Ongoing week is never part of history.
        _add_record(db, "2026-12-22", value="99")

        reviews = service.list_reviews(db, "user-1", limit=12, now=NOW)
        assert [item["weekStart"] for item in reviews] == [
            "2026-12-14", "2026-12-07", "2026-11-23", "2026-11-09", "2026-10-26",
        ]
        # Gaps (11-30..12-06, 11-16..11-22, ...) are skipped, not returned empty.
        assert reviews[0]["expense"]["total"] == "30.00"
        assert reviews[1]["expense"]["total"] == "5.00"
        assert reviews[2]["exercise"]["minutes"] == "30"
        assert reviews[3]["sleep"]["averageHours"] == "7.5"
        assert reviews[4]["workLog"] == {"entries": 1, "tasks": 2}
        assert all(item["seenAt"] is None for item in reviews)

        # limit is the number of non-empty reviews returned, even across gaps.
        assert [
            item["weekStart"]
            for item in service.list_reviews(db, "user-1", limit=2, now=NOW)
        ] == ["2026-12-14", "2026-12-07"]
        assert [
            item["weekStart"]
            for item in service.list_reviews(db, "user-1", limit=4, now=NOW)
        ] == ["2026-12-14", "2026-12-07", "2026-11-23", "2026-11-09"]
        assert [
            item["weekStart"]
            for item in service.list_reviews(db, "user-1", limit=1, now=NOW)
        ] == ["2026-12-14"]
        assert service.list_reviews(db, "user-1", limit=0, now=NOW) == []

        # seenAt is per week and only set for the week that was opened.
        seen = service.mark_seen(
            db, "user-1", date(2026, 12, 7), now=datetime(2026, 12, 21, 5, 0, 0)
        )
        assert seen["seenAt"] == "2026-12-21T05:00:00.000Z"
        reviews = service.list_reviews(db, "user-1", limit=12, now=NOW)
        assert [item["seenAt"] for item in reviews] == [
            None, "2026-12-21T05:00:00.000Z", None, None, None,
        ]
        current = service.get_current_review(db, "user-1", now=NOW)
        assert current is not None
        assert current["seenAt"] is None


def test_history_default_limit_is_twelve(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        for index in range(13):
            day = WEEK_START - timedelta(days=7 * index) + timedelta(days=1)
            _add_record(db, day, value=str(index + 1))
        reviews = service.list_reviews(db, "user-1", now=NOW)
        assert len(reviews) == 12
        assert reviews[0]["weekStart"] == "2026-12-14"
        assert reviews[-1]["weekStart"] == (
            WEEK_START - timedelta(days=7 * 11)
        ).isoformat()


def test_zero_value_expense_only_week_has_neutral_fallback_summary(database) -> None:
    """count>0 but total=0 is still a review; summary must stay non-empty and neutral."""
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value=None, unit=None)
        _add_record(db, "2026-12-17", value="0")
        _add_record(db, "2026-12-18", value="0.00")

        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["expense"] == {
            "total": "0.00",
            "currency": "CNY",
            "count": 3,
            "previous": None,
        }
        assert review["summary"] == "这一周你记下了 3 条记录。"
        assert review["summary"].startswith("这一周你")
        assert review["summary"].endswith("。")
        assert "上周" not in review["summary"]


def test_history_summaries_are_week_neutral_and_never_say_last_week(database) -> None:
    """Current and historical reviews share the same week-neutral summary wording."""
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="10")  # current review week
        _add_record(db, "2026-12-09", value="5")  # history: expense
        _add_record(
            db, "2026-11-25", kind="exercise", value="30", unit="minute"
        )  # history: exercise

        reviews = service.list_reviews(db, "user-1", now=NOW)
        assert [item["weekStart"] for item in reviews] == [
            "2026-12-14", "2026-12-07", "2026-11-23",
        ]
        for item in reviews:
            assert item["summary"].startswith("这一周你")
            assert item["summary"].endswith("。")
            assert "上周" not in item["summary"]
        # Current and history share the same template (no separate "上周" copy).
        current = service.get_current_review(db, "user-1", now=NOW)
        assert current is not None
        assert current["summary"] == "这一周你花了 ¥10.00。"
        assert reviews[0]["summary"] == current["summary"]
        assert reviews[1]["summary"] == "这一周你花了 ¥5.00。"
        assert reviews[2]["summary"] == "这一周你锻炼了 1 次、共 30 分钟。"


# ---------------------------------------------------------------------------
# 12. Seen marker: first write wins, idempotent, 404 rules, user isolation
# ---------------------------------------------------------------------------


def test_seen_first_write_wins_and_is_idempotent(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="12")

        first_now = datetime(2026, 12, 21, 3, 0, 0)
        first = service.mark_seen(db, "user-1", WEEK_START, now=first_now)
        assert first["seenAt"] == "2026-12-21T03:00:00.000Z"
        assert first["weekStart"] == "2026-12-14"
        assert first["expense"]["total"] == "12.00"
        row = db.get(WeeklyReviewSeen, ("user-1", WEEK_START))
        assert row is not None
        assert row.seen_at == first_now
        assert row.created_at == first_now

        # A later call keeps the original seen_at and does not add a second row.
        second = service.mark_seen(
            db, "user-1", WEEK_START, now=datetime(2026, 12, 22, 5, 0, 0)
        )
        assert second["seenAt"] == "2026-12-21T03:00:00.000Z"
        db.expire_all()
        rows = list(db.scalars(select(WeeklyReviewSeen)))
        assert len(rows) == 1
        row = db.get(WeeklyReviewSeen, ("user-1", WEEK_START))
        assert row is not None
        assert row.seen_at == first_now

        # Current review and build helper both expose the stored marker.
        current = service.get_current_review(db, "user-1", now=NOW)
        assert current is not None
        assert current["seenAt"] == "2026-12-21T03:00:00.000Z"
        built = service.build_weekly_review(
            db, "user-1", WEEK_START, tz_name="Asia/Shanghai", now=NOW
        )
        assert built is not None
        assert built["seenAt"] == "2026-12-21T03:00:00.000Z"

        # A different completed week has its own (still unset) marker.
        _add_record(db, "2026-12-08", value="5")
        previous = service.build_weekly_review(
            db, "user-1", PREV_WEEK_START, tz_name="Asia/Shanghai", now=NOW
        )
        assert previous is not None
        assert previous["seenAt"] is None


def test_seen_rejects_invalid_weeks_and_never_marks_other_users(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="12")

        # Not a Monday (Tuesday 12-15).
        _assert_not_found(db, "user-1", date(2026, 12, 15))
        # The week in progress (Monday 12-21) is not finished yet.
        _assert_not_found(db, "user-1", date(2026, 12, 21))
        # Future weeks are never reviewable.
        _assert_not_found(db, "user-1", date(2026, 12, 28))
        # Completed but empty week.
        _assert_not_found(db, "user-1", date(2026, 11, 30))
        assert list(db.scalars(select(WeeklyReviewSeen))) == []

        # Another user's active record in the same week is visible only to them.
        _add_record(db, "2026-12-16", value="8", user_id="user-2")
        assert service.get_current_review(db, "user-2", now=NOW)["seenAt"] is None
        marked = service.mark_seen(
            db, "user-2", WEEK_START, now=datetime(2026, 12, 21, 4, 0, 0)
        )
        assert marked["seenAt"] == "2026-12-21T04:00:00.000Z"
        assert service.get_current_review(db, "user-1", now=NOW)["seenAt"] is None

        rows = list(
            db.scalars(select(WeeklyReviewSeen).order_by(WeeklyReviewSeen.user_id))
        )
        assert [(row.user_id, row.week_start) for row in rows] == [
            ("user-2", WEEK_START),
        ]

        # A week that only user-2 has data in cannot be marked by user-1.
        _add_record(db, "2026-11-25", value="6", user_id="user-2")
        _assert_not_found(db, "user-1", date(2026, 11, 23))
        assert db.get(WeeklyReviewSeen, ("user-1", date(2026, 11, 23))) is None
        other = service.build_weekly_review(
            db, "user-2", date(2026, 11, 23), tz_name="Asia/Shanghai", now=NOW
        )
        assert other is not None
        assert other["seenAt"] is None

        # Marking user-1's own week never creates a row for user-2.
        service.mark_seen(db, "user-1", WEEK_START, now=datetime(2026, 12, 21, 5, 0, 0))
        rows = list(db.scalars(select(WeeklyReviewSeen)))
        assert sorted((row.user_id, row.week_start.isoformat()) for row in rows) == [
            ("user-1", "2026-12-14"),
            ("user-2", "2026-12-14"),
        ]
        assert service.get_current_review(db, "user-2", now=NOW)["seenAt"] == (
            "2026-12-21T04:00:00.000Z"
        )


def test_seen_concurrent_insert_rolls_back_and_keeps_first_marker(
    database, monkeypatch
) -> None:
    """A lost primary-key race must keep the first writer's seen_at."""
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="12")
        earlier = datetime(2026, 12, 21, 1, 0, 0)
        db.add(
            WeeklyReviewSeen(
                user_id="user-1",
                week_start=WEEK_START,
                seen_at=earlier,
                created_at=earlier,
            )
        )
        db.commit()

        # Simulate a concurrent request: build + existence check both miss the
        # row, then our INSERT hits the composite primary key.
        original_get = db.get
        lookups = {"count": 0}

        def stale_get(entity, ident, **kwargs):
            if entity is WeeklyReviewSeen:
                lookups["count"] += 1
                if lookups["count"] <= 2:
                    return None
            return original_get(entity, ident, **kwargs)

        monkeypatch.setattr(db, "get", stale_get)
        result = service.mark_seen(
            db, "user-1", WEEK_START, now=datetime(2026, 12, 22, 6, 0, 0)
        )
        assert result["seenAt"] == "2026-12-21T01:00:00.000Z"
        monkeypatch.setattr(db, "get", original_get)
        rows = list(db.scalars(select(WeeklyReviewSeen)))
        assert len(rows) == 1
        assert rows[0].seen_at == earlier


# ---------------------------------------------------------------------------
# 13. Editing / voiding records recomputes on the next read
# ---------------------------------------------------------------------------


def test_edit_and_void_records_recompute_and_keep_seen_state(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        expense = _add_record(db, "2026-12-16", value="10")
        exercise = _add_record(
            db, "2026-12-17", kind="exercise", value="1", unit="hour"
        )
        reading = _add_record(db, "2026-12-18", kind="reading", value=None, unit=None)

        marked = service.mark_seen(
            db, "user-1", WEEK_START, now=datetime(2026, 12, 21, 3, 0, 0)
        )
        seen_at = marked["seenAt"]
        assert seen_at == "2026-12-21T03:00:00.000Z"

        # Edit the expense amount -> the review reflects it immediately.
        records_service.update_record(
            db,
            "user-1",
            expense.id,
            RecordUpdate.model_validate(
                {"expectedVersion": expense.version, "primaryValue": "25.5"}
            ),
        )
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["expense"]["total"] == "25.50"
        assert review["expense"]["count"] == 1
        assert review["summary"] == (
            "这一周你花了 ¥25.50，锻炼了 1 次、共 60 分钟，还记录了阅读 1 条。"
        )
        assert review["seenAt"] == seen_at

        # Move the expense to the previous week -> current week no longer has it,
        # and the previous-week comparison picks it up.
        expense = db.get(type(expense), expense.id)
        assert expense is not None
        records_service.update_record(
            db,
            "user-1",
            expense.id,
            RecordUpdate.model_validate(
                {"expectedVersion": expense.version, "occurredOn": "2026-12-13"}
            ),
        )
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["expense"]["total"] == "0.00"
        assert review["expense"]["count"] == 0
        assert review["expense"]["previous"] == {"total": "25.50", "count": 1}
        assert [entry["records"] for entry in review["daily"]] == [0, 0, 0, 1, 1, 0, 0]
        assert all(entry["expenseTotal"] == "0.00" for entry in review["daily"])
        assert review["summary"] == "这一周你锻炼了 1 次、共 60 分钟，还记录了阅读 1 条。"
        assert review["seenAt"] == seen_at

        # Void the exercise -> exercise falls back to zero and is omitted.
        records_service.void_record(db, "user-1", exercise.id)
        review = service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["exercise"] == {"count": 0, "minutes": "0", "previous": None}
        assert review["summary"] == "这一周你还记录了阅读 1 条。"
        assert [entry["records"] for entry in review["daily"]] == [0, 0, 0, 0, 1, 0, 0]

        # Void the last current-week record -> no review; history still has the
        # week the expense was moved to.
        records_service.void_record(db, "user-1", reading.id)
        assert service.get_current_review(db, "user-1", now=NOW) is None
        history = service.list_reviews(db, "user-1", now=NOW)
        assert [item["weekStart"] for item in history] == ["2026-12-07"]
        assert history[0]["expense"]["total"] == "25.50"
        # An existing seen row does not make an empty week reviewable.
        assert db.get(WeeklyReviewSeen, ("user-1", WEEK_START)) is not None
        _assert_not_found(db, "user-1", WEEK_START)

        # Void the remaining record -> history is empty too.
        records_service.void_record(db, "user-1", expense.id)
        assert service.list_reviews(db, "user-1", now=NOW) == []


# ---------------------------------------------------------------------------
# 14. Migration: revision chain, metadata and offline SQL
# ---------------------------------------------------------------------------


def _migration_ops(func_name: str) -> list[tuple[str, str]]:
    tree = ast.parse(MIGRATION_PATH.read_text(encoding="utf-8"))
    result: list[tuple[str, str]] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and isinstance(child.func.value, ast.Name)
                    and child.func.value.id == "op"
                    and child.args
                    and isinstance(child.args[0], ast.Constant)
                    and isinstance(child.args[0].value, str)
                ):
                    result.append((child.func.attr, child.args[0].value))
    return result


def test_weekly_review_migration_revision_chain_and_ops() -> None:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["20261226_0007"]
    revision = script.get_revision("20261224_0005")
    assert revision is not None
    assert revision.down_revision == "20261223_0004"
    lineage = [
        rev.revision
        for rev in script.walk_revisions(base="base", head="20261226_0007")
    ]
    assert lineage == [
        "20261226_0007",
        "20261225_0006",
        "20261224_0005",
        "20261223_0004",
        "20261222_0003",
        "20261221_0002",
        "20261221_0001",
    ]
    assert _migration_ops("upgrade") == [("create_table", "weekly_review_seen")]
    assert _migration_ops("downgrade") == [("drop_table", "weekly_review_seen")]


def test_weekly_review_seen_metadata_contract() -> None:
    table = Base.metadata.tables["weekly_review_seen"]
    assert [column.name for column in table.columns] == [
        "user_id", "week_start", "seen_at", "created_at",
    ]
    assert [column.name for column in table.primary_key.columns] == [
        "user_id", "week_start",
    ]
    assert {fk.target_fullname for fk in table.c.user_id.foreign_keys} == {"users.id"}
    assert next(iter(table.c.user_id.foreign_keys)).ondelete == "CASCADE"
    assert table.c.user_id.nullable is False
    assert table.c.week_start.nullable is False
    assert isinstance(table.c.week_start.type, Date)
    assert table.c.seen_at.nullable is False
    assert table.c.created_at.nullable is False
    assert table.c.seen_at.type.dialect_impl(mysql.dialect()).fsp == 3
    assert table.c.created_at.type.dialect_impl(mysql.dialect()).fsp == 3
    assert WeeklyReviewSeen.__tablename__ == "weekly_review_seen"
    ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
    assert "DATETIME(3)" in ddl
    assert "PRIMARY KEY (user_id, week_start)" in ddl
    assert "ON DELETE CASCADE" in ddl


def test_weekly_review_migration_offline_sql_only_touches_new_table() -> None:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    buffer_up = io.StringIO()
    with redirect_stdout(buffer_up):
        command.upgrade(config, "20261223_0004:20261224_0005", sql=True)
    sql_up = buffer_up.getvalue()
    assert "CREATE TABLE weekly_review_seen" in sql_up
    assert "PRIMARY KEY (user_id, week_start)" in sql_up
    assert "ON DELETE CASCADE" in sql_up
    assert "DROP TABLE" not in sql_up
    assert "ALTER TABLE" not in sql_up
    buffer_down = io.StringIO()
    with redirect_stdout(buffer_down):
        command.downgrade(config, "20261224_0005:20261223_0004", sql=True)
    sql_down = buffer_down.getvalue()
    assert "DROP TABLE weekly_review_seen" in sql_down
    assert "CREATE TABLE" not in sql_down
    assert "ALTER TABLE" not in sql_down


# ---------------------------------------------------------------------------
# API: auth, current, list, seen
# ---------------------------------------------------------------------------


def test_weekly_review_api_requires_auth(client) -> None:
    for method, path in (
        ("get", "/api/v1/weekly-reviews/current"),
        ("get", "/api/v1/weekly-reviews"),
        ("post", "/api/v1/weekly-reviews/2026-12-14/seen"),
    ):
        response = getattr(client, method)(path)
        assert response.status_code == 401, (method, path)
        body = response.json()["error"]
        assert body["code"] == "UNAUTHORIZED"
        assert set(body) == {"code", "message", "fields"}
    invalid = client.get(
        "/api/v1/weekly-reviews/current",
        headers={"Authorization": "Bearer not-a-valid-token"},
    )
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "UNAUTHORIZED"


def test_api_current_review_full_shape_and_empty_week(client, database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        week = _current_week()

        empty = client.get(
            "/api/v1/weekly-reviews/current", headers=auth_headers("user-2")
        )
        assert empty.status_code == 200
        assert empty.json() == {"data": {"review": None}}
        empty_list = client.get(
            "/api/v1/weekly-reviews", headers=auth_headers("user-2")
        )
        assert empty_list.status_code == 200
        assert empty_list.json() == {"data": {"reviews": []}}

        def day(offset: int) -> str:
            return (week + timedelta(days=offset)).isoformat()

        _add_record(db, day(0), value="10.50")
        _add_record(db, day(0), kind="exercise", value="1", unit="hour")
        _add_record(db, day(2), kind="sleep", value="7.5", unit="hour")
        _add_record(
            db, day(2), kind="work_log", value=None, unit=None,
            data={"tasks": ["写周报", "整理桌面", ""]},
        )
        _add_record(db, day(4), kind="reading", value=None, unit=None)
        _add_record(db, day(4), value="4.50")
        _add_record(db, day(6), kind="exercise", value="30", unit="minute")
        _add_record(db, day(6), kind="sleep", value="450", unit="minute")

        # user-2 still sees an empty current review after user-1 has data.
        still_empty = client.get(
            "/api/v1/weekly-reviews/current", headers=auth_headers("user-2")
        )
        assert still_empty.status_code == 200
        assert still_empty.json() == {"data": {"review": None}}

        response = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"data"}
        review = body["data"]["review"]
        assert set(review) == {
            "weekStart", "weekEnd", "timezone", "summary", "expense",
            "exercise", "sleep", "workLog", "otherKinds", "daily", "goals",
            "seenAt", "commentary",
        }
        # GET never calls a model: without a cache the field is null.
        assert review["commentary"] is None
        assert review["goals"] == []
        assert review["weekStart"] == week.isoformat()
        assert review["weekEnd"] == (week + timedelta(days=6)).isoformat()
        assert review["timezone"] == "Asia/Shanghai"
        assert review["summary"] == (
            "这一周你花了 ¥15.00，锻炼了 2 次、共 90 分钟，睡了 2 晚、平均 7.5 小时，"
            "写了 1 条工作日志、记下 2 项任务，还记录了阅读 1 条。"
        )
        assert review["expense"] == {
            "total": "15.00", "currency": "CNY", "count": 2, "previous": None,
        }
        assert review["exercise"] == {
            "count": 2, "minutes": "90", "previous": None,
        }
        assert review["sleep"] == {
            "nights": 2, "averageHours": "7.5", "previous": None,
        }
        assert review["workLog"] == {"entries": 1, "tasks": 2}
        assert review["otherKinds"] == [
            {"kind": "reading", "name": "阅读", "count": 1}
        ]
        assert review["seenAt"] is None
        assert len(review["daily"]) == 7
        assert [entry["date"] for entry in review["daily"]] == [
            day(offset) for offset in range(7)
        ]
        assert [entry["records"] for entry in review["daily"]] == [2, 0, 2, 0, 2, 0, 2]
        assert [entry["expenseTotal"] for entry in review["daily"]] == [
            "10.50", "0.00", "0.00", "0.00", "4.50", "0.00", "0.00",
        ]

        # POST .../seen returns the same review with a UTC Z millisecond seenAt.
        seen = client.post(
            f"/api/v1/weekly-reviews/{week.isoformat()}/seen",
            headers=auth_headers(),
        )
        assert seen.status_code == 200
        seen_review = seen.json()["data"]["review"]
        assert set(seen.json()["data"]) == {"review"}
        seen_at = seen_review["seenAt"]
        assert isinstance(seen_at, str) and seen_at.endswith("Z")
        parsed = datetime.fromisoformat(seen_at.replace("Z", "+00:00"))
        assert parsed.utcoffset() == timedelta(0)
        assert seen_review["expense"] == review["expense"]
        assert seen_review["summary"] == review["summary"]

        # GET current now reports the marker; the rest of the payload is unchanged.
        after = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
        assert after.status_code == 200
        after_review = after.json()["data"]["review"]
        assert after_review["seenAt"] == seen_at
        assert {k: v for k, v in after_review.items() if k != "seenAt"} == {
            k: v for k, v in review.items() if k != "seenAt"
        }


def test_api_list_reviews_limit_order_isolation_and_validation(client, database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        week = _current_week()
        w0 = week
        w1 = week - timedelta(days=7)
        w2 = week - timedelta(days=14)
        w3 = week - timedelta(days=21)
        _add_record(db, (w0 + timedelta(days=1)).isoformat(), value="10")
        _add_record(db, (w1 + timedelta(days=1)).isoformat(), value="5")
        _add_record(db, (w3 + timedelta(days=1)).isoformat(), value="3")
        # user-2 only has a record in the week user-1 skipped (w2).
        _add_record(
            db, (w2 + timedelta(days=1)).isoformat(), value="7", user_id="user-2"
        )

    response = client.get("/api/v1/weekly-reviews", headers=auth_headers())
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"data"}
    assert set(body["data"]) == {"reviews"}
    reviews = body["data"]["reviews"]
    assert [item["weekStart"] for item in reviews] == [
        w0.isoformat(), w1.isoformat(), w3.isoformat(),
    ]
    assert all(item["seenAt"] is None for item in reviews)
    assert all(len(item["daily"]) == 7 for item in reviews)

    # limit is validated 1..52 and selects the newest non-empty reviews.
    assert [
        item["weekStart"]
        for item in client.get(
            "/api/v1/weekly-reviews?limit=1", headers=auth_headers()
        ).json()["data"]["reviews"]
    ] == [w0.isoformat()]
    assert [
        item["weekStart"]
        for item in client.get(
            "/api/v1/weekly-reviews?limit=2", headers=auth_headers()
        ).json()["data"]["reviews"]
    ] == [w0.isoformat(), w1.isoformat()]
    assert len(
        client.get("/api/v1/weekly-reviews?limit=52", headers=auth_headers()).json()[
            "data"
        ]["reviews"]
    ) == 3
    for bad in ("limit=0", "limit=53", "limit=-1", "limit=abc"):
        invalid = client.get(f"/api/v1/weekly-reviews?{bad}", headers=auth_headers())
        assert invalid.status_code == 400, bad
        assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"

    # User isolation: each user only sees their own weeks.
    other = client.get("/api/v1/weekly-reviews", headers=auth_headers("user-2"))
    assert other.status_code == 200
    assert [item["weekStart"] for item in other.json()["data"]["reviews"]] == [
        w2.isoformat()
    ]

    # seenAt from POST .../seen appears in the list for that week only.
    marked = client.post(
        f"/api/v1/weekly-reviews/{w1.isoformat()}/seen", headers=auth_headers()
    )
    assert marked.status_code == 200
    seen_at = marked.json()["data"]["review"]["seenAt"]
    assert seen_at is not None
    listed = client.get("/api/v1/weekly-reviews", headers=auth_headers()).json()[
        "data"
    ]["reviews"]
    by_week = {item["weekStart"]: item for item in listed}
    assert by_week[w1.isoformat()]["seenAt"] == seen_at
    assert by_week[w0.isoformat()]["seenAt"] is None
    assert by_week[w3.isoformat()]["seenAt"] is None
    # user-2's review is unaffected by user-1's seen marker.
    other_after = client.get(
        "/api/v1/weekly-reviews", headers=auth_headers("user-2")
    ).json()["data"]["reviews"]
    assert other_after[0]["seenAt"] is None


def test_api_current_null_when_last_week_empty_but_history_returns_two_weeks_ago(
    client, database
) -> None:
    """Last completed week empty, two weeks ago has data: current null, list keeps it."""
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        week = _current_week()
        two_weeks_ago = week - timedelta(days=14)
        _add_record(
            db, (two_weeks_ago + timedelta(days=2)).isoformat(), value="18.50"
        )

    current = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
    assert current.status_code == 200
    assert current.json() == {"data": {"review": None}}

    listed = client.get("/api/v1/weekly-reviews", headers=auth_headers())
    assert listed.status_code == 200
    reviews = listed.json()["data"]["reviews"]
    assert [item["weekStart"] for item in reviews] == [two_weeks_ago.isoformat()]
    review = reviews[0]
    assert review["weekEnd"] == (two_weeks_ago + timedelta(days=6)).isoformat()
    assert review["expense"]["total"] == "18.50"
    assert review["expense"]["count"] == 1
    assert review["summary"] == "这一周你花了 ¥18.50。"
    assert review["summary"].startswith("这一周你")
    assert "上周" not in review["summary"]
    assert review["seenAt"] is None


def test_api_history_limit_one_skips_empty_weeks(client, database) -> None:
    """limit=1 must still reach the most recent non-empty week across gaps."""
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        week = _current_week()
        latest_data_week = week - timedelta(days=21)
        older_data_week = week - timedelta(days=42)
        _add_record(
            db, (latest_data_week + timedelta(days=1)).isoformat(), value="9"
        )
        _add_record(
            db, (older_data_week + timedelta(days=1)).isoformat(), value="4"
        )

    listed = client.get(
        "/api/v1/weekly-reviews?limit=1", headers=auth_headers()
    )
    assert listed.status_code == 200
    reviews = listed.json()["data"]["reviews"]
    assert [item["weekStart"] for item in reviews] == [latest_data_week.isoformat()]
    assert reviews[0]["expense"]["total"] == "9.00"
    assert reviews[0]["summary"] == "这一周你花了 ¥9.00。"
    assert "上周" not in reviews[0]["summary"]

    # limit=2 then includes the next non-empty week, still skipping the gaps.
    two = client.get(
        "/api/v1/weekly-reviews?limit=2", headers=auth_headers()
    ).json()["data"]["reviews"]
    assert [item["weekStart"] for item in two] == [
        latest_data_week.isoformat(),
        older_data_week.isoformat(),
    ]


def test_api_seen_idempotent_404_and_user_isolation(client, database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        week = _current_week()
        prev_week = week - timedelta(days=7)
        only_u2_week = week - timedelta(days=14)
        empty_week = week - timedelta(days=21)
        _add_record(db, (week + timedelta(days=2)).isoformat(), value="12")
        _add_record(db, (prev_week + timedelta(days=1)).isoformat(), value="5")
        _add_record(
            db, (week + timedelta(days=3)).isoformat(), value="8", user_id="user-2"
        )
        _add_record(
            db,
            (only_u2_week + timedelta(days=1)).isoformat(),
            value="6",
            user_id="user-2",
        )

    url = f"/api/v1/weekly-reviews/{week.isoformat()}/seen"
    first = client.post(url, headers=auth_headers())
    assert first.status_code == 200
    review = first.json()["data"]["review"]
    assert review["weekStart"] == week.isoformat()
    assert review["expense"]["total"] == "12.00"
    seen_at = review["seenAt"]
    assert isinstance(seen_at, str) and seen_at.endswith("Z")

    # Idempotent: the second call returns the original seen_at.
    again = client.post(url, headers=auth_headers())
    assert again.status_code == 200
    assert again.json()["data"]["review"]["seenAt"] == seen_at
    with factory() as check_db:
        rows = list(check_db.scalars(select(WeeklyReviewSeen)))
        assert [(row.user_id, row.week_start) for row in rows] == [
            ("user-1", week)
        ]

    # Current + history expose the marker; other weeks stay unread.
    current = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
    assert current.status_code == 200
    assert current.json()["data"]["review"]["seenAt"] == seen_at
    listed = client.get("/api/v1/weekly-reviews", headers=auth_headers()).json()[
        "data"
    ]["reviews"]
    by_week = {item["weekStart"]: item for item in listed}
    assert by_week[week.isoformat()]["seenAt"] == seen_at
    assert by_week[prev_week.isoformat()]["seenAt"] is None

    # 404: not a Monday / ongoing week / future week / completed empty week.
    for bad in (
        week + timedelta(days=1),
        week + timedelta(days=7),
        week + timedelta(days=14),
        empty_week,
    ):
        response = client.post(
            f"/api/v1/weekly-reviews/{bad.isoformat()}/seen",
            headers=auth_headers(),
        )
        assert response.status_code == 404, bad
        error = response.json()["error"]
        assert error["code"] == "WEEKLY_REVIEW_NOT_FOUND"
        assert set(error) == {"code", "message", "fields"}

    # Another user's week cannot be marked; no row is created for user-1.
    foreign = client.post(
        f"/api/v1/weekly-reviews/{only_u2_week.isoformat()}/seen",
        headers=auth_headers(),
    )
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "WEEKLY_REVIEW_NOT_FOUND"
    with factory() as check_db:
        assert check_db.get(WeeklyReviewSeen, ("user-1", only_u2_week)) is None
        assert check_db.get(WeeklyReviewSeen, ("user-2", only_u2_week)) is None

    # user-2 is still unread and can only mark their own review.
    other_current = client.get(
        "/api/v1/weekly-reviews/current", headers=auth_headers("user-2")
    )
    assert other_current.json()["data"]["review"]["seenAt"] is None
    other_mark = client.post(url, headers=auth_headers("user-2"))
    assert other_mark.status_code == 200
    assert other_mark.json()["data"]["review"]["seenAt"] is not None
    with factory() as check_db:
        rows = list(
            check_db.scalars(
                select(WeeklyReviewSeen).order_by(WeeklyReviewSeen.user_id)
            )
        )
        assert [(row.user_id, row.week_start) for row in rows] == [
            ("user-1", week),
            ("user-2", week),
        ]
    # user-1's original seen_at was not overwritten by user-2's mark.
    assert client.get(
        "/api/v1/weekly-reviews/current", headers=auth_headers()
    ).json()["data"]["review"]["seenAt"] == seen_at

    # Malformed date -> existing validation error envelope (400 VALIDATION_ERROR).
    invalid = client.post(
        "/api/v1/weekly-reviews/not-a-date/seen", headers=auth_headers()
    )
    assert invalid.status_code == 400
    error = invalid.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert "week_start" in error["fields"]
    invalid_calendar = client.post(
        "/api/v1/weekly-reviews/2026-13-40/seen", headers=auth_headers()
    )
    assert invalid_calendar.status_code == 400
    assert invalid_calendar.json()["error"]["code"] == "VALIDATION_ERROR"


def test_api_seen_date_min_returns_404_instead_of_date_overflow(client, database) -> None:
    """0001-01-01 is a Monday accepted by FastAPI but cannot have a previous week."""
    _engine, factory = database
    with factory() as db:
        assert (
            service.build_weekly_review(
                db, "user-1", date.min, tz_name="Asia/Shanghai"
            )
            is None
        )
    response = client.post(
        "/api/v1/weekly-reviews/0001-01-01/seen", headers=auth_headers()
    )
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "WEEKLY_REVIEW_NOT_FOUND"
    assert set(error) == {"code", "message", "fields"}


def test_openapi_declares_weekly_review_routes_and_error_responses() -> None:
    schema = app.openapi()
    paths = schema["paths"]
    assert "/api/v1/weekly-reviews" in paths
    assert "/api/v1/weekly-reviews/current" in paths
    seen_path = "/api/v1/weekly-reviews/{week_start}/seen"
    assert seen_path in paths
    assert "get" in paths["/api/v1/weekly-reviews/current"]
    assert "get" in paths["/api/v1/weekly-reviews"]
    seen_op = paths[seen_path]["post"]
    assert "weekly-reviews" in seen_op["tags"]
    assert {"400", "401", "404"}.issubset(seen_op["responses"])
    assert seen_op["responses"]["404"]["content"][
        "application/json; charset=utf-8"
    ]["example"]["error"]["code"] == "WEEKLY_REVIEW_NOT_FOUND"
    assert seen_op["responses"]["401"]["content"][
        "application/json; charset=utf-8"
    ]["example"]["error"]["code"] == "UNAUTHORIZED"
    # FastAPI's automatic 422 is stripped by the project's custom OpenAPI.
    assert "422" not in seen_op["responses"]
    assert "401" in paths["/api/v1/weekly-reviews/current"]["get"]["responses"]
