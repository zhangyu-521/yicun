from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.models.chat import AssistantBlock, ChatMessage
from app.models.notifications import Notification, PendingAction, ToolExecution
from app.models.records import Record, RecordMetric
from app.schemas.records import RecordCreate
from app.services import blocks as blocks_service
from app.services import records as records_service
from app.services import tools as tools_service
from app.services.time_utils import format_utc
from helpers_records import (
    UTC_NOW,
    add_user_message,
    database,
    make_notification,
    make_record,
    seed_kinds,
)


def _call(db, name, args=None, *, key="key-1", user="user-1", source="msg-1", now=UTC_NOW):
    return tools_service.execute_tool(
        db,
        user,
        name,
        args if args is not None else {},
        source_message_id=source,
        assistant_message_id=None,
        idempotency_key=key,
        now=now,
    )


def _prepare(database):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    source = add_user_message(db, "user-1", content="来源消息", created_at=UTC_NOW)
    return db, source.id


def test_tool_catalog_is_strict_and_openai_compatible():
    names = [spec.name for spec in tools_service.TOOL_SPECS]
    assert set(names) == {
        "list_record_kinds",
        "query_records",
        "query_stats",
        "create_record",
        "update_record",
        "void_record",
        "propose_void_records",
        "schedule_notification",
        "update_notification",
        "cancel_notification",
        "list_notifications",
        "create_goal",
        "list_goals",
        "update_goal",
    }
    assert len(names) == len(set(names)) == 14
    for spec in tools_service.TOOL_SPECS:
        wire = spec.to_openai()
        assert wire["type"] == "function"
        assert wire["function"]["name"] == spec.name
        params = wire["function"]["parameters"]
        assert params["type"] == "object"
        assert params.get("additionalProperties") is False
        assert "userId" not in params.get("properties", {})
    create_props = tools_service.TOOL_SPEC_BY_NAME["create_record"].parameters["properties"]
    assert {"kind", "title", "occurredOn", "primaryValue", "metrics"} <= set(create_props)
    assert "sourceMessageId" not in create_props


def test_unknown_tool_and_invalid_args_are_structured_without_audit(database):
    db, source = _prepare(database)
    unknown = _call(db, "drop_tables", {}, source=source)
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "UNKNOWN_TOOL"
    bad = _call(
        db,
        "create_record",
        {
            "kind": "exercise",
            "title": "跑步 30 分钟",
            "occurredOn": "not-a-date",
            "primaryValue": 30,
            "primaryUnit": "minute",
            "extraField": True,
            "userId": "user-2",
        },
        key="bad-1",
        source=source,
    )
    assert bad["ok"] is False
    assert bad["error"]["code"] == "INVALID_ARGUMENTS"
    assert "primaryValue" in bad["error"]["fields"]
    assert "occurredOn" in bad["error"]["fields"]
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0
    assert db.scalar(select(func.count()).select_from(Record)) == 0
    assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 0


def test_create_exercise_with_multiple_metrics_and_replay(database):
    db, source = _prepare(database)
    args = {
        "kind": "exercise",
        "title": "晨跑 30 分钟",
        "occurredOn": "2026-12-22",
        "localTime": "07:10",
        "primaryValue": "30",
        "primaryUnit": "minute",
        "data": {"exercises": ["跑步"], "note": "公园"},
        "metrics": [
            {"key": "distance_km", "value": "5.0", "unit": "km"},
            {"key": "calories", "value": "300", "unit": "kcal"},
        ],
    }
    first = _call(db, "create_record", args, key="create-1", source=source)
    assert first["ok"] is True
    assert first["resourceType"] == "record"
    assert first["applied"] is True
    record_id = first["resourceId"]
    assert first["record"]["title"] == "晨跑 30 分钟"
    assert first["record"]["primaryValue"] == "30"
    assert first["record"]["primaryUnit"] == "minute"
    assert [m["key"] for m in first["record"]["metrics"]] == ["calories", "distance_km"]
    assert first["card"]["id"] == record_id
    assert first["card"]["status"] == "active"
    assert [m["value"] for m in first["card"]["metrics"] if m["key"] == "distance_km"] == ["5"]
    assert len(first["blocks"]) == 1
    block = first["blocks"][0]
    assert block["type"] == "record_card"
    assert block["schemaVersion"] == 1
    assert block["props"]["id"] == record_id
    assert "sourceMessageId" not in block["props"]
    assert set(block["props"]) <= set(blocks_service.BLOCK_MODELS["record_card"].model_fields)

    record = db.get(Record, record_id)
    assert record.user_id == "user-1"
    assert record.source_message_id == source
    assert [m.numeric_value for m in db.scalars(select(RecordMetric).where(RecordMetric.record_id == record_id).order_by(RecordMetric.metric_key))] == [Decimal("300"), Decimal("5")]
    executions = list(db.scalars(select(ToolExecution)))
    assert len(executions) == 1
    row = executions[0]
    assert row.status == "succeeded"
    assert row.tool_name == "create_record"
    assert row.idempotency_key == "create-1"
    assert row.assistant_message_id is None
    assert row.result_payload == first
    assert row.result_resource_type == "record" and row.result_resource_id == record_id
    assert "title" not in row.arguments_summary
    assert "secret" not in str(row.result_payload).lower()

    replay = _call(db, "create_record", args, key="create-1", source=source)
    assert replay == first
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1

    # Same key with different arguments is a structured conflict, no side effect.
    changed = {**args, "title": "夜跑 40 分钟", "primaryValue": "40"}
    conflict = _call(db, "create_record", changed, key="create-1", source=source)
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "TOOL_IDEMPOTENCY_CONFLICT"
    assert conflict["error"]["statusCode"] == 409
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1


