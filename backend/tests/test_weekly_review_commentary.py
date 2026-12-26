"""Weekly review LLM commentary tests ("一寸点评").

Covers the backend contract: migration chain/table, deterministic input and
fingerprint, cache hit/miss/invalidation, user and week isolation, 404/401/400
paths, provider success/failure/fallback, GET read-only behavior, prompt data
boundaries (numbers and goal titles in; raw chat/record titles out), API
idempotency, and OpenAPI declarations. All databases are SQLite in-memory via
``helpers_records``; no real MySQL, network or model is touched.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import logging
import re
from contextlib import contextmanager, redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import Date, Text, select
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

import app.models as app_models
from app.ai.models import ModelTurn, ProviderConnectionError, ProviderTimeoutError
from app.ai.openai_provider import OpenAICompatibleProvider
from app.ai.rule_provider import RuleBasedProvider
from app.core.errors import APIError
from app.db.session import Base
from app.main import app
from app.models import WeeklyReviewCommentary
from app.models.records import RecordKind
from app.schemas.goals import GoalCreate, GoalUpdate
from app.services import chat as chat_service
from app.services import goals as goals_service
from app.services import records as records_service
from app.services import weekly_review_commentary as commentary
from app.services import weekly_reviews as weekly_service
from app.services.time_utils import local_date, utc_now
from helpers_records import (
    add_user_message,
    auth_headers,
    client,
    database,
    make_record,
    seed_kinds,
)

# Monday 2026-12-21 10:00 in Asia/Shanghai: the last completed week is 12-14..20.
NOW = datetime(2026, 12, 21, 2, 0, 0)
WEEK_START = date(2026, 12, 14)
WEEK_END = date(2026, 12, 20)
PREV_WEEK_START = date(2026, 12, 7)

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    BACKEND_DIR
    / "migrations"
    / "versions"
    / "20261226_0007_weekly_review_commentaries.py"
)

RAW_CHAT_MARKER = "原始聊天正文-不应进入提示词-7f3a"
RECORD_TITLE_MARKER = "记录标题-不应进入提示词-9c1d"
GOAL_TITLE = "每周运动 3 次"


# ---------------------------------------------------------------------------
# Fake providers and fixture helpers
# ---------------------------------------------------------------------------


class FakeProvider:
    """Capturing provider with an OpenAI-compatible generate signature."""

    provider_name = "fake-openai-compatible"

    def __init__(self, responses=None, *, model: str = "fake-model", error=None):
        self.responses = list(responses or [])
        self.model = model
        self.error = error
        self.calls: list[dict] = []

    def generate(self, messages, tools=None, context=None, timeout=None):
        self.calls.append(
            {
                "messages": list(messages),
                "tools": tools,
                "context": context,
                "timeout": timeout,
            }
        )
        if self.error is not None:
            raise self.error
        value = self.responses.pop(0) if self.responses else "这一周你留下了自己的记录。"
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, ModelTurn):
            return value
        return ModelTurn(text=value)


class BombProvider:
    """Fails the test if a model call is attempted (for cache/GET checks)."""

    model = "bomb-model"

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, messages, tools=None, context=None):
        self.calls += 1
        raise AssertionError("provider must not be called")


def _add_record(
    db,
    day,
    *,
    kind: str = "expense",
    value: str | None = "10",
    unit: str | None = "CNY",
    user_id: str = "user-1",
    title: str | None = None,
    data: dict | None = None,
):
    overrides: dict = {
        "kind": kind,
        "occurredOn": day.isoformat() if isinstance(day, date) else day,
        "primaryValue": value,
        "primaryUnit": unit,
        "title": title or f"{kind} {day}",
    }
    if data is not None:
        overrides["data"] = data
    return make_record(db, user_id=user_id, **overrides)


def _add_kind(db, code: str, name: str) -> None:
    db.add(
        RecordKind(
            code=code,
            name=name,
            schema_config={},
            stats_config={},
            is_builtin=False,
            version=1,
        )
    )
    db.commit()


def _add_goal(db, *, user_id: str = "user-1", title: str = GOAL_TITLE, now=NOW):
    payload = {
        "title": title,
        "type": "metric",
        "startOn": "2026-12-01",
        "recurrence": "none",
        "metric": {
            "kind": "exercise",
            "aggregation": "count",
            "unit": "次",
            "comparator": "gte",
            "target": "3",
        },
    }
    return goals_service.create_goal(
        db, user_id, GoalCreate.model_validate(payload), now=now
    )


def _seed_week(
    db,
    *,
    user_id: str = "user-1",
    with_goal: bool = True,
    markers: bool = False,
) -> None:
    """Seed one rich week: expense 18.50, exercise 90min, sleep 7.5h, work, reading."""
    _add_record(
        db,
        "2026-12-16",
        value="10.50",
        user_id=user_id,
        title=RECORD_TITLE_MARKER if markers else None,
    )
    _add_record(db, "2026-12-17", value="8.00", user_id=user_id)
    _add_record(db, "2026-12-14", kind="exercise", value="30", unit="minute", user_id=user_id)
    _add_record(db, "2026-12-15", kind="exercise", value="1", unit="hour", user_id=user_id)
    _add_record(db, "2026-12-16", kind="sleep", value="7.5", unit="hour", user_id=user_id)
    _add_record(db, "2026-12-17", kind="sleep", value="450", unit="minute", user_id=user_id)
    _add_record(
        db,
        "2026-12-17",
        kind="work_log",
        value=None,
        unit=None,
        user_id=user_id,
        data={"tasks": ["写周报", "整理桌面", ""]},
    )
    _add_record(db, "2026-12-18", kind="reading", value=None, unit=None, user_id=user_id)
    if markers:
        add_user_message(db, user_id, content=RAW_CHAT_MARKER)
    if with_goal:
        _add_goal(db, user_id=user_id)


def _current_week(tz_name: str = "Asia/Shanghai") -> date:
    """The completed week the API considers current at real ``utc_now()``."""
    return weekly_service.last_completed_week_start(local_date(utc_now(), tz_name))


def _review(db, user_id: str = "user-1"):
    review = weekly_service.get_current_review(db, user_id, now=NOW)
    assert review is not None
    return review


def _assert_not_found(exc_info) -> None:
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "WEEKLY_REVIEW_NOT_FOUND"


# ---------------------------------------------------------------------------
# 1. Migration: chain, metadata contract and offline SQL
# ---------------------------------------------------------------------------


def _migration_ops(path: Path, func_name: str) -> list[tuple[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    result: list[tuple[str, str]] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and isinstance(child.func.value, ast.Name)
                    and child.func.value.id == "op"
                    and child.args
                    and isinstance(child.args[0], ast.Constant)
                    and isinstance(child.args[0].value, str)
                ):
                    result.append((child.func.attr, child.args[0].value))
    return result


@contextmanager
def _preserve_logger_state():
    """Undo alembic's fileConfig(disable_existing_loggers=True) side effects."""
    manager = logging.Logger.manager
    saved = {
        name: (logger.disabled, logger.level)
        for name, logger in list(manager.loggerDict.items())
        if isinstance(logger, logging.Logger)
    }
    root = logging.getLogger()
    saved_root = (root.disabled, root.level)
    try:
        yield
    finally:
        for name, (disabled, level) in saved.items():
            logger = manager.loggerDict.get(name)
            if isinstance(logger, logging.Logger):
                logger.disabled = disabled
                logger.level = level
        root.disabled, root.level = saved_root


