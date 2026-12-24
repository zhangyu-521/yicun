import json
import logging

from app.ai import (
    ModelContext,
    ModelMessage,
    OpenAICompatibleProvider,
    RuleBasedProvider,
    ToolCall,
    create_provider,
)
from app.ai.factory import (
    detect_provider_mode,
    warn_if_rule_provider_in_production,
)

CTX = ModelContext(
    today="2026-12-22",
    timezone="Asia/Shanghai",
    now="2026-12-22T20:00:00+08:00",
)


def _call(text: str):
    turn = RuleBasedProvider().generate([ModelMessage(role="user", content=text)], context=CTX)
    assert len(turn.tool_calls) == 1
    return turn.tool_calls[0]


def _tool(name: str, result: dict, user: str = "刚才那笔"):
    call = ToolCall(id="c1", name=name, arguments={})
    return ModelMessage(
        role="tool",
        tool_call_id="c1",
        name=name,
        content=__import__("json").dumps(result, ensure_ascii=False),
    )


def test_exercise_multi_metric_create_uses_canonical_units() -> None:
    call = _call("今天跑步 30 分钟，5 公里，消耗 300 千卡")
    assert call.name == "create_record"
    assert call.arguments["kind"] == "exercise"
    assert call.arguments["primaryValue"] == "30"
    assert call.arguments["primaryUnit"] == "minute"
    assert call.arguments["occurredOn"] == "2026-12-22"
    assert call.arguments["metrics"] == [
        {"key": "distance_km", "value": "5", "unit": "km"},
        {"key": "calories", "value": "300", "unit": "kcal"},
    ]
    assert call.arguments["data"]["exercises"] == ["跑步"]


def test_expense_unknown_kind_and_missing_amount_clarifies() -> None:
    expense = _call("昨天买零食花了 50 块")
    assert expense.arguments["kind"] == "expense"
    assert expense.arguments["primaryValue"] == "50"
    assert expense.arguments["primaryUnit"] == "CNY"
    assert expense.arguments["occurredOn"] == "2026-12-21"
    assert expense.arguments["category"] == "零食"
    water = _call("我喝了两杯水")
    assert water.arguments["kind"] == "water"
    assert "primaryValue" not in water.arguments
    assert water.arguments["data"]["raw"] == "我喝了两杯水"
    turn = RuleBasedProvider().generate([ModelMessage(role="user", content="午饭花了")], context=CTX)
    assert turn.tool_calls == []
    assert "多少钱" in turn.text


def test_this_week_exercise_goes_through_query_stats() -> None:
    call = _call("这周运动了多久？")
    assert call.name == "query_stats"
    assert call.arguments == {
        "kind": "exercise",
        "metric": "primary",
        "aggregation": "sum",
        "occurredOnFrom": "2026-12-21",
        "occurredOnTo": "2026-12-22",
        "groupBy": "none",
    }
    grouped = _call("这个月支出按周看")
    assert grouped.arguments["kind"] == "expense"
    assert grouped.arguments["groupBy"] == "week"
    assert grouped.arguments["occurredOnFrom"] == "2026-12-01"


def test_tomorrow_nine_schedules_reminder_and_does_not_create_expense() -> None:
    call = _call("明晚九点提醒我记账")
    assert call.name == "schedule_notification"
    assert call.arguments["deliverOn"] == "2026-12-23"
    assert call.arguments["localTime"] == "21:00"
    assert "记账" in call.arguments["title"]


def test_after_tool_result_can_undo_or_update_record() -> None:
    provider = RuleBasedProvider()
    user = ModelMessage(role="user", content="把刚才那笔撤销")
    assistant = ModelMessage(role="assistant", tool_calls=[ToolCall(id="c1", name="query_records", arguments={})])
    result = {"ok": True, "records": [{"id": "r1", "version": 3, "kind": "expense", "title": "午饭 35 元"}]}
    turn = provider.generate([user, assistant, _tool("query_records", result)], context=CTX)
    assert turn.tool_calls[0].name == "void_record"
    assert turn.tool_calls[0].arguments == {"recordId": "r1", "expectedVersion": 3}

    assistant2 = ModelMessage(role="assistant", tool_calls=[ToolCall(id="c1", name="query_records", arguments={})])
    turn2 = provider.generate(
        [ModelMessage(role="user", content="刚才记错了，改成 40 元"), assistant2, _tool("query_records", result)],
        context=CTX,
    )
    assert turn2.tool_calls[0].name == "update_record"
    assert turn2.tool_calls[0].arguments["changes"] == {"primaryValue": "40", "primaryUnit": "CNY"}


