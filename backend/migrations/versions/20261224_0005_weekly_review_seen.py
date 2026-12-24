"""Create weekly_review_seen table for in-app weekly review read markers.

Revision ID: 20261224_0005
Revises: 20261223_0004
Create Date: 2026-12-24

Only adds the new ``weekly_review_seen`` table. Weekly review numbers stay
derived from ``records``; no existing table is altered, dropped or rebuilt.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision: str = "20261224_0005"
down_revision: str | Sequence[str] | None = "20261223_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Preserve millisecond precision on MySQL; values are stored as UTC naive.
UTC_DATETIME = sa.DateTime(timezone=True).with_variant(
    mysql.DATETIME(fsp=3), "mysql"
)


def upgrade() -> None:
    op.create_table(
        "weekly_review_seen",
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户，只来自当前登录态"),
        sa.Column("week_start", sa.Date(), nullable=False, comment="该周周一（用户本地日历日）"),
        sa.Column("seen_at", UTC_DATETIME, nullable=False, comment="首次标记已读时间，UTC naive 存储"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="创建时间，UTC naive 存储"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_weekly_review_seen_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "week_start"),
    )


def downgrade() -> None:
    op.drop_table("weekly_review_seen")
