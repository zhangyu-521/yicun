from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DateTime
from sqlalchemy.dialects import mysql

# MySQL DATETIME defaults to whole-second precision; keep milliseconds so UTC
# timestamps survive a round trip. Values are always stored as UTC naive.
UTC_DATETIME = DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=3), "mysql")


def utc_now() -> datetime:
    """Return the current UTC time as a naive datetime (storage convention)."""
    return datetime.now(UTC).replace(tzinfo=None)


def new_uuid() -> str:
    return str(uuid4())
