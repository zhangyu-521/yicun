from datetime import datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.errors import APIError
from app.db.session import Base
from app.models import chat as _chat  # noqa: F401
from app.models import notifications as _notifications  # noqa: F401
from app.models import records as _records  # noqa: F401
from app.models import user as _user  # noqa: F401
from app.models.notifications import Notification, UserSetting
from app.models.user import User
from app.services import notifications as service
from push_helpers import enable_push

NOW = datetime(2026, 12, 22, 12, 0, 0)  # 20:00 in Asia/Shanghai


@pytest.fixture()
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    for uid in ("user-a", "user-b"):
        session.add(
            User(
                id=uid,
                username=uid,
                password_hash="pbkdf2_sha256$1$c2FsdA==$ZGlnZXN0",
                display_name=uid,
            )
        )
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _schedule(db: Session, **overrides):
    params = {
        "title": "提醒我记账",
        "body": "把今天的支出记一下",
        "deliver_on": "2026-12-23",
        "local_time": "21:00",
        "now": NOW,
        "source_message_id": None,
    }
    params.update(overrides)
    notification, deferred = service.schedule_notification(
        db, "user-a", **params
    )
    db.commit()
    return notification, deferred


def test_schedule_uses_utc_and_returns_reminder_block(db: Session) -> None:
    notification, deferred = _schedule(db)
    assert deferred is False
    assert notification.status == "scheduled"
    assert notification.timezone == "Asia/Shanghai"
    assert notification.deliver_at == datetime(2026, 12, 23, 13, 0, 0)
    view = service.notification_view(notification, NOW)
    assert view["deliverAt"] == "2026-12-23T13:00:00.000Z"
    assert view["displayTime"] == "2026-12-23 21:00"
    card = view["payload"]["blocks"][0]
    assert card["type"] == "reminder_card"
    assert card["props"]["status"] == "scheduled"
    assert {"name": "cancel_notification", "label": "取消提醒", "style": "danger"} in card["props"]["actions"]


def test_schedule_is_idempotent_for_same_natural_request(db: Session) -> None:
    first, _ = _schedule(db, dedupe_key="turn:1:call:0")
    second, _ = _schedule(db, dedupe_key="turn:1:call:0")
    assert first.id == second.id
    assert db.query(Notification).count() == 1


def test_past_time_and_disabled_notifications_are_rejected(db: Session) -> None:
    with pytest.raises(APIError) as past:
        _schedule(db, deliver_on="2026-12-22", local_time="19:00")
    assert past.value.code == "INVALID_DELIVERY_TIME"

    setting = service.get_settings(db, "user-a")
    setting.notifications_enabled = False
    db.commit()
    with pytest.raises(APIError) as disabled:
        _schedule(db, local_time="21:30")
    assert disabled.value.code == "NOTIFICATIONS_DISABLED"
    assert db.query(Notification).count() == 0


def test_quiet_hours_defer_to_end_and_card_shows_actual_time(db: Session) -> None:
    notification, deferred = _schedule(db, deliver_on="2026-12-23", local_time="23:00")
    assert deferred is True
    assert notification.deliver_at == datetime(2026, 12, 24, 0, 0, 0)
    view = service.notification_view(notification, NOW)
    assert view["displayTime"] == "2026-12-24 08:00"
    assert view["payload"]["deferredForQuietHours"] is True
    assert view["payload"]["requestedDeliverAt"] == "2026-12-23T15:00:00.000Z"
    assert notification.payload["blocks"][0]["props"]["displayTime"] == "2026-12-24 08:00"


def test_cancel_is_idempotent_and_worker_does_not_deliver(db: Session) -> None:
    notification, _ = _schedule(db)
    cancelled = service.cancel_notification(db, "user-a", notification.id, now=NOW)
    db.commit()
    assert cancelled.status == "cancelled"
    assert cancelled.cancelled_at == NOW
    version = cancelled.version
    again = service.cancel_notification(db, "user-a", notification.id, now=NOW)
    assert again.version == version
    due_now = datetime(2026, 12, 23, 13, 0, 1)
    summary = service.run_worker_once(db, now=due_now)
    db.commit()
    assert summary["claimed"] == 0
    assert db.get(Notification, notification.id).sent_at is None
    cards = service.notification_view(again, NOW)["payload"]["blocks"]
    assert cards[0]["props"]["status"] == "cancelled"
    assert cards[0]["props"]["actions"] == []


def test_cancel_after_sent_is_refused(db: Session) -> None:
    notification, _ = _schedule(db)
    due_now = datetime(2026, 12, 23, 13, 0, 1)
    summary = service.run_worker_once(db, now=due_now)
    db.commit()
    assert summary["sent"] == 1
    with pytest.raises(APIError) as exc:
        service.cancel_notification(db, "user-a", notification.id, now=due_now)
    assert exc.value.status_code == 409
    assert exc.value.code == "NOTIFICATION_NOT_CANCELLABLE"


