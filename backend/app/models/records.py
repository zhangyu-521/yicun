from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UTC_DATETIME, new_uuid, utc_now


class RecordKind(Base):
    """Catalog entry describing a record kind. Not a database enum."""

    __tablename__ = "record_kinds"

    code: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        comment="稳定种类编码，如 exercise、expense、sleep",
    )
    name: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="展示名，如 运动、支出、睡眠",
    )
    schema_config: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="建议字段、主指标键与单位、辅助指标、分类选项等",
    )
    stats_config: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="默认指标、聚合方式、单位换算、默认时间范围与图表",
    )
    is_builtin: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="是否随内置种子提供；不作为代码分支依据",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="配置变更版本，用于排查与缓存失效",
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
        comment="配置最近更新时间，UTC naive 存储",
    )


class Record(Base):
    """A single fact recorded by a user. kind has no FK to record_kinds on purpose."""

    __tablename__ = "records"
    __table_args__ = (
        Index("ix_records_user_occurred_on", "user_id", "occurred_on"),
        Index("ix_records_user_kind_occurred_on", "user_id", "kind", "occurred_on"),
        Index("ix_records_user_status_occurred_on", "user_id", "status", "occurred_on"),
        Index("ix_records_user_occurred_at", "user_id", "occurred_at"),
        Index("ix_records_source_message_id", "source_message_id"),
        CheckConstraint("status IN ('active', 'voided')", name="ck_records_status"),
        CheckConstraint(
            "(primary_value IS NULL AND primary_unit IS NULL) "
            "OR (primary_value IS NOT NULL AND primary_unit IS NOT NULL)",
            name="ck_records_primary_pair",
        ),
        CheckConstraint(
            "(status = 'active' AND deleted_at IS NULL) "
            "OR (status = 'voided' AND deleted_at IS NOT NULL)",
            name="ck_records_status_deleted_at",
        ),
        CheckConstraint("version >= 1", name="ck_records_version_positive"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="服务端生成的 UUID",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE", name="fk_records_user_id_users"),
        nullable=False,
        comment="所属用户，只来自当前登录态",
    )
    kind: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="小写种类编码；不设指向 record_kinds 的外键，未知种类也可写入",
    )
    occurred_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        comment="事情实际发生时间点，UTC naive 存储",
    )
    occurred_on: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        comment="用户本地日历日，由服务端按 occurred_at 与时区计算",
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        comment="简短、人类可读的事实标题",
    )
    category: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="可选的种类内分类，如 零食、有氧",
    )
    primary_value: Mapped[Decimal | None] = mapped_column(
        Numeric(20, 6, asdecimal=True),
        nullable=True,
        comment="主数值，DECIMAL(20,6)，不用浮点",
    )
    primary_unit: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="主数值单位代码，与 primary_value 成对",
    )
    data: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="不适合筛选取值的扩展明细，JSON 对象",
    )
    source_message_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "chat_messages.id",
            ondelete="SET NULL",
            name="fk_records_source_message_id_chat_messages",
        ),
        nullable=True,
        comment="来源聊天消息；AI 写入必须非空，用户编辑/作废不改变来源",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        comment="active 或 voided",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="每次成功修改或作废加一，用于乐观并发保护",
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="作废时间；active 为 NULL，voided 必须为作废时间",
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
        comment="最近修改时间，UTC naive 存储",
    )


class RecordMetric(Base):
    """Extra numeric detail for a record. Never stores the primary value."""

    __tablename__ = "record_metrics"
    __table_args__ = (
        CheckConstraint("metric_key <> ''", name="ck_record_metrics_key_nonempty"),
    )

    record_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "records.id",
            ondelete="CASCADE",
            name="fk_record_metrics_record_id_records",
        ),
        primary_key=True,
        comment="所属记录",
    )
    metric_key: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        comment="稳定机器键，如 distance_km、calories；正则校验在服务层",
    )
    numeric_value: Mapped[Decimal] = mapped_column(
        Numeric(20, 6, asdecimal=True),
        nullable=False,
        comment="指标数值，DECIMAL(20,6)",
    )
    unit: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="指标单位代码",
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
        comment="最近修改时间，UTC naive 存储",
    )
