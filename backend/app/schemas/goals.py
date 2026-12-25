"""Strict request/response models for the generic goal system.

All wire payloads are camelCase.  ``GoalView`` and its nested models are also
reused by the ``goal_card`` block schema so a card can never drift from the
REST representation.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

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

GOAL_TYPES: tuple[str, ...] = ("metric", "milestones", "open")
GOAL_STATUSES: tuple[str, ...] = ("active", "paused", "achieved", "abandoned")
GOAL_RECURRENCES: tuple[str, ...] = ("none", "weekly", "monthly")
GOAL_AGGREGATIONS: tuple[str, ...] = ("count", "sum", "average")
GOAL_COMPARATORS: tuple[str, ...] = ("gte", "lte")
GOAL_STATUS_FILTERS: tuple[str, ...] = ("all", *GOAL_STATUSES)

MAX_GOAL_TITLE_LENGTH = 200
MAX_GOAL_DESCRIPTION_LENGTH = 2000
MAX_GOAL_MILESTONES = 50
MAX_GOAL_MILESTONE_TITLE_LENGTH = 200
MAX_GOAL_UNIT_LENGTH = 32


class GoalInputModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        alias_generator=to_camel,
        populate_by_name=True,
        str_strip_whitespace=True,
    )


# ---------------------------------------------------------------------------
# Field validators shared by requests
# ---------------------------------------------------------------------------


def _date_value(value: Any, *, field: str) -> date:
    if isinstance(value, datetime):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 日期字符串")
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value.strip()):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 日期字符串")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"{field} 不是有效日期") from None


def _optional_date(value: Any, *, field: str) -> date | None:
    if value is None:
        return None
    return _date_value(value, field=field)


def _clean_description(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("description 必须是字符串")
    text = value.strip()
    if not text:
        return None
    if len(text) > MAX_GOAL_DESCRIPTION_LENGTH:
        raise ValueError(f"description 不能超过 {MAX_GOAL_DESCRIPTION_LENGTH} 个字符")
    return text


def _clean_milestone_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("milestones.id 必须是 UUID 字符串")
    text = value.strip()
    if not text:
        return None
    try:
        return str(UUID(text))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("milestones.id 必须是合法的 UUID") from None


def _clean_unit(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("metric.unit 必须是字符串")
    text = value.strip()
    if not text:
        raise ValueError("metric.unit 不能为空")
    if len(text) > MAX_GOAL_UNIT_LENGTH:
        raise ValueError(f"metric.unit 不能超过 {MAX_GOAL_UNIT_LENGTH} 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("metric.unit 不能包含控制字符")
    return text


def _check_unique_milestone_ids(items: list[GoalMilestone]) -> None:
    ids = [item.id for item in items if item.id is not None]
    if len(ids) != len(set(ids)):
        raise ValueError("milestones 中不能出现重复的 id")


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class GoalMetric(GoalInputModel):
    """Quantified metric config: only the kind's primary value is aggregated."""

    kind: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=64, pattern=KIND_CODE_PATTERN
        ),
    ] = Field(
        description=(
            "记录种类 code，如 exercise、expense、sleep。count 可用于任意合法 kind；"
            "sum/average 只统计主数值，要求该种类有主数值配置。"
        )
    )
    aggregation: Literal["count", "sum", "average"] = Field(
        description="count=记录数；sum=主数值求和；average=有主值记录的平均值。"
    )
    unit: Annotated[
        str, StringConstraints(min_length=1, max_length=MAX_GOAL_UNIT_LENGTH)
    ] = Field(description="展示单位，如 次、条、分钟、小时、元。")
    comparator: Literal["gte", "lte"] = Field(
        description="gte=至少达到 target；lte=不超过 target。"
    )
    target: str = Field(
        description='目标值，非负十进制字符串（不是数字），如 "3"、"2000"、"7.5"。'
    )

    @field_validator("unit", mode="before")
    @classmethod
    def _unit(cls, value: Any) -> str:
        return _clean_unit(value)

    @field_validator("target", mode="before")
    @classmethod
    def _target(cls, value: Any) -> str:
        parsed = parse_decimal_string(value, field="metric.target")
        if parsed < 0:
            raise ValueError("metric.target 不能为负数")
        return canonical_decimal_str(parsed) or "0"


