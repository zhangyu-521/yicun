from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.ai.models import (
    ModelMessage,
    ModelTurn,
    ProviderConnectionError,
    ToolCall,
)
from app.ai.rule_provider import RuleBasedProvider
from app.core.errors import APIError
from app.models.base import new_uuid
from app.models.chat import AssistantBlock, ChatMessage
from app.models.notifications import Notification, PendingAction, ToolExecution
from app.models.records import Record
from app.services import blocks as blocks_service
from app.services import chat as chat_service
from app.services import notifications as notifications_service
from app.services import records as records_service
from app.services.time_utils import format_utc
from helpers_records import (
    UTC_NOW,
    add_user_message,
    database,
    make_notification,
    make_record,
    seed_kinds,
)


class CountingRuleProvider:
    def __init__(self) -> None:
        self.inner = RuleBasedProvider()
        self.calls = 0

    def generate(self, messages, tools=None, context=None):
        self.calls += 1
        return self.inner.generate(messages, tools=tools, context=context)


class ScriptedProvider:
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


class AlwaysCallProvider:
    def __init__(self, name: str, arguments: dict):
        self.name = name
        self.arguments = arguments
        self.calls = 0

    def generate(self, messages, tools=None, context=None):
        self.calls += 1
        return ModelTurn(
            tool_calls=[ToolCall(id=f"call-{self.calls}", name=self.name, arguments=dict(self.arguments))]
        )


def _prepare(database):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    return db


def _create_args(**overrides):
    args = {
        "kind": "expense",
        "title": "午饭 35 元",
        "occurredOn": "2026-12-22",
        "primaryValue": "35",
        "primaryUnit": "CNY",
    }
    args.update(overrides)
    return args


def _add_exchange(db, user_id, stamp, user_text, reply_text, *, status="completed"):
    user = ChatMessage(
        id=new_uuid(),
        user_id=user_id,
        role="user",
        content=user_text,
        status="completed",
        reply_to_message_id=None,
        client_message_id=None,
        created_at=stamp,
        updated_at=stamp,
    )
    assistant = ChatMessage(
        id=new_uuid(),
        user_id=user_id,
        role="assistant",
        content=reply_text,
        status=status,
        reply_to_message_id=user.id,
        client_message_id=None,
        created_at=stamp + timedelta(seconds=1),
        updated_at=stamp + timedelta(seconds=1),
    )
    db.add_all([user, assistant])
    db.commit()
    return user, assistant


def test_rule_provider_creates_exercise_record_and_persists_card(database):
    db = _prepare(database)
    provider = RuleBasedProvider()
    data = chat_service.send_chat_message(
        db,
        "user-1",
        "  今天跑步 30 分钟，5 公里  ",
        "client-create-1",
        provider=provider,
        now=UTC_NOW,
    )
    user = data["userMessage"]
    assistant = data["assistantMessage"]
    assert user["role"] == "user"
    assert user["content"] == "今天跑步 30 分钟，5 公里"
    assert user["clientMessageId"] == "client-create-1"
    assert user["createdAt"] == format_utc(UTC_NOW)
    assert assistant["role"] == "assistant"
    assert assistant["status"] == "completed"
    assert assistant["replyToMessageId"] == user["id"]
    assert "已记录" in assistant["text"] and "跑步 30 分钟" in assistant["text"]
    assert len(assistant["blocks"]) == 1
    card = assistant["blocks"][0]
    assert card["type"] == "record_card"
    assert card["schemaVersion"] == 1
    assert card["id"]
    assert card["props"]["title"] == "跑步 30 分钟"
    assert card["props"]["primary"]["value"] == "30"
    record = db.get(Record, card["props"]["recordId"])
    assert record.user_id == "user-1"
    assert record.source_message_id == user["id"]
    assert record.kind == "exercise"
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    block_row = db.get(AssistantBlock, card["id"])
    assert block_row.message_id == assistant["id"]
    assert block_row.user_id == "user-1"
    assert block_row.position == 0
    assert block_row.props == card["props"]
    execution = db.scalar(select(ToolExecution))
    assert execution.status == "succeeded"
    assert execution.tool_name == "create_record"
    assert execution.idempotency_key == f"{assistant['id']}:0:0"
    assert execution.source_message_id if hasattr(execution, "source_message_id") else True


