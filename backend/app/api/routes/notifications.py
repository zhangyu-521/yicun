"""Notification inbox / reminder preference API (current user only)."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.core.errors import APIError
from app.db.session import get_db
from app.services import notifications as service

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

router = APIRouter()
push_router = APIRouter()


class NotificationChanges(BaseModel):
    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True
    )

    title: str | None = None
    body: str | None = None
    deliver_on: str | None = None
    local_time: str | None = None


class NotificationPatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True
    )

    expected_version: int | None = Field(default=None, ge=1, strict=True)
    changes: NotificationChanges


class PushSubscriptionInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True
    )

    endpoint: str
    p256dh: str
    auth: str
    expires_at: datetime | None = None


class PushUnsubscribeInput(BaseModel):
    """Unsubscribe by endpoint; legacy full subscription payloads still work."""

    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True
    )

    endpoint: str
    p256dh: str | None = None
    auth: str | None = None
    expires_at: datetime | None = None


@router.get("")
def get_notifications(
    db: DBDependency,
    user_id: UserDependency,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    status: str | None = None,
) -> dict[str, Any]:
    rows, unread = service.list_notifications(
        db, user_id, limit=limit, status=status
    )
    return {
        "data": {
            "notifications": [service.notification_view(row) for row in rows],
            "unreadCount": unread,
        }
    }


@router.post("/{notification_id}/read")
def read_notification(
    notification_id: str,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    notification = service.mark_notification_read(db, user_id, notification_id)
    db.commit()
    return {"data": {"notification": service.notification_view(notification)}}


@router.post("/{notification_id}/cancel")
def cancel_notification(
    notification_id: str,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    notification = service.cancel_notification(db, user_id, notification_id)
    db.commit()
    return {"data": {"notification": service.notification_view(notification)}}


@router.patch("/{notification_id}")
def update_notification(
    notification_id: str,
    payload: NotificationPatch,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    changes = {
        key: value
        for key, value in payload.changes.model_dump(exclude_unset=True, by_alias=True).items()
        if value is not None
    }
    # If a client explicitly supplies null for a supported field, report it as
    # invalid rather than silently ignoring the edit.
    supplied = payload.changes.model_fields_set
    if any(getattr(payload.changes, name) is None for name in supplied):
        raise APIError(400, "VALIDATION_ERROR", "提醒修改内容不正确", {"changes": "字段不能为 null"})
    notification, deferred = service.update_notification(
        db,
        user_id,
        notification_id,
        changes=changes,
        expected_version=payload.expected_version,
    )
    db.commit()
    data = service.notification_view(notification)
    data["deferredForQuietHours"] = deferred
    return {"data": {"notification": data, "deferredForQuietHours": deferred}}


@push_router.post("/subscriptions")
def subscribe_push(
    payload: PushSubscriptionInput,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    service.register_push_subscription(
        db,
        user_id,
        endpoint=payload.endpoint,
        p256dh=payload.p256dh,
        auth=payload.auth,
        expires_at=payload.expires_at,
    )
    db.commit()
    return {"data": {"subscribed": True}}


@push_router.get("/config")
def get_push_config(user_id: UserDependency) -> dict[str, Any]:
    """Whether this deployment can accept browser push subscriptions."""
    del user_id  # authentication only; key material is public, never secret
    return {"data": service.push_public_config()}


@push_router.delete("/subscriptions")
def unsubscribe_push(
    payload: PushUnsubscribeInput,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    count = service.deactivate_push_subscription(db, user_id, payload.endpoint)
    db.commit()
    return {"data": {"unsubscribed": count > 0}}
