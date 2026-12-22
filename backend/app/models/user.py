from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: str(uuid4()),
        comment="用户 UUID 主键，同时作为 JWT 的 sub",
    )
    username: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        unique=True,
        index=True,
        comment="登录用户名，小写存储，全局唯一",
    )
    password_hash: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        comment="PBKDF2-SHA256 密码哈希，不保存明文密码",
    )
    display_name: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="用户显示名称",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        comment="账号是否启用：1 启用，0 禁用",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        comment="用户创建时间，UTC 存储",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        comment="用户最近修改时间，UTC 存储",
    )
