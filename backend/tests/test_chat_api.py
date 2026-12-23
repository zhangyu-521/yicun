from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.ai.models import ModelTurn, ProviderConnectionError
from app.core.errors import APIError
from app.ai.rule_provider import RuleBasedProvider
from app.models.chat import AssistantBlock, ChatMessage
from app.models.records import Record
from app.services import chat as chat_service
from helpers_records import (
    UTC_NOW,
    auth_headers,
    client,
    database,
    seed_kinds,
)

from app.models.base import new_uuid


class CountingProvider:
    def __init__(self) -> None:
        self.inner = RuleBasedProvider()
        self.calls = 0

    def generate(self, messages, tools=None, context=None):
        self.calls += 1
        return self.inner.generate(messages, tools=tools, context=context)


class BrokenProvider:
    def __init__(self, message="secret sk-api-key"):
        self.message = message

    def generate(self, messages, tools=None, context=None):
        raise ProviderConnectionError(self.message)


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


def _seed_exchange(db, user_id, stamp, question, answer):
    user = ChatMessage(
        id=new_uuid(),
        user_id=user_id,
        role="user",
        content=question,
        status="completed",
        client_message_id=None,
        created_at=stamp,
        updated_at=stamp,
    )
    assistant = ChatMessage(
        id=new_uuid(),
        user_id=user_id,
        role="assistant",
        content=answer,
        status="completed",
        reply_to_message_id=user.id,
        created_at=stamp + timedelta(seconds=1),
        updated_at=stamp + timedelta(seconds=1),
    )
    db.add_all([user, assistant])
    db.commit()
    return user, assistant


def test_chat_post_and_history_roundtrip_with_rule_provider(client, database, monkeypatch):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    monkeypatch.setattr(chat_service, "get_provider", lambda: RuleBasedProvider())
    headers = auth_headers("user-1")
    response = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "今天跑步 30 分钟", "clientMessageId": "api-cid-1"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    data = response.json()["data"]
    user = data["userMessage"]
    assistant = data["assistantMessage"]
    assert set(user) == {"id", "role", "content", "clientMessageId", "createdAt"}
    assert user["role"] == "user" and user["content"] == "今天跑步 30 分钟"
    assert user["clientMessageId"] == "api-cid-1"
    assert set(assistant) == {"id", "role", "text", "status", "replyToMessageId", "blocks", "createdAt", "trace"}
    assert assistant["trace"][0] == {"key": "message", "label": "读取消息", "status": "done"}
    assert assistant["trace"][-1] == {"key": "respond", "label": "整理回复", "status": "done"}
    assert assistant["role"] == "assistant" and assistant["status"] == "completed"
    assert assistant["replyToMessageId"] == user["id"]
    assert "已记录" in assistant["text"]
    assert len(assistant["blocks"]) == 1
    block = assistant["blocks"][0]
    assert set(block) == {"id", "type", "schemaVersion", "props"}
    assert block["type"] == "record_card" and block["schemaVersion"] == 1
    assert block["props"]["title"] == "跑步 30 分钟"
    assert block["props"]["primary"]["value"] == "30"

    history = client.get("/api/v1/chat/messages", headers=headers)
    assert history.status_code == 200
    page = history.json()["data"]
    assert page["hasMore"] is False and page["nextCursor"] is None
    assert [m["role"] for m in page["messages"]] == ["user", "assistant"]
    assert page["messages"][0] == user
    assert page["messages"][1] == assistant
    # Repeating the same clientMessageId returns the exact same exchange.
    replay = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "另一条不同内容", "clientMessageId": "api-cid-1"},
    )
    assert replay.status_code == 200
    assert replay.json()["data"] == data
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 1


def test_chat_duplicate_client_message_id_does_not_call_provider_again(client, database, monkeypatch):
    provider = CountingProvider()
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    headers = auth_headers("user-1")
    payload = {"content": "午饭花了 35 元", "clientMessageId": "api-dup-1"}
    first = client.post("/api/v1/chat/messages", headers=headers, json=payload)
    assert first.status_code == 200
    calls_after_first = provider.calls
    assert calls_after_first >= 1
    replay = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={**payload, "content": "别的内容"},
    )
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert provider.calls == calls_after_first