def test_worker_delivers_in_app_once_and_marks_read(db: Session) -> None:
    notification, _ = _schedule(db)
    due_now = datetime(2026, 12, 23, 13, 0, 1)
    first = service.run_worker_once(db, now=due_now)
    db.commit()
    rows, unread = service.list_notifications(db, "user-a", now=due_now)
    assert first == {"claimed": 1, "sent": 1, "deferred": 0, "cancelled": 0, "retry": 0, "failed": 0}
    assert unread == 1
    assert rows[0].status == "sent"
    assert rows[0].channel_results["in_app"]["status"] == "delivered"
    assert rows[0].channel_results["web_push"]["status"] == "skipped"
    assert rows[0].attempt_count == 1
    second = service.run_worker_once(db, now=due_now)
    db.commit()
    assert second["claimed"] == 0
    assert db.query(Notification).count() == 1

    read = service.mark_notification_read(db, "user-a", notification.id, now=due_now)
    db.commit()
    assert read.status == "read"
    assert read.read_at == due_now
    _, unread_after = service.list_notifications(db, "user-a", now=due_now)
    assert unread_after == 0
    read_again = service.mark_notification_read(db, "user-a", notification.id, now=due_now)
    assert read_again.version == read.version


def test_quiet_hours_checked_again_at_delivery(db: Session) -> None:
    notification, _ = _schedule(db)
    # User enables extended quiet hours after scheduling (20:00-23:00 local).
    setting: UserSetting = service.get_settings(db, "user-a")
    setting.quiet_hours_start = "20:00"
    setting.quiet_hours_end = "23:00"
    notification.deliver_at = datetime(2026, 12, 23, 12, 0, 0)  # 20:00 local
    db.commit()
    due_now = datetime(2026, 12, 23, 12, 0, 1)
    summary = service.run_worker_once(db, now=due_now)
    db.commit()
    assert summary["deferred"] == 1
    row = db.get(Notification, notification.id)
    assert row.status == "scheduled"
    assert row.sent_at is None
    # 23:00 local on Dec 23 is 15:00 UTC.
    assert row.next_attempt_at == datetime(2026, 12, 23, 15, 0, 0)


def test_disable_notifications_at_delivery_cancels_pending(db: Session) -> None:
    notification, _ = _schedule(db)
    setting = service.get_settings(db, "user-a")
    setting.notifications_enabled = False
    db.commit()
    summary = service.run_worker_once(db, now=datetime(2026, 12, 23, 13, 0, 1))
    db.commit()
    assert summary["cancelled"] == 1
    row = db.get(Notification, notification.id)
    assert row.status == "cancelled"
    assert row.payload["systemCancelledReason"] == "notifications_disabled"


def test_update_scheduled_with_version_conflict(db: Session) -> None:
    notification, _ = _schedule(db)
    updated, deferred = service.update_notification(
        db,
        "user-a",
        notification.id,
        changes={"title": "提醒我复盘", "localTime": "21:30"},
        expected_version=1,
        now=NOW,
    )
    db.commit()
    assert deferred is False
    assert updated.title == "提醒我复盘"
    assert updated.deliver_at == datetime(2026, 12, 23, 13, 30, 0)
    assert updated.version == 2
    with pytest.raises(APIError) as conflict:
        service.update_notification(
            db,
            "user-a",
            notification.id,
            changes={"title": "旧版本"},
            expected_version=1,
            now=NOW,
        )
    assert conflict.value.status_code == 409
    assert conflict.value.code == "VERSION_CONFLICT"


def test_notifications_are_isolated_by_owner(db: Session) -> None:
    notification, _ = _schedule(db)
    with pytest.raises(APIError) as exc:
        service.cancel_notification(db, "user-b", notification.id, now=NOW)
    assert exc.value.status_code == 404
    rows, unread = service.list_notifications(db, "user-b", now=NOW)
    assert rows == []
    assert unread == 0


def test_false_quiet_window_wrap_around() -> None:
    setting = UserSetting(user_id="u", quiet_hours_enabled=True, quiet_hours_start="22:00", quiet_hours_end="08:00")
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    assert service._in_quiet_hours(datetime(2026, 12, 22, 23, 0, tzinfo=tz), setting)
    assert service._in_quiet_hours(datetime(2026, 12, 23, 7, 59, tzinfo=tz), setting)
    assert not service._in_quiet_hours(datetime(2026, 12, 23, 8, 0, tzinfo=tz), setting)
    assert not service._in_quiet_hours(datetime(2026, 12, 23, 21, 59, tzinfo=tz), setting)


def test_push_subscription_registration_never_conflicts_across_accounts(
    db: Session, monkeypatch
) -> None:
    enable_push(monkeypatch)
    row = service.register_push_subscription(
        db,
        "user-a",
        endpoint="https://push.example.test/sub/1",
        p256dh="p256dh-key",
        auth="auth-key",
    )
    db.commit()
    assert row.is_active is True
    with pytest.raises(APIError) as exc:
        service.register_push_subscription(
            db,
            "user-b",
            endpoint="https://push.example.test/sub/1",
            p256dh="p2",
            auth="a2",
        )
    assert exc.value.code == "PUSH_ENDPOINT_CONFLICT"
    assert service.deactivate_push_subscription(db, "user-b", row.endpoint) == 0
    assert service.deactivate_push_subscription(db, "user-a", row.endpoint) == 1
