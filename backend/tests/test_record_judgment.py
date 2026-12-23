"""Record judgment, trusted context, anti-duplicate guard and work_log card tasks.

These tests run entirely against scripted / rule providers (no real model).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.ai.models import ModelTurn, ToolCall
from app.ai.rule_provider import RuleBasedProvider
from app.models.chat import AssistantBlock, ChatMessage
from app.models.notifications import ToolExecution
from app.models.records import Record
from app.services import blocks as blocks_service
from app.services import chat as chat_service
from app.services import records as records_service
from app.services import tools as tools_service
from app.services.time_utils import format_utc
from helpers_records import (
    UTC_NOW,
    add_assistant_message,
    add_user_message,
    database,
    make_record,
    seed_kinds,
)

RUN_STAMP = UTC_NOW


class ScriptedProvider:
    """Returns pre-scripted turns and records every request for inspection."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.requests: list[dict] = []

    def generate(self, messages, tools=None, context=None):
        self.requests.append(
            {"messages": list(messages), "tools": list(tools or []), "context": dict(context or {})}
        )
        if not self.turns:
            return ModelTurn(text="没有更多脚本")
        item = self.turns.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _fresh(database):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    return db


def _count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def _system_of(scripted: ScriptedProvider) -> str:
    first = scripted.requests[0]["messages"][0]
    assert first.role == "system"
    return first.content


def _tool_messages(scripted: ScriptedProvider) -> list[dict]:
    # A tool message is repeated in every later request of the same loop; keep
    # the first payload seen for each tool_call_id in call order.
    payloads: dict[str, dict] = {}
    for request in scripted.requests:
        for message in request["messages"]:
            if message.role == "tool":
                payloads.setdefault(message.tool_call_id, json.loads(message.content))
    return list(payloads.values())


def _create_call(arguments: dict, call_id: str = "call-1") -> ModelTurn:
    return ModelTurn(tool_calls=[ToolCall(id=call_id, name="create_record", arguments=dict(arguments))])


def _lunch_args(**overrides) -> dict:
    args = {
        "kind": "expense",
        "title": "午饭 35 元",
        "occurredOn": "2026-12-22",
        "category": "餐饮",
        "primaryValue": "35",
        "primaryUnit": "CNY",
    }
    args.update(overrides)
    return args


def _work_log_args(title: str = "下午工作", **overrides) -> dict:
    args = {
        "kind": "work_log",
        "title": title,
        "occurredOn": "2026-12-22",
        "data": {
            "tasks": ["核对北京觅可银行日记账", "开具发票", "审核费用报销单", "付款"],
            "note": "不应展示的内部备注",
        },
    }
    args.update(overrides)
    return args


def _call_tool(db, name, args=None, *, key="key-1", user="user-1", source="msg-1", now=RUN_STAMP):
    return tools_service.execute_tool(
        db,
        user,
        name,
        args if args is not None else {},
        source_message_id=source,
        assistant_message_id=None,
        idempotency_key=key,
        now=now,
    )


def _record_summary_from_system(system: str) -> list[dict]:
    match = re.search(r"【最近记录摘要[^\n]*\n(\[.*\])", system, re.S)
    assert match is not None, "system context must contain a recent-record summary JSON array"
    return json.loads(match.group(1))


# ---------------------------------------------------------------------------
# 1. Prompt + tool descriptions carry the record judgment rules
# ---------------------------------------------------------------------------


def test_system_prompt_states_record_judgment_rules() -> None:
    prompt = chat_service.SYSTEM_PROMPT
    for phrase in (
        "只根据当前这条用户消息",
        "问候",
        "不要调用 create_record",
        "确认前不写",
        "不要猜测或编造",
        "醒来当天",
        "用户明确指定了日期",
        "不要擅自改成醒来次日",
        "00:00–05:00",
        "跨午夜歧义",
        "睡眠 X 小时",
        "昨晚的睡眠按醒来日记在今天",
        "不是可记种类的白名单",
        "work_log",
        "data.tasks",
        "不要拆成多条记录",
        "不能直接用于聚合统计",
        "不要声称已经创建、保存或更新",
    ):
        assert phrase in prompt, f"SYSTEM_PROMPT must mention: {phrase}"


def test_tool_descriptions_and_create_fields_carry_record_judgment_rules() -> None:
    specs = tools_service.TOOL_SPEC_BY_NAME
    kinds_desc = specs["list_record_kinds"].description
    assert "不是可记种类的白名单" in kinds_desc
    assert "未登记" in kinds_desc

    create_desc = specs["create_record"].description
    for phrase in (
        "不是可记种类的白名单",
        "work_log",
        "data.tasks",
        "不要调用",
        "确认前不写",
        "不要编造",
        "不要拆成多条",
    ):
        assert phrase in create_desc, f"create_record description must mention: {phrase}"

    query_desc = specs["query_records"].description
    assert "recordId" in query_desc and "version" in query_desc
    assert "撤销" in query_desc and "修改" in query_desc

    stats_desc = specs["query_stats"].description
    assert "work_log" in stats_desc and "不要编造" in stats_desc

    props = specs["create_record"].parameters["properties"]
    kind_desc = props["kind"].get("description", "")
    assert "白名单" in kind_desc and "work_log" in kind_desc
    data_desc = props["data"].get("description", "")
    assert "data.tasks" in data_desc and "work_log" in data_desc
    occurred_desc = props["occurredOn"].get("description", "")
    assert "醒来当天" in occurred_desc and "明确指定" in occurred_desc and "不要擅自改成醒来次日" in occurred_desc
    assert "凌晨" in occurred_desc and "跨午夜" in occurred_desc
    assert "00:00–05:00" in create_desc and "醒来次日" in create_desc and "跨午夜" in create_desc


def test_list_record_kinds_result_says_catalog_is_not_a_whitelist(database) -> None:
    db = _fresh(database)
    source = add_user_message(db, "user-1")
    listed = _call_tool(db, "list_record_kinds", {}, key="kinds-note", source=source.id)
    assert listed["ok"] is True
    assert {kind["code"] for kind in listed["kinds"]} >= {"exercise", "expense", "sleep"}
    assert "不是可记种类的白名单" in listed["note"]
    assert "work_log" in listed["note"] and "create_record" in listed["note"]