def test_tool_result_error_is_returned_as_plain_text() -> None:
    turn = RuleBasedProvider().generate(
        [
            ModelMessage(role="user", content="今天跑步 30 分钟"),
            _tool("create_record", {"ok": False, "error": {"message": "记录数据校验失败"}}, user="今天跑步 30 分钟"),
        ],
        context=CTX,
    )
    assert turn.tool_calls == []
    assert "校验失败" in turn.text


def test_provider_factory_uses_rules_without_key_and_openai_with_key() -> None:
    assert isinstance(create_provider(env={}), RuleBasedProvider)
    provider = create_provider(env={"LLM_API_KEY": "test-secret", "LLM_MODEL": "demo-model"})
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.model == "demo-model"
    assert "test-secret" not in repr(provider)
    assert isinstance(create_provider(env={"LLM_PROVIDER": "rule", "LLM_API_KEY": "x"}), RuleBasedProvider)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def close(self) -> None:
        return None


def test_openai_provider_caps_timeout_to_remaining_budget_and_extracts_usage() -> None:
    seen: list[float] = []

    def opener(request, timeout=None):
        seen.append(timeout)
        return _FakeResponse(
            {
                "choices": [
                    {"message": {"role": "assistant", "content": "你好"}, "finish_reason": "stop"}
                ],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 3,
                    "total_tokens": 15,
                    "prompt_cache_hit_tokens": 4,
                    "prompt_cache_miss_tokens": 8,
                    "secret": "sk-should-not-enter-usage",
                },
            }
        )

    provider = OpenAICompatibleProvider(
        api_key="test-secret",
        base_url="http://example.invalid/v1",
        model="demo",
        timeout=30.0,
        env={},
        opener=opener,
    )
    messages = [ModelMessage(role="user", content="hi")]

    turn = provider.generate(messages, timeout=0.25)
    assert seen[-1] == 0.25
    assert turn.text == "你好"
    # Only whitelisted numeric counters are kept; arbitrary fields are dropped.
    assert turn.usage == {
        "prompt_tokens": 12,
        "completion_tokens": 3,
        "total_tokens": 15,
        "prompt_cache_hit_tokens": 4,
        "prompt_cache_miss_tokens": 8,
    }
    assert "sk-should-not-enter-usage" not in repr(turn.usage)

    # A generous remaining budget never raises the configured socket timeout.
    provider.generate(messages, timeout=120)
    assert seen[-1] == 30.0
    # Without an override the configured timeout is used unchanged.
    provider.generate(messages)
    assert seen[-1] == 30.0


def test_provider_mode_detection_mirrors_factory_without_exposing_key() -> None:
    assert detect_provider_mode(env={}) == "rule"
    assert detect_provider_mode(env={"LLM_API_KEY": "secret-x"}) == "openai"
    assert detect_provider_mode(env={"LLM_PROVIDER": "rule", "LLM_API_KEY": "secret-x"}) == "rule"
    # openai is only effective when a key is actually configured.
    assert detect_provider_mode(env={"LLM_PROVIDER": "openai"}) == "rule"


def test_rule_provider_warning_only_in_production(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="app.ai.factory"):
        # No marker at all: err on the side of warning, because the production
        # env file is not required to set an environment variable.
        assert warn_if_rule_provider_in_production(env={}) is True
        assert "provider mode=rule" in caplog.text
        assert "LLM_API_KEY" in caplog.text
        caplog.clear()
        assert warn_if_rule_provider_in_production(env={"APP_ENV": "development"}) is False
        assert warn_if_rule_provider_in_production(env={"APP_ENV": "test"}) is False
        assert caplog.text == ""
        assert warn_if_rule_provider_in_production(env={"APP_ENV": "production"}) is True
        assert "provider mode=rule" in caplog.text
        caplog.clear()
        assert (
            warn_if_rule_provider_in_production(
                env={"APP_ENV": "production", "LLM_API_KEY": "secret-x"}
            )
            is False
        )
        assert (
            warn_if_rule_provider_in_production(
                env={"APP_ENV": "production", "LLM_PROVIDER": "rule", "LLM_API_KEY": "secret-x"}
            )
            is True
        )
        assert "secret-x" not in caplog.text
