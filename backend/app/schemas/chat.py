"""Strict HTTP request models for chat, reminders and push subscriptions."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.records import DATE_PATTERN, TIME_PATTERN

STATUS_PATTERN = r"^(scheduled|sent|read|cancelled|failed)$"


class ChatInputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _required_text(value: Any, field: str, *, max_length: int, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是字符串")
    text = value.strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    if len(text) > max_length:
        raise ValueError(f"{label}不能超过 {max_length} 个字符")
    return text


class SendChatMessageRequest(ChatInputModel):
    content: str
    clientMessageId: str
    # "chat" keeps the existing AI/tool behaviour exactly; "reflection" is a
    # deterministic save that never calls a model.  Unknown values are rejected
    # by the existing request-validation handler as 400 VALIDATION_ERROR.
    mode: Literal["chat", "reflection"] = "chat"

    @field_validator("content", mode="before")
    @classmethod
    def _validate_content(cls, value: Any) -> str:
        return _required_text(value, "content", max_length=4000, label="消息内容")

    @field_validator("clientMessageId", mode="before")
    @classmethod
    def _validate_client_message_id(cls, value: Any) -> str:
        return _required_text(
            value, "clientMessageId", max_length=64, label="客户端消息 ID"
        )


class NotificationChanges(ChatInputModel):
    """Partial reminder edits; every supplied field is strictly typed."""

    title: str | None = None
    body: str | None = None
    deliverOn: str | None = None
    localTime: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("提醒标题必须是字符串")
        text = value.strip()
        if not text:
            raise ValueError("提醒标题不能为空")
        if len(text) > 200:
            raise ValueError("提醒标题不能超过 200 个字符")
        return text

    @field_validator("body", mode="before")
    @classmethod
    def _validate_body(cls, value: Any) -> str | None:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("提醒正文必须是字符串")
        text = value.strip()
        if len(text) > 2000:
            raise ValueError("提醒正文不能超过 2000 个字符")
        return text

    @field_validator("deliverOn", mode="before")
    @classmethod
    def _validate_deliver_on(cls, value: Any) -> str:
        if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value.strip()):
            raise ValueError("deliverOn 必须是 YYYY-MM-DD 日期字符串")
        text = value.strip()
        try:
            date.fromisoformat(text)
        except ValueError:
            raise ValueError("deliverOn 不是有效日期") from None
        return text

    @field_validator("localTime", mode="before")
    @classmethod
    def _validate_local_time(cls, value: Any) -> str:
        if not isinstance(value, str) or not TIME_PATTERN.fullmatch(value.strip()):
            raise ValueError("localTime 必须是 HH:mm 格式")
        return value.strip()

    @model_validator(mode="after")
    def _require_something(self) -> NotificationChanges:
        if not self.model_fields_set:
            raise ValueError("changes 至少需要修改一项")
        return self


class NotificationUpdateRequest(ChatInputModel):
    expectedVersion: int | None = Field(default=None, strict=True, ge=1)
    changes: NotificationChanges

    @field_validator("changes", mode="before")
    @classmethod
    def _changes_must_be_object(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("changes 必须是对象")
        return value


class PushSubscriptionRequest(ChatInputModel):
    endpoint: str
    p256dh: str
    auth: str

    @field_validator("endpoint", mode="before")
    @classmethod
    def _validate_endpoint(cls, value: Any) -> str:
        text = _required_text(value, "endpoint", max_length=2048, label="推送地址")
        if not text.startswith("https://"):
            raise ValueError("推送地址必须使用 HTTPS")
        return text

    @field_validator("p256dh", mode="before")
    @classmethod
    def _validate_p256dh(cls, value: Any) -> str:
        return _required_text(value, "p256dh", max_length=255, label="推送公钥")

    @field_validator("auth", mode="before")
    @classmethod
    def _validate_auth(cls, value: Any) -> str:
        return _required_text(value, "auth", max_length=255, label="推送认证信息")


class PushUnsubscribeRequest(ChatInputModel):
    endpoint: str

    @field_validator("endpoint", mode="before")
    @classmethod
    def _validate_endpoint(cls, value: Any) -> str:
        return _required_text(value, "endpoint", max_length=2048, label="推送地址")


__all__ = [
    "SendChatMessageRequest",
    "NotificationChanges",
    "NotificationUpdateRequest",
    "PushSubscriptionRequest",
    "PushUnsubscribeRequest",
]