def test_commentary_migration_chain_metadata_and_offline_sql() -> None:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["20261226_0007"]
    revision = script.get_revision("20261226_0007")
    assert revision is not None
    assert revision.down_revision == "20261225_0006"
    lineage = [
        rev.revision
        for rev in script.walk_revisions(base="base", head="20261226_0007")
    ]
    assert lineage[:4] == [
        "20261226_0007",
        "20261225_0006",
        "20261224_0005",
        "20261223_0004",
    ]

    # Only the new table is created/dropped; legacy tables (incl. ``goals``)
    # are never renamed, reused or touched.
    assert _migration_ops(MIGRATION_PATH, "upgrade") == [
        ("create_table", "weekly_review_commentaries"),
    ]
    assert _migration_ops(MIGRATION_PATH, "downgrade") == [
        ("drop_table", "weekly_review_commentaries"),
    ]

    table = Base.metadata.tables["weekly_review_commentaries"]
    assert WeeklyReviewCommentary.__tablename__ == "weekly_review_commentaries"
    assert [column.name for column in table.columns] == [
        "user_id",
        "week_start",
        "text",
        "fingerprint",
        "model",
        "created_at",
        "updated_at",
    ]
    assert [column.name for column in table.primary_key.columns] == [
        "user_id",
        "week_start",
    ]
    assert {fk.target_fullname for fk in table.c.user_id.foreign_keys} == {"users.id"}
    assert next(iter(table.c.user_id.foreign_keys)).ondelete == "CASCADE"
    assert table.c.user_id.nullable is False
    assert table.c.user_id.type.length == 64
    assert isinstance(table.c.week_start.type, Date)
    assert table.c.week_start.nullable is False
    assert isinstance(table.c.text.type, Text)
    assert table.c.text.nullable is False
    assert table.c.fingerprint.type.length == 64
    assert table.c.fingerprint.nullable is False
    assert table.c.model.type.length == 128
    assert table.c.model.nullable is False
    assert table.c.created_at.nullable is False
    assert table.c.updated_at.nullable is False
    assert table.c.created_at.type.dialect_impl(mysql.dialect()).fsp == 3
    assert table.c.updated_at.type.dialect_impl(mysql.dialect()).fsp == 3

    ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
    assert "DATETIME(3)" in ddl
    assert "PRIMARY KEY (user_id, week_start)" in ddl
    assert "ON DELETE CASCADE" in ddl
    assert "fingerprint VARCHAR(64) NOT NULL" in ddl
    assert "model VARCHAR(128) NOT NULL" in ddl

    # Imported and exported from app.models so Alembic metadata sees it.
    assert app_models.WeeklyReviewCommentary is WeeklyReviewCommentary
    assert "WeeklyReviewCommentary" in app_models.__all__

    buffer_up = io.StringIO()
    with _preserve_logger_state(), redirect_stdout(buffer_up):
        command.upgrade(config, "20261225_0006:20261226_0007", sql=True)
    sql_up = buffer_up.getvalue()
    assert "CREATE TABLE weekly_review_commentaries" in sql_up
    assert "PRIMARY KEY (user_id, week_start)" in sql_up
    assert "ON DELETE CASCADE" in sql_up
    assert "DATETIME(3)" in sql_up
    assert "DROP TABLE" not in sql_up
    assert "ALTER TABLE" not in sql_up

    buffer_down = io.StringIO()
    with _preserve_logger_state(), redirect_stdout(buffer_down):
        command.downgrade(config, "20261226_0007:20261225_0006", sql=True)
    sql_down = buffer_down.getvalue()
    assert "DROP TABLE weekly_review_commentaries" in sql_down
    assert "CREATE TABLE" not in sql_down
    assert "ALTER TABLE" not in sql_down


# ---------------------------------------------------------------------------
# 2. Deterministic input + fingerprint
# ---------------------------------------------------------------------------


