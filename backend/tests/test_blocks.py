from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.errors import APIError
from app.models.chat import AssistantBlock
from app.services import blocks as blocks_service
from app.services import records as records_service
from app.services import stats as stats_service
from app.services.blocks import BlockValidationError
from helpers_records import (
    UTC_NOW,
    add_assistant_message,
    add_user_message,
    client,
    database,
    make_notification,
    make_pending,
    make_record,
    seed_kinds,
)


def _valid_stats(db, **kwargs):
    defaults = dict(
        kind="exercise", aggregation="sum",
        occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27", groupBy="day",
    )
    defaults.update(kwargs)
    return stats_service.query_stats(db, "user-1", **defaults)


def _exercise_setup(db):
    seed_kinds(db)
    msg = add_user_message(db, "user-1", content="运动记录")
    r1 = make_record(
        db, kind="exercise", title="跑步 30 分钟", occurredOn="2026-12-22", localTime="07:00",
        primaryValue="30", primaryUnit="minute",
        data={"exercises": ["跑步"], "note": "<b>晨跑</b>"},
        metrics=[
            {"key": "distance_km", "value": "5", "unit": "km"},
            {"key": "calories", "value": "300", "unit": "kcal"},
        ],
        source_message_id=msg.id,
    )
    r2 = make_record(
        db, kind="exercise", title="骑行 60 分钟", occurredOn="2026-12-23", localTime="18:00",
        primaryValue="60", primaryUnit="minute",
        metrics=[{"key": "distance_km", "value": "15", "unit": "km"}],
        source_message_id=msg.id,
    )
    return msg, r1, r2


def test_all_block_types_and_strict_validation(database) -> None:
    _engine, factory = database
    with factory() as db:
        msg, r1, _r2 = _exercise_setup(db)

        # record_card canonical builder + roundtrip validation.
        card = blocks_service.build_record_card(db, r1)
        assert blocks_service.validate_or_build_block("record_card", card) == card
        envelope = blocks_service.build_block("record_card", card)
        assert envelope == {"type": "record_card", "schemaVersion": 1, "props": card}
        # Unsafe note text stays data, never injected into fields/actions/HTML.
        assert "<b>晨跑</b>" in r1.data["note"]
        assert card["title"] == "跑步 30 分钟" and "html" not in card

        # Missing key / wrong type / extra key / unregistered action rejected.
        for bad in (
            {"recordId": r1.id},
            {**card, "title": "   "},
            {**card, "html": "<script>alert(1)</script>"},
            {**card, "actions": [{"name": "delete_record", "label": "删除", "style": "danger"}]},
            {**card, "actions": [{"name": "void_record", "label": "撤销", "style": "danger"}]},
            {**card, "status": "voided"},  # active status with actions is inconsistent
            {**card, "version": 0},
            {**card, "status": "deleted"},
            {**card, "recordId": "other"},
        ):
            with pytest.raises(BlockValidationError) as excinfo:
                blocks_service.validate_or_build_block("record_card", bad)
            assert excinfo.value.reason in {"invalid_props", "unknown_block_type"}

        with pytest.raises(BlockValidationError) as excinfo:
            blocks_service.validate_or_build_block("raw_html", {"html": "<script>"})
        assert excinfo.value.reason == "unknown_block_type"
        with pytest.raises(BlockValidationError):
            blocks_service.validate_or_build_block("record_card", "not-a-dict")

        # Voided canonical card has no actions and validates.
        records_service.void_record(db, "user-1", r1.id)
        voided = blocks_service.build_record_card(db, db.get(type(r1), r1.id))
        assert voided["status"] == "voided" and voided["actions"] == []
        assert blocks_service.validate_or_build_block("record_card", voided)["status"] == "voided"

        # suggestion_chips: 1..4 items, each label/prompt <=100 chars.
        chips = blocks_service.build_suggestion_chips_block(
            [{"label": "记一笔运动", "prompt": "今天跑步 30 分钟"}, ("看看本周趋势", "这周运动了多久")]
        )
        assert chips["type"] == "suggestion_chips"
        assert [s["label"] for s in chips["props"]["suggestions"]] == ["记一笔运动", "看看本周趋势"]
        for bad in (
            {"suggestions": []},
            {"suggestions": [{"label": "a", "prompt": "b"}] * 5},
            {"suggestions": [{"label": "a", "prompt": "b" * 101}]},
            {"suggestions": [{"label": "a", "prompt": "b", "url": "javascript:alert(1)"}]},
            {"suggestions": [{"label": "a"}]},
        ):
            with pytest.raises(BlockValidationError):
                blocks_service.validate_or_build_block("suggestion_chips", bad)

        # reminder_card: scheduled has edit + cancel; terminal states have no actions.
        notification = make_notification(db, source_message_id=msg.id)
        reminder = blocks_service.reminder_card_props(notification)
        assert reminder["status"] == "scheduled" and reminder["version"] == 1
        assert reminder["displayTime"] == "2026-12-23 21:00"  # 13:00 UTC in Asia/Shanghai
        assert reminder["deliverAt"] == "2026-12-23T13:00:00.000Z"
        assert [a["name"] for a in reminder["actions"]] == ["edit_notification", "cancel_notification"]
        assert blocks_service.validate_or_build_block("reminder_card", reminder) == reminder
        for bad in (
            {**reminder, "actions": [{"name": "delete_notification", "label": "删除", "style": "danger"}]},
            {**reminder, "actions": []},  # scheduled must offer both
            {**reminder, "status": "sent"},  # sent with actions invalid
            {**reminder, "deliverAt": "2026-12-23 21:00"},
            {**reminder, "notificationId": ""},
        ):
            with pytest.raises(BlockValidationError):
                blocks_service.validate_or_build_block("reminder_card", bad)
        cancelled = make_notification(db, status="cancelled", source_message_id=msg.id)
        assert blocks_service.reminder_card_props(cancelled)["actions"] == []

        # confirm: pending -> pending; past expiry renders expired; unknown fields rejected.
        # r1 is now voided but confirm props still render the pending proposal;
        # expiry is explicit relative to UTC_NOW for deterministic rendering.
        pending = make_pending(db, [r1], expires_at=UTC_NOW + timedelta(minutes=5))
        confirm = blocks_service.confirm_props(pending, now=UTC_NOW)
        assert confirm["status"] == "pending"
        assert confirm["confirmId"] == pending.id
        assert confirm["confirmLabel"] == "确认撤销" and confirm["cancelLabel"] == "取消"
        assert "撤销" in confirm["title"] and "1" in confirm["summary"]
        assert blocks_service.confirm_props(pending, now=UTC_NOW + timedelta(minutes=6))["status"] == "expired"
        assert blocks_service.validate_or_build_block("confirm", confirm) == confirm
        for bad in (
            {**confirm, "status": "executed", "extra": 1},
            {**confirm, "expiresAt": "not-a-time"},
            {**confirm, "status": "pending", "confirmId": ""},
        ):
            with pytest.raises(BlockValidationError):
                blocks_service.validate_or_build_block("confirm", bad)


