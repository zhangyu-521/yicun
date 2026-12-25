"""Reflection ("感想") mode: deterministic save, idempotency, cards and seeds.

These tests prove the reflection path never resolves or calls a provider, that
the record/card are built from the regular records + blocks services, and that
retries (including interrupted pending replies) never duplicate a record.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from app.ai.rule_provider import RuleBasedProvider
from app.core.errors import APIError
from app.models.base import new_uuid
from app.models.chat import AssistantBlock, ChatMessage
from app.models.notifications import ToolExecution
from app.models.records import Record
from app.schemas.records import RecordCreate
from app.services import blocks as blocks_service
from app.services import chat as chat_service
from app.services import records as records_service
from app.services import tools as tools_service
from helpers_records import (
    UTC_NOW,
    auth_headers,
    client,
    database,
    make_record,
    seed_kinds,
    set_user_timezone,
)


class ExplodingProvider:
    """A provider that must never be reached by reflection mode."""

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, messages, tools=None, context=None):
        self.calls += 1
        raise AssertionError("provider must never be called in reflection mode")


class CountingRuleProvider:
    """Ordinary chat regression: the provider is called and may still save."""

    def __init__(self) -> None:
        self.inner = RuleBasedProvider()
        self.calls = 0

    def generate(self, messages, tools=None, context=None):
        self.calls += 1
        return self.inner.generate(messages, tools=tools, context=context)


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        lines = [line for line in block.splitlines() if line]
        if not lines:
            continue
        event_name = next(line[7:] for line in lines if line.startswith("event: "))
        data = json.loads(next(line[6:] for line in lines if line.startswith("data: ")))
        events.append((event_name, data))
    return events


def _prepare(database):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    return db


def _count(db, model) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


def _add_pending_exchange(
    db,
    *,
    content: str,
    client_message_id: str,
    stamp: datetime = UTC_NOW,
) -> tuple[ChatMessage, ChatMessage]:
    user = ChatMessage(
        id=new_uuid(),
        user_id="user-1",
        role="user",
        content=content,
        status="completed",
        reply_to_message_id=None,
        client_message_id=client_message_id,
        created_at=stamp,
        updated_at=stamp,
    )
    assistant = ChatMessage(
        id=new_uuid(),
        user_id="user-1",
        role="assistant",
        content="",
        status="pending",
        reply_to_message_id=user.id,
        client_message_id=None,
        created_at=stamp + timedelta(milliseconds=1),
        updated_at=stamp + timedelta(milliseconds=1),
    )
    db.add_all([user, assistant])
    db.commit()
    return user, assistant


# ---------------------------------------------------------------------------
# 1. JSON send: record fields, card, history and no provider/tool loop
# ---------------------------------------------------------------------------
def test_reflection_json_saves_record_card_and_history_without_provider(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    db = _prepare(database)
    provider = ExplodingProvider()
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    headers = auth_headers()

    raw_content = "  今天路过江边，风很轻。\n\n第二行也留着。  "
    trimmed = "今天路过江边，风很轻。\n\n第二行也留着。"
    response = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={
            "content": raw_content,
            "clientMessageId": "refl-json-1",
            "mode": "reflection",
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    data = response.json()["data"]
    user = data["userMessage"]
    assistant = data["assistantMessage"]
    assert set(user) == {"id", "role", "content", "clientMessageId", "createdAt"}
    assert user["role"] == "user" and user["content"] == trimmed
    assert user["clientMessageId"] == "refl-json-1"
    assert set(assistant) == {
        "id", "role", "text", "status", "replyToMessageId", "blocks", "createdAt", "trace"
    }
    assert assistant["role"] == "assistant"
    assert assistant["status"] == "completed"
    assert assistant["text"] == "记下了。"
    assert assistant["replyToMessageId"] == user["id"]
    assert assistant["trace"] == [
        {"key": "message", "label": "读取消息", "status": "done"},
        {"key": "save_reflection", "label": "保存感想", "status": "done"},
    ]
    assert provider.calls == 0

    assert len(assistant["blocks"]) == 1
    block = assistant["blocks"][0]
    assert set(block) == {"id", "type", "schemaVersion", "props"}
    assert block["type"] == "record_card" and block["schemaVersion"] == 1
    props = block["props"]
    record_id = props["recordId"]
    assert props["id"] == record_id and props["kind"] == "reflection"
    assert props["kindName"] == "感想"
    assert props["title"] == "今天路过江边，风很轻。"
    assert props["content"] == trimmed
    assert props["primary"] is None and props["metrics"] == [] and props["tasks"] == []
    assert props["status"] == "active" and props["version"] == 1
    assert [a["name"] for a in props["actions"]] == ["edit_record", "void_record"]
    assert "sourceMessageId" not in props and "source_message_id" not in props

    record = db.get(Record, record_id)
    assert record is not None
    assert record.user_id == "user-1"
    assert record.kind == "reflection" and record.status == "active"
    assert record.version == 1
    assert record.title == "今天路过江边，风很轻。"
    assert record.data == {"content": trimmed}
    assert record.primary_value is None and record.primary_unit is None
    assert record.source_message_id == user["id"]
    # occurred_at is the current time; occurred_on is that instant's local day
    # in the user's default timezone (Asia/Shanghai).
    assert abs((record.occurred_at - datetime.now(UTC).replace(tzinfo=None)).total_seconds()) < 120
    local_day = (
        record.occurred_at.replace(tzinfo=UTC)
        .astimezone(ZoneInfo("Asia/Shanghai"))
        .date()
    )
    assert record.occurred_on == local_day
    assert props["occurredOn"] == local_day.isoformat()
    assert record.category is None

    # Only the two chat rows, one reflection record, one card; no provider call
    # means no AI tool executions either.
    assert _count(db, ChatMessage) == 2
    assert _count(db, Record) == 1
    assert _count(db, AssistantBlock) == 1
    assert _count(db, ToolExecution) == 0
    assert provider.calls == 0

    # Chat history returns exactly the same exchange, including the card prose.
    history = client.get("/api/v1/chat/messages", headers=headers)
    assert history.status_code == 200
    page = history.json()["data"]
    assert [m["role"] for m in page["messages"]] == ["user", "assistant"]
    assert page["messages"][0] == user
    assert page["messages"][1] == assistant

    # Reflection records are ordinary records: queryable by kind with the card.
    listed = client.get(
        "/api/v1/records", params={"kind": "reflection"}, headers=headers
    )
    assert listed.status_code == 200
    cards = listed.json()["data"]["records"]
    assert len(cards) == 1
    assert cards[0] == props


# ---------------------------------------------------------------------------
# 2. Local date + occurred_at, deterministic title rules
# ---------------------------------------------------------------------------
def test_reflection_record_uses_user_local_date_and_current_time(database) -> None:
    db = _prepare(database)
    set_user_timezone(db, "user-1", "America/Los_Angeles")
    provider = ExplodingProvider()

    data = chat_service.send_chat_message(
        db,
        "user-1",
        "  夜里的一点想法\n第二行  ",
        "refl-tz-1",
        provider=provider,
        now=UTC_NOW,
        mode="reflection",
    )
    record = db.scalar(select(Record))
    assert record is not None
    # UTC_NOW is 2026-12-22 02:00 UTC = 2026-12-21 18:00 in Los Angeles.
    assert record.occurred_at == UTC_NOW
    assert record.occurred_on == date(2026, 12, 21)
    assert data["assistantMessage"]["blocks"][0]["props"]["occurredOn"] == "2026-12-21"
    assert record.data == {"content": "夜里的一点想法\n第二行"}
    assert data["userMessage"]["createdAt"] == "2026-12-22T02:00:00.000Z"
    assert data["assistantMessage"]["createdAt"] == "2026-12-22T02:00:00.001Z"
    assert provider.calls == 0


def test_reflection_title_is_deterministic_first_nonempty_line_capped_at_200(
    database,
) -> None:
    db = _prepare(database)
    provider = ExplodingProvider()
    long_first_line = "长" * 250
    content = "\n  \n  " + long_first_line + "  \n不应进入标题的第二行"
    expected_title = "长" * 199 + "…"
    assert len(expected_title) == 200
    assert chat_service.reflection_title(content) == expected_title
    assert chat_service.reflection_title("短" * 200) == "短" * 200
    assert chat_service.reflection_title("\n\n  第一行  \n第二行") == "第一行"
    assert chat_service.reflection_title("单行") == "单行"

    sent = chat_service.send_chat_message(
        db, "user-1", content, "refl-title-1", provider=provider, now=UTC_NOW, mode="reflection"
    )
    props = sent["assistantMessage"]["blocks"][0]["props"]
    assert props["title"] == expected_title
    assert "不应进入标题" not in props["title"]
    record = db.get(Record, props["recordId"])
    assert record.title == expected_title
    assert len(record.title) <= 200
    # The record keeps the full trimmed prose even when the title is truncated.
    assert record.data == {"content": content.strip()}
    assert len(record.data["content"]) == 250 + len("  \n不应进入标题的第二行")
    assert provider.calls == 0

    # Same text under a new clientMessageId is a new reflection with the same
    # deterministic title (proves the title never depends on a model or time).
    again = chat_service.send_chat_message(
        db,
        "user-1",
        content,
        "refl-title-2",
        provider=provider,
        now=UTC_NOW + timedelta(seconds=10),
        mode="reflection",
    )
    assert again["assistantMessage"]["blocks"][0]["props"]["title"] == expected_title
    assert _count(db, Record) == 2
    assert provider.calls == 0


def test_reflection_accepts_full_4000_chars_and_caps_card_content(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    db = _prepare(database)
    monkeypatch.setattr(chat_service, "get_provider", lambda: ExplodingProvider())
    headers = auth_headers()
    text = "感" * 4000
    response = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": text, "clientMessageId": "refl-max-1", "mode": "reflection"},
    )
    assert response.status_code == 200, response.text
    props = response.json()["data"]["assistantMessage"]["blocks"][0]["props"]
    assert props["title"] == "感" * 199 + "…"
    assert len(props["title"]) == 200
    assert len(props["content"]) == 2000
    assert props["content"] == "感" * 2000
    # The record keeps the full original text; only the card is capped.
    record = db.get(Record, props["recordId"])
    assert record.data == {"content": text}

    # 4001 characters are still rejected by the existing message validation.
    too_long = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={
            "content": "x" * 4001,
            "clientMessageId": "refl-too-long-1",
            "mode": "reflection",
        },
    )
    assert too_long.status_code == 400
    assert too_long.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _count(db, ChatMessage) == 2
    assert _count(db, Record) == 1


def test_reflection_saves_control_character_prose_verbatim(database) -> None:
    """Any <=4000-char text is savable, even if JSON escaping exceeds 16KB."""
    db = _prepare(database)
    provider = ExplodingProvider()
    text = "想\x01" * 2000  # 4000 chars; its JSON form is > 16KB.
    assert len(text) == 4000
    sent = chat_service.send_chat_message(
        db,
        "user-1",
        text,
        "refl-ctrl-1",
        provider=provider,
        now=UTC_NOW,
        mode="reflection",
    )
    record = db.scalar(select(Record))
    assert record.data == {"content": text}
    props = sent["assistantMessage"]["blocks"][0]["props"]
    assert props["content"] == text[:2000]
    assert props["title"] == text[:199] + "…"
    assert provider.calls == 0


# ---------------------------------------------------------------------------
# 3. Card content: 2000 cap, reflection-only derivation, no data leak
# ---------------------------------------------------------------------------
def test_record_card_content_is_capped_and_never_leaks_other_data(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    db = _prepare(database)
    monkeypatch.setattr(chat_service, "get_provider", lambda: ExplodingProvider())
    headers = auth_headers()
    created = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "第一条感想", "clientMessageId": "refl-limit-1", "mode": "reflection"},
    )
    assert created.status_code == 200, created.text
    assistant = created.json()["data"]["assistantMessage"]
    base_card = assistant["blocks"][0]["props"]
    record_id = base_card["recordId"]

    # Editing keeps the record general: arbitrary data keys can be stored, but
    # only data.content of a reflection may enter the card, capped at 2000.
    long_text = "甲" * 3000
    patched = client.patch(
        f"/api/v1/records/{record_id}",
        headers=headers,
        json={
            "expectedVersion": 1,
            "data": {
                "content": "  " + long_text + "  ",
                "note": "secret-note-xyz",
                "amount": "hidden-amount-abc",
            },
        },
    )
    assert patched.status_code == 200, patched.text
    card = patched.json()["data"]["card"]
    assert len(card["content"]) == 2000
    assert card["content"] == "甲" * 2000
    serialized = json.dumps(card, ensure_ascii=False)
    assert "secret-note-xyz" not in serialized
    assert "hidden-amount-abc" not in serialized
    assert "data" not in card

    # Chat history rebuilds the card from the same reflected row, so it gets the
    # same capped content and never leaks the extra keys.
    page = client.get("/api/v1/chat/messages", headers=headers).json()["data"]["messages"]
    refreshed = next(m for m in page if m["id"] == assistant["id"])
    refreshed_props = refreshed["blocks"][0]["props"]
    assert refreshed_props["content"] == "甲" * 2000
    assert "secret-note-xyz" not in json.dumps(refreshed, ensure_ascii=False)

    # A voided reflection still shows its prose and keeps no clickable actions.
    voided = client.post(
        f"/api/v1/records/{record_id}/void", headers=headers, json={"expectedVersion": 2}
    )
    assert voided.status_code == 200, voided.text
    void_card = voided.json()["data"]["card"]
    assert void_card["status"] == "voided" and void_card["actions"] == []
    assert void_card["content"] == "甲" * 2000

    # Non-reflection kinds never derive content, even if their data has one.
    expense = make_record(
        db,
        kind="expense",
        title="午饭 35 元",
        occurredOn="2026-12-22",
        primaryValue="35",
        primaryUnit="CNY",
        data={"content": "普通支出不应展示", "note": "hidden-note-abc"},
    )
    expense_card = blocks_service.build_record_card(db, expense)
    assert expense_card["content"] == ""
    assert "普通支出不应展示" not in json.dumps(expense_card, ensure_ascii=False)
    assert "hidden-note-abc" not in json.dumps(expense_card, ensure_ascii=False)

    # Non-string content is ignored as well.
    bare = Record(
        id="tmp-reflection",
        user_id="user-1",
        kind="reflection",
        occurred_at=UTC_NOW,
        occurred_on=date(2026, 12, 22),
        title="非文本",
        data={"content": ["not", "text"], "secret": "hidden-xyz"},
        status="active",
        version=1,
    )
    assert blocks_service.record_card_content(bare) == ""


def test_record_card_content_schema_is_optional_and_bounded(client, database, monkeypatch) -> None:
    _engine, factory = database
    _prepare(database)
    monkeypatch.setattr(chat_service, "get_provider", lambda: ExplodingProvider())
    created = client.post(
        "/api/v1/chat/messages",
        headers=auth_headers(),
        json={"content": "一条感想", "clientMessageId": "refl-schema-1", "mode": "reflection"},
    )
    assert created.status_code == 200, created.text
    base_card = created.json()["data"]["assistantMessage"]["blocks"][0]["props"]
    assert base_card["content"] == "一条感想"

    # Omitting the new optional field remains valid and defaults to "".
    without_content = {key: value for key, value in base_card.items() if key != "content"}
    validated = blocks_service.validate_or_build_block("record_card", without_content)
    assert validated["content"] == ""
    # 2000 characters are accepted; 2001 are rejected by the schema.
    assert (
        blocks_service.validate_or_build_block(
            "record_card", {**base_card, "content": "x" * 2000}
        )["content"]
        == "x" * 2000
    )
    with pytest.raises(blocks_service.BlockValidationError):
        blocks_service.validate_or_build_block(
            "record_card", {**base_card, "content": "x" * 2001}
        )


# ---------------------------------------------------------------------------
# 4. Idempotency: same clientMessageId returns the same exchange, no duplicate
# ---------------------------------------------------------------------------
def test_reflection_idempotent_replay_json_and_sse_returns_same_exchange(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    db = _prepare(database)
    provider = ExplodingProvider()
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    headers = auth_headers()
    body = {"content": "同一条感想", "clientMessageId": "refl-idem-1", "mode": "reflection"}

    first = client.post("/api/v1/chat/messages", headers=headers, json=body)
    assert first.status_code == 200, first.text
    data = first.json()["data"]

    # Retry the same clientMessageId (even with different text): same exchange,
    # no new record/message/block and no provider call.
    replay = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={**body, "content": "不同内容不应覆盖已有记录"},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"] == data

    # Losing the mode on a completed retry still returns the stored reflection
    # and never routes it through the provider.
    as_chat = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={**body, "content": "不同内容", "mode": "chat"},
    )
    assert as_chat.status_code == 200, as_chat.text
    assert as_chat.json()["data"] == data

    # SSE replay also yields the stored exchange in its final done event.
    sse_headers = {**headers, "Accept": "text/event-stream"}
    sse = client.post("/api/v1/chat/messages", headers=sse_headers, json=body)
    assert sse.status_code == 200
    events = _parse_sse(sse.text)
    assert [name for name, _ in events] == ["done"]
    assert events[-1][1]["data"] == data

    assert _count(db, ChatMessage) == 2
    assert _count(db, Record) == 1
    assert _count(db, AssistantBlock) == 1
    assert _count(db, ToolExecution) == 0
    assert provider.calls == 0

    # A different clientMessageId always creates a new reflection, even with
    # identical text: dedupe is by clientMessageId, not by content.
    other = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={**body, "clientMessageId": "refl-idem-2"},
    )
    assert other.status_code == 200, other.text
    other_data = other.json()["data"]
    assert other_data["userMessage"]["id"] != data["userMessage"]["id"]
    assert (
        other_data["assistantMessage"]["blocks"][0]["props"]["recordId"]
        != data["assistantMessage"]["blocks"][0]["props"]["recordId"]
    )
    assert _count(db, Record) == 2
    assert _count(db, ChatMessage) == 4
    assert provider.calls == 0


def test_reflection_sse_progress_and_done_without_provider(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    db = _prepare(database)
    provider = ExplodingProvider()
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    headers = {**auth_headers(), "Accept": "text/event-stream"}
    content = "  夜里写下的一段话  "
    response = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": content, "clientMessageId": "refl-sse-1", "mode": "reflection"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    events = _parse_sse(response.text)
    names = [name for name, _ in events]
    assert "error" not in names
    assert names[-1] == "done"
    progress = [data["progress"] for name, data in events if name == "progress"]
    assert progress == [
        {"key": "message", "label": "读取消息", "status": "active"},
        {"key": "message", "label": "读取消息", "status": "done"},
        {"key": "save_reflection", "label": "保存感想", "status": "active"},
        {"key": "save_reflection", "label": "保存感想", "status": "done"},
    ]
    assert all(set(step) == {"key", "label", "status"} for step in progress)
    # Progress never echoes user prose.
    assert content.strip() not in json.dumps(progress, ensure_ascii=False)

    done = events[-1][1]["data"]
    assistant = done["assistantMessage"]
    assert assistant["status"] == "completed"
    assert assistant["text"] == "记下了。"
    assert assistant["trace"] == [
        {"key": "message", "label": "读取消息", "status": "done"},
        {"key": "save_reflection", "label": "保存感想", "status": "done"},
    ]
    props = assistant["blocks"][0]["props"]
    assert props["kind"] == "reflection"
    assert props["title"] == content.strip()
    assert props["content"] == content.strip()

    record = db.scalar(select(Record))
    assert record.source_message_id == done["userMessage"]["id"]
    assert provider.calls == 0
    assert _count(db, ChatMessage) == 2
    assert _count(db, Record) == 1
    assert _count(db, AssistantBlock) == 1

    history = client.get("/api/v1/chat/messages", headers=auth_headers())
    saved = next(
        m for m in history.json()["data"]["messages"] if m["id"] == assistant["id"]
    )
    assert saved == assistant


# ---------------------------------------------------------------------------
# 5. Validation: illegal mode -> 400 VALIDATION_ERROR; default chat regression
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "mode",
    ["reflections", "", "CHAT", "chat ", "summary", None, 123, True, ["reflection"]],
)
def test_invalid_mode_returns_400_validation_error(client, database, mode) -> None:
    _engine, factory = database
    db = _prepare(database)
    headers = auth_headers()
    payload = {"content": "你好", "clientMessageId": "bad-mode", "mode": mode}
    for accept in ("application/json", "text/event-stream"):
        response = client.post(
            "/api/v1/chat/messages",
            headers={**headers, "Accept": accept},
            json=payload,
        )
        assert response.status_code == 400, (mode, accept, response.text)
        assert response.headers["content-type"].startswith("application/json")
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert "mode" in error["fields"]
    assert _count(db, ChatMessage) == 0
    assert _count(db, Record) == 0
    assert _count(db, AssistantBlock) == 0


def test_service_rejects_invalid_mode_directly(database) -> None:
    db = _prepare(database)
    for mode in ("reflections", "", None, 1):
        with pytest.raises(APIError) as excinfo:
            chat_service.send_chat_message(
                db,
                "user-1",
                "你好",
                "bad-direct",
                provider=ExplodingProvider(),
                mode=mode,  # type: ignore[arg-type]
            )
        assert excinfo.value.status_code == 400
        assert excinfo.value.code == "VALIDATION_ERROR"
        assert "mode" in excinfo.value.fields
    assert _count(db, ChatMessage) == 0
    assert _count(db, Record) == 0


def test_default_and_explicit_chat_mode_keep_existing_ai_flow(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    db = _prepare(database)
    provider = CountingRuleProvider()
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    headers = auth_headers()

    # Omitted mode == "chat": the AI provider runs and saves the exercise.
    default = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "今天跑步 30 分钟", "clientMessageId": "mode-default-1"},
    )
    assert default.status_code == 200, default.text
    assert provider.calls >= 1
    default_assistant = default.json()["data"]["assistantMessage"]
    assert default_assistant["status"] == "completed"
    block = default_assistant["blocks"][0]
    assert block["type"] == "record_card" and block["props"]["kind"] == "exercise"
    assert block["props"]["primary"]["value"] == "30"
    # Non-reflection cards carry no prose and never derive data.content.
    assert block["props"]["content"] == ""
    assert default_assistant["trace"][0]["key"] == "message"
    assert default_assistant["trace"][-1]["key"] == "respond"
    assert any(step["key"].startswith("tool:") for step in default_assistant["trace"])

    # Explicit mode="chat" behaves like the default.
    calls_before = provider.calls
    explicit = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={
            "content": "今天跑步 20 分钟",
            "clientMessageId": "mode-chat-2",
            "mode": "chat",
        },
    )
    assert explicit.status_code == 200, explicit.text
    assert provider.calls > calls_before
    explicit_assistant = explicit.json()["data"]["assistantMessage"]
    assert explicit_assistant["status"] == "completed"
    assert explicit_assistant["blocks"][0]["props"]["kind"] == "exercise"
    assert explicit_assistant["blocks"][0]["props"]["content"] == ""
    # Ordinary chat never creates reflection records.
    assert (
        db.scalar(select(func.count()).select_from(Record).where(Record.kind == "reflection"))
        == 0
    )
    assert _count(db, Record) == 2


# ---------------------------------------------------------------------------
# 6. Interrupted/pending replies are healed without duplicating records
# ---------------------------------------------------------------------------
def test_failed_reflection_finalize_keeps_pending_and_retry_heals_without_duplicate(
    database, monkeypatch
) -> None:
    db = _prepare(database)
    provider = ExplodingProvider()
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    original_finalize = chat_service._finalize_assistant
    attempts = {"count": 0}

    def flaky_finalize(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("simulated disk failure")
        return original_finalize(*args, **kwargs)

    monkeypatch.setattr(chat_service, "_finalize_assistant", flaky_finalize)
    with pytest.raises(APIError) as excinfo:
        chat_service.send_chat_message(
            db,
            "user-1",
            "  这是一条被中断的感想  ",
            "refl-pending-1",
            provider=provider,
            now=UTC_NOW,
            mode="reflection",
        )
    assert excinfo.value.status_code == 500
    assert excinfo.value.code == "CHAT_PERSISTENCE_FAILED"

    messages = list(
        db.scalars(
            select(ChatMessage).order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        )
    )
    assert [m.role for m in messages] == ["user", "assistant"]
    assert messages[1].status == "pending" and messages[1].content == ""
    assert _count(db, AssistantBlock) == 0
    # The reflection record was committed before finalize, so it survives and
    # can heal the same exchange on retry.
    assert _count(db, Record) == 1
    record = db.scalar(select(Record))
    user_id = messages[0].id
    assistant_id = messages[1].id
    assert record.source_message_id == user_id

    second = chat_service.send_chat_message(
        db,
        "user-1",
        "重试时改写的正文不应覆盖已有记录",
        "refl-pending-1",
        provider=provider,
        now=UTC_NOW + timedelta(seconds=5),
        mode="reflection",
    )
    healed = second["assistantMessage"]
    assert second["userMessage"]["id"] == user_id
    assert healed["id"] == assistant_id
    assert healed["status"] == "completed"
    assert healed["text"] == "记下了。"
    assert healed["blocks"][0]["props"]["recordId"] == record.id
    assert healed["blocks"][0]["props"]["content"] == "这是一条被中断的感想"
    assert _count(db, ChatMessage) == 2
    assert _count(db, Record) == 1
    assert _count(db, AssistantBlock) == 1
    assert db.get(Record, record.id).data == {"content": "这是一条被中断的感想"}
    assert attempts["count"] == 2
    assert provider.calls == 0

    # A further replay returns the completed exchange and changes nothing.
    third = chat_service.send_chat_message(
        db,
        "user-1",
        "任意内容",
        "refl-pending-1",
        provider=provider,
        now=UTC_NOW + timedelta(seconds=10),
        mode="reflection",
    )
    assert third["assistantMessage"] == healed
    assert _count(db, Record) == 1
    assert _count(db, ChatMessage) == 2
    assert _count(db, AssistantBlock) == 1
    assert provider.calls == 0


def test_pending_reflection_with_existing_record_heals_even_if_retry_loses_mode(
    database,
) -> None:
    db = _prepare(database)
    user, assistant = _add_pending_exchange(
        db, content="手写的感想", client_message_id="refl-heal-1"
    )
    record = records_service.create_record(
        db,
        "user-1",
        RecordCreate.model_validate(
            {
                "kind": "reflection",
                "title": "手写的感想",
                "occurredOn": "2026-12-22",
                "data": {"content": "手写的感想"},
            }
        ),
        source_message_id=user.id,
        reference_time=UTC_NOW,
    )
    provider = ExplodingProvider()

    # Retry carries mode="chat" (mode lost after refresh) but the durable
    # reflection record proves this is a reflection: heal deterministically and
    # never call the provider.
    healed = chat_service.send_chat_message(
        db,
        "user-1",
        "手写的感想",
        "refl-heal-1",
        provider=provider,
        now=UTC_NOW + timedelta(seconds=5),
        mode="chat",
    )
    assert healed["userMessage"]["id"] == user.id
    assert healed["assistantMessage"]["id"] == assistant.id
    assert healed["assistantMessage"]["status"] == "completed"
    assert healed["assistantMessage"]["text"] == "记下了。"
    props = healed["assistantMessage"]["blocks"][0]["props"]
    assert props["recordId"] == record.id
    assert props["content"] == "手写的感想"
    assert _count(db, ChatMessage) == 2
    assert _count(db, Record) == 1
    assert _count(db, AssistantBlock) == 1
    assert provider.calls == 0


def test_pending_reflection_without_record_is_completed_on_retry(database) -> None:
    db = _prepare(database)
    user, assistant = _add_pending_exchange(
        db, content="崩溃前只写下了消息", client_message_id="refl-pending-manual"
    )
    provider = ExplodingProvider()
    healed = chat_service.send_chat_message(
        db,
        "user-1",
        "崩溃前只写下了消息",
        "refl-pending-manual",
        provider=provider,
        now=UTC_NOW + timedelta(seconds=5),
        mode="reflection",
    )
    assert healed["userMessage"]["id"] == user.id
    assert healed["assistantMessage"]["id"] == assistant.id
    assert healed["assistantMessage"]["status"] == "completed"
    assert healed["assistantMessage"]["text"] == "记下了。"
    props = healed["assistantMessage"]["blocks"][0]["props"]
    assert props["kind"] == "reflection"
    assert props["title"] == "崩溃前只写下了消息"
    assert props["content"] == "崩溃前只写下了消息"
    record = db.get(Record, props["recordId"])
    assert record.source_message_id == user.id
    assert record.data == {"content": "崩溃前只写下了消息"}
    assert _count(db, ChatMessage) == 2
    assert _count(db, Record) == 1
    assert _count(db, AssistantBlock) == 1
    assert provider.calls == 0


# ---------------------------------------------------------------------------
# 7. Builtin reflection kind: seed shape + count stats via query_stats
# ---------------------------------------------------------------------------
def test_reflection_kind_seed_supports_count_stats(database) -> None:
    db = _prepare(database)
    provider = ExplodingProvider()
    sent = chat_service.send_chat_message(
        db,
        "user-1",
        "今天记一条感想",
        "refl-stats-1",
        provider=provider,
        now=UTC_NOW,
        mode="reflection",
    )
    record = db.scalar(select(Record))
    assert record is not None

    listed = tools_service.execute_tool(db, "user-1", "list_record_kinds", {})
    assert listed["ok"] is True
    by_code = {kind["code"]: kind for kind in listed["kinds"]}
    assert {"exercise", "expense", "sleep", "reflection"} <= set(by_code)
    kind = by_code["reflection"]
    assert kind["name"] == "感想"
    assert kind["primary"] is None
    assert kind["metrics"] == []
    assert kind["fields"] == [{"key": "content", "type": "text", "label": "正文", "required": True}]
    assert kind["defaultStats"]["defaultAggregation"] == "count"
    assert kind["defaultStats"]["supportedAggregations"] == ["count"]

    stats = tools_service.execute_tool(
        db,
        "user-1",
        "query_stats",
        {
            "kind": "reflection",
            "aggregation": "count",
            "occurredOnFrom": "2026-12-22",
            "occurredOnTo": "2026-12-22",
        },
        source_message_id=sent["userMessage"]["id"],
        now=UTC_NOW,
    )
    assert stats["ok"] is True, stats
    assert stats["stats"]["aggregation"] == "count"
    assert stats["stats"]["kindName"] == "感想"
    assert stats["stats"]["recordCount"] == 1
    assert stats["stats"]["value"] == "1"
    assert stats["stats"]["displayValue"] == "1 条记录"
    assert stats["blocks"][0]["type"] == "stat_card"
    assert stats["blocks"][0]["props"]["value"] == "1"
    assert provider.calls == 0