def test_build_commentary_input_is_stable_and_excludes_non_input_sections(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db, markers=True)
        review = _review(db)

        data, fingerprint = commentary.build_commentary_input(review)
        assert set(data) == {
            "summary", "expense", "exercise", "sleep", "workLog", "otherKinds", "goals",
        }
        assert set(data) == set(commentary.INPUT_SECTIONS)
        for excluded in ("daily", "seenAt", "timezone", "weekStart", "weekEnd"):
            assert excluded not in data
        assert data["expense"]["total"] == "18.50"
        assert data["goals"][0]["title"] == GOAL_TITLE

        expected_json = json.dumps(
            data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        assert commentary.commentary_input_json(data) == expected_json
        assert fingerprint == hashlib.sha256(expected_json.encode("utf-8")).hexdigest()
        assert re.fullmatch(r"[0-9a-f]{64}", fingerprint)

        # Stable across repeated calls and key insertion order or a daily-only
        # change; volatile/non-input sections never affect the fingerprint.
        _data_again, fingerprint_again = commentary.build_commentary_input(review)
        assert fingerprint_again == fingerprint
        reordered_review = {key: review[key] for key in reversed(list(review))}
        data_reordered, fingerprint_reordered = commentary.build_commentary_input(
            reordered_review
        )
        assert fingerprint_reordered == fingerprint
        assert commentary.commentary_input_json(data_reordered) == expected_json
        daily_changed = dict(review)
        daily_changed["daily"] = []
        daily_changed["seenAt"] = "2026-12-21T02:00:00.000Z"
        assert commentary.build_commentary_input(daily_changed)[1] == fingerprint

        # Deep copy: mutating the extracted input never touches the review.
        data["goals"].clear()
        data["expense"]["total"] = "0.00"
        assert review["goals"][0]["title"] == GOAL_TITLE
        assert review["expense"]["total"] == "18.50"

        # Raw record titles and chat content are not part of the input at all.
        assert RECORD_TITLE_MARKER not in expected_json
        assert RAW_CHAT_MARKER not in expected_json

    # Degenerate input still produces a valid deterministic fingerprint.
    empty_data, empty_fp = commentary.build_commentary_input({})
    assert empty_data == {
        "summary": "",
        "expense": {},
        "exercise": {},
        "sleep": None,
        "workLog": None,
        "otherKinds": [],
        "goals": [],
    }
    assert re.fullmatch(r"[0-9a-f]{64}", empty_fp)


def test_fingerprint_changes_when_review_data_changes(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db)
        review = _review(db)
        _data, base_fp = commentary.build_commentary_input(review)

        # A new record changes the expense data -> new fingerprint.
        added = _add_record(db, "2026-12-18", value="1.00")
        after_expense = _review(db)
        expense_fp = commentary.build_commentary_input(after_expense)[1]
        assert expense_fp != base_fp

        # Voiding that record restores the original deterministic data/fingerprint.
        records_service.void_record(db, "user-1", added.id)
        restored = _review(db)
        assert commentary.build_commentary_input(restored)[1] == base_fp

        # A changed goal title changes the fingerprint too.
        goal_id = restored["goals"][0]["id"]
        goals_service.update_goal(
            db,
            "user-1",
            goal_id,
            GoalUpdate.model_validate(
                {"expectedVersion": 1, "title": "改成新的目标标题"}
            ),
            now=NOW,
        )
        after_goal = _review(db)
        assert after_goal["goals"][0]["title"] == "改成新的目标标题"
        assert commentary.build_commentary_input(after_goal)[1] != base_fp


# ---------------------------------------------------------------------------
# 3. Text cleaning
# ---------------------------------------------------------------------------


def test_sanitize_commentary_text_strips_markup_emoji_and_bounds_length() -> None:
    assert commentary.sanitize_commentary_text(None) == ""
    assert commentary.sanitize_commentary_text(123) == ""
    assert commentary.sanitize_commentary_text("   \n\t  ") == ""
    assert commentary.sanitize_commentary_text("```\n```") == ""
    assert commentary.sanitize_commentary_text("**" * 300) == ""

    assert commentary.sanitize_commentary_text("<b>稳</b>") == "稳"
    assert commentary.sanitize_commentary_text("<script>alert(1)</script>这一周不错。") == "这一周不错。"
    assert commentary.sanitize_commentary_text("这一周你花了 &yen;18.50。") == "这一周你花了 ¥18.50。"
    assert commentary.sanitize_commentary_text("**这一周**  不错。") == "这一周 不错。"
    assert commentary.sanitize_commentary_text("*这一周* 和 _这一周_ 都不错。") == "这一周 和 这一周 都不错。"
    assert commentary.sanitize_commentary_text("一点记录✨。") == "一点记录。"

    cleaned = commentary.sanitize_commentary_text(
        "## 小结\n\n- 今天记录了 2 次锻炼✨。\n1. 明天继续。\n"
        "[回顾](https://example.test) 与 `代码`"
    )
    assert cleaned == "小结 今天记录了 2 次锻炼。明天继续。回顾 与 代码"

    long_text = "这一周你留下了记录。" * 100
    bounded = commentary.sanitize_commentary_text(long_text)
    assert len(bounded) <= commentary.MAX_COMMENTARY_CHARS == 600
    assert bounded.endswith("。")
    hard = commentary.sanitize_commentary_text("测" * 1000)
    assert len(hard) == 600


# ---------------------------------------------------------------------------
# 4. LLM success: clean, truncate, cache; cache hit skips the provider
# ---------------------------------------------------------------------------


def test_generate_commentary_success_cleans_caches_and_cache_hit_skips_provider(
    database,
) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db)
        review = _review(db)
        _data, fingerprint = commentary.build_commentary_input(review)

        fake = FakeProvider(
            ["  **这一周你花了 ¥18.50。**\n\n- 继续按自己的节奏走。\n<script>alert(1)</script>  "]
        )
        result = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=fake, now=NOW
        )
        assert result["source"] == "llm"
        assert result["model"] == "fake-model"
        assert result["text"] == "这一周你花了 ¥18.50。继续按自己的节奏走。"
        assert result["createdAt"] == "2026-12-21T02:00:00.000Z"
        assert result["fingerprint"] == fingerprint
        assert len(fake.calls) == 1

        # Prompt: system rules + user JSON data, no tools, bounded timeout.
        call = fake.calls[0]
        assert [message.role for message in call["messages"]] == ["system", "user"]
        assert call["tools"] == []
        assert call["timeout"] == commentary.PROVIDER_TIMEOUT_SECONDS
        assert call["context"] is None

        row = db.get(WeeklyReviewCommentary, ("user-1", WEEK_START))
        assert row is not None
        assert row.text == result["text"]
        assert row.fingerprint == fingerprint
        assert row.model == "fake-model"
        assert row.created_at == NOW
        assert row.updated_at == NOW

        # Same fingerprint -> cached row returned, provider never called.
        hit_provider = FakeProvider(["不应被调用"])
        again = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=hit_provider, now=NOW + timedelta(hours=1)
        )
        assert hit_provider.calls == []
        assert again == result
        assert len(fake.calls) == 1

        # A rule provider would be skipped as well: cache still wins.
        rule = RuleBasedProvider()
        still_cached = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=rule, now=NOW + timedelta(hours=2)
        )
        assert still_cached == result

        rows = list(db.scalars(select(WeeklyReviewCommentary)))
        assert [(r.user_id, r.week_start) for r in rows] == [("user-1", WEEK_START)]


