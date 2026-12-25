from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import APIError
from app.models.notifications import ToolExecution
from app.models.records import Record, RecordKind, RecordMetric
from app.schemas.records import RecordCreate, RecordUpdate
from app.services import blocks as blocks_service
from app.services import kinds as kinds_service
from app.services import records as records_service
from helpers_records import (
    UTC_NOW,
    add_user_message,
    auth_headers,
    client,
    database,
    make_record,
    seed_kinds,
    set_user_timezone,
)


def test_builtin_kinds_are_idempotent_configuration_rows(database) -> None:
    _engine, factory = database
    with factory() as db:
        first = kinds_service.seed_builtin_kinds(db)
        assert [k.code for k in first] == ["exercise", "expense", "sleep", "reflection"]
        assert all(k.is_builtin and k.version == 1 for k in first)
        first[0].name = "锻炼"
        db.commit()
        second = kinds_service.seed_builtin_kinds(db)
        assert [k.code for k in second] == ["exercise", "expense", "sleep", "reflection"]
        assert kinds_service.get_kind(db, "exercise").name == "锻炼"
        reflection = kinds_service.get_kind(db, "reflection")
        assert reflection is not None and reflection.name == "感想"
        assert "primary" not in reflection.schema_config
        assert reflection.schema_config["fields"] == [
            {"key": "content", "type": "text", "label": "正文", "required": True}
        ]
        assert reflection.stats_config["defaultAggregation"] == "count"
        assert reflection.stats_config["supportedAggregations"] == ["count"]
        assert db.scalar(select(func.count()).select_from(RecordKind)) == 4
        assert kinds_service.get_kind(db, "reading") is None
        assert kinds_service.list_compact_kinds(db)[0]["defaultStats"]["defaultMetric"] == "primary"