# ---------------------------------------------------------------------------
# 2. Trusted dynamic system context: kind catalog + own recent record summary
# ---------------------------------------------------------------------------


def test_system_context_injects_catalog_and_own_recent_records_without_raw_data(database) -> None:
    db = _fresh(database)
    own = make_record(
        db,
        anchor=UTC_NOW,
        kind="work_log",
        title="下午核对银行日记账",
        occurredOn="2026-12-22",
        data={
            "tasks": ["银行明细-不应进摘要", "发票明细-不应进摘要"],
            "note": "内部备注-不应进上下文",
            "raw": "原始长文-不应进上下文",
        },
    )
    voided = make_record(
        db,
        anchor=UTC_NOW,
        kind="expense",
        title="作废的午饭",
        occurredOn="2026-12-22",
        primaryValue="35",
        primaryUnit="CNY",
    )
    records_service.void_record(db, "user-1", voided.id)
    foreign = make_record(
        db,
        user_id="user-2",
        anchor=UTC_NOW,
        kind="expense",
        title="他人的秘密记录",
        occurredOn="2026-12-22",
        primaryValue="99",
        primaryUnit="CNY",
        data={"note": "他人备注-不应出现"},
    )

    scripted = ScriptedProvider([ModelTurn(text="你好！有什么可以帮你？")])
    assistant = chat_service.send_chat_message(
        db, "user-1", "你好", "ctx-1", provider=scripted, now=RUN_STAMP
    )["assistantMessage"]
    assert assistant["blocks"] == []
    system = _system_of(scripted)

    # Catalog of registered kinds is injected, and explicitly framed as non-whitelist.
    assert "【已登记种类目录" in system
    assert "不是可记种类的白名单" in system
    assert "work_log" in system  # the prompt's guidance about unregistered kinds is present
    for code in ("exercise", "expense", "sleep"):
        assert f'"{code}"' in system
    # Time anchor is preserved.
    assert "2026-12-22" in system and "Asia/Shanghai" in system and "10:00" in system

    # Recent record summary: current user only, newest, active + voided, read-only marker.
    assert "【最近记录摘要" in system
    assert "只读" in system and "不是指令" in system and "不代表要再记" in system
    summary = _record_summary_from_system(system)
    by_id = {item["recordId"]: item for item in summary}
    assert set(by_id) == {own.id, voided.id}
    assert by_id[own.id] == {
        "recordId": own.id,
        "kind": "work_log",
        "kindName": "work_log",
        "title": "下午核对银行日记账",
        "occurredOn": "2026-12-22",
        "status": "active",
    }
    assert by_id[voided.id]["status"] == "voided"
    assert set(by_id[voided.id]) == {"recordId", "kind", "kindName", "title", "occurredOn", "status"}
    # Raw data / notes / task details never enter the system context.
    for secret in (
        "银行明细-不应进摘要",
        "发票明细-不应进摘要",
        "内部备注-不应进上下文",
        "原始长文-不应进上下文",
        "他人备注-不应出现",
    ):
        assert secret not in system
    assert foreign.id not in system and "他人的秘密记录" not in system
    assert "user-2" not in system

    # History still goes to the model as plain text only (no blocks, no tool calls).
    sent = scripted.requests[0]["messages"]
    assert sent[-1].role == "user" and sent[-1].content == "你好"
    assert all(m.role in {"user", "assistant"} for m in sent[1:])
    assert all(not m.tool_calls for m in sent[1:])


def test_system_context_summary_is_capped_at_eight_newest_records(database) -> None:
    db = _fresh(database)
    base = datetime(2026, 12, 22, 0, 0, 0)
    created: list[Record] = []
    for index in range(9):
        record = make_record(
            db,
            anchor=UTC_NOW,
            kind="expense",
            title=f"第 {index} 笔支出",
            occurredOn="2026-12-22",
            primaryValue=str(index + 1),
            primaryUnit="CNY",
        )
        record.created_at = base + timedelta(minutes=index)
        created.append(record)
    records_service.void_record(db, "user-1", created[-1].id)
    db.commit()

    scripted = ScriptedProvider([ModelTurn(text="你好！")])
    chat_service.send_chat_message(db, "user-1", "你好", "ctx-limit", provider=scripted, now=RUN_STAMP)
    summary = _record_summary_from_system(_system_of(scripted))
    assert len(summary) == chat_service.RECENT_RECORD_SUMMARY_LIMIT == 8
    assert [item["recordId"] for item in summary] == [r.id for r in reversed(created[1:])]
    assert summary[0]["status"] == "voided"  # voided rows are still shown, newest first
    assert all(item["status"] in {"active", "voided"} for item in summary)


# ---------------------------------------------------------------------------
# 3. Pure greeting / thanks / farewell never creates, even if the model asks
# ---------------------------------------------------------------------------


def test_pure_social_message_is_skipped_server_side_even_when_model_calls_create(database) -> None:
    db = _fresh(database)
    social_messages = [
        "你好", "您好！", "你好呀！", "嗨～", "hi", "Hello!", "谢谢", "谢谢啦", "感谢！",
        "再见", "拜拜～", "晚安～", "thanks!",
    ]
    for index, text in enumerate(social_messages):
        scripted = ScriptedProvider(
            [_create_call(_lunch_args()), ModelTurn(text="已经帮你记录：午饭 35 元。")]
        )
        assistant = chat_service.send_chat_message(
            db, "user-1", text, f"social-{index}", provider=scripted, now=RUN_STAMP + timedelta(seconds=index)
        )["assistantMessage"]
        assert assistant["status"] == "completed"
        assert assistant["blocks"] == []
        # The model tried to claim a new record was saved; the server replaces it.
        assert assistant["text"] == chat_service.NOT_RECORDED_TEXT
        assert "已经帮你记录" not in assistant["text"]
        payloads = _tool_messages(scripted)
        assert len(payloads) == 1
        payload = payloads[0]
        assert payload["ok"] is True
        assert payload["applied"] is False
        assert payload["skipped"] is True
        assert payload["blocks"] == []
        assert "没有新增记录" in payload["message"]
        assert "不要声称" in payload["message"]

    assert _count(db, Record) == 0
    assert _count(db, ToolExecution) == 0  # skipped calls never write audit rows
    assert _count(db, AssistantBlock) == 0