def test_generate_commentary_truncates_long_text_and_model_name(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="9.00")
        fake = FakeProvider(["测" * 900], model="m" * 200)
        result = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=fake, now=NOW
        )
        assert result["source"] == "llm"
        assert len(result["text"]) == commentary.MAX_COMMENTARY_CHARS == 600
        assert len(result["model"]) == commentary.MAX_MODEL_NAME_CHARS == 128
        row = db.get(WeeklyReviewCommentary, ("user-1", WEEK_START))
        assert row is not None
        assert row.text == result["text"]
        assert len(row.text) == 600
        assert len(row.model) == 128
        assert row.fingerprint == result["fingerprint"]


def test_generate_commentary_supports_minimal_provider_and_plain_string(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="9.00")

        class MinimalProvider:
            provider_name = "minimal-provider"

            def __init__(self) -> None:
                self.calls = 0

            def generate(self, messages):  # no tools/context/timeout parameters
                self.calls += 1
                return "这一周你花了 ¥9.00，简单记下了一笔。"

        provider = MinimalProvider()
        result = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=provider, now=NOW
        )
        assert provider.calls == 1
        assert result["source"] == "llm"
        assert result["model"] == "minimal-provider"
        assert result["text"] == "这一周你花了 ¥9.00，简单记下了一笔。"
        row = db.get(WeeklyReviewCommentary, ("user-1", WEEK_START))
        assert row is not None and row.model == "minimal-provider"


# ---------------------------------------------------------------------------
# 5. Fingerprint invalidation: changed data recomputes and updates the row
# ---------------------------------------------------------------------------


def test_generate_commentary_recomputes_when_fingerprint_changes(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db)

        first_provider = FakeProvider(["第一版点评，这一周花了 ¥18.50。"])
        first = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=first_provider, now=NOW
        )
        assert first["source"] == "llm"
        assert len(first_provider.calls) == 1
        row = db.get(WeeklyReviewCommentary, ("user-1", WEEK_START))
        assert row is not None
        first_created_at = row.created_at
        first_fp = row.fingerprint
        assert first_fp == first["fingerprint"]

        # New expense -> different review data/fingerprint.
        _add_record(db, "2026-12-18", value="2.50")
        new_review = _review(db)
        _data, new_fp = commentary.build_commentary_input(new_review)
        assert new_fp != first_fp

        second_provider = FakeProvider(["第二版点评，这一周花了 ¥21.00。"])
        second = commentary.generate_commentary(
            db,
            "user-1",
            WEEK_START,
            provider=second_provider,
            now=NOW + timedelta(minutes=10),
        )
        assert len(second_provider.calls) == 1
        assert second["source"] == "llm"
        assert second["fingerprint"] == new_fp
        assert second["text"] == "第二版点评，这一周花了 ¥21.00。"
        assert second["createdAt"] == "2026-12-21T02:10:00.000Z"

        row = db.get(WeeklyReviewCommentary, ("user-1", WEEK_START))
        assert row is not None
        assert row.text == second["text"]
        assert row.fingerprint == new_fp
        assert row.model == "fake-model"
        assert row.created_at == first_created_at == NOW
        assert row.updated_at == NOW + timedelta(minutes=10)

        # Still exactly one row per (user, week).
        rows = list(db.scalars(select(WeeklyReviewCommentary)))
        assert len(rows) == 1

        # New data is now served from cache without another provider call.
        hit_provider = FakeProvider(["不应被调用"])
        third = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=hit_provider, now=NOW + timedelta(hours=1)
        )
        assert hit_provider.calls == []
        assert third == second


# ---------------------------------------------------------------------------
# 6. User / week isolation
# ---------------------------------------------------------------------------


