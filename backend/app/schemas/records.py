from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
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

KIND_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
METRIC_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
UNIT_CODE_PATTERN = r"^[A-Za-z][A-Za-z0-9_./-]{0,31}$"
DECIMAL_STRING_PATTERN = re.compile(r"^[+-]?\d{1,14}(?:\.\d{1,6})?$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

MAX_DATA_BYTES = 16 * 1024
MAX_DATA_DEPTH = 8
MAX_DATA_NODES = 2000
MAX_METRICS = 24


def parse_decimal_string(value: Any, *, field: str = "value") -> Decimal:
    """Accept only decimal strings (or Decimal) with at most 6 fractional digits."""
    if isinstance(value, bool) or isinstance(value, (int, float)):
        raise ValueError(f"{field} 必须是十进制字符串")
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not DECIMAL_STRING_PATTERN.fullmatch(text):
            raise ValueError(f"{field} 必须是有限十进制字符串，最多 6 位小数")
        try:
            parsed = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"{field} 不是有效的十进制数") from None
    else:
        raise ValueError(f"{field} 必须是十进制字符串")
    if not parsed.is_finite():
        raise ValueError(f"{field} 必须是有限十进制数")
    if abs(parsed) >= Decimal("100000000000000"):  # 14 integer digits
        raise ValueError(f"{field} 超出 DECIMAL(20,6) 范围")
    return parsed


def canonical_decimal_str(value: Decimal | None) -> str | None:
    """Plain decimal string without exponent or insignificant trailing zeros."""
    if value is None:
        return None
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    if value == 0:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _parse_date_value(value: Any, *, field: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, str):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 字符串")
    if not DATE_PATTERN.fullmatch(value):
        raise ValueError(f"{field} 必须是 YYYY-MM-DD 字符串")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field} 不是有效日期") from None


def validate_json_object(value: Any, *, field: str = "data") -> dict[str, Any]:
    """Validate that data is a bounded, JSON-serializable, finite object."""
    if not isinstance(value, dict):
        raise ValueError(f"{field} 必须是 JSON 对象")
    nodes = 0

    def walk(node: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_DATA_NODES or depth > MAX_DATA_DEPTH:
            raise ValueError(f"{field} 结构过深或过大")
        if node is None or isinstance(node, (str, bool, int)):
            return
        if isinstance(node, float):
            if not math.isfinite(node):
                raise ValueError(f"{field} 不能包含 NaN 或 Infinity")
            return
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
            return
        if isinstance(node, dict):
            for key, item in node.items():
                if not isinstance(key, str):
                    raise ValueError(f"{field} 的对象键必须是字符串")
                walk(item, depth + 1)
            return
        raise ValueError(f"{field} 只能包含 JSON 可序列化值")

    walk(value, 1)
    import json

    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise ValueError(f"{field} 必须是可序列化的 JSON 对象") from None
    if len(encoded) > MAX_DATA_BYTES:
        raise ValueError(f"{field} 序列化后不能超过 16KB")
    return value


class RecordInputModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        alias_generator=to_camel,
        populate_by_name=True,
    )


_KindStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=KIND_CODE_PATTERN),
]
_MetricKeyStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=METRIC_KEY_PATTERN),
]
_UnitStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=32, pattern=UNIT_CODE_PATTERN),
]
_TitleStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]
_CategoryStr = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]


class MetricInput(RecordInputModel):
    key: _MetricKeyStr
    value: Decimal
    unit: _UnitStr

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, value: Any) -> Decimal:
        return parse_decimal_string(value, field="metrics.value")