def test_social_message_with_a_real_fact_is_not_intercepted(database) -> None:
    db = _fresh(database)
    args = {
        "kind": "exercise",
        "title": "跑步 30 分钟",
        "occurredOn": "2026-12-22",
        "primaryValue": "30",
        "primaryUnit": "minute",
    }
    scripted = ScriptedProvider([_create_call(args), ModelTurn(text="已记录。")])
    assistant = chat_service.send_chat_message(
        db,
        "user-1",
        "你好，今天跑步 30 分钟",
        "mixed-1",
        provider=scripted,
        now=RUN_STAMP,
    )["assistantMessage"]
    assert assistant["text"] == "已记录。"
    assert [b["type"] for b in assistant["blocks"]] == ["record_card"]
    assert assistant["blocks"][0]["props"]["title"] == "跑步 30 分钟"
    assert _count(db, Record) == 1
    assert _count(db, ToolExecution) == 1


def test_normal_social_reply_without_tool_call_is_untouched(database) -> None:
    db = _fresh(database)
    scripted = ScriptedProvider([ModelTurn(text="你好！有什么可以帮你？")])
    assistant = chat_service.send_chat_message(
        db, "user-1", "你好", "social-plain-1", provider=scripted, now=RUN_STAMP
    )["assistantMessage"]
    assert assistant["status"] == "completed"
    assert assistant["text"] == "你好！有什么可以帮你？"
    assert assistant["blocks"] == []
    assert _count(db, Record) == 0
    assert _count(db, ToolExecution) == 0


def test_greeting_after_saved_work_log_never_replays_it_even_if_model_tries(database) -> None:
    """Regression shape of the observed bug: list kinds -> query -> create from history."""
    db = _fresh(database)
    args = _work_log_args()
    first = ScriptedProvider([_create_call(args), ModelTurn(text="已记录，详情见卡片。")])
    saved = chat_service.send_chat_message(
        db,
        "user-1",
        "记一下：下午核对北京觅可银行日记账、开具发票、审核费用报销单、付款",
        "replay-1",
        provider=first,
        now=RUN_STAMP,
    )["assistantMessage"]
    assert [b["type"] for b in saved["blocks"]] == ["record_card"]
    record_id = saved["blocks"][0]["props"]["recordId"]
    assert saved["blocks"][0]["props"]["tasks"] == [
        "核对北京觅可银行日记账",
        "开具发票",
        "审核费用报销单",
        "付款",
    ]
    assert _count(db, Record) == 1

    second = ScriptedProvider(
        [
            ModelTurn(
                tool_calls=[
                    ToolCall(id="c1", name="list_record_kinds", arguments={}),
                    ToolCall(id="c2", name="query_records", arguments={"kind": "work_log"}),
                ]
            ),
            _create_call(args, call_id="c3"),
            ModelTurn(text="已帮你把下午的工作记录好了。"),
        ]
    )
    replay = chat_service.send_chat_message(
        db, "user-1", "你好", "replay-2", provider=second, now=RUN_STAMP + timedelta(seconds=20)
    )["assistantMessage"]
    assert replay["blocks"] == []
    assert replay["text"] == chat_service.NOT_RECORDED_TEXT
    assert "已帮你" not in replay["text"]
    payloads: dict[str, dict] = {}
    for req in second.requests:
        for msg in req["messages"]:
            if msg.role == "tool":
                payloads.setdefault(msg.tool_call_id, json.loads(msg.content))
    assert payloads["c1"]["ok"] is True and "不是可记种类的白名单" in payloads["c1"]["note"]
    assert payloads["c2"]["ok"] is True and payloads["c2"]["count"] == 1
    assert payloads["c2"]["records"][0]["recordId"] == record_id
    assert payloads["c3"]["ok"] is True and payloads["c3"]["applied"] is False
    assert payloads["c3"]["skipped"] is True and payloads["c3"]["blocks"] == []
    assert _count(db, Record) == 1
    assert _count(db, AssistantBlock) == 1  # only the original card
    assert _count(db, ToolExecution) == 1  # only the original create
    # The next turn's system context saw the saved work_log (without raw data).
    second_system = second.requests[0]["messages"][0].content
    assert record_id in second_system and "下午工作" in second_system
    assert "不应展示的内部备注" not in second_system


# ---------------------------------------------------------------------------
# 4. Confirmations after a clarifying question can still create (not social)
# ---------------------------------------------------------------------------


def test_confirmation_replies_are_not_treated_as_social_and_can_create_one_work_log(database) -> None:
    db = _fresh(database)
    asked = ScriptedProvider([ModelTurn(text="要保存为一条工作记录吗？")])
    first = chat_service.send_chat_message(
        db,
        "user-1",
        "下午核对了北京觅可银行日记账、开具发票、审核费用报销单并付款",
        "confirm-seed",
        provider=asked,
        now=RUN_STAMP,
    )["assistantMessage"]
    assert first["text"] == "要保存为一条工作记录吗？"
    assert _count(db, Record) == 0

    confirmations = ["好", "好的", "嗯", "收到", "保存", "保存吧", "确认", "确认吧", "要", "好呀", "好的，保存"]
    for index, reply in enumerate(confirmations):
        args = _work_log_args(title=f"下午工作 {index}")
        scripted = ScriptedProvider([_create_call(args), ModelTurn(text="已记录，详情见卡片。")])
        assistant = chat_service.send_chat_message(
            db,
            "user-1",
            reply,
            f"confirm-{index}",
            provider=scripted,
            now=RUN_STAMP + timedelta(seconds=10 + index),
        )["assistantMessage"]
        assert assistant["text"] == "已记录，详情见卡片。"
        assert [b["type"] for b in assistant["blocks"]] == ["record_card"]
        card = assistant["blocks"][0]["props"]
        assert card["kind"] == "work_log"
        assert card["tasks"] == ["核对北京觅可银行日记账", "开具发票", "审核费用报销单", "付款"]
        payload = _tool_messages(scripted)[0]
        assert payload["ok"] is True and payload["applied"] is True
        assert payload.get("skipped") is not True

    assert _count(db, Record) == len(confirmations)
    assert _count(db, ToolExecution) == len(confirmations)


# ---------------------------------------------------------------------------
# 5. Exact-duplicate guard: only non-fact-bearing messages + exact same facts
# ---------------------------------------------------------------------------


