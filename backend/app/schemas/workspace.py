import re
from datetime import UTC, date, datetime
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_serializer,
    field_validator,
    model_serializer,
)
from pydantic.alias_generators import to_camel

WORKSPACE_VERSION = 3

_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}"
    r"(?::\d{2}(?:\.\d{1,6})?)?"
    r"(?:[Zz]|[+-]\d{2}:?\d{2})?$"
)


def _parse_required_date(value: Any) -> date:
    if isinstance(value, datetime):
        raise ValueError("日期必须是 YYYY-MM-DD 字符串")
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not _DATE_PATTERN.fullmatch(value):
        raise ValueError("日期必须是 YYYY-MM-DD 字符串")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("日期无效") from None


def _parse_optional_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    return _parse_required_date(value)


def _parse_required_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and _DATETIME_PATTERN.fullmatch(value):
        normalized = value[:-1] + "+00:00" if value[-1] in {"Z", "z"} else value
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            raise ValueError("时间必须是有效的 ISO 8601 字符串") from None
    else:
        raise ValueError("时间必须是 ISO 8601 字符串")

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).replace(tzinfo=None)


def _parse_optional_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    return _parse_required_datetime(value)


def _format_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


class WorkspaceInputModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        alias_generator=to_camel,
        populate_by_name=False,
    )


class WorkspaceGoalInput(WorkspaceInputModel):
    id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    ]
    title: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
    ]
    why: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=5000),
    ] = ""
    target_date: date | None = None
    progress: Annotated[int, Field(strict=True, ge=0, le=100)] = 0
    next_action: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=100),
    ] = ""
    created_at: datetime

    @field_validator("target_date", mode="before")
    @classmethod
    def validate_target_date(cls, value: Any) -> date | None:
        return _parse_optional_date(value)

    @field_validator("created_at", mode="before")
    @classmethod
    def validate_created_at(cls, value: Any) -> datetime:
        return _parse_required_datetime(value)


class WorkspaceActionInput(WorkspaceInputModel):
    id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    ]
    title: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
    ]
    date: date
    goal_id: str | None = None
    completed: StrictBool = False
    completed_at: datetime | None = None
    is_daily_focus: StrictBool = False
    from_goal_next_action: StrictBool = False
    created_at: datetime

    @field_validator("date", mode="before")
    @classmethod
    def validate_date(cls, value: Any) -> date:
        return _parse_required_date(value)

    @field_validator("goal_id", mode="before")
    @classmethod
    def validate_goal_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("goalId 必须是字符串")
        trimmed = value.strip()
        return trimmed or None

    @field_validator("completed_at", mode="before")
    @classmethod
    def validate_completed_at(cls, value: Any) -> datetime | None:
        return _parse_optional_datetime(value)

    @field_validator("created_at", mode="before")
    @classmethod
    def validate_created_at(cls, value: Any) -> datetime:
        return _parse_required_datetime(value)


class WorkspaceReflectionInput(WorkspaceInputModel):
    date: date
    win: Annotated[str, StringConstraints(max_length=5000)] = ""
    lesson: Annotated[str, StringConstraints(max_length=5000)] = ""
    next_step: Annotated[str, StringConstraints(max_length=5000)] = ""

    @field_validator("date", mode="before")
    @classmethod
    def validate_date(cls, value: Any) -> date:
        return _parse_required_date(value)


class WorkspacePutRequest(WorkspaceInputModel):
    base_revision: Annotated[int, Field(strict=True, ge=0)]
    goals: list[WorkspaceGoalInput]
    actions: list[WorkspaceActionInput]
    reflections: list[WorkspaceReflectionInput]


class WorkspaceOutputModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
        serialize_by_alias=True,
    )


class WorkspaceGoalResponse(WorkspaceOutputModel):
    id: str
    title: str
    why: str
    target_date: date | None = None
    progress: int
    created_at: datetime
    next_action: str

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        return _format_utc(value) or ""

    @model_serializer(mode="wrap")
    def serialize_without_none(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        return {key: value for key, value in data.items() if value is not None}


class WorkspaceActionResponse(WorkspaceOutputModel):
    id: str
    title: str
    date: date
    goal_id: str | None = None
    completed: bool
    created_at: datetime
    completed_at: datetime | None = None
    is_daily_focus: bool
    from_goal_next_action: bool

    @field_serializer("created_at", "completed_at")
    def serialize_datetime(self, value: datetime | None) -> str | None:
        return _format_utc(value)

    @model_serializer(mode="wrap")
    def serialize_without_none(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        return {key: value for key, value in data.items() if value is not None}


class WorkspaceReflectionResponse(WorkspaceOutputModel):
    date: date
    win: str
    lesson: str
    next_step: str
    updated_at: datetime

    @field_serializer("updated_at")
    def serialize_updated_at(self, value: datetime) -> str:
        return _format_utc(value) or ""


class WorkspaceSnapshotResponse(WorkspaceOutputModel):
    version: int = WORKSPACE_VERSION
    revision: int
    updated_at: datetime | None = None
    goals: list[WorkspaceGoalResponse] = Field(default_factory=list)
    actions: list[WorkspaceActionResponse] = Field(default_factory=list)
    reflections: list[WorkspaceReflectionResponse] = Field(default_factory=list)

    @field_serializer("updated_at")
    def serialize_updated_at(self, value: datetime | None) -> str | None:
        return _format_utc(value)


class WorkspaceResponse(BaseModel):
    data: WorkspaceSnapshotResponse
