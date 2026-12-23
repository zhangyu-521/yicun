from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

from app.schemas.records import (
    DATE_PATTERN,
    KIND_CODE_PATTERN,
    canonical_decimal_str,
    parse_decimal_string,
)

STATS_METRIC_PATTERN = r"^(?:primary|[a-z][a-z0-9_]{0,63})$"

Aggregation = Literal["sum", "average", "count", "min", "max"]
GroupBy = Literal["none", "day", "week", "month"]


def _input_date(value: Any, *, field: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, str):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 字符串")
    if not DATE_PATTERN.fullmatch(value):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 字符串")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field} 不是有效日期") from None


class StatsQuery(BaseModel):
    """Strict model/tool query parameters. Raw SQL, columns and functions are rejected."""

    model_config = ConfigDict(
        extra="forbid",
        alias_generator=to_camel,
        populate_by_name=True,
    )

    kind: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, pattern=KIND_CODE_PATTERN),
    ] = None
    category: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, max_length=64),
    ] = None
    metric: Annotated[
        str,
        StringConstraints(strip_whitespace=True, pattern=STATS_METRIC_PATTERN),
    ] = "primary"
    aggregation: Aggregation
    occurred_on_from: date
    occurred_on_to: date
    group_by: GroupBy = "none"
    count_distinct: Literal["day"] | None = None

    @field_validator("occurred_on_from", "occurred_on_to", mode="before")
    @classmethod
    def _validate_dates(cls, value: Any, info: Any) -> date:
        return _input_date(value, field=info.field_name)

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("category 必须是字符串")
        text = value.strip()
        if not text:
            return None
        if len(text) > 64:
            raise ValueError("category 最长 64 字符")
        return text

    @model_validator(mode="after")
    def _validate_query(self) -> StatsQuery:
        if self.occurred_on_from > self.occurred_on_to:
            raise ValueError("occurredOnFrom 不能晚于 occurredOnTo")
        if self.count_distinct is not None and self.aggregation != "count":
            raise ValueError("countDistinct 只能与 aggregation=count 一起使用")
        return self


class StatsRange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from")
    to: str


class StatsBucket(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    key: str
    label: str
    from_: str = Field(alias="from")
    to: str
    value: str | None
    displayValue: str
    recordCount: int
    activeDays: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "from": self.from_,
            "to": self.to,
            "value": self.value,
            "displayValue": self.displayValue,
            "recordCount": self.recordCount,
            "activeDays": self.activeDays,
        }


class StatsFilters(BaseModel):
    kind: str | None = None
    category: str | None = None


class StatsResult(BaseModel):
    """Trusted, server-computed statistics snapshot."""

    model_config = ConfigDict(populate_by_name=True)

    metric: str
    metricLabel: str
    kindName: str | None = None
    aggregation: Aggregation
    countDistinct: Literal["day"] | None = None
    groupBy: GroupBy
    filters: StatsFilters
    value: str | None
    displayValue: str
    unit: str | None
    unitLabel: str | None
    recordCount: int
    activeDays: int
    empty: bool
    message: str | None = None
    timezone: str
    range: StatsRange
    generatedAt: str
    defaultChart: Literal["bar", "line", "pie"] = "bar"
    buckets: list[StatsBucket] = Field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "metricLabel": self.metricLabel,
            "kindName": self.kindName,
            "aggregation": self.aggregation,
            "countDistinct": self.countDistinct,
            "groupBy": self.groupBy,
            "filters": self.filters.model_dump(),
            "value": self.value,
            "displayValue": self.displayValue,
            "unit": self.unit,
            "unitLabel": self.unitLabel,
            "recordCount": self.recordCount,
            "activeDays": self.activeDays,
            "empty": self.empty,
            "message": self.message,
            "timezone": self.timezone,
            "range": {"from": self.range.from_, "to": self.range.to},
            "generatedAt": self.generatedAt,
            "defaultChart": self.defaultChart,
            "buckets": [bucket.to_dict() for bucket in self.buckets],
        }