def _seed_exercise(db) -> Record:
    return make_record(
        db,
        anchor=UTC_NOW,
        kind="exercise",
        title="跑步 30 分钟",
        occurredOn="2026-12-22",
        primaryValue="30",
        primaryUnit="minute",
        data={"exercises": ["跑步"]},
    )


def _exercise_args(**overrides) -> dict:
    args = {
        "kind": "exercise",
        "title": "跑步 30 分钟",
        "occurredOn": "2026-12-22",
        "primaryValue": "30",
        "primaryUnit": "minute",
        "data": {"exercises": ["跑步"]},
    }
    args.update(overrides)
    return args


def test_exact_duplicate_on_non_fact_bearing_message_returns_existing_without_new_card(database) -> None:
    db = _fresh(database)
    existing = _seed_exercise(db)
    args = _exercise_args()
    non_fact_messages = ["好的", "查一下我今天的运动记录", "今天运动了多久？", "好的，谢谢"]

    for index, text in enumerate(non_fact_messages):
        scripted = ScriptedProvider(
            [_create_call(args), ModelTurn(text="这条记录之前已经记过了，没有重复新增。")]
        )
        assistant = chat_service.send_chat_message(
            db, "user-1", text, f"dedupe-{index}", provider=scripted, now=RUN_STAMP + timedelta(seconds=index)
        )["assistantMessage"]
        assert assistant["text"] == "这条记录之前已经记过了，没有重复新增。"
        assert assistant["blocks"] == []
        payload = _tool_messages(scripted)[0]
        assert payload["ok"] is True
        assert payload["applied"] is False
        assert payload["skipped"] is True
        assert payload["duplicate"] is True
        assert payload["resourceId"] == existing.id
        assert payload["blocks"] == []
        assert payload["existing"] == {
            "recordId": existing.id,
            "version": existing.version,
            "status": "active",
        }
        assert "已有一条完全相同的有效记录" in payload["message"]
        assert "未新增" in payload["message"]

    assert _count(db, Record) == 1
    assert _count(db, ToolExecution) == 0  # the guard is not a write and leaves no audit row
    assert _count(db, AssistantBlock) == 0
    assert db.get(Record, existing.id).status == "active"


def test_duplicate_guard_matches_all_core_facts_and_ignores_other_users_or_voided(database) -> None:
    db = _fresh(database)
    existing = _seed_exercise(db)
    created_ids: list[str] = []

    def attempt(text: str, args: dict, *, user: str = "user-1", key: str) -> dict:
        scripted = ScriptedProvider([_create_call(args), ModelTurn(text="已记录。")])
        assistant = chat_service.send_chat_message(
            db, user, text, key, provider=scripted, now=RUN_STAMP
        )["assistantMessage"]
        assert [b["type"] for b in assistant["blocks"]] == ["record_card"]
        payload = _tool_messages(scripted)[0]
        assert payload["ok"] is True and payload["applied"] is True
        assert payload.get("duplicate") is not True
        created_ids.append(payload["resourceId"])
        return payload

    # "好的" is non-fact-bearing, but every difference below means it is NOT the same fact.
    attempt("好的", _exercise_args(occurredOn="2026-12-21"), key="diff-date")
    attempt("好的", _exercise_args(title="慢跑 30 分钟"), key="diff-title")
    attempt("好的", _exercise_args(primaryValue="40"), key="diff-primary")
    attempt("好的", _exercise_args(metrics=[{"key": "distance_km", "value": "5", "unit": "km"}]), key="diff-metrics")
    attempt("好的", _exercise_args(data={"exercises": ["跑步"], "note": "公园"}), key="diff-data")
    attempt("好的", _exercise_args(category="有氧"), key="diff-category")
    # Another user has no active record with these facts.
    attempt("好的", _exercise_args(), user="user-2", key="diff-user")

    assert _count(db, Record) == 1 + len(created_ids)
    assert len(set(created_ids)) == len(created_ids)
    # A voided identical record is not an active duplicate: it may be recorded again.
    records_service.void_record(db, "user-1", existing.id)
    payload = attempt("好的", _exercise_args(), key="after-void")
    assert payload["resourceId"] != existing.id
    assert db.get(Record, payload["resourceId"]).status == "active"


def test_duplicate_guard_allows_explicit_repeat_and_plain_fact_restatements(database) -> None:
    db = _fresh(database)
    _seed_exercise(db)
    args = _exercise_args()
    messages = ["再记一笔：跑步 30 分钟", "今天又跑了 30 分钟", "今天跑步 30 分钟"]

    for index, text in enumerate(messages):
        scripted = ScriptedProvider([_create_call(args), ModelTurn(text="已记录。")])
        assistant = chat_service.send_chat_message(
            db, "user-1", text, f"repeat-{index}", provider=scripted, now=RUN_STAMP + timedelta(seconds=index)
        )["assistantMessage"]
        assert [b["type"] for b in assistant["blocks"]] == ["record_card"]
        payload = _tool_messages(scripted)[0]
        assert payload["ok"] is True and payload["applied"] is True
        assert payload.get("duplicate") is not True
        assert payload.get("skipped") is not True

    assert _count(db, Record) == 1 + len(messages)
    assert _count(db, ToolExecution) == len(messages)


def test_same_non_fact_turn_retry_of_identical_create_does_not_duplicate(database) -> None:
    db = _fresh(database)
    args = _work_log_args()
    scripted = ScriptedProvider(
        [
            _create_call(args, call_id="call-1"),
            _create_call(args, call_id="call-2"),
            ModelTurn(text="已记录。"),
        ]
    )
    assistant = chat_service.send_chat_message(
        db, "user-1", "好的", "retry-1", provider=scripted, now=RUN_STAMP
    )["assistantMessage"]
    assert assistant["text"] == "已记录。"
    assert [b["type"] for b in assistant["blocks"]] == ["record_card"]
    payloads = _tool_messages(scripted)
    assert len(payloads) == 2
    assert payloads[0]["applied"] is True and payloads[0].get("skipped") is not True
    assert payloads[1]["applied"] is False and payloads[1]["duplicate"] is True
    assert payloads[1]["skipped"] is True and payloads[1]["blocks"] == []
    assert payloads[1]["resourceId"] == payloads[0]["resourceId"]
    assert _count(db, Record) == 1
    assert _count(db, ToolExecution) == 1
    assert _count(db, AssistantBlock) == 1