def test_expense_and_unknown_kind_are_supported(database):
    db, source = _prepare(database)
    expense = _call(
        db,
        "create_record",
        {
            "kind": "expense",
            "title": "午饭 35 元",
            "occurredOn": "2026-12-22",
            "category": "餐饮",
            "primaryValue": "35",
            "primaryUnit": "CNY",
        },
        key="expense-1",
        source=source,
    )
    assert expense["ok"] is True
    assert expense["card"]["category"] == "餐饮"
    assert expense["card"]["primary"]["display"] == "35.00 CNY" or "35" in expense["card"]["primary"]["display"]
    # Negative expense is rejected by core validation and leaves no audit.
    negative = _call(
        db,
        "create_record",
        {
            "kind": "expense",
            "title": "退款",
            "occurredOn": "2026-12-22",
            "primaryValue": "-5",
            "primaryUnit": "CNY",
        },
        key="expense-negative",
        source=source,
    )
    assert negative["ok"] is False and negative["error"]["code"] == "VALIDATION_ERROR"
    unknown = _call(
        db,
        "create_record",
        {
            "kind": "tea_time",
            "title": "下午茶",
            "occurredOn": "2026-12-22",
            "primaryValue": "1.5",
            "primaryUnit": "cup",
            "data": {"note": "少糖"},
        },
        key="unknown-kind-1",
        source=source,
    )
    assert unknown["ok"] is True
    assert unknown["card"]["kind"] == "tea_time"
    assert unknown["record"]["primaryValue"] == "1.5"
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 2


def test_query_records_filters_reads_owned_and_paginates(database):
    db, source = _prepare(database)
    r1 = make_record(db, anchor=UTC_NOW, kind="exercise", title="跑步", occurredOn="2026-12-22", primaryValue="30", primaryUnit="minute")
    r2 = make_record(db, anchor=UTC_NOW, kind="expense", title="午饭", occurredOn="2026-12-21", primaryValue="35", primaryUnit="CNY", source_message_id=source)
    make_record(db, user_id="user-2", kind="expense", title="别人的支出", occurredOn="2026-12-22", primaryValue="99", primaryUnit="CNY")
    all_rows = _call(db, "query_records", {"limit": 10}, source=source)
    assert all_rows["ok"] is True
    assert all_rows["count"] == 2
    assert {row["id"] for row in all_rows["records"]} == {r1.id, r2.id}
    assert all_rows["records"][0]["recordId"] == all_rows["records"][0]["id"]
    assert all_rows["records"][0]["card"]["title"] == all_rows["records"][0]["title"]
    assert "别人" not in str(all_rows)
    assert all_rows["records"][0]["version"] == 1
    expenses = _call(db, "query_records", {"kind": "expense", "occurredOnFrom": "2026-12-21", "occurredOnTo": "2026-12-21"}, source=source)
    assert [row["id"] for row in expenses["records"]] == [r2.id]
    page1 = _call(db, "query_records", {"limit": 1}, source=source)
    assert len(page1["records"]) == 1 and page1["nextCursor"]
    page2 = _call(db, "query_records", {"limit": 1, "cursor": page1["nextCursor"]}, source=source)
    assert len(page2["records"]) == 1
    assert page2["records"][0]["id"] != page1["records"][0]["id"]
    assert page2["nextCursor"] is None
    assert _call(db, "query_records", {"limit": 0}, source=source)["ok"] is False
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0


