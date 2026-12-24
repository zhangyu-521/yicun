"""Stable, dependency-free data contracts for the server-side AI layer.

The chat orchestration layer only talks to :class:`ModelProvider` in terms of
``ModelMessage`` / ``ToolSpec`` / ``ModelTurn``.  A real LLM provider and the
local deterministic fallback implement exactly the same interface.

Tool arguments are *model supplied proposals* only.  They never contain
``userId``, ``sourceMessageId``, idempotency keys, initial ``status`` or
initial ``version``; those are injected and validated by trusted services.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

JSON = Any
JsonDict = dict[str, Any]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class ProviderError(Exception):
    """Base class for every model-provider failure.

    Messages are safe to show to the user / persist in a non-sensitive log:
    they never contain API keys, authorization headers or raw provider bodies.
    """

    code = "AI_PROVIDER_ERROR"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool | None = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        if retryable is not None:
            self.retryable = retryable
        super().__init__(message)


class ProviderConfigurationError(ProviderError):
    """The provider is not configured (for example an empty API key)."""

    code = "AI_PROVIDER_NOT_CONFIGURED"
    retryable = False


class ProviderTimeoutError(ProviderError):
    """The upstream model service did not answer within the timeout."""

    code = "AI_PROVIDER_TIMEOUT"
    retryable = True


class ProviderConnectionError(ProviderError):
    """The upstream model service could not be reached."""

    code = "AI_PROVIDER_UNAVAILABLE"
    retryable = True


class ProviderHTTPError(ProviderError):
    """The upstream model service answered with a non-2xx HTTP status."""

    code = "AI_PROVIDER_HTTP_ERROR"

    def __init__(
        self, message: str, *, status_code: int, retryable: bool | None = None
    ) -> None:
        # ``None`` keeps the subclass's class-level retryable flag, so
        # ProviderRateLimitError (retryable=True) is not accidentally reset to
        # the base HTTP error's non-retryable default.
        super().__init__(message, status_code=status_code, retryable=retryable)


class ProviderAuthenticationError(ProviderHTTPError):
    """Authentication / authorization with the model service failed."""

    code = "AI_PROVIDER_AUTH_ERROR"


class ProviderRateLimitError(ProviderHTTPError):
    """The upstream model service is rate limiting the server."""

    code = "AI_PROVIDER_RATE_LIMITED"
    retryable = True


class ProviderResponseError(ProviderError):
    """The upstream response was not valid JSON or not a valid chat completion."""

    code = "AI_PROVIDER_BAD_RESPONSE"
    retryable = False


# ---------------------------------------------------------------------------
# Messages, tools, turns
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class ToolCall:
    """One function/tool call requested by the model.

    ``arguments`` is always a plain ``dict`` (already JSON-decoded, never a raw
    JSON string).  ``id`` is unique inside one :class:`ModelTurn`.
    """

    id: str
    name: str
    arguments: JsonDict = field(default_factory=dict)

    def to_openai(self) -> JsonDict:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False, separators=(",", ":")),
            },
        }

    def to_message_dict(self) -> JsonDict:
        """Shape used when this call is echoed back as an assistant message."""

        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [self.to_openai()],
        }


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Provider-neutral definition of a callable tool.

    ``parameters`` is a JSON Schema object (normally ``{"type": "object",
    "properties": {...}, "required": [...]}``).  Use :meth:`to_openai` to turn
    it into the OpenAI Chat Completions ``tools`` entry.
    """

    name: str
    description: str = ""
    parameters: Mapping[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("ToolSpec.name must be a non-empty string")
        if not isinstance(self.description, str):
            raise ValueError("ToolSpec.description must be a string")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("ToolSpec.parameters must be a JSON Schema object")

    def to_openai(self) -> JsonDict:
        """Return the OpenAI function-tool schema for this tool."""

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": dict(self.parameters),
            },
        }

    to_openai_tool = to_openai

    @classmethod
    def from_openai(cls, tool: Mapping[str, Any]) -> "ToolSpec":
        """Build a ToolSpec from an existing OpenAI ``{"type":"function",...}`` entry."""

        if isinstance(tool, ToolSpec):
            return tool
        function = tool.get("function") if isinstance(tool, Mapping) else None
        if not isinstance(function, Mapping):
            raise ValueError("OpenAI tool must contain a 'function' object")
        return cls(
            name=str(function.get("name", "")),
            description=str(function.get("description", "") or ""),
            parameters=function.get("parameters") or {"type": "object", "properties": {}},
        )


