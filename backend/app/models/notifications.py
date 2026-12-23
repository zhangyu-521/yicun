from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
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


class UserSetting(Base):
    """Per-user timezone and notification preferences."""

    __tablename__ = "user_settings"
    __table_args__ = (
        CheckConstraint(
            "daily_proactive_limit >= 0 AND daily_proactive_limit <= 3",
            name="ck_user_settings_daily_proactive_limit",
        ),
        CheckConstraint(
            "weekly_proactive_limit >= 0 AND weekly_proactive_limit <= 21",
            name="ck_user_settings_weekly_proactive_limit",
        ),
    )

    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_user_settings_user_id_users",
        ),
        primary_key=True,
        comment="所属用户",
    )
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Asia/Shanghai",
        comment="IANA 时区，用于本地日与提醒时间换算",
    )
    notifications_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        comment="通知总开关；关闭后不创建新的主动提醒，一次性提醒也受其约束",
    )
    quiet_hours_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        comment="是否启用免打扰时段",
    )
    quiet_hours_start: Mapped[str | None] = mapped_column(
        String(5),
        nullable=True,
        default="22:00",
        comment="免打扰开始本地时间 HH:mm",
    )
    quiet_hours_end: Mapped[str | None] = mapped_column(
        String(5),
        nullable=True,
        default="08:00",
        comment="免打扰结束本地时间 HH:mm",
    )
    proactive_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="是否允许 P1 主动提醒；默认关闭，需用户明确开启",
    )
    daily_proactive_limit: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="每日主动通知上限，默认 1，可配置 0～3",
    )
    weekly_proactive_limit: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3,
        comment="每周主动通知上限，默认 3",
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
        comment="最近更新时间，UTC naive 存储",
    )


class Notification(Base):
    """A persisted reminder / notification; the table is also the delivery queue."""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_user_id", "user_id"),
        Index("ix_notifications_status_deliver_at", "status", "deliver_at"),
        Index("ix_notifications_user_status_deliver_at", "user_id", "status", "deliver_at"),
        Index("ix_notifications_user_created_at", "user_id", "created_at"),
        Index("ix_notifications_source_message_id", "source_message_id"),
        UniqueConstraint("user_id", "dedupe_key", name="uq_notifications_user_dedupe_key"),
        CheckConstraint(
            "status IN ('scheduled', 'sent', 'read', 'cancelled', 'failed')",
            name="ck_notifications_status",
        ),
        CheckConstraint("version >= 1", name="ck_notifications_version_positive"),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_notifications_attempt_count_nonnegative",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="服务端生成的通知 ID",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_notifications_user_id_users",
        ),
        nullable=False,
        comment="通知归属用户",
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        comment="简短通知标题",
    )
    body: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="通知文字，不含密钥或完整敏感资料",
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="可复用的已验证块，如 reminder_card，受白名单与尺寸限制",
    )
    deliver_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        comment="实际投递时间点，UTC naive 存储",
    )
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Asia/Shanghai",
        comment="创建时的用户 IANA 时区",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="scheduled",
        comment="scheduled/sent/read/cancelled/failed",
    )
    source_message_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "chat_messages.id",
            ondelete="SET NULL",
            name="fk_notifications_source_message_id_chat_messages",
        ),
        nullable=True,
        comment="请求提醒的来源消息；AI 创建时必填",
    )
    dedupe_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="防重复键；(user_id, dedupe_key) 唯一",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="乐观并发版本；状态变化或修改时加一",
    )
    # Delivery bookkeeping used by the background notifier (task-4). Kept here so
    # the reminders table can also act as the durable queue.
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="投递尝试次数",
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="失败退避后的下次可重试时间；为空表示按 deliver_at",
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="worker 原子认领时间",
    )
    channel_results: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="各投递渠道结果摘要（in_app/web_push），不含密钥",
    )
    last_error: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="非敏感的上次投递失败摘要",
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
        comment="状态最近更新时间，UTC naive 存储",
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="站内通知生成/投递时间",
    )
    read_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="用户阅读时间",
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="用户取消时间",
    )
    failed_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="全部渠道失败且不再重试的时间",
    )


