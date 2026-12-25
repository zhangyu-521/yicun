from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.schemas.goals import GoalCardGoalView
from app.schemas.records import (
    DATE_PATTERN,
    KIND_CODE_PATTERN,
    METRIC_KEY_PATTERN,
    UNIT_CODE_PATTERN,
    canonical_decimal_str,
    parse_decimal_string,
)

ISO_Z_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"
)
MONTH_PATTERN = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")

BLOCK_TYPES: tuple[str, ...] = (
    "record_card",
    "stat_card",
    "chart",
    "calendar",
    "confirm",
    "reminder_card",
    "suggestion_chips",
    "goal_card",
)
BLOCK_SCHEMA_VERSION = 1
MAX_BLOCKS_PER_REPLY = 8
MAX_BLOCK_PROPS_BYTES = 16 * 1024
RECORD_CARD_CONTENT_MAX_LENGTH = 2000

RECORD_CARD_ACTIONS = ("edit_record", "void_record")
REMINDER_CARD_ACTIONS = ("edit_notification", "cancel_notification")


def _iso_z(value: Any) -> str:
    if not isinstance(value, str) or not ISO_Z_PATTERN.fullmatch(value):
        raise ValueError("必须是带毫秒的 UTC ISO 时间字符串（以 Z 结尾）")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        raise ValueError("UTC ISO 时间无效") from None
    return value


def _date_text(value: Any) -> str:
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
        raise ValueError("日期必须是 YYYY-MM-DD 字符串")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValueError("日期无效") from None
    return value


def _decimal_text(value: Any) -> str:
    parsed = parse_decimal_string(value, field="value")
    return canonical_decimal_str(parsed) or "0"


def _strip_text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("必须是字符串")
    return value.strip()


class BlockPropsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BlockAction(BlockPropsModel):
    name: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    label: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    style: Literal["default", "primary", "danger"] = "default"


class PrimaryValueProps(BlockPropsModel):
    value: str
    unit: Annotated[str, StringConstraints(pattern=UNIT_CODE_PATTERN)]
    display: Annotated[str, StringConstraints(min_length=1, max_length=200)]

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, value: Any) -> str:
        return _decimal_text(value)


class MetricValueProps(BlockPropsModel):
    key: Annotated[str, StringConstraints(pattern=METRIC_KEY_PATTERN)]
    label: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    value: str
    unit: Annotated[str, StringConstraints(pattern=UNIT_CODE_PATTERN)]
    display: Annotated[str, StringConstraints(min_length=1, max_length=200)]

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, value: Any) -> str:
        return _decimal_text(value)


class PeriodProps(BlockPropsModel):
    from_: Annotated[str, Field(alias="from")]
    to: str
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=64)]

    @field_validator("from_", "to", mode="before")
    @classmethod
    def _validate_dates(cls, value: Any) -> str:
        return _date_text(value)

    @model_validator(mode="after")
    def _check_order(self) -> PeriodProps:
        if self.from_ > self.to:
            raise ValueError("统计范围开始日期不能晚于结束日期")
        return self

    def to_dict(self) -> dict[str, str]:
        return {"from": self.from_, "to": self.to, "timezone": self.timezone}