def tool_to_openai(tool: ToolSpec | Mapping[str, Any]) -> JsonDict:
    """Serialize a ToolSpec (or a plain mapping) into OpenAI ``tools`` format."""

    if isinstance(tool, ToolSpec):
        return tool.to_openai()
    if isinstance(tool, Mapping):
        if tool.get("type") == "function" and isinstance(tool.get("function"), Mapping):
            return dict(tool)
        if "name" in tool:
            return ToolSpec(
                name=str(tool["name"]),
                description=str(tool.get("description", "") or ""),
                parameters=tool.get("parameters") or {"type": "object", "properties": {}},
            ).to_openai()
    raise ProviderConfigurationError("工具定义无效，无法发送给模型服务")


@dataclass(slots=True)
class ModelMessage:
    """One message sent to the model.

    Roles:
      * ``system`` / ``user``: plain text ``content``.
      * ``assistant``: text plus optional ``tool_calls``.
      * ``tool``: JSON string result in ``content`` and the matching
        ``tool_call_id``.

    Chat history persisted for display (``user`` / ``assistant`` text and
    canonical blocks) should be projected to these fields; block props are not
    resent verbatim.
    """

    role: str
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None

    def __post_init__(self) -> None:
        self.role = str(self.role).lower()
        if self.role not in {"system", "user", "assistant", "tool"}:
            raise ValueError(f"Unsupported message role: {self.role!r}")
        if self.content is None:
            self.content = ""
        if not isinstance(self.content, str):
            raise ValueError("ModelMessage.content must be a string")
        if self.tool_calls is None:
            self.tool_calls = []
        self.tool_calls = [
            call if isinstance(call, ToolCall) else _coerce_tool_call(call)
            for call in self.tool_calls
        ]

    def to_openai(self) -> JsonDict:
        """Return the wire shape for OpenAI-compatible Chat Completions."""

        payload: JsonDict = {"role": self.role, "content": self.content}
        if self.role == "assistant":
            if self.tool_calls:
                payload["tool_calls"] = [call.to_openai() for call in self.tool_calls]
            return payload
        if self.role == "tool":
            if not self.tool_call_id:
                raise ProviderConfigurationError("工具结果消息缺少 tool_call_id")
            payload["tool_call_id"] = self.tool_call_id
            if self.name:
                payload["name"] = self.name
            return payload
        return payload

    @classmethod
    def tool_result(cls, tool_call_id: str, result: Any) -> "ModelMessage":
        """Create a role=tool message whose content is canonical JSON text."""

        if isinstance(result, str):
            content = result
        else:
            content = json.dumps(result, ensure_ascii=False, default=str)
        return cls(role="tool", tool_call_id=tool_call_id, content=content)


def _coerce_tool_call(call: ToolCall | Mapping[str, Any]) -> ToolCall:
    if isinstance(call, ToolCall):
        return call
    if not isinstance(call, Mapping):
        raise ValueError("Tool call must be a ToolCall or mapping")
    # Accept either flat {id,name,arguments} or OpenAI {id,type,function:{...}}.
    function = call.get("function")
    if isinstance(function, Mapping):
        raw_args = function.get("arguments", {})
        name = str(function.get("name", ""))
    else:
        raw_args = call.get("arguments", {})
        name = str(call.get("name", ""))
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError as exc:
            raise ProviderResponseError("模型工具调用参数不是合法 JSON") from None
        raw_args = parsed
    if not isinstance(raw_args, Mapping):
        raise ProviderResponseError("模型工具调用参数必须是 JSON 对象")
    return ToolCall(id=str(call.get("id") or ""), name=name, arguments=dict(raw_args))


def coerce_message(message: ModelMessage | Mapping[str, Any] | Any) -> ModelMessage:
    """Accept a ModelMessage, mapping (snake_case/camelCase) or simple object."""

    if isinstance(message, ModelMessage):
        return message
    if isinstance(message, Mapping):
        content = message.get("content", "")
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False, default=str)
        calls = message.get("tool_calls") or message.get("toolCalls") or []
        return ModelMessage(
            role=str(message.get("role", "")),
            content=content,
            tool_calls=[_coerce_tool_call(call) for call in calls],
            tool_call_id=message.get("tool_call_id") or message.get("toolCallId"),
            name=message.get("name"),
        )
    return ModelMessage(
        role=str(getattr(message, "role", "")),
        content=str(getattr(message, "content", "") or ""),
        tool_calls=list(getattr(message, "tool_calls", None) or []),
        tool_call_id=getattr(message, "tool_call_id", None),
        name=getattr(message, "name", None),
    )


