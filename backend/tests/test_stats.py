from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.core.errors import APIError
from app.models.records import RecordKind
from app.schemas.stats import StatsQuery
from app.services import kinds as kinds_service
from app.services import records as records_service
from app.services import stats as stats_service
from helpers_records import (
    UTC_NOW,
    add_user_message,
    client,
    database,
    make_record,
    seed_kinds,
    set_user_timezone,
)

FIXED_NOW = datetime(2026, 12, 22, 2, 0, 0)


def q(**kwargs):
    return StatsQuery.model_validate(kwargs)


def test_week_month_timezone_buckets_and_voided_exclusion(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="12 月多笔支出", created_at=UTC_NOW)
        rows = [
            ("2026-12-20", "23:30", "10", "零食"),
            ("2026-12-21", "00:30", "20", "零食"),
            ("2026-12-22", "12:00", "30", "餐饮"),
            ("2026-12-27", "23:59", "40", "零食"),
            ("2026-12-28", "00:01", "50", "交通"),
        ]
        records = []
        for index, (day, clock, value, category) in enumerate(rows):
            records.append(
                make_record(
                    db, kind="expense", title=f"支出 {index}", occurredOn=day,
                    localTime=clock, primaryValue=value, primaryUnit="CNY",
                    category=category, source_message_id=msg.id,
                )
            )
        # Monday 00:30 Shanghai is still Sunday 16:30 UTC; stored UTC date differs.
        assert records[1].occurred_at == datetime(2026, 12, 20, 16, 30, 0)
        assert records[1].occurred_on == date(2026, 12, 21)
        # Sunday 23:59 Shanghai is 15:59 UTC the same local day.
        assert records[3].occurred_at == datetime(2026, 12, 27, 15, 59, 0)

        week = stats_service.query_stats(
            db, "user-1",
            kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27",
            groupBy="day", now=FIXED_NOW,
        )
        assert week.value == "90" and week.displayValue == "90.00 元"
        assert week.unit == "CNY" and week.unitLabel == "元"
        assert week.recordCount == 3 and week.activeDays == 3
        assert week.empty is False and week.message is None
        assert week.timezone == "Asia/Shanghai"
        assert (week.range.from_, week.range.to) == ("2026-12-21", "2026-12-27")
        assert week.generatedAt == "2026-12-22T02:00:00.000Z"
        assert week.metricLabel == "金额" and week.kindName == "支出"
        assert [(b.key, b.value, b.displayValue, b.recordCount) for b in week.buckets] == [
            ("2026-12-21", "20", "20.00 元", 1),
            ("2026-12-22", "30", "30.00 元", 1),
            ("2026-12-27", "40", "40.00 元", 1),
        ]
        assert week.buckets[0].from_ == "2026-12-21" == week.buckets[0].to
        as_dict = week.to_dict()
        assert as_dict["range"] == {"from": "2026-12-21", "to": "2026-12-27"}
        assert as_dict["buckets"][1]["from"] == "2026-12-22"

        prev_week = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-14", occurredOnTo="2026-12-20", groupBy="week",
        )
        assert prev_week.value == "10" and [b.value for b in prev_week.buckets] == ["10"]
        assert prev_week.buckets[0].key == "2026-W51"
        assert prev_week.buckets[0].from_ == "2026-12-14" and prev_week.buckets[0].to == "2026-12-20"

        month = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-01", occurredOnTo="2026-12-31", groupBy="week",
        )
        assert month.value == "150" and month.recordCount == 5
        assert [(b.key, b.label, b.value, b.from_, b.to) for b in month.buckets] == [
            ("2026-W51", "2026-W51", "10", "2026-12-14", "2026-12-20"),
            ("2026-W52", "2026-W52", "90", "2026-12-21", "2026-12-27"),
            ("2026-W53", "2026-W53", "50", "2026-12-28", "2027-01-03"),
        ]
        by_month = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="count",
            occurredOnFrom="2026-11-01", occurredOnTo="2027-01-31", groupBy="month",
        )
        assert [(b.key, b.value) for b in by_month.buckets] == [("2026-12", "5")]
        assert by_month.value == "5" and by_month.metricLabel == "记录数"

        # Voiding one record removes it from value and buckets but keeps activeDays accurate.
        records_service.void_record(db, "user-1", records[2].id)
        week_after = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27", groupBy="day",
        )
        assert week_after.value == "60" and week_after.recordCount == 2 and week_after.activeDays == 2
        assert [b.key for b in week_after.buckets] == ["2026-12-21", "2026-12-27"]
        month_after = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-01", occurredOnTo="2026-12-31", groupBy="week",
        )
        assert month_after.value == "120"

        # Another user never sees these facts.
        other = stats_service.query_stats(
            db, "user-2", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-01", occurredOnTo="2026-12-31", groupBy="week",
        )
        assert other.empty is True and other.recordCount == 0 and other.value is None


