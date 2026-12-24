"""Choose a real OpenAI-compatible provider when configured, else local rules."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

from app.ai.models import ModelProvider
from app.ai.openai_provider import OpenAICompatibleProvider
from app.ai.rule_provider import RuleBasedProvider

logger = logging.getLogger(__name__)

_RULE_MODES = {"rule", "rules", "local", "rule_based", "rule-based"}
_NON_PRODUCTION_VALUES = {"development", "dev", "local", "test", "testing"}


def _explicit_mode(settings: Any | None, source: Mapping[str, str]) -> str:
    return str(
        getattr(settings, "llm_provider", "")
        or source.get("LLM_PROVIDER", "")
        or ""
    ).strip().lower()


def _has_api_key(settings: Any | None, source: Mapping[str, str]) -> bool:
    key = ""
    if settings is not None:
        key = str(
            getattr(settings, "llm_api_key", "")
            or getattr(settings, "openai_api_key", "")
            or ""
        ).strip()
    if not key:
        key = (source.get("LLM_API_KEY") or source.get("OPENAI_API_KEY") or "").strip()
    return bool(key)


def detect_provider_mode(
    settings: Any | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Return the effective provider mode: ``"rule"`` or ``"openai"``.

    Mirrors :func:`create_provider` without constructing a provider or reading
    the secret value itself, so it is safe for health checks and logs.
    """
    source = os.environ if env is None else env
    if _explicit_mode(settings, source) in _RULE_MODES:
        return "rule"
    return "openai" if _has_api_key(settings, source) else "rule"


def _is_production(settings: Any | None, source: Mapping[str, str]) -> bool:
    """Treat an unknown environment as production for the startup warning.

    The deployment env file is not required to set an environment marker, so
    only an explicit development/test/local marker suppresses the warning.
    """
    environment = str(getattr(settings, "environment", "") or "").strip().lower()
    if not environment:
        environment = str(
            source.get("APP_ENV")
            or source.get("ENVIRONMENT")
            or source.get("ENV")
            or ""
        ).strip().lower()
    return environment not in _NON_PRODUCTION_VALUES


def warn_if_rule_provider_in_production(
    settings: Any | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Log a warning when the rule provider would silently be used.

    Only environments explicitly marked development/dev/local/test are exempt
    (the production env file may set no marker at all).  Returns ``True`` only
    when a warning was emitted.  The message contains the mode and variable
    names to configure, never any secret value.
    """
    source = os.environ if env is None else env
    if not _is_production(settings, source):
        return False
    if detect_provider_mode(settings, env=source) != "rule":
        return False
    logger.warning(
        "provider mode=rule (offline rules); production chat needs LLM_PROVIDER=openai "
        "and LLM_API_KEY configured for the model service"
    )
    return True


def create_provider(
    settings: Any | None = None,
    *,
    env: Mapping[str, str] | None = None,
    opener: Any | None = None,
) -> ModelProvider:
    """Build the server-side provider.

    Priority:
      1. explicit ``LLM_PROVIDER=rule|local|rule_based`` for an offline demo;
      2. a non-empty ``LLM_API_KEY``/``OPENAI_API_KEY`` (settings or env);
      3. deterministic RuleBasedProvider for local development.
    Never logs or returns the API key.
    """
    source = os.environ if env is None else env
    mode = _explicit_mode(settings, source)
    if mode in _RULE_MODES:
        return RuleBasedProvider()
    key = ""
    if settings is not None:
        key = str(
            getattr(settings, "llm_api_key", "")
            or getattr(settings, "openai_api_key", "")
            or ""
        ).strip()
    if not key:
        key = (source.get("LLM_API_KEY") or source.get("OPENAI_API_KEY") or "").strip()
    if key:
        base_url = None
        model = None
        timeout = None
        if settings is not None:
            base_url = getattr(settings, "llm_base_url", None) or None
            model = getattr(settings, "llm_model", None) or None
            timeout = getattr(settings, "llm_timeout_seconds", None)
        return OpenAICompatibleProvider(
            api_key=key,
            base_url=base_url or source.get("LLM_BASE_URL") or source.get("OPENAI_BASE_URL"),
            model=model or source.get("LLM_MODEL"),
            timeout=timeout if timeout is not None else source.get("LLM_TIMEOUT_SECONDS"),
            env=source,
            opener=opener,
        )
    return RuleBasedProvider()


__all__ = [
    "create_provider",
    "detect_provider_mode",
    "warn_if_rule_provider_in_production",
]