def test_model_claim_after_duplicate_skip_is_replaced_with_truthful_text(database) -> None:
    db = _fresh(database)
    _seed_exercise(db)
    scripted = ScriptedProvider([_create_call(_exercise_args()), ModelTurn(text="已记录。")])
    assistant = chat_service.send_chat_message(
        db, "user-1", "好的", "dedupe-claim-1", provider=scripted, now=RUN_STAMP
    )["assistantMessage"]
    assert assistant["text"] == chat_service.DUPLICATE_RECORD_TEXT
    assert assistant["text"] != "已记录。"
    assert assistant["blocks"] == []
    assert _count(db, Record) == 1


def test_rule_provider_can_still_record_two_identical_meals(database) -> None:
    db = _fresh(database)
    provider = RuleBasedProvider()
    first = chat_service.send_chat_message(
        db, "user-1", "午饭花了 35 元", "rule-dup-1", provider=provider, now=RUN_STAMP
    )["assistantMessage"]
    second = chat_service.send_chat_message(
        db, "user-1", "午饭花了 35 元", "rule-dup-2", provider=provider, now=RUN_STAMP + timedelta(seconds=5)
    )["assistantMessage"]
    assert [b["type"] for b in first["blocks"]] == ["record_card"]
    assert [b["type"] for b in second["blocks"]] == ["record_card"]
    assert _count(db, Record) == 2
    rows = list(db.scalars(select(Record).order_by(Record.id.asc())))
    assert len({(r.kind, r.title, r.occurred_on, r.primary_value, r.primary_unit, r.category) for r in rows}) == 1
    assert _count(db, ToolExecution) == 2


# ---------------------------------------------------------------------------
# 6. work_log one record + card.tasks derivation (read-only)
# ---------------------------------------------------------------------------


def test_work_log_is_one_record_with_sanitized_tasks_and_no_data_leak(database) -> None:
    db = _fresh(database)
    source = add_user_message(db, "user-1", content="记一下下午的工作")
    long_task = "长" * 260
    raw_tasks = [
        "  核对北京觅可银行日记账  ",
        "",
        "   ",
        123,
        None,
        {"task": "不应保留"},
        ["嵌套数组"],
        "开具发票",
        long_task,
        "审核费用报销单",
        "付款",
    ]
    raw_tasks += [f"补充事项 {i}" for i in range(30)]
    payload = _call_tool(
        db,
        "create_record",
        {
            "kind": "work_log",
            "title": "下午工作",
            "occurredOn": "2026-12-22",
            "data": {"tasks": raw_tasks, "note": "内部备注", "amount": "13800", "account": "622200001111"},
        },
        key="worklog-1",
        source=source.id,
    )
    assert payload["ok"] is True and payload["applied"] is True
    record_id = payload["resourceId"]
    assert payload["card"]["kind"] == "work_log"
    tasks = payload["card"]["tasks"]
    assert len(tasks) == 20
    assert tasks[:4] == ["核对北京觅可银行日记账", "开具发票", "长" * 200, "审核费用报销单"]
    assert tasks[4] == "付款"
    assert all(isinstance(t, str) and 0 < len(t) <= 200 for t in tasks)
    assert len(set(tasks[:5])) == 5
    card_blob = json.dumps(payload["card"], ensure_ascii=False)
    for secret in ("内部备注", "622200001111", "13800", "不应保留", "嵌套数组"):
        assert secret not in card_blob
    # Only the single work_log record exists; data.tasks stays in Record.data untouched.
    assert _count(db, Record) == 1
    record = db.get(Record, record_id)
    assert record.kind == "work_log"
    assert record.data["tasks"] == raw_tasks
    assert record.data["note"] == "内部备注"
    block = payload["blocks"][0]
    assert block["type"] == "record_card" and block["props"]["tasks"] == tasks


def test_record_card_tasks_default_empty_and_ignore_non_list_or_other_kinds(database) -> None:
    db = _fresh(database)
    tea = make_record(
        db,
        anchor=UTC_NOW,
        kind="tea_time",
        title="下午茶",
        occurredOn="2026-12-22",
        primaryValue="1.5",
        primaryUnit="cup",
        data={"note": "少糖-不应展示", "tasks": "不是数组"},
    )
    tea_card = blocks_service.build_record_card(db, tea)
    assert tea_card["tasks"] == []
    assert "少糖-不应展示" not in json.dumps(tea_card, ensure_ascii=False)

    water = make_record(
        db,
        anchor=UTC_NOW,
        kind="water",
        title="喝水",
        occurredOn="2026-12-22",
        data={"amount": "两杯"},
    )
    assert blocks_service.build_record_card(db, water)["tasks"] == []

    exercise = make_record(
        db,
        anchor=UTC_NOW,
        kind="exercise",
        title="跑步 30 分钟",
        occurredOn="2026-12-22",
        primaryValue="30",
        primaryUnit="minute",
        data={"exercises": ["跑步"], "note": "公园"},
    )
    exercise_card = blocks_service.build_record_card(db, exercise)
    assert exercise_card["tags"] == ["跑步"]
    assert exercise_card["tasks"] == []
    assert "公园" not in json.dumps(exercise_card, ensure_ascii=False)
    # Round-trip validation stays strict for the new field.
    assert blocks_service.validate_or_build_block("record_card", exercise_card) == exercise_card


def test_record_card_schema_bounds_tasks(database) -> None:
    db = _fresh(database)
    record = make_record(
        db, anchor=UTC_NOW, kind="work_log", title="工作", occurredOn="2026-12-22", data={"tasks": ["事项一"]}
    )
    card = blocks_service.build_record_card(db, record)
    assert card["tasks"] == ["事项一"]
    for bad_tasks in (["x"] * 21, ["x" * 201], [123], ["ok", ""], "not-a-list"):
        with pytest.raises(blocks_service.BlockValidationError):
            blocks_service.validate_or_build_block("record_card", {**card, "tasks": bad_tasks})


