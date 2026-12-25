from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import create_access_token
from app.core.security import hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models.chat import ChatMessage
from app.models.notifications import Notification, PendingAction, UserSetting
from app.models.records import Record, RecordKind
from app.models.user import User
from app.schemas.records import RecordCreate
from app.services import kinds as kinds_service
from app.services import records as records_service

UTC_NOW = datetime(2026, 12, 22, 2, 0, 0)  # 10:00 Asia/Shanghai


def auth_headers(user_id: str = "user-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def make_engine() -> tuple[Engine, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        session.add_all(
            [
                User(
                    id="user-1",
                    username="user_1",
                    password_hash=hash_password("Test123456", iterations=10_000),
                    display_name="测试用户一",
                ),
                User(
                    id="user-2",
                    username="user_2",
                    password_hash="test-only",
                    display_name="测试用户二",
                ),
            ]
        )
        session.commit()
    return engine, factory


@pytest.fixture
def database() -> Generator[tuple[Engine, sessionmaker[Session]], None, None]:
    engine, factory = make_engine()
    yield engine, factory
    engine.dispose()


@pytest.fixture
def client(
    database: tuple[Engine, sessionmaker[Session]],
) -> Generator[TestClient, None, None]:
    _engine, factory = database

    def override_get_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    test_client = TestClient(app)
    yield test_client
    app.dependency_overrides.clear()


def add_user_message(
    db: Session,
    user_id: str = "user-1",
    *,
    content: str = "记录一下",
    created_at: datetime = UTC_NOW,
    message_id: str | None = None,
) -> ChatMessage:
    message = ChatMessage(
        id=message_id or str(uuid4()),
        user_id=user_id,
        role="user",
        content=content,
        status="completed",
        reply_to_message_id=None,
        client_message_id=None,
        created_at=created_at,
        updated_at=created_at,
    )
    db.add(message)
    db.commit()
    return message


def add_assistant_message(
    db: Session,
    user_id: str = "user-1",
    *,
    content: str = "已记录",
    reply_to: str | None = None,
    status: str = "completed",
) -> ChatMessage:
    stamp = UTC_NOW
    message = ChatMessage(
        id=str(uuid4()),
        user_id=user_id,
        role="assistant",
        content=content,
        status=status,
        reply_to_message_id=reply_to,
        client_message_id=None,
        created_at=stamp,
        updated_at=stamp,
    )
    db.add(message)
    db.commit()
    return message


def make_record(
    db: Session,
    *,
    user_id: str = "user-1",
    anchor: datetime = UTC_NOW,
    source: ChatMessage | None = None,
    **overrides: Any,
) -> Record:
    if source is None and "source_message_id" not in overrides:
        source = add_user_message(db, user_id, created_at=anchor)
    payload: dict[str, Any] = {
        "kind": "expense",
        "title": "午饭花了 35 元",
        "occurredOn": "2026-12-22",
        "primaryValue": "35",
        "primaryUnit": "CNY",
    }
    payload.update(overrides)
    source_message_id = overrides.get("source_message_id", source.id if source else None)
    payload.pop("source_message_id", None)
    parsed = RecordCreate.model_validate(payload)
    return records_service.create_record(
        db,
        user_id,
        parsed,
        source_message_id=source_message_id,
        reference_time=anchor,
    )


def seed_kinds(db: Session) -> None:
    kinds_service.seed_builtin_kinds(db)


def set_user_timezone(db: Session, user_id: str = "user-1", timezone: str = "Asia/Shanghai") -> None:
    setting = db.get(UserSetting, user_id)
    if setting is None:
        setting = UserSetting(user_id=user_id, timezone=timezone)
        db.add(setting)
    else:
        setting.timezone = timezone
    db.commit()


def make_notification(
    db: Session,
    *,
    user_id: str = "user-1",
    status: str = "scheduled",
    title: str = "该记账了",
    body: str = "别忘了记账",
    deliver_at: datetime | None = None,
    source_message_id: str | None = None,
    version: int = 1,
    dedupe_key: str | None = None,
) -> Notification:
    stamp = UTC_NOW
    notification = Notification(
        id=str(uuid4()),
        user_id=user_id,
        title=title,
        body=body,
        payload={},
        deliver_at=deliver_at or datetime(2026, 12, 23, 13, 0, 0),  # 21:00 Shanghai
        timezone="Asia/Shanghai",
        status=status,
        source_message_id=source_message_id,
        dedupe_key=dedupe_key or str(uuid4()),
        version=version,
        attempt_count=0,
        channel_results={},
        created_at=stamp,
        updated_at=stamp,
        sent_at=stamp if status in {"sent", "read"} else None,
        read_at=stamp if status == "read" else None,
        cancelled_at=stamp if status == "cancelled" else None,
        failed_at=stamp if status == "failed" else None,
    )
    db.add(notification)
    db.commit()
    return notification


def make_pending(
    db: Session,
    records: list[Record],
    *,
    user_id: str = "user-1",
    action: str = "batch_void_records",
    status: str = "pending",
    expires_at: datetime | None = None,
    summary: str | None = None,
) -> PendingAction:
    stamp = UTC_NOW
    pending = PendingAction(
        id=str(uuid4()),
        user_id=user_id,
        action=action,
        source_message_id=None,
        assistant_message_id=None,
        target_ids=[record.id for record in records],
        expected_versions={record.id: record.version for record in records},
        summary=summary or f"将一次撤销 {len(records)} 条记录：{'、'.join(r.title for r in records)}",
        payload={"reason": "test"},
        # 默认过期时间必须相对真实当前时间取未来：写死日历时间会在到期后让
        # 既有 confirm_pending_action 测试集体返回 CONFIRM_EXPIRED。
        expires_at=expires_at or (datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1)),
        status=status,
        version=1,
        created_at=stamp,
        updated_at=stamp,
        executed_at=stamp if status == "executed" else None,
    )
    db.add(pending)
    db.commit()
    return pending
