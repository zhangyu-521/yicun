"""Create goals, actions, reflections and app state revisions.

Revision ID: 20261221_0002
Revises: 20261221_0001
Create Date: 2026-12-21
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision: str = "20261221_0002"
down_revision: str | Sequence[str] | None = "20261221_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Preserve the millisecond part of client ISO timestamps on MySQL as well.
UTC_DATETIME = sa.DateTime(timezone=True).with_variant(
    mysql.DATETIME(fsp=3), "mysql"
)


def upgrade() -> None:
    op.create_table(
        "goals",
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户 ID，对应 users.id，用户删除时级联删除"),
        sa.Column("id", sa.String(length=64), nullable=False, comment="客户端生成的目标 ID，同一用户内唯一，不含首尾空格"),
        sa.Column("title", sa.String(length=500), nullable=False, comment="目标标题，去除首尾空格后 1～500 字符"),
        sa.Column("why", sa.Text(), nullable=False, comment="目标动机说明，去除首尾空格，可为空字符串"),
        sa.Column("target_date", sa.Date(), nullable=True, comment="期望完成日期，可为空"),
        sa.Column("progress", sa.Integer(), nullable=False, comment="用户手动维护的进度百分比 0～100"),
        sa.Column("next_action", sa.String(length=100), nullable=False, comment="当前下一步行动，空白保存为空字符串，最长 100 字符"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="客户端给出的创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="服务端最近写入时间，UTC naive 存储"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_goals_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "id"),
    )
    op.create_index("ix_goals_user_id", "goals", ["user_id"], unique=False)

    op.create_table(
        "actions",
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户 ID，对应 users.id，用户删除时级联删除"),
        sa.Column("id", sa.String(length=64), nullable=False, comment="客户端生成的行动 ID，同一用户内唯一，不含首尾空格"),
        sa.Column("title", sa.String(length=500), nullable=False, comment="行动标题，去除首尾空格后 1～500 字符"),
        sa.Column("date", sa.Date(), nullable=False, comment="行动所属的本地日历日"),
        sa.Column("goal_id", sa.String(length=64), nullable=True, comment="关联的当前目标 ID；普通待办或关联目标已删除时为 NULL"),
        sa.Column("completed", sa.Boolean(), nullable=False, comment="行动是否已完成"),
        sa.Column("completed_at", UTC_DATETIME, nullable=True, comment="完成时间，UTC naive 存储；未完成时强制为 NULL"),
        sa.Column("is_daily_focus", sa.Boolean(), nullable=False, comment="是否为行动日期当天的今日关键进展"),
        sa.Column("daily_focus_date", sa.Date(), nullable=True, comment="唯一性守卫：仅当 is_daily_focus=true 时等于 date，否则为 NULL，由服务层同步维护"),
        sa.Column("from_goal_next_action", sa.Boolean(), nullable=False, comment="是否来源于目标下一步行动，原样保留"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="客户端给出的创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="服务端最近写入时间，UTC naive 存储"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_actions_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "id"),
        sa.UniqueConstraint("user_id", "daily_focus_date", name="uq_actions_user_daily_focus_date"),
    )
    op.create_index("ix_actions_user_date", "actions", ["user_id", "date"], unique=False)
    op.create_index("ix_actions_user_goal_id", "actions", ["user_id", "goal_id"], unique=False)

    op.create_table(
        "reflections",
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户 ID，对应 users.id，用户删除时级联删除"),
        sa.Column("date", sa.Date(), nullable=False, comment="复盘所属的本地日历日，同一用户每天最多一份"),
        sa.Column("win", sa.Text(), nullable=False, comment="用户保存的肯定内容，保留原文，可为空字符串"),
        sa.Column("lesson", sa.Text(), nullable=False, comment="用户保存的新发现，保留原文，可为空字符串"),
        sa.Column("next_step", sa.Text(), nullable=False, comment="用户保存的明日最小一步，保留原文，可为空字符串"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="服务端最近保存时间，UTC naive 存储"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_reflections_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "date"),
    )

    op.create_table(
        "app_state_revisions",
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户 ID，对应 users.id，用户删除时级联删除"),
        sa.Column("revision", sa.Integer(), nullable=False, comment="已保存工作区快照的版本号；没有记录等价于 0"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近一次成功保存时间，UTC naive 存储"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_app_state_revisions_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("app_state_revisions")
    op.drop_table("reflections")
    op.drop_index("ix_actions_user_goal_id", table_name="actions")
    op.drop_index("ix_actions_user_date", table_name="actions")
    op.drop_table("actions")
    op.drop_index("ix_goals_user_id", table_name="goals")
    op.drop_table("goals")