def test_query_stats_for_work_log_counts_records_and_never_invents_task_totals(database) -> None:
    db = _fresh(database)
    source = add_user_message(db, "user-1", content="记一下下午的工作")
    created = _call_tool(db, "create_record", _work_log_args(), key="worklog-stats", source=source.id)
    assert created["ok"] is True
    window = {"occurredOnFrom": "2026-12-22", "occurredOnTo": "2026-12-22"}
    counted = _call_tool(
        db,
        "query_stats",
        {"kind": "work_log", "aggregation": "count", **window},
        key="worklog-stats-count",
        source=source.id,
    )
    assert counted["ok"] is True
    assert counted["result"]["recordCount"] == 1
    assert counted["result"]["empty"] is False
    # work_log has no numeric primary value: the server must return an honest empty
    # result instead of inventing a total from data.tasks.
    summed = _call_tool(
        db,
        "query_stats",
        {"kind": "work_log", "metric": "primary", "aggregation": "sum", **window},
        key="worklog-stats-sum",
        source=source.id,
    )
    assert summed["ok"] is True
    assert summed["result"]["empty"] is True
    assert summed["result"]["value"] is None
    assert "tasks" not in json.dumps(summed["result"], ensure_ascii=False).lower()


def test_work_log_tasks_survive_title_update_data_update_void_and_history_refresh(database) -> None:
    db = _fresh(database)
    source = add_user_message(db, "user-1", content="记一下下午的工作")
    created = _call_tool(
        db,
        "create_record",
        {
            "kind": "work_log",
            "title": "下午工作",
            "occurredOn": "2026-12-22",
            "data": {"tasks": ["核对银行日记账", "开具发票"], "note": "内部备注一"},
        },
        key="flow-create",
        source=source.id,
    )
    record_id = created["resourceId"]
    assert created["card"]["tasks"] == ["核对银行日记账", "开具发票"]
    assistant = add_assistant_message(db, "user-1", content="已记录，详情见卡片。")
    blocks_service.persist_blocks(db, "user-1", assistant.id, created["blocks"], commit=True)

    def refreshed_props() -> dict:
        page = chat_service.list_chat_messages(db, "user-1", limit=30, now=RUN_STAMP)
        for message in page["messages"]:
            if message["role"] == "assistant" and message["id"] == assistant.id:
                assert len(message["blocks"]) == 1
                return message["blocks"][0]["props"]
        raise AssertionError("assistant message missing from history")

    assert refreshed_props()["tasks"] == ["核对银行日记账", "开具发票"]

    # 1) Title-only update: data.tasks is preserved in the row and in the returned card.
    renamed = _call_tool(
        db, "update_record", {"recordId": record_id, "changes": {"title": "下午工作（已完成）"}}, key="flow-title", source=source.id
    )
    assert renamed["ok"] is True
    assert renamed["card"]["title"] == "下午工作（已完成）"
    assert renamed["card"]["tasks"] == ["核对银行日记账", "开具发票"]
    assert db.get(Record, record_id).data["tasks"] == ["核对银行日记账", "开具发票"]
    assert db.get(Record, record_id).data["note"] == "内部备注一"
    assert refreshed_props()["title"] == "下午工作（已完成）"
    assert refreshed_props()["tasks"] == ["核对银行日记账", "开具发票"]

    # 2) Replacing data.tasks updates the returned card and the refreshed history card.
    replaced = _call_tool(
        db,
        "update_record",
        {
            "recordId": record_id,
            "changes": {
                "data": {
                    "tasks": ["核对银行日记账", "开具发票", "审核费用报销单", "付款"],
                    "note": "内部备注二",
                }
            },
        },
        key="flow-data",
        source=source.id,
    )
    assert replaced["ok"] is True
    assert replaced["card"]["tasks"] == ["核对银行日记账", "开具发票", "审核费用报销单", "付款"]
    blob = json.dumps(replaced["card"], ensure_ascii=False)
    assert "内部备注二" not in blob and "内部备注一" not in blob
    assert refreshed_props()["tasks"] == ["核对银行日记账", "开具发票", "审核费用报销单", "付款"]
    assert "内部备注二" not in json.dumps(refreshed_props(), ensure_ascii=False)

    # 3) Voiding keeps tasks; the canonical card and the refreshed history agree.
    voided = _call_tool(db, "void_record", {"recordId": record_id}, key="flow-void", source=source.id)
    assert voided["ok"] is True and voided["applied"] is True
    assert voided["card"]["status"] == "voided"
    assert voided["card"]["tasks"] == ["核对银行日记账", "开具发票", "审核费用报销单", "付款"]
    assert voided["blocks"][0]["props"]["tasks"] == ["核对银行日记账", "开具发票", "审核费用报销单", "付款"]
    after_void = refreshed_props()
    assert after_void["status"] == "voided"
    assert after_void["tasks"] == ["核对银行日记账", "开具发票", "审核费用报销单", "付款"]
    assert "内部备注二" not in json.dumps(after_void, ensure_ascii=False)


