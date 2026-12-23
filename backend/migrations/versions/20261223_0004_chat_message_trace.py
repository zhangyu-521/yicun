"""Add nullable processing trace JSON to chat messages.

Revision ID: 20261223_0004
Revises: 20261222_0003
Create Date: 2026-12-23

Only adds one nullable column to ``chat_messages`` so existing rows remain
readable with ``trace = NULL`` (serialized as an empty array). No table is
dropped or rebuilt.
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261223_0004"
down_revision: str | Sequence[str] | None = "20261222_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column(
            "trace",
            sa.JSON(),
            nullable=True,
            comment="助手回复的简短服务端处理步骤；旧数据为 NULL，仅助手消息写入",
        ),
    )


def downgrade() -> None:
    op.drop_column("chat_messages", "trace")