def test_chat_provider_failure_is_safe_failed_reply_and_history_keeps_it(client, database, monkeypatch):
    monkeypatch.setattr(chat_service, "get_provider", lambda: BrokenProvider("sk-secret-do-not-leak"))
    headers = auth_headers("user-1")
    response = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "你好", "clientMessageId": "api-fail-1"},
    )
    assert response.status_code == 200, response.text
    assistant = response.json()["data"]["assistantMessage"]
    assert assistant["status"] == "failed"
    assert assistant["text"] == chat_service.FAILED_TEXT
    assert assistant["blocks"] == []
    assert "sk-secret" not in response.text
    history = client.get("/api/v1/chat/messages", headers=headers)
    assert history.status_code == 200
    page = history.json()["data"]
    assert [m["role"] for m in page["messages"]] == ["user", "assistant"]
    assert page["messages"][1]["status"] == "failed"
    assert "sk-secret" not in history.text


def test_chat_auth_and_strict_validation(client):
    body = {"content": "你好", "clientMessageId": "api-auth-1"}
    assert client.post("/api/v1/chat/messages", json=body).status_code == 401
    assert client.get("/api/v1/chat/messages").status_code == 401
    headers = auth_headers("user-1")
    bad_payloads = [
        {"content": "   ", "clientMessageId": "cid"},
        {"content": "x" * 4001, "clientMessageId": "cid"},
        {"content": "你好", "clientMessageId": ""},
        {"content": "你好", "clientMessageId": "c" * 65},
        {"content": "你好", "clientMessageId": "cid", "extra": "no"},
        {"content": "你好", "clientMessageId": "cid", "userId": "user-2"},
        {"content": "你好"},
        {"content": 123, "clientMessageId": "cid"},
        {"content": "你好", "clientMessageId": 123},
    ]
    for payload in bad_payloads:
        response = client.post("/api/v1/chat/messages", headers=headers, json=payload)
        assert response.status_code == 400, payload
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert error["message"]
    # Query validation.
    assert client.get("/api/v1/chat/messages?limit=0", headers=headers).status_code == 400
    assert client.get("/api/v1/chat/messages?limit=101", headers=headers).status_code == 400
    missing = client.get("/api/v1/chat/messages?before=not-a-message", headers=headers)
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "MESSAGE_NOT_FOUND"


def test_chat_history_api_pagination_and_isolation(client, database):
    _engine, factory = database
    db = factory()
    base = datetime(2026, 12, 20, 1, 0, 0)
    pairs = []
    for index in range(3):
        pairs.append(_seed_exchange(db, "user-1", base + timedelta(minutes=index * 10), f"问{index}", f"答{index}"))
    _seed_exchange(db, "user-2", base + timedelta(minutes=5), "别人的问题", "别人的回答")
    headers = auth_headers("user-1")
    first = client.get("/api/v1/chat/messages?limit=2", headers=headers)
    assert first.status_code == 200
    page1 = first.json()["data"]
    assert [m.get("content", m.get("text")) for m in page1["messages"]] == ["问2", "答2"]
    assert page1["hasMore"] is True
    assert page1["nextCursor"] == pairs[2][0].id
    second = client.get(
        f"/api/v1/chat/messages?limit=2&before={page1['nextCursor']}", headers=headers
    )
    assert second.status_code == 200
    page2 = second.json()["data"]
    assert [m.get("content", m.get("text")) for m in page2["messages"]] == ["问1", "答1"]
    assert page2["hasMore"] is True
    last = client.get(
        f"/api/v1/chat/messages?limit=2&before={page2['nextCursor']}", headers=headers
    )
    page3 = last.json()["data"]
    assert [m.get("content", m.get("text")) for m in page3["messages"]] == ["问0", "答0"]
    assert page3["hasMore"] is False and page3["nextCursor"] is None
    # Cross-user before cursor must not reveal that the message exists.
    other = client.get("/api/v1/chat/messages?before=" + "x", headers=auth_headers("user-2"))
    assert other.status_code == 404