class RecordCardProps(BlockPropsModel):
    id: Annotated[str, StringConstraints(min_length=1, max_length=36)]
    recordId: Annotated[str, StringConstraints(min_length=1, max_length=36)]
    kind: Annotated[str, StringConstraints(pattern=KIND_CODE_PATTERN)]
    kindName: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    tags: list[Annotated[str, StringConstraints(min_length=1, max_length=64)]] = Field(default_factory=list, max_length=12)
    occurredOn: str
    category: Annotated[str, StringConstraints(max_length=64)] | None = None
    primary: PrimaryValueProps | None = None
    metrics: list[MetricValueProps] = Field(default_factory=list, max_length=24)
    # Read-only work-log lines derived exclusively from record.data["tasks"].
    tasks: list[Annotated[str, StringConstraints(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=20
    )
    # Read-only plain text derived exclusively from record.data["content"] for
    # kind == "reflection".  Always "" for every other kind; other data keys
    # never enter the card.
    content: Annotated[
        str, StringConstraints(max_length=RECORD_CARD_CONTENT_MAX_LENGTH)
    ] = ""
    status: Literal["active", "voided"]
    version: Annotated[int, Field(strict=True, ge=1)]
    updatedAt: str
    actions: list[BlockAction] = Field(default_factory=list, max_length=4)

    @field_validator("occurredOn", mode="before")
    @classmethod
    def _validate_occurred_on(cls, value: Any) -> str:
        return _date_text(value)

    @field_validator("updatedAt", mode="before")
    @classmethod
    def _validate_updated_at(cls, value: Any) -> str:
        return _iso_z(value)

    @model_validator(mode="after")
    def _validate_consistency(self) -> RecordCardProps:
        if self.id != self.recordId:
            raise ValueError("id 与 recordId 必须一致")
        seen: set[str] = set()
        for metric in self.metrics:
            if metric.key in seen:
                raise ValueError("metrics 中不能出现重复的 key")
            seen.add(metric.key)
        names = [action.name for action in self.actions]
        if any(name not in RECORD_CARD_ACTIONS for name in names):
            raise ValueError("record_card 包含未注册的动作")
        if len(names) != len(set(names)):
            raise ValueError("record_card 动作不能重复")
        if self.status == "voided" and names:
            raise ValueError("已撤销的记录不能提供可点击动作")
        if self.status == "active" and set(names) != set(RECORD_CARD_ACTIONS):
            raise ValueError("active 记录卡的动作必须是修改与撤销")
        return self

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(by_alias=True)
        if data.get("primary") is not None:
            data["primary"] = self.primary.model_dump() if self.primary else None
        data["metrics"] = [metric.model_dump() for metric in self.metrics]
        data["tasks"] = list(self.tasks)
        data["content"] = self.content
        data["actions"] = [action.model_dump() for action in self.actions]
        return data


class StatCardProps(BlockPropsModel):
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    value: str | None
    displayValue: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    unit: Annotated[str, StringConstraints(pattern=UNIT_CODE_PATTERN)] | None = None
    unitLabel: Annotated[str, StringConstraints(max_length=40)] | None = None
    metric: Annotated[str, StringConstraints(pattern=rf"^(?:primary|{METRIC_KEY_PATTERN[1:-1]})$")]
    metricLabel: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    aggregation: Literal["sum", "average", "count", "min", "max"]
    countDistinct: Literal["day"] | None = None
    period: PeriodProps
    generatedAt: str
    subtitle: Annotated[str, StringConstraints(max_length=200)] | None = None
    recordCount: Annotated[int, Field(strict=True, ge=0)]
    activeDays: Annotated[int, Field(strict=True, ge=0)] = 0
    empty: bool
    message: Annotated[str, StringConstraints(max_length=200)] | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, value: Any) -> str | None:
        if value is None:
            return None
        return _decimal_text(value)

    @field_validator("generatedAt", mode="before")
    @classmethod
    def _validate_generated_at(cls, value: Any) -> str:
        return _iso_z(value)

    @model_validator(mode="after")
    def _validate_empty(self) -> StatCardProps:
        if self.empty:
            if self.value is not None or self.recordCount != 0 or self.activeDays != 0:
                raise ValueError("空统计结果不能包含数值或记录数")
            if not self.message:
                raise ValueError("空统计结果必须说明原因")
        else:
            if self.value is None:
                raise ValueError("非空统计结果必须包含 value")
            if self.recordCount < 1:
                raise ValueError("非空统计结果的 recordCount 必须大于 0")
        return self

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(by_alias=True)
        data["period"] = self.period.to_dict()
        return data


class ChartPoint(BlockPropsModel):
    label: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    value: str
    displayValue: Annotated[str, StringConstraints(min_length=1, max_length=200)]

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, value: Any) -> str:
        return _decimal_text(value)


