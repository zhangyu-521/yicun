"""Resilience and observability tests for the chat orchestration path.

Covers the total provider deadline, single retry for retryable provider errors,
failed-reply regeneration, DB read-transaction release before network waits,
in-process pending claim (409) and safe structured logging.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker

from app.ai.models import (
    ModelTurn,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderHTTPError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolCall,
)
from app.core.errors import APIError, install_error_handlers
from app.core.security import hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models.base import new_uuid
from app.models.chat import AssistantBlock, ChatMessage
from app.models.notifications import ToolExecution
from app.models.records import Record
from app.models.user import User
from app.services import chat as chat_service
from helpers_records import UTC_NOW, auth_headers, database, seed_kinds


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


def _create_turn():
    return ModelTurn(
        tool_calls=[ToolCall(id="call-1", name="create_record", arguments=_create_args())]
    )


class ScriptedProvider:
    def __init__(self, turns):
        self.turns = list(turns)
        self.requests: list[dict] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    def generate(self, messages, tools=None, context=None):
        self.requests.append({"messages": list(messages)})
        item = self.turns.pop(0) if self.turns else ModelTurn(text="没有更多脚本")
        if isinstance(item, Exception):
            raise item
        return item


class TimeoutAwareProvider:
    """Records the per-call timeout budget passed by the chat layer."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.timeouts: list[float | None] = []

    def generate(self, messages, tools=None, context=None, timeout=None):
        self.calls += 1
        self.timeouts.append(timeout)
        item = self.turns.pop(0) if self.turns else ModelTurn(text="没有更多脚本")
        if isinstance(item, Exception):
            raise item
        return item


class TransactionProbeProvider:
    """Asserts the session has no open transaction while waiting on the model."""

    def __init__(self, db, turns):
        self.db = db
        self.turns = list(turns)
        self.calls = 0
        self.in_transactions: list[bool] = []

    def generate(self, messages, tools=None, context=None, timeout=None):
        self.calls += 1
        self.in_transactions.append(self.db.in_transaction())
        item = self.turns.pop(0) if self.turns else ModelTurn(text="没有更多脚本")
        if isinstance(item, Exception):
            raise item
        return item


class SlowFirstTurnProvider:
    def __init__(self, delay: float, turns):
        self.delay = delay
        self.turns = list(turns)
        self.calls = 0

    def generate(self, messages, tools=None, context=None):
        self.calls += 1
        if self.calls == 1 and self.delay:
            time.sleep(self.delay)
        item = self.turns.pop(0) if self.turns else ModelTurn(text="没有更多脚本")
        if isinstance(item, Exception):
            raise item
        return item


