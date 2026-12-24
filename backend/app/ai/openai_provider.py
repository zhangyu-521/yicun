"""OpenAI-compatible Chat Completions adapter (stdlib only).

The provider is intentionally thin: it serializes trusted conversation history
and tool schemas, performs one HTTPS/HTTP POST to
``{base_url}/chat/completions`` and parses the assistant message.  It never
logs request headers, API keys or raw provider responses, and every transport
or response failure is converted into a :class:`ProviderError` with a safe
message.
"""

from __future__ import annotations

import json
import math
import os
import socket
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Sequence

from .models import (
    ModelContext,
    ModelMessage,
    ModelTurn,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderHTTPError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolCall,
    ToolSpec,
    coerce_message,
    tool_to_openai,
)

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT_SECONDS = 30.0

_URL_OPEN = Callable[..., Any]

# Only these numeric counters are copied out of the provider ``usage`` object;
# arbitrary extra fields are ignored so nothing sensitive can leak into logs.
_USAGE_INT_FIELDS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "prompt_cache_hit_tokens",
    "prompt_cache_miss_tokens",
)


def _parse_usage(value: Any) -> dict[str, int] | None:
    """Return whitelisted non-negative integer usage counters, else ``None``."""
    if not isinstance(value, Mapping):
        return None
    usage: dict[str, int] = {}
    for key in _USAGE_INT_FIELDS:
        item = value.get(key)
        if isinstance(item, int) and not isinstance(item, bool) and item >= 0:
            usage[key] = item
    details = value.get("completion_tokens_details")
    if isinstance(details, Mapping):
        reasoning = details.get("reasoning_tokens")
        if isinstance(reasoning, int) and not isinstance(reasoning, bool) and reasoning >= 0:
            usage["reasoning_tokens"] = reasoning
    return usage or None


def _env_value(env: Mapping[str, str], *names: str) -> str | None:
    for name in names:
        value = env.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


