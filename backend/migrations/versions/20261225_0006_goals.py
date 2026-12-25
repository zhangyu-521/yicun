"""Create user_goals table for the generic goal system v1.

Revision ID: 20261225_0006
Revises: 20261224_0005
Create Date: 2026-12-25

Only adds the new ``user_goals`` table. The legacy business table ``goals`` is
left untouched (the new table is deliberately named ``user_goals`` to avoid
the historical name collision). Progress stays derived at read time from
``records``; no existing table is altered, dropped or rebuilt.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision: str = "20261225_0006"
down_revision: str | Sequence[str] | None = "20261224_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Preserve millisecond precision on MySQL; values are stored as UTC naive.
UTC_DATETIME = sa.DateTime(timezone=True).with_variant(
    mysql.DATETIME(fsp=3), "mysql"
)


def upgrade() -> None:
    op.create_table(
        "user_goals",
        sa.Column("id", sa.String(length=36), nullable=False, comment="服务端生成的 UUID"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户，只来自当前登录态"),
        sa.Column("title", sa.String(length=200), nullable=False, comment="目标标题"),
        sa.Column("description", sa.Text(), nullable=True, comment="可选描述/动机"),
        sa.Column("goal_type", sa.String(length=16), nullable=False, comment="metric / milestones / open"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="active / paused / achieved / abandoned"),
        sa.Column("start_on", sa.Date(), nullable=False, comment="开始日期（用户本地日历日）"),
        sa.Column("target_on", sa.Date(), nullable=True, comment="目标日期/截止日（用户本地日历日）"),
        sa.Column("recurrence", sa.String(length=16), nullable=False, comment="none / weekly / monthly；milestones 与 open 必须为 none"),
        sa.Column("metric_config", sa.JSON(), nullable=True, comment="仅 metric：{kind, aggregation, unit, comparator, target}"),
        sa.Column("milestones", sa.JSON(), nullable=True, comment="仅 milestones：[{id, title, done}]"),
        sa.Column("version", sa.Integer(), nullable=False, comment="乐观并发版本，每次成功修改加一"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近修改时间，UTC naive 存储"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_goals_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "goal_type IN ('metric', 'milestones', 'open')",
            name="ck_user_goals_goal_type",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'achieved', 'abandoned')",
            name="ck_user_goals_status",
        ),
        sa.CheckConstraint(
            "recurrence IN ('none', 'weekly', 'monthly')",
            name="ck_user_goals_recurrence",
        ),
        sa.CheckConstraint("version >= 1", name="ck_user_goals_version_positive"),
    )
    op.create_index("ix_user_goals_user_status", "user_goals", ["user_id", "status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_user_goals_user_status", table_name="user_goals")
    op.drop_table("user_goals")