class GoalMilestone(GoalInputModel):
    id: str | None = Field(
        default=None,
        description="可选 UUID；更新时保留原 id 即保留该里程碑，缺失时由服务端生成。",
    )
    title: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=MAX_GOAL_MILESTONE_TITLE_LENGTH,
        ),
    ] = Field(description="里程碑标题。")
    done: Annotated[bool, Field(strict=True)] = Field(
        default=False, description="是否已完成，默认 false。"
    )

    @field_validator("id", mode="before")
    @classmethod
    def _id(cls, value: Any) -> str | None:
        return _clean_milestone_id(value)


class GoalCreate(GoalInputModel):
    title: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=MAX_GOAL_TITLE_LENGTH
        ),
    ] = Field(description="目标标题（1..200 字）。")
    type: Literal["metric", "milestones", "open"] = Field(
        description=(
            "目标类型：metric=量化目标（必须给 metric）；milestones=里程碑目标"
            "（必须给非空 milestones）；open=方向性目标（不需要 metric/milestones）。"
        )
    )
    description: str | None = Field(
        default=None, description="可选描述/动机，最多 2000 字。"
    )
    startOn: date | None = Field(
        default=None,
        description="开始日期 YYYY-MM-DD（用户本地日期）；省略时为用户今天。",
    )
    targetOn: date | None = Field(
        default=None, description="目标日期/截止日 YYYY-MM-DD（可选，不能早于 startOn）。"
    )
    recurrence: Literal["none", "weekly", "monthly"] | None = Field(
        default=None,
        description="周期：none/weekly/monthly，默认 none；milestones/open 只能为 none。",
    )
    metric: GoalMetric | None = Field(
        default=None, description="仅 metric 类型需要：量化指标配置。"
    )
    milestones: list[GoalMilestone] | None = Field(
        default=None,
        max_length=MAX_GOAL_MILESTONES,
        description="仅 milestones 类型需要：1..50 项里程碑（整体数组）。",
    )

    @field_validator("description", mode="before")
    @classmethod
    def _description(cls, value: Any) -> str | None:
        return _clean_description(value)

    @field_validator("startOn", "targetOn", mode="before")
    @classmethod
    def _dates(cls, value: Any, info: Any) -> date | None:
        return _optional_date(value, field=str(info.field_name))

    @model_validator(mode="after")
    def _check_shape(self) -> GoalCreate:
        if self.type == "metric":
            if self.metric is None:
                raise ValueError("metric 类型的目标必须提供 metric")
            if self.milestones is not None:
                raise ValueError("metric 类型的目标不能设置 milestones")
        elif self.type == "milestones":
            if not self.milestones:
                raise ValueError("milestones 类型的目标必须提供至少一个里程碑")
            if self.metric is not None:
                raise ValueError("milestones 类型的目标不能设置 metric")
            _check_unique_milestone_ids(self.milestones)
        else:
            if self.metric is not None:
                raise ValueError("open 类型的目标不能设置 metric")
            if self.milestones is not None:
                raise ValueError("open 类型的目标不能设置 milestones")
        if self.type != "metric" and self.recurrence not in (None, "none"):
            raise ValueError("milestones/open 类型的目标周期必须为 none")
        if (
            self.startOn is not None
            and self.targetOn is not None
            and self.targetOn < self.startOn
        ):
            raise ValueError("targetOn 不能早于 startOn")
        return self