class PendingAction(Base):
    """Server-side pending confirmation for high-impact actions such as batch void."""

    __tablename__ = "pending_actions"
    __table_args__ = (
        Index("ix_pending_actions_user_id", "user_id"),
        Index("ix_pending_actions_user_status_expires_at", "user_id", "status", "expires_at"),
        Index("ix_pending_actions_source_message_id", "source_message_id"),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'cancelled', 'expired', 'executed')",
            name="ck_pending_actions_status",
        ),
        CheckConstraint("version >= 1", name="ck_pending_actions_version_positive"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="服务端生成的待确认动作 ID，也是 confirm 块的 confirmId",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_pending_actions_user_id_users",
        ),
        nullable=False,
        comment="所属用户",
    )
    action: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="服务端认可的动作名，如 batch_void_records",
    )
    source_message_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "chat_messages.id",
            ondelete="SET NULL",
            name="fk_pending_actions_source_message_id_chat_messages",
        ),
        nullable=True,
        comment="产生该提案的用户消息",
    )
    assistant_message_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "chat_messages.id",
            ondelete="SET NULL",
            name="fk_pending_actions_assistant_message_id_chat_messages",
        ),
        nullable=True,
        comment="展示 confirm 块的助手消息",
    )
    target_ids: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="目标记录 ID 列表，去重且保序",
    )
    expected_versions: Mapped[dict[str, int]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="目标 ID 到期望版本的映射",
    )
    summary: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
        default="",
        comment="给用户看的动作摘要",
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="动作额外受控参数，如 reason",
    )
    expires_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        comment="过期时间，UTC naive 存储",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        comment="pending/confirmed/cancelled/expired/executed",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="乐观并发版本",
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
        comment="最近更新时间，UTC naive 存储",
    )
    executed_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="动作实际执行时间",
    )


class ToolExecution(Base):
    """Idempotency/audit record for AI tools and button actions."""

    __tablename__ = "tool_executions"
    __table_args__ = (
        Index("ix_tool_executions_user_id", "user_id"),
        Index("ix_tool_executions_assistant_message_id", "assistant_message_id"),
        Index("ix_tool_executions_user_tool_name", "user_id", "tool_name"),
        UniqueConstraint(
            "user_id",
            "tool_name",
            "idempotency_key",
            name="uq_tool_executions_user_tool_key",
        ),
        CheckConstraint(
            "status IN ('pending', 'succeeded', 'failed')",
            name="ck_tool_executions_status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="执行记录 ID",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_tool_executions_user_id_users",
        ),
        nullable=False,
        comment="所属用户",
    )
    assistant_message_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "chat_messages.id",
            ondelete="SET NULL",
            name="fk_tool_executions_assistant_message_id_chat_messages",
        ),
        nullable=True,
        comment="所属助手回合/消息",
    )
    tool_name: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="工具或按钮动作名，如 create_record、action:void_record",
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="服务端注入的工具/按钮幂等键",
    )
    arguments_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="规范化参数的 SHA-256，用于识别同键不同参",
    )
    arguments_summary: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="非敏感参数摘要，不复制完整用户隐私",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="succeeded",
        comment="pending/succeeded/failed",
    )
    result_resource_type: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="结果资源类型，如 record、notification、pending_action",
    )
    result_resource_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="结果资源 ID，次要资源",
    )
    result_payload: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="成功结果的可重放规范载荷；失败时为空对象",
    )
    error_code: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="失败码",
    )
    error_message: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
        comment="非敏感失败说明",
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
        comment="最近更新时间，UTC naive 存储",
    )


class UserPushSubscription(Base):
    """Optional Web Push subscription. Server-only; never exposed to the model."""

    __tablename__ = "user_push_subscriptions"
    __table_args__ = (
        Index("ix_user_push_subscriptions_user_id", "user_id"),
        UniqueConstraint("endpoint_hash", name="uq_user_push_subscriptions_endpoint_hash"),
        CheckConstraint(
            "length(endpoint_hash) = 64",
            name="ck_user_push_subscriptions_endpoint_hash_len",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="订阅 ID",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_user_push_subscriptions_user_id_users",
        ),
        nullable=False,
        comment="所属用户",
    )
    endpoint: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="浏览器 Push endpoint（仅服务端使用）",
    )
    endpoint_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="endpoint 的 SHA-256 十六进制摘要，用于去重",
    )
    p256dh_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        comment="Web Push p256dh 密钥材料（仅服务端）",
    )
    auth_secret: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        comment="Web Push auth 密钥材料（仅服务端）",
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="订阅过期时间；未知为空",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        comment="是否有效；失效/登出/关闭通知后置为 false",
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
        comment="最近更新时间，UTC naive 存储",
    )