def test_reference_blocks_are_rebuilt_from_owned_rows(database) -> None:
    _engine, factory = database
    with factory() as db:
        msg, r1, _r2 = _exercise_setup(db)
        notification = make_notification(db, source_message_id=msg.id)
        pending = make_pending(db, [r1])

        # Forged display fields are ignored for owned references.
        rebuilt = blocks_service.validate_or_build_block(
            "record_card",
            {
                "recordId": r1.id, "title": "伪造标题", "status": "voided",
                "version": 99, "actions": [], "primary": {"value": "999", "unit": "minute", "display": "999 分钟"},
            },
            db=db, user_id="user-1",
        )
        assert rebuilt["title"] == "跑步 30 分钟" and rebuilt["status"] == "active"
        assert rebuilt["version"] == 1 and rebuilt["primary"]["value"] == "30"
        assert [a["name"] for a in rebuilt["actions"]] == ["edit_record", "void_record"]
        # Foreign or missing references are uniformly rejected without leaking data.
        for uid, rid in (("user-2", r1.id), ("user-1", "missing-record"), ("user-2", "missing-record")):
            with pytest.raises(BlockValidationError) as excinfo:
                blocks_service.validate_or_build_block(
                    "record_card", {"recordId": rid}, db=db, user_id=uid
                )
            assert excinfo.value.reason == "reference_not_found"
        # reminder / confirm also ignore model-supplied status/title.
        forged_reminder = blocks_service.validate_or_build_block(
            "reminder_card", {"notificationId": notification.id, "title": "伪造", "status": "read"},
            db=db, user_id="user-1",
        )
        assert forged_reminder["title"] == "该记账了" and forged_reminder["status"] == "scheduled"
        with pytest.raises(BlockValidationError) as excinfo:
            blocks_service.validate_or_build_block(
                "reminder_card", {"notificationId": notification.id}, db=db, user_id="user-2"
            )
        assert excinfo.value.reason == "reference_not_found"
        forged_confirm = blocks_service.validate_or_build_block(
            "confirm", {"confirmId": pending.id, "status": "executed"},
            db=db, user_id="user-1", now=UTC_NOW,
        )
        assert forged_confirm["status"] == "pending"
        with pytest.raises(BlockValidationError) as excinfo:
            blocks_service.validate_or_build_block(
                "confirm", {"confirmId": pending.id}, db=db, user_id="user-2"
            )
        assert excinfo.value.reason == "reference_not_found"

        stats = _valid_stats(db)
        stat_block = blocks_service.build_stat_card_block(stats)
        chart_block = blocks_service.build_chart_block(stats, chart_type="line")
        calendar_block = blocks_service.build_calendar_block(stats)
        assert stat_block["props"]["value"] == "90"
        assert chart_block["props"]["chartType"] == "line"
        assert len(calendar_block["props"]["days"]) == 2

        # Model-proposed blocks: references are canonicalized; forged snapshots rejected.
        raw = [
            {"type": "record_card", "props": {"recordId": r1.id, "title": "伪造"}},
            {"type": "stat_card", "props": stat_block["props"]},
            {"type": "chart", "props": chart_block["props"]},
            {"type": "calendar", "props": calendar_block["props"]},
            {"type": "record_card", "props": {"recordId": "missing"}},
            {"type": "unknown_block", "props": {}},
            {"type": "suggestion_chips", "props": {"suggestions": [{"label": "记一笔", "prompt": "今天跑步 30 分钟"}]}},
            {"type": "confirm", "props": {"confirmId": pending.id, "status": "executed"}},
        ]
        sanitized = blocks_service.sanitize_model_blocks(raw, db=db, user_id="user-1", now=UTC_NOW)
        assert [b["type"] for b in sanitized] == ["record_card", "suggestion_chips", "confirm"]
        assert sanitized[0]["props"]["title"] == "跑步 30 分钟"
        assert sanitized[0]["schemaVersion"] == 1
        assert sanitized[2]["props"]["status"] == "pending"

        # Trusted tool-built snapshots validate as-is; invalid ones are dropped.
        trusted = blocks_service.sanitize_blocks(
            [
                stat_block, chart_block, calendar_block,
                {"type": "stat_card", "props": {**stat_block["props"], "value": "999999", "empty": True}},
                "garbage",
                {"type": "suggestion_chips", "props": {"suggestions": [{"label": "继续", "prompt": "看看本周趋势"}]}},
            ],
            db=db, user_id="user-1",
        )
        assert [b["type"] for b in trusted] == ["stat_card", "chart", "calendar", "suggestion_chips"]
        assert trusted[0]["props"]["value"] == "90"
        # Max 8 blocks per reply; the rest are dropped.
        many = [
            {"type": "suggestion_chips", "props": {"suggestions": [{"label": f"建议{i}", "prompt": f"问题{i}"}]}}
            for i in range(12)
        ]
        limited = blocks_service.sanitize_blocks(many, db=db, user_id="user-1")
        assert len(limited) == 8
        assert blocks_service.sanitize_blocks("not-a-list") == []