def test_query_stats_returns_real_cards_and_text_friendly_numbers(database):
    db, source = _prepare(database)
    make_record(db, anchor=UTC_NOW, kind="exercise", title="跑步", occurredOn="2026-12-22", primaryValue="30", primaryUnit="minute")
    make_record(db, anchor=UTC_NOW, kind="exercise", title="游泳", occurredOn="2026-12-22", primaryValue="0.5", primaryUnit="hour", source_message_id=source)
    make_record(db, anchor=UTC_NOW, kind="exercise", title="骑行", occurredOn="2026-12-23", primaryValue="45", primaryUnit="minute", source_message_id=source)
    result = _call(
        db,
        "query_stats",
        {
            "kind": "exercise",
            "metric": "primary",
            "aggregation": "sum",
            "occurredOnFrom": "2026-12-22",
            "occurredOnTo": "2026-12-23",
            "groupBy": "day",
        },
        source=source,
    )
    assert result["ok"] is True
    stats = result["result"]
    assert stats["recordCount"] == 3
    assert stats["value"] == "105"
    assert stats["displayValue"] == "105 分钟"
    types = [block["type"] for block in result["blocks"]]
    assert types == ["stat_card", "chart", "calendar"]
    assert result["blocks"][0]["props"]["displayValue"] == "105 分钟"
    assert result["blocks"][1]["props"]["labels"] == ["2026-12-22", "2026-12-23"]
    empty = _call(
        db,
        "query_stats",
        {
            "kind": "exercise",
            "aggregation": "sum",
            "occurredOnFrom": "2026-12-01",
            "occurredOnTo": "2026-12-02",
        },
        source=source,
    )
    assert empty["result"]["empty"] is True
    assert [b["type"] for b in empty["blocks"]] == ["stat_card"]
    no_kind = _call(
        db,
        "query_stats",
        {
            "metric": "primary",
            "aggregation": "sum",
            "occurredOnFrom": "2026-12-22",
            "occurredOnTo": "2026-12-23",
        },
        source=source,
    )
    assert no_kind["ok"] is False
    assert no_kind["error"]["code"] == "INVALID_ARGUMENTS"
    assert "kind" in no_kind["error"]["fields"]
    invalid = _call(
        db,
        "query_stats",
        {
            "kind": "exercise",
            "aggregation": "sum",
            "occurredOnFrom": "2026-12-30",
            "occurredOnTo": "2026-12-01",
        },
        source=source,
    )
    assert invalid["ok"] is False and invalid["error"]["code"] == "INVALID_ARGUMENTS"