class RecordCreate(RecordInputModel):
    kind: _KindStr
    title: _TitleStr
    occurred_on: date
    local_time: str | None = None
    category: str | None = None
    primary_value: Decimal | None = None
    primary_unit: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    metrics: list[MetricInput] = Field(default_factory=list, max_length=MAX_METRICS)

    @field_validator("occurred_on", mode="before")
    @classmethod
    def _validate_occurred_on(cls, value: Any) -> date:
        return _parse_date_value(value, field="occurredOn")

    @field_validator("local_time", mode="before")
    @classmethod
    def _validate_local_time(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not TIME_PATTERN.fullmatch(value.strip()):
            raise ValueError("localTime 必须是 HH:mm 格式")
        return value.strip()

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

    @field_validator("primary_value", mode="before")
    @classmethod
    def _validate_primary_value(cls, value: Any) -> Decimal | None:
        if value is None:
            return None
        return parse_decimal_string(value, field="primaryValue")

    @field_validator("primary_unit", mode="before")
    @classmethod
    def _validate_primary_unit(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not re.fullmatch(UNIT_CODE_PATTERN, value.strip()):
            raise ValueError("primaryUnit 必须是合法的单位代码")
        return value.strip()

    @field_validator("data", mode="before")
    @classmethod
    def _validate_data(cls, value: Any) -> dict[str, Any]:
        if value is None:
            value = {}
        return validate_json_object(value, field="data")

    @model_validator(mode="after")
    def _validate_metrics(self) -> RecordCreate:
        keys = [metric.key for metric in self.metrics]
        if len(keys) != len(set(keys)):
            raise ValueError("metrics 中不能出现重复的 key")
        return self


class RecordUpdate(RecordInputModel):
    expected_version: Annotated[int, Field(strict=True, ge=1)]
    title: _TitleStr | None = None
    occurred_on: date | None = None
    local_time: str | None = None
    category: str | None = None
    primary_value: Decimal | None = None
    primary_unit: str | None = None
    data: dict[str, Any] | None = None
    metrics: list[MetricInput] | None = Field(default=None, max_length=MAX_METRICS)

    @field_validator("occurred_on", mode="before")
    @classmethod
    def _validate_occurred_on(cls, value: Any) -> date | None:
        if value is None:
            return None
        return _parse_date_value(value, field="occurredOn")

    @field_validator("local_time", mode="before")
    @classmethod
    def _validate_local_time(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not TIME_PATTERN.fullmatch(value.strip()):
            raise ValueError("localTime 必须是 HH:mm 格式")
        return value.strip()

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

    @field_validator("primary_value", mode="before")
    @classmethod
    def _validate_primary_value(cls, value: Any) -> Decimal | None:
        if value is None:
            return None
        return parse_decimal_string(value, field="primaryValue")

    @field_validator("primary_unit", mode="before")
    @classmethod
    def _validate_primary_unit(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not re.fullmatch(UNIT_CODE_PATTERN, value.strip()):
            raise ValueError("primaryUnit 必须是合法的单位代码")
        return value.strip()

    @field_validator("data", mode="before")
    @classmethod
    def _validate_data(cls, value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        return validate_json_object(value, field="data")

    @model_validator(mode="after")
    def _validate_present_types(self) -> RecordUpdate:
        fields = self.model_fields_set
        for name, label in (
            ("title", "title"),
            ("occurred_on", "occurredOn"),
            ("data", "data"),
            ("metrics", "metrics"),
        ):
            if name in fields and getattr(self, name) is None:
                raise ValueError(f"{label} 不能为 null")
        if self.metrics is not None:
            keys = [metric.key for metric in self.metrics]
            if len(keys) != len(set(keys)):
                raise ValueError("metrics 中不能出现重复的 key")
        return self


class VoidRecordRequest(RecordInputModel):
    expected_version: Annotated[int | None, Field(strict=True, ge=1)] = None
    reason: Annotated[str | None, StringConstraints(strip_whitespace=True, max_length=200)] = None

    @field_validator("reason", mode="before")
    @classmethod
    def _validate_reason(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("reason 必须是短文本")
        text = value.strip()
        return text[:200] if text else None


ActionStyle = Literal["default", "primary", "danger"]