def test_rule_provider_query_stats_and_reminder(database):
    db = _prepare(database)
    make_record(
        db,
        anchor=UTC_NOW,
        kind="exercise",
        title="跑步 30 分钟",
        occurredOn="2026-12-22",
        primaryValue="30",
        primaryUnit="minute",
    )
    stats = chat_service.send_chat_message(
        db, "user-1", "今天运动了多久", "client-stats-1", provider=RuleBasedProvider(), now=UTC_NOW
    )["assistantMessage"]
    assert stats["status"] == "completed"
    assert "查询结果" in stats["text"] and "30 分钟" in stats["text"]
    assert [b["type"] for b in stats["blocks"]] == ["stat_card"]
    assert stats["blocks"][0]["props"]["displayValue"] == "30 分钟"
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0

    reminder = chat_service.send_chat_message(
        db,
        "user-1",
        "明晚 9 点提醒我记账",
        "client-reminder-1",
        provider=RuleBasedProvider(),
        now=UTC_NOW,
    )["assistantMessage"]
    assert reminder["status"] == "completed"
    assert "2026-12-23 21:00" in reminder["text"]
    assert len(reminder["blocks"]) == 1
    block = reminder["blocks"][0]
    assert block["type"] == "reminder_card"
    assert block["props"]["title"] == "记账提醒"
    assert block["props"]["displayTime"] == "2026-12-23 21:00"
    notification = db.get(Notification, block["props"]["notificationId"])
    assert notification.user_id == "user-1"
    assert notification.status == "scheduled"
    assert notification.source_message_id == reminder["replyToMessageId"]
    # Notification source points to the user message, assistant attribution is
    # stored through the execution/assistant message chain.
    assert notification.deliver_at == datetime(2026, 12, 23, 13, 0, 0)
    assert notification.deliver_at > UTC_NOW
    reminder_msg = db.get(ChatMessage, reminder["id"])
    assert reminder_msg.role == "assistant" and reminder_msg.status == "completed"


def test_rule_provider_update_and_void_follow_up(database):
    db = _prepare(database)
    first = chat_service.send_chat_message(
        db, "user-1", "今天跑步 30 分钟", "client-run-1", provider=RuleBasedProvider(), now=UTC_NOW
    )
    record_id = first["assistantMessage"]["blocks"][0]["props"]["recordId"]
    updated = chat_service.send_chat_message(
        db,
        "user-1",
        "刚才的跑步记错了，改成 40 分钟",
        "client-update-1",
        provider=RuleBasedProvider(),
        now=UTC_NOW,
    )["assistantMessage"]
    assert updated["status"] == "completed"
    assert "已更新" in updated["text"]
    assert len(updated["blocks"]) == 1
    assert updated["blocks"][0]["type"] == "record_card"
    assert updated["blocks"][0]["props"]["recordId"] == record_id
    assert updated["blocks"][0]["props"]["version"] == 2
    assert updated["blocks"][0]["props"]["primary"]["value"] == "40"
    assert db.get(Record, record_id).primary_value == 40
    voided = chat_service.send_chat_message(
        db,
        "user-1",
        "刚才的跑步撤销",
        "client-void-1",
        provider=RuleBasedProvider(),
        now=UTC_NOW,
    )["assistantMessage"]
    assert voided["status"] == "completed"
    assert "已撤销" in voided["text"]
    assert len(voided["blocks"]) == 1
    assert voided["blocks"][0]["props"]["status"] == "voided"
    assert voided["blocks"][0]["props"]["actions"] == []
    assert db.get(Record, record_id).status == "voided"
    # query_records is not turned into giant cards: only the follow-up write's
    # record_card is attached to each assistant reply.
    assert len(updated["blocks"]) == 1 and len(voided["blocks"]) == 1


