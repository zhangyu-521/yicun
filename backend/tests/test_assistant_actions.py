from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models.notifications import Notification, PendingAction, ToolExecution
from app.models.records import Record
from app.schemas.records import RecordUpdate
from app.services import records as records_service
from helpers_records import (
    UTC_NOW,
    add_user_message,
    auth_headers,
    client,
    database,
    make_notification,
    make_pending,
    make_record,
    seed_kinds,
)

ACTIONS_URL = "/api/v1/assistant-actions"


def post_action(client: TestClient, payload: dict, user_id: str = "user-1"):
    return client.post(ACTIONS_URL, json=payload, headers=auth_headers(user_id))


def test_void_record_action_idempotency_ownership_and_conflicts(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="今天跑步 30 分钟")
        record = make_record(
            db, kind="exercise", title="跑步 30 分钟", occurredOn="2026-12-22",
            primaryValue="30", primaryUnit="minute",
            metrics=[{"key": "distance_km", "value": "5", "unit": "km"}],
            source_message_id=msg.id,
        )
        other = make_record(db, kind="expense", title="另一笔", occurredOn="2026-12-22", source_message_id=msg.id)
        record_id, other_id = record.id, other.id

        payload = {
            "action": "void_record", "targetId": record_id,
            "clientActionId": "act-void-1", "expectedVersion": 1,
        }
        response = post_action(client, payload)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json; charset=utf-8"
        first = response.json()["data"]
        assert first["action"] == "void_record" and first["status"] == "succeeded"
        assert first["applied"] is True and first["replayed"] is False
        assert first["recordId"] == record_id
        assert first["record"]["status"] == "voided" and first["record"]["version"] == 2
        assert first["record"]["sourceMessageId"] == msg.id
        assert first["record"]["metrics"] == [{"key": "distance_km", "value": "5", "unit": "km"}]
        assert first["card"]["status"] == "voided" and first["card"]["version"] == 2
        assert first["card"]["actions"] == []
        assert first["block"] == {"type": "record_card", "schemaVersion": 1, "props": first["card"]}

        # Exact replay of the same clientActionId returns the stored canonical result.
        replay = post_action(client, payload)
        assert replay.status_code == 200
        second = replay.json()["data"]
        assert second["replayed"] is True
        assert {k: v for k, v in second.items() if k != "replayed"} == {
            k: v for k, v in first.items() if k != "replayed"
        }
        # Replaying with a fresh id is still idempotent: no extra void/version bump.
        fresh_id = post_action(
            client, {**payload, "clientActionId": "act-void-2", "expectedVersion": 1}
        )
        assert fresh_id.status_code == 200
        fresh = fresh_id.json()["data"]
        assert fresh["applied"] is False and fresh["replayed"] is False
        assert fresh["record"]["version"] == 2

        with factory() as db:
            stored = db.get(Record, record_id)
            assert stored.status == "voided" and stored.version == 2
            assert db.get(Record, other_id).status == "active"
            assert db.scalar(
                select(func.count()).select_from(ToolExecution).where(
                    ToolExecution.tool_name == "action:void_record"
                )
            ) == 2
        # Same clientActionId reused for a different target is rejected, not replayed.
        conflict = post_action(
            client, {**payload, "targetId": other_id, "expectedVersion": 1}
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "ACTION_IDEMPOTENCY_CONFLICT"
        with factory() as db:
            assert db.get(Record, other_id).status == "active"
        # Same target with a different expectedVersion also counts as a different operation.
        conflict2 = post_action(client, {**payload, "expectedVersion": 99})
        assert conflict2.status_code == 409
        assert conflict2.json()["error"]["code"] == "ACTION_IDEMPOTENCY_CONFLICT"

        # Stale expectedVersion on an active record -> 409, no side effect, retryable.
        stale = post_action(
            client,
            {"action": "void_record", "targetId": other_id, "clientActionId": "act-stale", "expectedVersion": 99},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "RECORD_VERSION_CONFLICT"
        with factory() as db:
            assert db.get(Record, other_id).status == "active" and db.get(Record, other_id).version == 1
            assert db.scalar(
                select(func.count()).select_from(ToolExecution).where(ToolExecution.idempotency_key == "act-stale")
            ) == 0
        retried = post_action(
            client,
            {"action": "void_record", "targetId": other_id, "clientActionId": "act-stale", "expectedVersion": 1},
        )
        assert retried.status_code == 200 and retried.json()["data"]["record"]["version"] == 2

        # Cross-user target and missing targets are indistinguishable 404s; no execution row.
        msg2 = add_user_message(db, "user-2", content="别人的记录")
        foreign = make_record(db, user_id="user-2", kind="expense", title="别人的", occurredOn="2026-12-22", source_message_id=msg2.id)
        foreign_id = foreign.id
        for target in (foreign_id, "missing-record"):
            resp = post_action(
                client,
                {"action": "void_record", "targetId": target, "clientActionId": f"act-x-{target}"},
                user_id="user-1",
            )
            assert resp.status_code == 404
            assert resp.json()["error"]["code"] == "RECORD_NOT_FOUND"
        with factory() as db:
            assert db.get(Record, foreign_id).status == "active"
            assert db.scalar(
                select(func.count()).select_from(ToolExecution).where(ToolExecution.idempotency_key.like("act-x-%"))
            ) == 0

        # Unknown action / missing fields / extra userId-like fields are rejected by allow-list + schema.
        for bad, expected_code in (
            ({"action": "delete_record", "targetId": record_id, "clientActionId": "bad-1"}, "UNSUPPORTED_ACTION"),
            ({"action": "void_record", "clientActionId": "bad-2"}, "VALIDATION_ERROR"),
            ({"action": "void_record", "targetId": record_id}, "VALIDATION_ERROR"),
            ({"action": "void_record", "targetId": record_id, "clientActionId": "bad-4", "userId": "user-2"}, "VALIDATION_ERROR"),
        ):
            resp = post_action(client, bad)
            assert resp.status_code == 400, resp.text
            assert resp.json()["error"]["code"] == expected_code
        # No JWT -> 401.
        assert client.post(ACTIONS_URL, json=payload).status_code == 401


def test_cancel_notification_action_ownership_state_and_replay(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        msg = add_user_message(db, "user-1", content="明晚九点提醒我记账")
        scheduled = make_notification(db, source_message_id=msg.id)
        scheduled_id = scheduled.id

        payload = {"action": "cancel_notification", "notificationId": scheduled_id, "clientActionId": "cancel-1"}
        response = post_action(client, payload)
        assert response.status_code == 200, response.text
        first = response.json()["data"]
        assert first["action"] == "cancel_notification" and first["applied"] is True and first["replayed"] is False
        assert first["notificationId"] == scheduled_id
        assert first["notification"]["status"] == "cancelled"
        assert first["notification"]["version"] == 2
        assert first["notification"]["cancelledAt"].endswith("Z")
        assert first["card"]["status"] == "cancelled" and first["card"]["actions"] == []
        assert first["card"]["version"] == 2
        assert first["block"] == {"type": "reminder_card", "schemaVersion": 1, "props": first["card"]}
        with factory() as db:
            row = db.get(Notification, scheduled_id)
            assert row.status == "cancelled" and row.version == 2 and row.cancelled_at is not None

        replay = post_action(client, payload)
        assert replay.status_code == 200
        assert replay.json()["data"]["replayed"] is True
        assert replay.json()["data"]["notification"] == first["notification"]
        # Fresh id on already-cancelled is an idempotent success, no version bump.
        again = post_action(client, {**payload, "clientActionId": "cancel-2"})
        assert again.status_code == 200
        assert again.json()["data"]["applied"] is False
        assert again.json()["data"]["notification"]["version"] == 2
        # targetId alias targets the same notification; replaying with explicit id matches fingerprint.
        alias = post_action(
            client, {"action": "cancel_notification", "targetId": first["notificationId"], "clientActionId": "cancel-1"}
        )
        assert alias.status_code == 200 and alias.json()["data"]["replayed"] is True

        # Stale expectedVersion on a scheduled reminder -> 409, still scheduled; retry works.
        with factory() as db:
            n2 = make_notification(db, source_message_id=msg.id)
            n2_id = n2.id
        stale = post_action(
            client, {"action": "cancel_notification", "notificationId": n2_id, "clientActionId": "cancel-stale", "expectedVersion": 5}
        )
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "NOTIFICATION_VERSION_CONFLICT"
        with factory() as db:
            assert db.get(Notification, n2_id).status == "scheduled" and db.get(Notification, n2_id).version == 1
        ok = post_action(
            client, {"action": "cancel_notification", "notificationId": n2_id, "clientActionId": "cancel-stale", "expectedVersion": 1}
        )
        assert ok.status_code == 200 and ok.json()["data"]["notification"]["version"] == 2

        # Sent/read/failed notifications cannot be cancelled and never pretend to be cancelled.
        for status, code in (
            ("sent", "NOTIFICATION_ALREADY_SENT"),
            ("read", "NOTIFICATION_ALREADY_SENT"),
            ("failed", "NOTIFICATION_NOT_CANCELLABLE"),
        ):
            with factory() as db:
                n = make_notification(db, status=status, source_message_id=msg.id)
                nid = n.id
            resp = post_action(
                client, {"action": "cancel_notification", "notificationId": nid, "clientActionId": f"cancel-{status}"}
            )
            assert resp.status_code == 409
            assert resp.json()["error"]["code"] == code
            with factory() as db:
                assert db.get(Notification, nid).status == status and db.get(Notification, nid).version == 1

        # Foreign/missing reminder uniformly 404; missing id 400; unknown field rejected; no JWT 401.
        with factory() as db:
            foreign = make_notification(db, user_id="user-2")
            foreign_id = foreign.id
        for nid in (foreign_id, "missing-notification"):
            resp = post_action(
                client, {"action": "cancel_notification", "notificationId": nid, "clientActionId": f"cancel-x-{nid}"}
            )
            assert resp.status_code == 404
            assert resp.json()["error"]["code"] == "NOTIFICATION_NOT_FOUND"
        assert post_action(client, {"action": "cancel_notification", "clientActionId": "cancel-no-id"}).status_code == 400
        assert post_action(
            client, {"action": "cancel_notification", "notificationId": n2_id, "clientActionId": "cancel-bad", "userId": "user-2"}
        ).status_code == 400
        assert client.post(ACTIONS_URL, json=payload).status_code == 401
        with factory() as db:
            assert db.get(Notification, foreign_id).status == "scheduled"


def test_confirm_pending_batch_void_and_cancel(database, client: TestClient) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        msg = add_user_message(db, "user-1", content="把今天这两笔都撤销")
        r1 = make_record(db, kind="expense", title="午饭 30 元", occurredOn="2026-12-22", primaryValue="30", primaryUnit="CNY", source_message_id=msg.id)
        r2 = make_record(db, kind="expense", title="打车 20 元", occurredOn="2026-12-22", primaryValue="20", primaryUnit="CNY", source_message_id=msg.id)
        r3 = make_record(db, kind="expense", title="保留的一笔", occurredOn="2026-12-22", primaryValue="10", primaryUnit="CNY", source_message_id=msg.id)
        pending = make_pending(db, [r1, r2])
        pending_id = pending.id
        ids = [r1.id, r2.id, r3.id]

        # Forged/foreign confirm attempts cannot execute anything.
        for uid in ("user-2",):
            resp = post_action(
                client, {"action": "confirm_pending_action", "confirmId": pending_id, "clientActionId": "conf-foreign"}, user_id=uid
            )
            assert resp.status_code == 404 and resp.json()["error"]["code"] == "CONFIRM_NOT_FOUND"
        assert post_action(client, {"action": "confirm_pending_action", "clientActionId": "conf-noid"}).status_code == 400

        payload = {"action": "confirm_pending_action", "confirmId": pending_id, "clientActionId": "conf-1"}
        response = post_action(client, payload)
        assert response.status_code == 200, response.text
        first = response.json()["data"]
        assert first["action"] == "confirm_pending_action" and first["status"] == "succeeded"
        assert first["applied"] is True and first["replayed"] is False
        assert first["confirmId"] == pending_id and first["confirm"]["status"] == "executed"
        assert first["block"] == {"type": "confirm", "schemaVersion": 1, "props": first["confirm"]}
        assert first["recordIds"] == [ids[0], ids[1]]
        assert [c["recordId"] for c in first["cards"]] == [ids[0], ids[1]]
        assert all(c["status"] == "voided" and c["version"] == 2 and c["actions"] == [] for c in first["cards"])
        assert [r["status"] for r in first["records"]] == ["voided", "voided"]
        assert len(first["blocks"]) == 2 and all(b["type"] == "record_card" for b in first["blocks"])
        with factory() as db:
            assert [db.get(Record, rid).status for rid in ids] == ["voided", "voided", "active"]
            assert [db.get(Record, rid).version for rid in ids] == [2, 2, 1]
            pa = db.get(PendingAction, pending_id)
            assert pa.status == "executed" and pa.version == 2 and pa.executed_at is not None
            # Metrics remain consistent: voided batch targets keep their rows/source.
            assert db.get(Record, ids[0]).source_message_id == msg.id
        # Replay returns identical stored result without repeating side effects.
        replay = post_action(client, payload)
        assert replay.status_code == 200
        second = replay.json()["data"]
        assert second["replayed"] is True
        assert {k: v for k, v in second.items() if k != "replayed"} == {
            k: v for k, v in first.items() if k != "replayed"
        }
        with factory() as db:
            assert [db.get(Record, rid).version for rid in ids] == [2, 2, 1]
            assert db.get(PendingAction, pending_id).version == 2
            assert db.scalar(
                select(func.count()).select_from(ToolExecution).where(ToolExecution.tool_name == "action:confirm_pending_action")
            ) == 1
        # Same pending action with a fresh client id is already processed and cannot run twice.
        twice = post_action(client, {**payload, "clientActionId": "conf-2"})
        assert twice.status_code == 409 and twice.json()["error"]["code"] == "CONFIRM_ALREADY_PROCESSED"
        # Reusing a clientActionId for a different confirm is a conflict.
        with factory() as db:
            other_pending = make_pending(db, [r3.id and db.get(Record, ids[2])])
            other_pending_id = other_pending.id
        conflict = post_action(client, {**payload, "confirmId": other_pending_id})
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "ACTION_IDEMPOTENCY_CONFLICT"

        # Target changed (one record edited) -> all-or-nothing, nothing voided.
        with factory() as db:
            r4 = make_record(db, kind="expense", title="待撤销 A", occurredOn="2026-12-22", primaryValue="11", primaryUnit="CNY", source_message_id=msg.id)
            r5 = make_record(db, kind="expense", title="待撤销 B", occurredOn="2026-12-22", primaryValue="12", primaryUnit="CNY", source_message_id=msg.id)
            p_changed = make_pending(db, [r4, r5])
            r4_id, r5_id, p_changed_id = r4.id, r5.id, p_changed.id
            records_service.update_record(
                db, "user-1", r4_id, RecordUpdate.model_validate({"expectedVersion": 1, "title": "已被编辑"})
            )
        resp = post_action(client, {"action": "confirm_pending_action", "confirmId": p_changed_id, "clientActionId": "conf-changed"})
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "CONFIRM_TARGET_CHANGED"
        with factory() as db:
            assert db.get(Record, r4_id).status == "active" and db.get(Record, r5_id).status == "active"
            assert db.get(Record, r5_id).version == 1
            assert db.get(PendingAction, p_changed_id).status == "pending"
            assert db.scalar(
                select(func.count()).select_from(ToolExecution).where(ToolExecution.idempotency_key == "conf-changed")
            ) == 0

        # Cancel the pending action: no facts touched; repeat cancel is idempotent.
        cancel = post_action(client, {"action": "cancel_pending_action", "confirmId": p_changed_id, "clientActionId": "cancel-pending-1"})
        assert cancel.status_code == 200, cancel.text
        cdata = cancel.json()["data"]
        assert cdata["applied"] is True and cdata["replayed"] is False
        assert cdata["confirm"]["status"] == "cancelled"
        assert cdata["block"]["props"]["status"] == "cancelled"
        with factory() as db:
            assert db.get(PendingAction, p_changed_id).status == "cancelled"
            assert db.get(PendingAction, p_changed_id).version == 2
            assert db.get(Record, r4_id).status == "active" and db.get(Record, r5_id).status == "active"
        again = post_action(client, {"action": "cancel_pending_action", "confirmId": p_changed_id, "clientActionId": "cancel-pending-2"})
        assert again.status_code == 200 and again.json()["data"]["applied"] is False
        assert again.json()["data"]["confirm"]["status"] == "cancelled"
        # Confirming a cancelled action is rejected and still changes nothing.
        resp = post_action(client, {"action": "confirm_pending_action", "confirmId": p_changed_id, "clientActionId": "conf-after-cancel"})
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "CONFIRM_CANCELLED"
        with factory() as db:
            assert db.get(Record, r4_id).status == "active" and db.get(Record, r5_id).status == "active"

        # Expired pending action: confirm -> 409 CONFIRM_EXPIRED and status becomes expired, no facts changed.
        with factory() as db:
            r6 = make_record(db, kind="expense", title="过期目标", occurredOn="2026-12-22", primaryValue="13", primaryUnit="CNY", source_message_id=msg.id)
            p_expired = make_pending(db, [r6], expires_at=UTC_NOW - timedelta(minutes=1))
            r6_id, p_expired_id = r6.id, p_expired.id
        resp = post_action(client, {"action": "confirm_pending_action", "confirmId": p_expired_id, "clientActionId": "conf-expired"})
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "CONFIRM_EXPIRED"
        with factory() as db:
            assert db.get(Record, r6_id).status == "active" and db.get(Record, r6_id).version == 1
            pa = db.get(PendingAction, p_expired_id)
            assert pa.status == "expired" and pa.version == 2
        # Repeated cancel of expired action returns terminal current state without touching facts.
        resp = post_action(client, {"action": "cancel_pending_action", "confirmId": p_expired_id, "clientActionId": "cancel-expired"})
        assert resp.status_code == 200
        assert resp.json()["data"]["confirm"]["status"] == "expired" and resp.json()["data"]["applied"] is False
        with factory() as db:
            assert db.get(Record, r6_id).status == "active"

        # Cancel with forged confirm id / wrong user is rejected with 404.
        resp = post_action(client, {"action": "cancel_pending_action", "confirmId": p_expired_id, "clientActionId": "cancel-foreign"}, user_id="user-2")
        assert resp.status_code == 404 and resp.json()["error"]["code"] == "CONFIRM_NOT_FOUND"
        assert client.post(ACTIONS_URL, json=payload).status_code == 401
