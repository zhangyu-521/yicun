from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from app.models.notifications import Notification, UserPushSubscription
from app.services.time_utils import utc_now
from helpers_records import (
    auth_headers,
    client,
    database,
    make_notification,
)


def _headers(user_id="user-1"):
    return auth_headers(user_id)


def test_notifications_require_auth(client):
    assert client.get("/api/v1/notifications").status_code == 401
    assert client.post("/api/v1/notifications/any/read").status_code == 401
    assert client.post("/api/v1/notifications/any/cancel").status_code == 401
    assert client.patch("/api/v1/notifications/any", json={"changes": {"title": "x"}}).status_code == 401
    sub = {"endpoint": "https://push.example/sub-1", "p256dh": "p256dh-key", "auth": "auth-key"}
    assert client.post("/api/v1/push/subscriptions", json=sub).status_code == 401
    response = client.request("DELETE", "/api/v1/push/subscriptions", json=sub)
    assert response.status_code == 401


def test_notifications_list_isolation_unread_and_filters(client, database):
    _engine, factory = database
    db = factory()
    scheduled = make_notification(db, title="待发送提醒", status="scheduled")
    sent = make_notification(db, title="刚发送的提醒", status="sent")
    read = make_notification(db, title="已读提醒", status="read")
    cancelled = make_notification(db, title="已取消提醒", status="cancelled")
    other = make_notification(db, user_id="user-2", title="别人的提醒", status="sent")
    response = client.get("/api/v1/notifications?limit=50", headers=_headers())
    assert response.status_code == 200
    data = response.json()["data"]
    assert set(data) == {"notifications", "unreadCount"}
    assert data["unreadCount"] == 1
    assert {n["id"] for n in data["notifications"]} == {scheduled.id, sent.id, read.id, cancelled.id}
    titles = {n["title"] for n in data["notifications"]}
    assert "别人的提醒" not in titles
    for view in data["notifications"]:
        assert view["payload"]["blocks"][0]["type"] == "reminder_card"
        assert view["payload"]["blocks"][0]["schemaVersion"] == 1
        assert view["payload"]["blocks"][0]["props"]["notificationId"] == view["id"]
        assert view["displayTime"]
        assert "endpoint" not in str(view) and "p256dh" not in str(view)

    scheduled_only = client.get("/api/v1/notifications?status=scheduled", headers=_headers())
    assert scheduled_only.status_code == 200
    payload = scheduled_only.json()["data"]
    assert [n["id"] for n in payload["notifications"]] == [scheduled.id]
    assert payload["unreadCount"] == 1
    assert payload["notifications"][0]["payload"]["blocks"][0]["props"]["actions"] == [
        {"name": "edit_notification", "label": "修改时间", "style": "default"},
        {"name": "cancel_notification", "label": "取消提醒", "style": "danger"},
    ]

    other_view = client.get("/api/v1/notifications", headers=_headers("user-2"))
    assert other_view.status_code == 200
    assert [n["id"] for n in other_view.json()["data"]["notifications"]] == [other.id]
    assert other_view.json()["data"]["unreadCount"] == 1

    for query in ("limit=0", "limit=51", "status=unknown"):
        bad = client.get(f"/api/v1/notifications?{query}", headers=_headers())
        assert bad.status_code == 400, query
        assert bad.json()["error"]["code"] in {"VALIDATION_ERROR", "INVALID_NOTIFICATION_STATUS"}


def test_read_notification_flow_and_errors(client, database):
    _engine, factory = database
    db = factory()
    sent = make_notification(db, title="待读提醒", status="sent")
    scheduled = make_notification(db, title="还未发送", status="scheduled")
    other = make_notification(db, user_id="user-2", title="别人的已发送", status="sent")
    url = f"/api/v1/notifications/{sent.id}/read"
    first = client.post(url, headers=_headers())
    assert first.status_code == 200
    view = first.json()["data"]["notification"]
    assert view["status"] == "read"
    assert view["readAt"] is not None
    assert view["version"] == 2
    block = view["payload"]["blocks"][0]
    assert block["type"] == "reminder_card"
    assert block["props"]["status"] == "read"
    assert block["props"]["actions"] == []
    assert block["props"]["version"] == 2
    again = client.post(url, headers=_headers())
    assert again.status_code == 200
    assert again.json()["data"]["notification"]["version"] == 2

    not_readable = client.post(f"/api/v1/notifications/{scheduled.id}/read", headers=_headers())
    assert not_readable.status_code == 409
    assert not_readable.json()["error"]["code"] == "NOTIFICATION_NOT_READABLE"
    foreign = client.post(f"/api/v1/notifications/{other.id}/read", headers=_headers())
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "NOTIFICATION_NOT_FOUND"
    missing = client.post("/api/v1/notifications/no-such/read", headers=_headers())
    assert missing.status_code == 404