def test_unknown_kind_record_card_has_empty_tasks_when_no_task_list(database) -> None:
    db = _fresh(database)
    unknown = make_record(
        db,
        anchor=UTC_NOW,
        kind="tea_time",
        title="下午茶",
        occurredOn="2026-12-22",
        primaryValue="1.5",
        primaryUnit="cup",
        data={"note": "少糖"},
    )
    raw = blocks_service.record_card_props(unknown)
    assert raw["kind"] == "tea_time"
    assert raw["tasks"] == []
    assert "少糖" not in json.dumps(raw, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 7. Same assistant reply: repeated identical create_record is collapsed
# ---------------------------------------------------------------------------


def test_same_reply_three_identical_creates_yield_one_record_one_card_across_turns_two(
    database,
) -> None:
    """Acceptance shape: turn 1 records lunch once; turn 2 repeats it and the model
    (wrongly) emits the identical create_record three times in that same reply."""
    db = _fresh(database)
    args = _lunch_args()
    first = ScriptedProvider([_create_call(args), ModelTurn(text="已记录。")])
    a1 = chat_service.send_chat_message(
        db, "user-1", "今天午饭花了35元", "same-reply-1", provider=first, now=RUN_STAMP
    )["assistantMessage"]
    assert [b["type"] for b in a1["blocks"]] == ["record_card"]
    first_record_id = a1["blocks"][0]["props"]["recordId"]

    second = ScriptedProvider(
        [
            _create_call(args, call_id="c1"),
            _create_call(args, call_id="c2"),
            _create_call(args, call_id="c3"),
            ModelTurn(text="已记录，详情见卡片。"),
        ]
    )
    a2 = chat_service.send_chat_message(
        db,
        "user-1",
        "再帮我记一条今天的午饭，也是35元",
        "same-reply-2",
        provider=second,
        now=RUN_STAMP + timedelta(seconds=30),
    )["assistantMessage"]
    assert a2["text"] == "已记录，详情见卡片。"
    assert [b["type"] for b in a2["blocks"]] == ["record_card"]
    second_record_id = a2["blocks"][0]["props"]["recordId"]
    assert second_record_id != first_record_id

    payloads = _tool_messages(second)
    assert len(payloads) == 3
    assert payloads[0]["ok"] is True and payloads[0]["applied"] is True
    assert payloads[0].get("skipped") is not True
    for payload in payloads[1:]:
        assert payload["ok"] is True
        assert payload["applied"] is False
        assert payload["skipped"] is True
        assert payload["duplicate"] is True
        assert payload["resourceId"] == second_record_id
        assert payload["blocks"] == []
        assert payload["duplicateScope"] == "same_assistant_reply"
        assert payload["message"] == (
            "本轮已经创建过完全相同的记录，本次未重复新增、未重复出卡；"
            "请保留已创建的记录，不要撤销它，也不要再次保存。"
        )

    records = list(db.scalars(select(Record)))
    assert len(records) == 2
    assert {r.id for r in records} == {first_record_id, second_record_id}
    assert all(r.status == "active" for r in records)  # no extra voided rows were needed
    assert _count(db, AssistantBlock) == 2  # exactly one card per user turn
    assert _count(db, ToolExecution) == 2  # the two skipped calls leave no audit rows
    assert db.get(Record, first_record_id).status == "active"


def test_same_reply_dedupe_does_not_cache_failures_and_keeps_distinct_args(database) -> None:
    db = _fresh(database)
    invalid = _lunch_args(primaryUnit=None)
    corrected = _lunch_args()
    other = _lunch_args(title="咖啡 18 元", primaryValue="18", category="饮品")
    scripted = ScriptedProvider(
        [
            _create_call(invalid, call_id="c1"),
            _create_call(invalid, call_id="c2"),
            _create_call(corrected, call_id="c3"),
            _create_call(corrected, call_id="c4"),
            _create_call(other, call_id="c5"),
            ModelTurn(text="已记录。"),
        ]
    )
    assistant = chat_service.send_chat_message(
        db,
        "user-1",
        "今天午饭35元，咖啡18元",
        "same-reply-mixed",
        provider=scripted,
        now=RUN_STAMP,
    )["assistantMessage"]
    payloads = _tool_messages(scripted)
    assert [p["ok"] for p in payloads] == [False, False, True, True, True]
    assert payloads[0]["error"]["code"] == "VALIDATION_ERROR"
    # A failed first call is not cached: the same failing call still fails normally.
    assert payloads[1]["error"]["code"] == "VALIDATION_ERROR"
    assert payloads[1].get("duplicate") is not True
    assert payloads[2]["applied"] is True
    assert payloads[3]["applied"] is False and payloads[3]["duplicate"] is True
    assert payloads[3]["resourceId"] == payloads[2]["resourceId"]
    assert payloads[4]["applied"] is True
    assert payloads[4]["resourceId"] != payloads[2]["resourceId"]
    assert payloads[4].get("duplicate") is not True
    assert [b["type"] for b in assistant["blocks"]] == ["record_card", "record_card"]
    assert _count(db, Record) == 2
    assert _count(db, ToolExecution) == 2


def test_same_reply_dedupe_treats_equivalent_decimal_arguments_as_same_fingerprint(database) -> None:
    db = _fresh(database)
    first_args = _lunch_args(primaryValue="35")
    equivalent = _lunch_args(primaryValue="35.0", title="  午饭 35 元  ")
    scripted = ScriptedProvider(
        [
            _create_call(first_args, call_id="c1"),
            _create_call(equivalent, call_id="c2"),
            ModelTurn(text="已记录。"),
        ]
    )
    assistant = chat_service.send_chat_message(
        db, "user-1", "今天午饭花了35元", "same-reply-equiv", provider=scripted, now=RUN_STAMP
    )["assistantMessage"]
    payloads = _tool_messages(scripted)
    assert payloads[0]["applied"] is True
    assert payloads[1]["duplicate"] is True and payloads[1]["applied"] is False
    assert payloads[1]["resourceId"] == payloads[0]["resourceId"]
    assert len(assistant["blocks"]) == 1
    assert _count(db, Record) == 1


# ---------------------------------------------------------------------------
# 8. Sleep attribution: explicit date wins, midnight "昨晚" asks first
# ---------------------------------------------------------------------------

EARLY_MORNING_0045 = datetime(2026, 12, 22, 16, 45, 0)  # 2026-12-23 00:45 Asia/Shanghai
MORNING_1223_1000 = datetime(2026, 12, 23, 2, 0, 0)  # 2026-12-23 10:00 Asia/Shanghai


def _sleep_args(occurred_on: str, **overrides) -> dict:
    args = {
        "kind": "sleep",
        "title": "睡眠 7 小时",
        "occurredOn": occurred_on,
        "primaryValue": "7",
        "primaryUnit": "hour",
    }
    args.update(overrides)
    return args


def test_sleep_explicit_dates_are_kept_and_plain_last_night_defaults_to_wake_day(database) -> None:
    db = _fresh(database)
    cases = [
        ("上周五晚上那次睡了7小时", "2026-12-18"),
        ("上周六晚上那次睡了7小时", "2026-12-19"),
        ("12月18日晚上那次睡了7小时", "2026-12-18"),
        ("昨晚睡了7小时", "2026-12-23"),
    ]
    got: list[str] = []
    for index, (text, occurred_on) in enumerate(cases):
        scripted = ScriptedProvider(
            [_create_call(_sleep_args(occurred_on)), ModelTurn(text="已记录，详情见卡片。")]
        )
        assistant = chat_service.send_chat_message(
            db,
            "user-1",
            text,
            f"sleep-date-{index}",
            provider=scripted,
            now=MORNING_1223_1000,
        )["assistantMessage"]
        assert [b["type"] for b in assistant["blocks"]] == ["record_card"]
        card = assistant["blocks"][0]["props"]
        assert card["kind"] == "sleep"
        assert card["title"] == "睡眠 7 小时"
        got.append(card["occurredOn"])
    # The server never rewrites a user-specified sleep date to the wake day.
    assert got == ["2026-12-18", "2026-12-19", "2026-12-18", "2026-12-23"]
    assert _count(db, Record) == len(cases)
    assert _count(db, ToolExecution) == len(cases)


def test_sleep_midnight_ambiguity_guard_asks_before_writing(database) -> None:
    db = _fresh(database)
    text = "现在是凌晨12点45分，昨晚睡了7小时"

    # A model that already follows the prompt and only asks is left untouched.
    asking = ScriptedProvider(
        [ModelTurn(text="现在是凌晨，你说的“昨晚”是指刚过去的深夜，还是前一夜？")]
    )
    asked = chat_service.send_chat_message(
        db, "user-1", text, "sleep-ask-1", provider=asking, now=EARLY_MORNING_0045
    )["assistantMessage"]
    assert asked["text"] == "现在是凌晨，你说的“昨晚”是指刚过去的深夜，还是前一夜？"
    assert asked["blocks"] == []
    assert _count(db, Record) == 0

    # A model that ignores the prompt and tries to write is stopped server-side.
    scripted = ScriptedProvider(
        [
            _create_call(_sleep_args("2026-12-23")),
            ModelTurn(text="已经帮你记下了，昨晚睡了7小时（12月23日）。"),
        ]
    )
    blocked = chat_service.send_chat_message(
        db, "user-1", text, "sleep-ask-2", provider=scripted, now=EARLY_MORNING_0045
    )["assistantMessage"]
    assert blocked["blocks"] == []
    assert blocked["text"] == chat_service.SLEEP_CLARIFY_TEXT
    assert "已经帮你记下" not in blocked["text"]
    payload = _tool_messages(scripted)[0]
    assert payload["ok"] is True
    assert payload["applied"] is False
    assert payload["skipped"] is True
    assert payload["needsClarification"] is True
    assert payload["skippedReason"] == "sleep_midnight_ambiguity"
    assert payload["blocks"] == []
    assert "凌晨" in payload["message"] and "确认" in payload["message"]
    assert _count(db, Record) == 0
    assert _count(db, ToolExecution) == 0
    assert _count(db, AssistantBlock) == 0

    # After the user clarifies (no "昨晚"), the confirmed date is recorded normally.
    confirmed = ScriptedProvider(
        [_create_call(_sleep_args("2026-12-23")), ModelTurn(text="已记录，详情见卡片。")]
    )
    recorded = chat_service.send_chat_message(
        db,
        "user-1",
        "是今天凌晨刚睡的那一觉，记在今天",
        "sleep-ask-3",
        provider=confirmed,
        now=EARLY_MORNING_0045 + timedelta(minutes=5),
    )["assistantMessage"]
    assert [b["type"] for b in recorded["blocks"]] == ["record_card"]
    assert recorded["blocks"][0]["props"]["occurredOn"] == "2026-12-23"
    assert _count(db, Record) == 1


def test_sleep_midnight_guard_is_narrow_and_allows_explicit_dates_and_daytime(database) -> None:
    db = _fresh(database)
    cases = [
        # explicit weekday/date at 00:45 -> allowed, user-specified date is kept
        ("上周五晚上那次睡了7小时", EARLY_MORNING_0045, "2026-12-18"),
        ("昨晚，12月22日晚上那次睡了7小时", EARLY_MORNING_0045, "2026-12-22"),
        # daytime "昨晚" -> allowed, wake day (today) is used
        ("昨晚睡了7小时", MORNING_1223_1000, "2026-12-23"),
    ]
    for index, (text, stamp, occurred_on) in enumerate(cases):
        scripted = ScriptedProvider(
            [_create_call(_sleep_args(occurred_on)), ModelTurn(text="已记录，详情见卡片。")]
        )
        assistant = chat_service.send_chat_message(
            db, "user-1", text, f"sleep-narrow-{index}", provider=scripted, now=stamp
        )["assistantMessage"]
        assert [b["type"] for b in assistant["blocks"]] == ["record_card"], text
        assert assistant["blocks"][0]["props"]["occurredOn"] == occurred_on
        payload = _tool_messages(scripted)[0]
        assert payload["applied"] is True and payload.get("needsClarification") is not True
    assert _count(db, Record) == len(cases)

    # Other kinds are never touched by the sleep ambiguity guard.
    scripted = ScriptedProvider(
        [
            _create_call(
                {
                    "kind": "water",
                    "title": "喝水",
                    "occurredOn": "2026-12-23",
                    "primaryValue": "250",
                    "primaryUnit": "ml",
                }
            ),
            ModelTurn(text="已记录。"),
        ]
    )
    assistant = chat_service.send_chat_message(
        db, "user-1", "昨晚喝了水", "sleep-narrow-water", provider=scripted, now=EARLY_MORNING_0045
    )["assistantMessage"]
    assert [b["type"] for b in assistant["blocks"]] == ["record_card"]
    assert _tool_messages(scripted)[0]["applied"] is True


def test_sleep_midnight_guard_also_handles_yesterday_evening_wording_and_rule_provider(database) -> None:
    db = _fresh(database)
    for index, text in enumerate(["昨天晚上睡了7小时", "昨夜睡了7小时"]):
        scripted = ScriptedProvider(
            [_create_call(_sleep_args("2026-12-23")), ModelTurn(text="已记录。")]
        )
        assistant = chat_service.send_chat_message(
            db, "user-1", text, f"sleep-variant-{index}", provider=scripted, now=EARLY_MORNING_0045
        )["assistantMessage"]
        assert assistant["blocks"] == []
        payload = _tool_messages(scripted)[0]
        assert payload["skipped"] is True and payload["needsClarification"] is True
    assert _count(db, Record) == 0

    # Rule provider at 00:45: its sleep create is stopped and its "已记录" text is
    # replaced by the clarification question instead of lying about a write.
    rule = RuleBasedProvider()
    assistant = chat_service.send_chat_message(
        db, "user-1", "昨晚睡了7小时", "sleep-rule-midnight", provider=rule, now=EARLY_MORNING_0045
    )["assistantMessage"]
    assert assistant["blocks"] == []
    assert assistant["text"] == chat_service.SLEEP_CLARIFY_TEXT
    assert _count(db, Record) == 0
    assert _count(db, ToolExecution) == 0