@dataclass(slots=True)
class ModelTurn:
    """One assistant turn returned by a provider.

    Either ``text`` or ``tool_calls`` (usually both together are allowed) is
    present.  ``raw`` keeps the provider response for local debugging only and
    must never be persisted or shown to the user.

    ``usage`` holds only whitelisted numeric token counters extracted from the
    provider response (for example ``prompt_tokens`` / ``completion_tokens`` /
    ``total_tokens``).  It never carries raw response text and is safe to log.
    """

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    raw: Any = field(default=None, repr=False, compare=False)
    usage: dict[str, int] | None = None

    def __post_init__(self) -> None:
        if self.text is None:
            self.text = ""
        self.tool_calls = [
            call if isinstance(call, ToolCall) else _coerce_tool_call(call)
            for call in (self.tool_calls or [])
        ]

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


# ---------------------------------------------------------------------------
# Time context
# ---------------------------------------------------------------------------
_DEFAULT_TIMEZONE = "Asia/Shanghai"
_SHANGHAI_NAMES = {
    "Asia/Shanghai",
    "Asia/Chongqing",
    "Asia/Harbin",
    "Asia/Hong_Kong",
    "Asia/Macau",
    "Asia/Taipei",
    "PRC",
}


def resolve_timezone(name: str | None):
    """Best-effort IANA resolution without requiring the optional tzdata package.

    Windows Python does not always ship an IANA database.  The P0 business
    timezone ``Asia/Shanghai`` falls back to a fixed +08:00 zone; UTC and a
    few aliases are also handled.  Unknown names fall back to +08:00 so date
    arithmetic (which only uses the supplied local ``today``) stays stable.
    """

    candidate = (name or _DEFAULT_TIMEZONE).strip() or _DEFAULT_TIMEZONE
    try:
        return ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        if candidate.upper() in {"UTC", "ETC/UTC", "GMT", "Z"}:
            return timezone.utc
        if candidate in _SHANGHAI_NAMES or candidate.startswith("Asia/"):
            return timezone(timedelta(hours=8), "Asia/Shanghai")
        return timezone(timedelta(hours=8), "Asia/Shanghai")


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("empty date")
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
        # Also accept slash separated dates.
        for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
    raise ValueError(f"invalid date: {value!r}")


def _parse_now(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None
    return None


@dataclass(frozen=True, slots=True)
class ModelContext:
    """Trusted time / user context supplied by the server, never by the model.

    ``today`` is the user's *local* calendar date (``YYYY-MM-DD``) and
    ``timezone`` is their IANA timezone.  ``now`` is an optional aware local
    timestamp (or ISO string); when omitted the clock is not needed by the
    rule fallback for date arithmetic.  ``extra`` carries optional server
    context such as notification preferences or known catalog info.
    """

    today: date
    timezone: str = _DEFAULT_TIMEZONE
    now: datetime | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "today", _parse_date(self.today))
        tz_name = str(self.timezone or _DEFAULT_TIMEZONE).strip() or _DEFAULT_TIMEZONE
        object.__setattr__(self, "timezone", tz_name)
        parsed_now = _parse_now(self.now)
        if parsed_now is not None:
            tz = resolve_timezone(tz_name)
            if parsed_now.tzinfo is None:
                parsed_now = parsed_now.replace(tzinfo=tz)
            else:
                parsed_now = parsed_now.astimezone(tz)
        object.__setattr__(self, "now", parsed_now)
        object.__setattr__(self, "extra", dict(self.extra or {}))

    @classmethod
    def from_now(
        cls,
        timezone_name: str = _DEFAULT_TIMEZONE,
        now: datetime | None = None,
        **extra: Any,
    ) -> "ModelContext":
        """Build context from a UTC/aware ``now`` (defaults to system clock)."""

        tz = resolve_timezone(timezone_name)
        if now is None:
            current = datetime.now(tz)
        elif now.tzinfo is None:
            current = now.replace(tzinfo=timezone.utc).astimezone(tz)
        else:
            current = now.astimezone(tz)
        return cls(today=current.date(), timezone=timezone_name, now=current, extra=extra)

    @property
    def local_time(self) -> dt_time | None:
        return self.now.timetz().replace(tzinfo=None) if self.now is not None else None

    def to_dict(self) -> JsonDict:
        return {
            "today": self.today.isoformat(),
            "timezone": self.timezone,
            "now": self.now.isoformat() if self.now is not None else None,
            "extra": dict(self.extra),
        }


