from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UTC_DATETIME, new_uuid, utc_now


class ChatMessage(Base):
    """A single persisted message of the user's one continuous conversation."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("ix_chat_messages_user_id", "user_id"),
        Index("ix_chat_messages_user_created_at", "user_id", "created_at"),
        Index("ix_chat_messages_reply_to_message_id", "reply_to_message_id"),
        UniqueConstraint(
            "user_id",
            "client_message_id",
            name="uq_chat_messages_user_client_message_id",
        ),
        CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_chat_messages_role",
        ),
        CheckConstraint(
            "status IN ('pending', 'completed', 'failed')",
            name="ck_chat_messages_status",
        ),
        CheckConstraint(
            "(role = 'user' AND status = 'completed') "
            "OR (role = 'assistant' AND status IN ('pending', 'completed', 'failed'))",
            name="ck_chat_messages_role_status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="服务端生成的消息 ID",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_chat_messages_user_id_users",
        ),
        nullable=False,
        comment="所属用户",
    )
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="user 或 assistant；内部工具调用不作为聊天消息",
    )
    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="用户原文或助手最终文字，可为空字符串",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="用户消息 completed；助手消息 pending/completed/failed",
    )
    reply_to_message_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "chat_messages.id",
            ondelete="SET NULL",
            name="fk_chat_messages_reply_to_message_id_chat_messages",
        ),
        nullable=True,
        comment="助手回复对应的用户消息；用户消息为 NULL",
    )
    client_message_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="客户端发送幂等 ID；(user_id, client_message_id) 唯一",
    )
    trace: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="助手回复的简短服务端处理步骤；旧数据为 NULL，仅助手消息写入",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="创建时间，UTC naive 存储",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        comment="最后状态变化时间，UTC naive 存储",
    )


class AssistantBlock(Base):
    """A validated, server-canonical structured part of an assistant reply."""

    __tablename__ = "assistant_blocks"
    __table_args__ = (
        Index("ix_assistant_blocks_user_id", "user_id"),
        Index("ix_assistant_blocks_message_id", "message_id"),
        UniqueConstraint(
            "message_id",
            "position",
            name="uq_assistant_blocks_message_position",
        ),
        CheckConstraint("position >= 0", name="ck_assistant_blocks_position"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="块 ID，也是按钮定位与幂等处理的依据之一",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_assistant_blocks_user_id_users",
        ),
        nullable=False,
        comment="所属用户，必须与所属消息一致",
    )
    message_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "chat_messages.id",
            ondelete="CASCADE",
            name="fk_assistant_blocks_message_id_chat_messages",
        ),
        nullable=False,
        comment="所属助手消息",
    )
    position: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="从 0 开始的渲染顺序",
    )
    type: Mapped[str] = mapped_column(
        String(48),
        nullable=False,
        comment="服务端块注册表中的类型",
    )
    props: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="按类型校验并补全后的规范 props",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="创建时间，UTC naive 存储",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        comment="最近刷新时间，UTC naive 存储",
    )
