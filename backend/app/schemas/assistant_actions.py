from __future__ import annotations

from typing import Annotated

from pydantic import Field, StringConstraints, field_validator

from app.schemas.records import RecordInputModel

ALLOWED_ASSISTANT_ACTIONS: tuple[str, ...] = (
    "void_record",
    "cancel_notification",
    "confirm_pending_action",
    "cancel_pending_action",
)


class AssistantActionRequest(RecordInputModel):
    """Button action request. Only opaque IDs + server-known action names."""

    action: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=64,
            pattern=r"^[a-z][a-z0-9_]{0,63}$",
        ),
    ]
    target_id: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    ] = None
    notification_id: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    ] = None
    confirm_id: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    ] = None
    client_action_id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
    ]
    expected_version: Annotated[int | None, Field(strict=True, ge=1)] = None

    @field_validator("target_id", "notification_id", "confirm_id", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value
