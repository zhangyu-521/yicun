from datetime import UTC, date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base

# MySQL DATETIME defaults to whole-second precision; keep milliseconds so the
# client's ISO 8601 millisecond timestamps survive a round trip. Values are
# always stored as UTC naive datetimes.
UTC_DATETIME = DateTime(timezone=True).with_variant(
    mysql.DATETIME(fsp=3), "mysql"
)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Goal(Base):
    __tablename__ = "goals"
    __table_args__ = (Index("ix_goals_user_id", "user_id"),)

    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_goals_user_id_users",
        ),
        primary_key=True,
        comment="所属用户 ID，对应 users.id，用户删除时级联删除",
    )
    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        comment="客户端生成的目标 ID，同一用户内唯一，不含首尾空格",
    )
    title: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
        comment="目标标题，去除首尾空格后 1～500 字符",
    )
    why: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="目标动机说明，去除首尾空格，可为空字符串",
    )
    target_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        comment="期望完成日期，可为空",
    )
    progress: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="用户手动维护的进度百分比 0～100",
    )
    next_action: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="",
        comment="当前下一步行动，空白保存为空字符串，最长 100 字符",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        comment="客户端给出的创建时间，UTC naive 存储",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="服务端最近写入时间，UTC naive 存储",
    )


class Action(Base):
    __tablename__ = "actions"
    __table_args__ = (
        Index("ix_actions_user_date", "user_id", "date"),
        Index("ix_actions_user_goal_id", "user_id", "goal_id"),
        UniqueConstraint(
            "user_id",
            "daily_focus_date",
            name="uq_actions_user_daily_focus_date",
        ),
    )

    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_actions_user_id_users",
        ),
        primary_key=True,
        comment="所属用户 ID，对应 users.id，用户删除时级联删除",
    )
    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        comment="客户端生成的行动 ID，同一用户内唯一，不含首尾空格",
    )
    title: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
        comment="行动标题，去除首尾空格后 1～500 字符",
    )
    date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        comment="行动所属的本地日历日",
    )
    goal_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="关联的当前目标 ID；普通待办或关联目标已删除时为 NULL",
    )
    completed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="行动是否已完成",
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        UTC_DATETIME,
        nullable=True,
        comment="完成时间，UTC naive 存储；未完成时强制为 NULL",
    )
    is_daily_focus: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="是否为行动日期当天的今日关键进展",
    )
    daily_focus_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        comment="唯一性守卫：仅当 is_daily_focus=true 时等于 date，否则为 NULL，由服务层同步维护",
    )
    from_goal_next_action: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="是否来源于目标下一步行动，原样保留",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        comment="客户端给出的创建时间，UTC naive 存储",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="服务端最近写入时间，UTC naive 存储",
    )


class Reflection(Base):
    __tablename__ = "reflections"

    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_reflections_user_id_users",
        ),
        primary_key=True,
        comment="所属用户 ID，对应 users.id，用户删除时级联删除",
    )
    date: Mapped[date] = mapped_column(
        Date,
        primary_key=True,
        comment="复盘所属的本地日历日，同一用户每天最多一份",
    )
    win: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="用户保存的肯定内容，保留原文，可为空字符串",
    )
    lesson: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="用户保存的新发现，保留原文，可为空字符串",
    )
    next_step: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="用户保存的明日最小一步，保留原文，可为空字符串",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="服务端最近保存时间，UTC naive 存储",
    )


class AppStateRevision(Base):
    __tablename__ = "app_state_revisions"

    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_app_state_revisions_user_id_users",
        ),
        primary_key=True,
        comment="所属用户 ID，对应 users.id，用户删除时级联删除",
    )
    revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="已保存工作区快照的版本号；没有记录等价于 0",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="最近一次成功保存时间，UTC naive 存储",
    )