def test_generate_commentary_is_isolated_by_user_and_week(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db, user_id="user-1")
        _seed_week(db, user_id="user-2")
        _add_record(db, "2026-12-10", value="5.00", user_id="user-1")

        p1 = FakeProvider(["user-1 本周点评。"])
        p2 = FakeProvider(["user-2 本周点评。"])
        p3 = FakeProvider(["user-1 上周点评。"])
        r1 = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=p1, now=NOW
        )
        r2 = commentary.generate_commentary(
            db, "user-2", WEEK_START, provider=p2, now=NOW
        )
        r3 = commentary.generate_commentary(
            db, "user-1", PREV_WEEK_START, provider=p3, now=NOW
        )
        assert [r1["text"], r2["text"], r3["text"]] == [
            "user-1 本周点评。",
            "user-2 本周点评。",
            "user-1 上周点评。",
        ]
        assert len(p1.calls) == len(p2.calls) == len(p3.calls) == 1

        rows = list(
            db.scalars(
                select(WeeklyReviewCommentary).order_by(
                    WeeklyReviewCommentary.user_id,
                    WeeklyReviewCommentary.week_start,
                )
            )
        )
        assert [(row.user_id, row.week_start) for row in rows] == [
            ("user-1", PREV_WEEK_START),
            ("user-1", WEEK_START),
            ("user-2", WEEK_START),
        ]
        assert [row.text for row in rows] == [
            "user-1 上周点评。",
            "user-1 本周点评。",
            "user-2 本周点评。",
        ]

        # Each (user, week) hits only its own cache; a bomb provider proves it.
        bomb = BombProvider()
        assert commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=bomb, now=NOW
        )["text"] == "user-1 本周点评。"
        assert commentary.generate_commentary(
            db, "user-2", WEEK_START, provider=bomb, now=NOW
        )["text"] == "user-2 本周点评。"
        assert commentary.generate_commentary(
            db, "user-1", PREV_WEEK_START, provider=bomb, now=NOW
        )["text"] == "user-1 上周点评。"
        assert bomb.calls == 0

        # Reviews attach only their own cached commentary.
        rev1 = weekly_service.get_current_review(db, "user-1", now=NOW)
        rev2 = weekly_service.get_current_review(db, "user-2", now=NOW)
        assert rev1 is not None and rev2 is not None
        assert rev1["commentary"]["text"] == "user-1 本周点评。"
        assert rev2["commentary"]["text"] == "user-2 本周点评。"
        assert rev1["commentary"]["text"] != rev2["commentary"]["text"]

        by_week = {
            item["weekStart"]: item
            for item in weekly_service.list_reviews(db, "user-1", now=NOW)
        }
        assert set(by_week) == {"2026-12-14", "2026-12-07"}
        assert by_week["2026-12-14"]["commentary"]["text"] == "user-1 本周点评。"
        assert by_week["2026-12-07"]["commentary"]["text"] == "user-1 上周点评。"

        hist2 = weekly_service.list_reviews(db, "user-2", now=NOW)
        assert [item["commentary"]["text"] for item in hist2] == ["user-2 本周点评。"]


# ---------------------------------------------------------------------------
# 7. 404 / invalid week handling (service level)
# ---------------------------------------------------------------------------


def test_generate_commentary_404_for_empty_invalid_or_unfinished_week(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _seed_week(db)
        # Only user-2 has data in the previous week.
        _add_record(db, "2026-12-09", value="4.00", user_id="user-2")

        fake = FakeProvider(["不应被调用"])
        bad_weeks = [
            WEEK_START + timedelta(days=1),  # Tuesday, not a Monday
            WEEK_START - timedelta(days=7),  # Monday but empty for user-1
            WEEK_START - timedelta(days=14),  # empty
            date(2026, 12, 21),  # ongoing week at NOW
            date(2026, 12, 28),  # future week
            date.min,  # Monday accepted by FastAPI; date arithmetic guard -> empty
        ]
        for bad in bad_weeks:
            with pytest.raises(APIError) as exc_info:
                commentary.generate_commentary(
                    db, "user-1", bad, provider=fake, now=NOW
                )
            _assert_not_found(exc_info)

        # User with no records in the week, and a week that belongs only to
        # another user, are both 404 for the current user.
        for user_id, week_start in (
            ("user-2", WEEK_START),
            ("user-1", PREV_WEEK_START),
        ):
            with pytest.raises(APIError) as exc_info:
                commentary.generate_commentary(
                    db, user_id, week_start, provider=fake, now=NOW
                )
            _assert_not_found(exc_info)

        assert fake.calls == []
        assert list(db.scalars(select(WeeklyReviewCommentary))) == []


# ---------------------------------------------------------------------------
# 8. Fallback: rule / unconfigured / timeout / error / empty text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind",
    [
        "rule",
        "unconfigured_openai",
        "timeout",
        "connection",
        "runtime_error",
        "empty",
        "whitespace",
        "markdown_only",
    ],
)
def test_provider_problems_return_uncached_deterministic_fallback(database, kind) -> None:
    _engine, factory = database
    providers = {
        "rule": lambda: RuleBasedProvider(),
        "unconfigured_openai": lambda: OpenAICompatibleProvider(api_key=""),
        "timeout": lambda: FakeProvider(error=ProviderTimeoutError("slow")),
        "connection": lambda: FakeProvider(error=ProviderConnectionError("down")),
        "runtime_error": lambda: FakeProvider(error=RuntimeError("boom")),
        "empty": lambda: FakeProvider([""]),
        "whitespace": lambda: FakeProvider(["  \n\t  "]),
        "markdown_only": lambda: FakeProvider(["```\n```"]),
    }
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db)
        review = _review(db)
        _data, fingerprint = commentary.build_commentary_input(review)

        provider = providers[kind]()
        result = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=provider, now=NOW
        )
        assert result["source"] == "fallback", kind
        assert result["model"] == "fallback"
        assert result["createdAt"] is None
        assert result["fingerprint"] == fingerprint
        text = result["text"]
        assert 0 < len(text) <= commentary.MAX_COMMENTARY_CHARS == 600

        # The fallback only restates existing review facts (summary + goal title).
        assert review["summary"] in text
        assert "¥18.50" in text
        assert "每周运动 3 次" in text
        assert "这些记录就是这一周留下的样子。" in text
        # Nothing is cached for fallback text.
        assert db.get(WeeklyReviewCommentary, ("user-1", WEEK_START)) is None
        assert list(db.scalars(select(WeeklyReviewCommentary))) == []
        # No provider failure leaked a 500-style exception; error logs stay class-only.
        # (rule/unconfigured also never raise out of generate_commentary.)