def test_update_void_and_propose_confirmation(database):
    db, source = _prepare(database)
    first = make_record(db, anchor=UTC_NOW, kind="exercise", title="跑步 30 分钟", occurredOn="2026-12-22", primaryValue="30", primaryUnit="minute", metrics=[{"key": "distance_km", "value": "5", "unit": "km"}], source_message_id=source)
    second = make_record(db, anchor=UTC_NOW, kind="expense", title="午饭 35 元", occurredOn="2026-12-22", primaryValue="35", primaryUnit="CNY", source_message_id=source)
    updated = _call(
        db,
        "update_record",
        {
            "recordId": first.id,
            "expectedVersion": 1,
            "changes": {"title": "慢跑 40 分钟", "primaryValue": "40.0", "primaryUnit": "minute", "metrics": [{"key": "calories", "value": "320", "unit": "kcal"}]},
        },
        key="update-1",
        source=source,
    )
    assert updated["ok"] is True
    assert updated["record"]["version"] == 2
    assert updated["record"]["primaryValue"] == "40"
    assert updated["card"]["version"] == 2
    assert [m["key"] for m in updated["card"]["metrics"]] == ["calories"]
    assert updated["blocks"][0]["props"]["version"] == 2
    stale = _call(db, "update_record", {"recordId": first.id, "expectedVersion": 1, "changes": {"title": "旧版本"}}, key="update-stale", source=source)
    assert stale["ok"] is False and stale["error"]["code"] == "RECORD_VERSION_CONFLICT"
    assert db.get(Record, first.id).version == 2
    # Missing expectedVersion falls back to the current version.
    updated2 = _call(db, "update_record", {"recordId": first.id, "changes": {"category": "有氧"}}, key="update-2", source=source)
    assert updated2["ok"] is True and updated2["record"]["version"] == 3
    assert updated2["card"]["category"] == "有氧"
    # Core rejects clearing primary without unit and leaves facts unchanged.
    bad = _call(db, "update_record", {"recordId": first.id, "changes": {"primaryValue": None}}, key="update-bad", source=source)
    assert bad["ok"] is False and bad["error"]["code"] == "VALIDATION_ERROR"
    assert db.get(Record, first.id).version == 3

    proposal = _call(db, "propose_void_records", {"recordIds": [first.id, second.id, first.id], "reason": "重复记账"}, key="propose-1", source=source)
    assert proposal["ok"] is True
    assert proposal["resourceType"] == "pending_action"
    assert proposal["blocks"][0]["type"] == "confirm"
    pending = db.get(PendingAction, proposal["resourceId"])
    assert pending.user_id == "user-1"
    assert pending.action == "batch_void_records"
    assert pending.target_ids == [first.id, second.id]
    assert pending.expected_versions == {first.id: 3, second.id: 1}
    assert pending.source_message_id == source
    assert pending.payload == {"reason": "重复记账"}
    assert db.get(Record, first.id).status == "active"
    assert db.get(Record, second.id).status == "active"
    assert proposal["confirmId"] == pending.id
    assert proposal["confirm"]["status"] == "pending"
    assert db.scalar(select(func.count()).select_from(PendingAction)) == 1
    replay = _call(db, "propose_void_records", {"recordIds": [first.id, second.id], "reason": "重复记账"}, key="propose-1", source=source)
    assert replay == proposal
    assert db.scalar(select(func.count()).select_from(PendingAction)) == 1

    voided = _call(db, "void_record", {"recordId": first.id, "expectedVersion": 3, "reason": "误记"}, key="void-1", source=source)
    assert voided["ok"] is True and voided["applied"] is True
    assert voided["card"]["status"] == "voided"
    assert voided["card"]["actions"] == []
    assert voided["record"]["version"] == 4
    void_again = _call(db, "void_record", {"recordId": first.id}, key="void-2", source=source)
    assert void_again["ok"] is True and void_again["applied"] is False
    assert db.get(Record, first.id).status == "voided"
    assert db.get(Record, first.id).version == 4
    # An already voided record cannot be proposed.
    stale_proposal = _call(db, "propose_void_records", {"recordIds": [first.id]}, key="propose-voided", source=source)
    assert stale_proposal["ok"] is False and stale_proposal["error"]["code"] == "RECORD_ALREADY_VOIDED"
    # Foreign records are indistinguishable from missing and never voided.
    foreign = _call(db, "void_record", {"recordId": make_record(db, user_id="user-2", kind="expense", title="他人", primaryValue="5", primaryUnit="CNY").id}, key="void-foreign", source=source)
    assert foreign["ok"] is False and foreign["error"]["code"] == "RECORD_NOT_FOUND"
    assert db.get(Record, first.id).status == "voided"