class BlockingProvider:
    """Blocks inside the first generate() until the test releases it."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self._lock = threading.Lock()

    def generate(self, messages, tools=None, context=None):
        with self._lock:
            self.calls += 1
            call_number = self.calls
            item = self.turns.pop(0) if self.turns else ModelTurn(text="没有更多脚本")
        if call_number == 1:
            self.started.set()
            assert self.release.wait(15), "test never released the blocking provider"
        if isinstance(item, Exception):
            raise item
        return item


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


# ---------------------------------------------------------------------------
# 1) Total deadline + single retry for retryable provider errors
# ---------------------------------------------------------------------------
def test_retryable_timeout_retries_once_then_succeeds(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.01)
    db = _prepare(database)
    provider = TimeoutAwareProvider(
        [ProviderTimeoutError("upstream timeout sk-secret"), ModelTurn(text="重试成功")]
    )
    data = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-retry-ok",
        provider=provider,
        now=UTC_NOW,
        deadline_seconds=10.0,
    )
    assistant = data["assistantMessage"]
    assert assistant["status"] == "completed"
    assert assistant["text"] == "重试成功"
    assert assistant["blocks"] == []
    # One failed attempt + exactly one successful retry.
    assert provider.calls == 2
    assert len(provider.timeouts) == 2
    assert all(t is not None and 0 < t <= 10.0 for t in provider.timeouts)
    # The retry uses the remaining budget, never more than the first call.
    assert provider.timeouts[1] <= provider.timeouts[0]
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0


@pytest.mark.parametrize(
    "error",
    [
        ProviderTimeoutError("timeout"),
        ProviderConnectionError("connection"),
        ProviderRateLimitError("rate limited", status_code=429),
        ProviderHTTPError("server error", status_code=502, retryable=True),
    ],
)
def test_retryable_error_classes_are_retried_once(database, monkeypatch, error):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.0)
    db = _prepare(database)
    provider = TimeoutAwareProvider([error, ModelTurn(text="恢复了")])
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-retry-class", provider=provider, now=UTC_NOW, deadline_seconds=10.0
    )
    assert data["assistantMessage"]["status"] == "completed"
    assert data["assistantMessage"]["text"] == "恢复了"
    assert provider.calls == 2


def test_retryable_failure_is_retried_at_most_once(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.0)
    db = _prepare(database)
    provider = TimeoutAwareProvider(
        [
            ProviderTimeoutError("first timeout"),
            ProviderTimeoutError("second timeout"),
            ModelTurn(text="不该到达第三次"),
        ]
    )
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-retry-max", provider=provider, now=UTC_NOW, deadline_seconds=10.0
    )
    assistant = data["assistantMessage"]
    assert provider.calls == 2
    assert assistant["status"] == "failed"
    assert assistant["text"] == chat_service.FAILED_TEXT
    assert assistant["blocks"] == []
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2


@pytest.mark.parametrize(
    "error",
    [
        ProviderConfigurationError("no key sk-config"),
        ProviderAuthenticationError("auth failed sk-auth", status_code=401),
        ProviderResponseError("bad response sk-body"),
        ProviderHTTPError("bad request", status_code=400),
        RuntimeError("unexpected sk-runtime"),
    ],
)
def test_non_retryable_provider_errors_are_not_retried(database, error):
    db = _prepare(database)
    provider = TimeoutAwareProvider([error, ModelTurn(text="不该重试")])
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-no-retry", provider=provider, now=UTC_NOW, deadline_seconds=10.0
    )
    assistant = data["assistantMessage"]
    assert provider.calls == 1
    assert assistant["status"] == "failed"
    assert assistant["text"] == chat_service.FAILED_TEXT
    assert assistant["blocks"] == []
    assert "sk-" not in json.dumps(data, ensure_ascii=False)


def test_deadline_exceeded_after_successful_write_keeps_completed_fallback(database):
    db = _prepare(database)
    provider = SlowFirstTurnProvider(
        0.08,
        [_create_turn(), ModelTurn(text="不该到达第二轮")],
    )
    data = chat_service.send_chat_message(
        db, "user-1", "午饭 35 元", "cid-deadline-write", provider=provider, now=UTC_NOW, deadline_seconds=0.05
    )
    assistant = data["assistantMessage"]
    # The deadline stops the next provider round, but the already-written record
    # and its card are preserved and reported as completed via the fallback.
    assert provider.calls == 1
    assert assistant["status"] == "completed"
    assert assistant["text"] == "已记录，详情见卡片。"
    assert len(assistant["blocks"]) == 1
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1
    assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 1


def test_deadline_before_first_call_marks_failed_without_calling_provider(database):
    db = _prepare(database)
    provider = TimeoutAwareProvider([ModelTurn(text="不该被调用")])
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-deadline-zero", provider=provider, now=UTC_NOW, deadline_seconds=0.0
    )
    assistant = data["assistantMessage"]
    assert provider.calls == 0
    assert assistant["status"] == "failed"
    assert assistant["text"] == chat_service.FAILED_TEXT
    assert assistant["blocks"] == []


def test_retry_is_not_started_after_deadline(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.0)
    db = _prepare(database)
    provider = SlowFirstTurnProvider(0.06, [ProviderTimeoutError("slow timeout")])
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-deadline-retry", provider=provider, now=UTC_NOW, deadline_seconds=0.03
    )
    assert provider.calls == 1
    assert data["assistantMessage"]["status"] == "failed"


def test_retryable_failures_after_successful_write_keep_completed_fallback(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.0)
    db = _prepare(database)
    provider = TimeoutAwareProvider(
        [
            _create_turn(),
            ProviderTimeoutError("first timeout"),
            ProviderTimeoutError("second timeout"),
            ModelTurn(text="不该到达"),
        ]
    )
    data = chat_service.send_chat_message(
        db, "user-1", "午饭 35 元", "cid-retry-after-write", provider=provider, now=UTC_NOW, deadline_seconds=10.0
    )
    assistant = data["assistantMessage"]
    assert provider.calls == 3
    assert assistant["status"] == "completed"
    assert assistant["text"] == "已记录，详情见卡片。"
    assert len(assistant["blocks"]) == 1
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1


# ---------------------------------------------------------------------------
# 2) Failed replies can be retried in place; completed/written ones cannot
# ---------------------------------------------------------------------------
def test_failed_reply_without_writes_is_regenerated_with_same_rows(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.0)
    db = _prepare(database)
    failing = ScriptedProvider(
        [ProviderConnectionError("sk-fail"), ProviderConnectionError("sk-fail")]
    )
    first = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-failed-retry", provider=failing, now=UTC_NOW
    )
    failed = first["assistantMessage"]
    assert failed["status"] == "failed"
    assert failed["text"] == chat_service.FAILED_TEXT
    assert failed["blocks"] == []
    assert failing.calls == 2
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2

    retry_provider = ScriptedProvider([ModelTurn(text="重试成功")])
    second = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-failed-retry",
        provider=retry_provider,
        now=UTC_NOW + timedelta(seconds=5),
    )
    retried = second["assistantMessage"]
    assert second["userMessage"]["id"] == first["userMessage"]["id"]
    assert retried["id"] == failed["id"]
    assert retried["status"] == "completed"
    assert retried["text"] == "重试成功"
    assert retried["blocks"] == []
    assert retry_provider.calls == 1
    # Same rows reused: no extra user/assistant message was inserted.
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0
    assert db.scalar(select(func.count()).select_from(Record)) == 0
    stored = db.get(ChatMessage, failed["id"])
    assert stored.status == "completed"
    assert stored.content == "重试成功"

    # Replaying the now-completed reply returns it as stored and never reruns.
    third = ScriptedProvider([ModelTurn(text="不该生成")])
    replay = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-failed-retry",
        provider=third,
        now=UTC_NOW + timedelta(seconds=10),
    )
    assert replay["assistantMessage"]["status"] == "completed"
    assert replay["assistantMessage"]["text"] == "重试成功"
    assert third.calls == 0
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2


def test_failed_reply_with_block_is_terminal_and_not_regenerated(database):
    db = _prepare(database)
    first = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-failed-block",
        provider=ScriptedProvider([ProviderResponseError("bad response")]),
        now=UTC_NOW,
    )
    assistant_id = first["assistantMessage"]["id"]
    assert first["assistantMessage"]["status"] == "failed"
    db.add(
        AssistantBlock(
            id=new_uuid(),
            user_id="user-1",
            message_id=assistant_id,
            position=0,
            type="suggestion_chips",
            props={"items": []},
        )
    )
    db.commit()
    provider = ScriptedProvider([ModelTurn(text="不该生成")])
    replay = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-failed-block",
        provider=provider,
        now=UTC_NOW + timedelta(seconds=5),
    )
    assert provider.calls == 0
    assert replay["assistantMessage"]["status"] == "failed"
    assert replay["assistantMessage"]["text"] == chat_service.FAILED_TEXT
    assert len(replay["assistantMessage"]["blocks"]) == 1
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2


def test_failed_reply_retry_with_tool_call_writes_exactly_once(database):
    db = _prepare(database)
    first = chat_service.send_chat_message(
        db,
        "user-1",
        "午饭 35 元",
        "cid-failed-retry-write",
        provider=ScriptedProvider([ProviderResponseError("bad response")]),
        now=UTC_NOW,
    )
    assert first["assistantMessage"]["status"] == "failed"
    assert db.scalar(select(func.count()).select_from(Record)) == 0
    retry_provider = ScriptedProvider([_create_turn(), ModelTurn(text="已记录")])
    second = chat_service.send_chat_message(
        db,
        "user-1",
        "午饭 35 元",
        "cid-failed-retry-write",
        provider=retry_provider,
        now=UTC_NOW + timedelta(seconds=5),
    )
    assistant = second["assistantMessage"]
    assert assistant["id"] == first["assistantMessage"]["id"]
    assert assistant["status"] == "completed"
    assert assistant["text"] == "已记录"
    assert len(assistant["blocks"]) == 1
    assert retry_provider.calls == 2
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 1
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1


def test_failed_reply_with_successful_tool_execution_is_terminal(database):
    db = _prepare(database)
    first = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-failed-write",
        provider=ScriptedProvider([ProviderResponseError("bad response")]),
        now=UTC_NOW,
    )
    assistant_id = first["assistantMessage"]["id"]
    assert first["assistantMessage"]["status"] == "failed"
    db.add(
        ToolExecution(
            user_id="user-1",
            assistant_message_id=assistant_id,
            tool_name="create_record",
            idempotency_key=f"{assistant_id}:0:0",
            arguments_hash="0" * 64,
            arguments_summary={},
            status="succeeded",
            result_payload={"ok": True},
        )
    )
    db.commit()
    provider = ScriptedProvider([ModelTurn(text="不该生成")])
    replay = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-failed-write",
        provider=provider,
        now=UTC_NOW + timedelta(seconds=5),
    )
    assert provider.calls == 0
    assert replay["assistantMessage"]["status"] == "failed"
    assert replay["assistantMessage"]["text"] == chat_service.FAILED_TEXT
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2


# ---------------------------------------------------------------------------
# 3) DB read transactions are released before waiting on the provider
# ---------------------------------------------------------------------------
def test_provider_generate_runs_without_an_open_db_transaction(database):
    db = _prepare(database)
    probe = TransactionProbeProvider(
        db, [_create_turn(), ModelTurn(text="已记录")]
    )
    data = chat_service.send_chat_message(
        db, "user-1", "午饭 35 元", "cid-tx-probe", provider=probe, now=UTC_NOW
    )
    assistant = data["assistantMessage"]
    assert probe.in_transactions == [False, False]
    assert assistant["status"] == "completed"
    assert len(assistant["blocks"]) == 1
    assert db.scalar(select(func.count()).select_from(Record)) == 1
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1
    assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 1


def test_guard_skip_still_works_and_provider_waits_without_transaction(database):
    db = _prepare(database)
    probe = TransactionProbeProvider(
        db, [_create_turn(), ModelTurn(text="已记录")]
    )
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-tx-guard", provider=probe, now=UTC_NOW
    )
    assistant = data["assistantMessage"]
    assert probe.in_transactions == [False, False]
    assert assistant["status"] == "completed"
    assert assistant["text"] == chat_service.NOT_RECORDED_TEXT
    assert assistant["blocks"] == []
    assert db.scalar(select(func.count()).select_from(Record)) == 0
    assert db.scalar(select(func.count()).select_from(ToolExecution)) == 0


def test_retry_also_waits_without_open_transaction(database, monkeypatch):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.0)
    db = _prepare(database)
    probe = TransactionProbeProvider(
        db, [ProviderTimeoutError("timeout"), ModelTurn(text="重试成功")]
    )
    data = chat_service.send_chat_message(
        db, "user-1", "你好", "cid-tx-retry", provider=probe, now=UTC_NOW, deadline_seconds=10.0
    )
    assert probe.calls == 2
    assert probe.in_transactions == [False, False]
    assert data["assistantMessage"]["status"] == "completed"
    assert data["assistantMessage"]["text"] == "重试成功"


# ---------------------------------------------------------------------------
# 4) Pending concurrency protection
# ---------------------------------------------------------------------------
def _make_file_database(path):
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        session.add(
            User(
                id="user-1",
                username="user_1",
                password_hash=hash_password("Test123456", iterations=10_000),
                display_name="测试用户一",
            )
        )
        session.commit()
        seed_kinds(session)
    return engine, factory


@pytest.fixture
def file_database():
    # A file-backed SQLite database (not the shared in-memory pool) lets two
    # request threads use independent connections.  TemporaryDirectory cleans
    # up even though the sandbox makes pytest's tmp_path fall back to cwd.
    with tempfile.TemporaryDirectory(prefix="yicun-chat-api-") as directory:
        engine, factory = _make_file_database(os.path.join(directory, "chat.sqlite"))
        yield engine, factory
        engine.dispose()


@pytest.fixture
def race_database():
    with tempfile.TemporaryDirectory(prefix="yicun-chat-race-") as directory:
        engine, factory = _make_file_database(os.path.join(directory, "chat.sqlite"))
        yield engine, factory
        engine.dispose()


@pytest.fixture
def file_client(file_database):
    _engine, factory = file_database

    def override_get_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    test_client = TestClient(app)
    yield test_client
    app.dependency_overrides.clear()


def test_concurrent_same_client_message_generates_once_and_one_block_group(race_database):
    engine, factory = race_database
    try:
        provider = BlockingProvider(
            [_create_turn(), ModelTurn(text="已记录，详情见卡片。")]
        )
        results: dict[str, dict] = {}
        errors: dict[str, Exception] = {}

        def run(name: str) -> None:
            try:
                with factory() as db:
                    results[name] = chat_service.send_chat_message(
                        db,
                        "user-1",
                        "午饭 35 元",
                        "race-cid",
                        provider=provider,
                        now=UTC_NOW,
                        deadline_seconds=10.0,
                    )
            except Exception as exc:  # noqa: BLE001 - recorded for assertions
                errors[name] = exc

        first = threading.Thread(target=run, args=("first",), daemon=True)
        first.start()
        assert provider.started.wait(15), "first request never reached the provider"
        second = threading.Thread(target=run, args=("second",), daemon=True)
        second.start()
        second.join(15)
        assert not second.is_alive()
        # While the first request is still generating, the duplicate is refused
        # without calling the provider.
        assert isinstance(errors.get("second"), APIError)
        assert errors["second"].status_code == 409
        assert errors["second"].code == "CHAT_MESSAGE_IN_PROGRESS"
        assert provider.calls == 1
        provider.release.set()
        first.join(20)
        assert not first.is_alive()
        assert "first" in results, errors.get("first")
        assert "first" not in errors
        # One tool round + one final text round for the single generation.
        assert provider.calls == 2
        assistant = results["first"]["assistantMessage"]
        assert assistant["status"] == "completed"
        assert assistant["text"] == "已记录，详情见卡片。"
        assert len(assistant["blocks"]) == 1
        with factory() as db:
            assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
            assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 1
            assert db.scalar(select(func.count()).select_from(Record)) == 1
            assert db.scalar(select(func.count()).select_from(ToolExecution)) == 1
            # After the claim is released a completed replay returns the stored
            # result and still does not call the provider.
            replay = chat_service.send_chat_message(
                db,
                "user-1",
                "午饭 35 元",
                "race-cid",
                provider=provider,
                now=UTC_NOW + timedelta(seconds=1),
            )
            assert replay["assistantMessage"]["id"] == assistant["id"]
            assert replay["assistantMessage"]["status"] == "completed"
            assert provider.calls == 2
    finally:
        engine.dispose()


def test_concurrent_same_client_message_calls_a_text_provider_once(race_database):
    engine, factory = race_database
    try:
        provider = BlockingProvider([ModelTurn(text="慢回复")])
        results: dict[str, dict] = {}
        errors: dict[str, Exception] = {}

        def run(name: str) -> None:
            try:
                with factory() as db:
                    results[name] = chat_service.send_chat_message(
                        db,
                        "user-1",
                        "你好",
                        "race-text-cid",
                        provider=provider,
                        now=UTC_NOW,
                        deadline_seconds=10.0,
                    )
            except Exception as exc:  # noqa: BLE001 - recorded for assertions
                errors[name] = exc

        first = threading.Thread(target=run, args=("first",), daemon=True)
        first.start()
        assert provider.started.wait(15), "first request never reached the provider"
        second = threading.Thread(target=run, args=("second",), daemon=True)
        second.start()
        second.join(15)
        assert not second.is_alive()
        assert isinstance(errors.get("second"), APIError)
        assert errors["second"].code == "CHAT_MESSAGE_IN_PROGRESS"
        assert provider.calls == 1
        provider.release.set()
        first.join(20)
        assert not first.is_alive()
        assert results["first"]["assistantMessage"]["status"] == "completed"
        assert results["first"]["assistantMessage"]["text"] == "慢回复"
        assert provider.calls == 1
        with factory() as db:
            assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
            assert db.scalar(select(func.count()).select_from(AssistantBlock)) == 0
    finally:
        engine.dispose()


def test_pending_claim_is_released_after_persistence_failure(database, monkeypatch):
    db = _prepare(database)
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
            "你好",
            "cid-persist-fail",
            provider=ScriptedProvider([ModelTurn(text="第一次生成")]),
            now=UTC_NOW,
        )
    assert excinfo.value.status_code == 500
    assert excinfo.value.code == "CHAT_PERSISTENCE_FAILED"
    assistant = db.scalar(select(ChatMessage).where(ChatMessage.role == "assistant"))
    assert assistant.status == "pending"
    assert assistant.content == ""
    # The claim from the failed attempt was released in finally, so the retry
    # can regenerate the still-pending row.
    second = chat_service.send_chat_message(
        db,
        "user-1",
        "你好",
        "cid-persist-fail",
        provider=ScriptedProvider([ModelTurn(text="第二次生成")]),
        now=UTC_NOW + timedelta(seconds=2),
    )
    assert second["assistantMessage"]["id"] == assistant.id
    assert second["assistantMessage"]["status"] == "completed"
    assert second["assistantMessage"]["text"] == "第二次生成"
    assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2


def test_json_and_sse_duplicate_pending_request_return_in_progress(
    file_database, file_client, monkeypatch
):
    _engine, factory = file_database
    provider = BlockingProvider([ModelTurn(text="慢回复")])
    monkeypatch.setattr(chat_service, "get_provider", lambda: provider)
    headers = auth_headers("user-1")
    payload = {"content": "你好", "clientMessageId": "api-race-1"}
    captured: dict[str, object] = {}

    def first_request() -> None:
        captured["response"] = file_client.post(
            "/api/v1/chat/messages", headers=headers, json=payload
        )

    worker = threading.Thread(target=first_request, daemon=True)
    worker.start()
    assert provider.started.wait(15), "first request never reached the provider"
    try:
        conflict = file_client.post("/api/v1/chat/messages", headers=headers, json=payload)
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["error"]["code"] == "CHAT_MESSAGE_IN_PROGRESS"
        sse = file_client.post(
            "/api/v1/chat/messages",
            headers={**headers, "Accept": "text/event-stream"},
            json=payload,
        )
        assert sse.status_code == 200
        assert _parse_sse(sse.text) == [
            (
                "error",
                {
                    "error": {
                        "code": "CHAT_MESSAGE_IN_PROGRESS",
                        "message": chat_service.IN_PROGRESS_TEXT,
                        "fields": {},
                    }
                },
            )
        ]
        assert provider.calls == 1
    finally:
        provider.release.set()
        worker.join(20)
    assert not worker.is_alive()
    response = captured["response"]
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["assistantMessage"]["status"] == "completed"
    assert data["assistantMessage"]["text"] == "慢回复"
    assert provider.calls == 1
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(ChatMessage)) == 2
        assert db.scalar(select(func.count()).select_from(Record)) == 0


# ---------------------------------------------------------------------------
# 5) Observability: safe key=value logs, generic error handler
# ---------------------------------------------------------------------------
def test_chat_reply_log_contains_metrics_but_no_message_or_tool_text(database, caplog):
    db = _prepare(database)
    user_secret = "user-private-note-9f3a"
    tool_secret = "tool-private-title-7c1b"
    provider_secret = "provider-private-text-5e2d"
    provider = TimeoutAwareProvider(
        [
            ModelTurn(
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name="create_record",
                        arguments=_create_args(title=f"午饭 {tool_secret}"),
                    )
                ],
                usage={"prompt_tokens": 21, "completion_tokens": 9, "total_tokens": 30},
            ),
            ModelTurn(
                text=f"已记录 {provider_secret}",
                usage={"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
            ),
        ]
    )
    with caplog.at_level(logging.INFO, logger="app.services.chat"):
        data = chat_service.send_chat_message(
            db,
            "user-1",
            f"午饭 35 元 {user_secret}",
            "cid-log-1",
            provider=provider,
            now=UTC_NOW,
        )
    assistant = data["assistantMessage"]
    assert assistant["status"] == "completed"
    records = [r.getMessage() for r in caplog.records if r.name == "app.services.chat"]
    reply_logs = [message for message in records if message.startswith("chat reply ")]
    assert len(reply_logs) == 1
    line = reply_logs[0]
    assert f"assistant_id={assistant['id']}" in line
    assert "user_id=user-1" in line
    assert "status=completed" in line
    assert "rounds=2" in line
    assert "retries=0" in line
    assert "total_ms=" in line
    assert "provider_ms=" in line
    assert "tool_ms=" in line
    assert "error_class=-" in line
    # Token usage is aggregated across rounds as whitelisted numeric counters.
    assert '"total_tokens":45' in line
    assert '"prompt_tokens":32' in line
    joined = "\n".join(records)
    assert user_secret not in joined
    assert tool_secret not in joined
    assert provider_secret not in joined
    assert "午饭 35 元" not in joined


def test_provider_failure_log_has_error_class_and_code_without_secret(
    database, caplog, monkeypatch
):
    monkeypatch.setattr(chat_service, "PROVIDER_RETRY_BACKOFF_SECONDS", 0.0)
    db = _prepare(database)
    secret = "sk-timeout-secret-4a7c"
    provider = TimeoutAwareProvider(
        [
            ProviderTimeoutError(f"upstream said {secret}"),
            ProviderTimeoutError(f"upstream said {secret}"),
        ]
    )
    with caplog.at_level(logging.INFO, logger="app.services.chat"):
        data = chat_service.send_chat_message(
            db, "user-1", "你好", "cid-log-fail", provider=provider, now=UTC_NOW, deadline_seconds=10.0
        )
    assert data["assistantMessage"]["status"] == "failed"
    records = [r.getMessage() for r in caplog.records if r.name == "app.services.chat"]
    joined = "\n".join(records)
    assert "error_class=ProviderTimeoutError" in joined
    assert "error_code=AI_PROVIDER_TIMEOUT" in joined
    assert "retryable=True" in joined
    assert "attempt=2" in joined
    assert "status=failed" in joined
    assert secret not in joined


def test_chat_deadline_resolver_defaults_env_and_fallback(monkeypatch):
    monkeypatch.setattr(chat_service, "get_settings", lambda: object())
    monkeypatch.delenv(chat_service.CHAT_DEADLINE_ENV, raising=False)
    assert (
        chat_service._resolve_chat_deadline_seconds()
        == chat_service.DEFAULT_CHAT_DEADLINE_SECONDS
    )
    monkeypatch.setenv(chat_service.CHAT_DEADLINE_ENV, "42.5")
    assert chat_service._resolve_chat_deadline_seconds() == 42.5
    monkeypatch.setenv(chat_service.CHAT_DEADLINE_ENV, "not-a-number")
    assert (
        chat_service._resolve_chat_deadline_seconds()
        == chat_service.DEFAULT_CHAT_DEADLINE_SECONDS
    )


def test_unexpected_error_handler_logs_type_and_stack_without_body(caplog):
    test_app = FastAPI()
    install_error_handlers(test_app)

    @test_app.post("/boom")
    def boom(payload: dict):
        secret = "sk-" + "internal-secret-9b2e"
        raise RuntimeError(secret)

    test_client = TestClient(test_app, raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="app.core.errors"):
        response = test_client.post("/boom", json={"content": "request-secret-8d1f"})
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL_ERROR", "message": "服务器内部错误", "fields": {}}
    }
    logged = "\n".join(
        r.getMessage() for r in caplog.records if r.name == "app.core.errors"
    )
    assert "error_class=RuntimeError" in logged
    assert "in boom" in logged
    assert "sk-internal-secret-9b2e" not in logged
    assert "request-secret-8d1f" not in logged