class ChartSeries(BlockPropsModel):
    name: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    unit: Annotated[str, StringConstraints(pattern=UNIT_CODE_PATTERN)] | None = None
    data: list[ChartPoint] = Field(default_factory=list, max_length=62)


class ChartProps(BlockPropsModel):
    chartType: Literal["bar", "line", "pie"]
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    labels: list[Annotated[str, StringConstraints(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=62)
    series: list[ChartSeries] = Field(default_factory=list, max_length=8)
    unit: Annotated[str, StringConstraints(pattern=UNIT_CODE_PATTERN)] | None = None
    unitLabel: Annotated[str, StringConstraints(max_length=40)] | None = None
    metric: Annotated[str, StringConstraints(pattern=rf"^(?:primary|{METRIC_KEY_PATTERN[1:-1]})$")]
    metricLabel: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    aggregation: Literal["sum", "average", "count", "min", "max"]
    period: PeriodProps
    generatedAt: str
    total: str | None = None
    empty: bool
    message: Annotated[str, StringConstraints(max_length=200)] | None = None
    recordCount: Annotated[int, Field(strict=True, ge=0)]

    @field_validator("generatedAt", mode="before")
    @classmethod
    def _validate_generated_at(cls, value: Any) -> str:
        return _iso_z(value)

    @field_validator("total", mode="before")
    @classmethod
    def _validate_total(cls, value: Any) -> str | None:
        if value is None:
            return None
        return _decimal_text(value)

    @model_validator(mode="after")
    def _validate_shape(self) -> ChartProps:
        if self.empty:
            if self.recordCount != 0 or self.total is not None:
                raise ValueError("空图表不能包含记录数或合计")
            if any(series.data for series in self.series):
                raise ValueError("空图表不能包含数据点")
            if not self.message:
                raise ValueError("空图表必须说明原因")
        else:
            if self.recordCount < 1 or self.total is None:
                raise ValueError("非空图表必须包含 recordCount 与 total")
            if not self.series or not any(series.data for series in self.series):
                raise ValueError("非空图表必须包含数据点")
        for series in self.series:
            if len(series.data) > 62:
                raise ValueError("单个系列数据点过多")
        return self

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(by_alias=True, exclude={"series"})
        data["series"] = [
            {
                "name": series.name,
                "unit": series.unit,
                "data": [point.model_dump(by_alias=True) for point in series.data],
            }
            for series in self.series
        ]
        data["period"] = self.period.to_dict()
        return data


class CalendarDayProps(BlockPropsModel):
    date: str
    value: str
    display: Annotated[str, StringConstraints(min_length=1, max_length=160)]
    level: Annotated[int, Field(strict=True, ge=1, le=4)]

    @field_validator("date", mode="before")
    @classmethod
    def _validate_date(cls, value: Any) -> str:
        return _date_text(value)

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, value: Any) -> str:
        return _decimal_text(value)


class CalendarLegendItem(BlockPropsModel):
    level: Annotated[int, Field(strict=True, ge=0, le=4)]
    label: Annotated[str, StringConstraints(min_length=1, max_length=40)]


class CalendarProps(BlockPropsModel):
    month: Annotated[str, StringConstraints(pattern=r"^\d{4}-(?:0[1-9]|1[0-2])$")]
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    metric: Annotated[str, StringConstraints(pattern=rf"^(?:primary|{METRIC_KEY_PATTERN[1:-1]})$")]
    metricLabel: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    unit: Annotated[str, StringConstraints(pattern=UNIT_CODE_PATTERN)] | None = None
    unitLabel: Annotated[str, StringConstraints(max_length=40)] | None = None
    aggregation: Literal["sum", "average", "count", "min", "max"]
    days: list[CalendarDayProps] = Field(default_factory=list, max_length=31)
    legend: list[CalendarLegendItem] = Field(default_factory=list, max_length=5)
    generatedAt: str
    empty: bool
    message: Annotated[str, StringConstraints(max_length=200)] | None = None
    recordCount: Annotated[int, Field(strict=True, ge=0)]

    @field_validator("generatedAt", mode="before")
    @classmethod
    def _validate_generated_at(cls, value: Any) -> str:
        return _iso_z(value)

    @model_validator(mode="after")
    def _validate_shape(self) -> CalendarProps:
        if self.empty:
            if self.days or self.recordCount != 0:
                raise ValueError("空日历不能包含日期数据")
            if not self.message:
                raise ValueError("空日历必须说明原因")
        else:
            if not self.days or self.recordCount < 1:
                raise ValueError("非空日历必须包含日期数据与记录数")
        if len({day.date for day in self.days}) != len(self.days):
            raise ValueError("日历日期不能重复")
        if any(not day.date.startswith(self.month) for day in self.days):
            raise ValueError("日历日期必须属于 month")
        return self

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(by_alias=True, exclude={"days", "legend"})
        data["days"] = [day.model_dump(by_alias=True) for day in self.days]
        data["legend"] = [item.model_dump(by_alias=True) for item in self.legend]
        return data


class ConfirmProps(BlockPropsModel):
    confirmId: Annotated[str, StringConstraints(min_length=1, max_length=36)]
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    summary: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    confirmLabel: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    cancelLabel: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    expiresAt: str
    status: Literal["pending", "confirmed", "cancelled", "expired", "executed"]

    @field_validator("expiresAt", mode="before")
    @classmethod
    def _validate_expires_at(cls, value: Any) -> str:
        return _iso_z(value)


class ReminderCardProps(BlockPropsModel):
    notificationId: Annotated[str, StringConstraints(min_length=1, max_length=36)]
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    body: Annotated[str, StringConstraints(max_length=2000)] = ""
    deliverAt: str
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    displayTime: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    status: Literal["scheduled", "sent", "read", "cancelled", "failed"]
    version: Annotated[int, Field(strict=True, ge=1)] = 1
    actions: list[BlockAction] = Field(default_factory=list, max_length=4)

    @field_validator("deliverAt", mode="before")
    @classmethod
    def _validate_deliver_at(cls, value: Any) -> str:
        return _iso_z(value)

    @model_validator(mode="after")
    def _validate_actions(self) -> ReminderCardProps:
        names = [action.name for action in self.actions]
        if any(name not in REMINDER_CARD_ACTIONS for name in names):
            raise ValueError("reminder_card 包含未注册的动作")
        if len(names) != len(set(names)):
            raise ValueError("reminder_card 动作不能重复")
        if self.status != "scheduled" and names:
            raise ValueError("非 scheduled 的提醒不能提供可点击动作")
        if self.status == "scheduled" and set(names) != set(REMINDER_CARD_ACTIONS):
            raise ValueError("scheduled 提醒必须提供修改与取消动作")
        return self

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(by_alias=True, exclude={"actions"})
        data["actions"] = [action.model_dump() for action in self.actions]
        return data


class SuggestionItem(BlockPropsModel):
    label: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    prompt: Annotated[str, StringConstraints(min_length=1, max_length=100)]


class SuggestionChipsProps(BlockPropsModel):
    suggestions: list[SuggestionItem] = Field(min_length=1, max_length=4)


class GoalCardProps(BlockPropsModel):
    """Paper goal card: the goal's title/type/status/progress/target date.

    ``goal`` is a GoalView subset (description and milestones omitted) so the
    props stay well below the 16KB block limit even for the largest goal.
    """

    goal: GoalCardGoalView


BLOCK_MODELS: dict[str, type[BlockPropsModel]] = {
    "record_card": RecordCardProps,
    "stat_card": StatCardProps,
    "chart": ChartProps,
    "calendar": CalendarProps,
    "confirm": ConfirmProps,
    "reminder_card": ReminderCardProps,
    "suggestion_chips": SuggestionChipsProps,
    "goal_card": GoalCardProps,
}
