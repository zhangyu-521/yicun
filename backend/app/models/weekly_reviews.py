from datetime import date, datetime

from sqlalchemy import Date, ForeignKey, String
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