def test_user_timezone_controls_day_bucket_boundaries(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        set_user_timezone(db, "user-1", "America/Los_Angeles")
        msg = add_user_message(db, "user-1", content="洛杉矶深夜支出", created_at=UTC_NOW)
        la = make_record(
            db, kind="expense", title="深夜消费", occurredOn="2026-12-22",
            localTime="23:30", primaryValue="25", primaryUnit="CNY", source_message_id=msg.id,
        )
        # 23:30 PST (UTC-8) is 07:30 UTC on 2026-12-23.
        assert la.occurred_at == datetime(2026, 12, 23, 7, 30, 0)
        assert la.occurred_on == date(2026, 12, 22)
        included = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-22", occurredOnTo="2026-12-22", groupBy="day",
        )
        assert included.value == "25" and included.timezone == "America/Los_Angeles"
        assert [b.key for b in included.buckets] == ["2026-12-22"]
        excluded = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-23", occurredOnTo="2026-12-23", groupBy="day",
        )
        assert excluded.empty is True and excluded.value is None


def test_primary_and_metric_aggregations_no_double_counting(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="本周运动")
        base = {"kind": "exercise", "primaryUnit": "minute", "source_message_id": msg.id}
        r1 = make_record(
            db, title="跑步", occurredOn="2026-12-22", localTime="07:00", primaryValue="30",
            metrics=[{"key": "distance_km", "value": "5", "unit": "km"}, {"key": "calories", "value": "300", "unit": "kcal"}],
            **base,
        )
        r2 = make_record(
            db, title="骑行", occurredOn="2026-12-23", localTime="08:00", primaryValue="60",
            metrics=[{"key": "distance_km", "value": "3", "unit": "km"}], **base,
        )
        r3 = make_record(
            db, title="拉伸", occurredOn="2026-12-24", localTime="09:00", primaryValue="45", **base,
        )
        r4 = make_record(
            db, title="散步", occurredOn="2026-12-22", localTime="18:00", primaryValue="15", **base,
        )
        rng = dict(kind="exercise", occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27")

        total = stats_service.query_stats(db, "user-1", aggregation="sum", **rng)
        assert total.value == "150" and total.displayValue == "150 分钟"
        assert total.recordCount == 4 and total.activeDays == 3
        # Primary 150 is not added to calories/distance; each metric is independent.
        distance = stats_service.query_stats(db, "user-1", aggregation="sum", metric="distance_km", **rng)
        assert distance.value == "8" and distance.unit == "km" and distance.unitLabel == "公里"
        assert distance.displayValue == "8 公里" and distance.recordCount == 2 and distance.activeDays == 2
        assert distance.metricLabel == "距离"
        calories = stats_service.query_stats(db, "user-1", aggregation="sum", metric="calories", **rng)
        assert calories.value == "300" and calories.recordCount == 1 and calories.displayValue == "300 千卡"

        avg_primary = stats_service.query_stats(db, "user-1", aggregation="average", **rng)
        assert avg_primary.value == "37.5" and avg_primary.displayValue == "37.5 分钟" and avg_primary.recordCount == 4
        # Average distance is over the two records that have it, not over all 4 records.
        avg_distance = stats_service.query_stats(db, "user-1", aggregation="average", metric="distance_km", **rng)
        assert avg_distance.value == "4" and avg_distance.recordCount == 2
        assert stats_service.query_stats(db, "user-1", aggregation="min", **rng).value == "15"
        assert stats_service.query_stats(db, "user-1", aggregation="max", **rng).value == "60"
        assert stats_service.query_stats(db, "user-1", aggregation="min", metric="distance_km", **rng).value == "3"
        assert stats_service.query_stats(db, "user-1", aggregation="max", metric="distance_km", **rng).value == "5"

        grouped = stats_service.query_stats(db, "user-1", aggregation="sum", groupBy="day", **rng)
        assert [(b.key, b.value, b.recordCount, b.activeDays) for b in grouped.buckets] == [
            ("2026-12-22", "45", 2, 1), ("2026-12-23", "60", 1, 1), ("2026-12-24", "45", 1, 1),
        ]
        grouped_distance = stats_service.query_stats(
            db, "user-1", aggregation="average", metric="distance_km", groupBy="day", **rng
        )
        assert [(b.key, b.value, b.recordCount) for b in grouped_distance.buckets] == [
            ("2026-12-22", "5", 1), ("2026-12-23", "3", 1),
        ]

        records_count = stats_service.query_stats(db, "user-1", aggregation="count", **rng)
        assert records_count.value == "4" and records_count.displayValue == "4 条记录"
        assert records_count.unit == "record" and records_count.metricLabel == "记录数"
        assert records_count.recordCount == 4 and records_count.activeDays == 3
        distinct = stats_service.query_stats(
            db, "user-1", aggregation="count", countDistinct="day", groupBy="day", **rng
        )
        assert distinct.value == "3" and distinct.displayValue == "3 天"
        assert distinct.unit == "day" and distinct.metricLabel == "活跃天数"
        assert distinct.activeDays == 3 and distinct.recordCount == 4
        assert [(b.key, b.value, b.recordCount, b.activeDays) for b in distinct.buckets] == [
            ("2026-12-22", "1", 2, 1), ("2026-12-23", "1", 1, 1), ("2026-12-24", "1", 1, 1),
        ]
        # Count ignores whether a metric value exists; count is never a double-counted sum.
        assert stats_service.query_stats(db, "user-1", aggregation="count", metric="calories", **rng).value == "4"

        # Void r1: all its values exit stats, including both metrics.
        records_service.void_record(db, "user-1", r1.id)
        assert stats_service.query_stats(db, "user-1", aggregation="sum", **rng).value == "120"
        distance_after = stats_service.query_stats(db, "user-1", aggregation="sum", metric="distance_km", **rng)
        assert distance_after.value == "3" and distance_after.recordCount == 1
        calories_after = stats_service.query_stats(db, "user-1", aggregation="sum", metric="calories", **rng)
        assert calories_after.empty is True and calories_after.value is None
        assert calories_after.recordCount == 0 and calories_after.buckets == []
        assert calories_after.displayValue == "暂无数据"
        assert stats_service.query_stats(db, "user-1", aggregation="count", **rng).value == "3"
        assert stats_service.query_stats(
            db, "user-1", aggregation="count", countDistinct="day", **rng
        ).value == "3"


def test_decimal_exactness_and_unit_conversion(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="精度测试")

        def expense(value: str):
            return make_record(
                db, kind="expense", title="小数金额", occurredOn="2026-12-22",
                localTime="12:00", primaryValue=value, primaryUnit="CNY",
                source_message_id=msg.id,
            )

        expense("0.1")
        expense("0.2")
        rng = dict(kind="expense", occurredOnFrom="2026-12-22", occurredOnTo="2026-12-22")
        total = stats_service.query_stats(db, "user-1", aggregation="sum", **rng)
        assert total.value == "0.3" and total.displayValue == "0.30 元"
        avg = stats_service.query_stats(db, "user-1", aggregation="average", **rng)
        assert avg.value == "0.15" and avg.displayValue == "0.15 元"
        # Stored values stay exact DECIMAL, not display-rounded floats.
        stored = records_service.list_records(db, "user-1", kind="expense")[0]
        assert {r.primary_value for r in stored} == {Decimal("0.1"), Decimal("0.2")}

        exercise_base = {"kind": "exercise", "primaryUnit": "minute", "source_message_id": msg.id}
        make_record(db, title="一小时", occurredOn="2026-12-22", localTime="07:00", primaryValue="1", primaryUnit="hour", kind="exercise", source_message_id=msg.id)
        make_record(db, title="半小时", occurredOn="2026-12-22", localTime="08:00", primaryValue="30", **exercise_base)
        make_record(db, title="四十五分钟", occurredOn="2026-12-23", localTime="08:00", primaryValue="45", **exercise_base)
        ex_rng = dict(kind="exercise", occurredOnFrom="2026-12-22", occurredOnTo="2026-12-23")
        total_ex = stats_service.query_stats(db, "user-1", aggregation="sum", **ex_rng)
        assert total_ex.value == "135" and total_ex.unit == "minute" and total_ex.displayValue == "135 分钟"
        assert total_ex.recordCount == 3
        avg_ex = stats_service.query_stats(db, "user-1", aggregation="average", **ex_rng)
        assert avg_ex.value == "45" and avg_ex.displayValue == "45 分钟"
        grouped = stats_service.query_stats(db, "user-1", aggregation="sum", groupBy="day", **ex_rng)
        assert [(b.key, b.value) for b in grouped.buckets] == [("2026-12-22", "90"), ("2026-12-23", "45")]
        single = stats_service.query_stats(
            db, "user-1", aggregation="sum", kind="exercise",
            occurredOnFrom="2026-12-22", occurredOnTo="2026-12-22", groupBy="day",
        )
        # The single "hour" record is normalized to minutes via stats_config.unitConversions.
        assert single.unit == "minute" and single.displayValue == "90 分钟"
        assert single.buckets[0].value == "90" and single.buckets[0].displayValue == "90 分钟"


def test_empty_result_incompatible_units_and_limits(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="边界测试")

        empty = stats_service.query_stats(
            db, "user-1", kind="sleep", aggregation="sum",
            occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27", groupBy="day",
            now=FIXED_NOW,
        )
        assert empty.empty is True and empty.value is None
        assert empty.recordCount == 0 and empty.activeDays == 0 and empty.buckets == []
        assert empty.displayValue == "暂无数据"
        assert empty.message and "没有" in empty.message
        assert empty.unit == "hour" and empty.unitLabel == "小时"
        assert empty.generatedAt == "2026-12-22T02:00:00.000Z"

        custom = {"kind": "custom", "source_message_id": msg.id}
        make_record(db, title="距离", occurredOn="2026-12-22", localTime="10:00", primaryValue="5", primaryUnit="km", **custom)
        make_record(db, title="重量", occurredOn="2026-12-22", localTime="11:00", primaryValue="3", primaryUnit="kg", **custom)
        make_record(db, title="距离二", occurredOn="2026-12-23", localTime="10:00", primaryValue="2", primaryUnit="km", **custom)
        rng = dict(kind="custom", occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27")
        with pytest.raises(APIError) as excinfo:
            stats_service.query_stats(db, "user-1", aggregation="sum", **rng)
        assert excinfo.value.status_code == 400
        assert excinfo.value.code == "STATS_INCOMPATIBLE_UNITS"
        assert "km" in excinfo.value.message and "kg" in excinfo.value.message
        # count does not need unit conversion.
        assert stats_service.query_stats(db, "user-1", aggregation="count", **rng).value == "3"

        # Oversized ranges are rejected with a clear narrowing hint.
        for kwargs in (
            dict(occurredOnFrom="2026-10-21", occurredOnTo="2026-12-22", groupBy="day"),  # 63 days
            dict(occurredOnFrom="2025-01-01", occurredOnTo="2026-12-31", groupBy="week"),
            dict(occurredOnFrom="2021-01-01", occurredOnTo="2026-12-31", groupBy="month"),
            dict(occurredOnFrom="2016-01-01", occurredOnTo="2026-12-31", groupBy="none"),
        ):
            with pytest.raises(APIError) as excinfo:
                stats_service.query_stats(db, "user-1", kind="custom", aggregation="sum", **kwargs)
            assert excinfo.value.status_code == 400
            assert excinfo.value.code == "STATS_RANGE_TOO_LARGE"
        # Exactly 62 day buckets are accepted.
        ok = stats_service.query_stats(
            db, "user-1", kind="custom", aggregation="count",
            occurredOnFrom="2026-10-22", occurredOnTo="2026-12-22", groupBy="day",
        )
        assert ok.value == "2"

        # Strict query schema rejects arbitrary SQL / unknown fields / bad enum values.
        base = {
            "kind": "custom", "aggregation": "sum",
            "occurredOnFrom": "2026-12-21", "occurredOnTo": "2026-12-27",
        }
        for bad in (
            {**base, "sql": "SELECT * FROM records"},
            {**base, "table": "records"},
            {**base, "userId": "user-2"},
            {**base, "aggregation": "median"},
            {**base, "groupBy": "year"},
            {**base, "metric": "primary; DROP TABLE records"},
            {**base, "metric": "distance_km", "countDistinct": "day"},
            {**base, "occurredOnFrom": "2026-12-28"},
            {**base, "occurredOnFrom": "2026-12-21", "occurredOnTo": "2026-12-21T00:00:00Z"},
        ):
            with pytest.raises(ValidationError):
                StatsQuery.model_validate(bad)


def test_category_filter_and_unknown_kind_metrics(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="分类和阅读")
        make_record(db, kind="expense", title="零食一", occurredOn="2026-12-22", localTime="09:00", primaryValue="10", primaryUnit="CNY", category="零食", source_message_id=msg.id)
        make_record(db, kind="expense", title="零食二", occurredOn="2026-12-23", localTime="09:00", primaryValue="20.5", primaryUnit="CNY", category="零食", source_message_id=msg.id)
        make_record(db, kind="expense", title="午饭", occurredOn="2026-12-23", localTime="12:00", primaryValue="30", primaryUnit="CNY", category="餐饮", source_message_id=msg.id)
        rng = dict(kind="expense", occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27")
        snacks = stats_service.query_stats(db, "user-1", aggregation="sum", category="零食", **rng)
        assert snacks.value == "30.5" and snacks.displayValue == "30.50 元"
        assert snacks.recordCount == 2 and snacks.filters.category == "零食"
        assert all(b.value for b in snacks.buckets)
        by_day = stats_service.query_stats(db, "user-1", aggregation="count", category="零食", groupBy="day", **rng)
        assert [(b.key, b.value) for b in by_day.buckets] == [("2026-12-22", "1"), ("2026-12-23", "1")]

        # Unknown kind: any valid metric key is accepted, no formula guessing.
        reading = {"kind": "reading", "source_message_id": msg.id}
        make_record(
            db, title="读完两章", occurredOn="2026-12-22", localTime="20:00",
            primaryValue="30", primaryUnit="page",
            metrics=[{"key": "chapters", "value": "2", "unit": "chapter"}, {"key": "minutes", "value": "25", "unit": "minute"}],
            **reading,
        )
        make_record(
            db, title="再读一章", occurredOn="2026-12-23", localTime="20:00",
            primaryValue="20", primaryUnit="page",
            metrics=[{"key": "chapters", "value": "1", "unit": "chapter"}],
            **reading,
        )
        rrng = dict(kind="reading", occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27")
        pages = stats_service.query_stats(db, "user-1", aggregation="sum", **rrng)
        assert pages.value == "50" and pages.unit == "page" and pages.unitLabel == "页"
        assert pages.displayValue == "50 页" and pages.metricLabel == "主数值"
        chapters = stats_service.query_stats(db, "user-1", aggregation="sum", metric="chapters", **rrng)
        assert chapters.value == "3" and chapters.unit == "chapter"
        assert chapters.metricLabel == "chapters"  # fallback key before catalog config
        # Add config data only: no ALTER TABLE, labels/units now come from catalog.
        db.add(
            RecordKind(
                code="reading", name="阅读",
                schema_config={
                    "primary": {"key": "pages", "label": "页数", "unit": "page", "unitOptions": ["page"]},
                    "metrics": [{"key": "chapters", "label": "章节", "unit": "chapter"}],
                },
                stats_config={"defaultMetric": "primary", "defaultAggregation": "sum"},
            )
        )
        db.commit()
        chapters2 = stats_service.query_stats(db, "user-1", aggregation="sum", metric="chapters", **rrng)
        assert chapters2.metricLabel == "章节" and chapters2.kindName == "阅读"
        pages2 = stats_service.query_stats(db, "user-1", aggregation="sum", **rrng)
        assert pages2.metricLabel == "页数"
