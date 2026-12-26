"""Create weekly_review_commentaries table for cached weekly review commentary.

Revision ID: 20261226_0007
Revises: 20261225_0006
Create Date: 2026-12-26

Only adds the new ``weekly_review_commentaries`` table. Weekly review numbers
stay derived from ``records``; the commentary row is a read-through cache keyed
by ``(user_id, week_start)`` and validated by the review input fingerprint.
No existing table (including the legacy ``goals`` table) is altered or dropped.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision: str = "20261226_0007"
down_revision: str | Sequence[str] | None = "20261225_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Preserve millisecond precision on MySQL; values are stored as UTC naive.
UTC_DATETIME = sa.DateTime(timezone=True).with_variant(
    mysql.DATETIME(fsp=3), "mysql"
)


def upgrade() -> None:
    op.create_table(
        "weekly_review_commentaries",
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户，只来自当前登录态"),
        sa.Column("week_start", sa.Date(), nullable=False, comment="该周周一（用户本地日历日）"),
        sa.Column("text", sa.Text(), nullable=False, comment="点评正文，纯文本，最多 600 字"),
        sa.Column("fingerprint", sa.String(length=64), nullable=False, comment="周报输入数据的 SHA-256 指纹"),
        sa.Column("model", sa.String(length=128), nullable=False, comment="实际生成该点评的模型/来源标识"),
        sa.Column("created_at", UTC_DATETIME, nullable=False, comment="首次生成时间，UTC naive 存储"),
        sa.Column("updated_at", UTC_DATETIME, nullable=False, comment="最近生成时间，UTC naive 存储"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_weekly_review_commentaries_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "week_start"),
    )


def downgrade() -> None:
    op.drop_table("weekly_review_commentaries")