def coerce_context(context: ModelContext | Mapping[str, Any] | Any | None) -> ModelContext:
    """Normalize ModelContext / mapping / object into :class:`ModelContext`.

    Mapping keys accepted (camelCase and snake_case):
      * ``today`` / ``localToday`` / ``localDate`` / ``todayDate``
      * ``timezone`` / ``timeZone`` / ``userTimezone`` / ``tz``
      * ``now`` / ``localNow`` / ``nowLocal`` / ``currentTime``
        (an aware UTC or local datetime / ISO string)
      * ``nowUtc`` / ``utcNow`` is converted into ``timezone``.

    If only ``now`` is provided, ``today`` is derived from it in ``timezone``.
    If nothing is provided, the current system clock in Asia/Shanghai is used.
    """

    if isinstance(context, ModelContext):
        return context
    if context is None:
        return ModelContext.from_now()
    if isinstance(context, Mapping):
        data = dict(context)
    else:
        data = {}
        for key in (
            "today",
            "timezone",
            "timezone_name",
            "now",
            "now_utc",
            "extra",
        ):
            if hasattr(context, key):
                data[key] = getattr(context, key)

    tz_value = (
        data.get("timezone")
        or data.get("timeZone")
        or data.get("userTimezone")
        or data.get("user_timezone")
        or data.get("tz")
        or data.get("timezone_name")
        or _DEFAULT_TIMEZONE
    )
    tz_name = str(tz_value)
    tzinfo = resolve_timezone(tz_name)

    now_aware: datetime | None = None
    for key in ("now", "localNow", "nowLocal", "currentTime", "current_time", "now_utc", "nowUtc", "utcNow"):
        parsed = _parse_now(data.get(key))
        if parsed is not None:
            if parsed.tzinfo is None:
                # Naive "now" is assumed to already be in the supplied timezone
                # unless it came from an explicitly UTC-named key.
                if key in {"now_utc", "nowUtc", "utcNow"}:
                    parsed = parsed.replace(tzinfo=timezone.utc).astimezone(tzinfo)
                else:
                    parsed = parsed.replace(tzinfo=tzinfo)
            else:
                parsed = parsed.astimezone(tzinfo)
            now_aware = parsed
            break

    today_value = None
    for key in ("today", "localToday", "local_today", "localDate", "local_date", "todayDate", "today_date"):
        if data.get(key) is not None:
            today_value = data[key]
            break
    if today_value is None:
        if now_aware is not None:
            today_value = now_aware.date()
        else:
            return ModelContext.from_now(timezone_name=tz_name)
    try:
        today_date = _parse_date(today_value)
    except ValueError:
        raise ProviderError("服务端提供的本地日期上下文无效") from None

    known = {
        "today", "localToday", "local_today", "localDate", "local_date", "todayDate", "today_date",
        "timezone", "timeZone", "userTimezone", "user_timezone", "tz", "timezone_name",
        "now", "localNow", "nowLocal", "currentTime", "current_time", "now_utc", "nowUtc", "utcNow",
        "extra",
    }
    extra = dict(data.get("extra") or {})
    extra.update({key: value for key, value in data.items() if key not in known})
    return ModelContext(today=today_date, timezone=tz_name, now=now_aware, extra=extra)


# ---------------------------------------------------------------------------
# Provider protocol
# ---------------------------------------------------------------------------
@runtime_checkable
class ModelProvider(Protocol):
    """Interface implemented by every model adapter.

    ``generate(messages, tools=None, context=None) -> ModelTurn``

    * ``messages`` is an ordered recent window of :class:`ModelMessage` (or
      compatible mappings), including assistant ``tool_calls`` followed by
      ``role="tool"`` results.
    * ``tools`` is the list of allowed :class:`ToolSpec` / OpenAI function
      schemas.  ``None`` lets a local provider use its built-in defaults.
    * ``context`` is a :class:`ModelContext` or mapping (see
      :func:`coerce_context`).
    """

    def generate(
        self,
        messages: Sequence[ModelMessage | Mapping[str, Any]],
        tools: Sequence[ToolSpec | Mapping[str, Any]] | None = None,
        context: ModelContext | Mapping[str, Any] | None = None,
    ) -> ModelTurn:
        ...
