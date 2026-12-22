from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Address(Base):
    __tablename__ = "addresses"
    __table_args__ = (
        Index("ix_addresses_user_created_at", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
        comment="地址 UUID 主键",
    )
    user_id: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True, comment="所属用户 ID，对应 users.id"
    )
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="地址类型：hotel 住宿、company 公司、other 其他"
    )
    name: Mapped[str] = mapped_column(
        String(50), nullable=False, comment="联系人或地址名称"
    )
    phone: Mapped[str] = mapped_column(
        String(24), nullable=False, comment="联系电话"
    )
    address: Mapped[str] = mapped_column(
        String(500), nullable=False, comment="详细地址"
    )
    note: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", comment="备注，未填写时为空字符串"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        comment="地址创建时间，UTC 存储",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        comment="地址最近修改时间，UTC 存储",
    )