def test_unknown_kind_can_be_created_read_and_then_configured(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        msg = add_user_message(db, "user-1", content="我喝了两杯水")
        payload = RecordCreate.model_validate(
            {
                "kind": "water",
                "title": "喝了两杯水",
                "occurredOn": "2026-12-22",
                "data": {"amount": "两杯"},
            }
        )
        record = records_service.create_record(
            db, "user-1", payload, source_message_id=msg.id
        )
        assert record.kind == "water"
        assert record.primary_value is None and record.primary_unit is None
        assert record.status == "active" and record.version == 1
        assert record.source_message_id == msg.id
        assert record.occurred_on == date(2026, 12, 22)
        # Date-only today uses the source message moment as occurred_at.
        assert record.occurred_at == UTC_NOW
        assert db.scalar(select(func.count()).select_from(RecordMetric)) == 0

        full = records_service.get_record_full(db, "user-1", record.id)[1]
        assert full["kind"] == "water" and full["kindName"] == "water"
        assert full["data"] == {"amount": "两杯"}
        assert full["sourceMessageId"] == msg.id
        card = blocks_service.build_record_card(db, record)
        assert card["recordId"] == record.id == card["id"]
        assert card["title"] == "喝了两杯水"
        assert card["primary"] is None and card["metrics"] == []
        assert card["tags"] == []
        assert card["actions"][0]["name"] == "edit_record"
        assert card["actions"][1]["name"] == "void_record"
        assert card["occurredOn"] == "2026-12-22"
        assert card["status"] == "active" and card["version"] == 1

        # Catalog is data: adding a kind changes display/validation, not schema.
        db.add(
            RecordKind(
                code="water",
                name="喝水",
                schema_config={
                    "primary": {"key": "cups", "label": "杯数", "unit": "cup", "unitOptions": ["cup"]},
                    "metrics": [],
                },
                stats_config={"defaultMetric": "primary", "defaultAggregation": "sum"},
            )
        )
        db.commit()
        card2 = blocks_service.build_record_card(db, db.get(Record, record.id))
        assert card2["kindName"] == "喝水"
        assert card2["status"] == "active"

        # Existing row still readable via API with the catalog attached.
        response = client.get(f"/api/v1/records/{record.id}", headers=auth_headers())
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["record"]["kindName"] == "喝水"
        assert data["kind"]["code"] == "water"
        assert data["kind"]["schemaConfig"]["primary"]["key"] == "cups"

        # Known kind now validates its configured primary unit.
        bad = RecordCreate.model_validate(
            {
                "kind": "water",
                "title": "喝水",
                "occurredOn": "2026-12-22",
                "primaryValue": "2",
                "primaryUnit": "bottle",
            }
        )
        with pytest.raises(APIError) as excinfo:
            records_service.create_record(db, "user-1", bad, source_message_id=msg.id)
        assert excinfo.value.status_code == 400
        assert "primaryUnit" in excinfo.value.fields


def test_exercise_primary_and_metrics_decimal_no_duplicate_primary(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="今天跑步 30 分钟，5 公里，300 千卡")
        payload = RecordCreate.model_validate(
            {
                "kind": "exercise",
                "title": "跑步 30 分钟",
                "occurredOn": "2026-12-22",
                "localTime": "07:30",
                "category": "有氧",
                "primaryValue": "30",
                "primaryUnit": "minute",
                "data": {"exercises": ["跑步"], "note": "晨跑"},
                "metrics": [
                    {"key": "distance_km", "value": "5.00", "unit": "km"},
                    {"key": "calories", "value": "300", "unit": "kcal"},
                ],
            }
        )
        record = records_service.create_record(db, "user-1", payload, source_message_id=msg.id)
        assert isinstance(record.primary_value, Decimal)
        assert record.primary_value == Decimal("30")
        assert record.primary_unit == "minute"
        # 07:30 Asia/Shanghai == 23:30 UTC previous day.
        assert record.occurred_at == datetime(2026, 12, 21, 23, 30, 0)
        assert record.occurred_on == date(2026, 12, 22)
        metrics = records_service.metrics_for_records(db, [record.id])[record.id]
        assert [(m.metric_key, m.numeric_value, m.unit) for m in metrics] == [
            ("calories", Decimal("300"), "kcal"),
            ("distance_km", Decimal("5"), "km"),
        ]
        card = blocks_service.build_record_card(db, record)
        assert card["primary"] == {"value": "30", "unit": "minute", "display": "30 分钟"}
        assert card["tags"] == ["跑步"]
        assert card["category"] == "有氧"
        assert card["metrics"] == [
            {"key": "calories", "label": "热量", "value": "300", "unit": "kcal", "display": "300 千卡"},
            {"key": "distance_km", "label": "距离", "value": "5", "unit": "km", "display": "5 公里"},
        ]
        # Primary value is not duplicated into record_metrics.
        assert [m["key"] for m in card["metrics"]] == ["calories", "distance_km"]

        # Extra metric equal to the configured primary key is rejected.
        dup_primary = RecordCreate.model_validate(
            {
                "kind": "exercise",
                "title": "跑步 30 分钟",
                "occurredOn": "2026-12-22",
                "primaryValue": "30",
                "primaryUnit": "minute",
                "metrics": [{"key": "duration_minutes", "value": "30", "unit": "minute"}],
            }
        )
        with pytest.raises(APIError) as excinfo:
            records_service.create_record(db, "user-1", dup_primary, source_message_id=msg.id)
        assert "metrics[0].key" in excinfo.value.fields
        # Undeclared metric for known kind rejected.
        undeclared = RecordCreate.model_validate(
            {
                "kind": "exercise",
                "title": "跑步",
                "occurredOn": "2026-12-22",
                "metrics": [{"key": "heart_rate", "value": "120", "unit": "bpm"}],
            }
        )
        with pytest.raises(APIError) as excinfo:
            records_service.create_record(db, "user-1", undeclared, source_message_id=msg.id)
        assert "metrics[0].key" in excinfo.value.fields
        # No partial rows were committed by failed attempts.
        assert db.scalar(select(func.count()).select_from(Record)) == 1


def test_decimal_and_money_validation_without_float(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="昨天买零食花了 50 块")
        expense = make_record(
            db,
            kind="expense",
            title="买零食 50 元",
            occurredOn="2026-12-21",
            category="零食",
            primaryValue="50",
            primaryUnit="CNY",
            data={"merchant": "便利店"},
            source_message_id=msg.id,
        )
        assert expense.primary_value == Decimal("50")
        # Past date-only defaults to local 12:00 == 04:00 UTC.
        assert expense.occurred_at == datetime(2026, 12, 21, 4, 0, 0)
        full = records_service.record_full_dict(
            expense, kind=kinds_service.get_kind(db, "expense"), metrics=[], tz_name="Asia/Shanghai"
        )
        assert full["primaryValue"] == "50"
        card = blocks_service.build_record_card(db, expense)
        assert card["primary"]["display"] == "50.00 元"
        assert card["tags"] == ["零食"]

        tiny = make_record(
            db,
            kind="expense",
            title="小额测试",
            occurredOn="2026-12-21",
            primaryValue="0.300000",
            primaryUnit="CNY",
            source_message_id=msg.id,
        )
        assert tiny.primary_value == Decimal("0.3")
        assert records_service.get_record_full(db, "user-1", tiny.id)[1]["primaryValue"] == "0.3"
        assert blocks_service.build_record_card(db, tiny)["primary"]["value"] == "0.3"

        for bad in (50, 50.0, True, "1e2", "NaN", "Infinity", "0.1234567", "123456789012345"):
            with pytest.raises(ValidationError):
                RecordCreate.model_validate(
                    {
                        "kind": "expense",
                        "title": "bad",
                        "occurredOn": "2026-12-21",
                        "primaryValue": bad,
                        "primaryUnit": "CNY",
                    }
                )
        with pytest.raises(ValidationError):
            RecordCreate.model_validate(
                {
                    "kind": "expense",
                    "title": "bad",
                    "occurredOn": "2026-12-21",
                    "primaryValue": "1",
                    "primaryUnit": "元",
                }
            )
        with pytest.raises(ValidationError):
            RecordCreate.model_validate(
                {
                    "kind": "expense",
                    "title": "bad",
                    "occurredOn": "2026-12-21",
                    "data": {"x": float("nan")},
                }
            )
        with pytest.raises(ValidationError):
            RecordCreate.model_validate(
                {
                    "kind": "expense",
                    "title": "bad",
                    "occurredOn": "2026-12-21",
                    "data": {"x": "a" * 17000},
                }
            )
        with pytest.raises(ValidationError):
            RecordCreate.model_validate(
                {
                    "kind": "expense",
                    "title": "bad",
                    "occurredOn": "2026-12-21",
                    "userId": "user-2",
                }
            )
        # Negative expense is rejected; positive refund should use an explicit kind.
        negative = RecordCreate.model_validate(
            {
                "kind": "expense",
                "title": "退款",
                "occurredOn": "2026-12-21",
                "primaryValue": "-50",
                "primaryUnit": "CNY",
            }
        )
        with pytest.raises(APIError) as excinfo:
            records_service.create_record(db, "user-1", negative, source_message_id=msg.id)
        assert "primaryValue" in excinfo.value.fields

        # Primary alone without unit fails in the service.
        no_unit = RecordCreate.model_validate(
            {"kind": "expense", "title": "缺单位", "occurredOn": "2026-12-21", "primaryValue": "5"}
        )
        with pytest.raises(APIError) as excinfo:
            records_service.create_record(db, "user-1", no_unit, source_message_id=msg.id)
        assert "primaryUnit" in excinfo.value.fields
        assert db.scalar(select(func.count()).select_from(Record)) == 2


def test_timezone_date_rules_and_anchor(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # 09:15 Asia/Shanghai on 2026-12-22.
        anchor = datetime(2026, 12, 22, 1, 15, 0)
        msg = add_user_message(db, "user-1", content="今天运动", created_at=anchor)
        today_only = make_record(
            db, kind="exercise", title="今天运动 30 分钟", occurredOn="2026-12-22",
            primaryValue="30", primaryUnit="minute", source_message_id=msg.id, anchor=anchor,
        )
        assert today_only.occurred_at == anchor
        assert today_only.occurred_on == date(2026, 12, 22)
        past_only = make_record(
            db, kind="exercise", title="过去运动 30 分钟", occurredOn="2026-12-21",
            primaryValue="30", primaryUnit="minute", source_message_id=msg.id, anchor=anchor,
        )
        assert past_only.occurred_at == datetime(2026, 12, 21, 4, 0, 0)
        past_only_local = make_record(
            db, kind="exercise", title="昨天运动 30 分钟", occurredOn="2026-12-21",
            localTime="23:15", primaryValue="30", primaryUnit="minute",
            source_message_id=msg.id, anchor=anchor,
        )
        assert past_only_local.occurred_at == datetime(2026, 12, 21, 15, 15, 0)
        assert past_only_local.occurred_on == date(2026, 12, 21)

        set_user_timezone(db, "user-1", "America/Los_Angeles")
        msg2 = add_user_message(db, "user-1", content="今天跑步", created_at=anchor)
        la = make_record(
            db, kind="exercise", title="今天跑步 30 分钟", occurredOn="2026-12-22",
            localTime="23:30", primaryValue="30", primaryUnit="minute",
            source_message_id=msg2.id, anchor=anchor,
        )
        # 23:30 PST (UTC-8) == 07:30 UTC next day; local date stays 2026-12-22.
        assert la.occurred_at == datetime(2026, 12, 23, 7, 30, 0)
        assert la.occurred_on == date(2026, 12, 22)
        full = records_service.get_record_full(db, "user-1", la.id)[1]
        assert full["localTime"] == "23:30"
        assert full["occurredOn"] == "2026-12-22"
        assert full["occurredAt"] == "2026-12-23T07:30:00.000Z"


def test_update_patch_versions_and_atomic_metrics(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="今天运动 50 分钟")
        record = make_record(
            db, kind="exercise", title="运动 50 分钟", occurredOn="2026-12-22",
            primaryValue="50", primaryUnit="minute",
            data={"exercises": ["俯卧撑", "引体向上"]},
            metrics=[{"key": "distance_km", "value": "5", "unit": "km"}],
            source_message_id=msg.id,
        )
        record_id = record.id

        patch = RecordUpdate.model_validate({"expectedVersion": 1, "title": "运动 40 分钟", "primaryValue": "40"})
        updated = records_service.update_record(db, "user-1", record_id, patch)
        assert updated.id == record_id and updated.version == 2
        assert updated.title == "运动 40 分钟" and updated.primary_value == Decimal("40")
        # Omitted fields keep values: unit, category, data, metrics, time, source.
        assert updated.primary_unit == "minute"
        assert updated.data == {"exercises": ["俯卧撑", "引体向上"]}
        assert updated.source_message_id == msg.id
        assert updated.occurred_at == record.occurred_at
        assert [m.metric_key for m in records_service.metrics_for_records(db, [record_id])[record_id]] == ["distance_km"]

        with pytest.raises(APIError) as excinfo:
            records_service.update_record(
                db, "user-1", record_id, RecordUpdate.model_validate({"expectedVersion": 1, "title": "旧版本覆盖"})
            )
        assert excinfo.value.status_code == 409
        assert excinfo.value.code == "RECORD_VERSION_CONFLICT"
        db.expire_all()
        assert db.get(Record, record_id).title == "运动 40 分钟"

        # Metrics set replaces atomically: remove primary-duplicating/old, add new.
        replace = RecordUpdate.model_validate(
            {
                "expectedVersion": 2,
                "metrics": [
                    {"key": "distance_km", "value": "3.5", "unit": "km"},
                    {"key": "calories", "value": "200", "unit": "kcal"},
                ],
            }
        )
        updated = records_service.update_record(db, "user-1", record_id, replace)
        assert updated.version == 3
        metrics = records_service.metrics_for_records(db, [record_id])[record_id]
        assert [(m.metric_key, m.numeric_value) for m in metrics] == [
            ("calories", Decimal("200")), ("distance_km", Decimal("3.5"))
        ]
        # Invalid replacement leaves existing metrics/version untouched.
        bad = RecordUpdate.model_validate(
            {"expectedVersion": 3, "metrics": [{"key": "heart_rate", "value": "120", "unit": "bpm"}]}
        )
        with pytest.raises(APIError):
            records_service.update_record(db, "user-1", record_id, bad)
        db.expire_all()
        assert db.get(Record, record_id).version == 3
        metrics = records_service.metrics_for_records(db, [record_id])[record_id]
        assert [(m.metric_key, m.numeric_value) for m in metrics] == [
            ("calories", Decimal("200")), ("distance_km", Decimal("3.5"))
        ]

        # Explicit null primary pair clears both; [] clears metrics.
        cleared = RecordUpdate.model_validate(
            {"expectedVersion": 3, "primaryValue": None, "primaryUnit": None, "metrics": [], "category": None}
        )
        updated = records_service.update_record(db, "user-1", record_id, cleared)
        assert updated.primary_value is None and updated.primary_unit is None and updated.category is None
        assert updated.version == 4
        assert records_service.metrics_for_records(db, [record_id])[record_id] == []
        # Clearing only one side of the pair is rejected and does not bump version.
        with pytest.raises(APIError) as excinfo:
            records_service.update_record(
                db, "user-1", record_id, RecordUpdate.model_validate({"expectedVersion": 4, "primaryUnit": "minute"})
            )
        assert "primaryValue" in excinfo.value.fields
        db.expire_all()
        assert db.get(Record, record_id).version == 4

        # PATCH over HTTP requires expectedVersion and returns full + canonical card.
        response = client.patch(
            f"/api/v1/records/{record_id}",
            json={"expectedVersion": 4, "title": "运动 30 分钟", "primaryValue": "30", "primaryUnit": "minute"},
            headers=auth_headers(),
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["record"]["version"] == 5
        assert data["record"]["primaryValue"] == "30"
        assert data["card"]["version"] == 5
        assert data["card"]["primary"]["display"] == "30 分钟"
        assert data["card"]["actions"][0]["name"] == "edit_record"
        # Extra unknown field rejected.
        forbidden = client.patch(
            f"/api/v1/records/{record_id}",
            json={"expectedVersion": 5, "status": "voided"},
            headers=auth_headers(),
        )
        assert forbidden.status_code == 400
        assert forbidden.json()["error"]["code"] == "VALIDATION_ERROR"


def test_void_is_soft_idempotent_and_preserves_audit(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="今天跑步 30 分钟")
        record = make_record(
            db, kind="exercise", title="跑步 30 分钟", occurredOn="2026-12-22",
            primaryValue="30", primaryUnit="minute",
            metrics=[{"key": "calories", "value": "300", "unit": "kcal"}],
            source_message_id=msg.id,
        )
        record_id = record.id
        with pytest.raises(APIError) as excinfo:
            records_service.void_record(db, "user-1", record_id, expected_version=9)
        assert excinfo.value.code == "RECORD_VERSION_CONFLICT"
        assert db.get(Record, record_id).status == "active"

        voided = records_service.void_record(db, "user-1", record_id, expected_version=1, reason="用户撤销")
        assert voided.status == "voided" and voided.version == 2
        assert voided.deleted_at is not None and voided.updated_at == voided.deleted_at
        assert voided.source_message_id == msg.id
        assert voided.primary_value == Decimal("30")
        metrics = records_service.metrics_for_records(db, [record_id])[record_id]
        assert [(m.metric_key, m.numeric_value) for m in metrics] == [("calories", Decimal("300"))]
        first_deleted_at = voided.deleted_at
        # Repeated void (even with stale expected version) is idempotent: no version bump, same timestamp.
        again = records_service.void_record(db, "user-1", record_id, expected_version=1)
        assert again.status == "voided" and again.version == 2
        assert again.deleted_at == first_deleted_at
        # Voided records cannot be edited.
        with pytest.raises(APIError) as excinfo:
            records_service.update_record(
                db, "user-1", record_id, RecordUpdate.model_validate({"expectedVersion": 2, "title": "复活"})
            )
        assert excinfo.value.code == "RECORD_VOIDED"
        card = blocks_service.build_record_card(db, db.get(Record, record_id))
        assert card["status"] == "voided" and card["actions"] == []
        assert card["title"] == "跑步 30 分钟" and card["primary"]["display"] == "30 分钟"
        assert len(card["metrics"]) == 1
        # Default list excludes voided; explicit status includes it.
        rows, _ = records_service.list_records(db, "user-1")
        assert rows == []
        rows, _ = records_service.list_records(db, "user-1", status="voided")
        assert [r.id for r in rows] == [record_id]

        # HTTP void repeated is idempotent and keeps version 2.
        response = client.post(
            f"/api/v1/records/{record_id}/void",
            json={"expectedVersion": 1},
            headers=auth_headers(),
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["record"]["status"] == "voided"
        assert data["record"]["version"] == 2
        assert data["card"]["actions"] == []
        assert data["card"]["status"] == "voided"
        assert data["record"]["metrics"] == [{"key": "calories", "value": "300", "unit": "kcal"}]


def test_cross_user_isolation_and_source_message_checks(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg1 = add_user_message(db, "user-1", content="user-1 的记录")
        msg2 = add_user_message(db, "user-2", content="user-2 的记录")
        record = make_record(db, kind="expense", title="user-1 午饭", source_message_id=msg1.id)
        record_id = record.id

        # AI writes must have a source message owned by the same user.
        no_source = RecordCreate.model_validate(
            {"kind": "expense", "title": "无来源", "occurredOn": "2026-12-22", "primaryValue": "5", "primaryUnit": "CNY"}
        )
        with pytest.raises(APIError) as excinfo:
            records_service.create_record(db, "user-1", no_source)
        assert "sourceMessageId" in excinfo.value.fields
        with pytest.raises(APIError) as excinfo:
            records_service.create_record(db, "user-1", no_source, source_message_id=msg2.id)
        assert "sourceMessageId" in excinfo.value.fields
        # Future import path may explicitly opt out.
        imported = records_service.create_record(db, "user-1", no_source, require_source=False)
        assert imported.source_message_id is None

        # Other users see 404 for GET/PATCH/POST void, identical to missing.
        for other_id in (record_id, "does-not-exist"):
            resp = client.get(f"/api/v1/records/{other_id}", headers=auth_headers("user-2"))
            assert resp.status_code == 404
            assert resp.json()["error"]["code"] == "RECORD_NOT_FOUND"
            resp = client.post(
                f"/api/v1/records/{other_id}/void", json={}, headers=auth_headers("user-2")
            )
            assert resp.status_code == 404
            assert resp.json()["error"]["code"] == "RECORD_NOT_FOUND"
        resp = client.patch(
            f"/api/v1/records/{record_id}",
            json={"expectedVersion": 1, "title": "越权修改"},
            headers=auth_headers("user-2"),
        )
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "RECORD_NOT_FOUND"
        db.expire_all()
        assert db.get(Record, record_id).status == "active" and db.get(Record, record_id).version == 1

        # Lists are scoped: user-2 sees none of user-1's records.
        resp = client.get("/api/v1/records", headers=auth_headers("user-2"))
        assert resp.status_code == 200
        assert resp.json()["data"] == {"records": [], "nextCursor": None}
        resp = client.get("/api/v1/records", headers=auth_headers("user-1"))
        body = resp.json()["data"]
        assert {card["recordId"] for card in body["records"]} == {record_id, imported.id}
        by_id = {card["recordId"]: card for card in body["records"]}
        assert by_id[record_id]["actions"] == [
            {"name": "edit_record", "label": "修改", "style": "default"},
            {"name": "void_record", "label": "撤销", "style": "danger"},
        ]

        # Missing/invalid JWT rejected on all new record routes.
        for path in ("/api/v1/record-kinds", "/api/v1/records", f"/api/v1/records/{record_id}"):
            assert client.get(path).status_code == 401
        assert client.patch(f"/api/v1/records/{record_id}", json={}).status_code == 401
        assert client.post(f"/api/v1/records/{record_id}/void", json={}).status_code == 401


def test_list_pagination_kinds_and_filters(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="多条记录")
        times = [
            ("2026-12-20", "08:00"), ("2026-12-21", "09:00"), ("2026-12-22", "10:00"),
        ]
        ids = []
        for index, (day, clock) in enumerate(times):
            rec = make_record(
                db, kind="exercise" if index == 2 else "expense",
                title=f"记录 {index}", occurredOn=day, localTime=clock,
                primaryValue=str(10 + index),
                primaryUnit="minute" if index == 2 else "CNY",
                source_message_id=msg.id,
            )
            ids.append(rec.id)
        # Create one more at the same instant as the newest to exercise tie-break by id.
        same_time = make_record(
            db, kind="exercise", title="同一时刻", occurredOn="2026-12-22", localTime="10:00",
            primaryValue="5", primaryUnit="minute", source_message_id=msg.id,
        )
        expected = sorted([same_time.id] + ids, key=lambda rid: (db.get(Record, rid).occurred_at, rid), reverse=True)

        seen: list[str] = []
        cursor = None
        while True:
            params = {"limit": 2}
            if cursor:
                params["cursor"] = cursor
            resp = client.get("/api/v1/records", params=params, headers=auth_headers())
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            seen.extend(card["recordId"] for card in data["records"])
            cursor = data["nextCursor"]
            if cursor is None:
                break
        assert seen == expected

        resp = client.get("/api/v1/records", params={"kind": "exercise"}, headers=auth_headers())
        cards = resp.json()["data"]["records"]
        assert {c["recordId"] for c in cards} == {ids[2], same_time.id}
        assert all(c["kind"] == "exercise" for c in cards)
        assert client.get("/api/v1/records", params={"cursor": "bad!"}, headers=auth_headers()).status_code == 400
        assert client.get("/api/v1/records", params={"limit": 0}, headers=auth_headers()).status_code in (400, 422)

        # Catalog route returns builtin seeds with JWT.
        kinds_resp = client.get("/api/v1/record-kinds", headers=auth_headers())
        assert kinds_resp.status_code == 200
        kinds_body = kinds_resp.json()["data"]["kinds"]
        assert [k["code"] for k in kinds_body] == [
            "exercise",
            "expense",
            "reflection",
            "sleep",
        ]
        assert kinds_body[0]["name"] == "运动"
        assert "reflection" in {k["code"] for k in kinds_body}
        assert kinds_body[0]["statsConfig"]["unitConversions"]["hour"]["factor"] == 60