def test_stats_snapshot_block_builders(database) -> None:
    _engine, factory = database
    with factory() as db:
        _msg, r1, _r2 = _exercise_setup(db)
        make_record(
            db, kind="exercise", title="拉伸 30 分钟", occurredOn="2026-12-24", localTime="09:00",
            primaryValue="30", primaryUnit="minute", source_message_id=r1.source_message_id,
        )
        stats = _valid_stats(db)
        blocks = blocks_service.build_stats_blocks(stats)
        assert [b["type"] for b in blocks] == ["stat_card", "chart", "calendar"]
        stat, chart, calendar = (b["props"] for b in blocks)
        assert stat["title"] == "运动 · 时长合计"
        assert stat["value"] == "120" and stat["displayValue"] == "120 分钟"
        assert stat["unit"] == "minute" and stat["unitLabel"] == "分钟"
        assert stat["period"] == {"from": "2026-12-21", "to": "2026-12-27", "timezone": "Asia/Shanghai"}
        assert stat["recordCount"] == 3 and stat["empty"] is False
        assert stat["subtitle"] == "共 3 条有效记录，分布在 3 天"
        assert stat["generatedAt"].endswith("Z")
        # Validate all generated blocks roundtrip.
        for block in blocks:
            assert blocks_service.validate_or_build_block(block["type"], block["props"]) == block["props"]

        assert chart["chartType"] == "bar"
        assert chart["title"] == "运动 · 时长分布"
        assert chart["labels"] == ["2026-12-22", "2026-12-23", "2026-12-24"]
        assert [p["value"] for p in chart["series"][0]["data"]] == ["30", "60", "30"]
        assert chart["series"][0]["data"][0]["displayValue"] == "30 分钟"
        assert chart["total"] == "120" and chart["unit"] == "minute" and chart["empty"] is False

        assert calendar["month"] == "2026-12"
        assert calendar["timezone"] == "Asia/Shanghai"
        assert calendar["metric"] == "primary" and calendar["metricLabel"] == "时长"
        assert [d["date"] for d in calendar["days"]] == ["2026-12-22", "2026-12-23", "2026-12-24"]
        assert [d["value"] for d in calendar["days"]] == ["30", "60", "30"]
        # 60 is the max -> level 4; 30 is half -> level 2; 30 -> level 2.
        assert [d["level"] for d in calendar["days"]] == [2, 4, 2]
        assert all(d["display"].endswith("分钟") for d in calendar["days"])
        assert calendar["legend"][0] == {"level": 0, "label": "无记录"}
        assert len(calendar["legend"]) == 5 and calendar["empty"] is False

        # Chart type override.
        for chart_type in ("line", "pie", "bar"):
            block = blocks_service.build_chart_block(stats, chart_type=chart_type, title="自定义标题")
            assert block["props"]["chartType"] == chart_type and block["props"]["title"] == "自定义标题"
        with pytest.raises(BlockValidationError):
            blocks_service.build_chart_block(stats, chart_type="radar")

        # Week grouping: stat_card + chart only; calendar requires day grouping.
        weekly = _valid_stats(db, groupBy="week")
        weekly_blocks = blocks_service.build_stats_blocks(weekly)
        assert [b["type"] for b in weekly_blocks] == ["stat_card", "chart"]
        assert weekly_blocks[1]["props"]["labels"] == ["2026-W52"]
        assert weekly_blocks[0]["props"]["title"] == "运动 · 时长合计"
        with pytest.raises(BlockValidationError) as excinfo:
            blocks_service.build_stats_blocks(weekly, include_calendar=True)
        assert excinfo.value.reason == "calendar_requires_day_buckets"

        # Category/kind prefix in default titles.
        expense = stats_service.query_stats(
            db, "user-1", kind="expense", aggregation="sum",
            occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27",
        )
        expense_block = blocks_service.build_stat_card_block(expense)
        assert expense_block["props"]["title"] == "支出 · 金额合计"
        assert expense_block["props"]["empty"] is True and expense_block["props"]["value"] is None
        assert expense_block["props"]["displayValue"] == "暂无数据"
        assert "没有" in expense_block["props"]["subtitle"]

        # Empty day-grouped stats: stat_card/chart/calendar are explicit empties, never zeros.
        empty = stats_service.query_stats(
            db, "user-1", kind="sleep", aggregation="sum",
            occurredOnFrom="2026-12-21", occurredOnTo="2026-12-27", groupBy="day",
        )
        empty_blocks = blocks_service.build_stats_blocks(empty)
        assert [b["type"] for b in empty_blocks] == ["stat_card", "chart", "calendar"]
        es, ec, ecal = (b["props"] for b in empty_blocks)
        assert es["empty"] is True and es["value"] is None and es["recordCount"] == 0
        assert es["displayValue"] == "暂无数据" and es["message"]
        assert ec["empty"] is True and ec["recordCount"] == 0 and ec["total"] is None
        assert ec["labels"] == [] and ec["series"][0]["data"] == []
        assert ecal["empty"] is True and ecal["days"] == [] and ecal["recordCount"] == 0
        assert ecal["message"]
        for block in empty_blocks:
            assert blocks_service.validate_or_build_block(block["type"], block["props"]) == block["props"]

        # Range spanning two months: auto calendar is omitted; explicit month works.
        make_record(
            db, kind="exercise", title="十一月运动 20 分钟", occurredOn="2026-11-29", localTime="10:00",
            primaryValue="20", primaryUnit="minute", source_message_id=r1.source_message_id,
        )
        spanning = stats_service.query_stats(
            db, "user-1", kind="exercise", aggregation="sum",
            occurredOnFrom="2026-11-29", occurredOnTo="2026-12-02", groupBy="day",
        )
        assert [b["type"] for b in blocks_service.build_stats_blocks(spanning)] == ["stat_card", "chart"]
        dec = blocks_service.build_calendar_block(spanning, month="2026-12")
        assert dec["props"]["month"] == "2026-12" and dec["props"]["days"] == [] and dec["props"]["empty"] is True
        # Day-grouped stats over two months with explicit include_calendar uses first month.
        nov = blocks_service.build_calendar_block(spanning, month="2026-11")
        assert len(nov["props"]["days"]) == 1 and nov["props"]["days"][0]["date"] == "2026-11-29"
        with pytest.raises(BlockValidationError):
            blocks_service.build_calendar_block(spanning, month="2026-13")
        with pytest.raises(BlockValidationError):
            blocks_service.build_calendar_block(weekly)