def test_chat_history_dynamic_refresh_over_http(client, database):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    # Use the service to create a real record-backed reply, then void the record.
    provider = RuleBasedProvider()
    from app.services import records as records_service

    sent = chat_service.send_chat_message(
        db, "user-1", "今天跑步 30 分钟", "api-refresh-1", provider=provider, now=UTC_NOW
    )
    block = sent["assistantMessage"]["blocks"][0]
    record_id = block["props"]["recordId"]
    records_service.void_record(db, "user-1", record_id)
    history = client.get("/api/v1/chat/messages", headers=auth_headers("user-1")).json()["data"]
    assistant = history["messages"][1]
    assert assistant["blocks"][0]["props"]["status"] == "voided"
    assert assistant["blocks"][0]["props"]["actions"] == []
    assert assistant["blocks"][0]["props"]["version"] == 2


def test_sse_progress_is_real_bounded_and_matches_sync_result(client, database, monkeypatch):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    provider = CountingProvider()
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    headers = {**auth_headers("user-1"), "Accept": "text/event-stream"}
    response = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "今天跑步 30 分钟，5 公里", "clientMessageId": "sse-cid-1"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    events = _parse_sse(response.text)
    assert [name for name, _ in events].count("progress") >= 4
    assert events[-1][0] == "done"
    progress = [data["progress"] for name, data in events if name == "progress"]
    assert progress[0]["key"] == "message"
    assert any(step["label"] == "保存记录" and step["status"] == "active" for step in progress)
    assert any(step["label"] == "保存记录" and step["status"] == "done" for step in progress)
    assert any(step["label"] == "整理回复" and step["status"] == "done" for step in progress)
    assert all(set(step) == {"key", "label", "status"} for step in progress)
    assert "sk-" not in response.text and "今天跑步" not in " ".join(
        step["label"] for step in progress
    )
    done = events[-1][1]["data"]
    assistant = done["assistantMessage"]
    assert assistant["status"] == "completed"
    assert assistant["blocks"][0]["type"] == "record_card"
    assert assistant["trace"] == [
        {"key": "message", "label": "读取消息", "status": "done"},
        {"key": "understand", "label": "理解你的话", "status": "done"},
        {"key": "tool:0:0", "label": "保存记录", "status": "done"},
        {"key": "respond", "label": "整理回复", "status": "done"},
    ]
    calls_after_first = provider.calls
    again = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "今天跑步 30 分钟，5 公里", "clientMessageId": "sse-cid-1"},
    )
    assert provider.calls == calls_after_first
    assert _parse_sse(again.text)[-1][1]["data"] == done
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    sync = client.post(
        "/api/v1/chat/messages",
        headers=auth_headers("user-1"),
        json={"content": "你好", "clientMessageId": "sync-after-sse"},
    )
    assert sync.headers["content-type"].startswith("application/json")
    history = client.get("/api/v1/chat/messages", headers=auth_headers("user-1"))
    saved = next(
        item for item in history.json()["data"]["messages"]
        if item.get("id") == assistant["id"]
    )
    assert saved["trace"] == assistant["trace"]


def test_sse_provider_failure_is_honest_done_and_error_event_is_normalized(
    client, database, monkeypatch
):
    _engine, factory = database
    db = factory()
    seed_kinds(db)
    headers = {**auth_headers("user-1"), "Accept": "text/event-stream"}
    monkeypatch.setattr(chat_service, "get_provider", lambda: BrokenProvider())
    broken = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "今天跑步 30 分钟", "clientMessageId": "sse-fail-1"},
    )
    broken_events = _parse_sse(broken.text)
    failed = broken_events[-1][1]["data"]["assistantMessage"]
    assert failed["status"] == "failed" and failed["blocks"] == []
    assert "sk-" not in broken.text
    assert failed["trace"] == [
        {"key": "message", "label": "读取消息", "status": "done"},
        {"key": "understand", "label": "理解你的话", "status": "failed"},
    ]

    def broken_send(*args, **kwargs):
        raise APIError(409, "CHAT_CONFLICT", "这条消息正在处理中，请稍后重试")

    monkeypatch.setattr(chat_service, "send_chat_message", broken_send)
    error_response = client.post(
        "/api/v1/chat/messages",
        headers=headers,
        json={"content": "今天跑步", "clientMessageId": "sse-error-1"},
    )
    assert error_response.status_code == 200
    assert _parse_sse(error_response.text) == [
        ("error", {"error": {
            "code": "CHAT_CONFLICT",
            "message": "这条消息正在处理中，请稍后重试",
            "fields": {},
        }})
    ]