def test_cancel_notification_flow_and_errors(client, database):
    _engine, factory = database
    db = factory()
    scheduled = make_notification(db, title="待取消提醒", status="scheduled")
    sent = make_notification(db, title="已发送不能取消", status="sent")
    failed = make_notification(db, title="发送失败不能取消", status="failed")
    other = make_notification(db, user_id="user-2", title="别人的待取消", status="scheduled")
    url = f"/api/v1/notifications/{scheduled.id}/cancel"
    first = client.post(url, headers=_headers())
    assert first.status_code == 200
    view = first.json()["data"]["notification"]
    assert view["status"] == "cancelled"
    assert view["cancelledAt"] is not None
    assert view["version"] == 2
    block = view["payload"]["blocks"][0]
    assert block["props"]["status"] == "cancelled"
    assert block["props"]["actions"] == []
    again = client.post(url, headers=_headers())
    assert again.status_code == 200
    assert again.json()["data"]["notification"]["version"] == 2
    db.expire_all()
    assert db.get(Notification, scheduled.id).version == 2

    sent_resp = client.post(f"/api/v1/notifications/{sent.id}/cancel", headers=_headers())
    assert sent_resp.status_code == 409
    assert sent_resp.json()["error"]["code"] in {
        "NOTIFICATION_ALREADY_SENT",
        "NOTIFICATION_NOT_CANCELLABLE",
    }
    failed_resp = client.post(f"/api/v1/notifications/{failed.id}/cancel", headers=_headers())
    assert failed_resp.status_code == 409
    assert failed_resp.json()["error"]["code"] == "NOTIFICATION_NOT_CANCELLABLE"
    foreign = client.post(f"/api/v1/notifications/{other.id}/cancel", headers=_headers())
    assert foreign.status_code == 404
    db.expire_all()
    assert db.get(Notification, other.id).status == "scheduled"