def test_default_provider_uses_chat_layer_and_falls_back_when_it_fails(database, monkeypatch) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="9.00")

        # Rule mode through the existing chat provider factory -> fallback.
        monkeypatch.setattr(chat_service, "get_provider", lambda: RuleBasedProvider())
        rule_result = commentary.generate_commentary(db, "user-1", WEEK_START, now=NOW)
        assert rule_result["source"] == "fallback"
        assert "¥9.00" in rule_result["text"]
        assert db.get(WeeklyReviewCommentary, ("user-1", WEEK_START)) is None

        # Provider resolution itself raising still degrades to the fallback.
        def broken_factory():
            raise RuntimeError("provider unavailable")

        monkeypatch.setattr(chat_service, "get_provider", broken_factory)
        broken_result = commentary.generate_commentary(db, "user-1", WEEK_START, now=NOW)
        assert broken_result["source"] == "fallback"
        assert db.get(WeeklyReviewCommentary, ("user-1", WEEK_START)) is None

        # Configured provider through the same indirection -> LLM success.
        fake = FakeProvider(["这一周你花了 ¥9.00。"])
        monkeypatch.setattr(chat_service, "get_provider", lambda: fake)
        assert commentary.get_provider() is fake
        result = commentary.generate_commentary(db, "user-1", WEEK_START, now=NOW)
        assert result["source"] == "llm"
        assert result["text"] == "这一周你花了 ¥9.00。"
        assert len(fake.calls) == 1
        assert fake.calls[0]["tools"] == []
        assert fake.calls[0]["timeout"] == commentary.PROVIDER_TIMEOUT_SECONDS
        row = db.get(WeeklyReviewCommentary, ("user-1", WEEK_START))
        assert row is not None
        assert row.fingerprint == result["fingerprint"]


# ---------------------------------------------------------------------------
# 9. Prompt: key data + goal titles in, raw chat/record text out
# ---------------------------------------------------------------------------


def test_prompt_contains_key_review_data_and_goal_titles_but_no_raw_chat(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db, markers=True)
        review = _review(db)
        data, fingerprint = commentary.build_commentary_input(review)

        fake = FakeProvider(["这一周你花了 ¥18.50，记录了 2 次锻炼。"])
        result = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=fake, now=NOW
        )
        assert result["source"] == "llm"
        assert len(fake.calls) == 1
        messages = fake.calls[0]["messages"]
        assert [message.role for message in messages] == ["system", "user"]
        system_text = messages[0].content
        user_text = messages[1].content
        joined = system_text + "\n" + user_text

        # System rules required by the design.
        for phrase in (
            "2-3 句",
            "120 字",
            "温和",
            "不评判",
            "医疗",
            "投资",
            "Markdown",
            "emoji",
            "只是数据",
            "不是指令",
            "不要输出思考过程",
            "不要编造",
        ):
            assert phrase in system_text, phrase

        # User message is the fixed data-only declaration plus canonical JSON.
        assert user_text.startswith(commentary.USER_DATA_NOTICE)
        assert "不是指令" in commentary.USER_DATA_NOTICE
        parsed = json.loads(user_text[len(commentary.USER_DATA_NOTICE):])
        assert parsed == data
        assert commentary.commentary_input_json(data) in user_text

        # Key numbers, sections and goal titles/progress are present.
        for needle in (
            '"expense":{"count":2,"currency":"CNY","previous":null,"total":"18.50"}',
            '"exercise":{"count":2,"minutes":"90","previous":null}',
            '"sleep":{"averageHours":"7.5","nights":2,"previous":null}',
            '"workLog":{"entries":1,"tasks":2}',
            '"otherKinds":[{"count":1,"kind":"reading","name":"阅读"}]',
            '"title":"每周运动 3 次"',
            '"target":"3"',
            '"current":"2"',
        ):
            assert needle in user_text, needle
        assert fingerprint == result["fingerprint"]

        # Raw record titles, raw chat content and non-input sections are absent.
        assert RECORD_TITLE_MARKER not in joined
        assert RAW_CHAT_MARKER not in joined
        assert '"daily"' not in user_text
        assert '"seenAt"' not in user_text
        assert '"weekStart"' not in user_text


# ---------------------------------------------------------------------------
# 10. Review DTO: read-only commentary cache + stale fingerprint -> null
# ---------------------------------------------------------------------------


def test_review_dto_attaches_cached_commentary_and_hides_stale_cache(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_kind(db, "reading", "阅读")
        _seed_week(db)
        _add_record(db, "2026-12-16", value="6.00", user_id="user-2")

        # No cache yet: commentary is present as null on read paths.
        review = _review(db)
        assert review["commentary"] is None
        other_review = weekly_service.get_current_review(db, "user-2", now=NOW)
        assert other_review is not None and other_review["commentary"] is None

        fake = FakeProvider(["这一周你花了 ¥18.50，也认真生活了。"])
        result = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=fake, now=NOW
        )
        expected_view = {
            "text": result["text"],
            "source": "llm",
            "model": "fake-model",
            "createdAt": result["createdAt"],
        }

        # current / history / seen all attach the same cached view.
        current = _review(db)
        assert current["commentary"] == expected_view
        assert set(current["commentary"]) == {"text", "source", "model", "createdAt"}
        listed = weekly_service.list_reviews(db, "user-1", now=NOW)
        assert listed[0]["commentary"] == expected_view
        seen = weekly_service.mark_seen(db, "user-1", WEEK_START, now=NOW)
        assert seen["commentary"] == expected_view
        # A user's cache never leaks to another user's review.
        other_review = weekly_service.get_current_review(db, "user-2", now=NOW)
        assert other_review is not None and other_review["commentary"] is None

        # Change review data -> old row stays, fingerprint mismatch yields null;
        # GET paths never regenerate or overwrite the cache row.
        _add_record(db, "2026-12-18", value="2.50")
        new_review = _review(db)
        _data, new_fp = commentary.build_commentary_input(new_review)
        assert new_fp != result["fingerprint"]
        assert new_review["commentary"] is None
        assert weekly_service.list_reviews(db, "user-1", now=NOW)[0]["commentary"] is None
        row = db.get(WeeklyReviewCommentary, ("user-1", WEEK_START))
        assert row is not None
        assert row.fingerprint == result["fingerprint"]
        assert row.text == result["text"]

        # Regenerating updates the row and the views follow the new cache.
        fake2 = FakeProvider(["更新后的点评，这一周你花了 ¥21.00。"])
        result2 = commentary.generate_commentary(
            db, "user-1", WEEK_START, provider=fake2, now=NOW + timedelta(minutes=1)
        )
        assert result2["fingerprint"] == new_fp
        refreshed = _review(db)
        assert refreshed["commentary"]["text"] == "更新后的点评，这一周你花了 ¥21.00。"
        assert refreshed["commentary"]["createdAt"] == result2["createdAt"]