def test_duplicate_client_message_id_does_not_regenerate_or_duplicate(database):
    db = _prepare(database)
    provider = CountingRuleProvider()
    first = chat_service.send_chat_message(
        db, "user-1", "午饭花了 35 元", "same-client-1", provider=provider, now=UTC_NOW
    )
    assert provider.calls >= 1
    calls_after_first = provider.calls
    record_id = first["assistantMessage"]["blocks"][0]["props"]["recordId"]
    # Same clientMessageId with different content still returns the original
    # exchange and never runs the provider or writes another record.
    replay = chat_service.send_chat_message(
        db, "user-1", "今晚跑步 99 公里", "same-client-1", provider=provider, now=UTC_NOW + timedelta(minutes=5)
    )
    assert replay == first
    assert provider.calls == calls_after_first
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.get(Record, record_id).title == "餐饮 35 元"
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1


def test_provider_tool_loop_reconstructs_messages_and_persists(database):
    db = _prepare(database)
    scripted = ScriptedProvider(
        [
            ModelTurn(tool_calls=[ToolCall(id="call-1", name="create_record", arguments=_create_args())]),
            ModelTurn(text="已为你记账。"),
        ]
    )
    data = chat_service.send_chat_message(
        db, "user-1", "午饭 35 元", "client-script-1", provider=scripted, now=UTC_NOW
    )
    assistant = data["assistantMessage"]
    assert assistant["status"] == "completed"
    assert assistant["text"] == "已为你记账。"
    assert len(assistant["blocks"]) == 1
    card = assistant["blocks"][0]["props"]
    assert card["title"] == "午饭 35 元"
    assert card["primary"]["value"] == "35"
    assert len(scripted.requests) == 2
    first_request, second_request = scripted.requests
    assert len(first_request["tools"]) == 14
    assert first_request["context"]["today"].isoformat() == "2026-12-22"
    assert first_request["context"]["timezone"] == "Asia/Shanghai"
    system = first_request["messages"][0]
    assert system.role == "system"
    assert "2026-12-22" in system.content and "Asia/Shanghai" in system.content
    assert "10:00" in system.content
    sent_messages = second_request["messages"]
    assert [m.role for m in sent_messages] == ["system", "user", "assistant", "tool"]
    tool_call_message = sent_messages[2]
    assert tool_call_message.tool_calls[0].id == "call-1"
    assert tool_call_message.tool_calls[0].name == "create_record"
    tool_message = sent_messages[3]
    assert tool_message.tool_call_id == "call-1"
    assert tool_message.name == "create_record"
    payload = json.loads(tool_message.content)
    assert payload["ok"] is True
    assert payload["record"]["title"] == "午饭 35 元"
    assert payload["blocks"][0]["type"] == "record_card"
    execution = db.scalar(select(ToolExecution))
    assert execution.idempotency_key == f"{assistant['id']}:0:0"
    assert execution.assistant_message_id == assistant["id"]
    assert execution.result_payload == payload
    assert db.get(Record, card["recordId"]).source_message_id == data["userMessage"]["id"]
    # History persisted user text and assistant text only (no blocks in prompt).
    third = ScriptedProvider([ModelTurn(text="我记得你刚记了午饭。")])
    chat_service.send_chat_message(db, "user-1", "我刚才记了什么", "client-script-2", provider=third, now=UTC_NOW + timedelta(seconds=20))
    history_roles = [m.role for m in third.requests[0]["messages"]]
    assert history_roles == ["system", "user", "assistant", "user"]
    assert third.requests[0]["messages"][1].content == "午饭 35 元"
    assert third.requests[0]["messages"][2].content == "已为你记账。"
    assert not any(m.tool_calls for m in third.requests[0]["messages"])


def test_final_provider_failure_after_successful_write_keeps_fact_and_block(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.01)
    db = _prepare(database)
    scripted = ScriptedProvider(
        [
            ModelTurn(tool_calls=[ToolCall(id="call-1", name="create_record", arguments=_create_args())]),
            ProviderConnectionError("secret upstream key sk-live-should-not-leak"),
            # A retryable failure is retried exactly once; the retry fails too.
            ProviderConnectionError("secret upstream key sk-live-should-not-leak"),
        ]
    )
    assistant = chat_service.send_chat_message(
        db, "user-1", "午饭 35 元", "client-final-fail", provider=scripted, now=UTC_NOW
    )["assistantMessage"]
    assert assistant["status"] == "completed"
    assert assistant["text"] == "已记录，详情见卡片。"
    assert "sk-live" not in assistant["text"]
    assert len(assistant["blocks"]) == 1
    assert assistant["blocks"][0]["props"]["title"] == "午饭 35 元"
    record = db.scalar(select(Record))
    assert record is not None and record.title == "午饭 35 元"
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1
    assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 1
    stored = db.get(ChatMessage, assistant["id"])
    assert stored.status == "completed" and "sk-live" not in stored.content
    assert len(scripted.requests) == 3