def test_persist_blocks_atomic_and_message_ownership(database) -> None:
    _engine, factory = database
    with factory() as db:
        msg, r1, _r2 = _exercise_setup(db)
        assistant = add_assistant_message(db, "user-1", reply_to=msg.id)
        other_assistant = add_assistant_message(db, "user-2", reply_to=None)
        card = blocks_service.build_record_card(db, r1)
        chips = blocks_service.build_suggestion_chips_block([{"label": "记一笔", "prompt": "今天跑步 30 分钟"}])

        # Valid block persisted canonically even if caller only supplied recordId.
        row = blocks_service.create_assistant_block(
            db, "user-1", assistant.id, 0, "record_card", {"recordId": r1.id, "title": "伪造"}
        )
        assert row.props["title"] == "跑步 30 分钟" and row.props["version"] == 1
        assert row.user_id == "user-1" and row.message_id == assistant.id
        assert row.type == "record_card"
        with pytest.raises(APIError) as excinfo:
            blocks_service.create_assistant_block(db, "user-1", assistant.id, 0, "suggestion_chips", chips["props"])
        assert excinfo.value.code == "BLOCK_POSITION_CONFLICT"
        # Foreign message, user message, unknown/invalid blocks are rejected.
        with pytest.raises(APIError) as excinfo:
            blocks_service.create_assistant_block(db, "user-1", other_assistant.id, 0, "record_card", {"recordId": r1.id})
        assert excinfo.value.status_code == 404
        with pytest.raises(APIError) as excinfo:
            blocks_service.create_assistant_block(db, "user-1", msg.id, 0, "suggestion_chips", chips["props"])
        assert excinfo.value.status_code == 400
        with pytest.raises(APIError) as excinfo:
            blocks_service.create_assistant_block(db, "user-1", assistant.id, 1, "raw_html", {"html": "<b>x</b>"})
        assert excinfo.value.code == "INVALID_BLOCK"
        with pytest.raises(APIError) as excinfo:
            blocks_service.create_assistant_block(db, "user-1", assistant.id, 1, "suggestion_chips", {"suggestions": []})
        assert excinfo.value.code == "INVALID_BLOCK"

        # Atomic batch: one invalid block rolls back all rows for the message.
        second = add_assistant_message(db, "user-1", reply_to=msg.id)
        with pytest.raises(APIError):
            blocks_service.persist_blocks(
                db, "user-1", second.id,
                [chips, {"type": "record_card", "props": {"recordId": "missing-id"}}],
            )
        assert db.scalar(select(func.count()).select_from(AssistantBlock).where(AssistantBlock.message_id == second.id)) == 0

        rows = blocks_service.persist_blocks(
            db, "user-1", second.id,
            [chips, {"type": "record_card", "props": {"recordId": r1.id, "title": "伪造"}}],
        )
        assert [r.position for r in rows] == [0, 1]
        assert [r.type for r in rows] == ["suggestion_chips", "record_card"]
        assert rows[1].props == card
        listed = blocks_service.list_blocks_for_message(db, "user-1", second.id)
        assert [b.id for b in listed] == [r.id for r in rows]
        assert blocks_service.block_to_dict(listed[0]) == {
            "id": rows[0].id, "type": "suggestion_chips", "schemaVersion": 1, "props": chips["props"]
        }
        with pytest.raises(APIError) as excinfo:
            blocks_service.list_blocks_for_message(db, "user-2", second.id)
        assert excinfo.value.status_code == 404
