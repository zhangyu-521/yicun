"""P0 assistant tools: strict schemas, trusted execution and idempotency.

Model supplied arguments are untrusted proposals.  This module validates them,
injects identity/source/idempotency keys, calls the core services with
``commit=False`` and stores the success audit row in the same transaction.
Failed executions never leave a successful audit record or replayable payload.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.models import ToolSpec
from app.core.errors import APIError
from app.models.base import new_uuid
from app.models.notifications import PendingAction, ToolExecution
from app.models.records import Record
from app.schemas.chat import NotificationChanges
from app.schemas.goals import GoalCreate, GoalUpdate
from app.schemas.records import (
    DATE_PATTERN,
    DECIMAL_STRING_PATTERN,
    KIND_CODE_PATTERN,
    METRIC_KEY_PATTERN,
    TIME_PATTERN,
    UNIT_CODE_PATTERN,
    MetricInput,
    RecordCreate,
    RecordUpdate,
    canonical_decimal_str,
)
from app.schemas.stats import STATS_METRIC_PATTERN, StatsQuery
from app.services import assistant_actions as actions_service
from app.services import blocks as blocks_service
from app.services import goals as goals_service
from app.services import kinds as kinds_service
from app.services import notifications as notifications_service
from app.services import records as records_service
from app.services import stats as stats_service
from app.services.time_utils import (
    format_utc,
    get_user_timezone,
    local_datetime,
    local_time_str,
)

logger = logging.getLogger(__name__)

MAX_TOOL_NAME_LENGTH = 64
MAX_ID_LENGTH = 64
MAX_KEY_LENGTH = 128
PENDING_VOID_TTL_SECONDS = 600

WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "create_record",
        "update_record",
        "void_record",
        "propose_void_records",
        "schedule_notification",
        "update_notification",
        "cancel_notification",
        "create_goal",
        "update_goal",
    }
)

_DATE_RE = DATE_PATTERN
_TIME_RE = TIME_PATTERN
_DECIMAL_RE = DECIMAL_STRING_PATTERN


# ---------------------------------------------------------------------------
# Strict argument models (camelCase on purpose, extra=forbid)
# ---------------------------------------------------------------------------
class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _strict_decimal(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValueError(f"{field} 必须是十进制字符串")
    text = value.strip()
    if not _DECIMAL_RE.fullmatch(text) or len(text) > 40:
        raise ValueError(f"{field} 必须是有限十进制字符串，最多 6 位小数")
    try:
        parsed = Decimal(text)
    except Exception:
        raise ValueError(f"{field} 不是有效的十进制数") from None
    if not parsed.is_finite() or abs(parsed) >= Decimal("100000000000000"):
        raise ValueError(f"{field} 超出可记录范围")
    return records_service.canonical_decimal_or_none(parsed)


def _date_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 日期字符串")
    text = value.strip()
    if not _DATE_RE.fullmatch(text):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 日期字符串")
    try:
        date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{field} 不是有效日期") from None
    return text


def _time_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} 必须是 HH:mm 格式时间")
    text = value.strip()
    if not _TIME_RE.fullmatch(text):
        raise ValueError(f"{field} 必须是 HH:mm 格式时间")
    return text


def _optional_blank_to_none(value: Any) -> Any:
    if isinstance(value, str) and not value.strip():
        return None
    return value


class MetricArgs(ToolArgs):
    key: str = Field(min_length=1, max_length=64, pattern=METRIC_KEY_PATTERN)
    value: str
    unit: str = Field(min_length=1, max_length=32, pattern=UNIT_CODE_PATTERN)

    @field_validator("value", mode="before")
    @classmethod
    def _value(cls, value: Any) -> str:
        result = _strict_decimal(value, "metrics.value")
        if result is None:
            raise ValueError("metrics.value 必须是十进制字符串")
        return result


class RecordCreateArgs(ToolArgs):
    kind: str = Field(
        min_length=1,
        max_length=64,
        pattern=KIND_CODE_PATTERN,
        description=(
            "记录种类 code。可以是已登记目录中的种类，也可以是未登记的任何合法 code"
            "（目录只是种子不是白名单），例如 work_log。"
        ),
    )
    title: str = Field(
        min_length=1,
        max_length=200,
        description="概括这件事的简短标题；不要编造缺失的信息。",
    )
    occurredOn: str = Field(
        description=(
            "发生日期（用户本地时区），YYYY-MM-DD。睡眠：普通“昨晚睡了 X 小时”默认记醒来当天（通常是今天）；"
            "用户明确指定日期（如“上周五晚上那次”“12月18日晚上那次”）时用用户指定的那一天（“上周五晚上”记上周五当天，不是周六），不要擅自改成醒来次日；"
            "本地凌晨 00:00–05:00 说“昨晚”属于跨午夜歧义，先确认是哪一晚，确认前不写；无法判断时才问，不要猜测。"
        )
    )
    localTime: str | None = Field(default=None, description="发生时间 HH:mm（可选）。")
    category: str | None = Field(
        default=None, max_length=64, description="分类（可选；没有明确依据时不要猜）。"
    )
    primaryValue: str | None = Field(
        default=None,
        description=(
            "主数值，十进制字符串（可选；与 primaryUnit 同时提供或同时省略）。"
            "金额、数值不明确或矛盾时先问，不要编造。"
        ),
    )
    primaryUnit: str | None = Field(
        default=None,
        max_length=32,
        pattern=UNIT_CODE_PATTERN,
        description="主单位代码（可选；与 primaryValue 同时提供或同时省略）。",
    )
    data: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "附加数据 JSON 对象（可选）。work_log 用 data.tasks 放字符串数组逐条列明细，"
            "卡片只读展示这些字符串；其他键不会进入卡片，data 明细不能直接用于聚合统计。"
        ),
    )
    metrics: list[MetricArgs] = Field(
        default_factory=list,
        max_length=24,
        description="附加指标列表（可选；每项 key/value/unit）。不要重复主数值，不要编造。",
    )

    @field_validator("occurredOn", mode="before")
    @classmethod
    def _occurred_on(cls, value: Any) -> str:
        result = _date_text(value, "occurredOn")
        if result is None:
            raise ValueError("occurredOn 是必填日期")
        return result

    @field_validator("localTime", mode="before")
    @classmethod
    def _local_time(cls, value: Any) -> str | None:
        return _time_text(value, "localTime")

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, value: Any) -> str | None:
        value = _optional_blank_to_none(value)
        if value is not None and not isinstance(value, str):
            raise ValueError("category 必须是字符串")
        return value

    @field_validator("primaryValue", mode="before")
    @classmethod
    def _primary_value(cls, value: Any) -> str | None:
        return _strict_decimal(value, "primaryValue")

    @field_validator("primaryUnit", mode="before")
    @classmethod
    def _primary_unit(cls, value: Any) -> str | None:
        return _optional_blank_to_none(value)

    @field_validator("data", mode="before")
    @classmethod
    def _data(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("data 必须是 JSON 对象")
        return value

    @model_validator(mode="after")
    def _unique_metrics(self) -> RecordCreateArgs:
        keys = [metric.key for metric in self.metrics]
        if len(keys) != len(set(keys)):
            raise ValueError("metrics 中不能出现重复的 key")
        if len(self.title.strip()) < 1:
            raise ValueError("title 不能为空")
        return self


class RecordChanges(ToolArgs):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    occurredOn: str | None = None
    localTime: str | None = None
    category: str | None = Field(default=None, max_length=64)
    primaryValue: str | None = None
    primaryUnit: str | None = Field(default=None, max_length=32, pattern=UNIT_CODE_PATTERN)
    data: dict[str, Any] | None = None
    metrics: list[MetricArgs] | None = Field(default=None, max_length=24)

    @field_validator("occurredOn", mode="before")
    @classmethod
    def _occurred_on(cls, value: Any) -> str | None:
        return _date_text(value, "occurredOn")

    @field_validator("localTime", mode="before")
    @classmethod
    def _local_time(cls, value: Any) -> str | None:
        return _time_text(value, "localTime")

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, value: Any) -> str | None:
        value = _optional_blank_to_none(value)
        if value is not None and not isinstance(value, str):
            raise ValueError("category 必须是字符串")
        return value

    @field_validator("primaryValue", mode="before")
    @classmethod
    def _primary_value(cls, value: Any) -> str | None:
        return _strict_decimal(value, "primaryValue")

    @field_validator("primaryUnit", mode="before")
    @classmethod
    def _primary_unit(cls, value: Any) -> str | None:
        return _optional_blank_to_none(value)

    @field_validator("data", mode="before")
    @classmethod
    def _data(cls, value: Any) -> dict[str, Any] | None:
        if value is not None and not isinstance(value, dict):
            raise ValueError("data 必须是 JSON 对象")
        return value

    @model_validator(mode="after")
    def _check_changes(self) -> RecordChanges:
        fields = self.model_fields_set
        if not fields:
            raise ValueError("changes 至少需要修改一个字段")
        for name, label in (
            ("title", "title"),
            ("occurredOn", "occurredOn"),
            ("data", "data"),
            ("metrics", "metrics"),
        ):
            if name in fields and getattr(self, name) is None:
                raise ValueError(f"{label} 不能为 null")
        if self.title is not None and not self.title.strip():
            raise ValueError("title 不能为空")
        if self.metrics is not None:
            keys = [metric.key for metric in self.metrics]
            if len(keys) != len(set(keys)):
                raise ValueError("metrics 中不能出现重复的 key")
        return self


class UpdateRecordArgs(ToolArgs):
    recordId: str = Field(min_length=1, max_length=MAX_ID_LENGTH)
    expectedVersion: int | None = Field(default=None, strict=True, ge=1)
    changes: RecordChanges


class VoidRecordArgs(ToolArgs):
    recordId: str = Field(min_length=1, max_length=MAX_ID_LENGTH)
    expectedVersion: int | None = Field(default=None, strict=True, ge=1)
    reason: str | None = Field(default=None, max_length=200)


class ProposeVoidArgs(ToolArgs):
    recordIds: list[str] = Field(min_length=1, max_length=20)
    reason: str | None = Field(default=None, max_length=200)

    @field_validator("recordIds", mode="before")
    @classmethod
    def _validate_ids(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("recordIds 必须是记录 ID 列表")
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("recordIds 中每一项都必须是字符串")
            text = item.strip()
            if not text or len(text) > MAX_ID_LENGTH:
                raise ValueError("recordId 长度不正确")
            if text not in cleaned:
                cleaned.append(text)
        if not cleaned:
            raise ValueError("recordIds 至少需要一条记录")
        return cleaned

    @model_validator(mode="after")
    def _check_reason(self) -> ProposeVoidArgs:
        if self.reason is not None:
            self.reason = self.reason.strip() or None
        return self


class QueryRecordsArgs(ToolArgs):
    kind: str | None = Field(
        default=None,
        pattern=KIND_CODE_PATTERN,
        description="按种类过滤（可选；目录只是种子不是白名单，未登记 kind 也能查）。",
    )
    category: str | None = Field(default=None, max_length=64)
    occurredOnFrom: str | None = None
    occurredOnTo: str | None = None
    status: Literal["active", "voided", "all"] = "active"
    limit: int = Field(default=20, strict=True, ge=1, le=50)
    cursor: str | None = Field(default=None, max_length=512)

    @field_validator("kind", "category", "cursor", mode="before")
    @classmethod
    def _optional_text(cls, value: Any) -> Any:
        return _optional_blank_to_none(value)

    @field_validator("occurredOnFrom", mode="before")
    @classmethod
    def _from(cls, value: Any) -> str | None:
        return _date_text(value, "occurredOnFrom")

    @field_validator("occurredOnTo", mode="before")
    @classmethod
    def _to(cls, value: Any) -> str | None:
        return _date_text(value, "occurredOnTo")

    @model_validator(mode="after")
    def _range_order(self) -> QueryRecordsArgs:
        if (
            self.occurredOnFrom
            and self.occurredOnTo
            and date.fromisoformat(self.occurredOnFrom) > date.fromisoformat(self.occurredOnTo)
        ):
            raise ValueError("occurredOnFrom 不能晚于 occurredOnTo")
        return self


class QueryStatsArgs(ToolArgs):
    # A primary value only has meaning inside one kind/unit (30 minutes is not
    # comparable with 35 CNY or 7 hours).  Keep the generic service able to
    # aggregate across kinds for internal callers, but require the model to
    # choose a kind explicitly when it asks for a user-facing statistic.
    kind: str = Field(min_length=1, max_length=64, pattern=KIND_CODE_PATTERN)
    category: str | None = Field(default=None, max_length=64)
    metric: str = Field(default="primary", min_length=1, max_length=65, pattern=STATS_METRIC_PATTERN)
    aggregation: Literal["sum", "average", "count", "min", "max"]
    occurredOnFrom: str
    occurredOnTo: str
    groupBy: Literal["none", "day", "week", "month"] = "none"
    countDistinct: Literal["day"] | None = None

    @field_validator("category", "countDistinct", mode="before")
    @classmethod
    def _optional(cls, value: Any) -> Any:
        return _optional_blank_to_none(value)

    @field_validator("metric", mode="before")
    @classmethod
    def _metric_blank(cls, value: Any) -> Any:
        if value is None:
            return "primary"
        return value

    @field_validator("occurredOnFrom", mode="before")
    @classmethod
    def _from(cls, value: Any) -> str:
        result = _date_text(value, "occurredOnFrom")
        if result is None:
            raise ValueError("occurredOnFrom 是必填日期")
        return result

    @field_validator("occurredOnTo", mode="before")
    @classmethod
    def _to(cls, value: Any) -> str:
        result = _date_text(value, "occurredOnTo")
        if result is None:
            raise ValueError("occurredOnTo 是必填日期")
        return result

    @model_validator(mode="after")
    def _validate_query(self) -> QueryStatsArgs:
        if self.countDistinct is not None and self.aggregation != "count":
            raise ValueError("countDistinct 只能与 aggregation=count 一起使用")
        try:
            StatsQuery(
                kind=self.kind,
                category=self.category,
                metric=self.metric,
                aggregation=self.aggregation,
                occurredOnFrom=self.occurredOnFrom,
                occurredOnTo=self.occurredOnTo,
                groupBy=self.groupBy,
                countDistinct=self.countDistinct,
            )
        except ValidationError as exc:
            raise ValueError("统计范围或参数不合法") from None
        return self


class ListRecordKindsArgs(ToolArgs):
    pass


class ScheduleNotificationArgs(ToolArgs):
    title: str = Field(min_length=1, max_length=200)
    body: str | None = Field(default=None, max_length=2000)
    deliverOn: str
    localTime: str

    @field_validator("deliverOn", mode="before")
    @classmethod
    def _deliver_on(cls, value: Any) -> str:
        result = _date_text(value, "deliverOn")
        if result is None:
            raise ValueError("deliverOn 是必填日期")
        return result

    @field_validator("localTime", mode="before")
    @classmethod
    def _local_time(cls, value: Any) -> str:
        result = _time_text(value, "localTime")
        if result is None:
            raise ValueError("localTime 是必填时间")
        return result

    @model_validator(mode="after")
    def _clean(self) -> ScheduleNotificationArgs:
        if not self.title.strip():
            raise ValueError("title 不能为空")
        if self.body is not None:
            self.body = self.body.strip()
        return self


class UpdateNotificationArgs(ToolArgs):
    notificationId: str = Field(min_length=1, max_length=MAX_ID_LENGTH)
    expectedVersion: int | None = Field(default=None, strict=True, ge=1)
    changes: NotificationChanges


class CancelNotificationArgs(ToolArgs):
    notificationId: str = Field(min_length=1, max_length=MAX_ID_LENGTH)
    expectedVersion: int | None = Field(default=None, strict=True, ge=1)


class ListNotificationsArgs(ToolArgs):
    status: Literal["scheduled", "sent", "read", "cancelled", "failed"] | None = None
    limit: int = Field(default=20, strict=True, ge=1, le=50)


class CreateGoalArgs(GoalCreate):
    """create_goal arguments mirror the REST create body (strict, camelCase)."""


class UpdateGoalArgs(GoalUpdate):
    goalId: str = Field(
        min_length=1,
        max_length=MAX_ID_LENGTH,
        description=(
            "要修改的目标 ID。必须来自 list_goals 或当前上下文中真实的工具结果，"
            "不能猜测；其余字段与 REST PATCH 相同，只传要修改的字段。"
        ),
    )


class ListGoalsArgs(ToolArgs):
    status: Literal["active", "paused", "achieved", "abandoned", "all"] = Field(
        default="all",
        description="按状态过滤；默认 all（active 在前，其余按创建时间新→旧）。",
    )


# ---------------------------------------------------------------------------
# Tool catalog: names, descriptions and JSON schemas generated from the models
# ---------------------------------------------------------------------------
TOOL_MODELS: dict[str, type[ToolArgs]] = {
    "list_record_kinds": ListRecordKindsArgs,
    "query_records": QueryRecordsArgs,
    "query_stats": QueryStatsArgs,
    "create_record": RecordCreateArgs,
    "update_record": UpdateRecordArgs,
    "void_record": VoidRecordArgs,
    "propose_void_records": ProposeVoidArgs,
    "schedule_notification": ScheduleNotificationArgs,
    "update_notification": UpdateNotificationArgs,
    "cancel_notification": CancelNotificationArgs,
    "list_notifications": ListNotificationsArgs,
    "create_goal": CreateGoalArgs,
    "list_goals": ListGoalsArgs,
    "update_goal": UpdateGoalArgs,
}

_TOOL_DESCRIPTIONS: dict[str, str] = {
    "list_record_kinds": "列出服务端已登记的记录种类、主数值单位、可用附加指标和字段。返回的只是已登记目录/种子，不是可记种类的白名单：未登记的合法 kind（例如 work_log）同样可以用 create_record 按通用记录保存。",
    "query_records": "按种类、分类、本地日期范围和状态查询当前用户自己的记录（最新在前，分页）。修改、撤销记录或确认是否记过前先用它取得真实 recordId、version 与 status，不要猜 ID。",
    "query_stats": "通过服务端统计服务查询当前用户某一个种类的真实聚合统计。kind 必填（如 exercise、expense、sleep；目录只是种子不是白名单），每次只统计一个种类，不要把不同单位的种类混在一起；可按日/周/月分组，不要自行计算。对 work_log 等通用种类，只能如实返回服务端可计算的内容或空结果；data.tasks 等明细不能直接聚合，不要编造汇总。",
    "create_record": "新建一条记录。只在用户明确要求记录，或清楚陈述已发生且值得留存的事实（以后可能查询/复盘/统计）时调用；问候、寒暄、感谢、单纯的确认应答、提问、闲聊、临时想法、给 AI 的指令、计划、打算、愿望或未发生的安排都不要调用；若助手刚问过是否要把某件已发生的事保存为记录，用户回答“好/保存”等是在确认，可按历史里已陈述的事实创建一条。已发生但不确定是否值得留存时先问一次，确认前不写；金额、日期、对象、单位等关键信息不明或矛盾时先问，不要编造。已有相同记录时不要重复新增，除非用户明确说又发生了一次（如“又/再记一笔/另一次”）。kind 可以是目录中已登记的种类，也可以是目录外的任意合法种类——已登记目录只是种子，不是可记种类的白名单（例如 work_log）。工作日志用一条 kind=\"work_log\" 的记录：title 概括事项，data.tasks 放字符串数组逐条列明细，不要拆成多条，也不要改写成内置种类。睡眠：普通“昨晚睡了 X 小时”默认记醒来当天；用户明确指定日期（上周五晚上/12月18日晚上等）时 occurredOn 用用户指定的那一天（“上周五晚上”记上周五当天，不是周六），不要擅自改成醒来次日；本地凌晨 00:00–05:00 说“昨晚”属于跨午夜歧义，先简短确认哪一晚，确认前不写；title 用“睡眠 X 小时”这类中性写法，回复不要写成“昨晚睡了7小时（12月23日）”，记在醒来日时要说“昨晚的睡眠按醒来日记在今天（实际日期）”。金额与数值使用十进制字符串，日期使用 YYYY-MM-DD，本地时间使用 HH:mm。",
    "update_record": "修改当前用户的一条有效记录。修改前先用 query_records 取得真实 recordId 与 version；changes 只放要修改的字段，可带 expectedVersion，未提供的字段（包括 data.tasks）保持原值；已撤销记录不能修改。",
    "void_record": "撤销当前用户的一条记录。撤销前先用 query_records 取得真实 recordId 与 version；可带 expectedVersion。重复撤销是幂等的。",
    "propose_void_records": "当用户想一次撤销多条记录时，创建一个需要用户确认的待办提案；确认前不会撤销任何记录。",
    "schedule_notification": "为用户设置一次性本地提醒；需要标题、本地日期 deliverOn（YYYY-MM-DD）和本地时间 localTime（HH:mm）。",
    "update_notification": "修改尚未发送的提醒的标题、正文或提醒时间；changes 至少包含一项。",
    "cancel_notification": "取消尚未发送的提醒。notificationId 必须来自 list_notifications 或当前上下文中真实的工具结果，不能猜测；工具成功前绝不能声称已取消。",
    "list_notifications": "列出当前用户的提醒（可按 status 过滤，默认最新在前，limit 1..50）。取消、修改提醒或回答提醒详情前，先用它取得真实的 notificationId、version、状态与时间。",
    "create_goal": (
        "创建一个目标并返回目标数据与目标卡。只在用户明确要求“定目标/设目标/帮我记一个目标/把……设为目标”，"
        "或在你询问并得到用户确认后调用；随口提到的愿望、计划、打算、想法不是目标，不要自动建目标。"
        "type：metric=量化目标，必须给 metric（kind 记录种类、aggregation count/sum/average、unit 展示单位、"
        "comparator gte=至少/lte=不超过、target 非负十进制字符串）；milestones=里程碑目标，必须给非空 milestones 数组"
        "（每项 {title, done?}，最多 50 项，id 可省略由服务端生成）；open=方向性目标，不需要 metric/milestones。"
        "recurrence 默认 none；metric 可用 weekly/monthly/none，milestones/open 只能 none。"
        "sum/average 只统计该种类的主数值，仅支持有主数值配置的种类（如 exercise、expense、sleep），"
        "count 可用于任意合法 kind；不确定时先用 list_record_kinds 查目录。"
        "日期用 YYYY-MM-DD，startOn 缺省为用户今天。进度由服务端实时计算，不要自己估算；"
        "工具成功前不要声称已创建目标。"
    ),
    "list_goals": (
        "列出当前用户的目标及服务端实时进度（可按 status 过滤，默认 all；active 在前）。"
        "回答目标进度、修改目标或更新里程碑前先用它取得真实 goalId、version 与当前值，不要猜 ID 或自行估算进度。"
    ),
    "update_goal": (
        "修改当前用户已有的目标。先用 list_goals 取得真实 goalId 与 version，不能猜 ID；可带 expectedVersion。"
        "只传要改的字段：title、description、status、startOn、targetOn、recurrence、metric、milestones；"
        "milestones 数组整体替换（保留原 id 即保留该里程碑，缺 id 的项会新建）；metric 仅适用于 metric 类型目标。"
        "目标类型不可修改；修改后返回更新后的目标与目标卡。工具成功前不要声称已更新目标。"
    ),
}

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name=name,
        description=_TOOL_DESCRIPTIONS[name],
        parameters=model.model_json_schema(),
    )
    for name, model in TOOL_MODELS.items()
]

# Common alias used by callers/tests.
TOOLS = TOOL_SPECS
TOOL_SPEC_BY_NAME = {spec.name: spec for spec in TOOL_SPECS}


def get_tool_specs() -> list[ToolSpec]:
    return list(TOOL_SPECS)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC).replace(tzinfo=None)
    if now.tzinfo is not None:
        return now.astimezone(UTC).replace(tzinfo=None)
    return now


def _canonical_hash(tool_name: str, model: BaseModel) -> str:
    normalized = model.model_dump(mode="json", by_alias=True)
    raw = json.dumps(
        {"tool": tool_name, "arguments": normalized},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _dedupe_key(tool_name: str, user_id: str, idempotency_key: str) -> str:
    digest = hashlib.sha256(
        f"{tool_name}\x00{user_id}\x00{idempotency_key}".encode("utf-8")
    ).hexdigest()
    return f"tool:{digest[:48]}"


def _safe_summary(tool_name: str, model: BaseModel) -> dict[str, Any]:
    """Small non-sensitive summary stored on the audit row (never full text)."""
    data = model.model_dump(mode="json", by_alias=True)
    safe_keys: dict[str, tuple[str, ...]] = {
        "create_record": ("kind", "occurredOn", "primaryUnit"),
        "update_record": ("recordId", "expectedVersion"),
        "void_record": ("recordId", "expectedVersion"),
        "propose_void_records": ("recordIds",),
        "schedule_notification": ("deliverOn", "localTime"),
        "update_notification": ("notificationId", "expectedVersion"),
        "cancel_notification": ("notificationId", "expectedVersion"),
        "create_goal": ("type", "recurrence", "startOn", "targetOn"),
        "update_goal": ("goalId", "expectedVersion"),
        "list_goals": ("status",),
    }
    summary: dict[str, Any] = {"tool": tool_name}
    for key in safe_keys.get(tool_name, ()):
        value = data.get(key)
        if value is not None:
            summary[key] = value
    if tool_name == "update_record":
        changes = data.get("changes") or {}
        summary["changedFields"] = sorted(changes.keys())
    if tool_name in {"update_notification", "update_record"}:
        changes = data.get("changes") or {}
        summary["changedFields"] = sorted(changes.keys())
    if tool_name == "update_goal":
        # Only field names: never the goal title/description/milestone text.
        summary["changedFields"] = sorted(
            key
            for key in model.model_fields_set
            if key not in {"goalId", "expectedVersion"}
        )
    return summary


def _field_errors(exc: ValidationError) -> dict[str, str]:
    fields: dict[str, str] = {}
    for error in exc.errors():
        location = [
            str(part)
            for part in error.get("loc", ())
            if isinstance(part, (str, int)) and part not in {"body", "query", "path"}
        ]
        field = ".".join(location) or "arguments"
        message = str(error.get("msg") or "参数格式不正确")
        message = message.removeprefix("Value error, ")
        fields[field] = message[:200]
    return fields


def _error_payload(
    code: str,
    message: str,
    *,
    status_code: int | None = None,
    fields: dict[str, str] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message, "fields": fields or {}}
    if status_code is not None:
        error["statusCode"] = status_code
    return {"ok": False, "error": error}


def _api_error_payload(exc: APIError) -> dict[str, Any]:
    return _error_payload(
        exc.code,
        exc.message,
        status_code=exc.status_code,
        fields=dict(exc.fields or {}),
    )


def _record_artifacts(
    db: Session, user_id: str, record: Any, *, include_blocks: bool = True
) -> tuple[Any, dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    kind = kinds_service.get_kind(db, record.kind)
    metrics = records_service.metrics_for_records(db, [record.id]).get(record.id, [])
    tz_name = get_user_timezone(db, user_id)
    full = records_service.record_full_dict(
        record, kind=kind, metrics=metrics, tz_name=tz_name
    )
    card = blocks_service.record_card_props(
        record, kind=kind, metrics=metrics, tz_name=tz_name
    )
    blocks = [blocks_service.wrap_block("record_card", card)] if include_blocks else []
    return kind, full, card, blocks


def _notification_result(
    notification: Any, *, now: datetime, deferred: bool
) -> dict[str, Any]:
    view = notifications_service.notification_view(notification, now=now)
    blocks = [copy.deepcopy(block) for block in view["payload"]["blocks"]]
    result = {**view, "deferredForQuietHours": deferred}
    return {
        "ok": True,
        "resourceType": "notification",
        "resourceId": notification.id,
        "notification": view,
        "displayTime": view["displayTime"],
        "deferredForQuietHours": deferred,
        "blocks": blocks,
        "result": result,
    }


# ---------------------------------------------------------------------------
# Chat-only create_record guard (pure social + exact duplicate on non-facts)
# ---------------------------------------------------------------------------
# These helpers inspect the *current* user message and existing records; they
# never write.  The guard is deliberately narrow so ordinary creation paths
# (records service, buttons, rule provider, plain API) are untouched:
#   * whole-message pure greetings / thanks / farewells never create anything;
#   * an exact duplicate of an active record is skipped only when the current
#     message is non-fact-bearing (acknowledgement or query).  Plain fact
#     statements, explicit record requests and explicit repeats ("又/再/另一次")
#     are never intercepted.
_PURE_SOCIAL_PHRASES: frozenset[str] = frozenset(
    {
        # greetings
        "你好", "您好", "嗨", "嗨嗨", "哈喽", "哈罗", "hi", "hello", "hey", "好久不见",
        "早上好", "早安", "上午好", "中午好", "下午好", "晚上好", "在吗", "在不在",
        # thanks
        "谢谢", "谢谢你", "谢谢啦", "谢啦", "谢了", "感谢", "感谢你", "多谢",
        "辛苦了", "thanks", "thank you", "thx",
        # farewells
        "再见", "拜拜", "回见", "回头见", "晚安", "bye", "goodbye", "see you",
    }
)

# Acknowledgements / confirmations are NOT social-only: after the assistant asks
# "要保存为一条记录吗？", a reply like "好/保存/确认" may legitimately create the
# one record the user is confirming.  They only take part in the duplicate
# fallback below (an identical active record already exists).
_ACK_PHRASES: frozenset[str] = frozenset(
    {
        "好", "好的", "好滴", "好哒", "好嘞", "好吧", "好呀", "好好好", "好嘞好嘞",
        "行", "行吧", "行的", "可以", "可以的", "嗯", "嗯嗯", "嗯呢", "哦", "哦哦",
        "噢", "噢噢", "收到", "收到了", "明白", "明白了", "知道", "知道了", "了解",
        "了解了", "是", "是的", "对", "对的", "要", "要的", "确认", "确定", "保存",
        "存", "记吧", "记下吧", "没问题", "ok", "okay", "yes", "yep", "sure", "fine",
        "谢谢", "谢谢你", "感谢", "多谢", "谢了", "thanks", "thank you", "thx", "辛苦了",
    }
)
_SOCIAL_PUNCT_RE = re.compile(r"[,，。.!！?？~～、;；:：…]+")
_QUERY_LIKE_RE = re.compile(
    r"(哪些|什么|多少|多久|几次|几天|统计|查询|查一下|查下|查一查|查查|看看|看一下|列表|列一下|明细|有没有|是否|吗|[？?])"
)
_REPEAT_INTENT_RE = re.compile(
    r"(又|再|再次|重新|追加|另一次|另一(?:次|杯|笔|条|顿|份|个)|第二(?:次|杯|笔|条|顿|份|个)|"
    r"额外|两笔|两条|again|another|one more)",
    re.IGNORECASE,
)
_RECORD_REQUEST_RE = re.compile(
    r"(记一下|记录一下|记一笔|记下来|记下|记上|帮我记|帮我保存|保存为|登记)"
)
_TITLE_WHITESPACE_RE = re.compile(r"\s+")
_MODAL_SUFFIX_RE = re.compile(r"[呀啊呢哦啦哈嘛哟呐哇吧咯喽呗]+$")


def _normalized_reply(text: str) -> str:
    normalized = " ".join(text.strip().lower().split())
    return normalized.strip(" \t\r\n,，。.!！?？~～、;；:：…")


def _strip_modals(token: str) -> str:
    """Drop trailing Chinese modal particles so "你好呀"/"谢谢啦" match the base phrase."""
    stripped = _MODAL_SUFFIX_RE.sub("", token).strip()
    return stripped or token


def _consists_only_of(text: str, phrases: frozenset[str]) -> bool:
    """True when the whole message is made of the given short reply phrases."""
    if not isinstance(text, str):
        return False
    normalized = _normalized_reply(text)
    if not normalized:
        return False
    if normalized in phrases or _strip_modals(normalized) in phrases:
        return True
    chunks = [chunk.strip() for chunk in _SOCIAL_PUNCT_RE.split(normalized) if chunk.strip()]
    if not chunks:
        return False
    for chunk in chunks:
        if chunk in phrases or _strip_modals(chunk) in phrases:
            continue
        parts = [_strip_modals(part) for part in chunk.split()]
        if not parts or any(part not in phrases for part in parts):
            return False
    return True


def is_pure_social_message(text: str) -> bool:
    """Whole-message greeting / thanks / farewell, e.g. "你好！" or "谢谢". """
    return _consists_only_of(text, _PURE_SOCIAL_PHRASES)


def _is_pure_acknowledgement(text: str) -> bool:
    return _consists_only_of(text, _ACK_PHRASES)


def _message_is_non_fact_bearing(text: Any) -> bool:
    """Conservative: True only for short acknowledgements/queries with no new fact."""
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    if not stripped:
        return False
    if is_pure_social_message(stripped) or _is_pure_acknowledgement(stripped):
        return True
    if _REPEAT_INTENT_RE.search(stripped):
        return False
    if _RECORD_REQUEST_RE.search(stripped):
        return False
    return bool(_QUERY_LIKE_RE.search(stripped))


def _canonical_json_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _normalized_title(value: str) -> str:
    return _TITLE_WHITESPACE_RE.sub(" ", value).strip()


# Sleep attribution: only a plain "昨晚" (no explicit date) during local
# 00:00-05:00 is ambiguous (just-past midnight vs. the previous night).
_SLEEP_LAST_NIGHT_RE = re.compile(r"(昨晚|昨夜|昨天夜里|昨天晚上)")
_EXPLICIT_SLEEP_DATE_RE = re.compile(
    r"(上上周|上周|本周|这周|周[一二三四五六日天末]|星期[一二三四五六日天]|礼拜[一二三四五六日天]|"
    r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{1,2}\s*[日号]|前天|大前天|几号|哪一天|哪晚|哪一夜)"
)
SLEEP_MIDNIGHT_START_HOUR = 0
SLEEP_MIDNIGHT_END_HOUR = 5


def _sleep_midnight_clarification_clock(
    db: Session, user_id: str, args: RecordCreateArgs, user_text: str, stamp: datetime
) -> str | None:
    """Return local HH:MM when a "昨晚" sleep proposal is cross-midnight ambiguous."""
    if args.kind != "sleep":
        return None
    if not _SLEEP_LAST_NIGHT_RE.search(user_text):
        return None
    if _EXPLICIT_SLEEP_DATE_RE.search(user_text):
        return None
    tz_name = get_user_timezone(db, user_id)
    local_now = local_datetime(stamp, tz_name)
    if not (SLEEP_MIDNIGHT_START_HOUR <= local_now.hour < SLEEP_MIDNIGHT_END_HOUR):
        return None
    return local_now.strftime("%H:%M")


def create_record_fingerprint(arguments: Any) -> str | None:
    """Canonical fingerprint of validated create_record arguments.

    The chat loop uses it to collapse repeated identical create_record calls
    inside one assistant reply.  Malformed arguments return ``None`` and are
    never cached.
    """
    if not isinstance(arguments, Mapping):
        return None
    try:
        args = RecordCreateArgs.model_validate(dict(arguments))
        normalized = args.model_dump(mode="json", by_alias=True)
    except Exception:
        return None
    metrics = normalized.get("metrics")
    if isinstance(metrics, list):
        normalized["metrics"] = sorted(
            metrics,
            key=lambda item: (
                str(item.get("key", "")),
                str(item.get("value", "")),
                str(item.get("unit", "")),
            ),
        )
    try:
        return json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    except Exception:
        return None


def _find_exact_active_duplicate(
    db: Session, user_id: str, args: RecordCreateArgs, *, stamp: datetime
) -> Record | None:
    """Return an active record of this user with identical core facts, if any."""
    try:
        occurred_on = date.fromisoformat(args.occurredOn)
    except ValueError:
        return None
    tz_name = get_user_timezone(db, user_id)
    if args.localTime is not None:
        # An unresolvable wall-clock time is left to the regular validation path.
        try:
            _, occurred_on = records_service.resolve_occurred_at(
                occurred_on=occurred_on,
                local_time=args.localTime,
                reference_time=stamp,
                tz_name=tz_name,
            )
        except APIError:
            return None
    candidates = list(
        db.scalars(
            select(Record)
            .where(
                Record.user_id == user_id,
                Record.status == "active",
                Record.kind == args.kind,
                Record.occurred_on == occurred_on,
            )
            .order_by(Record.created_at.desc(), Record.id.desc())
        )
    )
    if not candidates:
        return None
    metrics_by_record = records_service.metrics_for_records(db, [row.id for row in candidates])
    want_title = _normalized_title(args.title)
    want_primary = args.primaryValue
    want_unit = args.primaryUnit or None
    want_category = args.category or None
    want_data = _canonical_json_value(args.data)
    want_metrics = sorted((metric.key, metric.value, metric.unit) for metric in args.metrics)
    for record in candidates:
        if _normalized_title(record.title) != want_title:
            continue
        got_primary = (
            canonical_decimal_str(record.primary_value)
            if record.primary_value is not None
            else None
        )
        if got_primary != want_primary:
            continue
        if (record.primary_unit or None) != want_unit:
            continue
        if (record.category or None) != want_category:
            continue
        got_metrics = sorted(
            (
                row.metric_key,
                canonical_decimal_str(row.numeric_value) or "0",
                row.unit,
            )
            for row in metrics_by_record.get(record.id, [])
        )
        if got_metrics != want_metrics:
            continue
        stored_data = record.data if isinstance(record.data, dict) else {}
        if _canonical_json_value(stored_data) != want_data:
            continue
        if args.localTime is not None and local_time_str(record.occurred_at, tz_name) != args.localTime:
            continue
        return record
    return None


def _social_skip_payload() -> dict[str, Any]:
    return {
        "ok": True,
        "resourceType": "record",
        "applied": False,
        "skipped": True,
        "skippedReason": "pure_social_message",
        "blocks": [],
        "message": (
            "当前用户消息只是问候、感谢或告别，没有新增记录，也没有出卡。"
            "不要声称已经新建、保存或记录；简短自然地回应用户即可。"
        ),
    }


def _duplicate_skip_payload(db: Session, user_id: str, existing: Record) -> dict[str, Any]:
    _kind, full, card, _blocks = _record_artifacts(
        db, user_id, existing, include_blocks=False
    )
    return {
        "ok": True,
        "resourceType": "record",
        "resourceId": existing.id,
        "applied": False,
        "skipped": True,
        "duplicate": True,
        "existing": {
            "recordId": existing.id,
            "version": existing.version,
            "status": existing.status,
        },
        "record": copy.deepcopy(full),
        "card": copy.deepcopy(card),
        "blocks": [],
        "message": (
            "当前用户已有一条完全相同的有效记录，本次未新增记录、未重复出卡。"
            "请直接告诉用户这条记录已经存在；只有用户明确表示这是又一次独立发生的事"
            "并确认要再记时，才按新的要求记录。"
        ),
    }


def _sleep_clarification_payload(local_clock: str) -> dict[str, Any]:
    return {
        "ok": True,
        "resourceType": "record",
        "applied": False,
        "skipped": True,
        "needsClarification": True,
        "skippedReason": "sleep_midnight_ambiguity",
        "blocks": [],
        "message": (
            f"用户本地现在是凌晨 {local_clock}，用户说“昨晚睡了…”可能指刚过去的深夜，也可能指前一夜，"
            "属于跨午夜歧义。本次没有写入记录。请先用一句简短的话确认是哪一晚"
            "（例如：是刚过去的这个深夜，还是前一夜？），在用户确认前不要调用 create_record；"
            "用户确认后再按确认的日期记录。"
        ),
    }


def guard_create_record(
    db: Session,
    user_id: str,
    arguments: Any,
    *,
    user_text: str,
    stamp: datetime,
) -> dict[str, Any] | None:
    """Server-side chat guard for a model-proposed create_record call.

    Returns a non-writing payload when the call must be skipped, otherwise
    ``None`` so the caller runs the regular ``execute_tool`` path.  It never
    persists a record, block or audit row and never mutates existing rows.
    """
    if not isinstance(user_text, str):
        return None
    if is_pure_social_message(user_text):
        return _social_skip_payload()
    parsed: RecordCreateArgs | None = None
    if isinstance(arguments, Mapping):
        try:
            parsed = RecordCreateArgs.model_validate(dict(arguments))
        except ValidationError:
            parsed = None
    if parsed is not None:
        local_clock = _sleep_midnight_clarification_clock(
            db, user_id, parsed, user_text, stamp
        )
        if local_clock is not None:
            return _sleep_clarification_payload(local_clock)
    if not _message_is_non_fact_bearing(user_text):
        return None
    if parsed is None:
        return None
    existing = _find_exact_active_duplicate(db, user_id, parsed, stamp=stamp)
    if existing is None:
        return None
    return _duplicate_skip_payload(db, user_id, existing)


# ---------------------------------------------------------------------------
# Handlers (all run inside execute_tool's transaction, never commit themselves)
# ---------------------------------------------------------------------------
def _handle_list_kinds(
    db: Session,
    user_id: str,
    args: ListRecordKindsArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    kinds = kinds_service.list_compact_kinds(db)
    return {
        "ok": True,
        "resourceType": "record_kinds",
        "kinds": kinds,
        "count": len(kinds),
        "note": (
            "以上只是已登记的记录种类目录/种子，不是可记种类的白名单；"
            "未登记的合法 kind（例如 work_log）也可以用 create_record 按通用记录保存。"
        ),
        "result": {"kinds": kinds},
    }


def _handle_query_records(
    db: Session,
    user_id: str,
    args: QueryRecordsArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    rows, next_cursor = records_service.list_records(
        db,
        user_id,
        kind=args.kind,
        category=args.category,
        occurred_on_from=date.fromisoformat(args.occurredOnFrom) if args.occurredOnFrom else None,
        occurred_on_to=date.fromisoformat(args.occurredOnTo) if args.occurredOnTo else None,
        status=args.status,
        limit=args.limit,
        cursor=args.cursor,
    )
    records: list[dict[str, Any]] = []
    for record in rows:
        _kind, full, card, _blocks = _record_artifacts(
            db, user_id, record, include_blocks=False
        )
        item = {"recordId": record.id, **copy.deepcopy(full), "card": card}
        # Compatibility summary for the rule provider's follow-up edits.
        if full.get("primaryValue") is not None and full.get("primaryUnit"):
            item["primary"] = {
                "value": full["primaryValue"],
                "unit": full["primaryUnit"],
            }
        records.append(item)
    result = {"records": records, "count": len(records), "nextCursor": next_cursor}
    return {
        "ok": True,
        "resourceType": "records",
        "records": records,
        "nextCursor": next_cursor,
        "count": len(records),
        "result": result,
    }


def _handle_query_stats(
    db: Session,
    user_id: str,
    args: QueryStatsArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    query = StatsQuery(
        kind=args.kind,
        category=args.category,
        metric=args.metric,
        aggregation=args.aggregation,
        occurredOnFrom=args.occurredOnFrom,
        occurredOnTo=args.occurredOnTo,
        groupBy=args.groupBy,
        countDistinct=args.countDistinct,
    )
    stats = stats_service.query_stats(db, user_id, query, now=stamp)
    stats_dict = stats.to_dict()
    blocks = blocks_service.build_stats_blocks(stats)
    # Canonical envelopes freshly serialized (defensive copy for the audit row).
    blocks = [copy.deepcopy(block) for block in blocks]
    return {
        "ok": True,
        "resourceType": "stats",
        "stats": stats_dict,
        "result": copy.deepcopy(stats_dict),
        "blocks": blocks,
    }


def _handle_create_record(
    db: Session,
    user_id: str,
    args: RecordCreateArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    payload = RecordCreate(
        kind=args.kind,
        title=args.title,
        # RecordCreate validates the strict YYYY-MM-DD *string* and converts it
        # to a date; passing a date object bypasses that input contract.
        occurred_on=args.occurredOn,
        local_time=args.localTime,
        category=args.category,
        primary_value=Decimal(args.primaryValue) if args.primaryValue is not None else None,
        primary_unit=args.primaryUnit,
        data=copy.deepcopy(args.data),
        metrics=[
            MetricInput(key=metric.key, value=Decimal(metric.value), unit=metric.unit)
            for metric in args.metrics
        ],
    )
    record = records_service.create_record(
        db,
        user_id,
        payload,
        source_message_id=source_message_id,
        reference_time=stamp,
        commit=False,
    )
    _kind, full, card, blocks = _record_artifacts(db, user_id, record)
    return {
        "ok": True,
        "resourceType": "record",
        "resourceId": record.id,
        "applied": True,
        "record": copy.deepcopy(full),
        "card": copy.deepcopy(card),
        "blocks": blocks,
        "result": copy.deepcopy(full),
    }


def _handle_update_record(
    db: Session,
    user_id: str,
    args: UpdateRecordArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    current = records_service.get_record(db, user_id, args.recordId)
    version = args.expectedVersion if args.expectedVersion is not None else current.version
    changes = args.changes
    provided = changes.model_fields_set
    kwargs: dict[str, Any] = {}
    for name in (
        "title",
        "localTime",
        "category",
        "primaryValue",
        "primaryUnit",
        "data",
        "metrics",
    ):
        if name not in provided:
            continue
        value = getattr(changes, name)
        if name == "primaryValue":
            kwargs["primary_value"] = Decimal(value) if value is not None else None
        elif name == "primaryUnit":
            kwargs["primary_unit"] = value
        elif name == "localTime":
            kwargs["local_time"] = value
        elif name == "title":
            kwargs["title"] = value
        elif name == "category":
            kwargs["category"] = value
        elif name == "data":
            kwargs["data"] = copy.deepcopy(value)
        elif name == "metrics":
            kwargs["metrics"] = [
                MetricInput(key=m.key, value=Decimal(m.value), unit=m.unit)
                for m in value
            ]
    if "occurredOn" in provided:
        kwargs["occurred_on"] = changes.occurredOn
    payload = RecordUpdate(expected_version=version, **kwargs)
    updated = records_service.update_record(
        db,
        user_id,
        args.recordId,
        payload,
        reference_time=stamp,
        commit=False,
    )
    _kind, full, card, blocks = _record_artifacts(db, user_id, updated)
    return {
        "ok": True,
        "resourceType": "record",
        "resourceId": updated.id,
        "applied": True,
        "record": copy.deepcopy(full),
        "card": copy.deepcopy(card),
        "blocks": blocks,
        "result": copy.deepcopy(full),
    }


def _handle_void_record(
    db: Session,
    user_id: str,
    args: VoidRecordArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    current = records_service.get_record(db, user_id, args.recordId)
    was_active = current.status == "active"
    updated = records_service.void_record(
        db,
        user_id,
        args.recordId,
        expected_version=args.expectedVersion,
        reason=args.reason,
        commit=False,
        now=stamp,
    )
    _kind, full, card, blocks = _record_artifacts(db, user_id, updated)
    return {
        "ok": True,
        "resourceType": "record",
        "resourceId": updated.id,
        "applied": was_active,
        "record": copy.deepcopy(full),
        "card": copy.deepcopy(card),
        "blocks": blocks,
        "result": copy.deepcopy(full),
    }


def _handle_propose_void(
    db: Session,
    user_id: str,
    args: ProposeVoidArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    if not source_message_id:
        raise APIError(400, "VALIDATION_ERROR", "提议撤销必须关联来源消息", {"sourceMessageId": "缺少来源消息"})
    target_ids: list[str] = []
    expected_versions: dict[str, int] = {}
    titles: list[str] = []
    for record_id in args.recordIds:
        record = records_service.get_record(db, user_id, record_id)
        if record.status != "active":
            raise APIError(
                409,
                "RECORD_ALREADY_VOIDED",
                "所选记录中已有撤销的记录，请重新查询后再试",
            )
        if record.id not in expected_versions:
            target_ids.append(record.id)
            expected_versions[record.id] = record.version
            titles.append(record.title)
    summary = f"将一次撤销 {len(target_ids)} 条记录：{'、'.join(titles)}"[:500]
    payload: dict[str, Any] = {}
    if args.reason:
        payload["reason"] = args.reason
    expires_at = stamp + timedelta(seconds=PENDING_VOID_TTL_SECONDS)
    pending = PendingAction(
        id=new_uuid(),
        user_id=user_id,
        action="batch_void_records",
        source_message_id=source_message_id,
        assistant_message_id=assistant_message_id,
        target_ids=target_ids,
        expected_versions=expected_versions,
        summary=summary,
        payload=payload,
        expires_at=expires_at,
        status="pending",
        version=1,
        created_at=stamp,
        updated_at=stamp,
    )
    db.add(pending)
    db.flush()
    confirm = blocks_service.confirm_props(pending, now=stamp)
    block = blocks_service.wrap_block("confirm", confirm)
    result = {
        "confirmId": pending.id,
        "confirm": copy.deepcopy(confirm),
        "targetIds": list(target_ids),
        "expiresAt": format_utc(pending.expires_at),
    }
    return {
        "ok": True,
        "resourceType": "pending_action",
        "resourceId": pending.id,
        "confirmId": pending.id,
        "confirm": copy.deepcopy(confirm),
        "targetIds": list(target_ids),
        "expiresAt": format_utc(pending.expires_at),
        "blocks": [block],
        "result": result,
    }


def _handle_schedule_notification(
    db: Session,
    user_id: str,
    args: ScheduleNotificationArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    if not source_message_id:
        raise APIError(400, "VALIDATION_ERROR", "设置提醒必须关联来源消息", {"sourceMessageId": "缺少来源消息"})
    notification, deferred = notifications_service.schedule_notification(
        db,
        user_id,
        title=args.title,
        body=args.body or "",
        deliver_on=date.fromisoformat(args.deliverOn),
        local_time=args.localTime,
        source_message_id=source_message_id,
        dedupe_key=_dedupe_key("schedule_notification", user_id, idempotency_key or new_uuid()),
        assistant_message_id=assistant_message_id,
        now=stamp,
    )
    return _notification_result(notification, now=stamp, deferred=deferred)


def _handle_update_notification(
    db: Session,
    user_id: str,
    args: UpdateNotificationArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    current = notifications_service.get_notification(db, user_id, args.notificationId)
    version = args.expectedVersion if args.expectedVersion is not None else current.version
    changes = args.changes.model_dump(by_alias=True, exclude_unset=True)
    notification, deferred = notifications_service.update_notification(
        db,
        user_id,
        args.notificationId,
        changes=changes,
        expected_version=version,
        now=stamp,
    )
    return _notification_result(notification, now=stamp, deferred=deferred)


def _handle_cancel_notification(
    db: Session,
    user_id: str,
    args: CancelNotificationArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    updated = notifications_service.cancel_notification(
        db,
        user_id,
        args.notificationId,
        expected_version=args.expectedVersion,
        now=stamp,
    )
    return _notification_result(updated, now=stamp, deferred=False)


def _handle_list_notifications(
    db: Session,
    user_id: str,
    args: ListNotificationsArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    rows, unread = notifications_service.list_notifications(
        db,
        user_id,
        limit=args.limit,
        status=args.status,
        now=stamp,
    )
    views = [
        notifications_service.notification_view(row, now=stamp) for row in rows
    ]
    result = {"notifications": views, "unreadCount": unread}
    return {
        "ok": True,
        "resourceType": "notifications",
        "notifications": views,
        "unreadCount": unread,
        "result": copy.deepcopy(result),
    }


def _goal_tool_result(
    db: Session,
    user_id: str,
    goal: Any,
    *,
    stamp: datetime,
) -> dict[str, Any]:
    """Shared success payload for create_goal/update_goal (view + one card)."""
    view = goals_service.goal_view(db, goal, now=stamp)
    blocks = [blocks_service.build_goal_card_block(view)]
    return {
        "ok": True,
        "resourceType": "goal",
        "resourceId": goal.id,
        "applied": True,
        "goal": copy.deepcopy(view),
        "blocks": blocks,
        "result": copy.deepcopy(view),
    }


def _handle_create_goal(
    db: Session,
    user_id: str,
    args: CreateGoalArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    goal = goals_service.create_goal(db, user_id, args, now=stamp, commit=False)
    return _goal_tool_result(db, user_id, goal, stamp=stamp)


def _handle_list_goals(
    db: Session,
    user_id: str,
    args: ListGoalsArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    views = goals_service.list_goal_views(
        db, user_id, status=args.status, now=stamp
    )
    result = {"goals": views, "count": len(views)}
    return {
        "ok": True,
        "resourceType": "goals",
        "goals": views,
        "count": len(views),
        "result": copy.deepcopy(result),
    }


def _handle_update_goal(
    db: Session,
    user_id: str,
    args: UpdateGoalArgs,
    *,
    stamp: datetime,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    current = goals_service.get_goal(db, user_id, args.goalId)
    version = args.expectedVersion if args.expectedVersion is not None else current.version
    data = args.model_dump(mode="json", exclude_unset=True, by_alias=True)
    data.pop("goalId", None)
    data["expectedVersion"] = version
    payload = GoalUpdate.model_validate(data)
    updated = goals_service.update_goal(
        db, user_id, args.goalId, payload, now=stamp, commit=False
    )
    return _goal_tool_result(db, user_id, updated, stamp=stamp)


Handler = Callable[..., dict[str, Any]]

TOOL_HANDLERS: dict[str, Handler] = {
    "list_record_kinds": _handle_list_kinds,
    "query_records": _handle_query_records,
    "query_stats": _handle_query_stats,
    "create_record": _handle_create_record,
    "update_record": _handle_update_record,
    "void_record": _handle_void_record,
    "propose_void_records": _handle_propose_void,
    "schedule_notification": _handle_schedule_notification,
    "update_notification": _handle_update_notification,
    "cancel_notification": _handle_cancel_notification,
    "list_notifications": _handle_list_notifications,
    "create_goal": _handle_create_goal,
    "list_goals": _handle_list_goals,
    "update_goal": _handle_update_goal,
}


def _find_execution(
    db: Session, user_id: str, tool_name: str, idempotency_key: str
) -> ToolExecution | None:
    return db.scalar(
        select(ToolExecution).where(
            ToolExecution.user_id == user_id,
            ToolExecution.tool_name == tool_name,
            ToolExecution.idempotency_key == idempotency_key,
        )
    )


def _replayed_payload(existing: ToolExecution, arguments_hash: str) -> dict[str, Any]:
    if existing.arguments_hash != arguments_hash:
        return _error_payload(
            "TOOL_IDEMPOTENCY_CONFLICT",
            "重复的幂等键对应了不同的操作，请刷新后重试",
            status_code=409,
        )
    if existing.status == "succeeded":
        stored = existing.result_payload
        if isinstance(stored, Mapping) and stored.get("ok") is True:
            return copy.deepcopy(dict(stored))
        return _error_payload(
            "TOOL_RESULT_UNAVAILABLE", "之前的操作结果无法重放，请重新查询当前状态", status_code=409
        )
    if existing.status == "pending":
        return _error_payload(
            "TOOL_IN_PROGRESS", "该操作正在处理中，请稍后重试", status_code=409
        )
    return _error_payload(
        "TOOL_PREVIOUSLY_FAILED",
        "该幂等键对应的操作此前未成功，请使用新的幂等键重试",
        status_code=409,
    )


def _write_tool(
    db: Session,
    *,
    user_id: str,
    tool_name: str,
    args: ToolArgs,
    handler: Handler,
    idempotency_key: Any,
    source_message_id: str | None,
    assistant_message_id: str | None,
    stamp: datetime,
) -> dict[str, Any]:
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        return _error_payload(
            "INVALID_IDEMPOTENCY_KEY", "写操作缺少有效的幂等键", status_code=400
        )
    key = idempotency_key.strip()
    if len(key) > MAX_KEY_LENGTH:
        return _error_payload(
            "INVALID_IDEMPOTENCY_KEY", "幂等键长度超出限制", status_code=400
        )
    arguments_hash = _canonical_hash(tool_name, args)
    existing = _find_execution(db, user_id, tool_name, key)
    if existing is not None:
        return _replayed_payload(existing, arguments_hash)
    try:
        result = handler(
            db,
            user_id,
            args,
            stamp=stamp,
            source_message_id=source_message_id,
            assistant_message_id=assistant_message_id,
            idempotency_key=key,
        )
        # Defensive: result payload must be JSON-serializable before audit.
        json.dumps(result, ensure_ascii=False, allow_nan=False)
        execution = ToolExecution(
            id=new_uuid(),
            user_id=user_id,
            assistant_message_id=assistant_message_id,
            tool_name=tool_name,
            idempotency_key=key,
            arguments_hash=arguments_hash,
            arguments_summary=_safe_summary(tool_name, args),
            status="succeeded",
            result_resource_type=result.get("resourceType"),
            result_resource_id=result.get("resourceId"),
            result_payload=copy.deepcopy(result),
            error_code=None,
            error_message=None,
            created_at=stamp,
            updated_at=stamp,
        )
        db.add(execution)
        db.flush()
        db.commit()
        return copy.deepcopy(result)
    except APIError as exc:
        db.rollback()
        return _api_error_payload(exc)
    except IntegrityError:
        db.rollback()
        existing = _find_execution(db, user_id, tool_name, key)
        if existing is not None:
            return _replayed_payload(existing, arguments_hash)
        logger.warning("tool write integrity failure tool=%s", tool_name)
        return _error_payload(
            "TOOL_EXECUTION_FAILED", "操作没有完成，请稍后重试", status_code=409
        )
    except Exception as exc:
        # Never store a failed audit row, never expose raw internal/provider data.
        db.rollback()
        logger.warning("tool write failed tool=%s error=%s", tool_name, type(exc).__name__)
        return _error_payload(
            "TOOL_EXECUTION_FAILED", "操作没有完成，请稍后重试", status_code=500
        )


def execute_tool(
    db: Session,
    user_id: str,
    tool_name: str,
    arguments: Mapping[str, Any] | None,
    *,
    source_message_id: str | None = None,
    assistant_message_id: str | None = None,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate and execute one model-proposed tool call.

    Always returns a JSON-serializable dict.  Read failures return ``ok=False``;
    write failures roll back and leave no successful ToolExecution row.
    """
    if not isinstance(tool_name, str) or tool_name not in TOOL_MODELS:
        return _error_payload("UNKNOWN_TOOL", "未知工具，无法执行")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        return _error_payload(
            "INVALID_ARGUMENTS", "工具参数必须是 JSON 对象", status_code=400
        )
    model_cls = TOOL_MODELS[tool_name]
    try:
        args = model_cls.model_validate(dict(arguments))
    except ValidationError as exc:
        fields = _field_errors(exc)
        return {
            "ok": False,
            "error": {
                "code": "INVALID_ARGUMENTS",
                "message": "工具参数校验失败",
                "fields": fields,
                "statusCode": 400,
            },
            "resourceType": "validation_error",
        }
    except Exception:
        return _error_payload(
            "INVALID_ARGUMENTS", "工具参数校验失败", status_code=400
        )

    stamp = _normalize_now(now)
    handler = TOOL_HANDLERS[tool_name]
    if tool_name in WRITE_TOOLS:
        return _write_tool(
            db,
            user_id=user_id,
            tool_name=tool_name,
            args=args,
            handler=handler,
            idempotency_key=idempotency_key,
            source_message_id=source_message_id,
            assistant_message_id=assistant_message_id,
            stamp=stamp,
        )
    try:
        return handler(
            db,
            user_id,
            args,
            stamp=stamp,
            source_message_id=source_message_id,
            assistant_message_id=assistant_message_id,
            idempotency_key=idempotency_key,
        )
    except APIError as exc:
        db.rollback()
        return _api_error_payload(exc)
    except Exception:
        db.rollback()
        logger.warning("tool read failed tool=%s", tool_name)
        return _error_payload(
            "TOOL_EXECUTION_FAILED", "读取没有完成，请稍后重试", status_code=500
        )


__all__ = [
    "TOOL_SPECS",
    "TOOLS",
    "TOOL_MODELS",
    "TOOL_HANDLERS",
    "TOOL_SPEC_BY_NAME",
    "WRITE_TOOLS",
    "create_record_fingerprint",
    "get_tool_specs",
    "guard_create_record",
    "is_pure_social_message",
    "execute_tool",
]