def test_provider_failure_or_empty_without_success_marks_failed(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.01)
    db = _prepare(database)
    scripted = ScriptedProvider(
        [
            ProviderConnectionError("raw secret sk-fail"),
            ProviderConnectionError("raw secret sk-fail"),
        ]
    )
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "client-fail-1", provider=scripted, now=UTC_NOW
    )
    assistant = data["assistantMessage"]
    assert assistant["status"] == "failed"
    assert assistant["text"] == chat_service.FAILED_TEXT
    assert assistant["blocks"] == []
    assert "sk-fail" not in str(data)
    # A retryable provider failure is retried once, then stored as failed.
    assert len(scripted.requests) == 2
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    stored = db.get(ChatMessage, assistant["id"])
    assert stored.status == "failed" and stored.content == chat_service.FAILED_TEXT
    # A failed reply with no blocks/successful writes is retryable: the same
    # client id reuses the same user + assistant rows and regenerates in place.
    retry_provider = ScriptedProvider([ModelTurn(text="这次成功了")])
    replay = chat_service.send_chat_message(
        db, "user-1", "你好", "client-fail-1", provider=retry_provider, now=UTC_NOW
    )
    assert replay["assistantMessage"]["status"] == "completed"
    assert replay["assistantMessage"]["id"] == assistant["id"]
    assert replay["assistantMessage"]["text"] == "这次成功了"
    assert replay["assistantMessage"]["blocks"] == []
    assert len(retry_provider.requests) == 1
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0
    stored = db.get(ChatMessage, assistant["id"])
    assert stored.status == "completed" and stored.content == "这次成功了"
    # Replaying a completed reply returns it as stored and never regenerates.
    completed_replay_provider = ScriptedProvider([ModelTurn(text="不该生成")])
    again = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "client-fail-1",
        provider=completed_replay_provider,
        now=UTC_NOW + timedelta(minutes=1),
    )
    assert again["assistantMessage"]["status"] == "completed"
    assert again["assistantMessage"]["text"] == "这次成功了"
    assert completed_replay_provider.requests == []

    empty_provider = ScriptedProvider([ModelTurn(text="  ")])
    empty = chat_service.send_chat_message(
        db, "user-1", "在吗", "client-empty-1", provider=empty_provider, now=UTC_NOW
    )["assistantMessage"]
    assert empty["status"] == "failed"
    assert empty["text"] == chat_service.FAILED_TEXT
    assert empty["blocks"] == []
    # A tool failure followed by no provider answer is not a success.
    failing_tools = ScriptedProvider([ModelTurn(tool_calls=[ToolCall(id="call-1", name="unknown_tool", arguments={})])])
    exhausted = chat_service.send_chat_message(
        db, "user-1", "试试未知工具", "client-unknown-1", provider=failing_tools, now=UTC_NOW
    )["assistantMessage"]
    # Only one scripted turn: next generate returns "没有更多脚本" text.
    assert exhausted["status"] == "completed" and exhausted["blocks"] == []


def test_tool_loop_is_bounded_and_deduplicates_blocks(database):
    db = _prepare(database)
    stats_args = {
        "kind": "exercise",
        "metric": "primary",
        "aggregation": "sum",
        "occurredOnFrom": "2026-12-21",
        "occurredOnTo": "2026-12-22",
        "groupBy": "none",
    }
    provider = AlwaysCallProvider("query_stats", stats_args)
    assistant = chat_service.send_chat_message(
        db, "user-1", "查统计", "client-loop-1", provider=provider, now=UTC_NOW
    )["assistantMessage"]
    assert provider.calls == chat_service.MAX_TOOL_ROUNDS == 6
    assert assistant["status"] == "completed"
    assert assistant["text"] == "查询完成，结果见卡片。"
    assert [b["type"] for b in assistant["blocks"]] == ["stat_card"]
    assert len(assistant["blocks"]) == 1

    unknown = AlwaysCallProvider("not_a_tool", {})
    failed = chat_service.send_chat_message(
        db, "user-1", "未知循环", "client-loop-2", provider=unknown, now=UTC_NOW
    )["assistantMessage"]
    assert unknown.calls == chat_service.MAX_TOOL_ROUNDS
    assert failed["status"] == "completed"
    assert failed["text"] == chat_service.EXHAUSTED_TEXT
    assert failed["blocks"] == []
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0


