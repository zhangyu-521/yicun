"""Create users and addresses.

Revision ID: 20261221_0001
Revises:
Create Date: 2026-12-21
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261221_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=64), nullable=False, comment="用户 UUID 主键，同时作为 JWT 的 sub"),
        sa.Column("username", sa.String(length=32), nullable=False, comment="登录用户名，小写存储，全局唯一"),
        sa.Column("password_hash", sa.String(length=512), nullable=False, comment="PBKDF2-SHA256 密码哈希，不保存明文密码"),
        sa.Column("display_name", sa.String(length=50), nullable=False, comment="用户显示名称"),
        sa.Column("is_active", sa.Boolean(), nullable=False, comment="账号是否启用：1 启用，0 禁用"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, comment="用户创建时间，UTC 存储"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, comment="用户最近修改时间，UTC 存储"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_users_username", "users", ["username"], unique=True)

    op.create_table(
        "addresses",
        sa.Column("id", sa.String(length=36), nullable=False, comment="地址 UUID 主键"),
        sa.Column("user_id", sa.String(length=64), nullable=False, comment="所属用户 ID，对应 users.id"),
        sa.Column("kind", sa.String(length=20), nullable=False, comment="地址类型：hotel 住宿、company 公司、other 其他"),
        sa.Column("name", sa.String(length=50), nullable=False, comment="联系人或地址名称"),
        sa.Column("phone", sa.String(length=24), nullable=False, comment="联系电话"),
        sa.Column("address", sa.String(length=500), nullable=False, comment="详细地址"),
        sa.Column("note", sa.String(length=200), nullable=False, comment="备注，未填写时为空字符串"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, comment="地址创建时间，UTC 存储"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, comment="地址最近修改时间，UTC 存储"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_addresses_user_id", "addresses", ["user_id"], unique=False)
    op.create_index("ix_addresses_user_created_at", "addresses", ["user_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_addresses_user_created_at", table_name="addresses")
    op.drop_index("ix_addresses_user_id", table_name="addresses")
    op.drop_table("addresses")
    op.drop_index("ix_users_username", table_name="users")
    op.drop_table("users")