class OpenAICompatibleProvider:
    """Tool-calling provider for OpenAI-compatible ``/chat/completions`` APIs.

    Parameters
    ----------
    api_key:
        Explicit secret.  When omitted, ``LLM_API_KEY`` then ``OPENAI_API_KEY``
        from ``env`` / the process environment are used.  An empty key is
        allowed at construction time but :meth:`generate` raises
        :class:`ProviderConfigurationError` without touching the network.
    base_url:
        API base.  Explicit value, else ``LLM_BASE_URL`` / ``OPENAI_BASE_URL``,
        else ``https://api.deepseek.com/v1``.  The request URL is
        ``base_url.rstrip('/') + '/chat/completions'`` (a base already ending
        in ``/chat/completions`` is used as-is).
    model:
        Explicit model, else ``LLM_MODEL``, else ``deepseek-chat``.
    timeout:
        Seconds for connect/read.  Explicit value, else
        ``LLM_TIMEOUT_SECONDS``, else 30.
    opener:
        Optional transport with the :func:`urllib.request.urlopen` signature
        ``opener(request, timeout=...)``; useful for offline tests.  When not
        injected, ``urllib.request.urlopen`` is resolved at call time, so
        patching it also works.
    transport:
        Alias for ``opener``.
    """

    provider_name = "openai-compatible"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        opener: _URL_OPEN | None = None,
        transport: _URL_OPEN | None = None,
    ) -> None:
        if opener is not None and transport is not None:
            raise ValueError("pass either opener or transport, not both")
        source = os.environ if env is None else env

        resolved_key = api_key if api_key is not None else _env_value(source, "LLM_API_KEY", "OPENAI_API_KEY")
        self.api_key: str = (resolved_key or "").strip()

        resolved_base = (
            base_url
            if base_url is not None and str(base_url).strip()
            else _env_value(source, "LLM_BASE_URL", "OPENAI_BASE_URL")
        ) or DEFAULT_BASE_URL
        self.base_url: str = str(resolved_base).strip().rstrip("/")
        scheme = self.base_url.split("://", 1)[0].lower()
        if "://" not in self.base_url or scheme not in {"http", "https"}:
            raise ProviderConfigurationError("模型服务地址配置无效，请使用 http(s) URL")

        resolved_model = (
            model if model is not None and str(model).strip() else _env_value(source, "LLM_MODEL")
        ) or DEFAULT_MODEL
        self.model: str = str(resolved_model).strip()

        if timeout is None:
            raw_timeout = _env_value(source, "LLM_TIMEOUT_SECONDS")
            timeout_value: Any = raw_timeout if raw_timeout is not None else DEFAULT_TIMEOUT_SECONDS
        else:
            timeout_value = timeout
        try:
            parsed_timeout = float(timeout_value)
        except (TypeError, ValueError):
            raise ProviderConfigurationError("模型服务超时配置无效") from None
        if not math.isfinite(parsed_timeout) or parsed_timeout <= 0:
            raise ProviderConfigurationError("模型服务超时配置无效")
        self.timeout: float = parsed_timeout

        self._opener: _URL_OPEN | None = transport or opener

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        opener: _URL_OPEN | None = None,
        transport: _URL_OPEN | None = None,
    ) -> "OpenAICompatibleProvider":
        """Construct from environment variables (also accepts a supplied mapping)."""

        return cls(env=env, opener=opener, transport=transport)

    # -- public safe metadata -------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def __repr__(self) -> str:  # never expose the key through repr/logging
        return (
            "OpenAICompatibleProvider("
            f"base_url={self.base_url!r}, model={self.model!r}, timeout={self.timeout!r}, "
            f"api_key={'***' if self.api_key else '<empty>'})"
        )

    __str__ = __repr__

    # -- request / response ---------------------------------------------------
    def _build_payload(
        self,
        messages: Sequence[ModelMessage | Mapping[str, Any]],
        tools: Sequence[ToolSpec | Mapping[str, Any]] | None,
    ) -> dict[str, Any]:
        if isinstance(messages, (str, bytes)) or not isinstance(messages, Sequence):
            raise ProviderConfigurationError("模型消息列表无效")
        wire_messages = [coerce_message(message).to_openai() for message in messages]
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": wire_messages,
        }
        tool_list = list(tools or [])
        if tool_list:
            payload["tools"] = [tool_to_openai(tool) for tool in tool_list]
            payload["tool_choice"] = "auto"
        return payload

    def _raise_for_http(self, exc: urllib.error.HTTPError) -> None:
        status = int(getattr(exc, "code", 0) or 0)
        if status in {401, 403}:
            raise ProviderAuthenticationError(
                "模型服务认证失败，请检查服务端密钥配置", status_code=status
            ) from None
        if status == 429:
            raise ProviderRateLimitError("模型服务请求过于频繁，请稍后重试", status_code=status) from None
        if status == 408 or 500 <= status <= 599:
            raise ProviderHTTPError(
                f"模型服务暂时不可用（HTTP {status}）", status_code=status, retryable=True
            ) from None
        raise ProviderHTTPError(f"模型服务拒绝了请求（HTTP {status}）", status_code=status) from None

    def _call_transport(
        self, request: urllib.request.Request, *, timeout: float | None = None
    ) -> Any:
        opener = self._opener or urllib.request.urlopen
        effective_timeout = self.timeout if timeout is None else timeout
        try:
            return opener(request, timeout=effective_timeout)
        except ProviderError:
            raise
        except urllib.error.HTTPError as exc:
            self._raise_for_http(exc)
        except (socket.timeout, TimeoutError):
            raise ProviderTimeoutError("模型服务响应超时，请稍后重试") from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise ProviderTimeoutError("模型服务响应超时，请稍后重试") from None
            raise ProviderConnectionError("无法连接模型服务，请稍后重试") from None
        except (OSError, ConnectionError):
            raise ProviderConnectionError("无法连接模型服务，请稍后重试") from None
        raise ProviderConnectionError("无法连接模型服务，请稍后重试") from None

    @staticmethod
    def _read_response(response: Any) -> str:
        try:
            raw = response.read()
        except (socket.timeout, TimeoutError):
            raise ProviderTimeoutError("模型服务响应超时，请稍后重试") from None
        except Exception:
            raise ProviderResponseError("读取模型服务响应失败") from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        if isinstance(raw, bytes):
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                raise ProviderResponseError("模型服务返回了无法解析的响应") from None
        if isinstance(raw, str):
            return raw
        raise ProviderResponseError("模型服务返回了无法解析的响应")

    def _parse_completion(self, text: str) -> ModelTurn:
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            raise ProviderResponseError("模型服务返回了无法解析的响应") from None
        if not isinstance(data, dict):
            raise ProviderResponseError("模型服务返回格式不正确")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
            raise ProviderResponseError("模型服务返回格式不正确")
        first = choices[0]
        message = first.get("message")
        if not isinstance(message, Mapping):
            raise ProviderResponseError("模型服务返回格式不正确")

        content = message.get("content")
        if content is None:
            content_text = ""
        elif isinstance(content, str):
            content_text = content
        else:
            raise ProviderResponseError("模型服务返回格式不正确")

        raw_calls = message.get("tool_calls")
        if raw_calls is None:
            raw_calls = []
        if not isinstance(raw_calls, list):
            raise ProviderResponseError("模型服务返回格式不正确")

        calls: list[ToolCall] = []
        seen_ids: set[str] = set()
        for index, raw_call in enumerate(raw_calls):
            if not isinstance(raw_call, Mapping):
                raise ProviderResponseError("模型服务返回格式不正确")
            function = raw_call.get("function")
            if not isinstance(function, Mapping):
                raise ProviderResponseError("模型服务返回格式不正确")
            name = function.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ProviderResponseError("模型服务返回了无效的工具调用")
            raw_arguments = function.get("arguments", "{}")
            if raw_arguments is None or raw_arguments == "":
                raw_arguments = "{}"
            if isinstance(raw_arguments, str):
                try:
                    parsed_arguments = json.loads(raw_arguments)
                except (json.JSONDecodeError, TypeError, ValueError):
                    raise ProviderResponseError("模型服务返回的工具调用参数不是合法 JSON") from None
            elif isinstance(raw_arguments, Mapping):
                parsed_arguments = dict(raw_arguments)
            else:
                raise ProviderResponseError("模型服务返回的工具调用参数必须是 JSON 对象")
            if not isinstance(parsed_arguments, dict):
                raise ProviderResponseError("模型服务返回的工具调用参数必须是 JSON 对象")

            call_id = raw_call.get("id")
            if not isinstance(call_id, str) or not call_id.strip() or call_id in seen_ids:
                suffix = index + 1
                call_id = f"call_{suffix}"
                while call_id in seen_ids:
                    suffix += 1
                    call_id = f"call_{suffix}"
            seen_ids.add(call_id)
            calls.append(ToolCall(id=call_id, name=name.strip(), arguments=parsed_arguments))

        finish_reason = first.get("finish_reason")
        if finish_reason is not None and not isinstance(finish_reason, str):
            finish_reason = str(finish_reason)
        return ModelTurn(
            text=content_text,
            tool_calls=calls,
            finish_reason=finish_reason,
            raw=data,
            usage=_parse_usage(data.get("usage")),
        )

    def generate(
        self,
        messages: Sequence[ModelMessage | Mapping[str, Any]],
        tools: Sequence[ToolSpec | Mapping[str, Any]] | None = None,
        context: ModelContext | Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> ModelTurn:
        """POST one Chat Completions request and return a normalized turn.

        ``context`` is accepted for interface compatibility; the actual time
        anchor is supplied to the real model as a system message by the chat
        orchestration layer.  Raises :class:`ProviderError` subclasses for
        missing credentials, HTTP errors, timeouts and malformed bodies.

        ``timeout`` optionally caps this single call's connect/read timeout.  It
        can only make the call shorter than the configured ``self.timeout``;
        the chat layer passes its remaining total deadline budget here.
        """

        if not self.api_key:
            raise ProviderConfigurationError(
                "未配置模型服务密钥，请配置 LLM_API_KEY 或使用本地规则引擎"
            )
        effective_timeout = self.timeout
        if timeout is not None:
            try:
                parsed_timeout = float(timeout)
            except (TypeError, ValueError):
                raise ProviderConfigurationError("模型服务超时配置无效") from None
            if not math.isfinite(parsed_timeout) or parsed_timeout <= 0:
                raise ProviderConfigurationError("模型服务超时配置无效")
            effective_timeout = min(self.timeout, parsed_timeout)
        payload = self._build_payload(messages, tools)
        try:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            raise ProviderConfigurationError("模型请求内容无法序列化") from None
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": "yicun-backend/1.0",
        }
        request = urllib.request.Request(self.endpoint, data=body, headers=headers, method="POST")
        response = self._call_transport(request, timeout=effective_timeout)
        text = self._read_response(response)
        return self._parse_completion(text)


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEOUT_SECONDS",
    "OpenAICompatibleProvider",
]