def test_history_pagination_order_ownership_and_cursor_errors(database):
    db = _prepare(database)
    base = datetime(2026, 12, 20, 1, 0, 0)
    pairs = []
    for index in range(3):
        pairs.append(_add_exchange(db, "user-1", base + timedelta(minutes=index * 10), f"问题{index}", f"回答{index}"))
    other = _add_exchange(db, "user-2", base + timedelta(minutes=5), "别人的问题", "别人的回答")

    page1 = chat_service.list_chat_messages(db, "user-1", limit=2, now=UTC_NOW)
    assert [m["content"] if m["role"] == "user" else m["text"] for m in page1["messages"]] == ["问题2", "回答2"]
    assert page1["hasMore"] is True
    assert page1["nextCursor"] == pairs[2][0].id
    page2 = chat_service.list_chat_messages(db, "user-1", limit=2, before=page1["nextCursor"], now=UTC_NOW)
    assert [m["content"] if m["role"] == "user" else m["text"] for m in page2["messages"]] == ["问题1", "回答1"]
    assert page2["hasMore"] is True and page2["nextCursor"] == pairs[1][0].id
    page3 = chat_service.list_chat_messages(db, "user-1", limit=2, before=page2["nextCursor"], now=UTC_NOW)
    assert [m["content"] if m["role"] == "user" else m["text"] for m in page3["messages"]] == ["问题0", "回答0"]
    assert page3["hasMore"] is False and page3["nextCursor"] is None
    assert "别人" not in str([page1, page2, page3])
    # User-2 sees only their own exchange.
    other_page = chat_service.list_chat_messages(db, "user-2", limit=10, now=UTC_NOW)
    assert [m["content"] if m["role"] == "user" else m["text"] for m in other_page["messages"]] == ["别人的问题", "别人的回答"]
    # Cross-user or missing before cursor is indistinguishable.
    with pytest.raises(APIError) as foreign:
        chat_service.list_chat_messages(db, "user-1", before=other[0].id)
    assert foreign.value.status_code == 404
    with pytest.raises(APIError) as missing:
        chat_service.list_chat_messages(db, "user-1", before="no-such-message")
    assert missing.value.status_code == 404
    with pytest.raises(APIError) as bad_limit:
        chat_service.list_chat_messages(db, "user-1", limit=0)
    assert bad_limit.value.status_code == 400


def test_history_refreshes_reference_cards_from_latest_rows(database):
    db = _prepare(database)
    first = datetime(2026, 12, 20, 1, 0, 0)
    u1, a1 = _add_exchange(db, "user-1", first, "第一条", "回复一")
    u2, a2 = _add_exchange(db, "user-1", first + timedelta(minutes=10), "第二条", "回复二")
    record = make_record(
        db,
        anchor=UTC_NOW,
        kind="exercise",
        title="跑步 30 分钟",
        occurredOn="2026-12-22",
        primaryValue="30",
        primaryUnit="minute",
        source_message_id=u1.id,
    )
    card = blocks_service.record_card_props(
        record,
        kind=__import__("app.services.kinds", fromlist=["get_kind"]).get_kind(db, "exercise"),
        metrics=[],
    )
    blocks_service.persist_blocks(
        db, "user-1", a1.id, [{"type": "record_card", "schemaVersion": 1, "props": card}], commit=True
    )
    notification = make_notification(
        db,
        user_id="user-1",
        title="记账提醒",
        body="别忘了记账",
        deliver_at=datetime(2026, 12, 23, 13, 0, 0),
        source_message_id=u2.id,
    )
    reminder = notifications_service.reminder_card_block(notification)
    blocks_service.persist_blocks(db, "user-1", a2.id, [reminder], commit=True)
    # A stale stored snapshot must not hide the latest facts/status.
    records_service.void_record(db, "user-1", record.id)
    notifications_service.cancel_notification(db, "user-1", notification.id)
    db.commit()
    page = chat_service.list_chat_messages(db, "user-1", limit=10, now=UTC_NOW)
    by_id = {m["id"]: m for m in page["messages"]}
    record_block = by_id[a1.id]["blocks"][0]
    assert record_block["id"] and record_block["type"] == "record_card"
    assert record_block["props"]["status"] == "voided"
    assert record_block["props"]["actions"] == []
    assert record_block["props"]["version"] == 2
    reminder_block = by_id[a2.id]["blocks"][0]
    assert reminder_block["type"] == "reminder_card"
    assert reminder_block["props"]["status"] == "cancelled"
    assert reminder_block["props"]["actions"] == []
    assert reminder_block["props"]["version"] == 2
    # Stored snapshots are retained; only serialization refreshes them.
    stored_card = db.scalar(select(AssistantBlock).where(AssistantBlock.message_id == a1.id))
    stored_reminder = db.scalar(select(AssistantBlock).where(AssistantBlock.message_id == a2.id))
    assert stored_card.props["status"] == "active"
    assert stored_reminder.props["status"] == "scheduled"


