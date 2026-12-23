"""Create chat, generic record, statistics config, notification and audit tables.

Revision ID: 20261222_0003
Revises: 20261221_0002
Create Date: 2026-12-22

Only adds the new chat-style record tables. The legacy goals/actions/reflections
tables and all existing business data are intentionally untouched.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision: str = "20261222_0003"
down_revision: str | Sequence[str] | None = "20261221_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Preserve millisecond precision on MySQL; values are stored as UTC naive.
UTC_DATETIME = sa.DateTime(timezone=True).with_variant(
    mysql.DATETIME(fsp=3), "mysql"
)


def upgrade() -> None:
    # -- record_kinds: configuration catalog, not a database enum ------------
    op.create_table(
        "record_kinds",
        sa.Column("code", sa.String(length=64), nullable=False, comment="稳定种类编码，如 exercise、expense、sleep"),
        sa.Column("name", sa.String(length=64), nullable=False, comment="展示名，如 运动、支出、睡眠"),
        sa.Column("schema_config", sa.JSON(), nullable=False, comment="建议字段、主指标键与单位、辅助指标、分类选项等"),
        sa.Column("stats_config", sa.JSON(), nullable=False, comment="默认指标、聚合方式、单位换算、默认时间范围与图表"),
        sa.Column("is_builtin", sa.Boolean(), nullable=False, comment="是否随内置种子提供；不作为代码分支依据"),
        sa.Column("version", sa.Integer(), nullable=False, comment="配置变更版本，用于排查与缓存失效"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="配置最近更新时间，UTC naive 存储"),
        sa.PrimaryKeyConstraint("code"),
    )

    # -- chat_messages: complete conversation facts --------------------------
    op.create_table(
        "chat_messages",
        sa.Column("id", sa.String(length=36), nullable=False, comment="服务端生成的消息 ID"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户"),
        sa.Column("role", sa.String(length=16), nullable=False, comment="user 或 assistant；内部工具调用不作为聊天消息"),
        sa.Column("content", sa.Text(), nullable=False, comment="用户原文或助手最终文字，可为空字符串"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="用户消息 completed；助手消息 pending/completed/failed"),
        sa.Column("reply_to_message_id", sa.String(length=36), nullable=True, comment="助手回复对应的用户消息；用户消息为 NULL"),
        sa.Column("client_message_id", sa.String(length=64), nullable=True, comment="客户端发送幂等 ID；(user_id, client_message_id) 唯一"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最后状态变化时间，UTC naive 存储"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        sa.CheckConstraint("status IN ('pending', 'completed', 'failed')", name="ck_chat_messages_status"),
        sa.CheckConstraint(
            "(role = 'user' AND status = 'completed') "
            "OR (role = 'assistant' AND status IN ('pending', 'completed', 'failed'))",
            name="ck_chat_messages_role_status",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_chat_messages_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reply_to_message_id"], ["chat_messages.id"], name="fk_chat_messages_reply_to_message_id_chat_messages", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "client_message_id", name="uq_chat_messages_user_client_message_id"),
    )
    op.create_index("ix_chat_messages_user_id", "chat_messages", ["user_id"], unique=False)
    op.create_index("ix_chat_messages_user_created_at", "chat_messages", ["user_id", "created_at"], unique=False)
    op.create_index("ix_chat_messages_reply_to_message_id", "chat_messages", ["reply_to_message_id"], unique=False)

    # -- user_settings: timezone and notification preferences ----------------
    op.create_table(
        "user_settings",
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户"),
        sa.Column("timezone", sa.String(length=64), nullable=False, comment="IANA 时区，用于本地日与提醒时间换算"),
        sa.Column("notifications_enabled", sa.Boolean(), nullable=False, comment="通知总开关"),
        sa.Column("quiet_hours_enabled", sa.Boolean(), nullable=False, comment="是否启用免打扰时段"),
        sa.Column("quiet_hours_start", sa.String(length=5), nullable=True, comment="免打扰开始本地时间 HH:mm"),
        sa.Column("quiet_hours_end", sa.String(length=5), nullable=True, comment="免打扰结束本地时间 HH:mm"),
        sa.Column("proactive_enabled", sa.Boolean(), nullable=False, comment="是否允许 P1 主动提醒；默认关闭"),
        sa.Column("daily_proactive_limit", sa.Integer(), nullable=False, comment="每日主动通知上限，默认 1，可配置 0～3"),
        sa.Column("weekly_proactive_limit", sa.Integer(), nullable=False, comment="每周主动通知上限，默认 3"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近更新时间，UTC naive 存储"),
        sa.CheckConstraint("daily_proactive_limit >= 0 AND daily_proactive_limit <= 3", name="ck_user_settings_daily_proactive_limit"),
        sa.CheckConstraint("weekly_proactive_limit >= 0 AND weekly_proactive_limit <= 21", name="ck_user_settings_weekly_proactive_limit"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_settings_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )

    # -- user_push_subscriptions: optional Web Push endpoints ----------------
    op.create_table(
        "user_push_subscriptions",
        sa.Column("id", sa.String(length=36), nullable=False, comment="订阅 ID"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户"),
        sa.Column("endpoint", sa.Text(), nullable=False, comment="浏览器 Push endpoint（仅服务端使用）"),
        sa.Column("endpoint_hash", sa.String(length=64), nullable=False, comment="endpoint 的 SHA-256 十六进制摘要，用于去重"),
        sa.Column("p256dh_key", sa.String(length=255), nullable=False, comment="Web Push p256dh 密钥材料（仅服务端）"),
        sa.Column("auth_secret", sa.String(length=255), nullable=False, comment="Web Push auth 密钥材料（仅服务端）"),
        sa.Column("expires_at", UTC_DATETIME, nullable=True, comment="订阅过期时间；未知为空"),
        sa.Column("is_active", sa.Boolean(), nullable=False, comment="是否有效；失效/登出/关闭通知后置为 false"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近更新时间，UTC naive 存储"),
        sa.CheckConstraint("length(endpoint_hash) = 64", name="ck_user_push_subscriptions_endpoint_hash_len"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_push_subscriptions_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("endpoint_hash", name="uq_user_push_subscriptions_endpoint_hash"),
    )
    op.create_index("ix_user_push_subscriptions_user_id", "user_push_subscriptions", ["user_id"], unique=False)

    # -- records: one shared table for every record kind ---------------------
    op.create_table(
        "records",
        sa.Column("id", sa.String(length=36), nullable=False, comment="服务端生成的 UUID"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户，只来自当前登录态"),
        sa.Column("kind", sa.String(length=64), nullable=False, comment="小写种类编码；不设指向 record_kinds 的外键，未知种类也可写入"),
        sa.Column("occurred_at", UTC_DATETIME, nullable=False, comment="事情实际发生时间点，UTC naive 存储"),
        sa.Column("occurred_on", sa.Date(), nullable=False, comment="用户本地日历日，由服务端按 occurred_at 与时区计算"),
        sa.Column("title", sa.String(length=200), nullable=False, comment="简短、人类可读的事实标题"),
        sa.Column("category", sa.String(length=64), nullable=True, comment="可选的种类内分类，如 零食、有氧"),
        sa.Column("primary_value", sa.Numeric(precision=20, scale=6, asdecimal=True), nullable=True, comment="主数值，DECIMAL(20,6)，不用浮点"),
        sa.Column("primary_unit", sa.String(length=32), nullable=True, comment="主数值单位代码，与 primary_value 成对"),
        sa.Column("data", sa.JSON(), nullable=False, comment="不适合筛选取值的扩展明细，JSON 对象"),
        sa.Column("source_message_id", sa.String(length=36), nullable=True, comment="来源聊天消息；AI 写入必须非空，用户编辑/作废不改变来源"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="active 或 voided"),
        sa.Column("version", sa.Integer(), nullable=False, comment="每次成功修改或作废加一，用于乐观并发保护"),
        sa.Column("deleted_at", UTC_DATETIME, nullable=True, comment="作废时间；active 为 NULL，voided 必须为作废时间"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近修改时间，UTC naive 存储"),
        sa.CheckConstraint("status IN ('active', 'voided')", name="ck_records_status"),
        sa.CheckConstraint(
            "(primary_value IS NULL AND primary_unit IS NULL) "
            "OR (primary_value IS NOT NULL AND primary_unit IS NOT NULL)",
            name="ck_records_primary_pair",
        ),
        sa.CheckConstraint(
            "(status = 'active' AND deleted_at IS NULL) "
            "OR (status = 'voided' AND deleted_at IS NOT NULL)",
            name="ck_records_status_deleted_at",
        ),
        sa.CheckConstraint("version >= 1", name="ck_records_version_positive"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_records_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["source_message_id"],
            ["chat_messages.id"],
            name="fk_records_source_message_id_chat_messages",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_records_user_occurred_on", "records", ["user_id", "occurred_on"], unique=False)
    op.create_index("ix_records_user_kind_occurred_on", "records", ["user_id", "kind", "occurred_on"], unique=False)
    op.create_index("ix_records_user_status_occurred_on", "records", ["user_id", "status", "occurred_on"], unique=False)
    op.create_index("ix_records_user_occurred_at", "records", ["user_id", "occurred_at"], unique=False)
    op.create_index("ix_records_source_message_id", "records", ["source_message_id"], unique=False)

    # -- record_metrics: optional extra numeric details ----------------------
    op.create_table(
        "record_metrics",
        sa.Column("record_id", sa.String(length=36), nullable=False, comment="所属记录"),
        sa.Column("metric_key", sa.String(length=64), nullable=False, comment="稳定机器键，如 distance_km、calories；正则校验在服务层"),
        sa.Column("numeric_value", sa.Numeric(precision=20, scale=6, asdecimal=True), nullable=False, comment="指标数值，DECIMAL(20,6)"),
        sa.Column("unit", sa.String(length=32), nullable=False, comment="指标单位代码"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近修改时间，UTC naive 存储"),
        sa.CheckConstraint("metric_key <> ''", name="ck_record_metrics_key_nonempty"),
        sa.ForeignKeyConstraint(["record_id"], ["records.id"], name="fk_record_metrics_record_id_records", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("record_id", "metric_key"),
    )

    # -- assistant_blocks: server-canonical structured reply parts -----------
    op.create_table(
        "assistant_blocks",
        sa.Column("id", sa.String(length=36), nullable=False, comment="块 ID，也是按钮定位与幂等处理的依据之一"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户，必须与所属消息一致"),
        sa.Column("message_id", sa.String(length=36), nullable=False, comment="所属助手消息"),
        sa.Column("position", sa.Integer(), nullable=False, comment="从 0 开始的渲染顺序"),
        sa.Column("type", sa.String(length=48), nullable=False, comment="服务端块注册表中的类型"),
        sa.Column("props", sa.JSON(), nullable=False, comment="按类型校验并补全后的规范 props"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近刷新时间，UTC naive 存储"),
        sa.CheckConstraint("position >= 0", name="ck_assistant_blocks_position"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_assistant_blocks_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["chat_messages.id"], name="fk_assistant_blocks_message_id_chat_messages", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", "position", name="uq_assistant_blocks_message_position"),
    )
    op.create_index("ix_assistant_blocks_user_id", "assistant_blocks", ["user_id"], unique=False)
    op.create_index("ix_assistant_blocks_message_id", "assistant_blocks", ["message_id"], unique=False)

    # -- notifications: reminder record and durable delivery queue -----------
    op.create_table(
        "notifications",
        sa.Column("id", sa.String(length=36), nullable=False, comment="服务端生成的通知 ID"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="通知归属用户"),
        sa.Column("title", sa.String(length=200), nullable=False, comment="简短通知标题"),
        sa.Column("body", sa.Text(), nullable=False, comment="通知文字，不含密钥或完整敏感资料"),
        sa.Column("payload", sa.JSON(), nullable=False, comment="可复用的已验证块，如 reminder_card，受白名单与尺寸限制"),
        sa.Column("deliver_at", UTC_DATETIME, nullable=False, comment="实际投递时间点，UTC naive 存储"),
        sa.Column("timezone", sa.String(length=64), nullable=False, comment="创建时的用户 IANA 时区"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="scheduled/sent/read/cancelled/failed"),
        sa.Column("source_message_id", sa.String(length=36), nullable=True, comment="请求提醒的来源消息；AI 创建时必填"),
        sa.Column("dedupe_key", sa.String(length=128), nullable=False, comment="防重复键；(user_id, dedupe_key) 唯一"),
        sa.Column("version", sa.Integer(), nullable=False, comment="乐观并发版本；状态变化或修改时加一"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, comment="投递尝试次数"),
        sa.Column("next_attempt_at", UTC_DATETIME, nullable=True, comment="失败退避后的下次可重试时间；为空表示按 deliver_at"),
        sa.Column("claimed_at", UTC_DATETIME, nullable=True, comment="worker 原子认领时间"),
        sa.Column("channel_results", sa.JSON(), nullable=False, comment="各投递渠道结果摘要（in_app/web_push），不含密钥"),
        sa.Column("last_error", sa.String(length=255), nullable=True, comment="非敏感的上次投递失败摘要"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="状态最近更新时间，UTC naive 存储"),
        sa.Column("sent_at", UTC_DATETIME, nullable=True, comment="站内通知生成/投递时间"),
        sa.Column("read_at", UTC_DATETIME, nullable=True, comment="用户阅读时间"),
        sa.Column("cancelled_at", UTC_DATETIME, nullable=True, comment="用户取消时间"),
        sa.Column("failed_at", UTC_DATETIME, nullable=True, comment="全部渠道失败且不再重试的时间"),
        sa.CheckConstraint("status IN ('scheduled', 'sent', 'read', 'cancelled', 'failed')", name="ck_notifications_status"),
        sa.CheckConstraint("version >= 1", name="ck_notifications_version_positive"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_notifications_attempt_count_nonnegative"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_notifications_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_message_id"], ["chat_messages.id"], name="fk_notifications_source_message_id_chat_messages", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "dedupe_key", name="uq_notifications_user_dedupe_key"),
    )
    op.create_index("ix_notifications_user_id", "notifications", ["user_id"], unique=False)
    op.create_index("ix_notifications_status_deliver_at", "notifications", ["status", "deliver_at"], unique=False)
    op.create_index("ix_notifications_user_status_deliver_at", "notifications", ["user_id", "status", "deliver_at"], unique=False)
    op.create_index("ix_notifications_user_created_at", "notifications", ["user_id", "created_at"], unique=False)
    op.create_index("ix_notifications_source_message_id", "notifications", ["source_message_id"], unique=False)

    # -- pending_actions: confirm blocks and batch confirmations -------------
    op.create_table(
        "pending_actions",
        sa.Column("id", sa.String(length=36), nullable=False, comment="服务端生成的待确认动作 ID，也是 confirm 块的 confirmId"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户"),
        sa.Column("action", sa.String(length=64), nullable=False, comment="服务端认可的动作名，如 batch_void_records"),
        sa.Column("source_message_id", sa.String(length=36), nullable=True, comment="产生该提案的用户消息"),
        sa.Column("assistant_message_id", sa.String(length=36), nullable=True, comment="展示 confirm 块的助手消息"),
        sa.Column("target_ids", sa.JSON(), nullable=False, comment="目标记录 ID 列表，去重且保序"),
        sa.Column("expected_versions", sa.JSON(), nullable=False, comment="目标 ID 到期望版本的映射"),
        sa.Column("summary", sa.String(length=500), nullable=False, comment="给用户看的动作摘要"),
        sa.Column("payload", sa.JSON(), nullable=False, comment="动作额外受控参数，如 reason"),
        sa.Column("expires_at", UTC_DATETIME, nullable=False, comment="过期时间，UTC naive 存储"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="pending/confirmed/cancelled/expired/executed"),
        sa.Column("version", sa.Integer(), nullable=False, comment="乐观并发版本"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近更新时间，UTC naive 存储"),
        sa.Column("executed_at", UTC_DATETIME, nullable=True, comment="动作实际执行时间"),
        sa.CheckConstraint("status IN ('pending', 'confirmed', 'cancelled', 'expired', 'executed')", name="ck_pending_actions_status"),
        sa.CheckConstraint("version >= 1", name="ck_pending_actions_version_positive"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_pending_actions_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_message_id"], ["chat_messages.id"], name="fk_pending_actions_source_message_id_chat_messages", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["assistant_message_id"], ["chat_messages.id"], name="fk_pending_actions_assistant_message_id_chat_messages", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pending_actions_user_id", "pending_actions", ["user_id"], unique=False)
    op.create_index("ix_pending_actions_user_status_expires_at", "pending_actions", ["user_id", "status", "expires_at"], unique=False)
    op.create_index("ix_pending_actions_source_message_id", "pending_actions", ["source_message_id"], unique=False)

    # -- tool_executions: idempotency and audit for tools/buttons -----------
    op.create_table(
        "tool_executions",
        sa.Column("id", sa.String(length=36), nullable=False, comment="执行记录 ID"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户"),
        sa.Column("assistant_message_id", sa.String(length=36), nullable=True, comment="所属助手回合/消息"),
        sa.Column("tool_name", sa.String(length=64), nullable=False, comment="工具或按钮动作名，如 create_record、action:void_record"),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False, comment="服务端注入的工具/按钮幂等键"),
        sa.Column("arguments_hash", sa.String(length=64), nullable=False, comment="规范化参数的 SHA-256，用于识别同键不同参"),
        sa.Column("arguments_summary", sa.JSON(), nullable=False, comment="非敏感参数摘要，不复制完整用户隐私"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="pending/succeeded/failed"),
        sa.Column("result_resource_type", sa.String(length=32), nullable=True, comment="结果资源类型，如 record、notification、pending_action"),
        sa.Column("result_resource_id", sa.String(length=64), nullable=True, comment="结果资源 ID，次要资源"),
        sa.Column("result_payload", sa.JSON(), nullable=False, comment="成功结果的可重放规范载荷；失败时为空对象"),
        sa.Column("error_code", sa.String(length=64), nullable=True, comment="失败码"),
        sa.Column("error_message", sa.String(length=500), nullable=True, comment="非敏感失败说明"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近更新时间，UTC naive 存储"),
        sa.CheckConstraint("status IN ('pending', 'succeeded', 'failed')", name="ck_tool_executions_status"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_tool_executions_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["assistant_message_id"], ["chat_messages.id"], name="fk_tool_executions_assistant_message_id_chat_messages", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "tool_name", "idempotency_key", name="uq_tool_executions_user_tool_key"),
    )
    op.create_index("ix_tool_executions_user_id", "tool_executions", ["user_id"], unique=False)
    op.create_index("ix_tool_executions_assistant_message_id", "tool_executions", ["assistant_message_id"], unique=False)
    op.create_index("ix_tool_executions_user_tool_name", "tool_executions", ["user_id", "tool_name"], unique=False)


def downgrade() -> None:
    # Only remove tables introduced by this revision; legacy business tables and
    # users/auth data are never touched.
    op.drop_table("tool_executions")
    op.drop_table("pending_actions")
    op.drop_table("notifications")
    op.drop_table("assistant_blocks")
    op.drop_table("record_metrics")
    op.drop_table("records")
    op.drop_table("user_push_subscriptions")
    op.drop_table("user_settings")
    op.drop_table("chat_messages")
    op.drop_table("record_kinds")
