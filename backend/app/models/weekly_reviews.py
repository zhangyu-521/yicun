from datetime import date, datetime

from sqlalchemy import Date, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UTC_DATETIME, utc_now


class WeeklyReviewSeen(Base):
    """First time a user opened a given completed-week review.

    Weekly review numbers are always derived from ``records`` at read time; only
    the read marker is persisted. The composite primary key is
    ``(user_id, week_start)`` and already covers per-user lookups.
    """

    __tablename__ = "weekly_review_seen"

    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_weekly_review_seen_user_id_users",
        ),
        primary_key=True,
        comment="所属用户，只来自当前登录态",
    )
    week_start: Mapped[date] = mapped_column(
        Date,
        primary_key=True,
        comment="该周周一（用户本地日历日）",
    )
    seen_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        comment="首次标记已读时间，UTC naive 存储",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="创建时间，UTC naive 存储",
    )


class WeeklyReviewCommentary(Base):
    """Cached LLM commentary for one user's completed-week review.

    The row is keyed by ``(user_id, week_start)`` and is valid only while
    ``fingerprint`` matches the SHA-256 of the current deterministic review
    input. A changed week invalidates the old text through that fingerprint;
    the row itself is never part of the review statistics. Local-rule or
    fallback commentary is never persisted here.
    """

    __tablename__ = "weekly_review_commentaries"

    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_weekly_review_commentaries_user_id_users",
        ),
        primary_key=True,
        comment="所属用户，只来自当前登录态",
    )
    week_start: Mapped[date] = mapped_column(
        Date,
        primary_key=True,
        comment="该周周一（用户本地日历日）",
    )
    text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="点评正文，纯文本，最多 600 字",
    )
    fingerprint: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="周报输入数据的 SHA-256 指纹",
    )
    model: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="实际生成该点评的模型/来源标识",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        comment="首次生成时间，UTC naive 存储",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC_DATETIME,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        comment="最近生成时间，UTC naive 存储",
    )
