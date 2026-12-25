from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UTC_DATETIME, new_uuid, utc_now


class Goal(Base):
    """A user-defined goal. Progress is always derived, never stored here."""

    __tablename__ = "user_goals"
    __table_args__ = (
        Index("ix_user_goals_user_status", "user_id", "status"),
        CheckConstraint(
            "goal_type IN ('metric', 'milestones', 'open')",
            name="ck_user_goals_goal_type",
        ),
        CheckConstraint(
            "status IN ('active', 'paused', 'achieved', 'abandoned')",
            name="ck_user_goals_status",
        ),
        CheckConstraint(
            "recurrence IN ('none', 'weekly', 'monthly')",
            name="ck_user_goals_recurrence",
        ),
        CheckConstraint("version >= 1", name="ck_user_goals_version_positive"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=new_uuid,
        comment="服务端生成的 UUID",
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE", name="fk_user_goals_user_id_users"),
        nullable=False,
        comment="所属用户，只来自当前登录态",
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        comment="目标标题",
    )
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="可选描述/动机",
    )
    goal_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="metric / milestones / open",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="active",
        comment="active / paused / achieved / abandoned",
    )
    start_on: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        comment="开始日期（用户本地日历日）",
    )
    target_on: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        comment="目标日期/截止日（用户本地日历日）",
    )
    recurrence: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="none",
        comment="none / weekly / monthly；milestones 与 open 必须为 none",
    )
    metric_config: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="仅 metric：{kind, aggregation, unit, comparator, target}",
    )
    milestones: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="仅 milestones：[{id, title, done}]",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        comment="乐观并发版本，每次成功修改加一",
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