def test_patch_notification_flow_validation_and_conflicts(client, database):
    _engine, factory = database
    db = factory()
    notification = make_notification(db, title="原提醒", body="原正文", status="scheduled")
    future_day = (utc_now() + timedelta(days=3)).date().isoformat()
    url = f"/api/v1/notifications/{notification.id}"
    response = client.patch(
        url,
        headers=_headers(),
        json={
            "expectedVersion": 1,
            "changes": {
                "title": "新提醒标题",
                "body": "新正文内容",
                "deliverOn": future_day,
                "localTime": "09:30",
            },
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    view = data["notification"]
    assert view["title"] == "新提醒标题"
    assert view["body"] == "新正文内容"
    assert view["displayTime"] == f"{future_day} 09:30"
    assert view["version"] == 2
    assert view["deferredForQuietHours"] is False
    block = view["payload"]["blocks"][0]
    assert block["props"]["title"] == "新提醒标题"
    assert block["props"]["body"] == "新正文内容"
    assert block["props"]["displayTime"] == f"{future_day} 09:30"
    assert block["props"]["version"] == 2
    db.expire_all()
    assert db.get(Notification, notification.id).version == 2

    stale = client.patch(
        url,
        headers=_headers(),
        json={"expectedVersion": 1, "changes": {"title": "旧版本修改"}},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "VERSION_CONFLICT"
    db.expire_all()
    assert db.get(Notification, notification.id).title == "新提醒标题"

    bad_bodies = [
        {"changes": {"title": ""}},
        {"changes": {"title": None}},
        {"changes": {}},
        {"changes": {"unknownField": "x"}},
        {"changes": {"deliverOn": "not-a-date"}},
        {"changes": {"localTime": "25:99"}},
        {"changes": {"localTime": "09:30"}, "extra": True},
        {"expectedVersion": 0, "changes": {"title": "不应通过"}},
        {"expectedVersion": True, "changes": {"title": "不应通过"}},
    ]
    for body in bad_bodies:
        bad = client.patch(url, headers=_headers(), json=body)
        assert bad.status_code == 400, body
    db.expire_all()
    assert db.get(Notification, notification.id).version == 2

    sent = make_notification(db, title="已发送", status="sent")
    not_editable = client.patch(
        f"/api/v1/notifications/{sent.id}",
        headers=_headers(),
        json={"changes": {"title": "不可修改"}},
    )
    assert not_editable.status_code == 409
    assert not_editable.json()["error"]["code"] == "NOTIFICATION_NOT_EDITABLE"
    foreign = client.patch(
        url,
        headers=_headers("user-2"),
        json={"expectedVersion": 2, "changes": {"title": "跨用户修改"}},
    )
    assert foreign.status_code == 404
    db.expire_all()
    assert db.get(Notification, notification.id).title == "新提醒标题"


def test_push_subscription_register_update_conflict_and_unsubscribe(client, database):
    _engine, factory = database
    db = factory()
    payload = {
        "endpoint": "https://push.example/subscriptions/browser-1",
        "p256dh": "p256dh-key-material-1",
        "auth": "auth-secret-material-1",
    }
    subscribed = client.post("/api/v1/push/subscriptions", headers=_headers(), json=payload)
    assert subscribed.status_code == 200
    assert subscribed.json() == {"data": {"subscribed": True}}
    assert "p256dh-key-material-1" not in subscribed.text
    assert "auth-secret-material-1" not in subscribed.text
    assert "browser-1" not in subscribed.text
    row = db.scalar(select(UserPushSubscription).where(UserPushSubscription.user_id == "user-1"))
    assert row is not None and row.is_active is True
    assert row.p256dh_key == "p256dh-key-material-1"
    assert row.auth_secret == "auth-secret-material-1"
    assert len(row.endpoint_hash) == 64

    rotated = {**payload, "p256dh": "p256dh-key-material-2", "auth": "auth-secret-material-2"}
    updated = client.post("/api/v1/push/subscriptions", headers=_headers(), json=rotated)
    assert updated.status_code == 200
    assert updated.json() == {"data": {"subscribed": True}}
    db.expire_all()
    row = db.scalar(select(UserPushSubscription).where(UserPushSubscription.user_id == "user-1"))
    assert db.scalar(select(func.count()).select_from(UserPushSubscription)) == 1
    assert row.p256dh_key == "p256dh-key-material-2"
    assert row.auth_secret == "auth-secret-material-2"

    conflict = client.post("/api/v1/push/subscriptions", headers=_headers("user-2"), json=payload)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "PUSH_ENDPOINT_CONFLICT"
    assert db.scalar(select(func.count()).select_from(UserPushSubscription)) == 1

    blocked = client.post(
        "/api/v1/push/subscriptions",
        headers=_headers(),
        json={**payload, "endpoint": "http://insecure.example/sub"},
    )
    assert blocked.status_code == 400
    assert blocked.json()["error"]["code"] == "VALIDATION_ERROR"
    missing = client.post(
        "/api/v1/push/subscriptions", headers=_headers(), json={"endpoint": payload["endpoint"]}
    )
    assert missing.status_code == 400

    # Another account cannot deactivate the subscription.
    foreign = client.request(
        "DELETE",
        "/api/v1/push/subscriptions",
        headers=_headers("user-2"),
        json=rotated,
    )
    assert foreign.status_code == 200
    assert foreign.json() == {"data": {"unsubscribed": False}}
    db.expire_all()
    assert db.get(UserPushSubscription, row.id).is_active is True

    unsubscribed = client.request(
        "DELETE",
        "/api/v1/push/subscriptions",
        headers=_headers(),
        json=rotated,
    )
    assert unsubscribed.status_code == 200
    assert unsubscribed.json() == {"data": {"unsubscribed": True}}
    assert "p256dh-key-material" not in unsubscribed.text
    db.expire_all()
    assert db.get(UserPushSubscription, row.id).is_active is False