class GoalUpdate(GoalInputModel):
    """Flat partial update; ``expectedVersion`` is the only non-data field."""

    expectedVersion: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        description="可选：期望的当前版本号；与库中版本不一致时返回 409 GOAL_VERSION_CONFLICT。",
    )
    title: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, min_length=1, max_length=MAX_GOAL_TITLE_LENGTH
            ),
        ]
        | None
    ) = Field(default=None, description="新标题。")
    description: str | None = Field(
        default=None, description="新描述；传 null 可清空。"
    )
    status: Literal["active", "paused", "achieved", "abandoned"] | None = Field(
        default=None, description="新状态：active/paused/achieved/abandoned。"
    )
    startOn: date | None = Field(default=None, description="新开始日期 YYYY-MM-DD。")
    targetOn: date | None = Field(
        default=None, description="新目标日期 YYYY-MM-DD；传 null 可清空。"
    )
    recurrence: Literal["none", "weekly", "monthly"] | None = Field(
        default=None,
        description="新周期；milestones/open 只能为 none。",
    )
    metric: GoalMetric | None = Field(
        default=None, description="仅 metric 类型：整体替换量化指标配置。"
    )
    milestones: list[GoalMilestone] | None = Field(
        default=None,
        max_length=MAX_GOAL_MILESTONES,
        description=(
            "仅 milestones 类型：整体替换里程碑数组（保留原 id 即保留该里程碑，"
            "缺 id 的项会新建）；至少 1 项、最多 50 项。"
        ),
    )

    @field_validator("description", mode="before")
    @classmethod
    def _description(cls, value: Any) -> str | None:
        return _clean_description(value)

    @field_validator("startOn", "targetOn", mode="before")
    @classmethod
    def _dates(cls, value: Any, info: Any) -> date | None:
        return _optional_date(value, field=str(info.field_name))

    @model_validator(mode="after")
    def _check_changes(self) -> GoalUpdate:
        fields = self.model_fields_set
        mutable = {
            "title",
            "description",
            "status",
            "startOn",
            "targetOn",
            "recurrence",
            "metric",
            "milestones",
        }
        if not (fields & mutable):
            raise ValueError("至少需要修改一个字段")
        for name in ("title", "status", "startOn", "recurrence"):
            if name in fields and getattr(self, name) is None:
                raise ValueError(f"{name} 不能为 null")
        if "milestones" in fields and self.milestones is not None:
            if len(self.milestones) == 0:
                raise ValueError("milestones 不能为空数组；整体替换至少需要一个里程碑")
            _check_unique_milestone_ids(self.milestones)
        if (
            self.startOn is not None
            and self.targetOn is not None
            and self.targetOn < self.startOn
        ):
            raise ValueError("targetOn 不能早于 startOn")
        return self


# ---------------------------------------------------------------------------
# Views (camelCase on the wire)
# ---------------------------------------------------------------------------


class GoalMetricView(GoalInputModel):
    kind: str
    aggregation: Literal["count", "sum", "average"]
    unit: str
    comparator: Literal["gte", "lte"]
    target: str


class GoalMilestoneView(GoalInputModel):
    id: str
    title: str
    done: bool


class GoalProgressView(GoalInputModel):
    current: str | None = None
    target: str | None = None
    unit: str | None = None
    comparator: Literal["gte", "lte"] | None = None
    achieved: bool | None = None
    percent: Annotated[int, Field(ge=0, le=100)] | None = None
    periodStart: str | None = None
    periodEnd: str | None = None


class GoalView(GoalInputModel):
    id: str
    title: str
    description: str | None = None
    type: Literal["metric", "milestones", "open"]
    status: Literal["active", "paused", "achieved", "abandoned"]
    startOn: str
    targetOn: str | None = None
    recurrence: Literal["none", "weekly", "monthly"]
    metric: GoalMetricView | None = None
    milestones: list[GoalMilestoneView] | None = None
    progress: GoalProgressView
    createdAt: str
    updatedAt: str
    version: Annotated[int, Field(ge=1)]


class GoalCardGoalView(GoalInputModel):
    """GoalView subset carried by a goal_card block.

    ``description`` and ``milestones`` are intentionally omitted: the card only
    renders title/type/status/progress/target date, and leaving the two unbounded
    fields out keeps the block props comfortably inside the 16KB block cap even
    for a goal with the maximum 50 milestones.
    """

    id: str
    title: str
    type: Literal["metric", "milestones", "open"]
    status: Literal["active", "paused", "achieved", "abandoned"]
    startOn: str
    targetOn: str | None = None
    recurrence: Literal["none", "weekly", "monthly"]
    metric: GoalMetricView | None = None
    progress: GoalProgressView
    createdAt: str
    updatedAt: str
    version: Annotated[int, Field(ge=1)]


__all__ = [
    "GOAL_AGGREGATIONS",
    "GOAL_COMPARATORS",
    "GOAL_RECURRENCES",
    "GOAL_STATUSES",
    "GOAL_STATUS_FILTERS",
    "GOAL_TYPES",
    "MAX_GOAL_DESCRIPTION_LENGTH",
    "MAX_GOAL_MILESTONES",
    "MAX_GOAL_MILESTONE_TITLE_LENGTH",
    "MAX_GOAL_TITLE_LENGTH",
    "MAX_GOAL_UNIT_LENGTH",
    "GoalCardGoalView",
    "GoalCreate",
    "GoalMetric",
    "GoalMetricView",
    "GoalMilestone",
    "GoalMilestoneView",
    "GoalProgressView",
    "GoalUpdate",
    "GoalView",
]