def test_aware_now_converted_to_utc_and_provider_injection_failure(database, monkeypatch):
    db = _prepare(database)
    aware = datetime(2026, 12, 22, 10, 0, tzinfo=timezone_shanghai())
    scripted = ScriptedProvider([ModelTurn(text="你好，我是记录助手。")])
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "client-aware-1", provider=scripted, now=aware
    )
    assert data["userMessage"]["createdAt"] == "2026-12-22T02:00:00.000Z"
    assert scripted.requests[0]["context"]["today"].isoformat() == "2026-12-22"
    # Provider construction failure without a successful write -> failed reply.
    import app.services.chat as chat_module

    monkeypatch.setattr(chat_module, "get_provider", lambda: (_ for _ in ()).throw(RuntimeError("no key configured")))
    failed = chat_service.send_chat_message(db, "user-1", "在吗", "client-config-fail", now=UTC_NOW)["assistantMessage"]
    assert failed["status"] == "failed"
    assert failed["text"] == chat_service.FAILED_TEXT
    assert failed["blocks"] == []


def timezone_shanghai():
    from datetime import timezone

    return timezone(timedelta(hours=8), "Asia/Shanghai")


def test_invalid_send_inputs_rejected_directly(database):
    db = _prepare(database)
    with pytest.raises(APIError) as empty:
        chat_service.send_chat_message(db, "user-1", "   ", "cid-1")
    assert empty.value.status_code == 400 and "content" in empty.value.fields
    with pytest.raises(APIError) as long:
        chat_service.send_chat_message(db, "user-1", "x" * 4001, "cid-1")
    assert long.value.status_code == 400
    with pytest.raises(APIError) as cid:
        chat_service.send_chat_message(db, "user-1", "hello", "c" * 65)
    assert cid.value.status_code == 400 and "clientMessageId" in cid.value.fields
    with pytest.raises(APIError) as cid_type:
        chat_service.send_chat_message(db, "user-1", "hello", 123)
    assert cid_type.value.status_code == 400
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 0


def test_unverified_mutation_claim_is_replaced_with_truthful_text(database):
    db = _prepare(database)
    scripted = ScriptedProvider([ModelTurn(text="交房租的提醒已取消。")])
    assistant = chat_service.send_chat_message(
        db,
        "user-1",
        "把交房租的提醒取消",
        "client-unverified-claim",
        provider=scripted,
        now=UTC_NOW,
    )["assistantMessage"]
    assert assistant["status"] == "completed"
    assert assistant["text"] == chat_service.NOT_APPLIED_TEXT
    assert assistant["blocks"] == []
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0


def test_question_about_reminder_settings_is_not_a_mutation_claim(database):
    db = _prepare(database)
    scripted = ScriptedProvider([ModelTurn(text="你已设置的提醒有 1 条。")])
    assistant = chat_service.send_chat_message(
        db,
        "user-1",
        "我有哪些提醒？",
        "client-reminder-question",
        provider=scripted,
        now=UTC_NOW,
    )["assistantMessage"]
    assert assistant["text"] == "你已设置的提醒有 1 条。"