def test_schedule_update_cancel_and_list_notifications(database):
    db, source = _prepare(database)
    created = _call(
        db,
        "schedule_notification",
        {"title": "记账提醒", "body": "别忘了记账", "deliverOn": "2026-12-23", "localTime": "21:00"},
        key="schedule-1",
        source=source,
    )
    assert created["ok"] is True
    assert created["resourceType"] == "notification"
    assert created["displayTime"] == "2026-12-23 21:00"
    # Default quiet hours (22:00-08:00) defer 23:00 to next morning 08:00.
    quiet = _call(db, "schedule_notification", {"title": "睡前提醒", "deliverOn": "2026-12-22", "localTime": "23:00"}, key="schedule-quiet", source=source)
    assert quiet["ok"] is True and quiet["deferredForQuietHours"] is True
    assert quiet["displayTime"] == "2026-12-23 08:00"
    assert quiet["blocks"][0]["type"] == "reminder_card"
    assert quiet["blocks"][0]["props"]["status"] == "scheduled"
    assert [a["name"] for a in quiet["blocks"][0]["props"]["actions"]] == ["edit_notification", "cancel_notification"]
    past = _call(db, "schedule_notification", {"title": "过去提醒", "deliverOn": "2026-12-21", "localTime": "09:00"}, key="schedule-past", source=source)
    assert past["ok"] is False and past["error"]["code"] == "INVALID_DELIVERY_TIME"
    assert db.scalar(select(func.count()).select_from(Notification)) == 2

    listed = _call(db, "list_notifications", {"status": "scheduled", "limit": 10}, source=source)
    assert listed["ok"] is True
    assert listed["unreadCount"] == 0
    assert {n["title"] for n in listed["notifications"]} == {"睡前提醒", "记账提醒"}
    assert all("actions" in n["payload"]["blocks"][0]["props"] for n in listed["notifications"])
    assert created["notification"]["payload"]["blocks"][0]["props"]["displayTime"] == "2026-12-23 21:00"

    nid = created["resourceId"]
    updated = _call(db, "update_notification", {"notificationId": nid, "expectedVersion": 1, "changes": {"title": "新标题", "localTime": "20:15"}}, key="update-notif", source=source)
    assert updated["ok"] is True
    assert updated["displayTime"] == "2026-12-23 20:15"
    assert updated["result"]["displayTime"] == "2026-12-23 20:15"
    assert updated["blocks"][0]["props"]["displayTime"] == "2026-12-23 20:15"
    stale = _call(db, "update_notification", {"notificationId": nid, "expectedVersion": 1, "changes": {"title": "过期版本"}}, key="update-notif-stale", source=source)
    assert stale["ok"] is False and stale["error"]["code"] == "VERSION_CONFLICT"
    bad_changes = _call(db, "update_notification", {"notificationId": nid, "changes": {"title": ""}}, key="update-notif-bad", source=source)
    assert bad_changes["ok"] is False and bad_changes["error"]["code"] == "INVALID_ARGUMENTS"
    cancelled = _call(db, "cancel_notification", {"notificationId": nid, "expectedVersion": 2}, key="cancel-notif", source=source)
    assert cancelled["ok"] is True
    assert cancelled["notification"]["status"] == "cancelled"
    assert cancelled["blocks"][0]["props"]["status"] == "cancelled"
    assert cancelled["blocks"][0]["props"]["actions"] == []
    replay = _call(db, "cancel_notification", {"notificationId": nid, "expectedVersion": 2}, key="cancel-notif", source=source)
    assert replay == cancelled
    assert db.get(Notification, nid).version == 3
    # A new key may repeat cancel idempotently without bumping version again.
    again = _call(db, "cancel_notification", {"notificationId": nid}, key="cancel-again", source=source)
    assert again["ok"] is True and db.get(Notification, nid).version == 3
    missing = _call(db, "cancel_notification", {"notificationId": "missing"}, key="cancel-missing", source=source)
    assert missing["ok"] is False and missing["error"]["code"] == "NOTIFICATION_NOT_FOUND"
    foreign = _call(db, "list_notifications", {}, key="list-other", user="user-2", source=source)
    assert foreign["ok"] is True and foreign["notifications"] == []


def test_failed_write_rolls_back_without_success_audit(database):
    db, source = _prepare(database)
    record = make_record(db, anchor=UTC_NOW, kind="exercise", title="跑步", occurredOn="2026-12-22", primaryValue="30", primaryUnit="minute", source_message_id=source)
    args = {"recordId": record.id, "changes": {"title": "不会保存"}}
    with patch.object(records_service, "update_record", side_effect=RuntimeError("database credential leak")):
        failed = _call(db, "update_record", args, key="update-fail", source=source)
    assert failed["ok"] is False
    assert failed["error"]["code"] == "TOOL_EXECUTION_FAILED"
    assert "credential" not in str(failed)
    assert db.get(Record, record.id).title == "跑步"
    assert db.get(Record, record.id).version == 1
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0


def test_tool_write_failure_after_partial_flush_is_rolled_back(database):
    db, source = _prepare(database)
    args = {"kind": "exercise", "title": "不会成功", "occurredOn": "2026-12-22", "primaryValue": "30", "primaryUnit": "minute"}

    def broken_commit():
        raise RuntimeError("commit failed")

    # Simulate the audit flush/commit failing after the core write flushed.
    original = db.commit
    calls = {"n": 0}

    def fail_once():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("commit failed")
        return original()

    db.commit = fail_once  # type: ignore[method-assign]
    try:
        failed = _call(db, "create_record", args, key="create-fail-commit", source=source)
    finally:
        db.commit = original  # type: ignore[method-assign]
    assert failed["ok"] is False
    assert failed["error"]["code"] == "TOOL_EXECUTION_FAILED"
    assert db.scalar(select(func.count()).select_from(Record)) == 0
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0
    # The key was not burned as a successful audit; a retry can succeed.
    retried = _call(db, "create_record", args, key="create-fail-commit", source=source)
    assert retried["ok"] is True
    assert db.scalar(select(func.count()).select_from(Record)) == 1


def test_list_record_kinds_and_query_records_do_not_leak_other_users(database):
    db, source = _prepare(database)
    kinds = _call(db, "list_record_kinds", {}, source=source)
    assert kinds["ok"] is True
    codes = {kind["code"] for kind in kinds["kinds"]}
    assert {"exercise", "expense", "sleep"} <= codes
    # A user-2 session with a valid token user id still only sees own messages/records.
    foreign = _call(db, "query_records", {}, user="user-2", source=source)
    assert foreign["ok"] is True and foreign["records"] == []
    # No user chat messages are created by read tools.
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 1
