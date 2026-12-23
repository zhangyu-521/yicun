"""Choose a real OpenAI-compatible provider when configured, else local rules."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from app.ai.models import ModelProvider
from app.ai.openai_provider import OpenAICompatibleProvider
from app.ai.rule_provider import RuleBasedProvider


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
    mode = str(
        getattr(settings, "llm_provider", "")
        or source.get("LLM_PROVIDER", "")
        or ""
    ).strip().lower()
    if mode in {"rule", "rules", "local", "rule_based", "rule-based"}:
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


__all__ = ["create_provider"]