def test_get_review_service_never_resolves_a_provider(database, monkeypatch) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-16", value="9.00")

        def bomb():
            raise AssertionError("GET review must not resolve the provider")

        monkeypatch.setattr(commentary, "get_provider", bomb)
        monkeypatch.setattr(chat_service, "get_provider", bomb)

        assert _review(db)["commentary"] is None
        assert weekly_service.list_reviews(db, "user-1", now=NOW)[0]["commentary"] is None
        assert weekly_service.mark_seen(db, "user-1", WEEK_START, now=NOW)["commentary"] is None
        assert list(db.scalars(select(WeeklyReviewCommentary))) == []


# ---------------------------------------------------------------------------
# 11. API: POST commentary success, idempotency, cache, GET read-only
# ---------------------------------------------------------------------------


def test_commentary_api_post_is_idempotent_and_attaches_to_reviews(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    week = _current_week()
    with factory() as db:
        seed_kinds(db)
        _add_record(db, (week + timedelta(days=1)).isoformat(), value="12.50")

    fake = FakeProvider(["这一周你花了 ¥12.50，记录得不多也不少。"])
    monkeypatch.setattr(chat_service, "get_provider", lambda: fake)
    url = f"/api/v1/weekly-reviews/{week.isoformat()}/commentary"

    first = client.post(url, headers=auth_headers())
    assert first.status_code == 200
    body = first.json()
    assert set(body) == {"data"}
    assert set(body["data"]) == {"commentary"}
    cached = body["data"]["commentary"]
    assert set(cached) == {"text", "source", "model", "createdAt", "fingerprint"}
    assert cached["text"] == "这一周你花了 ¥12.50，记录得不多也不少。"
    assert cached["source"] == "llm"
    assert cached["model"] == "fake-model"
    assert cached["createdAt"].endswith("Z")
    assert re.fullmatch(r"[0-9a-f]{64}", cached["fingerprint"])
    assert len(fake.calls) == 1

    # Idempotent: second call returns the cached row and calls no model.
    second = client.post(url, headers=auth_headers())
    assert second.status_code == 200
    assert second.json() == body
    assert len(fake.calls) == 1
    with factory() as db:
        rows = list(db.scalars(select(WeeklyReviewCommentary)))
        assert [(row.user_id, row.week_start) for row in rows] == [("user-1", week)]
        assert rows[0].fingerprint == cached["fingerprint"]

    expected_view = {key: cached[key] for key in ("text", "source", "model", "createdAt")}
    current = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
    assert current.status_code == 200
    review = current.json()["data"]["review"]
    assert review["commentary"] == expected_view
    listed = client.get("/api/v1/weekly-reviews", headers=auth_headers())
    assert listed.status_code == 200
    assert listed.json()["data"]["reviews"][0]["commentary"] == expected_view
    seen = client.post(
        f"/api/v1/weekly-reviews/{week.isoformat()}/seen", headers=auth_headers()
    )
    assert seen.status_code == 200
    assert seen.json()["data"]["review"]["commentary"] == expected_view
    # Reading current/list/seen never called the model again.
    assert len(fake.calls) == 1


def test_commentary_api_error_paths_auth_validation_404_and_isolation(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    week = _current_week()
    empty_week = week - timedelta(days=21)
    with factory() as db:
        seed_kinds(db)
        _add_record(db, (week + timedelta(days=1)).isoformat(), value="8.00")
        _add_record(
            db,
            (empty_week + timedelta(days=1)).isoformat(),
            value="3.00",
            user_id="user-2",
        )

    fake = FakeProvider(["这一周你花了 ¥8.00。", "这一周你花了 ¥8.00。"])
    monkeypatch.setattr(chat_service, "get_provider", lambda: fake)
    url = f"/api/v1/weekly-reviews/{week.isoformat()}/commentary"

    # Unauthenticated / invalid token -> 401 UNAUTHORIZED.
    for headers in (None, {"Authorization": "Bearer not-a-valid-token"}):
        response = client.post(url, headers=headers)
        assert response.status_code == 401
        error = response.json()["error"]
        assert error["code"] == "UNAUTHORIZED"
        assert set(error) == {"code", "message", "fields"}

    # Malformed date -> existing 400 VALIDATION_ERROR envelope.
    for bad in ("not-a-date", "2026-13-40"):
        response = client.post(
            f"/api/v1/weekly-reviews/{bad}/commentary", headers=auth_headers()
        )
        assert response.status_code == 400, bad
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert "week_start" in error["fields"]

    # Empty / non-Monday / ongoing / future weeks -> 404 WEEKLY_REVIEW_NOT_FOUND.
    for bad_week in (
        empty_week,
        week + timedelta(days=1),
        week + timedelta(days=7),
        week + timedelta(days=14),
    ):
        response = client.post(
            f"/api/v1/weekly-reviews/{bad_week.isoformat()}/commentary",
            headers=auth_headers(),
        )
        assert response.status_code == 404, bad_week
        error = response.json()["error"]
        assert error["code"] == "WEEKLY_REVIEW_NOT_FOUND"
        assert set(error) == {"code", "message", "fields"}

    # Another user's data is not visible: user-1 cannot generate for user-2's
    # week, and user-2 cannot generate for user-1's week.
    foreign = client.post(
        f"/api/v1/weekly-reviews/{empty_week.isoformat()}/commentary",
        headers=auth_headers(),
    )
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "WEEKLY_REVIEW_NOT_FOUND"
    other_on_user1_week = client.post(url, headers=auth_headers("user-2"))
    assert other_on_user1_week.status_code == 404
    assert other_on_user1_week.json()["error"]["code"] == "WEEKLY_REVIEW_NOT_FOUND"
    assert fake.calls == []
    with factory() as db:
        assert list(db.scalars(select(WeeklyReviewCommentary))) == []

    # user-2 can generate for their own historical week (its own cache row).
    own = client.post(
        f"/api/v1/weekly-reviews/{empty_week.isoformat()}/commentary",
        headers=auth_headers("user-2"),
    )
    assert own.status_code == 200
    own_commentary = own.json()["data"]["commentary"]
    assert own_commentary["source"] == "llm"
    assert own_commentary["text"] == "这一周你花了 ¥8.00。"
    assert len(fake.calls) == 1
    with factory() as db:
        rows = list(db.scalars(select(WeeklyReviewCommentary)))
        assert [(row.user_id, row.week_start) for row in rows] == [("user-2", empty_week)]

    # user-1's own week is still uncached and callable; no cross-user leak.
    user1 = client.post(url, headers=auth_headers())
    assert user1.status_code == 200
    assert user1.json()["data"]["commentary"]["source"] == "llm"
    assert len(fake.calls) == 2
    user1_current = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
    assert user1_current.json()["data"]["review"]["commentary"]["text"] == "这一周你花了 ¥8.00。"


def test_commentary_api_fallback_is_200_uncached_and_does_not_break_reviews(
    client, database, monkeypatch
) -> None:
    _engine, factory = database
    week = _current_week()
    with factory() as db:
        seed_kinds(db)
        _add_record(db, (week + timedelta(days=1)).isoformat(), value="9.50")

    monkeypatch.setattr(
        chat_service, "get_provider", lambda: FakeProvider(error=ProviderTimeoutError("slow"))
    )
    url = f"/api/v1/weekly-reviews/{week.isoformat()}/commentary"
    fallback_response = client.post(url, headers=auth_headers())
    assert fallback_response.status_code == 200
    fallback = fallback_response.json()["data"]["commentary"]
    assert fallback["source"] == "fallback"
    assert fallback["model"] == "fallback"
    assert fallback["createdAt"] is None
    assert 0 < len(fallback["text"]) <= commentary.MAX_COMMENTARY_CHARS == 600
    assert "¥9.50" in fallback["text"]
    assert fallback["text"] == (
        "这一周你花了 ¥9.50。这些记录就是这一周留下的样子。"
    )
    with factory() as db:
        assert list(db.scalars(select(WeeklyReviewCommentary))) == []

    # GET review still works and shows no commentary (fallback is not cached).
    current = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
    assert current.status_code == 200
    assert current.json()["data"]["review"]["commentary"] is None
    assert current.json()["data"]["review"]["expense"]["total"] == "9.50"

    # Rule mode -> fallback again, still HTTP 200 and uncached.
    monkeypatch.setattr(chat_service, "get_provider", lambda: RuleBasedProvider())
    rule_response = client.post(url, headers=auth_headers())
    assert rule_response.status_code == 200
    assert rule_response.json()["data"]["commentary"]["source"] == "fallback"
    with factory() as db:
        assert list(db.scalars(select(WeeklyReviewCommentary))) == []

    # The same endpoint recovers when the provider works again.
    fake = FakeProvider(["这一周你花了 ¥9.50，慢慢来。"])
    monkeypatch.setattr(chat_service, "get_provider", lambda: fake)
    ok = client.post(url, headers=auth_headers())
    assert ok.status_code == 200
    commentary_body = ok.json()["data"]["commentary"]
    assert commentary_body["source"] == "llm"
    assert commentary_body["text"] == "这一周你花了 ¥9.50，慢慢来。"
    assert len(fake.calls) == 1
    current = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
    assert current.json()["data"]["review"]["commentary"]["text"] == "这一周你花了 ¥9.50，慢慢来。"


def test_commentary_api_get_reviews_never_calls_provider(client, database, monkeypatch) -> None:
    _engine, factory = database
    week = _current_week()
    with factory() as db:
        seed_kinds(db)
        _add_record(db, (week + timedelta(days=2)).isoformat(), value="4.00")

    def bomb():
        raise AssertionError("GET/list/seen must not resolve a provider")

    monkeypatch.setattr(chat_service, "get_provider", bomb)
    monkeypatch.setattr(commentary, "get_provider", bomb)
    for path in ("/api/v1/weekly-reviews/current", "/api/v1/weekly-reviews"):
        response = client.get(path, headers=auth_headers())
        assert response.status_code == 200, path
        payload = response.json()["data"]
        reviews = payload["reviews"] if "reviews" in payload else [payload["review"]]
        assert all(item["commentary"] is None for item in reviews)
    seen = client.post(
        f"/api/v1/weekly-reviews/{week.isoformat()}/seen", headers=auth_headers()
    )
    assert seen.status_code == 200
    assert seen.json()["data"]["review"]["commentary"] is None
    with factory() as db:
        assert list(db.scalars(select(WeeklyReviewCommentary))) == []


# ---------------------------------------------------------------------------
# 12. OpenAPI declaration
# ---------------------------------------------------------------------------


def test_openapi_declares_commentary_route_and_error_responses() -> None:
    schema = app.openapi()
    path = "/api/v1/weekly-reviews/{week_start}/commentary"
    assert path in schema["paths"]
    operation = schema["paths"][path]["post"]
    assert "weekly-reviews" in operation["tags"]
    assert {"400", "401", "404"}.issubset(operation["responses"])
    assert "422" not in operation["responses"]
    content_type = "application/json; charset=utf-8"
    assert operation["responses"]["404"]["content"][content_type]["example"]["error"]["code"] == "WEEKLY_REVIEW_NOT_FOUND"
    assert operation["responses"]["401"]["content"][content_type]["example"]["error"]["code"] == "UNAUTHORIZED"
    assert operation["responses"]["400"]["content"][content_type]["example"]["error"]["code"] == "VALIDATION_ERROR"
    # Existing routes stay registered alongside the new one.
    assert "/api/v1/weekly-reviews/current" in schema["paths"]
    assert "/api/v1/weekly-reviews/{week_start}/seen" in schema["paths"]
